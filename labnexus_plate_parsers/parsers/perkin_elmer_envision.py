r"""Parser: PerkinElmer (Revvity) EnVision Workstation CSV export -> UnifiedPlateReaderOutput.

The EnVision Workstation ("EnVision Manager") writes one CSV per assay run when
the protocol's *Auto export parameters* select ``Export format = Plate`` or
``Plate2``. Both dialects are handled here; they differ only in whether the
per-plate result grids carry a row/column header (see "Result grid" below).

File-level conventions
----------------------
* Delimiter: ``,`` (the *Field separator to use* protocol field says ``System``;
  a comma-separated system locale is what the format assumes and what every
  file in our corpus uses). Values are plain ASCII; decimal point is ``.``
  (no European-comma dialect has been observed for this vendor).
* Encoding: single-byte Windows (cp1252). Every corpus file is pure ASCII, so
  cp1252 is a safe superset; decoding is done with ``errors="replace"``.
* Line endings: CRLF *or* LF - both occur in real exports (the same software
  version writes either depending on the export path), so lines are split with
  ``str.splitlines()`` and never on a literal ``\r\n``.
* Records are grouped into *sections*. A section is introduced by a title line
  (e.g. ``Plate information``, ``Basic assay information``) and terminated by a
  blank line - "blank" meaning every comma-separated field is empty, because
  most lines carry trailing padding commas (``Plate information ,`` /
  ``Assay ID: ,,,,2899``). Titles are matched after stripping trailing commas
  AND trailing spaces: the exporter emits ``Plate information `` (one trailing
  space) in some versions and ``Plate information`` in others.
* Key/value sections use the shape ``<key>,,,,<value>`` - the key is field 0
  (sometimes with a trailing ``:``  and/or leading spaces, e.g.
  ``Assay ID: `` or `` Formula name``), the value is the LAST non-empty field.
  The number of padding commas is not fixed and must not be relied upon.
* Barcode fields are Excel-armoured. On disk the field is a quoted CSV value
  whose content is an Excel formula: quote, equals, doubled-quote, the barcode,
  doubled-quote, quote. CSV-unquoting yields ``="V-1234"``; the parser then
  strips the leading ``="`` and the trailing quote. An armour with nothing
  between the inner quotes means "no barcode was read" and maps to None.

Layout (in file order)
----------------------
::

    <plate block>            repeated, once per (plate x label x detector channel)
    Basic assay information  key/value
    Protocol information     key/value, sub-titled 'Protocol:' / 'Plate type:' /
                             'Coordinates of corners:'
    Platemap:                one grid per plate, each preceded by
                             'Plate,,,,<n>' + 'Group,,,,<n>' and followed by a
                             legend line (' STD - Standard')
    Calculations:            key/value per calculated plate ('No calculations.')
    Auto export parameters:  key/value
    Operations:              indented tree, 'Plate <n>' / '  Group <n>' /
                             '    Measurement' / '      Label,,,,<label>'
    Labels:                  one key/value block per label, first line is
                             '<label name>,,,,<label id>'
    Filters:                 one key/value block per filter (optional)
    Mirror modules:          one key/value block per mirror (optional)
    Aperture:                one key/value block per aperture (optional)
    Instrument:              'Serial number,,,,<n>' + 'Nickname,,,,<name>'
    Normalization:           (may be empty)
    Exported with EnVision Workstation version <software version>

Plate block
-----------
::

    Plate information
    Plate,Repeat,Barcode,Measured height,Chamber temperature at start,...,
      Group,Label,ScanX,ScanY,Measinfo,Kinetics,Measurement date,
    <one data row>
    (blank)
    Background information           <- OPTIONAL
    Plate,Label,Result,Signal,Flashes/Time,Meastime,MeasInfo,
    <one row per detector channel>
    (blank)
    <result grid>                    <- see below

Two kinds of plate block exist and are told apart by the *Plate information*
header columns:

* ``Label`` + ``Measinfo`` present  -> a MEASURED plate (raw detector signal).
* ``Formula`` present instead       -> a CALCULATED plate; its grid holds
  software-derived values (ratios, crosstalk corrections), not a raw signal.

``Measured height`` is the detector distance in mm; the chamber/ambient
temperature and humidity columns are ``at start``/``at end`` pairs; ``Kinetics``
is the kinetic-cycle index (0 = plain endpoint read); ``ScanX``/``ScanY`` are
well-scan offsets (0 = single centred read). On instruments with an internal
temperature probe the chamber columns are instead named ``Inside temperature at
start``/``at end``.

``Measinfo`` encodes the optical path of THIS block, e.g.
``De=1st Ex=Top Em=Top Wdw=1 (14)``:

* ``De=`` which emission-filter slot was read - ``1st`` -> the label's
  ``Ems. filter``, ``2nd`` -> its ``2nd ems. filter``. A dual-detector run
  therefore appears as TWO plate blocks with the same plate number and label
  and different ``De=`` (channel 1 / channel 2).
* ``Ex=`` / ``Em=`` the side (``Top``/``Btm``/``N/A``) the excitation is applied
  from and the emission is collected at.
* ``Wdw=`` time-resolved sequence window index (``N/A`` if not TRF).
* the trailing ``(nn)`` is the internal optics-configuration id.

Result grid
-----------
The grid is preceded by an optional title line:

* ``Results for <label>(<repeat>) - channel <n>[ window <m>] (<unit>)`` - the
  ``Plate2`` dialect. The parenthesised unit token is the vendor's own unit
  label: ``A`` = absorbance units, ``Counts`` = accumulated photon counts,
  ``CPS`` = counts per second.
* ``Calculated results: <formula>`` - a calculated plate.
* no title at all - the ``Plate`` dialect, where the grid follows the blank line
  after the background-information section directly.

Two grid shapes occur and are detected from the first row of the block:

* HEADED: first row is ``,01,02,...,24,`` and each data row starts with its row
  letter (``A,0.1500,...``). Column labels are zero-padded 2-digit strings.
* BARE: no header row and no row letters - only the numbers, one line per plate
  row in A, B, C ... order, columns 1..N left to right. N is taken from the
  widest row in the block (after dropping the single trailing field produced by
  the trailing comma). Fully empty lines inside a bare grid are real plate rows
  that were not read.

An empty cell means the well was not measured - it is NOT zero. Empty cells are
omitted from the output rather than emitted as null, because an endpoint
``Series`` carries a scalar and has no domain slot to align against.

Schema mapping
--------------
* ONE ``MeasurementGroup`` per measured plate block. Each block has its own
  ``Measured height``, chamber temperature, measurement date and optical path,
  so it is exactly the "shared device_control" unit v2 asks for. Multi-plate,
  multi-label and dual-channel files therefore yield several groups.
* ``domain=None`` and a scalar ``Series.value`` per well: every corpus file is
  an endpoint read (``Kinetics=0``, ``ScanX=ScanY=0``). Kinetic and well-scan
  exports repeat the grid per cycle / per scan position; no example of that
  layout was available, so this parser REFUSES those files
  (``ValueError``) instead of guessing their block order.
* Read mode is resolved PER LABEL, in this order, and the evidence used is
  recorded in ``metadata.custom_info["read_mode_resolution"]``:
  1. the unit token of the label's result-grid title - ``(A)`` -> absorbance;
  2. keyword in the label name - ``Absorbance``/``ABS``/``A<ddd>`` ->
     absorbance, ``Luminescence``/``LUM`` -> luminescence,
     ``Fluorescence``/``FI``/``FP`` -> fluorescence;
  3. otherwise fluorescence, flagged as ``assumed``. EnVision label names are
     free text; AlphaScreen-style crosstalk labels ("Screen 384 OptiPlate",
     "GENE - HTS Screen 384 Plate") carry no modality keyword and their
     ``Counts`` unit is shared by fluorescence and luminescence, so the file
     genuinely does not state the modality. The fallback keeps such plates
     parseable while making the assumption explicit rather than silent.
* ``measure_unit`` follows the house rule (absorbance ``AU``, fluorescence
  ``RFU``, luminescence ``RLU``). The vendor's own unit token is kept verbatim
  in ``custom_info``.
* Wavelengths come from the ``Labels:`` block of the label named in the plate
  block, resolved through the ``Filters:`` table by filter NAME:
  - ``Description`` of the form ``M665 CWL=665nm BW=75nm Tmin=75%`` gives centre
    wavelength and bandwidth. The bandwidth digits may contain stray spaces
    (``BW=7 5nm`` in real exports) and are de-spaced before parsing.
  - ``Description`` of the form ``X360co Longpass=360nm Tmin=90%`` is a CUTOFF
    filter: it bounds the band but does not define a measurement wavelength, so
    it is recorded in ``custom_info`` and NOT used as a wavelength.
  - fluorescence: ``Exc. filter`` -> ``excitation_wavelength`` /
    ``excitation_bandwidth``; the ``De=``-selected emission filter ->
    ``emission_wavelength`` and ``detector_bandwidth``.
  - absorbance: there is no emission filter; the measured wavelength is set on
    the excitation side, so ``detector_wavelength`` is taken from the label's
    ``Excitation wavelength`` field (e.g. ``562 nm``) if present, else from the
    centre wavelength of a bandpass ``Exc. filter`` (e.g. ``BFP 450`` ->
    450 nm). Nothing is inferred from the label's name.
* ``number_of_averages`` <- label ``Number of flashes``; ``detector_gain`` <-
  label ``Reference AD gain``; ``integration_time`` <- label
  ``Measurement time`` when it is given as ``<float> s``; ``detector_distance``
  <- plate ``Measured height`` (mm); ``compartment_temperature`` <- plate
  ``Chamber temperature at start`` (or ``Inside temperature at start``);
  ``scan_position`` <- label ``Using of [2nd ]emission filter`` (Top/Bottom),
  else the ``Em=`` side of ``Measinfo``.
* Plate geometry: ``plate_layout_rows``/``plate_layout_columns`` <-
  ``Number of rows``/``Number of columns`` of the ``Plate type:`` section (the
  physical grid of the selected plate type, independent of which wells were
  read); ``well_count`` <- ``Number of the wells in the plate``.
* Sample identity: the ``Platemap:`` grid of the plate's number gives each
  well's platemap code. ``-``/blank = undefined -> ``sample_identifier=None``
  and no ``sample_role``. Otherwise the code (``STD1``, ``UNK37``, ``ZL2``...)
  becomes the ``sample_identifier`` and its letter prefix the ``sample_role``
  (``BL``/``LB`` blank; ``CTL``/``LC``/``LH``/``ZH``/``ZL``/``E`` control;
  ``STD`` standard; ``S`` sample; ``UNK`` unknown). Plates absent from the
  platemap section (a real export variant) simply get no sample metadata.
* Plate barcode: ``Series`` has no plate field in the v2 columnar layout, so
  each group's barcode, plate number, label, channel and measurement date are
  recorded positionally in ``metadata.custom_info["plate_blocks"]``
  (index-aligned with ``measurement_groups``), and the distinct barcodes of the
  file are listed in ``metadata.custom_info["plate_barcodes"]``.
  ``metadata.experiment.experiment_identifier`` is deliberately NOT used for
  the barcode - it holds the Assay ID. Barcodes are left out of
  ``Series.sample_identifier`` so that a real platemap sample name is never
  overwritten.
* Calculated plates are NOT emitted as measurement groups: their values are
  software-derived (HTRF ratios, crosstalk corrections) and no
  ``MeasurementType`` describes them honestly. They are preserved losslessly in
  ``metadata.custom_info["calculated_plates"]`` together with their formula.

Refusals (raise ``ValueError``, never a partial/fabricated document)
--------------------------------------------------------------------
* a plate block whose ``Plate information`` title line is missing (the header
  row appears bare) - a truncated/corrupt export;
* no ``Basic assay information`` section, or no ``Exported with EnVision
  Workstation version`` trailer - not an EnVision Workstation export;
* ``Kinetics`` != 0 or ``ScanX``/``ScanY`` != 0 - kinetic / well-scan variants,
  whose repeated-grid layout is undocumented in the available corpus;
* no measured plate block at all (e.g. a calculated-results-only export).

Specification sources:
  * NOTE ON PROVENANCE: no vendor document was fetched or read for this parser.
    The URLs below are titles+links as returned by a web-search result listing
    in this session; their page bodies were NOT retrieved, so no field meaning,
    export-format name or optics term in this docstring is taken from them.
    They are recorded as leads for a future maintainer, not as consulted
    specifications, and no publication or catalogue number is quoted because
    none was verified:
      - "EnVision Reference Manual",
        https://cinbio.es/media/vaapmv5e/manual-envision.pdf
      - "PERKINELMER ENVISION INSTRUMENT MANUAL" (ManualsLib listing),
        https://www.manualslib.com/manual/1459585/Perkinelmer-Envision.html
      - "PerkinElmer, Envision Configuration Guide - Benchling",
        https://help.benchling.com/hc/en-us/articles/25715469083149-PerkinElmer-Envision-Configuration-Guide
    The export-format names used below ("Plate", "Plate2") are read from the
    corpus files' own ``Auto export parameters:`` -> ``Export format`` field.
  * ``reference_implementations/perkin_elmer_envision/`` shipped with this
    corpus: MIT-licensed parser source from Benchling's ``allotropy`` project
    (ALLOTROPY_LICENSE.txt travels with it), read as FORMAT DOCUMENTATION for
    section order and for the ``Measinfo`` / filter-description semantics. This
    parser is an independent implementation against the LabNexus schema.
  * PRIMARY SOURCE for everything else in this docstring - the raw corpus files
    themselves: ``PE_Envision_absorbance_A450_example.csv``,
    ``PE_Envision_absorbance_example01.csv``, ``PE_Envision_extra_espaces.csv``,
    ``PE_Envision_fluorescence_example01..04.csv``,
    ``PE_Envision_luminescence_example01.csv``,
    ``PE_Envision_missing_plate_maps.csv`` and
    ``example01_missing_header_error.csv``. The grid dialects, blank-line
    section termination, padding-comma/trailing-space variation, the
    ``BW=7 5nm`` de-spacing case and the CRLF/LF split were established by
    reading those bytes, not from a vendor document. Their sibling ``*.json``
    (allotropy ASM) documents were used as ground truth for spot-checks.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from typing import Any

from labnexus_plate_parsers.schema import (
    DeviceControl,
    DeviceMetadata,
    ExperimentMetadata,
    ExperimentType,
    FileMetadata,
    InstrumentMetadata,
    Manufacturer,
    MeasurementGroup,
    MeasurementType,
    Quantity,
    SampleRole,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_ENCODING = "cp1252"
_SOFTWARE_RE = re.compile(
    r"Exported with (EnVision Workstation) version ([^\s,]+)", re.IGNORECASE
)
_RESULTS_TITLE_RE = re.compile(
    r"^Results\s+for\s+(?P<label>.+?)"
    r"(?:\s+-\s+channel\s+(?P<channel>\S+))?"
    r"(?:\s+window\s+(?P<window>\S+))?"
    r"(?:\s*\((?P<unit>[^()]*)\))?\s*$",
    re.IGNORECASE,
)
_CALC_TITLE_RE = re.compile(r"^Calculated results:?\s*(?P<formula>.*)$", re.IGNORECASE)
_CWL_RE = re.compile(r"CWL=([\d ]+)nm")
_BW_RE = re.compile(r"BW=([\d ]+)nm")
_LONGPASS_RE = re.compile(r"Longpass=([\d ]+)nm")
_NM_RE = re.compile(r"^\s*([\d.]+)\s*nm\s*$", re.IGNORECASE)
_SECONDS_RE = re.compile(r"^\s*([\d.]+)\s*s\s*$", re.IGNORECASE)
_MM_RE = re.compile(r"^\s*([-\d.]+)\s*mm\s*$", re.IGNORECASE)
_REPEAT_SUFFIX_RE = re.compile(r"\(\d+\)\s*$")
_A_WAVELENGTH_LABEL_RE = re.compile(r"^A\d{3}\b")

#: Platemap code prefix -> sample role. Longest prefix wins (``STD`` before ``S``).
_ROLE_PREFIXES: dict[str, SampleRole] = {
    "BL": SampleRole.BLANK,
    "LB": SampleRole.BLANK,
    "CTL": SampleRole.CONTROL,
    "LC": SampleRole.CONTROL,
    "LH": SampleRole.CONTROL,
    "ZH": SampleRole.CONTROL,
    "ZL": SampleRole.CONTROL,
    "E": SampleRole.CONTROL,
    "STD": SampleRole.STANDARD,
    "S": SampleRole.SAMPLE,
    "UNK": SampleRole.UNKNOWN,
}

_SECTION_TITLES = (
    "Basic assay information",
    "Protocol information",
    "Platemap",
    "Calculations",
    "Auto export parameters",
    "Operations",
    "Labels",
    "Filters",
    "Mirror modules",
    "Aperture",
    "Instrument",
    "Normalization",
    "Exported with",
)


# --------------------------------------------------------------------------- #
# Low-level line handling
# --------------------------------------------------------------------------- #
def _split(line: str) -> list[str]:
    """CSV-split one line (handles the Excel-armoured, quoted barcode field)."""
    return next(csv.reader([line]))


def _title(line: str) -> str:
    """Normalise a line for section-title matching: drop padding commas/spaces."""
    return line.rstrip().rstrip(",").rstrip()


def _is_blank(line: str) -> bool:
    return not line.strip().strip(",").strip()


def _clean(value: str | None) -> str | None:
    """Trim a cell; map EnVision's 'N/A' and empty string to None."""
    if value is None:
        return None
    text = value.strip()
    if not text or text.upper() == "N/A":
        return None
    return text


def _to_float(value: str | None) -> float | None:
    text = _clean(value)
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _to_int(value: str | None) -> int | None:
    number = _to_float(value)
    return None if number is None else int(number)


def _unarmour(value: str | None) -> str | None:
    """Strip the Excel formula armour: ``="V-1234"`` -> ``V-1234``.

    Empty armour (nothing between the inner quotes) -> None.
    """
    text = (value or "").strip()
    if text.startswith('="'):
        text = text[2:]
        text = text.removesuffix('"')
    return _clean(text)


def _quantity(value: float | None, unit: str) -> Quantity | None:
    return None if value is None else Quantity(value=value, unit=unit)


def _parse_stamp(text: str | None) -> dt.datetime | None:
    """Parse an EnVision timestamp (``8/22/2023 10:57:03 AM``) if possible."""
    stamp = _clean(text)
    if stamp is None:
        return None
    for fmt in (
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %I:%M %p",
        "%d/%m/%Y %I:%M:%S %p",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return dt.datetime.strptime(stamp, fmt)
        except ValueError:
            continue
    return None


def _row_letters(index: int) -> str:
    """0 -> 'A', 25 -> 'Z', 26 -> 'AA' (EnVision plate-row labelling)."""
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


class _Cursor:
    """A forward-only cursor over the file's lines."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.i = 0

    def at_end(self) -> bool:
        return self.i >= len(self.lines)

    def peek(self) -> str | None:
        return None if self.at_end() else self.lines[self.i]

    def pop(self) -> str | None:
        line = self.peek()
        if line is not None:
            self.i += 1
        return line

    def skip_blanks(self) -> None:
        while not self.at_end() and _is_blank(self.lines[self.i]):
            self.i += 1

    def matches(self, prefix: str) -> bool:
        line = self.peek()
        return line is not None and _title(line).lower().startswith(prefix.lower())

    def pop_block(self) -> list[str]:
        """Consume lines up to (and including) the next blank line."""
        block: list[str] = []
        while not self.at_end():
            line = self.lines[self.i]
            self.i += 1
            if _is_blank(line):
                break
            block.append(line)
        return block

    def find(self, prefix: str, start: int = 0) -> int | None:
        for idx in range(start, len(self.lines)):
            if _title(self.lines[idx]).lower().startswith(prefix.lower()):
                return idx
        return None


# --------------------------------------------------------------------------- #
# Section readers
# --------------------------------------------------------------------------- #
def _kv_rows(block: list[str]) -> list[tuple[str, str | None]]:
    """``key,,,,value`` lines -> ordered (key, last non-empty field) pairs."""
    pairs: list[tuple[str, str | None]] = []
    for line in block:
        fields = _split(line)
        if not fields:
            continue
        key = fields[0].strip().rstrip(":").strip()
        value = None
        for field in reversed(fields[1:]):
            if field.strip():
                value = field.strip()
                break
        if key:
            pairs.append((key, value))
    return pairs


def _kv_dict(block: list[str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for key, value in _kv_rows(block):
        out.setdefault(key, value)
    return out


def _table(block: list[str]) -> list[dict[str, str]]:
    """First line = header, remaining lines = rows -> list of dicts."""
    if not block:
        return []
    header = [h.strip() for h in _split(block[0])]
    rows: list[dict[str, str]] = []
    for line in block[1:]:
        fields = _split(line)
        row = {
            header[i]: fields[i]
            for i in range(min(len(header), len(fields)))
            if header[i]
        }
        if any(v.strip() for v in row.values()):
            rows.append(row)
    return rows


def _grid(block: list[str]) -> dict[str, str]:
    """Parse a result / platemap grid into ``{'A1': raw_cell}`` (non-empty only)."""
    rows = [_split(line) for line in block]
    rows = [r[:-1] if r and not r[-1].strip() else r for r in rows]
    if not rows:
        return {}

    first = rows[0]
    headed = (
        len(first) > 1
        and not first[0].strip()
        and all(c.strip().isdigit() for c in first[1:] if c.strip())
        and any(c.strip() for c in first[1:])
    )

    values: dict[str, str] = {}
    if headed:
        columns = [c.strip() for c in first[1:]]
        for line_fields in rows[1:]:
            if not line_fields or not line_fields[0].strip():
                continue
            row_label = line_fields[0].strip()
            for offset, column in enumerate(columns):
                if not column:
                    continue
                cell = (
                    line_fields[offset + 1] if offset + 1 < len(line_fields) else ""
                ).strip()
                if cell:
                    values[f"{row_label}{int(column)}"] = cell
    else:
        n_columns = max(len(r) for r in rows)
        for row_index, line_fields in enumerate(rows):
            row_label = _row_letters(row_index)
            for offset in range(n_columns):
                cell = (
                    line_fields[offset] if offset < len(line_fields) else ""
                ).strip()
                if cell:
                    values[f"{row_label}{offset + 1}"] = cell
    return values


def _named_blocks(cursor: _Cursor) -> dict[str, dict[str, str | None]]:
    """Read successive ``<name>,,,,<id>`` + key/value blocks until a new section.

    Used for the ``Labels:``, ``Filters:``, ``Mirror modules:`` and ``Aperture:``
    sections, each of which lists one blank-line-separated block per entry.
    """
    entries: dict[str, dict[str, str | None]] = {}
    while True:
        cursor.skip_blanks()
        if cursor.at_end() or any(cursor.matches(t) for t in _SECTION_TITLES):
            return entries
        block = cursor.pop_block()
        pairs = _kv_rows(block)
        if not pairs:
            continue
        name, identifier = pairs[0]
        entry: dict[str, str | None] = {"_id": identifier}
        for key, value in pairs[1:]:
            entry.setdefault(key, value)
        entries[name] = entry


def _filter_optics(description: str | None) -> dict[str, Any]:
    """``M665 CWL=665nm BW=7 5nm`` -> centre/bandwidth; ``Longpass=`` -> cutoff."""
    out: dict[str, Any] = {}
    if not description:
        return out
    cwl = _CWL_RE.search(description)
    if cwl:
        out["wavelength_nm"] = float(cwl.group(1).replace(" ", ""))
    bandwidth = _BW_RE.search(description)
    if bandwidth:
        out["bandwidth_nm"] = float(bandwidth.group(1).replace(" ", ""))
    longpass = _LONGPASS_RE.search(description)
    if longpass:
        out["longpass_cutoff_nm"] = float(longpass.group(1).replace(" ", ""))
    return out


# --------------------------------------------------------------------------- #
# Read-mode resolution
# --------------------------------------------------------------------------- #
_UNIT_TO_TYPE = {"a": MeasurementType.ULTRAVIOLET_ABSORBANCE}
_LABEL_KEYWORDS: tuple[tuple[str, MeasurementType], ...] = (
    ("absorbance", MeasurementType.ULTRAVIOLET_ABSORBANCE),
    ("abs", MeasurementType.ULTRAVIOLET_ABSORBANCE),
    ("luminescence", MeasurementType.LUMINESCENCE),
    ("lum", MeasurementType.LUMINESCENCE),
    ("fluorescence", MeasurementType.FLUORESCENCE),
    ("fluor", MeasurementType.FLUORESCENCE),
)


def _resolve_read_mode(
    label: str, unit_token: str | None
) -> tuple[MeasurementType, str]:
    """Return (measurement type, how it was decided) for one label."""
    if unit_token:
        mapped = _UNIT_TO_TYPE.get(unit_token.strip().lower())
        if mapped is not None:
            return mapped, f"result-grid unit token '{unit_token.strip()}'"

    lowered = label.lower()
    for keyword, measurement_type in _LABEL_KEYWORDS:
        if keyword in lowered:
            return measurement_type, f"label name keyword '{keyword}'"
    if _A_WAVELENGTH_LABEL_RE.match(label):
        return (
            MeasurementType.ULTRAVIOLET_ABSORBANCE,
            "label name matches absorbance-wavelength pattern 'A<ddd>'",
        )
    return (
        MeasurementType.FLUORESCENCE,
        "assumed (file states no modality keyword or unit for this label)",
    )


_MEASURE_UNITS = {
    MeasurementType.ULTRAVIOLET_ABSORBANCE: "AU",
    MeasurementType.FLUORESCENCE: "RFU",
    MeasurementType.LUMINESCENCE: "RLU",
}


# --------------------------------------------------------------------------- #
# Plate blocks
# --------------------------------------------------------------------------- #
class _PlateBlock:
    """One ``Plate information`` .. grid unit of the file."""

    def __init__(
        self,
        info: dict[str, str],
        background: list[dict[str, str]],
        title: str | None,
        grid: dict[str, str],
    ) -> None:
        self.info = info
        self.background = background
        self.title = title
        self.grid = grid

        self.plate_number = _clean(info.get("Plate"))
        self.barcode = _unarmour(info.get("Barcode"))
        self.label = _clean(info.get("Label"))
        self.formula = _clean(info.get("Formula"))
        self.measinfo = _clean(info.get("Measinfo")) or _clean(info.get("MeasInfo"))
        self.measurement_date = _parse_stamp(info.get("Measurement date"))

        self.unit_token: str | None = None
        self.channel: str | None = None
        self.window: str | None = None
        if title:
            match = _RESULTS_TITLE_RE.match(title)
            if match:
                self.unit_token = _clean(match.group("unit"))
                self.channel = _clean(match.group("channel"))
                self.window = _clean(match.group("window"))

    @property
    def is_calculated(self) -> bool:
        return self.label is None or self.measinfo is None

    @property
    def label_base(self) -> str | None:
        if self.label is None:
            return None
        return _REPEAT_SUFFIX_RE.sub("", self.label).strip()

    @property
    def emission_slot(self) -> str | None:
        if not self.measinfo:
            return None
        match = re.search(r"De=(\S+)", self.measinfo)
        return None if match is None else match.group(1)

    @property
    def emission_side(self) -> str | None:
        if not self.measinfo:
            return None
        match = re.search(r"Em=(\S+)", self.measinfo)
        return None if match is None else match.group(1)


def _read_plate_blocks(cursor: _Cursor) -> list[_PlateBlock]:
    blocks: list[_PlateBlock] = []
    while True:
        cursor.skip_blanks()
        if not cursor.matches("Plate information"):
            break
        cursor.pop()  # title
        info_rows = _table(cursor.pop_block())
        if not info_rows:
            raise ValueError(
                "EnVision export: 'Plate information' section has no data row."
            )
        info = info_rows[0]

        cursor.skip_blanks()
        background: list[dict[str, str]] = []
        if cursor.matches("Background information"):
            cursor.pop()
            background = _table(cursor.pop_block())

        cursor.skip_blanks()
        title: str | None = None
        peeked = cursor.peek() or ""
        stripped = _title(peeked)
        if _RESULTS_TITLE_RE.match(stripped) or _CALC_TITLE_RE.match(stripped):
            title = stripped
            cursor.pop()
        grid = _grid(cursor.pop_block())
        blocks.append(_PlateBlock(info, background, title, grid))

    # A plate block whose title line was lost leaves its bare header row behind.
    cursor.skip_blanks()
    leftover = _title(cursor.peek() or "")
    if leftover.lower().startswith("plate,repeat,barcode"):
        raise ValueError(
            "EnVision export is malformed: a plate block's 'Plate information' "
            "section title is missing (the header row "
            f"'{leftover[:40]}...' appears without it)."
        )
    return blocks


# --------------------------------------------------------------------------- #
# Platemap
# --------------------------------------------------------------------------- #
def _read_platemaps(cursor: _Cursor) -> dict[str, dict[str, str]]:
    """``{plate_number: {well: platemap_code}}`` from the ``Platemap:`` section."""
    maps: dict[str, dict[str, str]] = {}
    while True:
        cursor.skip_blanks()
        if cursor.at_end() or any(
            cursor.matches(t) for t in _SECTION_TITLES if t != "Platemap"
        ):
            return maps
        if not cursor.matches("Plate"):
            return maps
        header = _kv_dict(cursor.pop_block())
        plate_number = _clean(header.get("Plate"))
        cursor.skip_blanks()
        grid = _grid(cursor.pop_block())
        # A legend block (' STD - Standard', ' - - Undefined') follows each map.
        cursor.skip_blanks()
        if not cursor.at_end() and not cursor.matches("Plate"):
            if not any(cursor.matches(t) for t in _SECTION_TITLES):
                cursor.pop_block()
        if plate_number is not None:
            maps[plate_number] = grid


def _sample_role(code: str) -> SampleRole | None:
    upper = code.upper()
    for prefix in sorted(_ROLE_PREFIXES, key=len, reverse=True):
        if upper.startswith(prefix):
            return _ROLE_PREFIXES[prefix]
    return None


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def parse_envision_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a PerkinElmer EnVision Workstation ``.csv`` export.

    Accepts raw ``bytes`` or a binary stream. Raises ``ValueError`` for
    truncated exports and for kinetic / well-scan variants (see module
    docstring).
    """
    raw = file.read() if hasattr(file, "read") else bytes(file)
    text = raw.decode(_ENCODING, errors="replace")
    lines = text.splitlines()
    if not lines:
        raise ValueError("EnVision export is empty.")

    cursor = _Cursor(lines)

    software_name: str | None = None
    software_version: str | None = None
    for line in reversed(lines):
        match = _SOFTWARE_RE.search(line)
        if match:
            software_name, software_version = match.group(1), match.group(2)
            break
    if software_name is None:
        raise ValueError(
            "Not a PerkinElmer EnVision Workstation export: no 'Exported with "
            "EnVision Workstation version ...' trailer found."
        )

    cursor.skip_blanks()
    if not cursor.matches("Plate information"):
        raise ValueError(
            "EnVision export does not start with a 'Plate information' section."
        )
    blocks = _read_plate_blocks(cursor)

    # ---------------- trailing metadata sections ----------------
    basic_assay: dict[str, str | None] = {}
    protocol: dict[str, str | None] = {}
    plate_type: dict[str, str | None] = {}
    calculations: list[dict[str, str | None]] = []
    auto_export: dict[str, str | None] = {}
    operations: list[str] = []
    labels: dict[str, dict[str, str | None]] = {}
    filters: dict[str, dict[str, str | None]] = {}
    mirrors: dict[str, dict[str, str | None]] = {}
    apertures: dict[str, dict[str, str | None]] = {}
    instrument: dict[str, str | None] = {}
    platemaps: dict[str, dict[str, str]] = {}

    while not cursor.at_end():
        cursor.skip_blanks()
        if cursor.at_end():
            break
        if cursor.matches("Exported with"):
            break
        if cursor.matches("Basic assay information"):
            cursor.pop()
            basic_assay = _kv_dict(cursor.pop_block())
        elif cursor.matches("Protocol information"):
            cursor.pop()
            while not cursor.at_end():
                cursor.skip_blanks()
                if cursor.at_end() or any(
                    cursor.matches(t) for t in _SECTION_TITLES
                ):
                    break
                sub_title = _title(cursor.peek() or "")
                block = cursor.pop_block()
                if sub_title.lower().startswith("plate type"):
                    plate_type.update(_kv_dict(block[1:]))
                elif sub_title.lower().startswith("coordinates of corners"):
                    continue
                else:
                    protocol.update(_kv_dict(block[1:] if len(block) > 1 else block))
        elif cursor.matches("Platemap"):
            cursor.pop()
            platemaps = _read_platemaps(cursor)
        elif cursor.matches("Calculations"):
            cursor.pop()
            while not cursor.at_end():
                cursor.skip_blanks()
                if cursor.at_end() or any(cursor.matches(t) for t in _SECTION_TITLES):
                    break
                block = cursor.pop_block()
                entry = _kv_dict(block)
                if entry:
                    calculations.append(entry)
        elif cursor.matches("Auto export parameters"):
            cursor.pop()
            auto_export = _kv_dict(cursor.pop_block())
        elif cursor.matches("Operations"):
            cursor.pop()
            operations = [
                line.rstrip().rstrip(",").rstrip()
                for line in cursor.pop_block()
                if line.strip()
            ]
        elif cursor.matches("Labels"):
            cursor.pop()
            labels = _named_blocks(cursor)
        elif cursor.matches("Filters"):
            cursor.pop()
            filters = _named_blocks(cursor)
        elif cursor.matches("Mirror modules"):
            cursor.pop()
            mirrors = _named_blocks(cursor)
        elif cursor.matches("Aperture:"):
            cursor.pop()
            apertures = _named_blocks(cursor)
        elif cursor.matches("Instrument"):
            cursor.pop()
            instrument = _kv_dict(cursor.pop_block())
        elif cursor.matches("Normalization"):
            cursor.pop()
            cursor.pop_block()
        else:
            cursor.pop_block()

    if not basic_assay:
        raise ValueError(
            "EnVision export is truncated: no 'Basic assay information' section."
        )

    measured = [b for b in blocks if not b.is_calculated]
    if not measured:
        raise ValueError(
            "EnVision export contains no measured plate blocks (only calculated "
            "results); there is no raw signal to convert."
        )

    for block in measured:
        kinetics = _to_float(block.info.get("Kinetics"))
        scan_x = _to_float(block.info.get("ScanX"))
        scan_y = _to_float(block.info.get("ScanY"))
        if kinetics:
            raise ValueError(
                f"EnVision plate {block.plate_number} label '{block.label}' is a "
                f"kinetic read (Kinetics={kinetics:g}). Kinetic exports repeat the "
                "result grid per cycle; that layout is not supported by this "
                "parser and would be guessed rather than parsed."
            )
        if scan_x or scan_y:
            raise ValueError(
                f"EnVision plate {block.plate_number} label '{block.label}' is a "
                f"well-scan read (ScanX={scan_x:g}, ScanY={scan_y:g}); the "
                "per-scan-position grid layout is not supported by this parser."
            )

    # ---------------- shared metadata ----------------
    plate_rows = _to_int(plate_type.get("Number of rows"))
    plate_columns = _to_int(plate_type.get("Number of columns"))
    well_count = _to_int(plate_type.get("Number of the wells in the plate"))
    plate_type_name = _clean(plate_type.get("Name of the plate type"))

    label_modes: dict[str, tuple[MeasurementType, str]] = {}
    for block in measured:
        key = block.label_base or ""
        if key not in label_modes:
            label_modes[key] = _resolve_read_mode(key, block.unit_token)
        elif block.unit_token and "assumed" in label_modes[key][1]:
            label_modes[key] = _resolve_read_mode(key, block.unit_token)

    groups: list[MeasurementGroup] = []
    block_provenance: list[dict[str, Any]] = []
    protocol_id = _clean(basic_assay.get("Protocol ID"))

    for block in measured:
        label_key = block.label_base or ""
        measurement_type, decided_by = label_modes[label_key]
        label_info = labels.get(label_key, {})

        excitation_filter = filters.get(str(label_info.get("Exc. filter") or ""), {})
        excitation_optics = _filter_optics(excitation_filter.get("Description"))
        slot = block.emission_slot
        emission_filter_name = None
        if slot == "1st":
            emission_filter_name = label_info.get("Ems. filter")
        elif slot == "2nd":
            emission_filter_name = label_info.get("2nd ems. filter")
        emission_filter = filters.get(str(emission_filter_name or ""), {})
        emission_optics = _filter_optics(emission_filter.get("Description"))

        detector_wavelength: Quantity | None = None
        detector_bandwidth: Quantity | None = None
        excitation_wavelength: Quantity | None = None
        excitation_bandwidth: Quantity | None = None
        emission_wavelength: Quantity | None = None

        if measurement_type is MeasurementType.ULTRAVIOLET_ABSORBANCE:
            stated = _NM_RE.match(str(label_info.get("Excitation wavelength") or ""))
            if stated:
                detector_wavelength = Quantity(value=float(stated.group(1)), unit="nm")
            elif "wavelength_nm" in excitation_optics:
                detector_wavelength = Quantity(
                    value=excitation_optics["wavelength_nm"], unit="nm"
                )
                detector_bandwidth = _quantity(
                    excitation_optics.get("bandwidth_nm"), "nm"
                )
        else:
            excitation_wavelength = _quantity(
                excitation_optics.get("wavelength_nm"), "nm"
            )
            excitation_bandwidth = _quantity(
                excitation_optics.get("bandwidth_nm"), "nm"
            )
            emission_wavelength = _quantity(emission_optics.get("wavelength_nm"), "nm")
            detector_bandwidth = _quantity(emission_optics.get("bandwidth_nm"), "nm")

        scan_position = None
        side_field = (
            "Using of 2nd emission filter" if slot == "2nd" else "Using of emission filter"
        )
        side = (_clean(label_info.get(side_field)) or block.emission_side or "").lower()
        if side.startswith("top"):
            scan_position = "top"
        elif side.startswith("bot") or side.startswith("btm"):
            scan_position = "bottom"

        integration = _SECONDS_RE.match(str(label_info.get("Measurement time") or ""))
        height = _MM_RE.match(str(block.info.get("Measured height") or ""))
        measured_height = (
            float(height.group(1)) if height else _to_float(block.info.get("Measured height"))
        )

        device_control = DeviceControl(
            measurement_type=measurement_type,
            detector_wavelength=detector_wavelength,
            excitation_wavelength=excitation_wavelength,
            emission_wavelength=emission_wavelength,
            detector_bandwidth=detector_bandwidth,
            excitation_bandwidth=excitation_bandwidth,
            scan_position=scan_position,
            number_of_averages=_to_int(label_info.get("Number of flashes")),
            detector_gain=_clean(label_info.get("Reference AD gain")),
            integration_time=(
                Quantity(value=float(integration.group(1)), unit="s")
                if integration
                else None
            ),
            detector_distance=_quantity(measured_height, "mm"),
            compartment_temperature=_quantity(
                _to_float(block.info.get("Chamber temperature at start"))
                if _clean(block.info.get("Chamber temperature at start"))
                else _to_float(block.info.get("Inside temperature at start")),
                "C",
            ),
        )

        platemap = platemaps.get(block.plate_number or "", {})
        group_identifier = _clean(block.info.get("Group"))
        series: list[Series] = []
        skipped: list[str] = []
        for well, cell in block.grid.items():
            value = _to_float(cell)
            if value is None:
                skipped.append(well)
                continue
            code = platemap.get(well)
            code = None if code in (None, "-", "") else code
            series.append(
                Series(
                    location=well,
                    value=value,
                    sample_identifier=code,
                    sample_role=_sample_role(code) if code else None,
                    group_identifier=group_identifier,
                )
            )
        if not series:
            raise ValueError(
                f"EnVision plate {block.plate_number} label '{block.label}' has no "
                "numeric well values in its result grid."
            )
        series.sort(key=lambda s: (s.location[0], int(s.location[1:])))

        groups.append(
            MeasurementGroup(
                device_control=device_control,
                measure_unit=_MEASURE_UNITS[measurement_type],
                domain=None,
                series=series,
                plate_well_count=well_count,
                measurement_time=block.measurement_date,
                analytical_method_identifier=protocol_id,
            )
        )
        block_provenance.append(
            {
                "measurement_group_index": len(groups) - 1,
                "plate": block.plate_number,
                "repeat": _clean(block.info.get("Repeat")),
                "barcode": block.barcode,
                "label": block.label,
                "channel": block.channel,
                "sequence_window": block.window,
                "measinfo": block.measinfo,
                "emission_filter_slot": slot,
                "excitation_filter": _clean(str(label_info.get("Exc. filter") or "")),
                "emission_filter": _clean(str(emission_filter_name or "")),
                "vendor_unit_token": block.unit_token,
                "result_grid_title": block.title,
                "measurement_date": _clean(block.info.get("Measurement date")),
                "non_numeric_wells": skipped or None,
                "plate_information": dict(block.info),
                "background_information": block.background or None,
            }
        )

    barcodes = sorted({b.barcode for b in measured if b.barcode})
    measurement_times = [b.measurement_date for b in measured if b.measurement_date]

    supported = sorted({g.device_control.measurement_type for g in groups}, key=str)

    custom_info: dict[str, Any] = {
        "read_mode_resolution": {
            label or "(unnamed label)": {
                "measurement_type": mode.value,
                "decided_by": reason,
            }
            for label, (mode, reason) in label_modes.items()
        },
        "plate_blocks": block_provenance,
        "plate_barcodes": barcodes or None,
        "basic_assay_information": {k: v for k, v in basic_assay.items()},
        "protocol_information": {k: v for k, v in protocol.items()},
        "plate_type": {k: v for k, v in plate_type.items()},
        "auto_export_parameters": {k: v for k, v in auto_export.items()},
        "operations": operations or None,
        "labels": labels or None,
        "filters": filters or None,
        "mirror_modules": mirrors or None,
        "apertures": apertures or None,
        "calculations": calculations or None,
        "instrument": {k: v for k, v in instrument.items()},
    }

    calculated = [b for b in blocks if b.is_calculated]
    if calculated:
        custom_info["calculated_plates"] = [
            {
                "plate": block.plate_number,
                "barcode": block.barcode,
                "formula": block.formula,
                "result_grid_title": block.title,
                "measurement_date": _clean(block.info.get("Measurement date")),
                "values": {
                    well: _to_float(cell)
                    for well, cell in block.grid.items()
                    if _to_float(cell) is not None
                },
                "note": (
                    "Software-derived values (not a raw detector signal); kept here "
                    "because no MeasurementType describes them."
                ),
            }
            for block in calculated
        ]

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format="csv",
            encoding=_ENCODING,
        ),
        software=SoftwareMetadata(
            software_name=software_name,
            software_version=software_version,
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.PERKIN_ELMER,
            model_number="EnVision",
            device_identifier=_clean(instrument.get("Nickname")),
            equipment_serial_number=_clean(instrument.get("Serial number"))
            or _unarmour(basic_assay.get("Serial#")),
            supported_measurement_types=supported,
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=_clean(basic_assay.get("Assay ID")),
            experiment_type=ExperimentType.ENDPOINT,
            protocol_name=_clean(basic_assay.get("Protocol Name"))
            or _clean(protocol.get("Protocol name")),
            measurement_time=(
                min(measurement_times)
                if measurement_times
                else _parse_stamp(basic_assay.get("Assay Started"))
            ),
            container_type=plate_type_name,
            well_count=well_count,
            plate_layout_rows=plate_rows,
            plate_layout_columns=plate_columns,
        ),
        custom_info=custom_info,
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
