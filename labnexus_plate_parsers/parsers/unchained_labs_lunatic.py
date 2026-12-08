r"""Parser: Unchained Labs Lunatic / Stunner "Lunatic and Stunner Analysis" export.

Converts .csv or .xlsx exports from Lunatic (UV/Vis microfluidic absorbance plate
reader, up to 96 samples) and Stunner (absorbance + dynamic-light-scattering /
DLS reader) to UnifiedPlateReaderOutput. Both instruments share one export
engine and an (almost) identical tabular layout, so one module covers both;
`metadata.device.model_number` is set from the file's own "Plate type" column
("Lunatic Plate" -> "Lunatic", "Stunner Plate" -> "Stunner") rather than guessed
from the application name.

File layout (both extensions share this shape):

  Optional metadata preamble (0 or more rows), each row either
    - a "<key>,<value>" pair in columns 0/1 (e.g. "Date,01/08/2024 10:15:59"), or
    - a continuation row with column 0 empty and column 1 holding more text for
      the previous key (used for multi-line "Blanks" and the plate-description
      line that follows "Nr of Plates").
  Some vendor xlsx/csv files start this block with a bare "Report" line and an
  "Info" section header line; both are harmless stray keys with no value and
  are kept verbatim in metadata.custom_info rather than special-cased away.

  Column-header row: located by searching (not assuming it is row 0) for the
  first row containing a cell that case-insensitively equals "Plate ID" -
  Stunner "B/S/F/R" exports put a few extra columns (Source Plate ID, Source
  Position, Row, Column, B/S/F/R) *before* Plate ID, so header detection must
  scan by content, not assume column A.

  Data rows: one row per well (or, for a "spectrum" export, one row per well
  with one column per wavelength), until the first fully-blank row or EOF.
  Column names may be single-line ("A260/A280") or embed a literal newline
  from a merged/wrapped Excel header ("Concentration\n(ng/ul)"); both are
  normalised to a single space before matching.

  Some exports carry no metadata preamble at all: the file's very first row
  is already the column-header row, and per-row "Application"/"Date"/"Time"/
  "Instrument ID" columns take the place of the (absent) header block.

Wavelength ("A<nnn>") column family
  Any header cell matching (case-insensitive) ``^A(\d{3})(?:\s?\((\d+)?mm\))?$``
  is a raw absorbance reading at that wavelength, optionally tagged with a
  pathlength in mm, e.g. "A260", "A280 (10mm)". Two distinct sub-families
  appear in this corpus:
    - Parenthesised columns (e.g. "A230 (10mm)" ... "A350 (10mm)") appear in
      runs of many adjacent wavelengths -> a SPECTRUM read; they become one
      MeasurementGroup per well-shared context with domain=wavelength (nm).
    - A single bare column with no parenthetical (e.g. "A260") -> an ENDPOINT
      read at that one wavelength; each distinct bare wavelength becomes its
      own MeasurementGroup. When a bare column shares its wavelength number
      with a spectrum already captured (observed in `spectrum_measurement.csv`,
      where bare "A260" duplicates - at coarser rounding - "A260 (10mm)" from
      the same row, confirmed by hand: 0.583 (10mm) rounds to the bare 0.58),
      it is redundant with the spectrum point and is recorded in
      `metadata.custom_info["wells"][<well>]` instead of a second measurement.

Per-well derived values (Concentration, A260/A230, A260/A280, and the large
Stunner DLS panel: Z-Avg diameter, PdI, kD, B22, peak tables, ...) are never
modelled as measurement wells - they are read directly off the row, by their
literal (whitespace-normalised) column header, into
`metadata.custom_info["wells"][<well>]`, verbatim, without trying to interpret
which analyte/wavelength a generic column name belongs to. This sidesteps
guessing at vendor-internal naming conventions for anything we do not have
ground truth for.

Deliberate exclusion - unqualified nucleic-acid concentration column:
  A minority of exports name the derived concentration column with an
  explicit wavelength prefix ("A260 Concentration (ng/ul)"); most name it
  generically ("Concentration (ng/ul)"). Both are accepted UNLESS all three
  hold at once: (a) the file has no metadata preamble (the header row is row
  0), (b) it exposes a wavelength-260 raw column together with a
  "Background (A260)" column, and (c) its concentration column is the bare,
  unqualified name. That exact combination is not attested by any file in
  this corpus that has a ground-truth ASM sibling to check against (see
  `raw_data/unchained_labs_lunatic_stunner/exclude/`), and every other
  combination we DO have ground truth for resolves unambiguously (see
  `unchained_labs_lunatic_format_notes.md` for the worked comparison across
  all corpus files), so this one is refused with a clear `ValueError` rather
  than guessed at.

Sample role, plate/application identifiers:
  location = "Plate Position"/"Plate\nPosition" (well address, e.g. "A1").
  sample_identifier = "Sample name" (Lunatic) / "Sample name" (Stunner).
  well_plate_identifier = "Plate ID".
  group_identifier = "Sample group".
  analytical_method_identifier = per-row "Application", or the metadata
  preamble's "Application" when the file has no per-row column.
  A "B/S/F/R" column (Stunner "dual" applications), when present, is a
  sample-role flag: B -> blank, S -> sample, R -> control (reference), any
  other single-letter code is left as sample_role=unknown since we have no
  vendor documentation for that alphabet beyond these three letters.

Units: absorbance values carry no unit string in the file itself, so per
house convention we report "AU" (not "mAU", which is what the allotropy ASM
ground truth in this corpus labels the same column) - the AU scale is
corroborated by the standard nucleic-acid conversion factor: in
2024-07-12_CW288_Plate1.xlsx, well A1 has A260=5.83 and Concentration=291.5
ng/uL in the same row (with its own "Concentration factor" column stating
50), i.e. concentration = A260(AU) * 50, the textbook dsDNA Beer-Lambert
factor - inconsistent with a milli-absorbance-unit scale.

Specification sources actually consulted this session:
  - `reference_implementations/unchained_labs_lunatic_stunner/constants.py`
    (Benchling `allotropy` project, MIT-licensed, bundled with this corpus for
    format documentation) - read directly; source of the wavelength-column
    regex, the per-application calculated-data column-name lookup table, and
    the "Lunatic and Stunner Analysis" software name used below.
  - A `web_search` this session for Lunatic/Stunner export documentation
    surfaced a Benchling "Unchained Labs, Lunatic & Stunner Configuration
    Guide" (https://help.benchling.com/hc/en-us/articles/23653543113229) by
    title/URL only - its page content was never fetched, so no specific claim
    in this docstring is attributed to it; it is named here only as a lead
    for a future reader, not as a source of any fact below.
Everything else in this docstring (the metadata-preamble grammar, the header-
row search rule, the wavelength-column families, the exclusion heuristic) is
reverse-engineered directly from the corpus files themselves, cross-checked
against their sibling ASM ground-truth `.json` files where present.
"""

from __future__ import annotations

import csv
import io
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
    SampleRole,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_WAVELENGTH_RE = re.compile(r"(?i)^A(\d{3})(?:\s?\((\d+)?\s*mm\))?$")
_SOFTWARE_NAME = "Lunatic and Stunner Analysis"


def _norm(cell: Any) -> str:
    """Normalise a header/value cell: strip, collapse embedded newlines to a space."""
    if cell is None:
        return ""
    text = str(cell).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return " ".join(text.split())


def _cell_str(cell: Any) -> str | None:
    if cell is None:
        return None
    text = _norm(cell)
    return text if text else None


def _to_float(s: Any) -> float | None:
    if s is None:
        return None
    text = str(s).strip()
    if not text or text.upper() in {"N/A", "NA", "NAN"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _read_grid(raw: bytes, file_name: str) -> list[list[Any]]:
    """Decode raw bytes into a list-of-rows grid for either .csv or .xlsx."""
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if ext in ("xlsx", "xls"):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        ws = wb[wb.sheetnames[0]]
        return [list(row) for row in ws.iter_rows(values_only=True)]
    if ext in ("csv", "txt"):
        text = raw.decode("utf-8-sig", errors="replace")
        return [row for row in csv.reader(io.StringIO(text))]
    raise ValueError(f"Unsupported Lunatic/Stunner file extension: {ext or '(none)'}")


def _find_header_row(grid: list[list[Any]]) -> int:
    for i, row in enumerate(grid):
        for cell in row:
            if _norm(cell).lower() == "plate id":
                return i
    raise ValueError(
        "Could not locate the 'Plate ID' column-header row in this Lunatic/"
        "Stunner export; this file does not match the expected layout."
    )


def _parse_metadata_block(grid: list[list[Any]], header_row: int) -> dict[str, str]:
    """Key/value pairs from the rows above the header row (columns 0 and 1)."""
    meta: dict[str, str] = {}
    last_key: str | None = None
    for row in grid[:header_row]:
        key = _cell_str(row[0]) if len(row) > 0 else None
        value = _cell_str(row[1]) if len(row) > 1 else None
        if key:
            last_key = key
            if value:
                meta[key] = value
            else:
                meta.setdefault(key, "")
        elif value and last_key:
            meta[last_key] = (meta.get(last_key, "") + " " + value).strip()
    return meta


def _column_index_map(header: list[Any]) -> dict[str, int]:
    idx: dict[str, int] = {}
    for i, cell in enumerate(header):
        name = _norm(cell)
        if name and name.lower() not in idx:
            idx[name.lower()] = i
    return idx


def parse_lunatic_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:  # noqa: C901, PLR0912, PLR0915
    """Parse an Unchained Labs Lunatic/Stunner .csv or .xlsx export."""
    raw = file.read() if hasattr(file, "read") else bytes(file)

    grid = _read_grid(raw, file_name)
    header_row_idx = _find_header_row(grid)
    metadata_rows = grid[:header_row_idx]
    has_preamble = header_row_idx > 0
    header = grid[header_row_idx]
    col_idx = _column_index_map(header)
    preamble_meta = _parse_metadata_block(grid, header_row_idx)

    data_rows: list[list[Any]] = []
    for row in grid[header_row_idx + 1 :]:
        if not row or all(_cell_str(c) is None for c in row):
            break
        data_rows.append(row)
    if not data_rows:
        raise ValueError("No data rows found below the Lunatic/Stunner header row.")

    def get(row: list[Any], name: str) -> Any:
        i = col_idx.get(name.lower())
        if i is None or i >= len(row):
            return None
        return row[i]

    def get_str(row: list[Any], name: str) -> str | None:
        return _cell_str(get(row, name))

    # -- locate wavelength columns -------------------------------------------------
    spectrum_cols: list[tuple[str, float, float | None]] = []  # (name, wl, pathlen_mm)
    bare_cols: list[tuple[str, float]] = []  # (name, wl)
    for cell in header:
        name = _norm(cell)
        m = _WAVELENGTH_RE.match(name)
        if not m:
            continue
        wl = float(m.group(1))
        pathlen = float(m.group(2)) if m.group(2) else None
        if "(" in name:
            spectrum_cols.append((name, wl, pathlen))
        else:
            bare_cols.append((name, wl))
    if not spectrum_cols and not bare_cols:
        raise ValueError(
            "No absorbance wavelength column (e.g. 'A260', 'A280 (10mm)') found "
            "in this Lunatic/Stunner export."
        )

    background_260_present = any(
        _norm(c).lower() == "background (a260)" for c in header
    )
    concentration_col = next(
        (
            c
            for c in header
            if "concentration" in _norm(c).lower()
            and "concentration factor" not in _norm(c).lower()
        ),
        None,
    )
    if (
        not has_preamble
        and background_260_present
        and any(wl == 260 for _, wl in bare_cols)
        and concentration_col is not None
        and not _norm(concentration_col).lower().startswith("a260")
    ):
        raise ValueError(
            "Unsupported Lunatic export variant: this file has no metadata "
            "preamble and combines a 'Background (A260)' column with an "
            "unqualified 'Concentration' column (not 'A260 Concentration'). "
            "That specific combination is not attested by any ground-truth "
            "file in our corpus, so we decline to guess whether the "
            "concentration figure is A260-attributable rather than mis-attach "
            "it. See unchained_labs_lunatic_format_notes.md."
        )

    plate_type = None
    for row in data_rows:
        plate_type = get_str(row, "plate type") or plate_type
        if plate_type:
            break
    model_number = None
    if plate_type:
        if "lunatic" in plate_type.lower():
            model_number = "Lunatic"
        elif "stunner" in plate_type.lower():
            model_number = "Stunner"

    software_version = preamble_meta.get("Software version")
    firmware_version = preamble_meta.get("Client version") or get_str(
        data_rows[0], "instrument id"
    )
    device_identifier = preamble_meta.get("Instrument") or get_str(
        data_rows[0], "instrument id"
    )
    analyst = preamble_meta.get("Test performed by")
    experiment_identifier = preamble_meta.get("Experiment name")
    measurement_time = preamble_meta.get("Date")
    if get_str(data_rows[0], "date") and get_str(data_rows[0], "time"):
        measurement_time = f"{get_str(data_rows[0], 'date')} {get_str(data_rows[0], 'time')}"

    role_map = {"b": SampleRole.BLANK, "s": SampleRole.SAMPLE, "r": SampleRole.CONTROL}

    # -- collect known/consumed columns so the rest fall through to custom_info ----
    consumed = {
        "plate id",
        "plate position",
        "sample name",
        "sample group",
        "application",
        "date",
        "time",
        "instrument id",
        "plate type",
        "b/s/f/r",
    }
    consumed |= {name.lower() for name, _, _ in spectrum_cols}
    consumed |= {name.lower() for name, _ in bare_cols}

    def well_custom_info(row: list[Any]) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        for cell in header:
            name = _norm(cell)
            if not name or name.lower() in consumed:
                continue
            val = get_str(row, name)
            if val is not None:
                extra[name] = _to_float(val) if _to_float(val) is not None else val
        return extra

    groups: list[MeasurementGroup] = []
    custom_wells: dict[str, dict[str, Any]] = {}

    locations: list[str] = []
    for row in data_rows:
        loc = get_str(row, "plate position") or get_str(row, "plate\nposition")
        locations.append(loc or "")
        custom_wells[loc or ""] = well_custom_info(row)

    def sample_role_for(row: list[Any]) -> SampleRole | None:
        flag = get_str(row, "b/s/f/r")
        if flag:
            return role_map.get(flag.strip().lower())
        return None

    # -- spectrum group ---------------------------------------------------------
    if spectrum_cols:
        spectrum_cols_sorted = sorted(spectrum_cols, key=lambda t: t[1])
        wl_values = [wl for _, wl, _ in spectrum_cols_sorted]
        domain = Domain(name="wavelength", unit="nm", values=wl_values)
        pathlens = {p for _, _, p in spectrum_cols_sorted if p is not None}
        pathlength = pathlens.pop() if len(pathlens) == 1 else None

        series: list[Series] = []
        for row, loc in zip(data_rows, locations, strict=True):
            vals = [_to_float(get(row, name)) for name, _, _ in spectrum_cols_sorted]
            if all(v is None for v in vals):
                continue
            series.append(
                Series(
                    location=loc,
                    values=vals,
                    sample_identifier=get_str(row, "sample name"),
                    sample_role=sample_role_for(row),
                    group_identifier=get_str(row, "sample group"),
                )
            )
        if series:
            groups.append(
                MeasurementGroup(
                    device_control=DeviceControl(
                        measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                        pathlength=(
                            None
                            if pathlength is None
                            else Quantity(value=pathlength, unit="mm")
                        ),
                    ),
                    measure_unit="AU",
                    domain=domain,
                    series=series,
                )
            )

    # -- endpoint groups, one per bare wavelength not already in the spectrum ---
    spectrum_wls = {wl for _, wl, _ in spectrum_cols}
    for name, wl in bare_cols:
        if wl in spectrum_wls:
            # redundant with the spectrum read; keep the raw value in custom_info.
            for row, loc in zip(data_rows, locations, strict=True):
                v = get_str(row, name)
                if v is not None:
                    custom_wells.setdefault(loc, {})[name] = _to_float(v) or v
            continue
        series = []
        for row, loc in zip(data_rows, locations, strict=True):
            v = _to_float(get(row, name))
            if v is None:
                continue
            series.append(
                Series(
                    location=loc,
                    value=v,
                    sample_identifier=get_str(row, "sample name"),
                    sample_role=sample_role_for(row),
                    group_identifier=get_str(row, "sample group"),
                )
            )
        if series:
            groups.append(
                MeasurementGroup(
                    device_control=DeviceControl(
                        measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                        detector_wavelength=Quantity(value=wl, unit="nm"),
                    ),
                    measure_unit="AU",
                    series=series,
                )
            )

    if not groups:
        raise ValueError(
            "No usable absorbance readings found in this Lunatic/Stunner export "
            "(all wavelength columns were empty)."
        )

    experiment_type = ExperimentType.SPECTRUM if spectrum_cols else ExperimentType.ENDPOINT

    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format=ext),
        software=SoftwareMetadata(
            software_name=_SOFTWARE_NAME, software_version=software_version
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.UNCHAINED_LABS,
            model_number=model_number,
            device_identifier=device_identifier,
            firmware_version=firmware_version,
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=experiment_identifier,
            experiment_type=experiment_type,
            analyst=analyst,
            measurement_time=_parse_datetime(measurement_time),
        ),
        custom_info={
            "preamble": preamble_meta,
            "wells": {k: v for k, v in custom_wells.items() if v},
            "plate_type": plate_type,
        },
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def _parse_datetime(text: str | None):  # -> datetime | None
    if not text:
        return None
    from datetime import datetime

    fmts = [
        "%d/%m/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%d/%m/%Y %H:%M:%S %p",
    ]
    for fmt in fmts:
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    return None
