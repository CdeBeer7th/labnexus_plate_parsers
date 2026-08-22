"""Parser: Tecan Magellan xlsx export -> UnifiedPlateReaderOutput.

Two export formats are handled:

  1. Long format  (one row per well, 'Well positions' column, endpoint reads).
     Header: label-col(s), 'Well positions', optionally 'Plate'.
     Single metadata section at the end.

  2. Grid format  (plate-map per timepoint, kinetic multi-label reads).
     Each cycle: label-name rows, then per-label (timepoint + '<>' header +
     A-H data rows), then a full metadata block.  Cycles repeat until EOF.

`parse_magellan_file` auto-detects the format and dispatches.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import openpyxl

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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

# -- Common regexes ----------------------------------------------------------
_WELL_RE = re.compile(r"^[A-Z]{1,2}\d{1,2}$")
_DATETIME_RE = re.compile(
    r"Date of measurement: ([\d\-]+)/Time of measurement: ([\d:]+)"
)
_TEMP_RE = re.compile(r"Meas\. temperature: (.+?): ([\d.]+)\s*°C")
_SERIAL_RE = re.compile(r"Instrument serial number:\s*(.+)")
_WAVELENGTH_RE = re.compile(r"Measurement wavelength:\s*([\d.]+)\s*\[?nm\]?")
_MODE_RE = re.compile(r"Measurement mode:\s*(.+)")
_FLASHES_RE = re.compile(r"Number of flashes:\s*(\d+)")
_PLATE_DEF_RE = re.compile(r"Plate definition file:\s*(.+)")
_MBLOCK_RE = re.compile(r"Measurement \d+:")

# -- Grid-format regexes -----------------------------------------------------
_TIME_S_RE = re.compile(r"^(\d+)s$")
_PLATE_ROW_RE = re.compile(r"^[A-P]$")
_PLATE_AREA_RE = re.compile(r"Plate area:\s*([A-Z]+)(\d+)-([A-Z]+)(\d+)", re.IGNORECASE)
_CLOSE_DATE_RE = re.compile(r"Date: \d{4}-\d{2}-\d{2}, Time:")
_INDENTED_NAME_RE = re.compile(r"^\s+Name:\s*(.+)")
_INDENTED_MODE_RE = re.compile(r"^\s+Mode:\s*(.+)")
_EXCITATION_WL_RE = re.compile(
    r"Excitation wavelength:\s*([\d.]+)\s*\[?nm\]?", re.IGNORECASE
)
_EMISSION_WL_RE = re.compile(
    r"Emission wavelength:\s*([\d.]+)\s*\[?nm\]?", re.IGNORECASE
)

Row = tuple[Any, ...]


# ============================================================================
# Shared helpers
# ============================================================================


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _load_rows(file: Any) -> list[Row]:
    wb = openpyxl.load_workbook(file, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    return rows


def _parse_dt(date_s: str, time_s: str) -> datetime:
    return datetime(
        *[int(x) for x in date_s.split("-")], *[int(x) for x in time_s.split(":")]
    )


def _is_wavelength_line(s: str) -> bool:
    """True for '595nm', '5630nm - 6060nm', etc. — not a user or device name."""
    return bool(re.match(r"^\d+nm(\s*[-–]\s*\d+nm)?$", s, re.IGNORECASE))


def _parse_meta(lines: list[str]) -> dict[str, Any]:
    """Extract common metadata fields from the string list of a metadata section.

    `lines` preserves original indentation so grid-format callers can layer
    additional parsing on top via _parse_grid_label_settings.
    """
    measurement_time = None
    method_id = None
    workspace_id = None
    serial = None
    analyst = None
    device_id = None
    temperatures: dict[str, float] = {}

    # Analyst and device_id sit immediately before 'Instrument serial number:'
    # (wavelength-summary lines such as '595nm' or '5630nm - 6060nm' are skipped).
    serial_idx = next(
        (i for i, ln in enumerate(lines) if _SERIAL_RE.match(ln.strip())), None
    )
    if serial_idx is not None:
        serial = _SERIAL_RE.match(lines[serial_idx].strip()).group(1).strip()
        if serial_idx >= 1:
            c = lines[serial_idx - 1].strip()
            if c and not _is_wavelength_line(c):
                device_id = c
        if serial_idx >= 2:
            c = lines[serial_idx - 2].strip()
            if c and not _is_wavelength_line(c):
                analyst = c

    for raw in lines:
        line = raw.strip()
        if m := _DATETIME_RE.match(line):
            measurement_time = _parse_dt(m.group(1), m.group(2))
        elif m := _TEMP_RE.match(line):
            temperatures[m.group(1).strip()] = float(m.group(2))
        elif re.match(r"[^/\\]+\.mth$", line, re.IGNORECASE) and not method_id:
            method_id = line
        elif re.match(r"[^/\\]+\.wsp$", line, re.IGNORECASE) and not workspace_id:
            workspace_id = line

    return {
        "measurement_time": measurement_time,
        "method_id": method_id,
        "workspace_id": workspace_id,
        "serial": serial,
        "analyst": analyst,
        "device_id": device_id,
        "temperatures": temperatures,
        "blocks": _parse_blocks(lines),
    }


def _parse_blocks(lines: list[str]) -> list[dict[str, Any]]:
    """Parse 'Measurement N:' setting blocks (long format only)."""
    blocks: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in lines:
        line = raw.strip()
        if _MBLOCK_RE.match(line):
            if cur is not None:
                blocks.append(cur)
            cur = {}
        elif m := _MODE_RE.match(line):
            if cur is None:
                cur = {}
            cur.setdefault("mode", m.group(1).strip())
        elif m := _WAVELENGTH_RE.match(line):
            if cur is None:
                cur = {}
            cur.setdefault("wavelength_nm", float(m.group(1)))
        elif m := _FLASHES_RE.match(line):
            if cur is not None:
                cur.setdefault("n_flashes", int(m.group(1)))
        elif m := _PLATE_DEF_RE.match(line):
            if cur is not None:
                cur.setdefault("plate_def", m.group(1).strip())
    if cur:
        blocks.append(cur)
    return blocks


# ============================================================================
# Long format (one row per well)
# ============================================================================


def _split_long(rows: list[Row]) -> tuple[list[Row], list[str]]:
    """Split at the single 'Date of measurement' line -> (data_rows, meta_strings)."""
    for i, row in enumerate(rows):
        for v in row:
            if isinstance(v, str) and _DATETIME_RE.match(v):
                meta = [
                    str(cell)
                    for row in rows[i:]
                    for cell in row
                    if isinstance(cell, str) and cell.strip()
                ]
                return rows[:i], meta
    return rows, []


def _header(rows: list[Row]) -> tuple[int, dict[str, int]]:
    """Return (well_col_idx, {label_name: col_idx}) from the header row."""
    for row in rows:
        for i, v in enumerate(row):
            if v == "Well positions":
                labels: dict[str, int] = {}
                for j, cell in enumerate(row):
                    if j == i or not isinstance(cell, str) or not cell.strip():
                        continue
                    cell = cell.strip()
                    if cell == "Plate" or re.match(r"\w+\s*=\s*\d+", cell):
                        continue
                    labels[cell] = j
                return i, labels
    raise ValueError("No 'Well positions' column found in Magellan export")


def _read_data(
    rows: list[Row], well_col: int, label_cols: dict[str, int]
) -> dict[str, dict[str, float | None]]:
    """Return {label: {well_id: value}} filtering only rows with valid well IDs."""
    data: dict[str, dict[str, float | None]] = {lbl: {} for lbl in label_cols}
    for row in rows:
        if well_col >= len(row):
            continue
        well = row[well_col]
        if not isinstance(well, str) or not _WELL_RE.match(well.strip()):
            continue
        well = well.strip()
        for lbl, col in label_cols.items():
            v = row[col] if col < len(row) else None
            data[lbl][well] = float(v) if _is_num(v) else None
    return data


def _plate_well_count(plate_def: str | None) -> int | None:
    if not plate_def:
        return None
    for n in (1536, 384, 96, 48, 24, 12, 6):
        if str(n) in plate_def:
            return n
    return None


def _parse_long(rows: list[Row], file_name: str) -> UnifiedPlateReaderOutput:
    data_rows, meta_lines = _split_long(rows)
    well_col, label_cols = _header(data_rows)
    well_data = _read_data(data_rows, well_col, label_cols)
    meta = _parse_meta(meta_lines)

    label_names = list(label_cols)
    blocks = meta["blocks"]
    first_block = blocks[0] if blocks else {}
    well_count = _plate_well_count(first_block.get("plate_def"))

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format="xlsx"),
        software=SoftwareMetadata(software_name="Magellan"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.TECAN,
            device_identifier=meta["device_id"],
            equipment_serial_number=meta["serial"],
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.ENDPOINT,
            analyst=meta["analyst"],
            measurement_time=meta["measurement_time"],
            protocol_name=meta["method_id"],
            well_count=well_count,
        ),
        custom_info={"workspace_file": meta["workspace_id"]}
        if meta["workspace_id"]
        else {},
    )

    groups: list[MeasurementGroup] = []
    for i, label in enumerate(label_names):
        block = blocks[i] if i < len(blocks) else {}
        wells = well_data.get(label, {})

        wl_nm: float | None = block.get("wavelength_nm")
        n_flashes: int | None = block.get("n_flashes")
        temp_c: float | None = meta["temperatures"].get(label)

        series = [
            Series(location=well, value=value)
            for well, value in sorted(wells.items())
            if value is not None
        ]
        if not series:
            continue

        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                    detector_wavelength=(
                        Quantity(value=wl_nm, unit="nm") if wl_nm is not None else None
                    ),
                    number_of_averages=n_flashes,
                    compartment_temperature=(
                        Quantity(value=temp_c, unit="C") if temp_c is not None else None
                    ),
                ),
                measure_unit="AU",
                series=series,
                plate_well_count=well_count,
                measurement_time=meta["measurement_time"],
                analytical_method_identifier=label,
            )
        )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


# ============================================================================
# Grid format (plate-map kinetic)
# ============================================================================


def _is_grid_format(rows: list[Row]) -> bool:
    """Grid format has a '<>' column-header row; long format has 'Well positions'."""
    for row in rows[:25]:
        if row[0] == "<>":
            return True
    return False


def _parse_grid_data_block(rows: list[Row]) -> dict[str, Any]:
    """Parse the data portion (before metadata) of one grid cycle.

    Returns {labels, grids, offsets} where:
      labels:  list of label names in order
      grids:   {label: {well_id: value}}
      offsets: {label: within-cycle time offset in seconds}
    """
    labels: list[str] = []
    grids: dict[str, dict[str, float | None]] = {}
    offsets: dict[str, int] = {}

    i, n = 0, len(rows)

    # Collect label-name rows (all strings before the first timepoint row)
    while i < n:
        v = rows[i][0]
        if isinstance(v, str) and _TIME_S_RE.match(v.strip()):
            break
        if isinstance(v, str) and v.strip() and v.strip() != "<>":
            labels.append(v.strip())
        i += 1

    # Read each label's (timepoint, grid) pair in positional order
    label_idx = 0
    while i < n and label_idx < len(labels):
        v = rows[i][0]
        if not isinstance(v, str):
            i += 1
            continue
        if m := _TIME_S_RE.match(v.strip()):
            label = labels[label_idx]
            offsets[label] = int(m.group(1))
            i += 1
            col_nums: list[int] = []
            if i < n and rows[i][0] == "<>":
                col_nums = [int(c) for c in rows[i][1:] if isinstance(c, (int, float))]
                i += 1
            grid: dict[str, float | None] = {}
            while (
                i < n
                and isinstance(rows[i][0], str)
                and _PLATE_ROW_RE.match(rows[i][0])
            ):
                row_letter = rows[i][0]
                for j, col in enumerate(col_nums):
                    val = rows[i][j + 1] if j + 1 < len(rows[i]) else None
                    grid[f"{row_letter}{col}"] = float(val) if _is_num(val) else None
                i += 1
            grids[label] = grid
            label_idx += 1
        else:
            i += 1

    return {"labels": labels, "grids": grids, "offsets": offsets}


def _parse_grid_label_settings(lines: list[str]) -> dict[str, dict[str, Any]]:
    """Extract per-label instrument settings from indented grid-format metadata.

    Indented 'Name:' lines (4 spaces) identify measurement labels; the
    non-indented 'Name:' line belongs to the plate definition and is skipped.
    """
    settings: dict[str, dict[str, Any]] = {}
    cur: str | None = None
    for raw in lines:
        stripped = raw.strip()
        if m := _INDENTED_NAME_RE.match(raw):
            cur = m.group(1).strip()
            settings.setdefault(cur, {})
        elif cur:
            if m := _INDENTED_MODE_RE.match(raw):
                settings[cur].setdefault("mode", m.group(1).strip())
            elif m := _EXCITATION_WL_RE.match(stripped):
                settings[cur]["excitation_nm"] = float(m.group(1))
            elif m := _EMISSION_WL_RE.match(stripped):
                settings[cur]["emission_nm"] = float(m.group(1))
            elif m := _WAVELENGTH_RE.match(stripped):
                settings[cur]["wavelength_nm"] = float(m.group(1))
            elif m := _FLASHES_RE.match(stripped):
                settings[cur].setdefault("n_flashes", int(m.group(1)))
    return settings


def _well_count_from_plate_area(lines: list[str]) -> int | None:
    for raw in lines:
        if m := _PLATE_AREA_RE.match(raw.strip()):
            n_rows = ord(m.group(3).upper()) - ord(m.group(1).upper()) + 1
            n_cols = int(m.group(4)) - int(m.group(2)) + 1
            return n_rows * n_cols
    return None


def _mode_to_type(mode: str) -> MeasurementType:
    m = mode.lower()
    if "fluorescence" in m:
        return MeasurementType.FLUORESCENCE
    if "luminescence" in m:
        return MeasurementType.LUMINESCENCE
    return MeasurementType.ULTRAVIOLET_ABSORBANCE


def _measure_unit(mtype: MeasurementType) -> str:
    return "RFU" if mtype == MeasurementType.FLUORESCENCE else "AU"


def _parse_grid(rows: list[Row], file_name: str) -> UnifiedPlateReaderOutput:
    # Locate all metadata sections (each starts with 'Date of measurement:')
    meta_starts = [
        i
        for i, r in enumerate(rows)
        if isinstance(r[0], str) and _DATETIME_RE.match(r[0])
    ]
    if not meta_starts:
        raise ValueError("No 'Date of measurement' line found in grid-format file")

    cycles: list[dict[str, Any]] = []
    prev_end = 0

    for ms in meta_starts:
        data_rows = rows[prev_end:ms]

        # Metadata ends at the closing 'Date: YYYY-MM-DD, Time:' line
        meta_end = ms
        for j in range(ms, len(rows)):
            if isinstance(rows[j][0], str) and _CLOSE_DATE_RE.match(rows[j][0]):
                meta_end = j + 1
                break

        # Preserve raw strings (including leading whitespace) for indented-line parsing
        meta_strings = [
            str(cell)
            for row in rows[ms:meta_end]
            for cell in row
            if isinstance(cell, str) and cell.strip()
        ]

        dt_m = _DATETIME_RE.match(rows[ms][0])
        timestamp = _parse_dt(dt_m.group(1), dt_m.group(2))

        block = _parse_grid_data_block(data_rows)
        cycles.append(
            {
                "timestamp": timestamp,
                "meta_strings": meta_strings,
                "labels": block["labels"],
                "grids": block["grids"],
                "offsets": block["offsets"],
            }
        )
        prev_end = meta_end

    first_meta = cycles[0]["meta_strings"]
    meta = _parse_meta(first_meta)
    label_settings = _parse_grid_label_settings(first_meta)
    well_count = _well_count_from_plate_area(first_meta) or 96

    # Collect all wells per label (defensive: some cycles may skip wells)
    label_names = cycles[0]["labels"]
    lbl_wells: dict[str, set[str]] = {lbl: set() for lbl in label_names}
    for cycle in cycles:
        for lbl in label_names:
            lbl_wells[lbl].update(cycle["grids"].get(lbl, {}).keys())

    # Average temperatures per label across all cycles
    all_temps: dict[str, list[float]] = {}
    for cycle in cycles:
        for raw in cycle["meta_strings"]:
            if m := _TEMP_RE.match(raw.strip()):
                all_temps.setdefault(m.group(1).strip(), []).append(float(m.group(2)))
    avg_temps: dict[str, float | None] = {
        lbl: (sum(v) / len(v) if v else None) for lbl, v in all_temps.items()
    }

    # Build per-label (domain, series) from all cycles
    t0 = cycles[0]["timestamp"]
    domain_times: dict[str, list[float]] = {lbl: [] for lbl in label_names}
    well_vals: dict[str, dict[str, list[float | None]]] = {
        lbl: {w: [] for w in lbl_wells[lbl]} for lbl in label_names
    }

    for cycle in cycles:
        elapsed = (cycle["timestamp"] - t0).total_seconds()
        for lbl in label_names:
            offset = cycle["offsets"].get(lbl, 0)
            domain_times[lbl].append(elapsed + offset)
            grid = cycle["grids"].get(lbl, {})
            for well in lbl_wells[lbl]:
                well_vals[lbl][well].append(grid.get(well))

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format="xlsx"),
        software=SoftwareMetadata(software_name="Magellan"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.TECAN,
            device_identifier=meta["device_id"],
            equipment_serial_number=meta["serial"],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.KINETIC,
            analyst=meta["analyst"],
            measurement_time=cycles[0]["timestamp"],
            protocol_name=meta["method_id"],
            well_count=well_count,
        ),
        custom_info={"workspace_file": meta["workspace_id"]}
        if meta["workspace_id"]
        else {},
    )

    groups: list[MeasurementGroup] = []
    for lbl in label_names:
        lbl_s = label_settings.get(lbl, {})
        mtype = _mode_to_type(lbl_s.get("mode", ""))
        wl = lbl_s.get("wavelength_nm")
        exc = lbl_s.get("excitation_nm")
        emi = lbl_s.get("emission_nm")
        flashes = lbl_s.get("n_flashes")
        temp_c = avg_temps.get(lbl)
        times = domain_times[lbl]

        series = [
            Series(location=well, values=vals)
            for well, vals in sorted(well_vals[lbl].items())
            if any(v is not None for v in vals)
        ]
        if not series:
            continue

        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=mtype,
                    detector_wavelength=(
                        Quantity(value=wl, unit="nm") if wl is not None else None
                    ),
                    excitation_wavelength=(
                        Quantity(value=exc, unit="nm") if exc is not None else None
                    ),
                    emission_wavelength=(
                        Quantity(value=emi, unit="nm") if emi is not None else None
                    ),
                    number_of_averages=flashes,
                    compartment_temperature=(
                        Quantity(value=temp_c, unit="C") if temp_c is not None else None
                    ),
                ),
                measure_unit=_measure_unit(mtype),
                domain=Domain(name="elapsed time", unit="s", values=times),
                series=series,
                plate_well_count=well_count,
                measurement_time=cycles[0]["timestamp"],
                analytical_method_identifier=lbl,
            )
        )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


# ============================================================================
# Public entry point
# ============================================================================


def parse_magellan_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    rows = _load_rows(file)
    if _is_grid_format(rows):
        return _parse_grid(rows, file_name)
    return _parse_long(rows, file_name)
