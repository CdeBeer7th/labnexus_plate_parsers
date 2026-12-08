r"""Parser: Agilent BioTek Gen5 text/CSV export (Epoch 2, Synergy, Cytation
readers) -> UnifiedPlateReaderOutput.

This module covers the *text* export path of Gen5 (``File > Export > Data
Export`` with a plain-text or Excel-CSV target). The xlsx export path for the
same family is handled by ``parsers/biotek_epoch2.py``; this file never
touches xlsx.

Two entrypoints share one parsing engine because the two dialects are the
same document, tokenised differently:

* ``parse_agilent_gen5_file``      - tab-delimited ``.txt`` (Gen5's own
  plain-text export). CRLF or LF line endings; usually UTF-8, sometimes
  Windows-1252 (cp1252) when the file predates Gen5's UTF-8 switch, and
  rarely UTF-16LE with a BOM.
* ``parse_agilent_gen5_csv_file``  - comma-delimited ``.csv`` with RFC-4180
  quoting (seen from the ``gcplyr`` R package's Gen5 example exports). Same
  section layout as the .txt dialect, just re-tokenised through `csv.reader`
  so that quoted fields such as ``"Setpoint 28C, Gradient 1 C"`` parse
  correctly.

--------------------------------------------------------------------------
FILE LAYOUT (both dialects, once tokenised into `rows: list[list[str]]`)
--------------------------------------------------------------------------
A Gen5 text export is a sequence of blank-row-delimited "sections". A row is
blank when every field is empty. Each section's name is the first field of
its first row (a trailing ``:`` is stripped, e.g. ``"Reader Type:"`` ->
``"Reader Type"``).

  1. Header section (implicit, no name row): key/value rows up to and
     including ``Software Version``, then ``Experiment File Path:``,
     ``Protocol File Path:``, ``Plate Number``, ``Date``, ``Time`` (run
     start, 12-hour clock with AM/PM - see below), ``Reader Type:``,
     ``Reader Serial Number:``, ``Reading Type``.

  2. ``Procedure Details`` section: nested key/value + free-text lines
     describing the protocol. One or more ``Read\t<name>`` lines mark the
     start of a read configuration block; everything indented under it
     (tabs or leading spaces - indentation is not meaningful, only order
     is) describes that read's settings until the next ``Read`` line or a
     blank row:
       - ``Absorbance Endpoint`` / ``Absorbance Spectrum`` /
         ``Absorbance Area Scan`` / ``Fluorescence Endpoint`` /
         ``Fluorescence Spectrum`` / ``Luminescence Endpoint`` /
         ``Luminescence Spectrum`` / ``Alpha Endpoint`` / ``FP Read``
         (the type line right after the ``Read`` line).
       - ``Wavelengths:  W1, W2, ...`` (absorbance).
       - ``Pathlength Correction: A / B`` plus ``Absorbance at 1 cm: X``
         (absorbance pathlength-correction test/reference wavelengths).
       - ``Filter Set N (color)`` blocks with ``Excitation: EX[/BW]``
         and/or ``Emission: EM[/BW]`` lines (fluorescence/luminescence).
       - ``Start: S nm,  Stop: T nm,  Step: N nm`` (absorbance spectrum) or
         ``Fixed Excitation: X/BW nm`` + ``Emission Start: .. Stop: ..
         Step: ..`` (fluorescence/luminescence spectrum - whichever side is
         "Fixed" is a constant device_control wavelength; the swept side
         becomes the group's `domain`).
       - ``Matrix Size: R x C`` marks an Area Scan (2-D per-well X/Y scan
         grid) - NOT representable in this schema's 1-D `domain`; detected
         and rejected, see "Deliberately unsupported" below.
       - ``Read Speed``, ``Delay``, ``Measurements/Data Point`` (->
         `number_of_averages`), ``Read Height`` (-> `detector_distance`),
         ``Optics: Top|Bottom`` (-> `scan_position`), ``Mirror: ... Gain:
         N`` / ``Gain: N`` (-> `detector_gain`), ``Integration Time: ...``
         (-> `integration_time`, seconds).
     A ``Start Kinetic\tRuntime H:MM:SS (HH:MM:SS), Interval h:mm:ss, N
     Reads`` / ``End Kinetic`` wrapper around one or more ``Read`` blocks
     marks the whole file (or that Read) as kinetic. Sub-second intervals
     written ``MM:SS.ss`` (dispense-triggered kinetics) are NOT parsed -
     see below.

  3. ``Layout`` section (optional): a well-address grid giving each well's
     sample identifier, immediately followed on the next row by that same
     row's ``Conc/Dil`` values when a standard curve is loaded. The grid's
     row-letter/column-number EXTENT (not the set of non-empty cells) is
     taken as the plate's true physical `plate_layout_rows` /
     `plate_layout_columns`, mirroring the convention already used in
     ``multiskansky.py``.

  4. Zero or more ``Actual Temperature:\t<value>`` single-row sections
     (endpoint reads only - a compartment temperature snapshot per readout
     pass, not aligned to any domain). Collected verbatim into
     ``metadata.custom_info['actual_temperature_readings']``.

  5. Data section(s). Two shapes, disambiguated by the FIRST FIELD of the
     section's header row:

     a. **Wide "results" table** (endpoint data). Header row's first field
        is empty and the rest are column numbers (``"", "1", "2", ...,
        "12"``). Each subsequent row starts with a plate row-letter (new
        row) or an empty first field (an additional channel-row for the
        SAME plate row, e.g. a second wavelength/filter read at that row);
        the LAST field of every data row is a trailing label identifying
        which physical channel that row's values belong to, e.g.
        ``"630nmAbsRead:630"``, ``"od:600"``, ``"DAPI/GFP:360/40,460/40"``,
        ``"FP Read:485/20,528/20 [Parallel]"``, or a bare wavelength/word
        (``"260"``, ``"Lum"``) when Gen5 omits the read-name prefix. This
        section is usually literally named ``Results``, but can instead be
        named after the read/wavelength itself (``"660"``,
        ``"400/30,460/40"``, ``"Lum"``) when Gen5 has no separate literal
        "Results" header - the ``*_no_results_matrix*`` /
        ``*_no_results_table*`` corpus files are this variant, and are
        supported identically (see `_iter_result_sections`). Only rows
        whose trailing label is classified RAW by `_classify_label` are
        kept as measurements (see below); everything else is a Gen5-side
        calculation (blank-subtraction, normalization, concentration from
        a standard curve, curve-fit statistics, ratios) and is skipped -
        this parser only emits values that came directly off the detector.

     b. **Wavelength-by-well spectral table** (spectrum data). Header
        row's first field is literally ``"Wavelength"`` and the rest are
        well addresses directly (``"A1", "A2", ..., "H12"``); each
        subsequent row is one wavelength, first field the wavelength in
        nm, remaining fields that wavelength's per-well reading. This is
        the raw spectral scan; the file's own ``Results`` section for a
        spectrum read is a calculated summary (``"Mean Max OD [...]"``)
        and is skipped for the same reason as (a).

     c. **Kinetic time-series table**. A single-row section whose sole
        field is the channel label (e.g. ``"600"``, ``"OD600:450"``, or -
        for the multi-sub-read quirk below - ``"Read 2:450,490"``) is
        immediately followed (after a blank row) by a section literally
        named ``Time``, whose header row is ``"Time", "T<temp label>
        <channel>", <well1>, <well2>, ...`` (the temperature column is
        sometimes absent, e.g. a paired "Blank" channel's own Time table).
        Each data row is ``elapsed_time, [temperature,] well_values...``.
        `elapsed_time` is ``H:MM:SS`` (hours may exceed 24). Trailing rows
        with an all-empty value tail (and elapsed_time literally
        ``"0:00:00"``) are unfilled future cycles of a kinetic run that was
        exported before it finished, and are dropped rather than kept as
        fabricated zero-time duplicates.

--------------------------------------------------------------------------
QUIRK: split first-reading + running kinetic log (multi-sub-read files)
--------------------------------------------------------------------------
One corpus file (the Synergy "Fibrillation" example) runs THREE fluorescence
sub-reads inside one Kinetic loop. Its very first pass through the loop is
written as a normal multi-row *results*-shaped section named e.g.
``"Read 1:450,490"`` (all wells, one implicit timepoint, no elapsed-time
value given anywhere in the file). From the second pass onward, each
sub-read's continuing series is written as a growing kinetic table under a
DIFFERENT, larger ordinal - e.g. ``"Read 2:450,490"`` - because the ordinal
is a file-global "which physical read operation is this" counter shared by
all three sub-reads, not a per-channel cycle counter. This parser ingests
ONLY the well-formed ``"Read N:<channel>"`` + ``Time`` running log (N >= 2)
for each channel; it deliberately DOES NOT ingest the ``"Read 1:<channel>"``
baseline snapshot, because the file gives no elapsed-time value for it and
inventing one (e.g. assuming t=0) would be a fabricated data point. This
means the emitted kinetic series for that file is missing its very first
timepoint; that omission is real and is reported in
``metadata.custom_info['baseline_reads_not_ingested']``.

--------------------------------------------------------------------------
Sentinel / non-numeric cell values
--------------------------------------------------------------------------
  ``""`` (empty)         -> None (well not read this pass / gap)
  ``OVRFLW``              -> None (detector overflow / saturation)
  ``?????``               -> None (Gen5's own "undefined" marker, seen in
                             calculated sections only in this corpus)
  ``<0.000`` / ``<X``     -> None (below standard-curve range; the ``<``
                             form only appears in calculated ``Conc``
                             sections in this corpus, which are skipped
                             outright, but is handled defensively)
  ``*0.356*``             -> 0.356 (Gen5 wraps a QC-flagged well in
                             asterisks; the flag itself has no field in
                             this schema, so the literal numeric value is
                             kept and the flag is dropped)

--------------------------------------------------------------------------
Deliberately unsupported (raise ValueError; NOT guessed at)
--------------------------------------------------------------------------
  - Multi-plate files (more than one ``Software Version`` header in the
    file, i.e. several plates concatenated in one export).
  - Area/well scans (``Absorbance Area Scan`` etc., detected via the
    ``Matrix Size:`` procedure-details line or an ``"X Read #"`` column
    header): a 2-D per-well (X, Y) intensity grid, which
    `MeasurementGroup` cannot express (it has exactly one 1-D `domain`).
  - A kinetic read with a companion ``"Blank <channel>"`` kinetic
    time-series (its own full ``Time`` table, not just a trailing-label
    row in an endpoint table): the reference corpus places this exact
    variant under ``exclude/`` for both its single- and multi-plate forms;
    this parser mirrors that boundary rather than second-guessing it, even
    though the primary (non-blank) channel would otherwise be parseable.
  - Sub-second kinetic intervals written ``MM:SS.ss`` (dispense-triggered
    "Neo" kinetic titrations): `_parse_elapsed_time` only accepts
    ``H:MM:SS`` and raises on the decimal-seconds form rather than
    silently truncating precision.
  - A run-start ``Time`` header value with no ``AM``/``PM`` marker: Gen5
    normally writes 12-hour time with an explicit meridiem
    (``"12:30:25 PM"``); a bare ``"12:30:00"`` is genuinely ambiguous
    between the two conventions and is rejected rather than guessed.
  - A file whose only data rows are Gen5 calculations (e.g. only
    ``"Blank X:Y"`` rows, no bare ``"X:Y"`` row ever present) raises
    "no raw measurement rows found", since every value in it would be a
    computed quantity, not a raw ADC reading.

Specification sources:
  No official Agilent/BioTek Gen5 file-format manual was retrieved this
  session (Agilent's Gen5 export-format documentation is not published as a
  freely retrievable spec sheet). This module's layout description was
  reverse-engineered directly from the 48 raw .txt/.csv export files in the
  corpus (`raw_data/agilent_gen5/`), cross-checked well-by-well against
  their sibling Allotrope Simple Model (ASM) JSON documents (produced by
  Benchling's `allotropy` open-source converter, MIT licensed - see
  `reference_implementations/agilent_gen5/` for the reference reader this
  module's section-splitting strategy was informed by, though the
  extraction logic below is an independent implementation against this
  package's own v2 columnar schema).
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from io import StringIO
from typing import Any

from labnexus_plate_parsers.schema import (
    AuxiliarySeries,
    DeviceControl,
    DeviceMetadata,
    Domain,
    ExperimentMetadata,
    ExperimentType,
    FileMetadata,
    InstrumentMetadata,
    Manufacturer,
    MeasurementGroup,
    MeasurementType,
    Quantity,
    SampleRole,
    ScanPosition,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_ROW_LETTER_RE = re.compile(r"^[A-Z]{1,2}$")
_WELL_RE = re.compile(r"^([A-Z]{1,2})(\d{1,2})$")
_TIME_HHMMSS_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})$")
_RUN_TIME_12H_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])\s*$"
)
_WAVELENGTHS_RE = re.compile(r"Wavelengths?:\s*([0-9.,\s]+)", re.IGNORECASE)
_PATHLENGTH_RE = re.compile(
    r"Pathlength Correction:\s*([\d.]+)\s*/\s*([\d.]+)", re.IGNORECASE
)
_ABS_AT_1CM_RE = re.compile(r"Absorbance at 1 cm:\s*([\d.]+)", re.IGNORECASE)
_MATRIX_SIZE_RE = re.compile(r"Matrix Size:\s*(\d+)\s*x\s*(\d+)", re.IGNORECASE)
_EXCITATION_RE = re.compile(r"Excitation:\s*([0-9./]+)", re.IGNORECASE)
_EMISSION_RE = re.compile(r"Emission:\s*([0-9./]+)", re.IGNORECASE)
_MEASUREMENTS_PER_POINT_RE = re.compile(
    r"Measurements/Data Point:\s*(\d+)", re.IGNORECASE
)
_READ_HEIGHT_RE = re.compile(r"Read Height:\s*([\d.]+)\s*mm", re.IGNORECASE)
_GAIN_RE = re.compile(r"Gain:\s*([\w.]+)", re.IGNORECASE)
_OPTICS_RE = re.compile(r"Optics:\s*(Top|Bottom)", re.IGNORECASE)
_INTEGRATION_TIME_RE = re.compile(
    r"Integration Time:\s*(\d+):(\d+(?:\.\d+)?)", re.IGNORECASE
)
_STEP_RE = re.compile(
    r"Start:\s*([\d.]+)\s*nm,\s*Stop:\s*([\d.]+)\s*nm,\s*Step:\s*([\d.]+)\s*nm",
    re.IGNORECASE,
)
_FIXED_EXCITATION_RE = re.compile(r"Fixed Excitation:\s*([0-9./]+)\s*nm", re.IGNORECASE)
_EM_SWEEP_RE = re.compile(
    r"Emission Start:\s*([0-9./]+)\s*nm,\s*Stop:\s*([\d.]+)\s*nm,\s*Step:\s*([\d.]+)\s*nm",
    re.IGNORECASE,
)
_FIXED_EMISSION_RE = re.compile(r"Fixed Emission:\s*([0-9./]+)\s*nm", re.IGNORECASE)
_EX_SWEEP_RE = re.compile(
    r"Excitation Start:\s*([0-9./]+)\s*nm,\s*Stop:\s*([\d.]+)\s*nm,\s*Step:\s*([\d.]+)\s*nm",
    re.IGNORECASE,
)
_WELL_COUNT_RE = re.compile(r"(\d+)\s*WELL", re.IGNORECASE)

_PLATE_SHAPES = {
    6: (2, 3),
    12: (3, 4),
    24: (4, 6),
    48: (6, 8),
    96: (8, 12),
    384: (16, 24),
    1536: (32, 48),
}

_SENTINEL_VALUES = {"", "OVRFLW", "?????", "N/A", "NAN", "NaN", "nan"}

# Trailing Results-row labels that are always Gen5-side calculations, not
# raw detector readings, regardless of read configuration.
_CALCULATED_EXACT_LABELS = {
    "Conc",
    "Conc/Dil",
    "[Concentration]",
    "Ratio",
    "DNA concentration ng/uL",
    "Normalized Data",
    "NormLum",
    "normDAPI",
    "normGFP",
    "meanNormDAPI",
    "meanNormGFP",
    "Well ID",
}
# Bracket qualifiers that mark a genuinely distinct RAW physical channel
# rather than a calculated statistic (pathlength test/reference wavelength,
# fluorescence-polarization parallel/perpendicular detector channels).
_RAW_BRACKET_QUALIFIERS = {"Test", "Ref", "Parallel", "Perpendicular"}
_BARE_RAW_LABELS = {"Lum", "Alpha"}

_TYPE_TO_MEASUREMENT: dict[str, MeasurementType] = {
    "absorbance": MeasurementType.ULTRAVIOLET_ABSORBANCE,
    "fluorescence": MeasurementType.FLUORESCENCE,
    "luminescence": MeasurementType.LUMINESCENCE,
    "alpha": MeasurementType.FLUORESCENCE,  # AlphaLISA: fluorescence-based
    "fp": MeasurementType.FLUORESCENCE,  # Fluorescence Polarization
}


# --------------------------------------------------------------------------- #
# Decoding / tokenizing
# --------------------------------------------------------------------------- #
def _decode_bytes(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _rows_from_tsv(text: str) -> list[list[str]]:
    if text.count("\r\n") > text.count("\n") - text.count("\r\n"):
        lines = text.split("\r\n")
    else:
        lines = text.split("\n")
    return [line.rstrip("\r").split("\t") for line in lines]


def _rows_from_csv(text: str) -> list[list[str]]:
    return [row for row in csv.reader(StringIO(text))]


def _is_blank_row(row: list[str]) -> bool:
    return all(field.strip() == "" for field in row)


def _get_sections(rows: list[list[str]]) -> list[tuple[str, list[list[str]]]]:
    """Split *rows* into blank-row-delimited (name, block) sections."""
    sections: list[tuple[str, list[list[str]]]] = []
    i, n = 0, len(rows)
    while i < n:
        if _is_blank_row(rows[i]):
            i += 1
            continue
        start = i
        while i < n and not _is_blank_row(rows[i]):
            i += 1
        block = rows[start:i]
        name = block[0][0].strip().rstrip(":")
        if name == "" and len(block[0]) > 1 and block[0][1].strip() == "Time":
            # The comma-delimited (CSV) export dialect prepends one extra
            # empty field to every row of a kinetic 'Time' table (the
            # placeholder that would otherwise hold a plate row-letter, for
            # a table shape that doesn't have one) - not present in the
            # tab-delimited dialect. Strip it so both dialects share one
            # extraction code path.
            block = [row[1:] for row in block]
            name = "Time"
        sections.append((name, block))
    return sections


# --------------------------------------------------------------------------- #
# Value parsing
# --------------------------------------------------------------------------- #
def _parse_value(raw: str) -> float | None:
    s = raw.strip()
    if s in _SENTINEL_VALUES:
        return None
    s = s.strip("*")  # QC-flag asterisks, e.g. "*0.356*"
    s = s.lstrip("<>")  # below/above standard-curve-range markers
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_elapsed_time(raw: str) -> float | None:
    """'H:MM:SS' -> seconds. Returns None if not exactly that shape."""
    m = _TIME_HHMMSS_RE.match(raw.strip())
    if not m:
        return None
    h, mnt, s = (int(x) for x in m.groups())
    return float(h * 3600 + mnt * 60 + s)


def _parse_run_datetime(date_str: str, time_str: str) -> dt.datetime | None:
    """'9/15/2023' + '12:30:00 PM' -> datetime. Raises on an ambiguous
    (no AM/PM) time field rather than guessing 12h vs 24h."""
    date_str = date_str.strip()
    time_str = time_str.strip()
    if not date_str or not time_str:
        return None
    if not _RUN_TIME_12H_RE.match(time_str):
        raise ValueError(
            f"Run-start Time field {time_str!r} has no AM/PM marker; "
            "12-hour vs 24-hour convention is ambiguous and will not be "
            "guessed."
        )
    for date_fmt in ("%m/%d/%Y", "%m/%d/%y"):
        for time_fmt in ("%I:%M:%S %p", "%I:%M %p"):
            try:
                d = dt.datetime.strptime(date_str, date_fmt)
                t = dt.datetime.strptime(time_str.upper(), time_fmt)
                return d.replace(hour=t.hour, minute=t.minute, second=t.second)
            except ValueError:
                continue
    return None


def _well_sort_key(well: str) -> tuple[int, int]:
    m = _WELL_RE.match(well)
    if not m:
        return (999, 999)
    letters, num = m.groups()
    row_idx = 0
    for ch in letters:
        row_idx = row_idx * 26 + (ord(ch) - ord("A") + 1)
    return (row_idx, int(num))


# --------------------------------------------------------------------------- #
# Results-row label classification: raw detector reading vs. Gen5 calculation
# --------------------------------------------------------------------------- #
def _classify_label(label: str) -> str:
    """Return 'raw', 'calculated', or 'unknown' for a Results trailing label."""
    label = label.strip()
    if label in _CALCULATED_EXACT_LABELS:
        return "calculated"
    if label.startswith("Blank "):
        return "calculated"
    if label.startswith("Mean "):
        return "calculated"
    if label.startswith("Ratio "):
        return "calculated"
    if "[" in label and label.endswith("]"):
        qualifier = label[label.rfind("[") + 1 : -1]
        return "raw" if qualifier in _RAW_BRACKET_QUALIFIERS else "calculated"
    if ":" in label:
        channel_key = label.split(":", 1)[1].strip()
        if channel_key in ("Pathlength", "Conc", "Conc/Dil", "Ratio"):
            # e.g. "260:Pathlength" - Gen5's own derived pathlength-in-cm
            # value from the Test/Ref pair, not a raw absorbance reading.
            return "calculated"
        return "raw"
    if re.match(r"^\d+(\.\d+)?$", label):
        return "raw"
    if re.match(r"^\d+(/\d+)?(,\d+(/\d+)?)?$", label):
        return "raw"
    if label in _BARE_RAW_LABELS:
        return "raw"
    return "unknown"


_EX_EM_RE = re.compile(
    r"^(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?,(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?$"
)
_SINGLE_WL_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?$")
_BRACKET_SUFFIX_RE = re.compile(r"^(.*?)\s*\[(\w+)\]$")


def _label_channel_key(label: str) -> str:
    """The suffix identifying which physical channel a raw label names,
    with any read-name prefix (before the first ':') stripped."""
    return label.split(":", 1)[1].strip() if ":" in label else label.strip()


def _parse_channel_wavelengths(
    channel_key: str,
) -> tuple[str, float | None, float | None, float | None, float | None]:
    """Parse a raw channel's key (post read-name colon) into
    (qualifier, wavelength_or_excitation, excitation_bw, emission, emission_bw).

    `qualifier` is '' or one of the _RAW_BRACKET_QUALIFIERS. For a plain
    single wavelength (absorbance, or emission-only fluorescence/
    luminescence) the value comes back as `wavelength_or_excitation` with
    `emission` left None; callers pick the right schema field to put it in
    based on the read's measurement_type.
    """
    qualifier = ""
    m = _BRACKET_SUFFIX_RE.match(channel_key)
    if m:
        channel_key, qualifier = m.group(1).strip(), m.group(2)

    m = _EX_EM_RE.match(channel_key)
    if m:
        ex, exbw, em, embw = m.groups()
        return (
            qualifier,
            float(ex),
            float(exbw) if exbw else None,
            float(em),
            float(embw) if embw else None,
        )
    m = _SINGLE_WL_RE.match(channel_key)
    if m:
        wl, bw = m.groups()
        return (qualifier, float(wl), float(bw) if bw else None, None, None)
    return (qualifier, None, None, None, None)


# --------------------------------------------------------------------------- #
# Procedure Details: read-block extraction
# --------------------------------------------------------------------------- #
class _ReadBlock:
    def __init__(self, name: str, lines: list[str], is_kinetic: bool) -> None:
        self.name = name
        self.lines = lines  # detail text, one string per detail row
        self.is_kinetic = is_kinetic
        # Usually the Read row's value is a distinct name (e.g. "DAPI/GFP")
        # and the read TYPE ("Fluorescence Endpoint") is a separate detail
        # line right after it. Some files (e.g. the Synergy "Fibrillation"
        # kinetic example) skip the separate name and put the type keyword
        # directly as the Read row's value instead - include `name` in the
        # scanned text so that case is still recognized.
        text = name + " " + " ".join(lines)
        low = text.lower()
        if "alpha" in low:
            self.measurement_key = "alpha"
        elif "luminescence" in low:
            self.measurement_key = "luminescence"
        elif "fluorescence" in low:
            self.measurement_key = "fluorescence"
        elif "absorbance" in low:
            self.measurement_key = "absorbance"
        else:
            self.measurement_key = None
        self.is_spectrum = "spectrum" in low
        self.is_area_scan = "area scan" in low or bool(_MATRIX_SIZE_RE.search(text))

        self.wavelengths: list[float] = []
        m = _WAVELENGTHS_RE.search(text)
        if m:
            self.wavelengths = [
                float(w) for w in re.split(r"[,\s]+", m.group(1).strip()) if w
            ]

        self.pathlength_test_ref: tuple[float, float] | None = None
        m = _PATHLENGTH_RE.search(text)
        if m:
            self.pathlength_test_ref = (float(m.group(1)), float(m.group(2)))
        m = _ABS_AT_1CM_RE.search(text)
        self.absorbance_at_1cm = float(m.group(1)) if m else None

        self.number_of_averages: int | None = None
        m = _MEASUREMENTS_PER_POINT_RE.search(text)
        if m:
            self.number_of_averages = int(m.group(1))

        self.detector_distance_mm: float | None = None
        m = _READ_HEIGHT_RE.search(text)
        if m:
            self.detector_distance_mm = float(m.group(1))

        self.scan_position: str | None = None
        m = _OPTICS_RE.search(text)
        if m:
            self.scan_position = m.group(1).capitalize()

        self.detector_gain: str | None = None
        m = _GAIN_RE.search(text)
        if m:
            self.detector_gain = m.group(1)

        self.integration_time_s: float | None = None
        m = _INTEGRATION_TIME_RE.search(text)
        if m:
            self.integration_time_s = float(m.group(1)) * 60 + float(m.group(2))

        # Spectrum sweep parameters (absorbance spectrum: single Start/Stop/
        # Step; fluorescence/luminescence spectrum: one side "Fixed", the
        # other side swept with its own Start/Stop/Step).
        self.abs_sweep: tuple[float, float, float] | None = None
        m = _STEP_RE.search(text)
        if m:
            self.abs_sweep = tuple(float(x) for x in m.groups())  # type: ignore[assignment]

        self.fixed_excitation: float | None = None
        m = _FIXED_EXCITATION_RE.search(text)
        if m:
            self.fixed_excitation = float(m.group(1).split("/")[0])
        self.fixed_emission: float | None = None
        m = _FIXED_EMISSION_RE.search(text)
        if m:
            self.fixed_emission = float(m.group(1).split("/")[0])
        self.em_sweep: tuple[float, float, float] | None = None
        m = _EM_SWEEP_RE.search(text)
        if m:
            self.em_sweep = tuple(
                float(x.split("/")[0]) for x in m.groups()
            )  # type: ignore[assignment]
        self.ex_sweep: tuple[float, float, float] | None = None
        m = _EX_SWEEP_RE.search(text)
        if m:
            self.ex_sweep = tuple(
                float(x.split("/")[0]) for x in m.groups()
            )  # type: ignore[assignment]


def _extract_read_blocks(procedure_rows: list[list[str]]) -> list[_ReadBlock]:
    """Walk the Procedure Details section, splitting it into one _ReadBlock
    per top-level 'Read\t<name>' row. Kinetic wrapper rows (Start/End
    Kinetic, Shake, Dispense, ...) do not start a new block; only another
    'Read' row (or end of section) closes the current one."""
    blocks: list[_ReadBlock] = []
    kinetic_depth = 0
    current_name: str | None = None
    current_lines: list[str] = []
    current_is_kinetic = False

    def flush() -> None:
        if current_name is not None:
            blocks.append(_ReadBlock(current_name, list(current_lines), current_is_kinetic))

    for row in procedure_rows:
        first = row[0].strip()
        rest = row[1].strip() if len(row) > 1 else ""
        if first == "Start Kinetic":
            kinetic_depth += 1
            continue
        if first == "End Kinetic":
            kinetic_depth = max(0, kinetic_depth - 1)
            continue
        if first == "Read" and rest:
            flush()
            current_name = rest
            current_lines = []
            current_is_kinetic = kinetic_depth > 0
            continue
        if current_name is not None and rest:
            current_lines.append(rest)
    flush()
    return blocks


# --------------------------------------------------------------------------- #
# Layout section
# --------------------------------------------------------------------------- #
_ROLE_PREFIXES = (
    ("BLK", SampleRole.BLANK),
    ("BLANK", SampleRole.BLANK),
    ("STD", SampleRole.STANDARD),
    ("POS", SampleRole.CONTROL),
    ("NEG", SampleRole.CONTROL),
    ("CTRL", SampleRole.CONTROL),
    ("CONTROL", SampleRole.CONTROL),
    ("SPL", SampleRole.SAMPLE),
    ("SAMPLE", SampleRole.SAMPLE),
)


def _infer_sample_role(sample_id: str) -> SampleRole:
    """Best-effort role inference from Gen5's own default ID prefixes
    (SPL#/STD#/BLK/POS/NEG). This is a naming CONVENTION, not something
    Gen5 tags explicitly - unrecognized prefixes default to UNKNOWN rather
    than being guessed."""
    upper = sample_id.upper()
    for prefix, role in _ROLE_PREFIXES:
        if upper.startswith(prefix):
            return role
    return SampleRole.UNKNOWN


def _grid_extent(rows: list[list[str]]) -> tuple[int, int]:
    """Row-letter / column-number extent of a Layout- or Results-shaped
    table's header+data, i.e. the plate's physical size regardless of
    which wells actually carry data."""
    max_col = 0
    for cell in rows[0][1:]:
        cell = cell.strip()
        if cell.isdigit():
            max_col = max(max_col, int(cell))
    max_row = 0
    for row in rows[1:]:
        first = row[0].strip()
        if _ROW_LETTER_RE.match(first):
            idx = 0
            for ch in first:
                idx = idx * 26 + (ord(ch) - ord("A") + 1)
            max_row = max(max_row, idx)
    return max_row, max_col


def _parse_layout(block: list[list[str]]) -> dict[str, str]:
    """well -> sample_identifier, from a Layout section. Skips the
    'Conc/Dil' sub-rows (well-level concentration metadata, not a sample
    id) and the numeric header row."""
    well_ids: dict[str, str] = {}
    header, data_rows = _header_and_data(block)
    col_numbers = [c.strip() for c in header[1:]]
    current_row_letter = None
    for row in data_rows:
        first = row[0].strip()
        tail = row[-1].strip() if row else ""
        if tail == "Conc/Dil":
            continue  # concentration/dilution sub-row, not a sample id row
        if _ROW_LETTER_RE.match(first):
            current_row_letter = first
        if current_row_letter is None:
            continue
        for col, val in zip(col_numbers, row[1:]):
            val = val.strip()
            if not col.isdigit() or not val:
                continue
            well_ids[f"{current_row_letter}{col}"] = val
    return well_ids


# --------------------------------------------------------------------------- #
# A section's first row is its NAME. Gen5 sometimes writes that name as a
# bare single-field label with the real header on the next row (e.g. the
# "Results" / "660" / "Lum" tables), and sometimes the name row doubles as
# the header itself (e.g. "Wavelength\tA1\tA2\t..."). This splits the two
# cases into a uniform (header, data_rows) so downstream shape-detection
# never has to special-case which one it got.
# --------------------------------------------------------------------------- #
def _header_and_data(
    block: list[list[str]],
) -> tuple[list[str], list[list[str]]]:
    first = block[0]
    if any(f.strip() for f in first[1:]):
        return first, block[1:]
    if len(block) > 1:
        return block[1], block[2:]
    return first, []


# --------------------------------------------------------------------------- #
# Wide "results" table: header row of column numbers, trailing-label rows
# --------------------------------------------------------------------------- #
def _is_results_shaped(block: list[list[str]]) -> bool:
    header, data = _header_and_data(block)
    if not data:
        return False
    if header[0].strip() != "":
        return False
    numeric_cols = [c.strip() for c in header[1:] if c.strip()]
    if not numeric_cols or not all(c.isdigit() for c in numeric_cols):
        return False
    return _ROW_LETTER_RE.match(data[0][0].strip()) is not None


def _extract_result_channels(
    block: list[list[str]],
) -> dict[str, dict[str, float | None]]:
    """label -> {well: value} for every trailing-label row in a results-
    shaped block, regardless of classification (caller filters raw vs
    calculated)."""
    header, data_rows = _header_and_data(block)
    col_numbers = [c.strip() for c in header[1:]]
    channels: dict[str, dict[str, float | None]] = {}
    current_row_letter = None
    for row in data_rows:
        first = row[0].strip()
        if _ROW_LETTER_RE.match(first):
            current_row_letter = first
        if current_row_letter is None or len(row) < 2:
            continue
        label = row[-1].strip()
        if not label:
            continue
        values = row[1:-1]
        well_values = channels.setdefault(label, {})
        for col, val in zip(col_numbers, values):
            if not col.isdigit():
                continue
            well = f"{current_row_letter}{col}"
            well_values[well] = _parse_value(val)
    return channels


# --------------------------------------------------------------------------- #
# Spectral table: header row is "Wavelength", <well1>, <well2>, ...
# --------------------------------------------------------------------------- #
def _is_spectral_shaped(block: list[list[str]]) -> bool:
    header, data = _header_and_data(block)
    return header[0].strip() == "Wavelength" and bool(data)


def _extract_spectral_table(
    block: list[list[str]],
) -> tuple[list[float], dict[str, list[float | None]]]:
    header, data_rows = _header_and_data(block)
    wells = [c.strip() for c in header[1:] if c.strip()]
    wavelengths: list[float] = []
    series: dict[str, list[float | None]] = {w: [] for w in wells}
    for row in data_rows:
        wl = _parse_value(row[0])
        if wl is None:
            continue
        wavelengths.append(wl)
        for well, val in zip(wells, row[1:]):
            series[well].append(_parse_value(val))
    return wavelengths, series


# --------------------------------------------------------------------------- #
# Kinetic time table: "Time", ["T<label>"], <well1>, <well2>, ...
# --------------------------------------------------------------------------- #
def _extract_kinetic_table(
    block: list[list[str]],
) -> tuple[list[float], dict[str, list[float | None]], list[float | None] | None]:
    """Returns (elapsed_times, {well: values}, temperatures_or_None).
    Drops trailing rows that are entirely unfilled (elapsed_time
    '0:00:00' padding for kinetic cycles the run had not reached yet when
    the file was exported)."""
    header = block[0]
    has_temp_col = len(header) > 1 and not _WELL_RE.match(header[1].strip())
    well_cols = header[2:] if has_temp_col else header[1:]
    wells = [c.strip() for c in well_cols]

    raw_rows: list[tuple[str, str | None, list[str]]] = []
    for row in block[1:]:
        time_field = row[0]
        if has_temp_col:
            temp_field: str | None = row[1] if len(row) > 1 else ""
            value_fields = row[2:]
        else:
            temp_field = None
            value_fields = row[1:]
        raw_rows.append((time_field, temp_field, value_fields))

    # Drop unfilled trailing (not-yet-run) cycles.
    while raw_rows:
        time_field, temp_field, value_fields = raw_rows[-1]
        all_empty = all(v.strip() == "" for v in value_fields) and (
            temp_field is None or temp_field.strip() == ""
        )
        if all_empty and time_field.strip() == "0:00:00":
            raw_rows.pop()
        else:
            break

    times: list[float] = []
    series: dict[str, list[float | None]] = {w: [] for w in wells}
    temps: list[float | None] = [] if has_temp_col else None  # type: ignore[assignment]
    for time_field, temp_field, value_fields in raw_rows:
        t = _parse_elapsed_time(time_field)
        if t is None:
            raise ValueError(
                f"Unsupported kinetic elapsed-time format {time_field!r} "
                "(expected 'H:MM:SS'; sub-second 'MM:SS.ss' dispense-"
                "triggered kinetics are not parsed by this version)."
            )
        times.append(t)
        if has_temp_col:
            temps.append(_parse_value(temp_field or ""))
        for well, val in zip(wells, value_fields):
            series[well].append(_parse_value(val))
    return times, series, temps


# --------------------------------------------------------------------------- #
# Read-block <-> channel-label association and DeviceControl construction
# --------------------------------------------------------------------------- #
def _find_read_block(
    label: str, read_blocks: list[_ReadBlock]
) -> _ReadBlock | None:
    prefix = label.split(":", 1)[0].strip() if ":" in label else None
    if prefix:
        for rb in read_blocks:
            if rb.name == prefix:
                return rb
    if len(read_blocks) == 1:
        return read_blocks[0]
    # Best-effort numeric match against each block's configured wavelengths.
    _, w1, _, w2, _ = _parse_channel_wavelengths(_label_channel_key(label))
    for rb in read_blocks:
        if w1 is not None and w1 in rb.wavelengths:
            return rb
    return read_blocks[0] if read_blocks else None


def _build_device_control(
    label: str, rb: _ReadBlock | None, notes: list[str]
) -> tuple[DeviceControl, dict[str, Any]]:
    channel_key = _label_channel_key(label)
    qualifier, v1, bw1, v2, bw2 = _parse_channel_wavelengths(channel_key)
    measurement_key = rb.measurement_key if rb else None
    if measurement_key is None:
        # Bare "Lum"/"Alpha" labels with no matched read block context.
        measurement_key = (
            "luminescence" if channel_key in ("Lum",) else
            "alpha" if channel_key in ("Alpha",) else "absorbance"
        )
    measurement_type = _TYPE_TO_MEASUREMENT.get(
        measurement_key, MeasurementType.ULTRAVIOLET_ABSORBANCE
    )

    detector_wavelength = excitation_wavelength = emission_wavelength = None
    detector_bandwidth = excitation_bandwidth = None
    pathlength_corrected = None
    extra_info: dict[str, Any] = {}

    if measurement_key == "absorbance":
        detector_wavelength = v1
        if qualifier in ("Test", "Ref"):
            # These ARE the pathlength-measurement channels themselves.
            # The primary wavelength channels of the same read (260/280/230
            # in the corpus example) are NOT pathlength-corrected in the raw
            # file - Gen5 only applies the correction in a separate
            # calculated 'Corrected [Blank ...]' row, which this parser
            # already excludes as calculated (see module docstring).
            pathlength_corrected = True
            extra_info["pathlength_role"] = qualifier.lower()
            if rb and rb.absorbance_at_1cm is not None:
                extra_info["absorbance_at_1cm_reference"] = rb.absorbance_at_1cm
    elif measurement_key in ("fluorescence", "alpha"):
        if v2 is not None:
            excitation_wavelength, excitation_bandwidth = v1, bw1
            emission_wavelength, detector_bandwidth = v2, bw2
        else:
            emission_wavelength, detector_bandwidth = v1, bw1
        if qualifier in ("Parallel", "Perpendicular"):
            extra_info["polarization_direction"] = qualifier
    elif measurement_key == "luminescence":
        emission_wavelength, detector_bandwidth = v1, bw1

    number_of_averages = rb.number_of_averages if rb else None
    detector_distance = (
        Quantity(value=rb.detector_distance_mm, unit="mm")
        if rb and rb.detector_distance_mm is not None
        else None
    )
    scan_position = None
    if rb and rb.scan_position:
        try:
            scan_position = ScanPosition(rb.scan_position.lower())
        except ValueError:
            pass
    integration_time = (
        Quantity(value=rb.integration_time_s, unit="s")
        if rb and rb.integration_time_s is not None
        else None
    )

    dc = DeviceControl(
        measurement_type=measurement_type,
        detector_wavelength=(
            Quantity(value=detector_wavelength, unit="nm")
            if detector_wavelength is not None
            else None
        ),
        excitation_wavelength=(
            Quantity(value=excitation_wavelength, unit="nm")
            if excitation_wavelength is not None
            else None
        ),
        emission_wavelength=(
            Quantity(value=emission_wavelength, unit="nm")
            if emission_wavelength is not None
            else None
        ),
        detector_bandwidth=(
            Quantity(value=detector_bandwidth, unit="nm")
            if detector_bandwidth is not None
            else None
        ),
        excitation_bandwidth=(
            Quantity(value=excitation_bandwidth, unit="nm")
            if excitation_bandwidth is not None
            else None
        ),
        scan_position=scan_position,
        number_of_averages=number_of_averages,
        detector_gain=rb.detector_gain if rb else None,
        integration_time=integration_time,
        detector_distance=detector_distance,
        pathlength_corrected=pathlength_corrected,
    )
    return dc, extra_info


def _measure_unit_for(measurement_key: str | None) -> str:
    return {
        "absorbance": "AU",
        "fluorescence": "RFU",
        "alpha": "RFU",
        "luminescence": "RLU",
    }.get(measurement_key or "absorbance", "AU")


_READ_N_LABEL_RE = re.compile(r"^Read \d+:.+$")
_HEADER_KEYS = {
    "Software Version",
    "Experiment File Path",
    "Protocol File Path",
    "Plate Number",
    "Date",
    "Time",
    "Reader Type",
    "Reader Serial Number",
    "Reading Type",
    "User Name",
}
_KNOWN_NON_DATA_SECTIONS = {
    "Curve Fitting Results",
    "Curve Name",
    "StdCurve Fitting Results",
    "Conc",
    "X Read #",
}


def _row_value(row: list[str]) -> str:
    return row[1].strip() if len(row) > 1 else ""


def _parse_rows(
    rows: list[list[str]], file_name: str, raw_file_format: str
) -> UnifiedPlateReaderOutput:
    sections = _get_sections(rows)

    n_software_version = sum(1 for name, _ in sections if name == "Software Version")
    if n_software_version == 0:
        raise ValueError(
            "Not a recognizable Agilent BioTek Gen5 export: no 'Software "
            "Version' header row found."
        )
    if n_software_version > 1:
        raise ValueError(
            "Multi-plate Gen5 export (multiple 'Software Version' headers "
            "in one file) is not supported by this parser; split the file "
            "into one plate per export first."
        )

    header: dict[str, str] = {}
    procedure_rows: list[list[str]] = []
    layout_wells: dict[str, str] = {}
    actual_temperatures: list[float | None] = []
    all_wells: set[str] = set()

    read_blocks: list[_ReadBlock] = []
    channel_dc_cache: dict[str, tuple[DeviceControl, dict[str, Any]]] = {}
    channel_measure_key_cache: dict[str, str | None] = {}

    groups: list[MeasurementGroup] = []
    notes: list[str] = []
    unrecognized_labels: set[str] = set()
    baseline_reads_skipped: list[str] = []

    pending_kinetic_label: str | None = None

    channel_extra_info: dict[str, dict[str, Any]] = {}

    def resolve(label: str) -> tuple[DeviceControl, dict[str, Any], str | None]:
        if label not in channel_dc_cache:
            rb = _find_read_block(label, read_blocks)
            dc, extra = _build_device_control(label, rb, notes)
            channel_dc_cache[label] = (dc, extra)
            channel_measure_key_cache[label] = rb.measurement_key if rb else None
            if extra:
                channel_extra_info[label] = extra
        dc, extra = channel_dc_cache[label]
        return dc, extra, channel_measure_key_cache[label]

    seen_procedure_details = False
    section_idx = 0
    while section_idx < len(sections):
        name, block = sections[section_idx]
        section_idx += 1

        if name in _HEADER_KEYS and not seen_procedure_details:
            # Gen5 packs several key/value header rows into one blank-
            # delimited block (e.g. "Plate Number"/"Date"/"Time"/"Reader
            # Type:"/... all run together with no blank line between
            # them); capture every row in the block, not just block[0].
            for row in block:
                key = row[0].strip().rstrip(":")
                if key:
                    header[key] = _row_value(row)
            continue
        if name == "Procedure Details":
            seen_procedure_details = True
            # Gen5 puts a blank row right after the "Procedure Details"
            # title, so the body is a SEPARATE blank-delimited section
            # (named after its own first field, e.g. "Plate Type") that
            # must be merged in here rather than treated as its own thing.
            if len(block) > 1:
                procedure_rows = block[1:]
            elif section_idx < len(sections):
                procedure_rows = sections[section_idx][1]
                section_idx += 1
            else:
                procedure_rows = []
            for row in procedure_rows:
                if row[0].strip() == "Plate Type":
                    header["Plate Type"] = _row_value(row)
                    break
            read_blocks = _extract_read_blocks(procedure_rows)
            for rb in read_blocks:
                if rb.is_area_scan:
                    raise ValueError(
                        f"Read '{rb.name}' is an Area/Well Scan (2-D per-well "
                        "X/Y intensity grid). This schema's MeasurementGroup "
                        "has exactly one 1-D domain and cannot express a scan "
                        "grid without distorting it; area scans are not "
                        "supported by this parser."
                    )
            pending_kinetic_label = None
            continue
        if name == "Layout":
            layout_wells = _parse_layout(block)
            all_wells.update(layout_wells)
            pending_kinetic_label = None
            continue
        if name == "Actual Temperature":
            actual_temperatures.append(_parse_value(_row_value(block[0])))
            pending_kinetic_label = None
            continue
        if name in _KNOWN_NON_DATA_SECTIONS:
            pending_kinetic_label = None
            continue

        if name == "Time" and pending_kinetic_label is not None:
            label = pending_kinetic_label
            pending_kinetic_label = None
            classification = _classify_label(label)
            if classification == "calculated":
                raise ValueError(
                    f"Kinetic channel '{label}' is a Gen5-calculated "
                    "blank-subtraction time series, not a raw detector "
                    "reading; kinetic runs carrying a companion 'Blank' "
                    "channel are not supported by this parser."
                )
            if classification == "unknown":
                notes.append(
                    f"Unrecognized kinetic channel label {label!r}; skipped."
                )
                unrecognized_labels.add(label)
                continue
            times, series, temps = _extract_kinetic_table(block)
            if not times:
                continue
            dc, extra, measure_key = resolve(label)
            well_series = [
                Series(location=w, values=vals)
                for w, vals in series.items()
                if any(v is not None for v in vals)
            ]
            if not well_series:
                continue
            all_wells.update(series.keys())
            auxiliary = []
            if temps is not None and any(t is not None for t in temps):
                auxiliary.append(
                    AuxiliarySeries(name="temperature", unit="C", values=temps)
                )
            groups.append(
                MeasurementGroup(
                    device_control=dc,
                    measure_unit=_measure_unit_for(measure_key),
                    domain=Domain(name="elapsed time", unit="s", values=times),
                    series=well_series,
                    auxiliary=auxiliary,
                )
            )
            continue
        pending_kinetic_label = None

        if _READ_N_LABEL_RE.match(name) and _is_results_shaped(block):
            # Split first-reading baseline snapshot of a multi-sub-read
            # kinetic file (see module docstring quirk section) - the file
            # gives no elapsed-time value for it, so it is deliberately not
            # ingested rather than guessing t=0.
            baseline_reads_skipped.append(name)
            continue

        if _is_spectral_shaped(block):
            wavelengths, series = _extract_spectral_table(block)
            well_series = [
                Series(location=w, values=vals)
                for w, vals in series.items()
                if any(v is not None for v in vals)
            ]
            if not wavelengths or not well_series:
                continue
            all_wells.update(series.keys())
            # Owning read block: the one flagged as a spectrum read.
            rb = next((r for r in read_blocks if r.is_spectrum), None)
            measure_key = rb.measurement_key if rb else None
            measurement_type = _TYPE_TO_MEASUREMENT.get(
                measure_key or "absorbance", MeasurementType.ULTRAVIOLET_ABSORBANCE
            )
            excitation_wavelength = emission_wavelength = None
            if rb and rb.fixed_excitation is not None:
                excitation_wavelength = Quantity(value=rb.fixed_excitation, unit="nm")
            if rb and rb.fixed_emission is not None:
                emission_wavelength = Quantity(value=rb.fixed_emission, unit="nm")
            dc = DeviceControl(
                measurement_type=measurement_type,
                excitation_wavelength=excitation_wavelength,
                emission_wavelength=emission_wavelength,
                number_of_averages=rb.number_of_averages if rb else None,
                detector_gain=rb.detector_gain if rb else None,
                integration_time=(
                    Quantity(value=rb.integration_time_s, unit="s")
                    if rb and rb.integration_time_s is not None
                    else None
                ),
                detector_distance=(
                    Quantity(value=rb.detector_distance_mm, unit="mm")
                    if rb and rb.detector_distance_mm is not None
                    else None
                ),
            )
            groups.append(
                MeasurementGroup(
                    device_control=dc,
                    measure_unit=_measure_unit_for(measure_key),
                    domain=Domain(name="wavelength", unit="nm", values=wavelengths),
                    series=well_series,
                )
            )
            continue

        if _is_results_shaped(block):
            channels = _extract_result_channels(block)
            for label, well_values in channels.items():
                classification = _classify_label(label)
                if classification == "calculated":
                    continue
                if classification == "unknown":
                    notes.append(f"Unrecognized results label {label!r}; skipped.")
                    unrecognized_labels.add(label)
                    continue
                well_series = [
                    Series(location=w, value=v)
                    for w, v in well_values.items()
                    if v is not None
                ]
                if not well_series:
                    continue
                all_wells.update(well_values.keys())
                dc, extra, measure_key = resolve(label)
                groups.append(
                    MeasurementGroup(
                        device_control=dc,
                        measure_unit=_measure_unit_for(measure_key),
                        series=well_series,
                    )
                )
            continue

        if len(block) == 1 and block[0][0].strip() and not any(
            f.strip() for f in block[0][1:]
        ):
            # Single-field row: candidate label for a following 'Time'
            # kinetic table.
            pending_kinetic_label = block[0][0].strip()
            continue

        notes.append(f"Unrecognized section {name!r}; skipped.")

    if not groups:
        raise ValueError(
            "No raw measurement data found in this file (only calculated/"
            "derived values, or no recognizable data section at all)."
        )

    run_dt = _parse_run_datetime(header.get("Date", ""), header.get("Time", ""))

    well_count = None
    plate_rows = plate_cols = None
    if all_wells:
        max_row_idx = 0
        max_col = 0
        for w in all_wells:
            mm = _WELL_RE.match(w)
            if not mm:
                continue
            letters, num = mm.groups()
            idx = 0
            for ch in letters:
                idx = idx * 26 + (ord(ch) - ord("A") + 1)
            max_row_idx = max(max_row_idx, idx)
            max_col = max(max_col, int(num))
        if max_row_idx and max_col:
            plate_rows, plate_cols = max_row_idx, max_col
            well_count = plate_rows * plate_cols
    if well_count is None:
        m = _WELL_COUNT_RE.search(header.get("Plate Type", ""))
        if m:
            declared = int(m.group(1))
            if declared in _PLATE_SHAPES:
                plate_rows, plate_cols = _PLATE_SHAPES[declared]
                well_count = declared

    software_version = header.get("Software Version") or None
    reader_type = header.get("Reader Type") or None
    experiment_type = ExperimentType.KINETIC if any(
        g.domain is not None and g.domain.name == "elapsed time" for g in groups
    ) else (
        ExperimentType.SPECTRUM
        if any(g.domain is not None and g.domain.name == "wavelength" for g in groups)
        else ExperimentType.ENDPOINT
    )

    sample_series_meta: dict[str, tuple[str | None, SampleRole | None]] = {}
    for well, sid in layout_wells.items():
        sample_series_meta[well] = (sid, _infer_sample_role(sid))
    for group in groups:
        new_series = []
        for s in group.series:
            sid, role = sample_series_meta.get(s.location, (None, None))
            if sid is not None:
                s = s.model_copy(update={"sample_identifier": sid, "sample_role": role})
            new_series.append(s)
        group.series = new_series

    custom_info: dict[str, Any] = {
        "reading_type": header.get("Reading Type") or None,
        "actual_temperature_readings": actual_temperatures or None,
        "software_version": software_version,
    }
    if baseline_reads_skipped:
        custom_info["baseline_reads_not_ingested"] = baseline_reads_skipped
    if unrecognized_labels:
        custom_info["unrecognized_result_labels"] = sorted(unrecognized_labels)
    if layout_wells:
        custom_info["layout_sample_ids"] = layout_wells
    if channel_extra_info:
        custom_info["channel_details"] = channel_extra_info
    custom_info = {k: v for k, v in custom_info.items() if v is not None}

    if well_count is not None:
        for group in groups:
            group.plate_well_count = well_count

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=raw_file_format,
            original_file_path=header.get("Experiment File Path") or None,
        ),
        software=SoftwareMetadata(
            software_name="Gen5", software_version=software_version
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.AGILENT_BIOTEK,
            model_number=reader_type,
            equipment_serial_number=header.get("Reader Serial Number") or None,
            supported_measurement_types=sorted(
                {g.device_control.measurement_type for g in groups}, key=str
            ),
        ),
        experiment=ExperimentMetadata(
            experiment_type=experiment_type,
            protocol_name=header.get("Protocol File Path") or None,
            measurement_time=run_dt,
            container_type=(f"{well_count} well plate" if well_count else None),
            well_count=well_count,
            plate_layout_rows=plate_rows,
            plate_layout_columns=plate_cols,
        ),
        custom_info=custom_info,
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def parse_agilent_gen5_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Parse a Gen5 tab-delimited .txt export into UnifiedPlateReaderOutput."""
    raw = file.read() if hasattr(file, "read") else bytes(file)
    text = _decode_bytes(raw)
    rows = _rows_from_tsv(text)
    return _parse_rows(rows, file_name, raw_file_format="txt")


def parse_agilent_gen5_csv_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Parse a Gen5 comma-delimited (RFC-4180) .csv export - same section
    layout as the .txt dialect, tokenised through `csv.reader` instead of a
    plain tab-split so quoted fields with embedded commas parse correctly."""
    raw = file.read() if hasattr(file, "read") else bytes(file)
    text = _decode_bytes(raw)
    rows = _rows_from_csv(text)
    return _parse_rows(rows, file_name, raw_file_format="csv")
