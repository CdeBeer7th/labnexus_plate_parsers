r"""Parser: Meso Scale Discovery (MSD) Discovery Workbench luminescence export
(.csv or .xlsx) -> UnifiedPlateReaderOutput.

This is the POST-PROCESSED, per-well-per-spot results table MSD Workbench
exports after curve-fitting a Methodical Mind raw ECL read (see
`msd_methodical_mind.py` for the raw instrument export this table is derived
from) - a long/tidy table, one row per (well, spot), not a plate grid.

.csv layout (confirmed against both `msd_workbench_test_1.csv` and
`msd_workbench_test_2.csv`):
  Line 0:  a single cell, "Plate_<barcode>" (e.g. "Plate_2BO40AW287"); the
           rest of the line may be empty or comma-padding, ignored.
  Line 1:  column header row. Observed columns across this corpus's files
           (not all present in every file - read by name, not position):
             Sample, Assay, Well, Spot, "Fit Statistic: RSquared",
             Detection Range, Dilution (or "Dilution Factor"), Concentration,
             Signal, Adjusted Signal, Mean, Adj. Sig. Mean, CV, % Recovery,
             % Recovery Mean, Calc. Concentration, Calc. Conc. Mean,
             Calc. Conc. CV.
  Remaining lines: one data row per (well, spot).

.xlsx layout (`test_msd_workbench_xlsx.xlsx`): a workbook with an extra
"MSD Data" sheet (the original Methodical Mind raw-export header block,
carried through unchanged, plus a placeholder data-row section that is NOT
real instrument data in this fixture - literal text "Data Row"/"Value_NN",
so it is read only for its metadata rows and never as a data source) and a
"Chart" sheet (spreadsheet formulas/notes, no data - ignored entirely). The
actual results table lives on a sheet named "Workbench data" (matched
case-insensitively, containing "workbench"), laid out exactly like the .csv:
row 0 = "Plate_<barcode>", row 1 = column headers, remaining rows = data.

Measurement value: `Signal` (the raw luminescence reading) is the measurement
value, not `Adjusted Signal`/`Mean`/any of the curve-fit outputs - confirmed
against this corpus's `msd_workbench_test_1.json`/`test_2.json` ASM ground
truth, which maps `luminescence: {value: <Signal>, unit: "RLU"}`.
`location` = `"<Well>#<Spot>"` - a composite is required because the same
well address can carry more than one spot, one per multiplexed assay/analyte
read off that well (confirmed in `msd_workbench_test_1.csv`, where well "A02"
appears twice: at spot 1 for one assay and spot 2 for another). This departs
from the bundled reference implementation, which maps `location_identifier`
to the bare `Spot` value alone under a target schema that keeps a separate
`well_location_identifier` field; this schema has only one `location` field
per Series, so it must itself be the well+spot composite to stay unique.
`Concentration`, `Dilution`/`Dilution Factor`, `Adjusted Signal`,
`Mean`, all `% Recovery`/`Calc. Concentration`/CV fields, `Detection Range`,
and "Fit Statistic: RSquared" are per-task-instruction derived values, not
measurement wells, and are read verbatim by column name into
`metadata.custom_info["wells"][<well>][<spot>]` rather than modelled as a
second Series per well.

Sample role: the first LETTER of the `Sample` value is a role code observed
in this corpus and in the bundled reference lookup table (S/U/B/C). Mapped to
this schema's SampleRole as: S -> STANDARD, B -> BLANK, C -> CONTROL, and
U ("unknown-concentration" test article, the assay's term of art for "the
actual sample being measured", not "role not known") -> SAMPLE. Any other
leading letter is left as sample_role=None (unknown to us) rather than
guessed. sample_identifier = f"{Sample}_{Well}", matching the bundled
reference's convention (confirmed against `msd_workbench_test_1.json`:
sample_identifier "S001_A02").

No timestamp is ever present anywhere in this format (no header/preamble row
carries a date), so `measurement_time` is left None rather than filled with
a placeholder/epoch value (the bundled reference implementation instead
substitutes a fixed epoch constant for its target schema's required-field
constraint - we do not reproduce that fabrication).

`plate_well_count`/`plate_layout_rows`/`plate_layout_columns`: inferred from
the observed extent of the `Well` column itself (max row letter, max column
number actually seen) - this format has no separate plate-map section either,
so, like Methodical Mind, this is the only layout information available.

One MeasurementGroup per file (one shared device_control - luminescence,
no wavelength setting is ever given for this instrument family).

A file named `raw_data/msd_workbench/methodical_test_1.txt` (with a sibling
`.json`) sits in this instrument's corpus folder but is - byte-for-byte,
modulo one escaped-tab difference - the Methodical Mind raw-export fixture
from `raw_data/methodical_mind/methodical_test_1.txt`, not an MSD Workbench
table at all (no Sample/Assay/Well/Spot header row). It is not under an
`errors/`/`exclude/` subdirectory, so per this task's validation convention it
is not counted as an `expected_failure`; this parser correctly raises
`ValueError` for it (its `.txt` extension is not one MSD Workbench ever
exports, so it is rejected before any content is even read), and the
validation CSV records it as `failed` - a deliberate, documented reject of a
file that is not in this parser's scope, not a parsing bug. See
`msd_workbench_format_notes.md`.

Specification sources actually consulted this session:
  - `reference_implementations/msd_workbench/*.py` (Benchling `allotropy`
    project, MIT-licensed, bundled with this corpus for format documentation)
    - read directly; source of the Signal-as-measurement-value convention,
      the sample-role-letter lookup, and the sample_identifier format
      confirmed above.
  - A `web_search` this session for MSD Discovery Workbench export
    documentation surfaced a Benchling "Meso Scale Diagnostics, Discovery
    Workbench Configuration Guide"
    (https://help.benchling.com/hc/en-us/articles/32180687637261) by
    title/URL only - its page content was never fetched, so no specific
    claim above is attributed to it.
Everything else in this docstring is reverse-engineered directly from the
corpus files, cross-checked against their sibling ASM ground-truth `.json`
files.
"""

from __future__ import annotations

import csv
import io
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
    SampleRole,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_ROLE_MAP = {
    "s": SampleRole.STANDARD,
    "b": SampleRole.BLANK,
    "c": SampleRole.CONTROL,
    "u": SampleRole.SAMPLE,
}
_WELL_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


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


def _norm(cell: Any) -> str:
    if cell is None:
        return ""
    return " ".join(str(cell).split())


def _read_table(raw: bytes, file_name: str) -> tuple[str | None, list[str], list[list[Any]]]:
    """Returns (plate_line, header, data_rows) from the results table."""
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if ext in ("xlsx", "xls"):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        sheet_name = next(
            (s for s in wb.sheetnames if "workbench" in s.lower()), None
        )
        if sheet_name is None:
            raise ValueError(
                "No sheet with 'workbench' in its name found in this MSD "
                "Workbench .xlsx export."
            )
        ws = wb[sheet_name]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    elif ext == "csv":
        text = raw.decode("utf-8-sig", errors="replace")
        rows = [row for row in csv.reader(io.StringIO(text))]
    else:
        raise ValueError(f"Unsupported MSD Workbench file extension: {ext or '(none)'}")

    rows = [r for r in rows if any(_norm(c) for c in r)]
    if not rows:
        raise ValueError("MSD Workbench export is empty.")

    plate_line = _norm(rows[0][0]) if rows[0] else None
    if len(rows) < 2 or not any("well" in _norm(c).lower() for c in rows[1]):
        raise ValueError(
            "Could not find a Sample/Assay/Well/Spot header row in this MSD "
            "Workbench export; this file does not match the expected layout."
        )
    header = [_norm(c) for c in rows[1]]
    data_rows = rows[2:]
    return plate_line, header, data_rows


def parse_msd_workbench_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:  # noqa: C901, PLR0912
    """Parse an MSD Workbench .csv or .xlsx luminescence export."""
    raw = file.read() if hasattr(file, "read") else bytes(file)

    plate_line, header, data_rows = _read_table(raw, file_name)
    well_plate_id = None
    if plate_line and plate_line.lower().startswith("plate_"):
        well_plate_id = plate_line[len("Plate_") :]
    elif plate_line and plate_line.lower().startswith("plate"):
        well_plate_id = plate_line

    col_idx = {name.lower(): i for i, name in enumerate(header)}

    def get(row: list[Any], *names: str) -> Any:
        for name in names:
            i = col_idx.get(name.lower())
            if i is not None and i < len(row) and _norm(row[i]) != "":
                return row[i]
        return None

    required = ["sample", "well", "spot", "signal"]
    missing = [c for c in required if c not in col_idx]
    if missing:
        raise ValueError(
            f"MSD Workbench export is missing required column(s): {missing}."
        )

    consumed = {"sample", "assay", "well", "spot", "signal"}

    series: list[Series] = []
    custom_wells: dict[str, dict[str, dict[str, Any]]] = {}
    max_row_letter = ""
    max_col_num = 0

    for row in data_rows:
        if not any(_norm(c) for c in row):
            continue
        sample = _norm(get(row, "sample"))
        well = _norm(get(row, "well"))
        spot = _norm(get(row, "spot"))
        signal = _to_float(get(row, "signal"))
        if not well or signal is None:
            continue
        m = _WELL_RE.match(well)
        if m:
            max_row_letter = max(max_row_letter, m.group(1), key=len) if len(
                m.group(1)
            ) != len(max_row_letter) else max(max_row_letter, m.group(1))
            max_col_num = max(max_col_num, int(m.group(2)))

        role = _ROLE_MAP.get(sample[:1].lower()) if sample else None
        # Well + spot together are the unique key (the same well address can
        # carry several spots, one per multiplexed assay/analyte on the
        # plate) - see msd_workbench_test_1.csv, where well "A02" appears
        # twice, at spot 1 and spot 2, for two different assays.
        location = f"{well}#{spot}" if spot else well
        series.append(
            Series(
                location=location,
                value=signal,
                sample_identifier=f"{sample}_{well}" if sample else well,
                sample_role=role,
                group_identifier=get(row, "assay"),
            )
        )
        extra: dict[str, Any] = {}
        for name in header:
            if name.lower() in consumed:
                continue
            val = get(row, name)
            if val is not None and _norm(val) != "":
                extra[name] = _to_float(val) if _to_float(val) is not None else _norm(val)
        custom_wells.setdefault(well, {})[spot or "1"] = extra

    if not series:
        raise ValueError("No usable luminescence readings found in this MSD Workbench export.")

    plate_layout_rows = len(max_row_letter) and (ord(max_row_letter[-1]) - ord("A") + 1)
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format=ext),
        software=SoftwareMetadata(software_name="MSD Workbench"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.MESO_SCALE_DISCOVERY,
            supported_measurement_types=[MeasurementType.LUMINESCENCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.ENDPOINT,
            well_count=(plate_layout_rows * max_col_num) or None,
            plate_layout_rows=plate_layout_rows or None,
            plate_layout_columns=max_col_num or None,
        ),
        custom_info={
            "well_plate_id": well_plate_id,
            "wells": custom_wells,
        },
    )

    group = MeasurementGroup(
        device_control=DeviceControl(measurement_type=MeasurementType.LUMINESCENCE),
        measure_unit="RLU",
        series=series,
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=[group])
