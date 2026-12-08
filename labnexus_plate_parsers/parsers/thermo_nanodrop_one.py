r"""Parser: Thermo Fisher NanoDrop One / OneC csv + xlsx export.

Converts to UnifiedPlateReaderOutput. The NanoDrop One is a micro-volume
PEDESTAL instrument (the OneC variant adds a 10 mm cuvette holder), so plate
layout fields stay None.

File format
-----------
Two containers hold the SAME table; both are supported:

  ``.csv``   UTF-8, comma separated, CRLF, '.' decimal separator, no quoting
             needed in the observed files. Exactly one header line, then one
             line per sample read. Trailing empty fields are normal: the
             header always spells out every optional column (impurity slots
             etc.) and unused ones are written as empty cells.
  ``.xlsx``  one worksheet, row 1 = the same header, rows 2.. = the same data.
             The sheet NAME repeats the run label, e.g.
             ``dsDNA 7_19_2023 3_27_29 PM``. Date cells may arrive already
             typed as Excel datetimes rather than strings.

Experiment type / application. The export does not carry an "application"
field. The application name is the FIRST whitespace-delimited token of the
worksheet name (xlsx) or of the file name (csv) - e.g. ``dsDNA`` from
``dsDNA 7_19_2023 3_27_29 PM.csv``. It is recorded as
``experiment.protocol_name`` and in ``custom_info["application_source"]``,
flagged as name-derived rather than read from the file body.

Columns (all matched case-insensitively after trimming; the set present
depends on the application, and unrecognised columns are preserved):

  Date                          ``M/D/YYYY h:MM:SS AM/PM`` - PER SAMPLE
  Sample Name                   -> Series.sample_identifier / location
  A<wavelength>                 raw absorbance, e.g. ``A260``, ``A280``
  A<n>/A<m>                     purity ratio, e.g. ``A260/A280`` (derived)
  <Analyte>(<unit>)             mass concentration, e.g.
                                ``Nucleic Acid(ng/uL)``, ``Protein A280(mg/mL)``
                                - the unit is inside the parentheses (derived)
  <Analyte> Factor              conversion factor, e.g. ``Nucleic Acid Factor``
  Baseline Correction (nm)      wavelength of the baseline/bichromatic
                                correction, e.g. 340
  Baseline Absorbance           absorbance at that baseline wavelength
  Corrected (<unit>)            baseline-corrected concentration (derived)
  Corrected %CV                 (derived)
  Impurity <i> [A260|%CV|mM]    Protein & Labels impurity table (derived)

Sentinels. An empty cell means "not reported". Rows whose absorbance columns
are ALL empty do occur (a run summary line re-listing a sample's derived
concentration without its photometric values); such a row contributes no
series and is counted in ``custom_info["rows_without_absorbance"]`` rather
than being emitted with a fabricated or NaN absorbance.

Schema mapping
--------------
* Read mode: fixed-wavelength absorbance, endpoint only.
  NOT SUPPORTED by this export: the full UV spectrum and kinetics. The
  NanoDrop One stores those only in its internal database / the ``.twbx``-style
  full report; the csv/xlsx report export carries the report table alone. A
  file that did contain a wavelength axis would have numeric column headers,
  which this parser rejects with a clear ValueError rather than guessing.
* measure_unit "AU".
* One MeasurementGroup per (detector wavelength, row timestamp); rows sharing
  both collapse into one columnar group. Split again if a location repeats.
* ``domain=None``, scalar ``Series.value``.
* Series.location: ``Sample Name`` if present, else ``record <n>``. The export
  states no pedestal position at all, so the sample label is the only
  per-series identifier the file offers.
* Baseline correction, concentrations, factors, ratios, %CV and the impurity
  table are derived results -> ``custom_info["derived_results"]``.
* container_type is left None: the One reads a pedestal and the OneC also a
  cuvette, and this export states neither.

Specification sources:
  The column layout above (header spellings, the parenthesised concentration
  unit, the impurity block, the per-row ``M/D/YYYY h:MM:SS AM/PM`` timestamp
  and the xlsx-sheet-name run label) was reverse-engineered from the raw
  corpus files ``dsDNA 7_19_2023 3_27_29 PM.csv`` and ``example1.xlsx``
  (the same table in both containers). No vendor document consulted this
  session specifies the export columns field by field.
  * "ThermoFisher Scientific, NanoDrop One Configuration Guide", Benchling
    Connect documentation (retrieved this session) - states the supported
    containers (csv, xlsx) and that spectrum and kinetic data are outside
    this export -
    https://help.benchling.com/hc/en-us/articles/29403832789773-ThermoFisher-Scientific-NanoDrop-One-Configuration-Guide
  * "NanoDrop Micro-UV/Vis Spectrophotometer NanoDrop One User Guide",
    Thermo Fisher Scientific (retrieved this session; consulted for the
    instrument's applications and pedestal/cuvette configuration) -
    https://documents.thermofisher.com/TFS-Assets/MSD/manuals/nanodrop-one-user-guide-EN-309102-REV-A.pdf
  * "NanoDrop One/OneC Cloud Export" instructions, Thermo Fisher Scientific
    (retrieved this session as a URL; consulted for the existence of the
    report-export route, not for the column list) -
    https://assets.thermofisher.com/TFS-Assets/MSD/Instructions/S106-NanoDrop-One-OneC-Cloud-Export-SoftwareVersion1.4-EN.pdf
  * Benchling allotropy ``thermo_fisher_nanodrop_one`` parser (MIT), supplied
    with this corpus and read as format documentation only, plus its sibling
    ``*.json`` ASM documents used as ground truth for absorbance values,
    wavelengths, sample names and timestamps.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from typing import Any

import openpyxl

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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_ABS_RE = re.compile(r"^a(\d+(?:\.\d+)?)$")
_RATIO_RE = re.compile(r"^a\d+(?:\.\d+)?/a\d+(?:\.\d+)?$")
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_UNIT_IN_PARENS_RE = re.compile(r"\(([^()]+)\)\s*$")

_TIMESTAMP_FORMATS = (
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%Y-%m-%d %H:%M:%S",
)


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if value != value else float(value)
    text = str(value).strip()
    if not text or text.lower() in ("nan", "n/a", "na"):
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return None if number != number else number


def _parse_timestamp(value: Any) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, dt.date):
        return dt.datetime.combine(value, dt.time())
    text = str(value).strip()
    if not text:
        return None
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _read_csv(raw: bytes) -> tuple[list[str], list[list[Any]]]:
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        raise ValueError("NanoDrop One csv export is empty.")
    return [str(c).strip() for c in rows[0]], [list(r) for r in rows[1:]]


def _read_xlsx(raw: bytes) -> tuple[list[str], list[list[Any]], str | None]:
    workbook = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    values = [
        list(row)
        for row in sheet.iter_rows(values_only=True)
        if any(c is not None and str(c).strip() for c in row)
    ]
    if not values:
        raise ValueError("NanoDrop One xlsx export has no populated rows.")
    header = [str(c).strip() if c is not None else "" for c in values[0]]
    return header, values[1:], sheet.title


class _GroupBuilder:
    """Groups Series by key, splitting when a location would repeat."""

    def __init__(self) -> None:
        self._order: list[tuple[Any, ...]] = []
        self._series: dict[tuple[Any, ...], list[Series]] = {}
        self._seen: dict[tuple[Any, ...], set[str]] = {}
        self._meta: dict[tuple[Any, ...], dict[str, Any]] = {}

    def add(self, key: tuple[Any, ...], series: Series, **meta: Any) -> None:
        suffix = 0
        while True:
            full = (*key, suffix)
            if full not in self._series:
                self._order.append(full)
                self._series[full] = []
                self._seen[full] = set()
                self._meta[full] = meta
            if series.location not in self._seen[full]:
                self._series[full].append(series)
                self._seen[full].add(series.location)
                return
            suffix += 1

    def groups(self) -> list[tuple[dict[str, Any], list[Series]]]:
        return [(self._meta[k], self._series[k]) for k in self._order]


def parse_nanodrop_one_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a NanoDrop One/OneC csv or xlsx export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    sheet_name: str | None = None
    if raw[:2] == b"PK":
        header, rows, sheet_name = _read_xlsx(raw)
        raw_format = "xlsx"
        encoding = None
    else:
        header, rows = _read_csv(raw)
        raw_format = extension or "csv"
        encoding = "utf-8"

    if not rows:
        raise ValueError("NanoDrop One export contains a header but no sample rows.")

    lowered = [c.lower() for c in header]

    idx_date = next((i for i, c in enumerate(lowered) if c == "date"), None)
    idx_name = next(
        (i for i, c in enumerate(lowered) if c in ("sample name", "sample id")), None
    )
    idx_baseline_nm = next(
        (i for i, c in enumerate(lowered) if c.startswith("baseline correction")), None
    )

    absorbance_cols: dict[int, float] = {}
    numeric_headers: list[str] = []
    for idx, name in enumerate(lowered):
        if match := _ABS_RE.match(name):
            absorbance_cols[idx] = float(match.group(1))
        elif _NUMBER_RE.match(name):
            numeric_headers.append(header[idx])

    if numeric_headers:
        raise ValueError(
            "This NanoDrop One export carries bare numeric column headers "
            f"({numeric_headers[:5]!r}...), i.e. a wavelength axis. Spectral "
            "exports are not supported by this parser."
        )
    if not absorbance_cols:
        raise ValueError(
            "NanoDrop One export exposes no absorbance columns: expected at "
            f"least one 'A<wavelength>' column, got {header!r}"
        )

    consumed = set(absorbance_cols) | {
        i for i in (idx_date, idx_name) if i is not None
    }

    def cell(row: list[Any], idx: int | None) -> Any:
        if idx is None or idx >= len(row):
            return None
        value = row[idx]
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    builder = _GroupBuilder()
    derived: list[dict[str, Any]] = []
    timestamps: list[dt.datetime] = []
    baseline_wavelengths: set[float] = set()
    rows_without_absorbance = 0

    for row_index, row in enumerate(rows, start=1):
        stamp = _parse_timestamp(cell(row, idx_date))
        if stamp is not None:
            timestamps.append(stamp)
        sample_name = cell(row, idx_name)
        sample_name = str(sample_name) if sample_name is not None else None
        location = sample_name or f"record {row_index}"
        stamp_key = stamp.isoformat() if stamp else None

        if (baseline_nm := _to_float(cell(row, idx_baseline_nm))) is not None:
            baseline_wavelengths.add(baseline_nm)

        found = 0
        for col_index, wavelength in sorted(
            absorbance_cols.items(), key=lambda kv: kv[1]
        ):
            value = _to_float(cell(row, col_index))
            if value is None:
                continue
            found += 1
            builder.add(
                (wavelength, stamp_key),
                Series(
                    location=location, value=value, sample_identifier=sample_name
                ),
                wavelength=wavelength,
                measurement_time=stamp,
            )
        if found == 0:
            rows_without_absorbance += 1

        record: dict[str, Any] = {
            "location": location,
            "sample_identifier": sample_name,
            "measurement_time": stamp_key,
        }
        for idx, name in enumerate(header):
            if idx in consumed or not name:
                continue
            value = cell(row, idx)
            if value is None:
                continue
            record[name] = value if isinstance(value, (int, float)) else str(value)
        derived.append(record)

    groups = [
        MeasurementGroup(
            device_control=DeviceControl(
                measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                detector_wavelength=Quantity(value=meta["wavelength"], unit="nm"),
            ),
            measure_unit="AU",
            series=series,
            measurement_time=meta["measurement_time"],
        )
        for meta, series in builder.groups()
    ]
    if not groups:
        raise ValueError(
            "NanoDrop One export has absorbance columns but no numeric "
            "absorbance values in any sample row."
        )

    label = sheet_name or file_name.rsplit("/", 1)[-1]
    application = label.split()[0] if label.split() else None
    if application and application.lower().endswith((".csv", ".xlsx")):
        application = application.rsplit(".", 1)[0]

    concentration_units = {
        header[i]: match.group(1)
        for i, name in enumerate(lowered)
        if (match := _UNIT_IN_PARENS_RE.search(name)) and "nm" not in match.group(1)
    }

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=raw_format,
            encoding=encoding,
        ),
        software=SoftwareMetadata(software_name="NanoDrop One software"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number="NanoDrop One",
            device_type="micro-volume UV-Vis spectrophotometer",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.ENDPOINT,
            protocol_name=application,
            measurement_time=min(timestamps) if timestamps else None,
        ),
        custom_info={
            "application": application,
            "application_source": (
                "first token of the worksheet name"
                if sheet_name
                else "first token of the file name"
            ),
            "worksheet_name": sheet_name,
            "sample_rows": len(rows),
            "rows_without_absorbance": rows_without_absorbance,
            "baseline_correction_nm": sorted(baseline_wavelengths) or None,
            "concentration_columns": concentration_units or None,
            "derived_results": derived,
            "derived_results_note": (
                "concentrations, purity ratios, conversion factors, baseline "
                "correction, %CV and the impurity table are calculated "
                "results, not photometric series"
            ),
        },
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
