r"""Thermo Fisher Multiskan Spectrum 1500 txt export -> UnifiedPlateReaderOutput.

File format (tab-separated, CRLF line endings):

  Line 1:   "Results of Photometric1"
  Line 2:   blank
  Line 3:   "\tPlate:1 - Wavelength:NNN"
  Line 4:   blank
  Per iteration (repeats for each wavelength block):
    "\tIteration: N"
    6 data rows: "\t<val1>\t<val2>\t...\t<val10>\t\t\r\n"
    2 tab-only rows (blank separators)
    1 empty line

  Multiple wavelength blocks follow the same pattern, separated by a new
  "\tPlate:... - Wavelength:NNN" header.

  Plate layout: 6 rows (A-F) x 10 columns (1-10) = 60 wells.

  No timestamp information is present in the file; the domain is the
  1-based iteration index (dimensionless, unit "iteration").
"""

from __future__ import annotations

import re
from typing import Any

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

_PLATE_WL_RE = re.compile(r"Plate:\d+\s*-\s*Wavelength:(\d+)", re.IGNORECASE)
_ITER_RE = re.compile(r"Iteration:\s*(\d+)", re.IGNORECASE)
_ROW_LETTERS = list("ABCDEF")
_N_COLS = 10


def _parse_data_row(raw: str) -> list[float | None]:
    r"""Parse one data line of the form '\t<v1>\t<v2>\t...\t<v10>\t\t'.

    Returns a list of N_COLS float-or-None values.
    """
    parts = raw.rstrip("\r\n").split("\t")
    vals: list[float | None] = []
    # Parts[0] is always '' (leading tab indent); parts[1..10] are values.
    for p in parts[1 : 1 + _N_COLS]:
        stripped = p.strip()
        if not stripped:
            vals.append(None)
        else:
            try:
                vals.append(float(stripped))
            except ValueError:
                vals.append(None)
    # Pad to N_COLS if the row ended early
    while len(vals) < _N_COLS:
        vals.append(None)
    return vals


def _parse_block(lines: list[str]) -> tuple[int, dict[str, list[float | None]]]:
    """Parse one wavelength block (everything after the "Plate:..." header line).

    Returns (wavelength_nm, {well_id: [val_per_iteration, ...]}).
    """
    wl_nm = 0
    well_vals: dict[str, list[float | None]] = {}

    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\r\n")

        wl_match = _PLATE_WL_RE.search(line)
        if wl_match:
            wl_nm = int(wl_match.group(1))
            i += 1
            continue

        iter_match = _ITER_RE.search(line)
        if iter_match:
            i += 1
            # Consume 6 data rows
            for row_idx in range(6):
                if i >= len(lines):
                    break
                row_letter = _ROW_LETTERS[row_idx]
                vals = _parse_data_row(lines[i])
                for col_idx, v in enumerate(vals):
                    well_id = f"{row_letter}{col_idx + 1}"
                    well_vals.setdefault(well_id, []).append(v)
                i += 1
            continue

        i += 1

    return wl_nm, well_vals


def parse_multiskan_spectrum_file(
    file: Any, file_name: str
) -> UnifiedPlateReaderOutput:
    """Parse a Multiskan Spectrum 1500 .txt export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = file
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines(keepends=True)

    groups: list[MeasurementGroup] = []

    # Split into per-wavelength blocks on "Plate:... - Wavelength:NNN" lines
    block_starts: list[int] = []
    for i, line in enumerate(lines):
        if _PLATE_WL_RE.search(line):
            block_starts.append(i)

    if not block_starts:
        raise ValueError(
            "No 'Plate:... - Wavelength:NNN' header found in Multiskan Spectrum export."
        )

    block_starts.append(len(lines))  # sentinel

    for bi in range(len(block_starts) - 1):
        block_lines = lines[block_starts[bi] : block_starts[bi + 1]]
        wl_nm, well_vals = _parse_block(block_lines)

        if not well_vals:
            continue

        n_iterations = max(len(v) for v in well_vals.values())
        domain_values = [float(k + 1) for k in range(n_iterations)]

        series: list[Series] = [
            Series(location=w, values=vals)
            for w, vals in sorted(well_vals.items())
            if any(v is not None for v in vals)
        ]
        if not series:
            continue

        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                    detector_wavelength=(
                        Quantity(value=float(wl_nm), unit="nm") if wl_nm else None
                    ),
                ),
                measure_unit="AU",
                domain=Domain(name="iteration", unit="iteration", values=domain_values),
                series=series,
                plate_well_count=60,
            )
        )

    if not groups:
        raise ValueError("No measurement data found in Multiskan Spectrum export.")

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format="txt"),
        software=SoftwareMetadata(software_name="Multiskan Spectrum"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number="Multiskan Spectrum 1500",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.KINETIC,
        ),
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
