r"""Parser: Revvity (PerkinElmer) Kaleido CSV export -> UnifiedPlateReaderOutput.

Kaleido is Revvity's plate-reader acquisition software; the v3/v3.5 files in the
corpus identify the instrument themselves by opening with ``EnSight Results
from`` (no model is stated in the v2 dialect, and no vendor document was
consulted to widen that claim). With
``Post Processing Sequence -> EXPORT -> Export Format = CSV_PLATE`` - the
settings the corpus files record in their own ``EXPORT`` section - it writes one
CSV per measurement: a plate-shaped result grid followed by flat key/value
metadata sections.

Three dialects exist. The dialect is selected from the software version in the
file's LAST non-empty line, ``Exported with Kaleido <version>[ and xslt version
<v>]``:

* ``2.x``  ("v2") - section titles ``Measurement Basic Information``,
  ``Plate Type``, ``Measurements:``; the result block is introduced by
  ``Results for<NBSP><operation>`` and the barcode by a single
  ``Barcode:<NBSP><barcode>,<NBSP>PlateRepeat:<NBSP>n,<NBSP>WellRepeat:<NBSP>n``
  line.
* ``3.0`` ("v3") - the file opens with ``EnSight Results from`` /
  ``Protocol Name,<name>`` / ``Measurement Date,<stamp>``; section titles are
  ``Measurement Information``, ``Instrument Information``,
  ``Protocol Information``, ``Plate Type Information``,
  ``Details of Measurement Sequence``; the result block is introduced by
  ``Result for <operation>`` and the barcode by a two-line table
  (``Barcode,Repeat,Loop no,Well scan x,Well scan y,Exc wl / filter,Ems wl,
  TRF Window,Analysis Parameter,Label-free Parameter`` + one value row).
* ``3.5`` ("pure CSV") - byte-for-byte the v3 section layout, but EVERY line is
  right-padded with commas to a fixed record width, so a section title arrives
  as ``Measurement Information,,,,,,,,,,,,``. It also appends
  ``Electronic Signatures - Protocol`` / ``Electronic Signatures - Measurement``
  tables before the trailer. Handled by the v3 reader after trailing empty
  fields are stripped.

File-level conventions
----------------------
* Delimiter ``,``; decimal point ``.``; no thousands separators. Absorbance
  values are written at full double precision
  (``2.2075694995298862``).
* Encoding: UTF-8 (a BOM may be present; ``utf-8-sig`` is used). The file is
  full of U+00A0 NO-BREAK SPACE characters - Kaleido uses them as the separator
  inside its own labels (``Results for<NBSP>ABS mono 1``,
  ``AnalysisParameter:<NBSP>GFP Intensity in Whole Object``) and in units
  (``Well Volume [<NBSP>l]`` for microlitre). Every line is normalised by
  mapping U+00A0 to a plain space before matching or splitting.
* Line endings CRLF (LF tolerated); lines are split with ``str.splitlines()``.
* Sections end at a blank line, where "blank" means all comma-separated fields
  are empty (needed for the v3.5 padded dialect).
* Key/value lines are ``<key>,,<value>`` (v2/v3 metadata) or ``<key>,,,<value>``
  (v3 measurement-sequence details); the key is field 0, the value the last
  non-empty field. v2 keys often end in ``:`` (``Software version:``), v3 keys
  do not, and capitalisation differs between dialects (``Number of flashes`` vs
  ``Number of Flashes``), so all key lookups are case-insensitive and
  colon-insensitive.

Layout
------
::

    (v3 only) EnSight Results from / Protocol Name,<n> / Measurement Date,<t>
    Results? for <operation>      <- operation/'Tech' name, e.g. 'ABS mono 1'
    <barcode line or table>
    <result grid>                 <- ',1,2,...' header + one line per row letter
    (optional) Analysis Result <name> <timestamp>
              Results for Image Analysis ( <operation> )
              <Barcode: ...,AnalysisParameter: <name>> + grid   (repeated)
    Measurement [Basic] Information   key/value: software version, measurement
                                      signature (run UUID), started/finished,
                                      barcode, instrument serial number,
                                      protocol signature/owner/name, plate
                                      repeats. In v3 this span also contains the
                                      'Instrument Information' and 'Protocol
                                      Information' sub-titles.
    Plate Type[ Information]          key/value: plate type name, number of
                                      rows/columns, plate height, bottom
                                      height/thickness, well diameter/shape/
                                      volume, optical index, corner coordinates
    Platemap                          ('Plate' sub-title in v2) + grid of
                                      per-well codes, '-' = undefined
    (v3) Measurement Sequence         list of operation names
    Measurements: / Details of Measurement Sequence
                                      one block per operation; v2 blocks start
                                      at a 'Tech' key, v3 blocks at an
                                      'Operation' key
    Analysis: / Post Processing Sequence + EXPORT
    Comments:                         TimeStamp/Author/Type/Text table
    Exported with Kaleido <version>

Result grid
-----------Row letters in column 0, 1-based column numbers in the header row.
A cell may be empty (well not measured). In optical-imaging exports the cells
are TIFF file names, not numbers.

Read modes
----------
The operation name carries the modality: ``ABS mono 1`` -> absorbance,
``Fluorescence intensity 1`` / ``Alpha ...`` -> fluorescence,
``Luminescence 1`` -> luminescence, ``IMG 1`` -> optical imaging.

Schema mapping
--------------
* One ``MeasurementGroup``: a CSV_PLATE export holds exactly one operation's
  grid for one plate repeat, under one set of settings. ``domain=None`` and a
  scalar ``Series.value`` per well (endpoint).
* ``measure_unit`` by house rule: ``AU`` / ``RFU`` / ``RLU``. Kaleido states no
  unit for the signal anywhere in the file.
* Device control, by modality (all from the operation's own block):
  - absorbance: ``detector_wavelength`` <- ``Excitation wavelength [nm]`` (the
    monochromator setting at which absorbance is read; when the protocol used a
    filter instead, ``Exc. filter [nm]`` carries it and is used as fallback);
    ``number_of_averages`` <- ``Number of flashes``; ``detector_distance`` <-
    ``Measurement height [mm]``.
  - fluorescence: ``excitation_wavelength`` <- ``Excitation Wavelength [nm]``,
    ``emission_wavelength`` <- ``Emission Wavelength [nm]``, ``scan_position``
    <- ``Excitation / Emission`` (TOP/BOTTOM), ``number_of_averages`` <-
    ``Number of Flashes``, ``detector_distance`` <- ``Measurement Height [mm]``.
  - luminescence: ``detector_distance`` <- ``Distance between Plate and
    Detector [mm]``, ``integration_time`` <- ``Measurement Time [s]``. Kaleido
    reports no wavelength for a luminescence read and none is invented.
  Remaining operation settings (measurement mode, flash power, number of
  flashes integrated, filter set, ...) go to ``custom_info``.
* Plate geometry: ``well_count`` = ``Number of rows`` x ``Number of columns`` of
  the plate-type section. Their ORIENTATION differs between dialects: v2 labels
  them consistently with the grid (``96 General`` -> rows 8, columns 12), while
  v3/v3.5 transpose them (the same ``96 General`` is reported as rows 12,
  columns 8, and ``384 General`` as rows 24, columns 16, although the result and
  platemap grids run A..H x 1..12 and A..P x 1..24). ``plate_layout_rows`` /
  ``plate_layout_columns`` are therefore assigned from the stated pair so that
  they are consistent with the OBSERVED grid extent (row-letter count <= rows,
  maximum column number <= columns); when both orientations fit, the stated
  labelling is kept. The verbatim vendor values and whether a swap was applied
  are recorded in ``custom_info["plate_type"]`` /
  ``custom_info["plate_layout_orientation"]``. The platemap grid is NOT used for
  the physical extent: in the optical-imaging exports it covers only the
  measured rows (A..F of a 384 plate).
* Sample identity: the platemap code of each well becomes
  ``Series.sample_identifier``; ``-`` (undefined) leaves it None. The letter
  prefix gives ``sample_role``: ``B`` blank, ``C``/``E``/``ZL``/``ZH``/``LB``/
  ``LC``/``LH`` control, ``S`` standard, ``U`` unknown. No identifier is
  synthesised from the barcode, so a well with no platemap entry carries no
  sample metadata.
* ``metadata.experiment.experiment_identifier`` <- ``Measurement Signature``
  (the run UUID); ``analytical_method_identifier`` <- ``Protocol Signature``;
  ``protocol_name`` <- ``Protocol Name``; ``measurement_time`` <-
  ``Measurement Started``; ``container_type`` <- plate type name. The plate
  barcode is kept in ``custom_info["plate_barcode"]`` (the v2 columnar
  ``Series`` has no plate field, and the barcode is not a sample name).
* ``device.model_number`` is set to ``EnSight`` ONLY for files that state
  ``EnSight Results from`` (the v3/v3.5 dialects). Kaleido also drives other
  Revvity readers and the v2 dialect names no model, so it is left None there
  rather than guessed. ``equipment_serial_number`` <- ``Instrument Serial
  Number``; ``software_name`` = ``Kaleido`` with the version from the trailer.

Read modes NOT supported (raise ``ValueError``)
-----------------------------------------------
* OPTICAL IMAGING (``IMG`` operations). These exports contain no photometric
  signal: the result grid holds one TIFF file name per well, and the
  ``Analysis Result`` blocks that follow hold image-analysis features
  (``GFP Intensity in Whole Object``, ``Virus Infected Count``,
  ``Confluency [%]``, ``Number of Objects per Well (extrapolated)``, ...). The
  unified schema has no ``MeasurementType`` for an image or an image feature
  and no container for image references, so forcing them into
  ``FLUORESCENCE``/``TURBIDITY`` would be wrong data. The error message lists
  the image count and the analysis parameters found so a caller can route the
  file elsewhere.
* Any operation whose name matches none of the known modality keywords - the
  file is reported as an unrecognised Kaleido technology rather than guessed.
* Kaleido versions other than 2.x / 3.0.x / 3.5.x (unknown section titles).
* Kinetic / well-scan / spectral Kaleido exports: not present in the available
  corpus. The v3 barcode table has ``Loop no``, ``Well scan x`` and
  ``Well scan y`` columns which are empty in every corpus file; when any of
  them is populated the parser refuses the file instead of collapsing a
  multi-cycle or multi-position read into a single endpoint grid.
* ``Analysis Result`` blocks on a photometric (non-imaging) export: the numbers
  are software-derived, and are preserved in
  ``custom_info["analysis_results"]`` rather than emitted as measurements.

Specification sources:
  * NOTE ON PROVENANCE: no vendor document was fetched or read for this parser.
    The two URLs below are titles+links as returned by a web-search result
    listing in this session; their page bodies were NOT retrieved, so nothing in
    this docstring is taken from them. They are recorded as leads for a future
    maintainer, not as consulted specifications:
      - "Revvity, Kaleido Configuration Guide - Benchling",
        https://help.benchling.com/hc/en-us/articles/25191492874893-Revvity-Kaleido-Configuration-Guide
      - "EnVision Nexus Multimode Microplate Reader Family" (Revvity),
        https://www.revvity.com/product/envision-nexus-2-detector-hh36000002
    No Revvity-authored file-format specification for CSV_PLATE was located.
  * ``reference_implementations/revvity_kaleido/`` shipped with this corpus:
    MIT-licensed parser source from Benchling's ``allotropy`` project
    (ALLOTROPY_LICENSE.txt travels with it), read as FORMAT DOCUMENTATION for
    the v2/v3 section titles, the version-from-trailer rule and the platemap
    role-prefix table. This parser is an independent implementation against the
    LabNexus schema.
  * PRIMARY SOURCE for everything else in this docstring - the raw corpus files
    themselves: ``absorbance_endpoint_single_plate_example_01.csv``,
    ``fluorescence_endpoint_single_plate_example_01.csv``,
    ``fluorescence_v3.5_pure_csv_format_example.csv``,
    ``luminescence_endpoint_single_plate_example_01.csv``,
    ``luminescence_v3.5_pure_csv_format_example.csv`` and
    ``optical_imaging_endpoint_single_plate_example_01..03.csv``. The NBSP
    usage, the comma padding of the v3.5 dialect, the row/column transposition
    of the v3 plate-type section and the imaging grid contents were established
    by reading those bytes, not from a vendor document. Their sibling ``*.json``
    (allotropy ASM) documents were used as ground truth for spot-checks.
  * No Revvity-authored file-format specification for CSV_PLATE was located;
    where this docstring states a field meaning that the file does not label
    (e.g. that ``Measurement Signature`` is the run UUID), it is inferred from
    the value's shape and from the reference implementation's mapping.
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

_ENCODING = "utf-8-sig"
_NBSP = "\u00a0"
_VERSION_RE = re.compile(r"Exported with Kaleido\s+([\d.]+)", re.IGNORECASE)
_RESULT_TITLE_RE = re.compile(r"^Results?\s+for\s+(?P<operation>.+?)\s*$", re.IGNORECASE)
_IMAGE_ANALYSIS_RE = re.compile(r"^Results?\s+for\s+Image Analysis", re.IGNORECASE)

_ROLE_PREFIXES: dict[str, SampleRole] = {
    "B": SampleRole.BLANK,
    "C": SampleRole.CONTROL,
    "E": SampleRole.CONTROL,
    "LB": SampleRole.CONTROL,
    "LC": SampleRole.CONTROL,
    "LH": SampleRole.CONTROL,
    "ZL": SampleRole.CONTROL,
    "ZH": SampleRole.CONTROL,
    "S": SampleRole.STANDARD,
    "U": SampleRole.UNKNOWN,
}

_MEASURE_UNITS = {
    MeasurementType.ULTRAVIOLET_ABSORBANCE: "AU",
    MeasurementType.FLUORESCENCE: "RFU",
    MeasurementType.LUMINESCENCE: "RLU",
}

#: ``(keyword, measurement type or None for 'unsupported imaging')``, in the
#: order the operation name is tested.
_OPERATION_KEYWORDS: tuple[tuple[str, MeasurementType | None], ...] = (
    ("img", None),
    ("image", None),
    ("abs", MeasurementType.ULTRAVIOLET_ABSORBANCE),
    ("luminescence", MeasurementType.LUMINESCENCE),
    ("lum", MeasurementType.LUMINESCENCE),
    ("fluorescence", MeasurementType.FLUORESCENCE),
    ("alpha", MeasurementType.FLUORESCENCE),
    ("trf", MeasurementType.FLUORESCENCE),
)


# --------------------------------------------------------------------------- #
# Line helpers
# --------------------------------------------------------------------------- #
def _fields(line: str) -> list[str]:
    """Normalise NBSP, CSV-split, strip cells, drop trailing empty fields."""
    parsed = next(csv.reader([line.replace(_NBSP, " ")]))
    cells = [c.strip() for c in parsed]
    while cells and not cells[-1]:
        cells.pop()
    return cells


def _head(line: str) -> str:
    """Field 0 of a line, NBSP-normalised - what section titles are matched on."""
    cells = _fields(line)
    return cells[0] if cells else ""


def _is_blank(line: str) -> bool:
    return not _fields(line)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.replace(_NBSP, " ").strip()
    if not text or text.upper() in {"N/A", "NAN", "-"}:
        return None
    return text


def _to_float(value: str | None) -> float | None:
    text = _clean(value)
    if text is None:
        return None
    text = re.sub(r"(?i)\s*(nm|mm|ms|s|%)$", "", text).strip()
    try:
        return float(text)
    except ValueError:
        return None


def _to_int(value: str | None) -> int | None:
    number = _to_float(value)
    return None if number is None else int(number)


def _quantity(value: float | None, unit: str) -> Quantity | None:
    return None if value is None else Quantity(value=value, unit=unit)


def _parse_stamp(text: str | None) -> dt.datetime | None:
    """Parse the several timestamp spellings Kaleido emits."""
    stamp = _clean(text)
    if stamp is None:
        return None
    iso = re.sub(r"\.(\d{6})\d+", r".\1", stamp)
    try:
        return dt.datetime.fromisoformat(iso)
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
    ):
        try:
            return dt.datetime.strptime(stamp, fmt)
        except ValueError:
            continue
    return None


def _norm_key(key: str) -> str:
    return key.replace(_NBSP, " ").strip().rstrip(":").strip().lower()


class _Cursor:
    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.i = 0

    def at_end(self) -> bool:
        return self.i >= len(self.lines)

    def peek(self) -> str:
        return "" if self.at_end() else self.lines[self.i]

    def pop(self) -> str:
        line = self.peek()
        self.i += 1
        return line

    def skip_blanks(self) -> None:
        while not self.at_end() and _is_blank(self.lines[self.i]):
            self.i += 1

    def head_matches(self, pattern: str) -> bool:
        return bool(re.match(pattern, _head(self.peek()), re.IGNORECASE))

    def drop_until(self, pattern: str) -> bool:
        """Advance to the first line whose field 0 matches; False if not found."""
        while not self.at_end():
            if re.match(pattern, _head(self.peek()), re.IGNORECASE):
                return True
            self.i += 1
        return False

    def pop_block(self) -> list[str]:
        block: list[str] = []
        while not self.at_end():
            line = self.lines[self.i]
            self.i += 1
            if _is_blank(line):
                break
            block.append(line)
        return block

    def pop_until_head(self, pattern: str) -> list[str]:
        """Consume lines until (not including) a line whose field 0 matches."""
        out: list[str] = []
        while not self.at_end():
            if re.match(pattern, _head(self.peek()), re.IGNORECASE):
                break
            out.append(self.lines[self.i])
            self.i += 1
        return out


def _kv_pairs(lines: list[str]) -> list[tuple[str, str | None]]:
    pairs: list[tuple[str, str | None]] = []
    for line in lines:
        cells = _fields(line)
        if not cells or not cells[0]:
            continue
        value = None
        for cell in reversed(cells[1:]):
            if cell:
                value = cell
                break
        pairs.append((cells[0], value))
    return pairs


def _kv_dict(lines: list[str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for key, value in _kv_pairs(lines):
        norm = _norm_key(key)
        if norm not in out or out[norm] is None:
            out[norm] = value
    return out


def _grid(lines: list[str]) -> tuple[dict[str, str], list[str], list[int]]:
    """Parse a headed plate grid.

    Returns ``({'A1': raw_cell}, row_letters, column_numbers)`` - the grid extent
    is returned separately because it is the only direct evidence of how the
    software laid the plate out.
    """
    rows = [_fields(line) for line in lines]
    rows = [r for r in rows if r]
    if len(rows) < 2:
        return {}, [], []
    header = rows[0]
    if header[0]:
        return {}, [], []
    columns = [int(c) for c in header[1:] if c.isdigit()]
    values: dict[str, str] = {}
    letters: list[str] = []
    for cells in rows[1:]:
        label = cells[0]
        if not label or not label.isalpha():
            continue
        letters.append(label)
        for offset, column in enumerate(columns):
            cell = cells[offset + 1] if offset + 1 < len(cells) else ""
            if cell:
                values[f"{label}{column}"] = cell
    return values, letters, columns


def _sample_role(code: str) -> SampleRole | None:
    match = re.match(r"^([A-Za-z]+)", code)
    if not match:
        return None
    prefix = match.group(1).upper()
    for candidate in sorted(_ROLE_PREFIXES, key=len, reverse=True):
        if prefix.startswith(candidate):
            return _ROLE_PREFIXES[candidate]
    return None


# --------------------------------------------------------------------------- #
# Dialect-specific readers
# --------------------------------------------------------------------------- #
def _read_barcode_v2(cursor: _Cursor) -> tuple[str | None, dict[str, str | None]]:
    cursor.skip_blanks()
    if not cursor.head_matches(r"Barcode"):
        return None, {}
    cells = _fields(cursor.pop())
    barcode = _clean(cells[0].split(":", 1)[1]) if ":" in cells[0] else None
    extra: dict[str, str | None] = {}
    for cell in cells[1:]:
        if ":" in cell:
            key, value = cell.split(":", 1)
            extra[_norm_key(key)] = _clean(value)
    return barcode, extra


def _read_barcode_v3(cursor: _Cursor) -> tuple[str | None, dict[str, str | None]]:
    cursor.skip_blanks()
    if not cursor.head_matches(r"Barcode"):
        return None, {}
    header = _fields(cursor.pop())
    cursor.skip_blanks()
    values = _fields(cursor.pop())
    row = {
        _norm_key(header[i]): _clean(values[i] if i < len(values) else None)
        for i in range(len(header))
        if header[i]
    }
    barcode = row.pop("barcode", None)
    return barcode, row


def _read_analysis_results(
    cursor: _Cursor, next_section: str
) -> list[dict[str, Any]]:
    """Collect ``AnalysisParameter`` grids that precede ``next_section``."""
    results: list[dict[str, Any]] = []
    while not cursor.at_end():
        cursor.skip_blanks()
        if cursor.at_end() or cursor.head_matches(next_section):
            break
        if not cursor.head_matches(r"Barcode"):
            cursor.pop()
            continue
        cells = _fields(cursor.pop())
        parameter = None
        for cell in cells:
            if "analysisparameter" in cell.replace(" ", "").lower() and ":" in cell:
                parameter = _clean(cell.split(":", 1)[1])
        cursor.skip_blanks()
        values, _letters, _columns = _grid(cursor.pop_block())
        if parameter is None and not values:
            continue
        results.append({"analysis_parameter": parameter, "values": values})
    return results


def _operation_blocks(lines: list[str], start_key: str) -> list[dict[str, Any]]:
    """Split a measurement-settings span into one ordered block per operation.

    ``start_key`` is ``tech`` (v2) or ``operation`` (v3); repeated keys inside a
    block (the imaging ``Channel`` groups) are preserved as lists.
    """
    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for key, value in _kv_pairs(lines):
        norm = _norm_key(key)
        if norm == start_key:
            current = {"_name": value, "_settings": {}}
            blocks.append(current)
            continue
        if current is None:
            continue
        settings = current["_settings"]
        if norm in settings:
            if isinstance(settings[norm], list):
                settings[norm].append(value)
            else:
                settings[norm] = [settings[norm], value]
        else:
            settings[norm] = value
    return blocks


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def parse_kaleido_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a Revvity Kaleido ``CSV_PLATE`` export.

    Accepts raw ``bytes`` or a binary stream. Raises ``ValueError`` for
    optical-imaging exports, unknown technologies, unknown Kaleido versions and
    multi-cycle / well-scan variants (see module docstring).
    """
    raw = file.read() if hasattr(file, "read") else bytes(file)
    text = raw.decode(_ENCODING, errors="replace")
    lines = text.splitlines()
    if not lines:
        raise ValueError("Kaleido export is empty.")

    version: str | None = None
    for line in reversed(lines):
        match = _VERSION_RE.search(line.replace(_NBSP, " "))
        if match:
            version = match.group(1)
            break
    if version is None:
        raise ValueError(
            "Not a Revvity Kaleido export: no 'Exported with Kaleido <version>' "
            "trailer found."
        )

    if version.startswith("2."):
        dialect = "v2"
        info_title = r"Measurement Basic Information"
        plate_type_title = r"Plate Type"
        settings_title = r"Measurements"
        settings_end = r"Analysis|Comments"
        settings_start_key = "tech"
    elif version.startswith("3."):
        dialect = "v3"
        info_title = r"Measurement Information"
        plate_type_title = r"Plate Type Information"
        settings_title = r"Details of Measurement Sequence"
        settings_end = r"Post Processing Sequence|EXPORT|Comments"
        settings_start_key = "operation"
    else:
        raise ValueError(
            f"Unsupported Kaleido version '{version}': this parser implements the "
            "2.x and 3.0/3.5 CSV_PLATE dialects, whose section titles differ."
        )

    cursor = _Cursor(lines)
    header_lines: list[str] = []
    if dialect == "v3":
        header_lines = cursor.pop_until_head(r"Results? for")
    if not cursor.drop_until(r"Results? for"):
        raise ValueError(
            "Kaleido export has no 'Result(s) for <operation>' section; only the "
            "CSV_PLATE export format is supported."
        )
    title_line = _head(cursor.pop())
    operation = _clean(_RESULT_TITLE_RE.match(title_line).group("operation"))
    if operation is None:
        raise ValueError(f"Kaleido export: unreadable result title '{title_line}'.")

    if dialect == "v2":
        barcode, barcode_extra = _read_barcode_v2(cursor)
    else:
        barcode, barcode_extra = _read_barcode_v3(cursor)

    cursor.skip_blanks()
    well_values, row_letters, column_numbers = _grid(cursor.pop_block())
    if not well_values:
        raise ValueError(
            f"Kaleido export: the result grid for operation '{operation}' is empty "
            "or is not a plate-shaped (CSV_PLATE) grid."
        )

    analysis_results = _read_analysis_results(cursor, info_title)

    cursor.i = 0
    if not cursor.drop_until(info_title):
        raise ValueError(
            f"Kaleido export is truncated: no '{info_title}' section found."
        )
    cursor.pop()
    measurement_info = _kv_dict(cursor.pop_until_head(plate_type_title))

    cursor.pop()  # plate-type title
    plate_type = _kv_dict(cursor.pop_until_head(r"Platemap"))

    platemap: dict[str, str] = {}
    if cursor.drop_until(r"Platemap"):
        cursor.pop()
        cursor.skip_blanks()
        if cursor.head_matches(r"Plate$"):
            cursor.pop()
        platemap, _pm_letters, _pm_columns = _grid(cursor.pop_block())

    cursor.i = 0
    settings_blocks: list[dict[str, Any]] = []
    if cursor.drop_until(settings_title):
        cursor.pop()
        settings_blocks = _operation_blocks(
            cursor.pop_until_head(settings_end), settings_start_key
        )

    cursor.i = 0
    comments: list[dict[str, str]] = []
    if cursor.drop_until(r"Comments"):
        cursor.pop()
        block = cursor.pop_block()
        if block:
            head = _fields(block[0])
            for line in block[1:]:
                cells = _fields(line)
                comments.append(
                    {
                        head[i]: cells[i]
                        for i in range(min(len(head), len(cells)))
                        if head[i]
                    }
                )

    # ---------------- modality ----------------
    lowered = operation.lower()
    measurement_type: MeasurementType | None = None
    matched_keyword: str | None = None
    for keyword, mapped in _OPERATION_KEYWORDS:
        if keyword in lowered:
            measurement_type, matched_keyword = mapped, keyword
            break
    if matched_keyword is None:
        raise ValueError(
            f"Kaleido export: unrecognised technology '{operation}'. This parser "
            "supports absorbance (ABS), fluorescence intensity / Alpha and "
            "luminescence operations; the modality is not stated anywhere else in "
            "the file, so it is not guessed."
        )
    if measurement_type is None:
        n_images = sum(1 for v in well_values.values() if v)
        parameters = [
            r["analysis_parameter"] for r in analysis_results if r["analysis_parameter"]
        ]
        raise ValueError(
            f"Kaleido optical-imaging export (operation '{operation}') is not "
            "supported: it carries no photometric signal. The result grid holds "
            f"{n_images} per-well image file reference(s) and "
            f"{len(parameters)} image-analysis feature grid(s) "
            f"({', '.join(parameters) if parameters else 'none'}), none of which "
            "map onto a MeasurementType or onto a numeric well signal in the "
            "unified schema."
        )

    settings: dict[str, Any] = {}
    matched_block: dict[str, Any] | None = None
    for block in settings_blocks:
        if _clean(block.get("_name")) == operation:
            matched_block = block
            break
    if matched_block is None and settings_blocks:
        matched_block = settings_blocks[0]
    if matched_block is not None:
        settings = matched_block["_settings"]

    def setting(*keys: str) -> str | None:
        for key in keys:
            value = settings.get(key)
            if isinstance(value, list):
                value = value[0]
            if _clean(value if isinstance(value, str) else None) is not None:
                return _clean(value)  # type: ignore[arg-type]
        return None

    # Multi-cycle / well-scan guards (v3 barcode table).
    for field, label in (
        ("loop no", "kinetic loop"),
        ("well scan x", "well-scan X"),
        ("well scan y", "well-scan Y"),
    ):
        if barcode_extra.get(field) is not None:
            raise ValueError(
                f"Kaleido export declares a {label} value "
                f"('{field}' = {barcode_extra[field]}); multi-cycle and well-scan "
                "exports repeat the result grid and are not supported by this "
                "parser."
            )

    detector_wavelength = excitation_wavelength = emission_wavelength = None
    detector_distance = integration_time = None
    number_of_averages = None
    scan_position = None

    if measurement_type is MeasurementType.ULTRAVIOLET_ABSORBANCE:
        detector_wavelength = _quantity(
            _to_float(setting("excitation wavelength [nm]", "exc. filter [nm]")), "nm"
        )
        number_of_averages = _to_int(setting("number of flashes"))
        detector_distance = _quantity(
            _to_float(setting("measurement height [mm]")), "mm"
        )
    elif measurement_type is MeasurementType.FLUORESCENCE:
        excitation_wavelength = _quantity(
            _to_float(setting("excitation wavelength [nm]", "exc. filter [nm]")), "nm"
        )
        emission_wavelength = _quantity(
            _to_float(setting("emission wavelength [nm]", "ems. filter [nm]")), "nm"
        )
        number_of_averages = _to_int(setting("number of flashes"))
        detector_distance = _quantity(
            _to_float(setting("measurement height [mm]")), "mm"
        )
        side = (setting("excitation / emission") or "").lower()
        if side.startswith("top"):
            scan_position = "top"
        elif side.startswith("bot"):
            scan_position = "bottom"
    else:  # luminescence
        detector_distance = _quantity(
            _to_float(
                setting(
                    "distance between plate and detector [mm]",
                    "measurement height [mm]",
                )
            ),
            "mm",
        )
        integration_time = _quantity(_to_float(setting("measurement time [s]")), "s")

    device_control = DeviceControl(
        measurement_type=measurement_type,
        detector_wavelength=detector_wavelength,
        excitation_wavelength=excitation_wavelength,
        emission_wavelength=emission_wavelength,
        scan_position=scan_position,
        number_of_averages=number_of_averages,
        integration_time=integration_time,
        detector_distance=detector_distance,
    )

    # ---------------- plate geometry ----------------
    stated_rows = _to_int(plate_type.get("number of rows"))
    stated_columns = _to_int(plate_type.get("number of columns"))
    observed_rows = len(row_letters)
    observed_columns = max(column_numbers) if column_numbers else 0
    orientation = "as stated"
    plate_rows, plate_columns = stated_rows, stated_columns
    if stated_rows and stated_columns:
        fits_stated = stated_rows >= observed_rows and stated_columns >= observed_columns
        fits_swapped = (
            stated_columns >= observed_rows and stated_rows >= observed_columns
        )
        if not fits_stated and fits_swapped:
            plate_rows, plate_columns = stated_columns, stated_rows
            orientation = (
                "swapped: the stated 'Number of rows'/'Number of columns' are "
                f"transposed relative to the observed {observed_rows}x"
                f"{observed_columns} grid extent"
            )
        elif not fits_stated and not fits_swapped:
            orientation = (
                f"stated {stated_rows}x{stated_columns} is smaller than the "
                f"observed {observed_rows}x{observed_columns} grid; kept verbatim"
            )
    well_count = (
        stated_rows * stated_columns if stated_rows and stated_columns else None
    )

    # ---------------- series ----------------
    series: list[Series] = []
    non_numeric: list[str] = []
    for well, cell in well_values.items():
        value = _to_float(cell)
        if value is None:
            non_numeric.append(well)
            continue
        code = _clean(platemap.get(well))
        series.append(
            Series(
                location=well,
                value=value,
                sample_identifier=code,
                sample_role=_sample_role(code) if code else None,
            )
        )
    if not series:
        raise ValueError(
            f"Kaleido export: operation '{operation}' has no numeric well values "
            f"(first cells look like: {sorted(well_values.items())[:2]})."
        )
    if non_numeric:
        raise ValueError(
            f"Kaleido export: {len(non_numeric)} of {len(well_values)} wells in "
            f"operation '{operation}' hold non-numeric results (e.g. "
            f"{non_numeric[:3]}); refusing to emit a partially parsed plate."
        )
    series.sort(key=lambda s: (s.location[0], int(s.location[1:])))

    group = MeasurementGroup(
        device_control=device_control,
        measure_unit=_MEASURE_UNITS[measurement_type],
        domain=None,
        series=series,
        plate_well_count=well_count,
        measurement_time=_parse_stamp(measurement_info.get("measurement started")),
        analytical_method_identifier=_clean(
            measurement_info.get("protocol signature")
        ),
    )

    states_ensight = any(
        _head(line).lower().startswith("ensight results from") for line in header_lines
    )

    custom_info: dict[str, Any] = {
        "kaleido_dialect": f"{dialect} (version {version})",
        "operation": operation,
        "modality_decided_by": f"operation-name keyword '{matched_keyword}'",
        "plate_barcode": barcode,
        "result_block_header": barcode_extra or None,
        "grid_extent": {
            "row_letters": row_letters,
            "column_numbers": column_numbers,
        },
        "plate_layout_orientation": orientation,
        "measurement_information": measurement_info,
        "plate_type": plate_type,
        "operation_settings": settings or None,
        "other_operations": [
            b["_name"] for b in settings_blocks if _clean(b.get("_name")) != operation
        ]
        or None,
        "comments": comments or None,
        "file_header": [_head(line) for line in header_lines if _head(line)] or None,
    }
    if analysis_results:
        custom_info["analysis_results"] = [
            {
                "analysis_parameter": entry["analysis_parameter"],
                "values": {
                    well: _to_float(cell)
                    for well, cell in entry["values"].items()
                    if _to_float(cell) is not None
                },
                "note": (
                    "Software-derived analysis output, not a raw detector signal."
                ),
            }
            for entry in analysis_results
        ]

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format="csv",
            encoding="utf-8",
        ),
        software=SoftwareMetadata(
            software_name="Kaleido",
            software_version=_clean(measurement_info.get("software version"))
            or version,
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.REVVITY,
            model_number="EnSight" if states_ensight else None,
            equipment_serial_number=_clean(
                measurement_info.get("instrument serial number")
            ),
            supported_measurement_types=[measurement_type],
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=_clean(
                measurement_info.get("measurement signature")
            ),
            experiment_type=ExperimentType.ENDPOINT,
            protocol_name=_clean(measurement_info.get("protocol name")),
            analyst=_clean(measurement_info.get("protocol owner")),
            measurement_time=_parse_stamp(
                measurement_info.get("measurement started")
            ),
            container_type=_clean(plate_type.get("plate type name")),
            well_count=well_count,
            plate_layout_rows=plate_rows,
            plate_layout_columns=plate_columns,
        ),
        custom_info=custom_info,
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=[group])
