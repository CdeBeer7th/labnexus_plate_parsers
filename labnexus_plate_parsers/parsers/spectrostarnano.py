"""

Parser: BMG LABTECH SPECTROstar Nano (MARS) xlsx export -> UnifiedPlateReaderOutput.

Workbook shape this targets (single worksheet):
  MARS exports a kinetic absorbance run as ONE sheet, not a multi-sheet
  workbook. The sheet has two regions stacked vertically:

  - METADATA HEADER BLOCK (top): a run of "label | value" rows -
      Testname | Date | Time | ID1..ID3 | Test run no. | No. of Wells |
      No. of Cycles | Cycle time [s] | Target Temperature [degC] |
      Measurement wavelength [nm] | Instrument | (MARS) Version | ...
      Labels sit in the first column; the value is the first non-empty cell
      to its right (MARS pads with blank cells, so the value is not always in
      column B).

  - DATA TABLE ("List, sorted by wells" export): begins at a header row whose
      first two cells read `Well` and `Content`. One row per well:
          Well | Content | v(cycle 1) | v(cycle 2) | ... | v(cycle N)
      The wells are listed in scan order (A1, B1, C1, ...). A run that was
      exported with "only measured" wells will NOT cover the whole plate, so
      the row set is a subset, never the source of truth for plate geometry.
      The kinetic TIME AXIS is shared by every well (see mapping decisions)
      and is taken, in priority order, from (a) a row whose first cell is
      `Time [s]` aligned under the cycle columns, else (b) numeric cells in
      the `Well`/`Content` header row itself, else (c) synthesised from
      `Cycle time [s]` x cycle index. An optional `Temp. [degC]` row, aligned
      to the same cycle columns, carries the chamber temperature trace.

Mapping decisions:
  - ONE SHARED TIME AXIS, ONE GROUP (the key contrast with the SkanIt parser):
    MARS reports a single kinetic Time column for the whole plate - the cycle
    time - not a per-well timestamp. The SPECTROstar's spectrometer captures
    each well's full spectrum in <1 s, and MARS collapses the intra-cycle scan
    order into that one nominal cycle time. There are therefore NO real
    per-well time offsets to preserve here, so the natural mapping is exactly
    what a MeasurementGroup is built for: ONE group whose single `domain` is
    the shared elapsed-time axis, carrying one Series per well. (The Multiskan
    parser splits into one-group-per-well precisely because SkanIt DOES expose
    a fixed per-well scan offset; that does not apply to this format, and
    emitting N singleton groups here would invent structure the file doesn't
    have.)
  - device_control.detector_wavelength comes from "Measurement wavelength
    [nm]" in the header block; chamber set-point from "Target Temperature".
  - sample_role: inferred from the `Content` column. MARS lets the user tag
    wells (Blank / Standard / Control / Sample / blank-for-empty), so we read
    the leading token of Content and map it to the matching SampleRole member
    when the schema defines one; non-empty-but-unrecognised content defaults
    to SAMPLE, and empty Content to UNKNOWN. (Richer members like BLANK /
    STANDARD / CONTROL are used only if present in the enum - the lookup is
    guarded so the parser still runs against a minimal SampleRole.)
  - PLATE WIDTH/HEIGHT IN VESSELS: unlike SkanIt, MARS has no "Plate layout"
    grid sheet, so geometry is taken from the declared "No. of Wells" header
    field mapped to the standard SBS plate it implies (96 -> 8x12, 384 ->
    16x24, ...). The well IDs actually present are used only as a CROSS-CHECK:
    if an observed row/column extent exceeds the standard plate the well count
    implies (e.g. a stray P-row on a nominal 96), that disagreement is
    surfaced in custom_info rather than silently resolved, since it points at
    a non-standard export. The observed extent is never used to SHRINK the
    plate (an "only measured" export of one column is still 8x12, not 8x1).
  - Temperature (when an aligned `Temp. [degC]` row is present): emitted as a
    dedicated MeasurementGroup (measurement_type TEMPERATURE, series location
    "instrument"). MARS samples it on the SAME cycles as the absorbance, so it
    legitimately shares the absorbance elapsed-time axis - but a different
    measurement_type still warrants its own group rather than being forced
    onto the absorbance group as an auxiliary series.

Scope / not handled here:
  - The legacy "SPECTROstar" (non-Nano) export uses a transposed layout whose
    data block is marked by a two-line `Well`/`Row` + `Well`/`Col` cell pair,
    with wells down the rows and cycles across the columns. That is a distinct
    shape and is intentionally out of scope for this parser; it is detected
    only well enough to raise a clear error.
  - The ASCII/CSV export (semicolon-delimited, often comma-decimal under a
    German locale) mirrors the same row/column layout but is a different code
    path; this parser targets the .xlsx export, as the reference does.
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

# Standard SBS plate geometries: well_count -> (rows, columns). Used to turn
# the MARS "No. of Wells" scalar into a physical plate width/height, since this
# format (unlike SkanIt) ships no explicit plate-layout grid.
_STANDARD_PLATES: dict[int, tuple[int, int]] = {
    6: (2, 3),
    12: (3, 4),
    24: (4, 6),
    48: (6, 8),
    96: (8, 12),
    384: (16, 24),
    1536: (32, 48),
}

# Leading Content token -> SampleRole member NAME (resolved against the enum
# at runtime so the parser still works if the schema only defines a subset).
_ROLE_TOKENS: dict[str, str] = {
    "blank": "BLANK",
    "standard": "STANDARD",
    "std": "STANDARD",
    "control": "CONTROL",
    "ctrl": "CONTROL",
    "sample": "SAMPLE",
}

_WELL_RE = re.compile(r"^([A-Pa-p])\s*0*([0-9]{1,2})$")
_TIME_LABEL_RE = re.compile(r"^\s*time\b", re.IGNORECASE)
_TEMP_LABEL_RE = re.compile(r"^\s*temp", re.IGNORECASE)

EXCEL_EPOCH = dt.datetime(1899, 12, 30)  # Excel day-0 (accounts for 1900 leap bug)


def _excel_serial_to_dt(serial: float | dt.datetime) -> dt.datetime:
    if isinstance(serial, dt.datetime):
        return serial
    return EXCEL_EPOCH + dt.timedelta(days=float(serial))


def _norm_well(label: Any) -> str | None:
    """'A 2' / 'A02' / 'a2' -> 'A2'. Returns None if `label` is not a well id."""
    if label is None:
        return None
    m = _WELL_RE.match(str(label).strip())
    if not m:
        return None
    return f"{m.group(1).upper()}{int(m.group(2))}"


def _to_float(value: Any) -> float | None:
    """Locale-tolerant numeric coercion.

    MARS under a German Windows locale writes the decimal mark as a comma
    ('0,234') and may group thousands with a dot ('1.234,56'); the OVRFLW /
    overflow sentinels mark saturated reads. All of those become a clean float
    or None here.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if s == "" or s.upper() in {"OVRFLW", "OVER", "OVERFLOW", "NAN", "-"}:
        return None
    s = s.replace(" ", "")
    if "," in s and "." in s:  # '1.234,56' -> dot=thousands, comma=decimal
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:  # '0,234' -> comma is the decimal mark
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _row_values(ws: Worksheet, row_idx: int, max_col: int) -> list[Any]:
    return [ws.cell(row_idx, c).value for c in range(1, max_col + 1)]


def _find_data_header(ws: Worksheet) -> tuple[int, int]:
    """Locate the `Well | Content` table header.

    Returns (header_row_index, first_cycle_col) where first_cycle_col is the
    1-based column index of the first kinetic value column (i.e. just right of
    `Content`). Raises on the legacy transposed layout or if no table is found.
    """
    for row in ws.iter_rows():
        c0 = str(row[0].value).strip() if row[0].value is not None else ""
        c1 = str(row[1].value).strip() if len(row) > 1 and row[1].value else ""
        if c0 == "Well" and c1 == "Content":
            return row[0].row, 3
        # legacy non-Nano export: two-line "Well\nRow" / "Well\nCol" markers
        if c0.replace("\n", " ").startswith("Well Row") or c0 == "Well\nRow":
            raise ValueError(
                "this looks like the legacy transposed 'SPECTROstar' export "
                "(Well Row / Well Col layout); this parser targets the "
                "'SPECTROstar Nano' List export (Well / Content layout)"
            )
    raise ValueError("no 'Well | Content' data header found in worksheet")


def _read_metadata(ws: Worksheet, header_row: int) -> dict[str, Any]:
    """Read the 'label | value' header block above the data table into a dict.

    The value is the first non-empty cell to the right of the label, since MARS
    pads rows with blanks and does not always put the value in column B. Section
    separators (label-only rows) and blank rows are skipped.
    """
    out: dict[str, Any] = {}
    max_col = ws.max_column
    for r in range(1, header_row):
        key = ws.cell(r, 1).value
        if key is None or str(key).strip() == "":
            continue
        value = next(
            (
                ws.cell(r, c).value
                for c in range(2, max_col + 1)
                if ws.cell(r, c).value not in (None, "")
            ),
            None,
        )
        if value is None:
            continue
        out[str(key).strip().rstrip(":")] = value
    return out


def _n_cycles_from_rows(
    ws: Worksheet, header_row: int, first_cycle_col: int
) -> tuple[int, int]:
    """Infer how many kinetic value columns the table has and where the well
    rows end. Returns (n_cycles, last_well_row). The width is the max trailing
    run of cells across all well rows (robust to the header/Time/Temp rows that
    are NOT well rows).
    """
    max_col = ws.max_column
    n_cycles = 0
    last_well_row = header_row
    r = header_row + 1
    while r <= ws.max_row:
        well = _norm_well(ws.cell(r, 1).value)
        if well is not None:
            last_well_row = r
            width = 0
            for c in range(first_cycle_col, max_col + 1):
                if ws.cell(r, c).value not in (None, ""):
                    width = c - first_cycle_col + 1
            n_cycles = max(n_cycles, width)
        r += 1
    return n_cycles, last_well_row


def _find_aligned_row(
    ws: Worksheet,
    header_row: int,
    last_row: int,
    label_re: re.Pattern,
    first_cycle_col: int,
    n_cycles: int,
) -> list[Any] | None:
    """Find a labelled axis/aux row (e.g. 'Time [s]', 'Temp. [degC]') anywhere
    between the header and the last well row, and return its cycle-aligned cells.
    """
    for r in range(header_row, last_row + 1):
        label = ws.cell(r, 1).value
        if label is not None and label_re.match(str(label)):
            return [ws.cell(r, first_cycle_col + i).value for i in range(n_cycles)]
    return None


def _resolve_time_axis(
    ws: Worksheet,
    header_row: int,
    last_row: int,
    first_cycle_col: int,
    n_cycles: int,
    meta: dict[str, Any],
) -> list[float]:
    """Build the shared elapsed-time axis (seconds), in priority order:
    (a) an explicit 'Time [s]' row, (b) numeric cells in the Well/Content
    header row, (c) synthesis from 'Cycle time [s]' x index.
    """
    # (a) explicit Time row
    time_row = _find_aligned_row(
        ws, header_row + 1, last_row, _TIME_LABEL_RE, first_cycle_col, n_cycles
    )
    if time_row and any(_to_float(v) is not None for v in time_row):
        return [(_to_float(v) or 0.0) for v in time_row]

    # (b) numeric header cells under the cycle columns
    header_cells = [
        ws.cell(header_row, first_cycle_col + i).value for i in range(n_cycles)
    ]
    if header_cells and all(_to_float(v) is not None for v in header_cells):
        return [_to_float(v) or 0.0 for v in header_cells]

    # (c) synthesise from the cycle interval
    interval = _to_float(meta.get("Cycle time [s]")) or _to_float(
        meta.get("Measurement interval time [s]")
    )
    if interval is None:
        interval = 1.0
    return [interval * i for i in range(n_cycles)]


def _read_well_series(
    ws: Worksheet,
    header_row: int,
    last_row: int,
    first_cycle_col: int,
    n_cycles: int,
) -> list[tuple[str, Any, list[float | None]]]:
    """Return [(well_id, content, [values...]), ...] for every well row, values
    in cycle (domain) order and locale-coerced.
    """
    out: list[tuple[str, Any, list[float | None]]] = []
    for r in range(header_row + 1, last_row + 1):
        well = _norm_well(ws.cell(r, 1).value)
        if well is None:
            continue
        content = ws.cell(r, 2).value
        values = [
            _to_float(ws.cell(r, first_cycle_col + i).value) for i in range(n_cycles)
        ]
        out.append((well, content, values))
    return out


def _content_to_role(content: Any) -> SampleRole:
    text = "" if content is None else str(content).strip()
    if not text:
        return SampleRole.UNKNOWN
    token = re.split(r"[\s_\-0-9]+", text.lower(), maxsplit=1)[0]
    member = _ROLE_TOKENS.get(token)
    if member and hasattr(SampleRole, member):
        return getattr(SampleRole, member)
    return SampleRole.SAMPLE


def _infer_geometry(
    well_count: int | None, wells_present: list[str]
) -> tuple[int | None, int | None, dict[str, Any] | None]:
    """Return (rows, columns, mismatch_info). Geometry is driven by the declared
    well_count (mapped to a standard plate); the observed well extent only
    cross-checks it.
    """
    observed_rows = observed_cols = 0
    for w in wells_present:
        m = _WELL_RE.match(w)
        if m:
            observed_rows = max(observed_rows, ord(m.group(1).upper()) - ord("A") + 1)
            observed_cols = max(observed_cols, int(m.group(2)))

    if well_count in _STANDARD_PLATES:
        rows, cols = _STANDARD_PLATES[well_count]
    else:
        # no standard match: fall back to the observed extent so we still
        # report *something*, and let the mismatch surface below.
        rows, cols = (observed_rows or None), (observed_cols or None)

    mismatch = None
    if rows and cols and (observed_rows > rows or observed_cols > cols):
        mismatch = {
            "declared_well_count": well_count,
            "implied_plate": f"{rows}x{cols}",
            "observed_extent": f"{observed_rows}x{observed_cols}",
        }
    return rows, cols, mismatch


def _parse_measurement_time(meta: dict[str, Any]) -> dt.datetime | None:
    """Combine the MARS 'Date' and 'Time' header fields into one datetime,
    tolerating Excel datetimes, plain strings and a missing time.
    """
    date_val = meta.get("Date")
    time_val = meta.get("Time")

    date_part: dt.date | None = None
    if isinstance(date_val, dt.datetime):
        date_part = date_val.date()
    elif isinstance(date_val, dt.date):
        date_part = date_val
    elif isinstance(date_val, (int, float)):
        date_part = _excel_serial_to_dt(date_val).date()
    elif isinstance(date_val, str):
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d"):
            try:
                date_part = dt.datetime.strptime(date_val.strip(), fmt).date()
                break
            except ValueError:
                continue

    time_part: dt.time | None = None
    if isinstance(time_val, dt.datetime):
        time_part = time_val.time()
    elif isinstance(time_val, dt.time):
        time_part = time_val
    elif isinstance(time_val, (int, float)):
        time_part = _excel_serial_to_dt(time_val).time()
    elif isinstance(time_val, str):
        for fmt in ("%H:%M:%S", "%I:%M:%S %p", "%H:%M", "%I:%M %p"):
            try:
                time_part = dt.datetime.strptime(time_val.strip(), fmt).time()
                break
            except ValueError:
                continue

    if date_part and time_part:
        return dt.datetime.combine(date_part, time_part)
    if date_part:
        return dt.datetime.combine(date_part, dt.time())
    if isinstance(date_val, dt.datetime):
        return date_val
    return None


def parse_spectrostar_file(path, file_name) -> UnifiedPlateReaderOutput:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active  # MARS exports a single sheet

    header_row, first_cycle_col = _find_data_header(ws)
    meta = _read_metadata(ws, header_row)
    n_cycles, last_well_row = _n_cycles_from_rows(ws, header_row, first_cycle_col)
    if n_cycles == 0:
        raise ValueError("no kinetic value columns found below the data header")

    # axis/aux rows (Time, Temp.) may sit above OR below the well rows, so they
    # are searched across the whole table region; only the well-series read is
    # bounded by last_well_row.
    table_end = ws.max_row
    time_axis = _resolve_time_axis(
        ws, header_row, table_end, first_cycle_col, n_cycles, meta
    )
    well_rows = _read_well_series(
        ws, header_row, last_well_row, first_cycle_col, n_cycles
    )
    temp_row = _find_aligned_row(
        ws, header_row, table_end, _TEMP_LABEL_RE, first_cycle_col, n_cycles
    )

    # ---- metadata -------------------------------------------------------
    measurement_time = _parse_measurement_time(meta)

    wavelength_nm = _to_float(
        meta.get("Measurement wavelength [nm]") or meta.get("Wavelength [nm]")
    )
    set_temp = _to_float(
        meta.get("Target Temperature [degC]")
        or meta.get("Target Temperature [\u00b0C]")
        or meta.get("Set temperature")
    )

    declared_well_count = None
    for key in ("No. of Wells", "Number of Wells", "No. of wells"):
        if key in meta:
            declared_well_count = int(_to_float(meta[key]) or 0) or None
            break

    wells_present = [w for w, _c, _v in well_rows]
    rows, cols, geom_mismatch = _infer_geometry(declared_well_count, wells_present)
    well_count = declared_well_count or (rows * cols if rows and cols else None)

    n_cycles_declared = None
    for key in ("No. of Cycles", "Number of Cycles", "No. of cycles"):
        if key in meta:
            n_cycles_declared = int(_to_float(meta[key]) or 0) or None
            break
    cycle_mismatch = n_cycles_declared is not None and n_cycles_declared != n_cycles

    is_kinetic = (n_cycles_declared or n_cycles) > 1

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=str(file_name).rsplit("/", maxsplit=1)[-1],
            raw_file_format="xlsx",
        ),
        software=SoftwareMetadata(
            software_name="MARS",
            software_version=(
                str(meta.get("MARS Version") or meta.get("Version"))
                if (meta.get("MARS Version") or meta.get("Version"))
                else None
            ),
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.BMG_LABTECH,
            model_number=str(meta.get("Instrument") or "SPECTROstar Nano"),
            equipment_serial_number=(
                str(meta.get("Instrument serial number") or meta.get("Serial number"))
                if (meta.get("Instrument serial number") or meta.get("Serial number"))
                else None
            ),
            firmware_version=(
                str(meta.get("Firmware version"))
                if meta.get("Firmware version")
                else None
            ),
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.KINETIC if is_kinetic else None,
            protocol_name=str(meta.get("Testname")) if meta.get("Testname") else None,
            measurement_time=measurement_time,
            container_type=(f"{well_count} well plate" if well_count else None),
            well_count=well_count,
            plate_layout_rows=rows or None,
            plate_layout_columns=cols or None,
        ),
        custom_info={
            "test_id": meta.get("Test ID"),
            "test_run_no": meta.get("Test run no.") or meta.get("Test run number"),
            "id1": meta.get("ID1"),
            "id2": meta.get("ID2"),
            "id3": meta.get("ID3"),
            "cycle_time_s": _to_float(meta.get("Cycle time [s]")),
            "no_of_cycles_declared": n_cycles_declared,
            # surfaced, not silently resolved (see module docstring):
            "well_count_mismatch_declared_vs_observed": geom_mismatch,
            "cycle_count_mismatch_header_vs_rows": (
                {"declared": n_cycles_declared, "rows_have": n_cycles}
                if cycle_mismatch
                else None
            ),
        },
    )

    # ---- absorbance group ----------------------------------------------
    device_control = DeviceControl(
        measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
        detector_wavelength=(
            Quantity(value=wavelength_nm, unit="nm")
            if wavelength_nm is not None
            else None
        ),
        compartment_temperature=(
            Quantity(value=set_temp, unit="C") if set_temp is not None else None
        ),
    )

    # ONE group, ONE shared time domain, one Series per well (see docstring:
    # this format has no real per-well time offsets to preserve).
    domain = Domain(name="elapsed time", unit="s", values=time_axis)
    series = [
        Series(location=well, values=values, sample_role=_content_to_role(content))
        for well, content, values in well_rows
    ]
    groups: list[MeasurementGroup] = [
        MeasurementGroup(
            device_control=device_control,
            measure_unit="AU",
            domain=domain,
            series=series,
            plate_well_count=well_count,
            measurement_time=measurement_time,
        )
    ]

    # ---- temperature group (optional, shares the absorbance time axis) ---
    if temp_row is not None:
        temp_values = [_to_float(v) for v in temp_row]
        if any(v is not None for v in temp_values):
            groups.append(
                MeasurementGroup(
                    device_control=DeviceControl(
                        measurement_type=MeasurementType.TEMPERATURE
                    ),
                    measure_unit="C",
                    domain=Domain(name="elapsed time", unit="s", values=time_axis),
                    series=[Series(location="instrument", values=temp_values)],
                    measurement_time=measurement_time,
                )
            )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
