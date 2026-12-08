r"""Parser: BMG LABTECH SMART Control xlsx export -> UnifiedPlateReaderOutput.

The files this targets are xlsx workbooks written by BMG LABTECH SMART Control
(the software name is taken from the `Path` header field,
`C:\Program Files (x86)\BMG\SMART Control\user\Data`, and from the allotropy
reference implementation's constants). One workbook covers one protocol run.
This is a different workbook shape from the MARS xlsx export in
`spectrostarnano.py` (a single sheet with a `Well | Content` list) and from the
MARS CSV plate grid in `bmg_mars.py`; metadata field NAMES are shared with both
(`User`, `Path`, `Test ID`, `Test Name`, `Date`, `Time`, `ID1..ID3`) and are
mapped to the same schema fields here. Which reader models emit this workbook
is NOT stated in the files and is not asserted here.

Everything below was derived from the two raw workbooks and the reference
implementation in this corpus - see the PROVENANCE NOTE under
`Specification sources:`. Statements that generalise beyond what those two
files show are marked as such.

--------------------------------------------------------------------------
FILE FORMAT
--------------------------------------------------------------------------
Container
  Office Open XML workbook (`.xlsx`), read with openpyxl in `data_only` mode -
  the sheets hold literal values, not formulas. Three worksheets are present,
  and all three are REQUIRED (sheet names are matched case-insensitively after
  stripping surrounding whitespace):

    "Microplate End point"   plate-grid view: numbered blocks
    "Table End point"        transposed per-well table (the measurement source)
    "Protocol Information"   instrument settings

  The sheet-name suffix states the run shape: `... End point` for an endpoint
  protocol in both corpus files. The `... Kinetic` / `... Spectrum` /
  `... Well Scan` suffixes this parser rejects by name are an EXTRAPOLATION
  from that naming pattern - no such workbook exists in the corpus - so the
  rejection is written as a guard that fires only when the End point sheets are
  absent, never as a positive identification of those run shapes.

Shared header block (rows 1-10 of every sheet, column A only)
  Ten single-cell strings, each `Key: Value` (colon SPACE):
    User: <analyst>
    Path: <data directory>
    Test ID: <n>
    Test Name: <protocol>
    Date: <m>/<d>/<yyyy>
    Time: <h>:<mm>:<ss> <AM|PM>
    ID1: <free text>
    ID2: <free text>              (often "<date>,<time>" of protocol start)
    ID3: <free text>              (plate identifier in the corpus files)
    <read-mode label>             e.g. "Fluorescence (FI)" - NO colon
  On "Microplate End point" this block starts at row 3, elsewhere at row 1, so
  it is located by scanning, never by row number. Cells whose text has no ": "
  are collected as bare labels; the read-mode label is one of those.

"Protocol Information"
  Column A = label, column B = value. Section banner rows have only column A,
  padded with spaces: " Basic settings ", " Endpoint settings ",
  " Optic settings ", " General settings ". Labels end with a colon
  (`Excitation:`), which is stripped. Some rows are FLAG rows: column A holds a
  bare phrase and column B is empty - `Top optic used` (or `Bottom optic used`)
  is the only statement of the optic side in the file, so its presence, not its
  value, carries the meaning. Keys observed in the corpus:
    Measurement type:                 "Fluorescence (FI)"
    Microplate name:                  "NUNC 96"      (trailing token = wells)
    No. of flashes per well:          20
    Presetname:                       "Fluorescein (FITC) *"
    Excitation:                       "480-14"       <centre>-<bandwidth> in nm
    Dichroic filter:                  "auto 496"
    Emission:                         "520-30"       <centre>-<bandwidth> in nm
    Gain obtained by:                 "enhanced dynamic range"
    Focal height obtained by:         free text
    Focal height  [mm]:               5.9            (NOTE: two spaces in key)
    Well used for focus adjustment:   "D8"
    Spoon type:, Injection needle holder type:, Settling time [s]:,
    Reading direction:, Target temperature [degC]:,
    Target concentration O2 [%]:, Target concentration CO2 [%]:
  `Target temperature [°C]` (and the O2/CO2 targets) hold the literal string
  `set off` when the feature is disabled - a sentinel, not a number.

"Table End point"  (the measurement source; TRANSPOSED)
  After the shared header block and a blank row, a row whose first cell is
  `Well` starts the table. Each subsequent ROW is one variable and each COLUMN
  is one well, i.e. the transpose of the usual layout:
    Well                                          | A01 | A02 | ... | H12
    Content                                       | Standard S1 | ... | Blank B
    Standard Concentrations [ng/mL]               | 1000 | ...
    Dilutions                                     | 1 | 1 | ... | 500
     Raw Data (480-14/520-30)                     | 4180171 | ...
     Blank corrected based on Raw Data (480-14/...)| 4147291 | ...
  Variable labels are matched by prefix after stripping; the raw-data and
  blank-corrected labels carry a LEADING SPACE in the file. Only the wells
  actually laid out are present, so the table is 75 columns wide in one corpus
  file and 96 in the other - it is never the source of plate geometry. Blank
  cells in a variable row mean that variable does not apply to that well.

"Microplate End point"  (plate geometry + the same data as a grid)
  After the shared header block, numbered blocks `"<n>. <label>"` in column B:
    1. Layout
    2. Standard Concentrations in ng/mL
    3. Dilutions
    4. Raw Data (480-14/520-30)
    5. Blank corrected based on Raw Data (480-14/520-30)
  Each block is: a title row; a column-header row holding the physical column
  numbers `1..12` starting in column B (and, to the right, `Plate: <microplate
  name>`); then one row per physical plate row, the row label in column A. This
  is the plate's PHYSICAL grid extent and the only place it is stated
  explicitly. The block-5 header row additionally carries
  `Average of all blanks used` with its value two columns further right, and
  the rows below it carry `Used correction value(s):` /
  `Blank     <value>` annotations.

Well addresses
  Zero-padded in "Table End point" (`A01`), unpadded in the grid row labels
  (`A` + `1`). Normalised to the unpadded `A1` form used throughout this
  package. Rows are `A`..`H` here; the `A`..`Z` then `a`..`z` extension MARS
  uses for 1536-well plates is accepted by the same normaliser but no SMART
  Control corpus file exercises it.

Encoding / locale
  All text is xlsx-internal UTF-8; numbers arrive as Python floats from
  openpyxl, so no decimal-mark handling is needed for the data. The `Date` /
  `Time` header strings are locale-formatted text (M/D/YYYY with a 12-hour
  AM/PM clock in both corpus files) and are resolved with the same rule as the
  MARS CSV parser: a component > 12 must be the day; otherwise a 12-hour
  AM/PM clock implies M/D/Y and a 24-hour clock implies D/M/Y, with the
  assumption recorded in `custom_info["date_order_assumed"]` when it is
  load-bearing.

Sentinels
  Empty cell = not applicable / not measured. `set off` = feature disabled.
  `-` = no accessory fitted. None of these are converted to numbers.

--------------------------------------------------------------------------
READ MODES SUPPORTED
--------------------------------------------------------------------------
  Endpoint fluorescence intensity ("Fluorescence (FI)") - both corpus files.
  Endpoint absorbance and endpoint luminescence are handled by the same code
  path (the read-mode label selects measurement type and unit, and the raw-data
  row is found by its `Raw Data` label prefix regardless of optic naming), but
  NO corpus file exercises them, so that support is unverified.

READ MODES / VARIANTS NOT SUPPORTED (a clear ValueError is raised)
  * Kinetic, spectrum and well-scan protocols. Those export
    "Table Kinetic" / "Microplate Kinetic" (or Spectrum / Well Scan) sheets in
    which each well carries a cycle or wavelength vector; the sheet set and the
    per-well axis convention cannot be verified against any file in the corpus,
    so a workbook lacking the End point sheets is rejected by name.
  * Multi-chromatic / dual-emission endpoint protocols that write more than one
    `Raw Data (...)` row. Detected and rejected: mapping them would require
    knowing which optic block each row belongs to, which no corpus file shows.
  * Workbooks missing any of the three required sheets.
  * Detection modes other than absorbance / fluorescence / luminescence
    (Fluorescence Polarisation, TRF/TR-FRET, AlphaScreen, Nephelometry) - the
    label is reported in the error rather than mapped to a guessed unit.

--------------------------------------------------------------------------
SCHEMA-MAPPING DECISIONS
--------------------------------------------------------------------------
* ONE MeasurementGroup. An endpoint protocol has one device_control, one
  measure_unit and no domain, so the whole plate is a single group with
  `domain=None` and one scalar `Series` per well.
* measure_unit: fluorescence -> `"RFU"` (absorbance -> `"AU"`, luminescence ->
  `"RLU"` on the unexercised paths). The file states no unit.
* DERIVED DATA IS NOT EMITTED AS A MEASUREMENT. The
  `Blank corrected based on Raw Data (...)` row is calculated by SMART Control
  from the raw row and the blank average; the schema has no calculated-data
  container, so those per-well numbers are preserved verbatim in
  `custom_info["blank_corrected"]` (keyed by well) together with
  `custom_info["blank_corrected_label"]` and
  `custom_info["average_of_all_blanks_used"]`. Only the `Raw Data` row becomes
  `Series.value`. The same applies to
  `custom_info["standard_concentrations_ng_per_ml"]` and
  `custom_info["dilutions"]`: per-well vendor annotations, not signals.
* `Series.sample_identifier` <- the `Content` cell verbatim ("Standard S1",
  "Sample X1", "Blank B"). `Series.sample_role` <- the leading token of
  `Content` mapped to the schema enum (Standard -> STANDARD, Sample -> SAMPLE,
  Blank -> BLANK, Control -> CONTROL); any other non-empty content is SAMPLE
  and an empty cell leaves the role unset.
* device_control from "Protocol Information":
    `Excitation: 480-14`  -> excitation_wavelength 480 nm, excitation_bandwidth 14 nm
    `Emission: 520-30`    -> emission_wavelength 520 nm, detector_bandwidth 30 nm,
                             and detector_wavelength 520 nm as well (the emission
                             filter IS the detector setting)
    `No. of flashes per well` -> number_of_averages
    `Gain obtained by`        -> detector_gain (a descriptive string, which is
                                 what the schema field accepts; the numeric gain
                                 is not written to the file)
    `Focal height  [mm]`      -> detector_distance (mm)
    `Top optic used` flag     -> scan_position TOP; `Bottom optic used` -> BOTTOM.
                                 Nothing is set if neither flag is present.
                                 (The allotropy reference tests this key with a
                                 value lookup, which never matches a flag row, so
                                 it reports `bottom` for these top-read files;
                                 the flag text is taken at face value here.)
    `Target temperature [degC]` -> compartment_temperature ONLY when numeric;
                                 the literal `set off` is kept as
                                 `custom_info["target_temperature_raw"]`.
* PLATE GEOMETRY from the "Microplate End point" grid: `plate_layout_columns`
  is the count of printed column numbers and `plate_layout_rows` the count of
  printed row labels (8 x 12 in the corpus). `well_count` is their product, and
  it is cross-checked against the trailing integer of `Microplate name`
  ("NUNC 96" -> 96); a disagreement is surfaced in
  `custom_info["plate_geometry_mismatch"]` rather than silently resolved. The
  "Table End point" well count (75 in one corpus file) is never used for
  geometry - it lists only the wells the user laid out.
* `container_type` <- `Microplate name` verbatim (a named plate type, e.g.
  "NUNC 96", which is more informative than a synthesised "96-well plate").
* `experiment_identifier` <- `Test ID`; `protocol_name` <- `Test Name`;
  `analyst` <- `User`; `measurement_time` <- `Date` + `Time`. `ID1..ID3`,
  `Path`, the read-mode label, the raw-data label and every unmapped Protocol
  Information key go to `custom_info`.
* `device.model_number` is left None: SMART Control does not name the reader
  series anywhere in this workbook (the `Path` is the SMART Control install
  directory, not an instrument). `software.software_version` is likewise None.

Specification sources:
  PROVENANCE NOTE. Every statement about the workbook layout above (the three
  required sheets, the shared `Key: Value` header block, the Protocol
  Information label/value and flag rows, the TRANSPOSED Table End point
  block, the numbered Microplate End point grid blocks, the
  `<centre>-<bandwidth>` optic notation, the `set off` sentinel and the
  `Average of all blanks used` cell position) was reverse-engineered from the
  two raw workbooks listed below together with the MIT-licensed allotropy
  reference implementation shipped in the same archive. No vendor manual was
  fetched or read in full during this work; the BMG pages and manuals listed
  afterwards were located by web search and are cited as the applicable vendor
  documentation for this software BY TITLE AND URL ONLY. No chapter, section
  or page of them is relied on for any claim made above, and none of their
  content is paraphrased here. In particular, the meaning of `480-14` as
  centre wavelength and bandwidth is an inference corroborated only by the
  sibling ASM documents, which decompose it the same way.

  Primary evidence (read directly, in `raw_data/bmg_labtech_smart_control/`):
  * `fluroescence_endpoint_example1.xlsx` - endpoint FI, 75 wells laid out on
    a 96-well grid (the file that shows Table End point is NOT a source of
    plate geometry).
  * `fluorescence_endpoint_example2.xlsx` - endpoint FI, all 96 wells.
  * The sibling `*.json` ASM documents produced by allotropy for both files,
    used as ground truth for well addresses, well values, excitation/emission
    wavelengths and bandwidths, focal height, flash count and timestamps.
  * Benchling `allotropy` project, MIT licensed,
    `parsers/bmg_labtech_smart_control/` (reader, structure, constants), in
    `reference_implementations/bmg_labtech_smart_control/` - read as format
    documentation for the three-sheet requirement, the transposed table and
    the blanks-average cell position. See ALLOTROPY_LICENSE.txt.

  NO VENDOR SPECIFICATION FOR THIS FORMAT WAS CONSULTED. A web search for BMG
  SMART Control export documentation returned only the two vendor product pages
  below, which name the software but describe no file layout; no SMART Control
  software manual was located. The BMG "Omega Software Manual" PDFs that the
  same search returned document a DIFFERENT product line (the Omega reader
  family's control and MARS analysis software) and are deliberately NOT cited
  here - they contributed nothing to this parser, and attributing them to the
  SMART Control workbook would misstate their scope. `bmg_mars.py` cites them
  where they are on-topic.

  Vendor pages naming this software (located by web search this session; cited
  by title and URL, not read in full - neither documents the export layout):
  * BMG LABTECH, "Microplate Reader Software".
    https://www.bmglabtech.com/en/microplate-reader-software/
  * BMG LABTECH, "Software support".
    https://www.bmglabtech.com/en/software-support/
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import openpyxl
from openpyxl.worksheet.worksheet import Worksheet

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
    ScanPosition,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

# --------------------------------------------------------------------------- #
# Format constants
# --------------------------------------------------------------------------- #
_SHEET_PROTOCOL = "protocol information"
_SHEET_TABLE = "table end point"
_SHEET_MICROPLATE = "microplate end point"

#: Sheet-name suffixes that mark a run shape this parser does not convert.
_UNSUPPORTED_SHEET_SUFFIXES: tuple[str, ...] = (
    "kinetic",
    "spectrum",
    "spectra",
    "well scan",
    "wellscan",
)

_READ_MODES: dict[str, tuple[MeasurementType, str]] = {
    "absorbance": (MeasurementType.ULTRAVIOLET_ABSORBANCE, "AU"),
    "fluorescence (fi)": (MeasurementType.FLUORESCENCE, "RFU"),
    "fluorescence": (MeasurementType.FLUORESCENCE, "RFU"),
    "luminescence": (MeasurementType.LUMINESCENCE, "RLU"),
}

_UNSUPPORTED_READ_MODES: tuple[str, ...] = (
    "polarisation",
    "polarization",
    "time-resolved",
    "tr-fret",
    "alphascreen",
    "nephelometry",
    "scattered light",
)

#: Leading `Content` token -> SampleRole member name (resolved at runtime so a
#: minimal SampleRole enum still works).
_ROLE_TOKENS: dict[str, str] = {
    "blank": "BLANK",
    "standard": "STANDARD",
    "std": "STANDARD",
    "control": "CONTROL",
    "ctrl": "CONTROL",
    "sample": "SAMPLE",
    "unknown": "SAMPLE",
}

_NO_VALUE: frozenset[str] = frozenset(
    {"", "-", "set off", "off", "n/a", "na", "nan", "none"}
)

_KV_SPLIT = ": "
_WELL_RE = re.compile(r"^([A-Za-z]{1,2})\s*0*(\d{1,2})$")
_BANDWIDTH_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*$")
_PLAIN_NM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
_BLOCK_TITLE_RE = re.compile(r"^\s*(\d+)\.\s*(.+?)\s*$")
_RAW_DATA_PREFIX = "raw data"
_BLANK_CORRECTED_PREFIX = "blank corrected"
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([AaPp])\.?[Mm]\.?)?$")
_DATE_RE = re.compile(r"^(\d{1,4})[/.-](\d{1,2})[/.-](\d{1,4})$")
_BLANK_ANNOTATION_RE = re.compile(r"^Blank\s+(-?\d+(?:\.\d+)?)\s*$", re.I)
_TOP_FLAG_RE = re.compile(r"^top optic used", re.I)
_BOTTOM_FLAG_RE = re.compile(r"^bottom optic used", re.I)


# --------------------------------------------------------------------------- #
# Cell helpers
# --------------------------------------------------------------------------- #
def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _to_float(value: Any) -> float | None:
    """Numeric coercion; None for blanks and the `set off` / `-` sentinels."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text.lower() in _NO_VALUE:
        return None
    text = text.replace(" ", "").replace("\u00a0", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _norm_well(label: Any) -> str | None:
    """'A01' / 'a1 ' -> 'A1' (row letter case preserved, column un-padded)."""
    m = _WELL_RE.match(_text(label))
    if not m:
        return None
    return f"{m.group(1)}{int(m.group(2))}"


def _row_values(ws: Worksheet, row: int) -> list[Any]:
    return [ws.cell(row, c).value for c in range(1, ws.max_column + 1)]


def _content_to_role(content: str) -> SampleRole | None:
    if not content:
        return None
    token = re.split(r"[\s_\-0-9]+", content.lower(), maxsplit=1)[0]
    member = _ROLE_TOKENS.get(token)
    if member and hasattr(SampleRole, member):
        return getattr(SampleRole, member)
    return SampleRole.SAMPLE


# --------------------------------------------------------------------------- #
# Header block / protocol information
# --------------------------------------------------------------------------- #
def _read_shared_header(ws: Worksheet) -> tuple[dict[str, str], list[str]]:
    """Read the ten-line `Key: Value` block in column A plus its bare labels."""
    pairs: dict[str, str] = {}
    labels: list[str] = []
    for row in range(1, min(ws.max_row, 20) + 1):
        text = _text(ws.cell(row, 1).value)
        if not text:
            continue
        if _KV_SPLIT in text and _text(ws.cell(row, 2).value) == "":
            key, value = text.split(_KV_SPLIT, 1)
            pairs[key.strip().rstrip(":").lower()] = value.strip()
        elif _text(ws.cell(row, 2).value) == "" and not text.endswith(":"):
            labels.append(text)
    return pairs, labels


def _read_protocol_information(
    ws: Worksheet,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Read the settings region of "Protocol Information".

    The sheet holds the shared `Key: Value` header block first and the settings
    region after it; the region is located by the first section banner (a
    column-A-only row whose text starts with "Basic settings"), falling back to
    the first `label: | value` row if no banner is present.

    Returns (settings keyed by lower-cased label with the trailing colon and
    repeated whitespace normalised, bare flag phrases, section banner names).

    A row with an empty column B is either a section BANNER or a FLAG. In both
    corpus files banners are padded with surrounding spaces (" Basic settings ")
    while flags are not ("Top optic used"), which is how they are told apart.
    That distinction is cosmetic, so nothing load-bearing depends on it: the
    optic side is resolved by matching the phrase across both lists.
    """
    start = None
    for row in range(1, ws.max_row + 1):
        if _text(ws.cell(row, 1).value).lower().startswith("basic settings"):
            start = row
            break
    if start is None:
        for row in range(1, ws.max_row + 1):
            label = _text(ws.cell(row, 1).value)
            if label.endswith(":") and _text(ws.cell(row, 2).value):
                start = row
                break
    if start is None:
        return {}, [], []

    settings: dict[str, Any] = {}
    flags: list[str] = []
    sections: list[str] = []
    for row in range(start, ws.max_row + 1):
        raw = ws.cell(row, 1).value
        label = _text(raw)
        if not label:
            continue
        value = ws.cell(row, 2).value
        if _text(value) == "":
            if isinstance(raw, str) and raw != raw.strip():
                sections.append(label)
            else:
                flags.append(label)
            continue
        key = re.sub(r"\s+", " ", label.rstrip(":").strip().lower())
        settings[key] = value
    return settings, flags, sections


def _resolve_read_mode(labels: list[str]) -> tuple[str, MeasurementType, str]:
    for label in labels:
        key = label.strip().lower()
        if key in _READ_MODES:
            mtype, unit = _READ_MODES[key]
            return label.strip(), mtype, unit
    for label in labels:
        low = label.strip().lower()
        for bad in _UNSUPPORTED_READ_MODES:
            if bad in low:
                raise ValueError(
                    f"BMG SMART Control detection mode {label.strip()!r} is not "
                    "supported by this parser: its signal unit and wavelength "
                    "semantics cannot be verified against the reference corpus. "
                    "Supported: Absorbance, Fluorescence (FI), Luminescence."
                )
    raise ValueError(
        "no BMG SMART Control detection-mode label (Absorbance / "
        "Fluorescence (FI) / Luminescence) found in the workbook header; "
        f"labels seen: {labels[:8]!r}"
    )


def _parse_datetime(
    date_text: str | None, time_text: str | None
) -> tuple[dt.datetime | None, str | None]:
    """Combine the SMART Control `Date` / `Time` strings (see module docstring)."""
    if not date_text:
        return None, None
    m = _DATE_RE.match(date_text.strip())
    if not m:
        return None, None
    a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3))

    hour = minute = second = 0
    meridiem: str | None = None
    if time_text:
        tm = _TIME_RE.match(time_text.strip())
        if tm:
            hour, minute = int(tm.group(1)), int(tm.group(2))
            second = int(tm.group(3) or 0)
            meridiem = (tm.group(4) or "").upper() or None
            if meridiem == "P" and hour < 12:
                hour += 12
            elif meridiem == "A" and hour == 12:
                hour = 0

    assumption: str | None = None
    if a > 31:
        year, month, day = a, b, c
    else:
        year = c
        if a > 12:
            day, month = a, b
        elif b > 12:
            month, day = a, b
        elif meridiem is not None:
            month, day = a, b
            assumption = "M/D/Y (inferred from 12-hour AM/PM time)"
        else:
            day, month = a, b
            assumption = "D/M/Y (inferred from 24-hour time)"
        if assumption is not None and a == b:
            assumption = None
    try:
        return dt.datetime(year, month, day, hour, minute, second), assumption
    except ValueError:
        return None, None


# --------------------------------------------------------------------------- #
# "Table End point"
# --------------------------------------------------------------------------- #
def _read_table_sheet(ws: Worksheet) -> tuple[list[str], dict[str, list[Any]], int]:
    """Read the transposed variable-per-row table.

    Returns (well ids in column order, {variable label: row cells}, n_columns).
    """
    header_row = None
    for row in range(1, ws.max_row + 1):
        if _text(ws.cell(row, 1).value).lower() == "well":
            header_row = row
            break
    if header_row is None:
        raise ValueError(
            "no 'Well' header row found on the 'Table End point' sheet; this "
            "workbook is not a SMART Control endpoint table export"
        )

    wells: list[str] = []
    for col in range(2, ws.max_column + 1):
        well = _norm_well(ws.cell(header_row, col).value)
        if well is None:
            break
        wells.append(well)
    if not wells:
        raise ValueError("'Table End point' sheet lists no wells after 'Well'")

    variables: dict[str, list[Any]] = {}
    for row in range(header_row + 1, ws.max_row + 1):
        label = _text(ws.cell(row, 1).value)
        if not label:
            continue
        variables[label] = [
            ws.cell(row, col).value for col in range(2, 2 + len(wells))
        ]
    return wells, variables, len(wells)


# --------------------------------------------------------------------------- #
# "Microplate End point"
# --------------------------------------------------------------------------- #
def _read_grid_geometry(
    ws: Worksheet,
) -> tuple[int, int, list[str], float | None, list[str]]:
    """Physical plate grid from the numbered blocks.

    Returns (n_rows, n_columns, block_titles, average_of_all_blanks_used,
    blank-correction annotation strings).
    """
    titles: list[str] = []
    n_rows = n_cols = 0
    blanks_average: float | None = None

    for row in range(1, ws.max_row + 1):
        values = _row_values(ws, row)
        title_cell = _text(values[1]) if len(values) > 1 else ""
        m = _BLOCK_TITLE_RE.match(title_cell) if title_cell else None
        if not m:
            continue
        titles.append(m.group(2))

        # the next non-empty row is the column-header row
        probe = row + 1
        while probe <= ws.max_row and not any(
            _text(v) for v in _row_values(ws, probe)
        ):
            probe += 1
        if probe > ws.max_row:
            continue
        header = _row_values(ws, probe)
        cols = 0
        for cell in header[1:]:
            if _to_float(cell) is None:
                break
            cols += 1
        n_cols = max(n_cols, cols)

        # row labels below, in column A
        rows_seen = 0
        probe += 1
        while probe <= ws.max_row:
            label = _text(ws.cell(probe, 1).value)
            if not label or _norm_well(f"{label}1") is None:
                break
            rows_seen += 1
            probe += 1
        n_rows = max(n_rows, rows_seen)

    if n_rows == 0 or n_cols == 0:
        raise ValueError(
            "could not read the plate grid from the 'Microplate End point' sheet "
            "(expected numbered blocks such as '1. Layout' followed by a column "
            "header row of physical column numbers)"
        )

    # The blank-correction annotation to the right of the last block reads
    # "Used correction value(s):" then "Blank     <value>". That annotation
    # carries the full-precision average; the "Average of all blanks used"
    # header cell next to it is a rounded display value and is present in only
    # one of the two corpus files, so the annotation is preferred.
    corrections: list[str] = []
    for row in range(1, ws.max_row + 1):
        for cell in _row_values(ws, row):
            text = _text(cell)
            if not text:
                continue
            m = _BLANK_ANNOTATION_RE.match(text)
            if m:
                corrections.append(text)
                value = _to_float(m.group(1))
                if value is not None and blanks_average is None:
                    blanks_average = value
    return n_rows, n_cols, titles, blanks_average, corrections


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
def parse_bmg_smart_control_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a BMG LABTECH SMART Control xlsx export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        import io

        source: Any = io.BytesIO(bytes(file))
    else:
        source = file

    workbook = openpyxl.load_workbook(source, data_only=True, read_only=False)
    sheets = {name.strip().lower(): name for name in workbook.sheetnames}

    missing = [
        want
        for want in (_SHEET_PROTOCOL, _SHEET_TABLE, _SHEET_MICROPLATE)
        if want not in sheets
    ]
    if missing:
        other = [
            name
            for key, name in sheets.items()
            if any(suffix in key for suffix in _UNSUPPORTED_SHEET_SUFFIXES)
        ]
        if other:
            raise ValueError(
                "this BMG SMART Control workbook is not an endpoint export: it "
                f"carries {other!r}. Kinetic, spectrum and well-scan protocols "
                "are not supported by this parser."
            )
        raise ValueError(
            "not a BMG SMART Control endpoint export: required sheet(s) "
            f"{missing!r} are absent (workbook has {workbook.sheetnames!r})"
        )

    ws_protocol = workbook[sheets[_SHEET_PROTOCOL]]
    ws_table = workbook[sheets[_SHEET_TABLE]]
    ws_grid = workbook[sheets[_SHEET_MICROPLATE]]

    header_pairs, header_labels = _read_shared_header(ws_protocol)
    if not header_pairs:
        raise ValueError(
            "BMG SMART Control 'Protocol Information' sheet carries no "
            "'Key: Value' header block (expected 'User: ...', 'Test Name: ...', "
            "'Date: ...')"
        )
    settings, flags, sections = _read_protocol_information(ws_protocol)

    read_mode_label, mtype, measure_unit = _resolve_read_mode(
        header_labels + [_text(settings.get("measurement type"))]
    )

    wells, variables, n_table_wells = _read_table_sheet(ws_table)

    raw_labels = [
        label
        for label in variables
        if label.strip().lower().startswith(_RAW_DATA_PREFIX)
    ]
    if not raw_labels:
        raise ValueError(
            "no ' Raw Data (...)' row found on the 'Table End point' sheet; "
            f"variables present: {list(variables)!r}"
        )
    if len(raw_labels) > 1:
        raise ValueError(
            "this BMG SMART Control export carries more than one raw-data row "
            f"({raw_labels!r}); multi-chromatic / dual-emission endpoint "
            "protocols are not supported because the optic settings cannot be "
            "attributed to the individual rows from this workbook alone."
        )
    raw_label = raw_labels[0]
    raw_row = variables[raw_label]

    contents = variables.get("Content", [None] * len(wells))
    concentrations = next(
        (v for k, v in variables.items() if k.strip().lower().startswith("standard c")),
        [None] * len(wells),
    )
    dilutions = next(
        (v for k, v in variables.items() if k.strip().lower() == "dilutions"),
        [None] * len(wells),
    )
    corrected_label = next(
        (
            k
            for k in variables
            if k.strip().lower().startswith(_BLANK_CORRECTED_PREFIX)
        ),
        None,
    )
    corrected_row = variables.get(corrected_label, []) if corrected_label else []

    series: list[Series] = []
    for idx, well in enumerate(wells):
        value = _to_float(raw_row[idx]) if idx < len(raw_row) else None
        if value is None:
            continue  # well listed but not read: omit rather than fabricate
        content = _text(contents[idx]) if idx < len(contents) else ""
        series.append(
            Series(
                location=well,
                value=value,
                sample_identifier=content or None,
                sample_role=_content_to_role(content),
            )
        )
    if not series:
        raise ValueError(
            f"BMG SMART Control raw-data row {raw_label!r} contains no numeric "
            "well values"
        )

    (
        n_rows,
        n_cols,
        block_titles,
        blanks_average,
        blank_corrections,
    ) = _read_grid_geometry(ws_grid)
    well_count = n_rows * n_cols

    # cross-check against the trailing token of `Microplate name` ("NUNC 96")
    plate_name = _text(settings.get("microplate name"))
    declared_wells = None
    if plate_name:
        tail = plate_name.split()[-1]
        if tail.isdigit():
            declared_wells = int(tail)
    geometry_mismatch = (
        {
            "microplate_name": plate_name,
            "declared_well_count": declared_wells,
            "grid_extent": f"{n_rows}x{n_cols}",
        }
        if declared_wells is not None and declared_wells != well_count
        else None
    )

    # ---- device control -------------------------------------------------- #
    def _wavelength_pair(key: str) -> tuple[float | None, float | None]:
        text = _text(settings.get(key))
        if not text:
            return None, None
        m = _BANDWIDTH_RE.match(text)
        if m:
            return float(m.group(1)), float(m.group(2))
        m = _PLAIN_NM_RE.match(text)
        if m:
            return float(m.group(1)), None
        return None, None

    ex_wl, ex_bw = _wavelength_pair("excitation")
    em_wl, em_bw = _wavelength_pair("emission")

    scan_position: ScanPosition | None = None
    for flag in flags + sections:
        if _TOP_FLAG_RE.match(flag):
            scan_position = ScanPosition.TOP
            break
        if _BOTTOM_FLAG_RE.match(flag):
            scan_position = ScanPosition.BOTTOM
            break

    flashes = _to_float(settings.get("no. of flashes per well"))
    focal_height = _to_float(settings.get("focal height [mm]"))
    target_temp = _to_float(settings.get("target temperature [\u00b0c]"))

    device_control = DeviceControl(
        measurement_type=mtype,
        detector_wavelength=(
            Quantity(value=em_wl, unit="nm") if em_wl is not None else None
        ),
        excitation_wavelength=(
            Quantity(value=ex_wl, unit="nm") if ex_wl is not None else None
        ),
        emission_wavelength=(
            Quantity(value=em_wl, unit="nm") if em_wl is not None else None
        ),
        detector_bandwidth=(
            Quantity(value=em_bw, unit="nm") if em_bw is not None else None
        ),
        excitation_bandwidth=(
            Quantity(value=ex_bw, unit="nm") if ex_bw is not None else None
        ),
        scan_position=scan_position,
        number_of_averages=int(flashes) if flashes else None,
        detector_gain=_text(settings.get("gain obtained by")) or None,
        detector_distance=(
            Quantity(value=focal_height, unit="mm")
            if focal_height is not None
            else None
        ),
        compartment_temperature=(
            Quantity(value=target_temp, unit="C") if target_temp is not None else None
        ),
    )

    measurement_time, date_assumption = _parse_datetime(
        header_pairs.get("date"), header_pairs.get("time")
    )

    def _per_well(row: list[Any]) -> dict[str, float]:
        out: dict[str, float] = {}
        for idx, well in enumerate(wells):
            if idx >= len(row):
                break
            value = _to_float(row[idx])
            if value is not None:
                out[well] = value
        return out

    mapped_settings = {
        "measurement type",
        "microplate name",
        "no. of flashes per well",
        "excitation",
        "emission",
        "gain obtained by",
        "focal height [mm]",
        "target temperature [\u00b0c]",
    }

    custom_info: dict[str, Any] = {
        "read_mode_label": read_mode_label,
        "raw_data_label": raw_label.strip(),
        "path": header_pairs.get("path"),
        "id1": header_pairs.get("id1"),
        "id2": header_pairs.get("id2"),
        "id3": header_pairs.get("id3"),
        "date_text": header_pairs.get("date"),
        "time_text": header_pairs.get("time"),
        "date_order_assumed": date_assumption,
        "microplate_name": plate_name or None,
        "microplate_view_blocks": block_titles,
        "plate_grid_extent": f"{n_rows}x{n_cols}",
        "plate_geometry_mismatch": geometry_mismatch,
        "table_end_point_well_count": n_table_wells,
        "protocol_information_flags": flags,
        "protocol_information_sections": sections,
        "blank_correction_annotations": blank_corrections,
        "target_temperature_raw": _text(settings.get("target temperature [\u00b0c]"))
        or None,
        # per-well vendor annotations and SMART Control's own derived values -
        # deliberately NOT emitted as measurements (see module docstring)
        "standard_concentrations_ng_per_ml": _per_well(concentrations),
        "dilutions": _per_well(dilutions),
        "blank_corrected_label": (corrected_label.strip() if corrected_label else None),
        "blank_corrected": _per_well(list(corrected_row)),
        "average_of_all_blanks_used": blanks_average,
    }
    for key, value in settings.items():
        if key not in mapped_settings:
            custom_info.setdefault(f"protocol_{key}", value)

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=str(file_name).replace("\\", "/").rsplit("/", maxsplit=1)[-1],
            raw_file_format="xlsx",
        ),
        software=SoftwareMetadata(software_name="SMART Control"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.BMG_LABTECH,
            model_number=None,  # not stated anywhere in this workbook
            supported_measurement_types=[mtype],
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=header_pairs.get("test id") or None,
            experiment_type=ExperimentType.ENDPOINT,
            protocol_name=header_pairs.get("test name") or None,
            analyst=header_pairs.get("user") or None,
            measurement_time=measurement_time,
            container_type=plate_name or None,
            well_count=well_count,
            plate_layout_rows=n_rows,
            plate_layout_columns=n_cols,
        ),
        custom_info=custom_info,
    )

    groups = [
        MeasurementGroup(
            device_control=device_control,
            measure_unit=measure_unit,
            domain=None,  # endpoint
            series=series,
            plate_well_count=well_count,
            measurement_time=measurement_time,
            analytical_method_identifier=raw_label.strip(),
        )
    ]

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
