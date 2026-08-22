r"""Parser: Molecular Devices SpectraMax 190 (SoftMax Pro Classic) txt export.

Converts to UnifiedPlateReaderOutput.

File format (tab-separated, CRLF line endings, European comma decimal):

  Line 0:  "##BLOCKS= N          "
  Line 1:  Plate block header  (tab-separated fields)
    field[0]  = "Plate:"
    field[1]  = plate ID
    field[4]  = "Kinetic"
    field[5]  = "Absorbance"
    field[8]  = n_readings (int)
    field[9]  = total_seconds (int)
    field[10] = interval_s (int)
    field[15] = wavelength_nm (int)
    field[17] = n_columns (int)       # 12 for 96-well
    field[18] = n_wells (int)         # 96
  Line 2:  Column header: "Time(hh:mm:ss)\tTemperature(C)\t1\t2\t...\t12\t"
  Data block repeats per timepoint:
    Row A:  "<time>\t<temp>\t<A1>\t<A2>\t...\t<A12>\t\t"
    Row B:  "\t\t<B1>\t...\t<B12>\t\t"
    ...
    Row H:  "\t\t<H1>\t...\t<H12>\t\t"
    Blank:  "\t\t\t"
  Second section (spaces / analysis) begins after n_readings timepoints -
  stop parsing when the time cell is not a valid time string or is a space.

  Time format:  "MM:SS" for < 1 hour, "H:MM:SS" for >= 1 hour (despite the
  "hh:mm:ss" column header).

  Decimal separator: comma (European locale) - replace ',' with '.' before
  parsing floats.
"""

from __future__ import annotations

import re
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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_ROW_LETTERS = list("ABCDEFGH")
_N_PLATE_ROWS = 8
_TIME_RE = re.compile(r"^(\d+):(\d+)(?::(\d+))?$")


def _parse_time(s: str) -> float | None:
    """'MM:SS' or 'H:MM:SS' -> seconds. Returns None if not parsable."""
    s = s.strip()
    m = _TIME_RE.match(s)
    if not m:
        return None
    a, b, c = m.group(1), m.group(2), m.group(3)
    if c is not None:
        return int(a) * 3600 + int(b) * 60 + int(c)
    return int(a) * 60 + int(b)


def _eu_float(s: str) -> float | None:
    s = s.strip().replace(",", ".")
    if not s or s == " ":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_plate_header(line: str) -> dict[str, Any]:
    parts = line.rstrip("\r\n").split("\t")
    info: dict[str, Any] = {}
    try:
        info["n_readings"] = int(parts[8]) if len(parts) > 8 else None
        info["total_seconds"] = int(parts[9]) if len(parts) > 9 else None
        info["interval_s"] = int(parts[10]) if len(parts) > 10 else None
        info["wavelength_nm"] = float(parts[15]) if len(parts) > 15 else None
        info["n_columns"] = int(parts[17]) if len(parts) > 17 else 12
        info["n_wells"] = int(parts[18]) if len(parts) > 18 else 96
    except (ValueError, IndexError):
        pass
    return info


def parse_spectramax_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a SpectraMax 190 .txt export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = file
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text = raw.decode("latin-1", errors="replace")
    lines = text.split("\r\n")

    if len(lines) < 3:
        raise ValueError("File too short to be a valid SpectraMax export.")

    plate_info = _parse_plate_header(lines[1])
    n_readings: int = plate_info.get("n_readings") or 0
    wavelength_nm: float | None = plate_info.get("wavelength_nm")
    n_columns: int = plate_info.get("n_columns") or 12
    n_wells: int = plate_info.get("n_wells") or 96
    interval_s: int | None = plate_info.get("interval_s")

    well_ids: list[str] = [
        f"{row}{col}"
        for row in _ROW_LETTERS[: n_wells // n_columns]
        for col in range(1, n_columns + 1)
    ]

    times: list[float] = []
    temps: list[float | None] = []
    series_vals: dict[str, list[float | None]] = {w: [] for w in well_ids}

    data_start = 3
    rows_per_tp = _N_PLATE_ROWS + 1  # 8 data rows + 1 blank

    for tp_idx in range(n_readings):
        base = data_start + tp_idx * rows_per_tp
        if base >= len(lines):
            break

        row_a = lines[base]
        parts_a = row_a.rstrip("\r\n").split("\t")

        time_s = _parse_time(parts_a[0]) if parts_a else None
        if time_s is None:
            break

        times.append(time_s)
        temp_val = _eu_float(parts_a[1]) if len(parts_a) > 1 else None
        temps.append(temp_val)

        # Row A: columns in parts_a[2 : 2 + n_columns]
        a_vals = [
            _eu_float(parts_a[2 + ci]) if 2 + ci < len(parts_a) else None
            for ci in range(n_columns)
        ]
        for ci, v in enumerate(a_vals):
            well = f"A{ci + 1}"
            if well in series_vals:
                series_vals[well].append(v)

        # Rows B-H: each line starts with two leading tabs
        for ri in range(1, _N_PLATE_ROWS):
            row_line = lines[base + ri] if base + ri < len(lines) else ""
            parts = row_line.rstrip("\r\n").split("\t")
            row_letter = _ROW_LETTERS[ri]
            vals = [
                _eu_float(parts[2 + ci]) if 2 + ci < len(parts) else None
                for ci in range(n_columns)
            ]
            for ci, v in enumerate(vals):
                well = f"{row_letter}{ci + 1}"
                if well in series_vals:
                    series_vals[well].append(v)

    if not times:
        raise ValueError("No kinetic data found in SpectraMax export.")

    domain = Domain(name="elapsed time", unit="s", values=times)

    well_series: list[Series] = [
        Series(location=w, values=vals)
        for w, vals in series_vals.items()
        if any(v is not None for v in vals)
    ]

    auxiliary: list[AuxiliarySeries] = []
    if any(t is not None for t in temps):
        auxiliary.append(AuxiliarySeries(name="temperature", unit="C", values=temps))

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format="txt"),
        software=SoftwareMetadata(software_name="SoftMax Pro"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.MOLECULAR_DEVICES,
            model_number="SpectraMax 190",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.KINETIC,
            well_count=n_wells,
        ),
        custom_info={
            "interval_s": interval_s,
            "wavelength_nm": wavelength_nm,
        },
    )

    device_control = DeviceControl(
        measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
        detector_wavelength=(
            Quantity(value=wavelength_nm, unit="nm")
            if wavelength_nm is not None
            else None
        ),
    )

    groups: list[MeasurementGroup] = [
        MeasurementGroup(
            device_control=device_control,
            measure_unit="AU",
            domain=domain,
            series=well_series,
            auxiliary=auxiliary,
            plate_well_count=n_wells,
        )
    ]

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
