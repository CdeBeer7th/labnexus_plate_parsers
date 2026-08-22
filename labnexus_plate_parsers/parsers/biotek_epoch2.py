"""Parser: Agilent BioTek Epoch 2 (Gen5) xlsx export -> UnifiedPlateReaderOutput.

Sheet layout (single sheet "Plate N - Sheet1"):

  Rows 0-22:  key/value metadata section
    Row 1:  Software Version | <version>
    Row 6:  Date | <Excel date as datetime>
    Row 7:  Time | <Excel time as datetime with date base 1900-01-02>
    Row 8:  Reader Type: | <model>
    Row 9:  Reader Serial Number: | <serial>
    Row 13: Plate Type | <plate description>
    Row 14: Set Temperature | "Setpoint N°C"
    Row 16: Start Kinetic | "Runtime HH:MM:SS, Interval HH:MM:SS, N Reads"

  Rows 24-35: Plate layout (ignored - header row provides well IDs).

  Row with a single integer in col 0: wavelength in nm (e.g., 630).
  Row + 2:  column header (None, 'Time', 'T NNN', 'A1', 'A2', ...).
  Subsequent rows: kinetic data until a non-data row is reached.

  Data row recognition:
    col 0 is None  AND  col 2 is numeric (temperature reading present).

  Elapsed-time encoding:
    col 1 is None          → t = 0.0 s  (first reading)
    col 1 is datetime      → (datetime - datetime(1900, 1, 2)).total_seconds()
    col 1 is timedelta     → timedelta.total_seconds()  (> 24 h readings)
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import openpyxl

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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_EPOCH2_BASE = dt.datetime(1900, 1, 2)
_SET_TEMP_RE = re.compile(r"Setpoint\s+([\d.]+)\s*°C", re.IGNORECASE)
_WAVELENGTH_RE = re.compile(r"Wavelengths?:\s*([\d.]+)", re.IGNORECASE)
_INTERVAL_RE = re.compile(r"Interval\s+([\d:]+)", re.IGNORECASE)
_READS_RE = re.compile(r"(\d+)\s+Reads", re.IGNORECASE)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _elapsed_seconds(v: Any) -> float:
    if v is None:
        return 0.0
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    if isinstance(v, dt.datetime):
        return (v - _EPOCH2_BASE).total_seconds()
    return 0.0


def _parse_metadata(rows: list[tuple]) -> dict[str, Any]:
    kv: dict[int, Any] = {}
    for i, row in enumerate(rows[:24]):
        if len(row) > 1 and row[1] is not None:
            kv[i] = row[1]

    date_val = kv.get(6)
    time_val = kv.get(7)
    measurement_time: dt.datetime | None = None
    if isinstance(date_val, dt.datetime) and isinstance(time_val, dt.datetime):
        measurement_time = dt.datetime(
            date_val.year,
            date_val.month,
            date_val.day,
            time_val.hour,
            time_val.minute,
            time_val.second,
        )

    set_temp: float | None = None
    temp_raw = kv.get(14)
    if isinstance(temp_raw, str):
        m = _SET_TEMP_RE.search(temp_raw)
        if m:
            set_temp = float(m.group(1))

    software_version = str(kv[1]) if 1 in kv else None
    reader_type = str(kv[8]).replace(":", "").strip() if 8 in kv else None
    serial = str(kv[9]) if 9 in kv else None
    plate_type = str(kv[13]) if 13 in kv else None

    wavelength: float | None = None
    wl_raw = kv.get(20)
    if isinstance(wl_raw, str):
        m = _WAVELENGTH_RE.search(wl_raw)
        if m:
            wavelength = float(m.group(1))

    return {
        "measurement_time": measurement_time,
        "set_temp": set_temp,
        "software_version": software_version,
        "reader_type": reader_type,
        "serial": serial,
        "plate_type": plate_type,
        "wavelength": wavelength,
    }


def _find_wavelength_row(rows: list[tuple]) -> int:
    """Return the index of the first row whose col-0 value is a bare integer."""
    for i, row in enumerate(rows):
        if row and _is_num(row[0]) and all(v is None for v in row[1:3]):
            return i
    raise ValueError("Could not locate the wavelength row in BioTek Epoch 2 export.")


def parse_epoch2_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Parse a BioTek Epoch 2 Gen5 xlsx export into UnifiedPlateReaderOutput."""
    wb = openpyxl.load_workbook(file, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows: list[tuple] = [tuple(r) for r in ws.iter_rows(values_only=True)]
    wb.close()

    meta = _parse_metadata(rows)

    wl_row_idx = _find_wavelength_row(rows)
    wavelength_nm: float = float(rows[wl_row_idx][0])

    header_idx = wl_row_idx + 2
    header = rows[header_idx]

    # Well IDs from header (skip None, 'Time', 'T° NNN')
    well_ids: list[str] = []
    for v in header[3:]:
        if isinstance(v, str) and v.strip():
            well_ids.append(v.strip())

    # ── Collect data rows ─────────────────────────────────────────────────────
    times: list[float] = []
    temps: list[float | None] = []
    series_vals: dict[str, list[float | None]] = {w: [] for w in well_ids}

    for row in rows[header_idx + 1 :]:
        if not row or row[0] is not None:
            break
        c2 = row[2] if len(row) > 2 else None
        # Skip blank separator rows (no temperature reading); stop when col 0 is
        # not None which marks the start of the "Results" analysis section.
        if not _is_num(c2):
            continue

        times.append(_elapsed_seconds(row[1] if len(row) > 1 else None))
        temps.append(float(c2))

        for j, well in enumerate(well_ids):
            col_idx = 3 + j
            v = row[col_idx] if col_idx < len(row) else None
            series_vals[well].append(float(v) if _is_num(v) else None)

    if not times:
        raise ValueError("No kinetic data rows found in BioTek Epoch 2 export.")

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format="xlsx"),
        software=SoftwareMetadata(
            software_name="Gen5",
            software_version=meta["software_version"],
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.AGILENT_BIOTEK,
            model_number=meta["reader_type"],
            equipment_serial_number=meta["serial"],
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.KINETIC,
            measurement_time=meta["measurement_time"],
            container_type=meta["plate_type"],
        ),
        custom_info={},
    )

    device_control = DeviceControl(
        measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
        detector_wavelength=Quantity(value=wavelength_nm, unit="nm"),
        compartment_temperature=(
            Quantity(value=meta["set_temp"], unit="C")
            if meta["set_temp"] is not None
            else None
        ),
    )

    domain = Domain(name="elapsed time", unit="s", values=times)

    well_series: list[Series] = [
        Series(location=w, values=vals)
        for w, vals in series_vals.items()
        if any(v is not None for v in vals)
    ]

    auxiliary: list[AuxiliarySeries] = []
    if any(t is not None for t in temps):
        auxiliary.append(AuxiliarySeries(name="temperature", unit="C", values=temps))

    groups: list[MeasurementGroup] = [
        MeasurementGroup(
            device_control=device_control,
            measure_unit="AU",
            domain=domain,
            series=well_series,
            auxiliary=auxiliary,
            plate_well_count=96,
            measurement_time=meta["measurement_time"],
        )
    ]

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
