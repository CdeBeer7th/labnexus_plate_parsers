"""

Parser: Thermo Fisher Multiskan Sky (SkanIt) xlsx export -> UnifiedPlateReaderOutput.

Workbook shape this targets (5 sheets):
  - "Absorbance results"   wide kinetic table: Reading# | well1 | well2 | ...
                            followed by a second "Reading / Times [s]" block
                            giving each well's OWN elapsed-time axis, then a
                            trailing "Time base [s]" row (nominal axis).
  - "Raw data <wavelength> nm"  long-format restatement of the same data
                            (Well | Wavelength(s) | Raw absorbance | Measurement
                            time(s)) - redundant with the wide sheet, used here
                            only to corroborate well IDs/wavelength.
  - "General information"  key/value run + protocol metadata.
  - "Plate layout"          which wells were read (X marks), 96-well grid.
                            The grid's row-label/column-number extent is also
                            used to infer the plate's physical width and height
                            in vessels (e.g. 8 rows x 12 columns) - see
                            ExperimentMetadata.plate_layout_rows/_columns.
  - "Run log"               event/temperature trace with Excel-serial timestamps.

Mapping decisions:
  - One MeasurementGroup per wavelength block in "Absorbance results"
    (this file has one: 340 nm). device_control.detector_wavelength comes
    from "General information" -> Wavelength(s) [nm].
  - PER-WELL TIME OFFSETS ARE REAL, NOT NOISE: the reader scans wells
    sequentially within each kinetic cycle, so well N is read ~0.42-0.43s
    after well N-1 at every reading - a fixed, well-specific offset that
    holds across all 101 readings (verified directly against the sheet).
    A MeasurementGroup has exactly ONE shared `domain` for every series it
    contains, with no per-series offset field, so a single group covering
    all 7 wells would have to collapse those offsets onto one axis and
    silently lose them. Instead, this parser emits one MeasurementGroup
    PER WELL: each group holds a single Series, and that series' `domain`
    is simply that well's own true time column - the well's real timing
    is preserved exactly, just at the cost of (well_count) small groups
    instead of one big one.
  - series.values = each well's absorbance column from the first block,
    in domain order.
  - sample_role: inferred from "Plate layout" (marked wells = sample,
    unmarked = unknown) - this sheet has no explicit blank/control marking,
    so we default marked wells to SAMPLE and leave it there; nothing in the
    file lets us distinguish blanks from samples.
  - PLATE WIDTH/HEIGHT IN VESSELS: "Plate layout" always draws the full
    physical grid for the selected plate type - e.g. rows A-H x columns 1-12
    for a 96-well plate - regardless of which individual wells were marked
    'X' as read. So plate_layout_rows/plate_layout_columns are taken from
    the grid's row-label/column-number EXTENT, not from the bounding box of
    the marked wells (a plate with only column 2 marked, as in this file,
    is still 8x12, not 8x1). well_count is then rows*columns, preferred over
    parsing the free-text "Plate template" field (e.g. "96 well plate");
    the two are cross-checked and any disagreement is surfaced in
    custom_info rather than silently resolved, since it would indicate a
    non-standard plate.
  - Run log -> the sheet has 22 actual "Temperature" rows (bracketed by a
    "Start time" and " End time" row), sampled roughly every 24-36s - NOT
    101 of them, and not aligned to the absorbance kinetic-reading times.
    Because the temperature domain does not coincide with the absorbance
    domain, it is emitted as a dedicated MeasurementGroup (measurement_type
    TEMPERATURE, series location "instrument") with its own elapsed-time
    domain — the 22 real instrument readings verbatim and unresampled.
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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

EXCEL_EPOCH = dt.datetime(
    1899, 12, 30
)  # Excel's day-0, accounting for the 1900 leap bug


def _excel_serial_to_dt(serial: float | dt.datetime) -> dt.datetime:
    if isinstance(serial, dt.datetime):
        return serial
    return EXCEL_EPOCH + dt.timedelta(days=float(serial))


def _norm_well(label: str) -> str:
    """'A 2' / 'A2' -> 'A2'."""
    return re.sub(r"\s+", "", str(label))


def _kv_sheet_to_dict(ws: Worksheet, key_col: int, val_col: int) -> dict[str, Any]:
    """Read a 'label in key_col, value in val_col' style sheet into a dict,
    skipping section-header rows (no value) and blank rows.
    """
    out: dict[str, Any] = {}
    for row in ws.iter_rows():
        key = row[key_col - 1].value
        val = row[val_col - 1].value if len(row) >= val_col else None
        if key is None or val is None:
            continue
        out[str(key).strip().rstrip(":")] = val
    return out


def _find_wavelength_blocks(ws: Worksheet) -> list[tuple[int, int, list[str]]]:
    """Locate each 'Reading | well1 | well2 | ...' header row in the wide
    results sheet, returning (header_row, first_data_row, [well_ids]).
    """
    blocks: list[tuple[int, int, list[str]]] = []
    for row in ws.iter_rows():
        if row[0].value == "Reading":
            header_row = row[0].row
            wells = [_norm_well(c.value) for c in row[1:] if c.value is not None]
            blocks.append((header_row, header_row + 1, wells))
    return blocks


def _read_results_block(
    ws: Worksheet, header_row: int, n_wells: int, n_readings: int
) -> list[list[float | None]]:
    """Read n_readings rows x n_wells cols starting just below header_row.
    Returns one list of values per well (column-major).
    """
    cols: list[list[float | None]] = [[] for _ in range(n_wells)]
    for r in range(header_row + 1, header_row + 1 + n_readings):
        for i in range(n_wells):
            v = ws.cell(r, 2 + i).value
            cols[i].append(float(v) if v is not None else None)
    return cols


def _read_time_block(
    ws: Worksheet, data_start_row: int, n_wells: int, n_readings: int
) -> list[list[float]]:
    """Same shape as _read_results_block, but for the per-well time columns.
    Each well genuinely has its own time axis (a fixed scan-order offset from
    every other well, e.g. well 2 is read ~0.42s after well 1 at every single
    reading) - this is real instrument timing, not noise to average away.
    """
    cols: list[list[float]] = [[] for _ in range(n_wells)]
    for r in range(data_start_row, data_start_row + n_readings):
        for i in range(n_wells):
            cols[i].append(float(ws.cell(r, 2 + i).value))
    return cols


def _read_plate_layout(ws: Worksheet) -> tuple[set[str], int, int]:
    """Parse the 'Plate layout' grid.

    Returns (marked_wells, n_rows, n_columns).

    The grid's row labels (A, B, C, ...) and column numbers (1, 2, 3, ...) are
    the PHYSICAL plate template - SkanIt always draws the full vessel grid for
    the selected plate type (e.g. all of A1-H12 for a 96-well plate), regardless
    of which wells were actually read/marked with 'X'. So n_rows/n_columns here
    are the plate's true width/height in vessels, not just the bounding box of
    the marked wells - a plate with only column 2 marked (as in this file) is
    still inferred as 8 rows x 12 columns, not 8x1.
    """
    marked: set[str] = set()
    header = [c.value for c in ws[1]]
    col_numbers = {
        idx: header[idx] for idx in range(1, len(header)) if header[idx] is not None
    }
    row_labels: list[str] = []
    for row in ws.iter_rows(min_row=2):
        row_label = row[0].value
        if row_label is None:
            continue
        row_labels.append(str(row_label))
        for idx, col_num in col_numbers.items():
            cell = row[idx].value if idx < len(row) else None
            if cell is not None and str(cell).strip() != "":
                marked.add(f"{row_label}{int(col_num)}")

    n_columns = len(col_numbers)
    n_rows = len(row_labels)
    return marked, n_rows, n_columns


def _read_run_log_temperature(
    ws: Worksheet,
) -> tuple[dt.datetime | None, list[tuple[float, float]]]:
    """Returns (run_start_time, [(elapsed_seconds, temperature_C), ...]) using
    ONLY rows literally labeled 'Temperature' - the sheet also has bracketing
    'Start time' / ' End time' rows (note the leading space on the latter)
    which are read for the start timestamp but are not temperature readings
    and must not be counted as ones.
    """
    start_time: dt.datetime | None = None
    points: list[tuple[dt.datetime, float]] = []
    for row in ws.iter_rows():
        label = row[0].value
        value = row[1].value if len(row) > 1 else None
        serial = row[2].value if len(row) > 2 else None
        if label == "Start time" and serial is not None:
            start_time = _excel_serial_to_dt(serial)
        elif label == "Temperature" and serial is not None and value is not None:
            points.append((_excel_serial_to_dt(serial), float(value)))
    if start_time is None and points:
        start_time = points[0][0]
    elapsed = (
        [((ts - start_time).total_seconds(), temp) for ts, temp in points]
        if start_time
        else []
    )
    return start_time, elapsed


_RAW_SHEET = re.compile(r"^Raw data\s+([\d.]+)\s*nm$", re.IGNORECASE)


def _read_raw_data_sheets(
    wb: Any,
) -> list[tuple[float, dict[str, tuple[list[float], list[float | None]]]]]:
    """Read every 'Raw data <wavelength> nm' sheet.

    SkanIt writes the same readings twice: the wide 'Absorbance results' table
    and a long-format 'Raw data <wavelength> nm' sheet with one row per
    (well, reading)::

        Well | Wavelength(s) [nm] | Raw absorbance | Measurement time(s)

    Users routinely rework the wide sheet by hand (replacing it with a tidy
    ``Time_min | A10 | B10 ...`` table for their own notebooks), while the raw
    sheet is left alone. It is therefore the fallback source when the wide
    sheet no longer has SkanIt's block layout.

    Returns:
        ``[(wavelength_nm, {well: (times_s, values)}), ...]`` in sheet order,
        wells in first-appearance order. Sheets without the expected header are
        skipped.
    """
    out: list[tuple[float, dict[str, tuple[list[float], list[float | None]]]]] = []
    for name in wb.sheetnames:
        match = _RAW_SHEET.match(name.strip())
        if match is None:
            continue
        ws = wb[name]
        header_found = False
        columns: dict[str, int] = {}
        wells: dict[str, tuple[list[float], list[float | None]]] = {}
        for row in ws.iter_rows(values_only=True):
            cells = list(row)
            if not header_found:
                labels = [str(c).strip() if c is not None else "" for c in cells]
                if "Well" in labels:
                    for index, label in enumerate(labels):
                        lowered = label.lower()
                        if lowered == "well":
                            columns["well"] = index
                        elif "absorbance" in lowered:
                            columns["value"] = index
                        elif lowered.startswith("measurement time"):
                            columns["time"] = index
                    header_found = {"well", "value", "time"} <= set(columns)
                continue
            well = cells[columns["well"]] if columns["well"] < len(cells) else None
            time = cells[columns["time"]] if columns["time"] < len(cells) else None
            if well is None or time is None:
                continue
            try:
                elapsed = float(time)
            except (TypeError, ValueError):
                continue
            value = cells[columns["value"]] if columns["value"] < len(cells) else None
            try:
                reading: float | None = float(value) if value is not None else None
            except (TypeError, ValueError):
                reading = None
            times, values = wells.setdefault(_norm_well(well), ([], []))
            times.append(elapsed)
            values.append(reading)
        if header_found and wells:
            out.append((float(match.group(1)), wells))
    return out


def _has_wide_blocks(ws: Worksheet) -> bool:
    """Whether 'Absorbance results' still has SkanIt's value + time blocks."""
    return len(_find_wavelength_blocks(ws)) >= 2


def parse_multiskan_file(path, file_name) -> UnifiedPlateReaderOutput:
    wb = openpyxl.load_workbook(path, data_only=True)

    info = _kv_sheet_to_dict(wb["General information"], key_col=3, val_col=4)
    # 'Plate layout' and 'Run log' are context, not data: a hand-trimmed
    # workbook without them still carries every reading.
    if "Plate layout" in wb.sheetnames:
        plate_marked_wells, plate_layout_rows, plate_layout_columns = (
            _read_plate_layout(wb["Plate layout"])
        )
    else:
        plate_marked_wells, plate_layout_rows, plate_layout_columns = set(), 0, 0
    if "Run log" in wb.sheetnames:
        run_start, temp_samples = _read_run_log_temperature(wb["Run log"])
    else:
        run_start, temp_samples = None, []

    # ---- metadata -------------------------------------------------------
    exec_time_serial = info.get("Execution time")
    measurement_time = (
        _excel_serial_to_dt(exec_time_serial)
        if isinstance(exec_time_serial, (int, float))
        else (exec_time_serial if isinstance(exec_time_serial, dt.datetime) else None)
    )

    set_temp_raw = str(info.get("Set temperature", "")).strip()
    set_temp_value = None
    m = re.match(r"([\d.]+)", set_temp_raw)
    if m:
        set_temp_value = float(m.group(1))

    well_count_from_template = None
    plate_template = info.get("Plate template")
    if plate_template:
        m2 = re.match(r"(\d+)", str(plate_template))
        if m2:
            well_count_from_template = int(m2.group(1))

    # The 'Plate layout' sheet's grid extent (n_rows x n_columns) is the
    # ground-truth physical geometry of the plate SkanIt drew - it doesn't
    # depend on which wells were actually read/marked. Prefer it over the
    # free-text "Plate template" field, but keep both: if they disagree,
    # that's worth surfacing rather than silently picking one.
    well_count_from_grid = (
        plate_layout_rows * plate_layout_columns
        if plate_layout_rows and plate_layout_columns
        else None
    )
    well_count = well_count_from_grid or well_count_from_template
    well_count_mismatch = (
        well_count_from_grid is not None
        and well_count_from_template is not None
        and well_count_from_grid != well_count_from_template
    )

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name.rsplit("/", maxsplit=1)[-1],
            raw_file_format="xlsx",
        ),
        software=SoftwareMetadata(
            software_name="SkanIt",
            software_version=str(info.get("Version")) if info.get("Version") else None,
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number=str(info.get("Name")) if info.get("Name") else None,
            equipment_serial_number=str(info.get("Serial number"))
            if info.get("Serial number")
            else None,
            firmware_version=str(info.get("Firmware version"))
            if info.get("Firmware version")
            else None,
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=(
                ExperimentType.KINETIC
                if str(info.get("Measurement type", "")).lower() == "kinetic"
                else None
            ),
            protocol_name=str(info.get("Assay type"))
            if info.get("Assay type")
            else None,
            measurement_time=measurement_time,
            container_type=str(plate_template) if plate_template else None,
            well_count=well_count,
            plate_layout_rows=plate_layout_rows or None,
            plate_layout_columns=plate_layout_columns or None,
        ),
        custom_info={
            "cuvette_enabled": info.get("Cuvette"),
            "incubator_on": info.get("Is incubator on?"),
            "shake": info.get("Shake"),
            "kinetic_interval": info.get("Kinetic interval"),
            "kinetic_total_time": info.get("Kinetic total time"),
            # well_count is normally redundant with plate_layout_rows *
            # plate_layout_columns; flagged here only if the 'Plate layout'
            # grid extent disagrees with the 'Plate template' text field,
            # which would indicate an unusual/non-standard plate.
            "well_count_mismatch_grid_vs_template": (
                {
                    "from_plate_layout_grid": well_count_from_grid,
                    "from_plate_template_text": well_count_from_template,
                }
                if well_count_mismatch
                else None
            ),
        },
    )

    set_temperature = (
        Quantity(value=set_temp_value, unit="C") if set_temp_value is not None else None
    )
    results_ws = (
        wb["Absorbance results"] if "Absorbance results" in wb.sheetnames else None
    )
    if results_ws is None or not _has_wide_blocks(results_ws):
        raw_sheets = _read_raw_data_sheets(wb)
        if not raw_sheets:
            raise ValueError(
                "expected a value block followed by a 'Reading / Times [s]' axis "
                "block in 'Absorbance results', or a 'Raw data <wavelength> nm' "
                "sheet to fall back on"
            )
        metadata.custom_info["data_source_sheet"] = "raw data (fallback)"
        metadata.custom_info["data_source_note"] = (
            "'Absorbance results' does not have SkanIt's block layout (it was "
            "probably reworked by hand); readings were taken from the untouched "
            "'Raw data <wavelength> nm' sheet(s) instead"
        )
        # Machine-readable flag: the workbook is no longer the file the
        # instrument wrote. Readings are recoverable from the raw sheet, but
        # anything that existed only in the reworked sheet (SkanIt's per-well
        # time block, its 'Time base' row) is gone, and nothing in the file says
        # who changed what. Consumers surface this as broken provenance.
        metadata.custom_info["provenance"] = {
            "status": "hand_edited",
            "edited_sheets": (
                ["Absorbance results"] if results_ws is not None else []
            ),
            "missing_sheets": [
                name
                for name in ("Absorbance results", "Plate layout", "Run log")
                if name not in wb.sheetnames
            ],
            "evidence": (
                "results sheet lacks SkanIt's 'Reading' value block and "
                "'Reading / Times [s]' axis block"
                if results_ws is not None
                else "results sheet missing"
            ),
            "data_recovered_from": [
                name for name in wb.sheetnames if _RAW_SHEET.match(name.strip())
            ],
        }
        raw_groups: list[MeasurementGroup] = []
        for wavelength, wells_data in raw_sheets:
            control = DeviceControl(
                measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                detector_wavelength=Quantity(value=wavelength, unit="nm"),
                compartment_temperature=set_temperature,
            )
            for well_id, (times, values) in wells_data.items():
                order = sorted(range(len(times)), key=times.__getitem__)
                role = (
                    SampleRole.SAMPLE
                    if not plate_marked_wells or well_id in plate_marked_wells
                    else SampleRole.UNKNOWN
                )
                raw_groups.append(
                    MeasurementGroup(
                        device_control=control,
                        measure_unit="AU",
                        domain=Domain(
                            name="elapsed time",
                            unit="s",
                            values=[times[i] for i in order],
                        ),
                        series=[
                            Series(
                                location=well_id,
                                values=[values[i] for i in order],
                                sample_role=role,
                            )
                        ],
                        plate_well_count=well_count,
                        measurement_time=measurement_time,
                    )
                )
        raw_groups.extend(_temperature_groups(temp_samples, measurement_time))
        return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=raw_groups)

    # ---- measurement group(s) from "Absorbance results" -----------------
    blocks = _find_wavelength_blocks(results_ws)
    value_header_row, value_data_start, wells = blocks[0]
    time_header_row, time_data_start, time_wells = blocks[1]
    # the time block's header row is literally "Times [s]" repeated per column
    # (not well IDs) - only the column *count* needs to line up with `wells`
    if len(time_wells) != len(wells):
        raise ValueError(
            f"time block has {len(time_wells)} columns, value block has {len(wells)}"
        )

    # number of kinetic readings: count contiguous numeric "Reading" index
    # rows below the value header (there may be blank separator rows before
    # the next header, so don't just subtract header row numbers)
    n_readings = 0
    r = value_data_start
    while isinstance(results_ws.cell(r, 1).value, (int, float)):
        n_readings += 1
        r += 1

    value_cols = _read_results_block(
        results_ws, value_header_row, len(wells), n_readings
    )

    # sanity-check: SkanIt appends one more row, "Time base [s]", after the
    # per-well time block (one nominal value per well-column, not per
    # reading) - confirms we've landed on the expected sheet layout
    time_base_row = time_header_row + 1 + n_readings
    time_base_label = results_ws.cell(time_base_row, 1).value
    if time_base_label != "Time base [s]":
        raise ValueError(
            f"expected 'Time base [s]' row at {time_base_row}, found {time_base_label!r}"
        )

    # each well's OWN time axis - verified to carry a fixed, well-specific
    # offset (~0.42-0.43s per scan position) relative to every other well,
    # consistent across all n_readings rows. Real instrument timing, kept
    # per well rather than collapsed onto one shared axis.
    time_cols = _read_time_block(results_ws, time_data_start, len(wells), n_readings)

    wavelength_nm = None
    wl_raw = info.get("Wavelength(s) [nm]")
    if wl_raw:
        m3 = re.match(r"([\d.]+)", str(wl_raw))
        if m3:
            wavelength_nm = float(m3.group(1))

    device_control = DeviceControl(
        measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
        detector_wavelength=(
            Quantity(value=wavelength_nm, unit="nm")
            if wavelength_nm is not None
            else None
        ),
        compartment_temperature=(
            Quantity(value=set_temp_value, unit="C")
            if set_temp_value is not None
            else None
        ),
    )

    # one MeasurementGroup PER WELL: with a single series per group, that
    # series' `domain` IS the well's own true time axis - no shared-axis
    # compromise, and no offset information silently discarded.
    groups: list[MeasurementGroup] = []
    # strict=False preserves the pre-extraction behaviour: a sheet whose value
    # and time blocks disagree on well count is truncated to the shorter one
    # rather than raising.
    for well_id, values, times in zip(wells, value_cols, time_cols, strict=False):
        role = (
            SampleRole.SAMPLE if well_id in plate_marked_wells else SampleRole.UNKNOWN
        )
        domain = Domain(name="elapsed time", unit="s", values=times)
        groups.append(
            MeasurementGroup(
                device_control=device_control,
                measure_unit="AU",
                domain=domain,
                series=[Series(location=well_id, values=values, sample_role=role)],
                plate_well_count=well_count,
                measurement_time=measurement_time,
            )
        )

    groups.extend(_temperature_groups(temp_samples, measurement_time))
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def _temperature_groups(
    temp_samples: list[tuple[float, float]],
    measurement_time: dt.datetime | None,
) -> list[MeasurementGroup]:
    """The run-log temperature trace as its own group.

    The run log has its own time axis (22 pts) that does not coincide with the
    absorbance domain (101 pts), so it gets its own group rather than an
    AuxiliarySeries forced onto a mismatched domain.
    """
    if not temp_samples:
        return []
    temp_times = [t for t, _ in temp_samples]
    temp_values: list[float | None] = [v for _, v in temp_samples]
    return [
        MeasurementGroup(
            device_control=DeviceControl(measurement_type=MeasurementType.TEMPERATURE),
            measure_unit="C",
            domain=Domain(name="elapsed time", unit="s", values=temp_times),
            series=[Series(location="instrument", values=temp_values)],
            measurement_time=measurement_time,
        )
    ]
