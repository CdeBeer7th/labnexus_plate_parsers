r"""Parser: Thermo Fisher Scientific SkanIt report exports (xlsx).

Covers the SkanIt 6.x / 7.x *report* workbook written by SkanIt Software for
Microplate Readers (Varioskan LUX, Multiskan FC/GO/SkyHigh, Fluoroskan,
Luminoskan). This is a different export from the SkanIt *session* workbook
handled by :mod:`labnexus_plate_parsers.parsers.multiskansky`, which expects
``Plate layout`` / ``General information`` sheets laid out session-style; a
report workbook has one sheet per protocol step instead and that parser raises
``KeyError`` on it.

Workbook layout
---------------
Sheets fall into three kinds, distinguished by name and first cell:

1. Step sheets - named ``"<step label>_<NN>"`` (e.g. ``"Absorbance 1_01"``,
   ``"Absorbance 260_01"``, ``"Luminescence 1_01"``, ``"Blank Subtraction 1_02"``)
   with cell A1 == ``"Measurement results"``::

     r0  Measurement results
     r1  <session name or .skax/.sk file name>
     r2  <execution timestamp>            e.g. '6/5/2023 6:09:56 PM'
     r4  <step label>                     e.g. 'Absorbance 1'
     r5  Wavelength: 450 nm               (absent on some derived steps)
     r7  <plate label>                    e.g. 'Plate 1', 'Blank plate'
     r9  <unit token> | 1 | 2 | ... | 12  column header row
     r10 A | <values...>                  one row per plate row letter
     ...
     (blank line, then further ``Wavelength:``/plate/table blocks, and finally
      an optional ``Sample`` table giving the sample name of every well)

   The **unit token in column A of a table header** is what identifies a raw
   photometric table: ``Abs`` (absorbance, AU), ``RFU`` (fluorescence),
   ``RLU`` (luminescence), ``%T`` (transmittance). Derived steps reuse the same
   sheet skeleton but carry a descriptive token instead (``Blank subtracted``,
   ``Concentration``, ``Purity``, ...); those tables are *not* instrument
   readings and are skipped - their step labels are recorded under
   ``custom_info['derived_steps']``.

2. Metadata sheets - ``General information``, ``Session information``,
   ``Instrument information``, ``Protocol parameters``, ``Run log``. Key/value
   pairs laid out sparsely: the label sits in the first non-empty cell of the
   row and the value in the last non-empty cell, e.g.
   ``['', 'Serial number', '', '', '3020-81776']``.

3. ``Layout definitions`` - the plate map. ``A1='Name'``/``B1=<plate label>``,
   ``A2='Plate template'``/``B2='ANSI/SBS Standard, 96-well...'``, then a
   column-header row followed by three rows per plate row: sample id
   (``Std0001``, ``Un0001``, ``Blank1``, ``Ctrl1``), group name, and the
   sample's concentration/dilution annotation.

Schema mapping
--------------
* One :class:`MeasurementGroup` per (plate label, wavelength) table. The schema
  has no plate-identifier field on a group, so the plate label each group came
  from is recorded positionally in
  ``metadata.custom_info['measurement_group_plates']``.
* All tables here are endpoint reads (a single value per well), so ``domain`` is
  ``None`` and every ``Series`` carries a scalar ``value``. SkanIt kinetic and
  spectral-scan report exports use a time/wavelength column layout that this
  corpus does not contain and that this parser does **not** accept - it raises
  ``ValueError`` rather than guess.
* Sample names come from the sheet's ``Sample`` table when present (scoped to
  the plate label in force at the time), else from ``Layout definitions``.
  ``sample_role`` follows SkanIt's own id convention: ``Std*`` -> standard,
  ``Un*`` -> sample, ``Blank*``/``Blk*`` -> blank, ``Ctrl*`` -> control,
  anything else -> unknown.
* Plate geometry is taken from the ``Plate template`` string ("96-well" -> 8x12),
  not from the extent of the written cells.

Specification sources:
  * Thermo Fisher Scientific, SkanIt Software for Microplate Readers User
    Manual, Software Version 6.0, Cat. No. N16243 Rev. 2.0 (2018); the
    SkanIt 6.1 User Manual (documents.thermofisher.com,
    SkanIt_6.1_UserManual_EN.pdf) and the SkanIt v7.1 / v8.0 Quick Reference
    (Pub. No. MAN0029762) cover the later versions that wrote these files.
    Titles/URLs retrieved via web search this session; no page body was
    fetched, so no wording from these documents is quoted here.
  * The sheet and table layouts documented above were read directly off raw
    report workbooks in the openly licensed allotropy test corpus
    (Benchling-Open-Source/allotropy, MIT), written by SkanIt 7.0 RE and
    7.0.2.5 from Varioskan LUX instruments; that corpus is the authority for
    every layout detail stated here, cross-checked against the sibling ASM
    JSON documents it ships with.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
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

__all__ = ["parse_skanit_report_file"]

# Unit token (column A of a table header) -> (measurement type, measure unit)
_SIGNAL_TOKENS: dict[str, tuple[MeasurementType, str]] = {
    "abs": (MeasurementType.ULTRAVIOLET_ABSORBANCE, "AU"),
    "od": (MeasurementType.ULTRAVIOLET_ABSORBANCE, "AU"),
    "%t": (MeasurementType.ULTRAVIOLET_ABSORBANCE, "%"),
    "rfu": (MeasurementType.FLUORESCENCE, "RFU"),
    "fluorescence": (MeasurementType.FLUORESCENCE, "RFU"),
    "rlu": (MeasurementType.LUMINESCENCE, "RLU"),
    "luminescence": (MeasurementType.LUMINESCENCE, "RLU"),
}

_INFO_SHEETS = {
    "general information",
    "session information",
    "instrument information",
    "protocol parameters",
    "run log",
}
_LAYOUT_SHEET = "layout definitions"

_STEP_SHEET_RE = re.compile(r"^(?P<label>.+)_(?P<index>\d+)$")
_WAVELENGTH_RE = re.compile(r"wavelength\s*[:\[]?\s*(?P<nm>-?\d+(?:\.\d+)?)", re.I)
_WELL_TEMPLATE_RE = re.compile(r"(?P<wells>\d+)\s*-?\s*well", re.I)
_ROW_LABEL_RE = re.compile(r"^[A-Z]{1,2}$")

# Standard ANSI/SBS geometries: well count -> (rows, columns)
_GEOMETRIES: dict[int, tuple[int, int]] = {
    6: (2, 3),
    12: (3, 4),
    24: (4, 6),
    48: (6, 8),
    96: (8, 12),
    384: (16, 24),
    1536: (32, 48),
}

_TIMESTAMP_FORMATS = (
    "%m/%d/%Y %I:%M:%S %p",
    "%d/%m/%Y %I:%M:%S %p",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%d.%m.%Y %H:%M:%S",
)


def _as_text(value: Any) -> str:
    """Cell -> stripped string ('' for empty). Excel pads cells with ' '."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, datetime):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = _as_text(value).replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _column_label(value: Any) -> int | None:
    """Table header cell -> 1-based plate column, or None if not a column label."""
    number = _as_float(value)
    if number is None or number <= 0 or number != int(number):
        return None
    return int(number)


def _header_columns(row: list[Any]) -> list[int]:
    """Column labels of a table header row, or [] if *row* is not a header.

    A header row's labels are the consecutive integers 1, 2, 3, ... . Requiring
    that (rather than merely "some cell looks like an integer") keeps data rows
    that happen to hold whole numbers - luminescence counts, integral
    absorbances - from being mistaken for headers.
    """
    labels = [_column_label(c) for c in row[1:]]
    leading: list[int] = []
    for label in labels:
        if label is None:
            break
        leading.append(label)
    if len(leading) < 2 or leading != list(range(1, len(leading) + 1)):
        return []
    if any(label is not None for label in labels[len(leading) :]):
        return []
    return leading


def _parse_timestamp(text: str) -> datetime | None:
    text = text.strip()
    if not text:
        return None
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _sample_role(sample_id: str) -> SampleRole:
    """SkanIt id convention -> role. Conservative: unrecognised ids stay unknown."""
    lowered = sample_id.strip().lower()
    if lowered.startswith("std"):
        return SampleRole.STANDARD
    if lowered.startswith(("blank", "blk")):
        return SampleRole.BLANK
    if lowered.startswith(("ctrl", "ctl", "control")):
        return SampleRole.CONTROL
    if lowered.startswith(("un", "sample", "smp")):
        return SampleRole.SAMPLE
    return SampleRole.UNKNOWN


def _read_rows(sheet: Any) -> list[list[Any]]:
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def _sparse_pairs(rows: list[list[Any]]) -> dict[str, str]:
    """Info-sheet rows -> {label: value}, taking first and last non-empty cells."""
    pairs: dict[str, str] = {}
    for row in rows:
        cells = [_as_text(c) for c in row]
        filled = [c for c in cells if c]
        if len(filled) < 2:
            continue
        label, value = filled[0], filled[-1]
        if label and value and label != value:
            pairs.setdefault(label, value)
    return pairs


class _Table:
    """One raw photometric table found on a step sheet."""

    def __init__(
        self,
        measurement_type: MeasurementType,
        measure_unit: str,
        wavelength_nm: float | None,
        plate_label: str | None,
        step_label: str,
    ) -> None:
        self.measurement_type = measurement_type
        self.measure_unit = measure_unit
        self.wavelength_nm = wavelength_nm
        self.plate_label = plate_label
        self.step_label = step_label
        self.values: dict[str, float] = {}


def _scan_step_sheet(  # noqa: C901
    rows: list[list[Any]],
    step_label: str,
) -> tuple[list[_Table], dict[tuple[str | None, str], str]]:
    """Walk a step sheet top to bottom, collecting raw tables and sample names."""
    tables: list[_Table] = []
    # keyed by (plate label in force when the Sample table was read, well)
    sample_names: dict[tuple[str | None, str], str] = {}

    wavelength: float | None = None
    plate_label: str | None = None
    current: _Table | None = None
    columns: list[int] = []
    mode: str | None = None  # 'signal' | 'sample'

    for row in rows:
        cells = [_as_text(c) for c in row]
        first = cells[0] if cells else ""
        rest = cells[1:]

        if not any(cells):
            current, mode, columns = None, None, []
            continue

        match = _WAVELENGTH_RE.search(first)
        if match and not any(rest):
            wavelength = float(match.group("nm"))
            current, mode, columns = None, None, []
            continue

        header = _header_columns(row)
        header_token = first.lower()

        if header and header_token in _SIGNAL_TOKENS:
            measurement_type, measure_unit = _SIGNAL_TOKENS[header_token]
            current = _Table(
                measurement_type, measure_unit, wavelength, plate_label, step_label
            )
            tables.append(current)
            columns = header
            mode = "signal"
            continue

        if header and header_token == "sample":
            current, mode, columns = None, "sample", header
            continue

        if header:  # derived table (e.g. 'Blank subtracted') - not a reading
            current, mode, columns = None, None, []
            continue

        if mode and _ROW_LABEL_RE.match(first):
            for offset, column in enumerate(columns):
                if offset + 1 >= len(row):
                    break
                cell = row[offset + 1]
                well = f"{first}{column}"
                if mode == "signal" and current is not None:
                    value = _as_float(cell)
                    if value is not None:
                        current.values[well] = value
                elif mode == "sample":
                    name = _as_text(cell)
                    if name:
                        sample_names.setdefault((plate_label, well), name)
            continue

        # A lone cell that is not a table header names the plate the following
        # tables belong to ('Plate 1', 'Blank plate', ...).
        if first and not any(rest):
            token = first.lower()
            if "plate" in token:
                plate_label = first
            current, mode, columns = None, None, []
            continue

    return [t for t in tables if t.values], sample_names


def _parse_layout(rows: list[list[Any]]) -> tuple[dict[str, str], dict[str, str], str | None]:
    """``Layout definitions`` -> (sample ids, group names, plate template)."""
    samples: dict[str, str] = {}
    groups: dict[str, str] = {}
    template: str | None = None
    columns: list[int] = []
    current_row_letter: str | None = None
    sub_row = 0

    for row in rows:
        cells = [_as_text(c) for c in row]
        first = cells[0] if cells else ""
        if first.lower() == "plate template":
            template = next((c for c in cells[1:] if c), None)
            continue
        header = _header_columns(row)
        if header and not first:
            columns = header
            current_row_letter, sub_row = None, 0
            continue
        if not columns:
            continue
        if _ROW_LABEL_RE.match(first):
            current_row_letter, sub_row = first, 0
        elif first:
            continue
        else:
            sub_row += 1
        if current_row_letter is None:
            continue
        target = samples if sub_row == 0 else (groups if sub_row == 1 else None)
        if target is None:
            continue
        for offset, column in enumerate(columns):
            if offset + 1 >= len(row):
                break
            text = _as_text(row[offset + 1])
            if text:
                target.setdefault(f"{current_row_letter}{column}", text)

    return samples, groups, template


def parse_skanit_report_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a SkanIt report workbook into :class:`UnifiedPlateReaderOutput`."""
    import openpyxl

    workbook = openpyxl.load_workbook(file, read_only=True, data_only=True)
    try:
        sheet_names = list(workbook.sheetnames)
        info: dict[str, dict[str, str]] = {}
        layout_rows: list[list[Any]] = []
        step_sheets: list[tuple[str, str, list[list[Any]]]] = []

        for name in sheet_names:
            lowered = name.strip().lower()
            rows = _read_rows(workbook[name])
            if lowered in _INFO_SHEETS:
                info[lowered] = _sparse_pairs(rows)
            elif lowered == _LAYOUT_SHEET:
                layout_rows = rows
            else:
                first_cell = _as_text(rows[0][0]) if rows and rows[0] else ""
                if first_cell.lower() != "measurement results":
                    continue
                match = _STEP_SHEET_RE.match(name.strip())
                label = (
                    _as_text(rows[4][0]) if len(rows) > 4 and rows[4] else ""
                ) or (match.group("label") if match else name)
                step_sheets.append((name, label, rows))

        if not step_sheets:
            raise ValueError(
                "No SkanIt step sheets found (expected a sheet whose first cell is "
                f"'Measurement results'; got sheets {sheet_names})."
            )

        session_name = ""
        run_time: datetime | None = None
        tables: list[_Table] = []
        sample_names: dict[tuple[str | None, str], str] = {}
        derived_steps: list[str] = []

        for _name, label, rows in step_sheets:
            if not session_name and len(rows) > 1 and rows[1]:
                session_name = _as_text(rows[1][0])
            if run_time is None and len(rows) > 2 and rows[2]:
                run_time = _parse_timestamp(_as_text(rows[2][0]))
            found, names = _scan_step_sheet(rows, label)
            if found:
                tables.extend(found)
            else:
                derived_steps.append(label)
            for key, name in names.items():
                sample_names.setdefault(key, name)

        if not tables:
            raise ValueError(
                "SkanIt workbook contains no raw measurement tables (only derived "
                f"steps {derived_steps or '[]'}). Kinetic and spectral-scan report "
                "layouts are not supported by this parser."
            )

        layout_samples, layout_groups, template = _parse_layout(layout_rows)

        well_count: int | None = None
        plate_rows = plate_columns = None
        if template:
            match = _WELL_TEMPLATE_RE.search(template)
            if match:
                well_count = int(match.group("wells"))
                geometry = _GEOMETRIES.get(well_count)
                if geometry:
                    plate_rows, plate_columns = geometry

        instrument = info.get("instrument information", {})
        session = info.get("session information", {})
        general = info.get("general information", {})
        protocol = info.get("protocol parameters", {})

        software_text = (
            general.get("Report generated with SW")
            or session.get("Executed with")
            or ""
        )
        software_version = None
        version_match = re.search(r"(\d+\.\d+(?:\.\d+)*)", software_text)
        if version_match:
            software_version = version_match.group(1)

        groups: list[MeasurementGroup] = []
        group_plates: list[str | None] = []
        for table in tables:
            series: list[Series] = []
            for well, value in table.values.items():
                sample_id = (
                    sample_names.get((table.plate_label, well))
                    or sample_names.get((None, well))
                    or layout_samples.get(well)
                )
                series.append(
                    Series(
                        location=well,
                        value=value,
                        sample_identifier=sample_id,
                        sample_role=_sample_role(sample_id) if sample_id else None,
                        group_identifier=layout_groups.get(well),
                    )
                )
            if not series:
                continue
            detector_wavelength = (
                Quantity(value=table.wavelength_nm, unit="nm")
                if table.wavelength_nm not in (None, 0.0)
                else None
            )
            control = DeviceControl(
                measurement_type=table.measurement_type,
                detector_wavelength=detector_wavelength,
            )
            groups.append(
                MeasurementGroup(
                    device_control=control,
                    measure_unit=table.measure_unit,
                    domain=None,
                    series=sorted(series, key=lambda s: (s.location[0], int(s.location[1:]))),
                    plate_well_count=well_count,
                    measurement_time=run_time,
                    analytical_method_identifier=table.step_label or None,
                )
            )
            group_plates.append(table.plate_label)

        measurement_types = sorted(
            {g.device_control.measurement_type for g in groups}, key=lambda m: m.value
        )

        custom: dict[str, Any] = {
            "plate_template": template,
            "measurement_group_plates": group_plates,
            "derived_steps": derived_steps,
            "instrument_information": instrument or None,
            "session_information": session or None,
            "protocol_parameters": protocol or None,
        }

        metadata = InstrumentMetadata(
            file=FileMetadata(file_name=file_name, raw_file_format="xlsx"),
            software=SoftwareMetadata(
                software_name="SkanIt",
                software_version=software_version,
            ),
            device=DeviceMetadata(
                manufacturer=Manufacturer.THERMO_FISHER,
                model_number=instrument.get("Name"),
                equipment_serial_number=instrument.get("Serial number"),
                firmware_version=instrument.get("ESW version"),
                supported_measurement_types=measurement_types,
            ),
            experiment=ExperimentMetadata(
                experiment_identifier=session.get("Session name") or session_name or None,
                experiment_type=ExperimentType.ENDPOINT,
                protocol_name=session_name or None,
                measurement_time=run_time,
                container_type=f"{well_count}-well plate" if well_count else None,
                well_count=well_count,
                plate_layout_rows=plate_rows,
                plate_layout_columns=plate_columns,
            ),
            custom_info={k: v for k, v in custom.items() if v not in (None, [], {})},
        )

        return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
    finally:
        workbook.close()
