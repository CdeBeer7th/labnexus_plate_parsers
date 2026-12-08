r"""Parser: Thermo Fisher Qubit 4 and Qubit Flex fluorometer exports (csv, xlsx).

Both instruments export one flat table - one row per measured sample - rather
than a plate grid. The two column vocabularies differ, so this module exposes a
separate entrypoint per instrument (:func:`parse_qubit4_file`,
:func:`parse_qubit_flex_file`) over a shared table reader; each refuses a file
whose header belongs to the *other* instrument.

File format
-----------
csv: UTF-8 (BOM tolerated), comma-delimited. Some Qubit Flex exports are written
for Excel and begin with a literal ``sep=,`` directive line, which precedes the
header row and must be skipped. Trailing empty fields are common (rows can be
longer than the header).

xlsx: a single worksheet named ``QubitData_<dd-mm-yyyy>_<hh-mm-ss>``; row 1 is
the header, one row per sample after it.

Qubit 4 header (17 columns)::

  Run ID | Assay Name | Test Name | Test Date | Qubit(R) tube conc. | Units |
  Original sample conc. | Units | Sample Volume (uL) | Dilution Factor |
  Std 1 RFU | Std 2 RFU | Std 3 RFU | Excitation | Emission |
  Green RFU | Far Red RFU

  The sample's reading is in ``Green RFU`` and/or ``Far Red RFU`` - the emission
  channel(s) the assay used; the unused channel is blank. ``Test Name`` is the
  sample label. There is no plate: samples are read in tubes.

Qubit Flex header (20-27 columns)::

  Run ID | Test Date | Assay Name | Sample Name | Original Sample Conc. |
  Original sample conc. units | Qubit Tube Conc. | Qubit tube conc. units |
  Sample Volume (uL) | Dilution Factor | Extended Low Range | Core Range |
  Extended High Range | Excitation | Std 1 RFU | Std 2 RFU | Std 3 RFU |
  Sample RFU | Last Read Standards | Reagent Lot# [| Plate Barcode | Well |
  Sample ID | Tags | Calibrated Tubes | Software Version | Selected Samples]

  The reading is in ``Sample RFU``. Newer exports add ``Well`` and
  ``Plate Barcode`` for 8-well strip / plate runs.

``Excitation`` is a colour channel name (``Blue``, ``Green``, ``RED``), not a
wavelength, so it cannot populate ``excitation_wavelength``; it is kept as the
group's channel annotation in ``custom_info``.

Date handling
-------------
``Test Date`` is locale-formatted (``13/12/2022 04:41:09 PM``,
``12/12/2023 6:40:54 AM``) and day/month order is ambiguous for days <= 12. The
parser prefers day-first, cross-checks the result against the ``Run ID`` date
when ``Run ID`` encodes one (``2023-11-04`` on Qubit 4, ``ddmmyy-hhmmss`` on
Qubit Flex), and records the order it used in
``custom_info['test_date_order_assumed']``.

In xlsx exports ``Test Date`` is already a typed cell, so it is taken as stored -
even when the stored value disagrees with ``Run ID`` because the workbook was
produced under a different locale (this happens in real exports, e.g.
``thermo_fisher_qubit4_example_4.xlsx`` in the corpus). Rows where the two
disagree are listed in ``custom_info['test_date_run_id_conflicts']`` instead of
being silently "corrected".

Schema mapping
--------------
* One :class:`MeasurementGroup` per (assay name, excitation channel, RFU
  column). ``domain`` is ``None``: every reading is a single endpoint value.
* ``Series.location`` is the ``Well`` when the export has one, else the sample
  label (``Sample Name`` / ``Test Name``), else the 1-based row number as text.
  ``plate_well_count`` and the plate layout stay ``None`` for tube runs.
* Calibration standard RFUs, computed concentrations, dilution factors, assay
  ranges and reagent lots are **derived or configuration** values, not
  photometric readings: they are preserved row-wise under
  ``custom_info['sample_records']`` rather than becoming measurements.

Specification sources:
  * Thermo Fisher Scientific, Qubit 4 Fluorometer User Guide, Pub. No.
    MAN0017209 (documents.thermofisher.com/TFS-Assets/LSG/manuals/
    MAN0017209_Qubit_4_Fluorometer_UG.pdf) - confirmed via web search this
    session; title/URL/publication number only, no page body retrieved.
  * Benchling, "ThermoFisher Scientific, Qubit Flex Configuration Guide"
    (help.benchling.com/hc/en-us/articles/29118312466061) - documents the
    Qubit Flex csv export; title/URL only, retrieved via web search this
    session, no page body fetched.
  * The column layouts above were read directly off the raw exports in the
    openly licensed allotropy test corpus (Benchling-Open-Source/allotropy,
    MIT); where this docstring states a layout detail, that corpus is the
    authority for it.
"""

from __future__ import annotations

import csv
import io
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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

__all__ = ["parse_qubit4_file", "parse_qubit_flex_file"]

_QUBIT4_SIGNAL_COLUMNS = ("Green RFU", "Far Red RFU")
_FLEX_SIGNAL_COLUMNS = ("Sample RFU",)

_RUN_ID_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_RUN_ID_COMPACT_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})-\d{6}$")

_DERIVED_COLUMNS = (
    "Qubit® tube conc.",
    "Qubit Tube Conc.",
    "Qubit tube conc. units",
    "Original sample conc.",
    "Original Sample Conc.",
    "Original sample conc. units",
    "Units",
    "Sample Volume (µL)",
    "Sample Volume (uL)",
    "Dilution Factor",
    "Std 1 RFU",
    "Std 2 RFU",
    "Std 3 RFU",
    "Extended Low Range",
    "Core Range",
    "Extended High Range",
    "Last Read Standards",
    "Reagent Lot#",
    "Calibrated Tubes",
    "Selected Samples",
    "Tags",
)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        if value.is_integer():
            return str(int(value))
    return str(value).strip()


def _number(text: str) -> float | None:
    text = text.strip().replace(",", "")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _read_table(file: Any, file_name: str) -> tuple[list[str], list[dict[str, str]], str]:
    """-> (header, rows as dicts, raw format tag). Accepts bytes or a stream."""
    raw = file.read() if hasattr(file, "read") else bytes(file)
    if raw[:2] == b"PK":  # xlsx
        import openpyxl

        workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            sheet = workbook[workbook.sheetnames[0]]
            records = [[_cell(c) for c in row] for row in sheet.iter_rows(values_only=True)]
        finally:
            workbook.close()
        fmt = "xlsx"
    else:
        text = raw.decode("utf-8-sig", errors="replace")
        lines = text.splitlines()
        if lines and lines[0].strip().lower().startswith("sep="):
            lines = lines[1:]
        records = [[c.strip() for c in row] for row in csv.reader(lines)]
        fmt = "csv"

    records = [r for r in records if any(r)]
    if not records:
        raise ValueError(f"{file_name}: file contains no rows.")

    header = [c.strip() for c in records[0]]
    rows: list[dict[str, str]] = []
    for record in records[1:]:
        row = {header[i]: record[i] for i in range(min(len(header), len(record)))}
        if any(row.values()):
            rows.append(row)
    return header, rows, fmt


def _parse_test_date(text: str, day_first: bool) -> datetime | None:
    text = text.strip()
    if not text:
        return None
    orders = ("%d/%m/%Y", "%m/%d/%Y") if day_first else ("%m/%d/%Y", "%d/%m/%Y")
    for date_fmt in orders:
        for time_fmt in (" %I:%M:%S %p", " %H:%M:%S", ""):
            try:
                return datetime.strptime(text, date_fmt + time_fmt)
            except ValueError:
                continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _run_id_date(run_id: str) -> datetime | None:
    """Qubit 4 writes Run ID as an ISO date; Qubit Flex as ddmmyy-hhmmss."""
    match = _RUN_ID_ISO_RE.match(run_id.strip())
    if match:
        try:
            return datetime(*(int(g) for g in match.groups()))  # type: ignore[arg-type]
        except ValueError:
            return None
    match = _RUN_ID_COMPACT_RE.match(run_id.strip())
    if match:
        day, month, year = (int(g) for g in match.groups())
        try:
            return datetime(2000 + year, month, day)
        except ValueError:
            return None
    return None


def _decide_day_first(rows: list[dict[str, str]]) -> tuple[bool, str]:
    """Pick the day/month order that agrees with the Run ID date, else day-first."""
    for row in rows:
        reference = _run_id_date(row.get("Run ID", ""))
        text = row.get("Test Date", "")
        if reference is None or not text:
            continue
        day_first = _parse_test_date(text, day_first=True)
        month_first = _parse_test_date(text, day_first=False)
        if day_first and day_first.date() == reference.date():
            if month_first and month_first.date() == reference.date():
                continue  # ambiguous for this row; keep looking
            return True, "day-first (confirmed against Run ID)"
        if month_first and month_first.date() == reference.date():
            return False, "month-first (confirmed against Run ID)"
    return True, "day-first (assumed; not resolvable from the file)"


def _build(  # noqa: PLR0913
    file_name: str,
    raw_format: str,
    header: list[str],
    rows: list[dict[str, str]],
    signal_columns: tuple[str, ...],
    model_number: str,
) -> UnifiedPlateReaderOutput:
    day_first, date_note = _decide_day_first(rows)

    present_signals = [c for c in signal_columns if c in header]
    if not present_signals:
        raise ValueError(
            f"{file_name}: no {model_number} signal column found "
            f"(expected one of {signal_columns}; header is {header})."
        )

    grouped: dict[tuple[str, str, str], list[tuple[Series, datetime | None]]] = {}
    records: list[dict[str, str]] = []
    date_conflicts: list[str] = []

    for index, row in enumerate(rows, start=1):
        label = (
            row.get("Sample Name")
            or row.get("Test Name")
            or row.get("Sample ID")
            or ""
        ).strip()
        well = (row.get("Well") or "").strip()
        location = well or label or str(index)
        assay = (row.get("Assay Name") or "").strip()
        excitation = (row.get("Excitation") or "").strip()
        timestamp = _parse_test_date(row.get("Test Date", ""), day_first)

        reference = _run_id_date(row.get("Run ID", ""))
        if timestamp and reference and timestamp.date() != reference.date():
            date_conflicts.append(
                f"{location}: Test Date {timestamp.date().isoformat()} != "
                f"Run ID date {reference.date().isoformat()}"
            )

        for column in present_signals:
            value = _number(row.get(column, ""))
            if value is None:
                continue
            key = (assay, excitation, column)
            grouped.setdefault(key, []).append(
                (
                    Series(
                        location=location,
                        value=value,
                        sample_identifier=label or None,
                    ),
                    timestamp,
                )
            )

        record = {k: v for k, v in row.items() if k in _DERIVED_COLUMNS and v}
        if record:
            record["location"] = location
            records.append(record)

    if not grouped:
        raise ValueError(
            f"{file_name}: no numeric readings found in column(s) "
            f"{', '.join(present_signals)}."
        )

    groups: list[MeasurementGroup] = []
    channels: list[dict[str, str]] = []
    for (assay, excitation, column), entries in grouped.items():
        times = {t for _s, t in entries if t is not None}
        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=MeasurementType.FLUORESCENCE,
                ),
                measure_unit="RFU",
                domain=None,
                series=[s for s, _t in entries],
                measurement_time=min(times) if len(times) >= 1 else None,
                analytical_method_identifier=assay or None,
            )
        )
        channels.append(
            {
                "assay_name": assay,
                "excitation_channel": excitation,
                "signal_column": column,
            }
        )

    all_times = [t for entries in grouped.values() for _s, t in entries if t is not None]
    software_version = next(
        (row.get("Software Version") for row in rows if row.get("Software Version")),
        None,
    )
    run_ids = sorted({row.get("Run ID", "").strip() for row in rows if row.get("Run ID")})
    barcodes = sorted(
        {row.get("Plate Barcode", "").strip() for row in rows if row.get("Plate Barcode")}
    )
    has_wells = any((row.get("Well") or "").strip() for row in rows)

    metadata = InstrumentMetadata(
        file=FileMetadata(file_name=file_name, raw_file_format=raw_format),
        software=SoftwareMetadata(
            software_name=f"{model_number} software",
            software_version=software_version,
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number=model_number,
            device_type="fluorometer",
            supported_measurement_types=[MeasurementType.FLUORESCENCE],
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=run_ids[0] if len(run_ids) == 1 else None,
            experiment_type=ExperimentType.ENDPOINT,
            measurement_time=min(all_times) if all_times else None,
            container_type="well plate" if has_wells else "tube",
        ),
        custom_info={
            "run_identifiers": run_ids or None,
            "plate_barcodes": barcodes or None,
            "measurement_group_channels": channels,
            "test_date_order_assumed": date_note,
            "test_date_run_id_conflicts": date_conflicts or None,
            "sample_records": records or None,
        },
    )
    metadata.custom_info = {k: v for k, v in metadata.custom_info.items() if v is not None}

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def parse_qubit4_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Parse a Qubit 4 csv/xlsx export into :class:`UnifiedPlateReaderOutput`."""
    header, rows, raw_format = _read_table(file, file_name)
    if "Sample RFU" in header and not any(c in header for c in _QUBIT4_SIGNAL_COLUMNS):
        raise ValueError(
            f"{file_name} looks like a Qubit Flex export (has 'Sample RFU'); "
            "use the Qubit Flex parser."
        )
    return _build(
        file_name, raw_format, header, rows, _QUBIT4_SIGNAL_COLUMNS, "Qubit 4"
    )


def parse_qubit_flex_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Parse a Qubit Flex csv/xlsx export into :class:`UnifiedPlateReaderOutput`."""
    header, rows, raw_format = _read_table(file, file_name)
    if "Sample RFU" not in header and any(c in header for c in _QUBIT4_SIGNAL_COLUMNS):
        raise ValueError(
            f"{file_name} looks like a Qubit 4 export (has emission-channel RFU "
            "columns); use the Qubit 4 parser."
        )
    return _build(
        file_name, raw_format, header, rows, _FLEX_SIGNAL_COLUMNS, "Qubit Flex"
    )
