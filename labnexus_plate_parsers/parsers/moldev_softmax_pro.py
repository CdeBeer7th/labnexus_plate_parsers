r"""Parser: Molecular Devices SoftMax Pro ``##BLOCKS=`` text export (generic,
multi-block) -> UnifiedPlateReaderOutput.

This is a generic replacement for the narrow, single-block ``spectramax_190``
parser: it handles an arbitrary number of Plate/Group/Note blocks per file,
Endpoint/Kinetic/Spectrum read types, Absorbance/Fluorescence/Luminescence read
modes, 1- and multi-wavelength reads, both of SoftMax Pro's on-disk table
layouts ("PlateFormat" and "TimeFormat"), and European/US decimal and time
conventions. See the "Not supported" section below for the read
type/mode combinations this parser deliberately rejects with a ``ValueError``
rather than guess at.

--------------------------------------------------------------------------
FILE STRUCTURE
--------------------------------------------------------------------------
Encoding: either UTF-16 LE with a ``\xff\xfe`` byte-order-mark, or plain
ASCII/UTF-8/Latin-1 with no BOM - both variants occur in this corpus (roughly
2/3 BOM'd, 1/3 not). Line endings are bare ``\n`` in the non-BOM files and
``\r\n`` in the BOM'd ones; both are normalized to ``\n`` before parsing.

Line 0 is ``##BLOCKS= N`` (arbitrary leading/trailing whitespace around N).
The rest of the file is exactly N blocks, each terminated by a line that is
literally ``~End`` (trailing whitespace tolerated); blank lines between
blocks are skipped. A file whose ``~End`` count is less than N is malformed
(the block-count declaration lied) and is rejected - this is how
``errors/header_size_mismatch.txt`` (which declares 12 blocks but supplies
only 1) is caught.

Each block's first non-blank line identifies its kind:
  ``Plate:``  - one plate's instrument settings + measurement table(s).
  ``Group:``  - a named table associating sample names / well groups with
                well positions and (usually) SoftMax Pro-calculated values.
                Only the Sample/Well/WellPlateName association is used here
                (-> ``Series.sample_identifier`` / ``group_identifier``);
                the calculated-value columns, the "Group Column" formula
                table, and the "Group Summaries" section that can follow are
                *not* mapped to any field in this schema (there is no
                calculated-data concept here) and are recorded verbatim
                under ``metadata.custom_info["group_summaries"]`` only when
                a "Group Summaries" section is present.
  ``Note:``   - free-text protocol notes. Not associated with any specific
                plate; consumed for block-counting but not otherwise
                structured. The full text is appended to
                ``metadata.custom_info["notes"]``.
The line after the last block (if present) is
``Original Filename: <name>; Date Last Saved: <M/D/YYYY h:mm:ss AM/PM>``.
Per Molecular Devices' own connector documentation, the export does not
record a per-plate or per-well acquisition timestamp; "Date Last Saved" is
the only timestamp in the file, and it is used here (unmodified - no
"+ read time" offset guess) as ``metadata.experiment.measurement_time``.

--------------------------------------------------------------------------
PLATE BLOCK HEADER (line 1 of the block, tab-separated)
--------------------------------------------------------------------------
Field 0 is always the literal ``Plate:`` tag and field 5 is always the read
mode (``Absorbance`` / ``Fluorescence`` / ``Luminescence`` / ``Time
Resolved``); every other field's position depends on the read mode, because
Absorbance headers omit the excitation/scan-position/PMT-gain fields that
Fluorescence and Luminescence carry. Field layouts below were reverse
engineered directly from this corpus's raw files and cross-checked against
Benchling's open-source ``allotropy`` SoftMax Pro parser (MIT-licensed,
shipped alongside this parser under ``reference_implementations/`` purely as
format documentation - see ``Specification sources`` at the end):

Absorbance (21 fields, header[:21]):
  0 "Plate:"  1 plate name  2 export version ("1.3")  3 export format
  ("PlateFormat"/"TimeFormat")  4 read type (Endpoint/Kinetic/Spectrum)
  5 "Absorbance"  6 data type ("Raw"/"Reduced"/"Both")  7 pre-read flag
  (unused)  8 kinetic points (Endpoint/Kinetic) or number of spectrum
  wavelengths (Spectrum)  9 read time (s)  10 read interval (s)
  11 spectrum start wavelength (nm)  12 spectrum end wavelength (nm)
  13 spectrum wavelength step (nm)  14 number of wavelengths (blank for
  Spectrum; overridden by field 8)  15 space-separated wavelength list
  (blank for Spectrum; overridden by fields 11-13)  16 first column
  (unused)  17 columns-per-row as written (unused - the true column count
  is derived from the well count, see below)  18 well count  19 (unused)
  20 rows-per-block as written (unused for the same reason as field 17;
  ``no_measurements.txt`` has well_count=6 but this field says "8" - it is
  not trustworthy).

Fluorescence / "Time Resolved" (31 fields, header[:31]):
  Same as Absorbance through field 5, then: 6 scan position ("TRUE"=bottom,
  "FALSE"=top)  7 data type  8 pre-read flag  9 kinetic points  10 read time
  11 read interval  12-14 spectrum start/end/step (Spectrum is rejected for
  this read mode, see below - present only for header-shape symmetry with
  Absorbance)  15 number of wavelengths  16 wavelength (=emission, nm) list
  17 first column (unused)  18 columns-per-row as written (unused)  19 well
  count  20 excitation wavelength list (nm)  21 cutoff-filter mode
  ("Automatic"/"Manual")  22 cutoff-filter value list (nm, present only
  when field 21 is "Manual"; blank in every example in this corpus)  23-24
  sweep settings (unused, not populated in this corpus)  25 reads per well
  26 PMT gain ("Low"/"Medium"/"High", or blank)  27-28 integration time
  start/end (unused)  29 first row (unused)  30 rows-per-block as written
  (unused, same caveat as Absorbance field 20).

Luminescence (30 fields, header[:30]):
  Same as Absorbance through field 5, then: 6 data type  7 pre-read flag
  8 kinetic points  9 read time  10 read interval  11-13 spectrum
  start/end/step (Spectrum is rejected for this read mode)  14 number of
  wavelengths  15 wavelength list (nm; "0" is SoftMax Pro's sentinel for "no
  filter" on an unfiltered luminescence read and is treated as "no detector
  wavelength" here, not as a literal 0 nm reading)  16 first column
  (unused)  17 columns-per-row as written (unused)  18 well count  19-23
  (unused; luminescence has no excitation/cutoff settings)  24 reads per
  well  25 PMT gain  26-27 (unused)  28 first row (unused)  29 rows-per-block
  as written (unused).

Well count -> physical grid (columns x rows), the SBS-plate standard used
throughout this corpus (never taken from the header's own, unreliable
columns/rows fields, per the caveats above):
  6 -> 3x2   12 -> 4x3   24 -> 6x4   48 -> 8x6
  96 -> 12x8   384 -> 24x16   1536 -> 48x32

--------------------------------------------------------------------------
MEASUREMENT TABLE LAYOUT - "PlateFormat" (a text matrix per the plate grid)
--------------------------------------------------------------------------
Line after the header is a column-label row (its exact text is decorative
for PlateFormat - real column identity comes from position, see below).

Endpoint / Kinetic (non-Spectrum): one "reading" is <rows-per-block>
consecutive lines (8 lines for a 96-well plate, etc.), one line per plate
row (A, B, C, ...). Line for row A begins with the elapsed time (Kinetic
only; blank/``NaN`` for Endpoint) then temperature, then the row's well
values; lines for rows B onward begin with two blank cells (no time/temp
repeated) then that row's well values. When there is more than one
wavelength, each wavelength's <columns-per-row> values sit side by side in
the same line, separated by exactly one blank cell:
  ``<time>\t<temp>\t<wl0 vals x N cols>\t\t<wl1 vals x N cols>\t\t...``
Endpoint reads exactly one such reading. Kinetic reads the declared number
of kinetic points (field 8/9 depending on read mode), each reading
separated from the next by one blank line; row A's leading cell is checked
to be a parseable time string (``M:SS`` or ``H:MM:SS``) as the signal that a
genuine reading follows - anything else (a blank cell, as at the start of
the "Reduced" table that can follow) means the raw kinetic data has ended.
If fewer genuine readings are found than declared, or a reading is missing
one of its <rows-per-block> lines, this raises ``ValueError`` rather than
padding the gap (``errors/missing_kinetic_measurement.txt`` and
``errors/missing_measurement_table_row.txt`` are exactly these two cases).

Spectrum (Absorbance only - see "Not supported"): each wavelength gets its
own full <rows-per-block>-line block (stacked one after another, not side
by side), with the block's own row-A leading cell holding that wavelength's
nominal value in nm (cross-checked here against the header-declared
start/end/step range; a mismatch raises ``ValueError``).

A "Reduced" table (SoftMax Pro's post-calculation values - e.g. a ratio
between two wavelengths, or a per-well "wavelength of maximum absorbance"
for a spectrum scan) can follow the raw data, using the same row/column
shape but with the first two cells of every line blank. Its meaning is
read-mode/protocol-specific and, per Molecular Devices' own Auto Save
documentation, is by definition a downstream calculation rather than a raw
measurement, so it is never mapped to a field in this schema - this parser
simply reads exactly the declared number of raw-data lines and does not
touch whatever text follows.

--------------------------------------------------------------------------
MEASUREMENT TABLE LAYOUT - "TimeFormat" (one column per well)
--------------------------------------------------------------------------
The column-label row is the real column identity here: cell 0 is blank
(Endpoint/Kinetic) or ``"Wavelength"`` (Spectrum), cell 1 is
``Temperature(...)``, and cells 2.. are literal well IDs (``A1``, ``A2``,
...) - the parser reads well identity directly from these labels rather
than computing row-letter/column-number from position.

Endpoint: exactly one data line per wavelength (``<time-placeholder, empty>
\t<temp>\t<well A1 value>\t<well A2 value>\t...``); a data line shorter than
the column header declares is a header/data size mismatch and raises
``ValueError`` (``errors/header_size_mismatch.txt``).

Spectrum (Absorbance only): exactly one data line per wavelength, in
ascending wavelength order, with cell 0 holding that line's own wavelength
value in nm (cross-checked against the header range, as for PlateFormat
Spectrum) and cell 1 holding temperature.

Kinetic TimeFormat is NOT implemented (see "Not supported") - no example of
this combination exists anywhere in this corpus.

A "Reduced" table can follow, in the same shape; it is skipped exactly as
for PlateFormat, for the same reason.

--------------------------------------------------------------------------
NUMBER / TIME FORMATTING
--------------------------------------------------------------------------
Decimal separator: usually ``.``, but individual cells in this corpus mix in
a ``,`` decimal separator within otherwise ``.``-separated rows (see
``abs_endpoint_plates.txt``) - every numeric cell has any ``,`` replaced
with ``.`` before ``float()``, matching ``spectramax_190``'s ``_eu_float``.
Sentinel/masked values - ``NaN``, ``"NaN"`` (literally quoted), ``Masked``,
``Range?``, ``Error``, ``???``, a bare space, or an empty cell - all parse
to ``None`` (a real gap), never to 0 or a guessed value.
Elapsed time cells: ``M:SS`` (< 1 hour) or ``H:MM:SS`` (>= 1 hour), matching
``spectramax_190``'s ``_parse_time``.

--------------------------------------------------------------------------
SCHEMA MAPPING DECISIONS
--------------------------------------------------------------------------
- One ``MeasurementGroup`` per (plate block, wavelength) for Endpoint/Kinetic
  reads, and one ``MeasurementGroup`` per plate block for Spectrum reads
  (domain=wavelength, one shared axis for every well) - each group's
  ``device_control`` + ``measure_unit`` + ``domain`` is the same for every
  well it contains, per the v2 columnar contract.
- measure_unit: Absorbance -> "AU" (the file never states a unit string, so
  per house convention this stays "AU" rather than the "mAU" the allotropy
  reference assumes), Fluorescence -> "RFU", Luminescence -> "RLU".
- Fluorescence's header wavelength list is the EMISSION wavelength (this
  schema keeps it separate from ``detector_wavelength``, unlike the ASM
  schema which conflates both under one "detector wavelength setting");
  ``device_control.excitation_wavelength`` / ``.emission_wavelength`` are
  populated from the header's excitation/wavelength lists respectively,
  and ``device_control.detector_wavelength`` is left unset for
  Fluorescence. For Absorbance and Luminescence, the header's wavelength
  list IS the detector wavelength, so it populates
  ``device_control.detector_wavelength``. A Luminescence wavelength of
  exactly 0 (SoftMax Pro's "no filter" sentinel) is treated as "no detector
  wavelength" (``None``), not a literal 0 nm reading.
- Temperature: for Endpoint reads (a single shared temperature value),
  ``device_control.compartment_temperature``; for Kinetic/Spectrum reads
  (temperature can vary per timepoint/wavelength), an
  ``AuxiliarySeries(name="temperature", unit="C")`` aligned to the group's
  domain instead, so per-reading variation is not discarded - mirroring
  ``spectramax_190``'s kinetic-temperature handling, extended to endpoint
  and spectrum reads.
- ``device_control.detector_gain`` <- PMT gain; ``.number_of_averages`` <-
  reads-per-well (only when it is a whole number); ``.scan_position`` <-
  Fluorescence's TRUE/FALSE scan-position flag.
- Read time / read interval (kinetic protocol *settings*) are not mapped to
  any field: the group's ``domain`` already carries the real, observed
  elapsed times read from the file, which is strictly more accurate than
  reproducing the nominal protocol setting.
- Cutoff filters and sweep settings (Fluorescence-only, and blank in every
  file in this corpus) have no home in this schema and are dropped rather
  than fabricating a field for them.
- ``Series.sample_identifier`` / ``.group_identifier`` come from ``Group:``
  blocks: the group name is the ``group_identifier`` for every well listed
  under it, and each row's ``Sample`` column (forward-filled across
  "continuation" rows for a sample with multiple replicate wells) is the
  ``sample_identifier``. A group row's ``WellPlateName`` column pins it to
  a specific plate in a multi-plate file; when that column is absent and
  the file has exactly one plate block, the group is attributed to that
  plate (matching the allotropy reference's single-plate fallback); a
  multi-plate file whose group rows have no ``WellPlateName`` cannot be
  unambiguously attributed and those group rows are dropped (unlinked
  wells still appear in their plate's measurement groups, just without a
  sample/group identifier).
- ``metadata.experiment.well_count`` / ``.plate_layout_rows`` /
  ``.plate_layout_columns`` describe the first plate block's physical grid
  (every plate block in this corpus shares one geometry per file); a plate
  count/geometry mismatch across blocks in the same file is recorded under
  ``metadata.custom_info["plate_well_count_by_plate"]`` rather than
  silently overwritten.
- A plate block whose every well reads as a sentinel/masked value (e.g.
  ``no_measurements.txt``) produces zero ``Series`` for that
  (plate, wavelength); since a v2 ``MeasurementGroup`` requires at least
  one ``Series``, that group is simply omitted from the output rather than
  raising - the file's metadata is still extracted. This is a deliberate,
  spot-checked decision (see the format notes), not a parsing failure.

--------------------------------------------------------------------------
NOT SUPPORTED (raises ``ValueError`` with a specific message)
--------------------------------------------------------------------------
- Export format other than "PlateFormat"/"TimeFormat".
- Read type "Well Scan": adds a per-well *scan-position* axis (multiple
  reads at different physical positions within the same well) that is
  structurally similar to a second wavelength/kinetic axis but semantically
  neither time nor wavelength; this schema's ``Domain`` has no third axis
  kind to hold it, and the sole example
  (``errors/trf_well_scan_plates.txt``) additionally shifts the header
  field layout in a way not otherwise seen in this corpus - reverse
  engineering it from one file risked a silently wrong parse.
- Read mode "Time Resolved" (TRF) for any read type: the only TRF example
  in this corpus is the Well-Scan file above (already rejected on that
  ground); there is no valid, non-Well-Scan TRF file anywhere in the
  corpus to verify a Fluorescence-like field layout against, so this parser
  declines to guess one.
- Read type "Spectrum" combined with read mode Fluorescence or Luminescence
  (only Absorbance spectra occur, in this corpus and per the allotropy
  reference implementation); ``errors/lum_spectrum_columns.txt`` is exactly
  this combination.
- Export format "TimeFormat" combined with read type "Kinetic": no example
  of this combination exists anywhere in this corpus.
- Two ``Plate:`` blocks in the same file sharing one plate name/ID
  (``errors/multi-plate-block_non-unique_plate_ID.txt``) - ambiguous for
  both this parser's per-plate grouping and for ``Group:`` block linking.
- A declared ``##BLOCKS=`` count exceeding the number of ``~End`` markers
  actually present (``errors/header_size_mismatch.txt``), or a measurement
  table missing rows/readings it declared.

Specification sources:
  - Benchling, "Molecular Devices, SoftMaxPro Configuration Guide" (confirms
    "Date Last Saved" as the sole measurement-time field and that Notes
    sections are not parsed):
    https://help.benchling.com/hc/en-us/articles/21197206042125-Molecular-Devices-SoftMaxPro-Configuration-Guide
  - Molecular Devices / mdc.custhelp.com, "SoftMax Pro 6 and 7.0: Enabling
    and configuring the Auto Save feature" (confirms "Raw" vs "Reduced"
    export semantics - Reduced holds post-calculation values, e.g. a
    two-wavelength ratio):
    https://mdc.custhelp.com/app/answers/detail/a_id/20318/~/softmax%C2%AE-pro-6-and-7.0:-enabling-and-configuring-the-auto-save-feature
  - Molecular Devices, "SoftMax Pro Software User Guide" v7.1 (export
    dialog PLATE/TIME format naming):
    https://www.moleculardevices.com/sites/default/files/en/assets/user-guide/br/softmax-pro-user-guide-v7-1.pdf
  - Molecular Devices, "SoftMax Pro Software User Guide" v6 (documents
    "Well Scan" as a distinct read type, and "Time Resolved" (TRF) as a
    distinct read mode from standard Fluorescence):
    https://www.moleculardevices.com/sites/default/files/en/assets/user-guide/br/softmax-pro-user-guide-v6.pdf
  - Molecular Devices, SpectraMax M2/M2e User Guide (confirms Endpoint,
    Kinetic, Spectrum and Well Scan as the instrument's read types):
    https://acmerevival.com/wp-content/uploads/2021/06/Molecular-Devices-M2-User-Manual.pdf
  - Benchling ``allotropy`` open-source parser (MIT-licensed; used as
    format documentation only, shipped under
    ``reference_implementations/moldev_softmax_pro/`` alongside
    ``ALLOTROPY_LICENSE.txt`` - see the module docstrings there for the
    exact header field breakdown this module's header parsing was
    cross-checked against): ``softmax_pro_structure.py``,
    ``softmax_pro_data_creator.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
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
    ScanPosition,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
#: well count -> (columns, rows), the SBS microplate standard.
NUM_WELLS_TO_DIMENSIONS: dict[int, tuple[int, int]] = {
    6: (3, 2),
    12: (4, 3),
    24: (6, 4),
    48: (8, 6),
    96: (12, 8),
    384: (24, 16),
    1536: (48, 32),
}

_SENTINELS = {"", " ", "nan", "masked", "range?", "error", "???"}
_BLOCKS_RE = re.compile(r"^##BLOCKS=\s*(\d+)")
_TIME_RE = re.compile(r"^(\d+):(\d+)(?::(\d+))?$")
_DATE_LAST_SAVED_RE = re.compile(r"Date Last Saved:\s*(.+?)\s*$")


# --------------------------------------------------------------------------- #
# Low-level text helpers
# --------------------------------------------------------------------------- #
def _decode(raw: bytes) -> tuple[str, str]:
    """Return (decoded_text, encoding_name)."""
    if raw[:2] == b"\xff\xfe":
        text = raw.decode("utf-16-le", errors="replace")
        encoding = "utf-16-le"
    elif raw[:2] == b"\xfe\xff":
        text = raw.decode("utf-16-be", errors="replace")
        encoding = "utf-16-be"
    else:
        try:
            text = raw.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
            encoding = "latin-1"
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, encoding


def _cells(line: str) -> list[str]:
    return line.split("\t")


def _to_float_or_none(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = raw.strip()
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1].strip()
    if s.lower() in _SENTINELS:
        return None
    s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _time_to_seconds(s: str) -> float | None:
    m = _TIME_RE.match(s.strip())
    if not m:
        return None
    a, b, c = m.group(1), m.group(2), m.group(3)
    if c is not None:
        return float(int(a) * 3600 + int(b) * 60 + int(c))
    return float(int(a) * 60 + int(b))


def _row_letter(idx: int) -> str:
    """0 -> 'A', 25 -> 'Z', 26 -> 'AA', ... (1536-well plates need 32 rows)."""
    n = idx + 1
    letters = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _skip_blank(lines: list[str], pos: int) -> int:
    """Skip separator lines between readings/blocks. A separator can be a
    truly empty line OR a line made up of nothing but tab characters (both
    shapes occur in this corpus); a genuinely missing data row is instead
    detected inside `_read_row_set` via an *exact* empty-string check, so
    this permissive skip never masks a missing-row error."""
    while pos < len(lines) and lines[pos].strip() == "":
        pos += 1
    return pos


def _parse_date_last_saved(text: str) -> tuple[datetime | None, str | None]:
    m = _DATE_LAST_SAVED_RE.search(text)
    if not m:
        return None, None
    raw_date = m.group(1).strip()
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S"):
        try:
            return datetime.strptime(raw_date, fmt), raw_date
        except ValueError:
            continue
    return None, raw_date


# --------------------------------------------------------------------------- #
# Block splitting
# --------------------------------------------------------------------------- #
def _split_blocks(lines: list[str]) -> list[list[str]]:
    if not lines:
        raise ValueError("Empty file: not a SoftMax Pro export.")
    m = _BLOCKS_RE.match(lines[0].strip())
    if not m:
        raise ValueError(
            "Not a SoftMax Pro export: first line must be '##BLOCKS= N', got "
            f"{lines[0]!r}."
        )
    n_blocks = int(m.group(1))

    blocks: list[list[str]] = []
    pos = 1
    for block_num in range(n_blocks):
        start = pos
        found_end = False
        while pos < len(lines):
            if lines[pos].strip() == "~End":
                found_end = True
                break
            pos += 1
        if not found_end:
            # Tolerate a missing '~End' on the LAST declared block only: some
            # real files (e.g. no_measurements.txt) are truncated right at
            # EOF with no final terminator but are otherwise well-formed.
            # A missing terminator on any earlier block is a genuine
            # under-count and still raises.
            if block_num == n_blocks - 1 and pos > start:
                blocks.append(lines[start:pos])
                break
            raise ValueError(
                f"Declared ##BLOCKS= {n_blocks} but only found {block_num} '~End' "
                "block terminators before the file ended."
            )
        blocks.append(lines[start:pos])
        pos += 1  # skip the ~End line
        while pos < len(lines) and lines[pos].strip() == "":
            pos += 1
    return blocks


def _classify_block(block_lines: list[str]) -> str:
    for line in block_lines:
        if line.strip() == "":
            continue
        if line.startswith("Plate:"):
            return "plate"
        if line.startswith("Group:"):
            return "group"
        if line.strip().startswith("Note"):
            return "note"
        raise ValueError(
            "Unrecognized block: expected a line starting with 'Plate:', "
            f"'Group:' or 'Note', got {line!r}."
        )
    return "empty"


# --------------------------------------------------------------------------- #
# Plate header
# --------------------------------------------------------------------------- #
@dataclass
class PlateHeader:
    name: str
    export_format: str
    read_type: str
    read_mode: str
    data_type: str
    kinetic_points: int
    num_wavelengths: int
    wavelengths: list[float]
    num_wells: int
    num_columns: int
    num_rows: int
    excitation_wavelengths: list[float] | None = None
    cutoff_filters: list[float] | None = None
    pmt_gain: str | None = None
    reads_per_well: float | None = None
    scan_position: str | None = None
    measurement_type: MeasurementType = MeasurementType.ULTRAVIOLET_ABSORBANCE
    unit: str = "AU"


def _parse_wavelength_list(s: str) -> list[float]:
    if not s or not s.strip():
        return []
    return [float(x) for x in s.split()]


def _wavelengths_from_range(start: str, end: str, step: str) -> list[float]:
    start_f, end_f, step_f = float(start), float(end), float(step)
    n = int(round((end_f - start_f) / step_f)) + 1
    return [round(start_f + step_f * i, 6) for i in range(n)]


def _dimensions_for(num_wells: int, plate_name: str) -> tuple[int, int]:
    dims = NUM_WELLS_TO_DIMENSIONS.get(num_wells)
    if dims is None:
        known = ", ".join(str(k) for k in sorted(NUM_WELLS_TO_DIMENSIONS))
        raise ValueError(
            f"plate '{plate_name}': unsupported well count {num_wells} "
            f"(supported: {known})."
        )
    return dims  # (columns, rows)


def _parse_plate_header(fields: list[str], line_no: int) -> PlateHeader:
    def f(i: int) -> str:
        return fields[i].strip() if i < len(fields) else ""

    name = f(1)
    export_format = f(3)
    read_type = f(4)
    read_mode = f(5)

    if export_format not in ("PlateFormat", "TimeFormat"):
        raise ValueError(
            f"plate '{name}' (line {line_no}): unsupported export format "
            f"{export_format!r}; expected 'PlateFormat' or 'TimeFormat'."
        )
    if read_type not in ("Endpoint", "Kinetic", "Spectrum"):
        raise ValueError(
            f"plate '{name}' (line {line_no}): unsupported read type "
            f"{read_type!r}. Only Endpoint, Kinetic and Spectrum are "
            "supported ('Well Scan' adds a per-well scan-position axis with "
            "no representation in this schema's Domain - see module "
            "docstring)."
        )

    if read_mode == "Absorbance":
        data_type = f(6)
        kinetic_points_raw = f(8)
        start_wl, end_wl, wl_step = f(11), f(12), f(13)
        num_wavelengths_raw, wavelengths_str = f(14), f(15)
        num_wells_raw = f(18)
        measurement_type = MeasurementType.ULTRAVIOLET_ABSORBANCE
        unit = "AU"
        excitation_wavelengths = None
        cutoff_filters = None
        pmt_gain = None
        reads_per_well = None
        scan_position = None
    elif read_mode == "Fluorescence":
        raw_scan_position = f(6)
        data_type = f(7)
        kinetic_points_raw = f(9)
        start_wl, end_wl, wl_step = f(12), f(13), f(14)
        num_wavelengths_raw, wavelengths_str = f(15), f(16)
        num_wells_raw = f(19)
        excitation_str = f(20)
        cutoff_mode = f(21)
        cutoff_filters_str = f(22)
        reads_per_well = _to_float_or_none(f(25))
        pmt_gain = f(26) or None
        excitation_wavelengths = (
            _parse_wavelength_list(excitation_str) if excitation_str else None
        )
        cutoff_filters = (
            _parse_wavelength_list(cutoff_filters_str)
            if cutoff_mode == "Manual" and cutoff_filters_str
            else None
        )
        scan_position = {"TRUE": "bottom", "FALSE": "top"}.get(raw_scan_position)
        measurement_type = MeasurementType.FLUORESCENCE
        unit = "RFU"
        if read_type == "Spectrum":
            raise ValueError(
                f"plate '{name}' (line {line_no}): Spectrum read type is not "
                "supported for Fluorescence plates (only Absorbance spectra "
                "occur in this format)."
            )
    elif read_mode == "Luminescence":
        data_type = f(6)
        kinetic_points_raw = f(8)
        start_wl, end_wl, wl_step = f(11), f(12), f(13)
        num_wavelengths_raw, wavelengths_str = f(14), f(15)
        num_wells_raw = f(18)
        reads_per_well = _to_float_or_none(f(24))
        pmt_gain = f(25) or None
        excitation_wavelengths = None
        cutoff_filters = None
        scan_position = None
        measurement_type = MeasurementType.LUMINESCENCE
        unit = "RLU"
        if read_type == "Spectrum":
            raise ValueError(
                f"plate '{name}' (line {line_no}): Spectrum read type is not "
                "supported for Luminescence plates (only Absorbance spectra "
                "occur in this format)."
            )
    else:
        raise ValueError(
            f"plate '{name}' (line {line_no}): unsupported read mode "
            f"{read_mode!r}. Only Absorbance, Fluorescence and Luminescence "
            "are supported ('Time Resolved' has no valid non-Well-Scan "
            "example in this corpus to verify a field layout against - see "
            "module docstring)."
        )

    if read_type == "Spectrum":
        num_wavelengths = int(_to_float_or_none(kinetic_points_raw) or 0)
        wavelengths = _wavelengths_from_range(start_wl, end_wl, wl_step)
    else:
        num_wavelengths = int(_to_float_or_none(num_wavelengths_raw) or 1)
        wavelengths = _parse_wavelength_list(wavelengths_str)
    if len(wavelengths) != num_wavelengths:
        raise ValueError(
            f"plate '{name}' (line {line_no}): header declares "
            f"{num_wavelengths} wavelength(s) but lists {len(wavelengths)}."
        )

    kinetic_points = int(_to_float_or_none(kinetic_points_raw) or 1)
    num_wells = int(_to_float_or_none(num_wells_raw) or 0)
    num_columns, num_rows = _dimensions_for(num_wells, name)

    return PlateHeader(
        name=name,
        export_format=export_format,
        read_type=read_type,
        read_mode=read_mode,
        data_type=data_type,
        kinetic_points=kinetic_points,
        num_wavelengths=num_wavelengths,
        wavelengths=wavelengths,
        num_wells=num_wells,
        num_columns=num_columns,
        num_rows=num_rows,
        excitation_wavelengths=excitation_wavelengths,
        cutoff_filters=cutoff_filters,
        pmt_gain=pmt_gain,
        reads_per_well=reads_per_well,
        scan_position=scan_position,
        measurement_type=measurement_type,
        unit=unit,
    )


# --------------------------------------------------------------------------- #
# PlateFormat table reading
# --------------------------------------------------------------------------- #
def _read_row_set(
    lines: list[str], pos: int, num_rows: int
) -> tuple[list[list[str]] | None, int]:
    rows: list[list[str]] = []
    for _ in range(num_rows):
        if pos >= len(lines) or lines[pos] == "":
            return None, pos
        rows.append(_cells(lines[pos]))
        pos += 1
    return rows, pos


def _read_plate_format_non_spectrum(
    lines: list[str], pos: int, header: PlateHeader
) -> tuple[dict[int, dict[str, list[float | None]]], list[float] | None, list[float | None], int]:
    """Returns (values[wavelength_idx][well] -> list aligned to readings,
    times (None for Endpoint), temps (one per reading), new_pos)."""
    is_kinetic = header.read_type == "Kinetic"
    n_expected = header.kinetic_points if is_kinetic else 1
    well_ids = [
        f"{_row_letter(r)}{c + 1}"
        for r in range(header.num_rows)
        for c in range(header.num_columns)
    ]
    values: dict[int, dict[str, list[float | None]]] = {
        w: {well: [] for well in well_ids} for w in range(header.num_wavelengths)
    }
    times: list[float] | None = [] if is_kinetic else None
    temps: list[float | None] = []

    count = 0
    while count < n_expected:
        if count > 0:
            pos = _skip_blank(lines, pos)
        if is_kinetic:
            if pos >= len(lines):
                break
            t = _time_to_seconds(_cells(lines[pos])[0])
            if t is None:
                break
        rows, pos = _read_row_set(lines, pos, header.num_rows)
        if rows is None:
            raise ValueError(
                f"plate '{header.name}': expected {header.num_rows} rows for "
                f"reading {count + 1} of {n_expected}, ran out of data."
            )
        if is_kinetic:
            times.append(t)  # type: ignore[arg-type]
        temps.append(_to_float_or_none(rows[0][1]) if len(rows[0]) > 1 else None)
        for row_idx, row in enumerate(rows):
            row_letter = _row_letter(row_idx)
            for w in range(header.num_wavelengths):
                start = 2 + w * (header.num_columns + 1)
                for c in range(header.num_columns):
                    idx = start + c
                    well = f"{row_letter}{c + 1}"
                    val = _to_float_or_none(row[idx]) if idx < len(row) else None
                    values[w][well].append(val)
        count += 1
        if pos < len(lines) and lines[pos] == "":
            pos += 1

    if count < n_expected:
        raise ValueError(
            f"plate '{header.name}': declared {n_expected} kinetic reading(s) "
            f"but only found {count} before the data ended."
        )
    return values, times, temps, pos


def _read_plate_format_spectrum(
    lines: list[str], pos: int, header: PlateHeader
) -> tuple[dict[str, list[float | None]], list[float | None], int]:
    well_ids = [
        f"{_row_letter(r)}{c + 1}"
        for r in range(header.num_rows)
        for c in range(header.num_columns)
    ]
    values: dict[str, list[float | None]] = {well: [] for well in well_ids}
    temps: list[float | None] = []

    for wl_idx, wl in enumerate(header.wavelengths):
        if wl_idx > 0:
            pos = _skip_blank(lines, pos)
        rows, pos = _read_row_set(lines, pos, header.num_rows)
        if rows is None:
            raise ValueError(
                f"plate '{header.name}': expected {header.num_wavelengths} "
                f"spectrum wavelength blocks, ran out of data after {wl_idx}."
            )
        row0_wl = _to_float_or_none(rows[0][0])
        if row0_wl is not None and abs(row0_wl - wl) > 1e-6:
            raise ValueError(
                f"plate '{header.name}': spectrum block {wl_idx} is labeled "
                f"{row0_wl} nm but the header's wavelength range expects "
                f"{wl} nm at this position."
            )
        temps.append(_to_float_or_none(rows[0][1]) if len(rows[0]) > 1 else None)
        for row_idx, row in enumerate(rows):
            row_letter = _row_letter(row_idx)
            for c in range(header.num_columns):
                idx = 2 + c
                well = f"{row_letter}{c + 1}"
                val = _to_float_or_none(row[idx]) if idx < len(row) else None
                values[well].append(val)
        if pos < len(lines) and lines[pos] == "":
            pos += 1
    return values, temps, pos


# --------------------------------------------------------------------------- #
# TimeFormat table reading
# --------------------------------------------------------------------------- #
def _read_time_format_non_spectrum(
    lines: list[str], pos: int, header: PlateHeader
) -> tuple[dict[int, dict[str, list[float | None]]], list[str], list[float | None], int]:
    if header.read_type == "Kinetic":
        raise ValueError(
            f"plate '{header.name}': TimeFormat + Kinetic is not supported "
            "(no example of this combination exists in this corpus to "
            "verify the elapsed-time semantics against)."
        )
    if pos >= len(lines):
        raise ValueError(f"plate '{header.name}': missing column header row.")
    columns = _cells(lines[pos])
    pos += 1
    if len(columns) < 3:
        raise ValueError(
            f"plate '{header.name}': column header row has {len(columns)} "
            "field(s), expected at least 3 (time, temperature, >=1 well)."
        )
    well_ids = [c.strip() for c in columns[2:]]

    values: dict[int, dict[str, list[float | None]]] = {
        w: {well: [] for well in well_ids} for w in range(header.num_wavelengths)
    }
    temps: list[float | None] = []
    for w in range(header.num_wavelengths):
        if w > 0:
            pos = _skip_blank(lines, pos)
        if pos >= len(lines):
            raise ValueError(
                f"plate '{header.name}': expected a data row for wavelength "
                f"index {w}, found none."
            )
        row = _cells(lines[pos])
        pos += 1
        if len(row) < 2 + len(well_ids):
            raise ValueError(
                f"plate '{header.name}': data row has {len(row)} field(s) but "
                f"the column header declares {2 + len(well_ids)} "
                "(temperature + wells) - header/row size mismatch."
            )
        temps.append(_to_float_or_none(row[1]))
        for i, well in enumerate(well_ids):
            values[w][well].append(_to_float_or_none(row[2 + i]))
    if pos < len(lines) and lines[pos] == "":
        pos += 1
    return values, well_ids, temps, pos


def _read_time_format_spectrum(
    lines: list[str], pos: int, header: PlateHeader
) -> tuple[dict[str, list[float | None]], list[str], list[float | None], int]:
    if pos >= len(lines):
        raise ValueError(f"plate '{header.name}': missing column header row.")
    columns = _cells(lines[pos])
    pos += 1
    well_ids = [c.strip() for c in columns[2:]]

    values: dict[str, list[float | None]] = {well: [] for well in well_ids}
    temps: list[float | None] = []
    for wl_idx, wl in enumerate(header.wavelengths):
        if wl_idx > 0:
            pos = _skip_blank(lines, pos)
        if pos >= len(lines):
            raise ValueError(
                f"plate '{header.name}': expected {header.num_wavelengths} "
                f"spectrum rows, ran out of data after {wl_idx}."
            )
        row = _cells(lines[pos])
        pos += 1
        row_wl = _to_float_or_none(row[0])
        if row_wl is not None and abs(row_wl - wl) > 1e-6:
            raise ValueError(
                f"plate '{header.name}': spectrum row {wl_idx} is labeled "
                f"{row_wl} nm but the header's wavelength range expects "
                f"{wl} nm at this position."
            )
        if len(row) < 2 + len(well_ids):
            raise ValueError(
                f"plate '{header.name}': spectrum data row has {len(row)} "
                f"field(s), header declares {2 + len(well_ids)}."
            )
        temps.append(_to_float_or_none(row[1]))
        for i, well in enumerate(well_ids):
            values[well].append(_to_float_or_none(row[2 + i]))
    if pos < len(lines) and lines[pos] == "":
        pos += 1
    return values, well_ids, temps, pos


# --------------------------------------------------------------------------- #
# Group block
# --------------------------------------------------------------------------- #
@dataclass
class GroupRow:
    well: str
    sample: str | None
    plate: str | None


@dataclass
class GroupBlockData:
    name: str
    rows: list[GroupRow] = field(default_factory=list)
    summaries: dict[str, float | str] = field(default_factory=dict)


def _parse_group_block(block_lines: list[str]) -> GroupBlockData:
    idx = 0
    while idx < len(block_lines) and block_lines[idx].strip() == "":
        idx += 1
    if idx >= len(block_lines) or not block_lines[idx].startswith("Group:"):
        raise ValueError("expected a 'Group:' line to start a Group block.")
    name = block_lines[idx][len("Group:") :].strip()
    idx += 1

    result = GroupBlockData(name=name)
    if idx >= len(block_lines):
        return result

    header_row = [h.strip() for h in _cells(block_lines[idx])]
    idx += 1

    def find_col(*names: str) -> int | None:
        for n in names:
            if n in header_row:
                return header_row.index(n)
        return None

    sample_idx = find_col("Sample")
    well_idx = find_col("Well", "Wells")
    plate_idx = find_col("WellPlateName")

    last_sample: str | None = None
    while idx < len(block_lines) and block_lines[idx].strip() != "":
        cells = _cells(block_lines[idx])
        idx += 1
        if well_idx is None or well_idx >= len(cells):
            continue
        well = cells[well_idx].strip()
        if not well:
            continue
        sample = cells[sample_idx].strip() if sample_idx is not None and sample_idx < len(cells) else ""
        if sample:
            last_sample = sample
        plate = None
        if plate_idx is not None and plate_idx < len(cells):
            plate = cells[plate_idx].strip() or None
        result.rows.append(GroupRow(well=well, sample=last_sample, plate=plate))

    # Skip blank line(s) + "Group Column" formula table, looking for an
    # optional "Group Summaries" section (best-effort - never raises: these
    # are supplementary calculated-data provenance, not core measurements).
    while idx < len(block_lines):
        line = block_lines[idx].strip()
        if line == "Group Summaries":
            idx += 1
            while idx < len(block_lines) and block_lines[idx].strip() != "":
                parts = _cells(block_lines[idx])
                idx += 1
                if len(parts) >= 3:
                    val = _to_float_or_none(parts[2])
                    result.summaries[parts[0].strip()] = (
                        val if val is not None else parts[2].strip()
                    )
            break
        idx += 1
    return result


# --------------------------------------------------------------------------- #
# Device control / group assembly helpers
# --------------------------------------------------------------------------- #
def _device_control_for(header: PlateHeader, wavelength: float | None) -> DeviceControl:
    detector_wavelength = None
    excitation_wavelength = None
    emission_wavelength = None

    if header.read_mode == "Absorbance":
        if wavelength is not None:
            detector_wavelength = Quantity(value=wavelength, unit="nm")
    elif header.read_mode == "Fluorescence":
        if wavelength is not None:
            emission_wavelength = Quantity(value=wavelength, unit="nm")
    elif header.read_mode == "Luminescence":
        if wavelength is not None and wavelength != 0:
            detector_wavelength = Quantity(value=wavelength, unit="nm")

    scan_position = None
    if header.scan_position == "top":
        scan_position = ScanPosition.TOP
    elif header.scan_position == "bottom":
        scan_position = ScanPosition.BOTTOM

    number_of_averages = None
    if header.reads_per_well is not None and float(header.reads_per_well).is_integer():
        number_of_averages = int(header.reads_per_well)

    return DeviceControl(
        measurement_type=header.measurement_type,
        detector_wavelength=detector_wavelength,
        excitation_wavelength=excitation_wavelength,
        emission_wavelength=emission_wavelength,
        scan_position=scan_position,
        number_of_averages=number_of_averages,
        detector_gain=header.pmt_gain,
    )


def _apply_excitation(dc: DeviceControl, header: PlateHeader, idx: int) -> DeviceControl:
    if header.excitation_wavelengths and idx < len(header.excitation_wavelengths):
        return dc.model_copy(
            update={
                "excitation_wavelength": Quantity(
                    value=header.excitation_wavelengths[idx], unit="nm"
                )
            }
        )
    return dc


# --------------------------------------------------------------------------- #
# Top-level entrypoint
# --------------------------------------------------------------------------- #
def parse_softmax_pro_file(  # noqa: C901, PLR0912, PLR0915
    file: Any, file_name: str
) -> UnifiedPlateReaderOutput:
    """Parse a Molecular Devices SoftMax Pro ``##BLOCKS=`` .txt export."""
    raw = file.read() if hasattr(file, "read") else bytes(file)
    text, encoding = _decode(raw)
    lines = text.split("\n")
    blocks = _split_blocks(lines)

    date_last_saved: datetime | None = None
    date_last_saved_raw: str | None = None
    for line in reversed(lines):
        if "Date Last Saved" in line:
            date_last_saved, date_last_saved_raw = _parse_date_last_saved(line)
            break

    notes: list[str] = []
    group_blocks: list[GroupBlockData] = []
    plate_order: list[str] = []
    plate_headers: dict[str, PlateHeader] = {}
    # plate_name -> list of (wavelength_or_None, domain, measure_unit,
    # device_control, series_values: dict[well]->values/scalar, temps, aux)
    plate_group_specs: dict[str, list[dict[str, Any]]] = {}

    for block_lines in blocks:
        kind = _classify_block(block_lines)
        if kind == "note":
            note_text = "\n".join(line for line in block_lines if line.strip() != "")
            if note_text:
                notes.append(note_text)
            continue
        if kind == "empty":
            continue
        if kind == "group":
            group_blocks.append(_parse_group_block(block_lines))
            continue

        # kind == "plate"
        header_line_idx = next(
            i for i, line in enumerate(block_lines) if line.strip() != ""
        )
        header = _parse_plate_header(
            _cells(block_lines[header_line_idx]), header_line_idx + 1
        )
        if header.name in plate_headers:
            raise ValueError(
                f"Plate IDs must be unique within a file; '{header.name}' is "
                "used by more than one Plate block."
            )
        plate_headers[header.name] = header
        plate_order.append(header.name)

        pos = header_line_idx + 1
        specs: list[dict[str, Any]] = []

        if header.data_type not in ("Raw", "Both"):
            # "Reduced" data type: this plate block exports only SoftMax
            # Pro's post-calculation values (e.g. a wavelength ratio), which
            # this schema has no field for (see module docstring) - record
            # the plate (metadata/geometry) but emit no MeasurementGroups
            # for it rather than misreading the Reduced table as raw data.
            plate_group_specs[header.name] = []
            continue

        if header.read_type == "Spectrum":
            if header.export_format == "PlateFormat":
                pos += 1  # decorative column-label row
                values, temps, pos = _read_plate_format_spectrum(block_lines, pos, header)
            else:
                values, well_ids, temps, pos = _read_time_format_spectrum(
                    block_lines, pos, header
                )
            domain = Domain(name="wavelength", unit="nm", values=list(header.wavelengths))
            aux = []
            if any(t is not None for t in temps):
                aux.append(AuxiliarySeries(name="temperature", unit="C", values=temps))
            device_control = _device_control_for(header, None)
            specs.append(
                {
                    "device_control": device_control,
                    "domain": domain,
                    "values": values,
                    "auxiliary": aux,
                }
            )
        else:
            if header.export_format == "PlateFormat":
                pos += 1  # decorative column-label row
                values_by_wl, times, temps, pos = _read_plate_format_non_spectrum(
                    block_lines, pos, header
                )
            else:
                values_by_wl, well_ids, temps, pos = _read_time_format_non_spectrum(
                    block_lines, pos, header
                )
                times = None
            domain = (
                Domain(name="elapsed time", unit="s", values=times) if times else None
            )
            for wl_idx in range(header.num_wavelengths):
                wl = header.wavelengths[wl_idx] if wl_idx < len(header.wavelengths) else None
                device_control = _device_control_for(header, wl)
                device_control = _apply_excitation(device_control, header, wl_idx)
                aux = []
                if domain is not None and any(t is not None for t in temps):
                    aux.append(
                        AuxiliarySeries(name="temperature", unit="C", values=temps)
                    )
                elif domain is None and temps and temps[0] is not None:
                    device_control = device_control.model_copy(
                        update={"compartment_temperature": Quantity(value=temps[0], unit="C")}
                    )
                specs.append(
                    {
                        "device_control": device_control,
                        "domain": domain,
                        "values": values_by_wl[wl_idx],
                        "auxiliary": aux,
                    }
                )

        plate_group_specs[header.name] = specs

    # ---- link Group blocks to (plate, well) -> (sample, group name) -----
    single_plate = plate_order[0] if len(plate_order) == 1 else None
    group_links: dict[tuple[str, str], tuple[str | None, str]] = {}
    group_summaries: dict[str, dict[str, Any]] = {}
    for gb in group_blocks:
        if gb.summaries:
            group_summaries[gb.name] = gb.summaries
        for row in gb.rows:
            plate = row.plate or single_plate
            if plate is None or plate not in plate_headers:
                continue
            group_links[(plate, row.well)] = (row.sample, gb.name)

    # ---- assemble MeasurementGroups --------------------------------------
    measurement_groups: list[MeasurementGroup] = []
    for plate_name in plate_order:
        header = plate_headers[plate_name]
        for spec in plate_group_specs[plate_name]:
            series_list: list[Series] = []
            for well, well_values in spec["values"].items():
                sample_id, group_id = group_links.get((plate_name, well), (None, None))
                if spec["domain"] is None:
                    scalar = well_values[0] if well_values else None
                    if scalar is None:
                        continue
                    series_list.append(
                        Series(
                            location=well,
                            value=scalar,
                            sample_identifier=sample_id,
                            group_identifier=group_id,
                        )
                    )
                else:
                    if all(v is None for v in well_values):
                        continue
                    series_list.append(
                        Series(
                            location=well,
                            values=well_values,
                            sample_identifier=sample_id,
                            group_identifier=group_id,
                        )
                    )
            if not series_list:
                continue
            measurement_groups.append(
                MeasurementGroup(
                    device_control=spec["device_control"],
                    measure_unit=header.unit,
                    domain=spec["domain"],
                    series=series_list,
                    auxiliary=spec["auxiliary"],
                    plate_well_count=header.num_wells,
                )
            )

    # ---- file-level metadata ----------------------------------------------
    first_header = plate_headers[plate_order[0]] if plate_order else None
    experiment_type = None
    if plate_headers:
        read_types = {h.read_type for h in plate_headers.values()}
        if len(read_types) == 1:
            experiment_type = ExperimentType((next(iter(read_types))).lower())

    well_counts_by_plate = {name: plate_headers[name].num_wells for name in plate_order}
    distinct_well_counts = set(well_counts_by_plate.values())

    supported_types = sorted(
        {h.measurement_type for h in plate_headers.values()}, key=lambda m: m.value
    )

    custom_info: dict[str, Any] = {
        "plate_names": plate_order,
        "date_last_saved_raw": date_last_saved_raw,
    }
    if notes:
        custom_info["notes"] = notes
    if group_summaries:
        custom_info["group_summaries"] = group_summaries
    if len(distinct_well_counts) > 1:
        custom_info["plate_well_count_by_plate"] = well_counts_by_plate

    plate_layout_columns = first_header.num_columns if first_header else None
    plate_layout_rows = first_header.num_rows if first_header else None

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format="txt", encoding=encoding),
        software=SoftwareMetadata(software_name="SoftMax Pro"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.MOLECULAR_DEVICES,
            supported_measurement_types=supported_types,
        ),
        experiment=ExperimentMetadata(
            experiment_type=experiment_type,
            measurement_time=date_last_saved,
            well_count=first_header.num_wells if first_header else None,
            plate_layout_columns=plate_layout_columns,
            plate_layout_rows=plate_layout_rows,
        ),
        custom_info=custom_info,
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=measurement_groups)


def parse_moldev_softmax_pro_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Alias matching the ``moldev_softmax_pro`` module name, for callers
    that look up entrypoints by ``parse_<module>_file``."""
    return parse_softmax_pro_file(file, file_name)
