r"""Parser: Thermo Fisher NanoDrop Eight (NanoDrop Eight Software) txt/tsv export.

Converts to UnifiedPlateReaderOutput. The NanoDrop Eight is an 8-channel
micro-volume PEDESTAL spectrophotometer - there is no plate, so
``plate_well_count`` / ``plate_layout_rows`` / ``plate_layout_columns`` are left
None and the pedestal position goes in ``Series.location``.

File format
-----------
Encoding   UTF-8 (the concentration column header contains U+00B5 MICRO SIGN,
           e.g. ``ng/µL``; a leading BOM is tolerated).
Delimiter  TAB. The extension is ``.txt`` or ``.tsv``; commas never separate
           fields, so a comma is always a decimal mark (see Locale).
Newlines   CRLF or LF, mixed tolerated (parsed with universal newlines).
Locale     Decimal separator is '.' OR ',' depending on the OS locale the
           export was written under. The SAME file uses one convention
           throughout, and it applies to BOTH the numeric wavelength column
           HEADERS and the data cells (``220,0`` / ``0,0159`` vs ``220.0`` /
           ``0.0159``). Because the field separator is a tab, a comma is
           unambiguous: every numeric cell is read with ',' -> '.' applied.
           No thousands separators are used.

Line layout::

  0..k-1  metadata lines   "<Key>:" <TAB> [<TAB> ...] <Value>
  k       column header    tab-separated column names
  k+1..n  one data line per sample read

Metadata lines are recognised structurally, not by name: strip trailing empty
fields, then a line is metadata iff its first field ends with ':' and at most
three fields remain (the value is the last non-empty field). This handles all
three observed spellings:

  "Application:\tdsDNA"                         -> Application = dsDNA
  "Serial number:\t\t1234"                      -> Serial number = 1234
  "Application:\tdsDNA\t\t\t...\t"              -> (header padded with tabs to
                                                    the full table width)

Observed keys: ``Application`` (the measurement application / experiment type,
e.g. dsDNA, RNA, Protein A280), ``Serial Number`` / ``Serial number``,
``User Name``. Any other key is passed through to ``custom_info``.

Column header. Two spellings of the report block have been observed; both are
supported, and all unrecognised columns are preserved in ``custom_info``:

  A) Sample Id | Sample Name | Date & Time | Location | <conc-unit> |
     A260/A280 | A260/A230 | A260 | A280 | <spectrum columns...>
  B) Date | UID | Sample | Username | <conc-unit> | A260/A280 | A260/A230 |
     A260 | A280 | <arbitrary extra columns...>

Column-role detection (case-insensitive, whitespace-trimmed):
  * timestamp      "Date & Time" or "Date"
  * sample id      "Sample Id" or "UID"
  * sample name    "Sample Name" or "Sample"
  * pedestal       "Location"
  * analyst        "Username"  (row-level; "User Name" is the file-level key)
  * absorbance     ``^A<wavelength>$``, e.g. ``A260`` -> 260 nm. The ratio
                   columns ``A260/A280`` / ``A260/A230`` deliberately do NOT
                   match this pattern and are treated as derived results.
  * concentration  a header that is a mass-concentration unit, one of
                   ng/µL ng/uL ng/mL µg/µL µg/mL mg/mL (µ as U+00B5 or U+03BC);
                   the header IS the unit and the cell is the value.
  * spectrum       a header that parses as a bare number (``220.0`` ...
                   ``350.0``, or ``220,0`` ... ``350,0`` in comma locale) ->
                   that wavelength in nm. Present only when the operator chose
                   the "report and spectrum data combined in columns" export;
                   the report-only export has no such columns. In the observed
                   files the axis is 220.0-350.0 nm in 0.5 nm steps = 261
                   points.

Timestamps. ``MM/DD/YYYY hh:mm:ss AM/PM(±HH:MM)`` (offset-aware, e.g.
``06/16/2022 04:38:28 PM(-07:00)``) or ``MM/DD/YYYY HH:MM`` (naive). Month
first; parsed with an explicit format list, never guessed.

Sentinels. An empty cell means "not reported" and becomes None (a spectrum gap
stays None so the series length matches the domain). Negative absorbances and
negative concentrations occur in real blanks/water reads and are kept verbatim.

Schema mapping
--------------
* Read mode: fixed-wavelength absorbance (endpoint) and, when exported, a
  full UV absorbance spectrum. No kinetic mode exists in this export.
* measure_unit "AU": the file reports raw absorbance (10 mm equivalent) with
  no unit prefix anywhere, so the house default for absorbance is used.
* Endpoint groups: one MeasurementGroup per (detector wavelength, sample
  timestamp) - rows that share a timestamp and wavelength share one
  device_control and collapse into one columnar group; rows with distinct
  timestamps get their own group so the per-sample measurement time is
  preserved exactly instead of being averaged away.
* Spectral groups: one MeasurementGroup per timestamp, domain
  ``Domain(name="wavelength", unit="nm")`` shared by its series.
* A group is also split if a location would repeat inside it, because
  ``Series.location`` has to identify the series within its group (all eight
  channels report Location "A"-"H"; a single pedestal read repeatedly at the
  same timestamp is the only way this triggers).
* Derived, non-photometric results - mass concentration, A260/A280, A260/A230,
  and any unrecognised vendor column - are NOT wells. They go to
  ``metadata.custom_info["derived_results"]`` as one record per sample row,
  keyed by the same location/sample identifiers as the series.
* container_type "pedestal": instrument-intrinsic (the NanoDrop Eight reads
  8 pedestals; the "Location" column is a pedestal letter). Not a value read
  out of the file, so it is also flagged in
  ``custom_info["container_type_source"]``.
* device.model_number is the parser's own instrument identity, following house
  style; the file itself states only the serial number.

Specification sources:
  The byte-level layout above (delimiter, metadata-line shape, column-role
  names, the comma-decimal locale variant, the tab-padded header variant and
  the 220.0-350.0 nm / 0.5 nm spectrum axis) was reverse-engineered from the
  raw corpus files ``thermo_nanodrop_eight_example01.txt``,
  ``thermo_nanodrop_eight_example02.txt`` (comma locale),
  ``thermo_nanodrop_eight_RNA.txt`` (alternative column spelling) and
  ``thermo_nanodrop_eight_tab_aligned_header.txt``. No vendor document
  consulted this session specifies the column layout field by field.
  * "ThermoFisher Scientific, NanoDrop Eight Configuration Guide", Benchling
    Connect documentation (retrieved this session) - names the export to
    select ("report and spectrum data combined in columns") and its
    tab-separated ``.tsv``/``.txt`` container -
    https://help.benchling.com/hc/en-us/articles/26116681143821-ThermoFisher-Scientific-NanoDrop-Eight-Configuration-Guide
  * "NanoDrop Micro-UV/Vis Spectrophotometer NanoDrop Eight User Guide",
    Thermo Fisher Scientific (retrieved this session; consulted for
    instrument description - pedestal channels, applications) -
    https://documents.thermofisher.com/TFS-Assets/MSD/Product-Guides/M020-nanodrop-eight-spectrophotometer-user-guide.pdf
  * Benchling allotropy ``thermo_fisher_nanodrop_eight`` parser (MIT),
    supplied with this corpus and read as format documentation only, plus its
    sibling ``*.json`` ASM documents used as ground truth for absorbance
    values, wavelengths, sample ids and timestamps.
"""

from __future__ import annotations

import datetime as dt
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

_ABSORBANCE_COL_RE = re.compile(r"^A(\d+(?:[.,]\d+)?)$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")

#: Mass-concentration column headers: the header itself is the unit.
_CONCENTRATION_UNITS = (
    "ng/\u00b5l",
    "ng/\u03bcl",
    "ng/ul",
    "ng/ml",
    "\u00b5g/\u00b5l",
    "\u03bcg/\u03bcl",
    "ug/ul",
    "\u00b5g/ml",
    "\u03bcg/ml",
    "ug/ml",
    "mg/ml",
)

_TIMESTAMP_FORMATS = (
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
)

_TZ_SUFFIX_RE = re.compile(r"\(([+-])(\d{2}):(\d{2})\)\s*$")


def _to_float(text: str | None) -> float | None:
    """Locale-tolerant float: '' -> None, '0,0159' -> 0.0159."""
    if text is None:
        return None
    cleaned = text.strip().replace(",", ".")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_timestamp(text: str | None) -> dt.datetime | None:
    """NanoDrop Eight 'Date & Time' -> datetime, or None if unparsable.

    Handles the trailing '(-07:00)' UTC-offset suffix; without it the result is
    naive (the file states no zone, so none is invented).
    """
    if not text:
        return None
    raw = text.strip()
    tzinfo: dt.timezone | None = None
    if match := _TZ_SUFFIX_RE.search(raw):
        sign = -1 if match.group(1) == "-" else 1
        tzinfo = dt.timezone(
            sign * dt.timedelta(hours=int(match.group(2)), minutes=int(match.group(3)))
        )
        raw = raw[: match.start()].strip()
    for fmt in _TIMESTAMP_FORMATS:
        try:
            stamp = dt.datetime.strptime(raw, fmt)
        except ValueError:
            continue
        return stamp.replace(tzinfo=tzinfo) if tzinfo else stamp
    return None


def _split_header_and_table(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    """Peel the leading '<Key>: <Value>' metadata lines off the data table."""
    header: dict[str, str] = {}
    index = 0
    for index, line in enumerate(lines):  # noqa: B007
        fields = line.split("\t")
        while fields and not fields[-1].strip():
            fields.pop()
        if not fields:
            continue
        if not fields[0].strip().endswith(":") or len(fields) > 3:
            break
        key = fields[0].strip().rstrip(":").strip()
        value = ""
        for candidate in reversed(fields[1:]):
            if candidate.strip():
                value = candidate.strip()
                break
        if key:
            header[key] = value
    else:
        index = len(lines)
    return header, lines[index:]


def _classify_columns(columns: list[str]) -> dict[str, Any]:
    """Map header names to roles; see the module docstring for the rules."""
    roles: dict[str, Any] = {
        "timestamp": None,
        "sample_id": None,
        "sample_name": None,
        "location": None,
        "analyst": None,
        "concentration": None,
        "concentration_unit": None,
        "absorbance": {},  # column index -> wavelength nm
        "spectrum": {},  # column index -> wavelength nm
        "other": [],  # column indices kept as vendor extras
    }
    for idx, raw_name in enumerate(columns):
        name = raw_name.strip()
        lowered = name.lower()
        if lowered in ("date & time", "date and time", "date") and (
            roles["timestamp"] is None
        ):
            roles["timestamp"] = idx
        elif lowered in ("sample id", "sample_id", "uid") and roles["sample_id"] is None:
            roles["sample_id"] = idx
        elif lowered in ("sample name", "sample") and roles["sample_name"] is None:
            roles["sample_name"] = idx
        elif lowered == "location" and roles["location"] is None:
            roles["location"] = idx
        elif lowered in ("username", "user name") and roles["analyst"] is None:
            roles["analyst"] = idx
        elif lowered in _CONCENTRATION_UNITS and roles["concentration"] is None:
            roles["concentration"] = idx
            roles["concentration_unit"] = name
        elif match := _ABSORBANCE_COL_RE.match(lowered):
            wavelength = _to_float(match.group(1))
            if wavelength is None:
                roles["other"].append(idx)
            else:
                roles["absorbance"][idx] = wavelength
        elif _NUMBER_RE.match(lowered):
            wavelength = _to_float(name)
            if wavelength is None:
                roles["other"].append(idx)
            else:
                roles["spectrum"][idx] = wavelength
        else:
            roles["other"].append(idx)
    return roles


def _cell(fields: list[str], idx: int | None) -> str | None:
    if idx is None or idx >= len(fields):
        return None
    value = fields[idx].strip()
    return value or None


class _GroupBuilder:
    """Accumulates Series into groups keyed by (wavelength, timestamp).

    Opens an additional group when a `location` would repeat inside one, since
    Series.location has to identify the series within its group.
    """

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


def parse_nanodrop_eight_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a NanoDrop Eight .txt/.tsv export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text = raw.decode("utf-8-sig", errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("NanoDrop Eight export is empty.")

    header, table = _split_header_and_table(lines)
    if len(table) < 2:
        raise ValueError(
            "No NanoDrop Eight data table found (need a column-header line "
            "followed by at least one sample row)."
        )

    columns = [c.strip() for c in table[0].split("\t")]
    roles = _classify_columns(columns)
    if not roles["absorbance"] and not roles["spectrum"]:
        raise ValueError(
            "NanoDrop Eight export contains no absorbance columns: expected "
            "'A<wavelength>' report columns and/or numeric spectrum columns, "
            f"got {columns[:12]!r}"
        )

    spectrum_axis = [roles["spectrum"][i] for i in sorted(roles["spectrum"])]
    spectrum_cols = sorted(roles["spectrum"])

    endpoints = _GroupBuilder()
    spectra = _GroupBuilder()
    derived: list[dict[str, Any]] = []
    row_analysts: list[str] = []
    timestamps: list[dt.datetime] = []
    rows_without_absorbance = 0

    for row_index, line in enumerate(table[1:], start=1):
        fields = line.split("\t")
        stamp = _parse_timestamp(_cell(fields, roles["timestamp"]))
        if stamp is not None:
            timestamps.append(stamp)

        sample_id = _cell(fields, roles["sample_id"])
        sample_name = _cell(fields, roles["sample_name"])
        location = (
            _cell(fields, roles["location"])
            or sample_name
            or sample_id
            or f"record {row_index}"
        )
        if analyst := _cell(fields, roles["analyst"]):
            row_analysts.append(analyst)

        stamp_key = stamp.isoformat() if stamp else None
        n_values = 0

        for col_index, wavelength in sorted(
            roles["absorbance"].items(), key=lambda kv: kv[1]
        ):
            value = _to_float(_cell(fields, col_index))
            if value is None:
                continue
            n_values += 1
            endpoints.add(
                ("endpoint", wavelength, stamp_key),
                Series(
                    location=location, value=value, sample_identifier=sample_id
                ),
                wavelength=wavelength,
                measurement_time=stamp,
            )

        if spectrum_cols:
            values = [_to_float(_cell(fields, i)) for i in spectrum_cols]
            if any(v is not None for v in values):
                n_values += 1
                spectra.add(
                    ("spectrum", stamp_key),
                    Series(
                        location=location, values=values, sample_identifier=sample_id
                    ),
                    measurement_time=stamp,
                )

        if n_values == 0:
            rows_without_absorbance += 1

        record: dict[str, Any] = {
            "location": location,
            "sample_identifier": sample_id,
            "sample_name": sample_name,
            "measurement_time": stamp.isoformat() if stamp else None,
        }
        if roles["concentration"] is not None:
            record["mass_concentration"] = {
                "value": _to_float(_cell(fields, roles["concentration"])),
                "unit": roles["concentration_unit"],
            }
        for col_index in roles["other"]:
            name = columns[col_index] if col_index < len(columns) else str(col_index)
            record[name] = _cell(fields, col_index)
        derived.append(record)

    groups: list[MeasurementGroup] = []
    for meta, series in endpoints.groups():
        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                    detector_wavelength=Quantity(value=meta["wavelength"], unit="nm"),
                ),
                measure_unit="AU",
                series=series,
                measurement_time=meta["measurement_time"],
            )
        )
    for meta, series in spectra.groups():
        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                ),
                measure_unit="AU",
                domain=Domain(name="wavelength", unit="nm", values=spectrum_axis),
                series=series,
                measurement_time=meta["measurement_time"],
            )
        )

    if not groups:
        raise ValueError(
            "NanoDrop Eight export has absorbance columns but no numeric "
            "absorbance values in any sample row."
        )

    application = None
    serial_number = None
    analyst = None
    passthrough: dict[str, Any] = {}
    for key, value in header.items():
        lowered = key.lower()
        if lowered == "application":
            application = value
        elif lowered in ("serial number", "serial no", "serialnumber"):
            serial_number = value
        elif lowered == "user name":
            analyst = value
        else:
            passthrough[key] = value
    if analyst is None and row_analysts:
        analyst = row_analysts[0]

    experiment_type = (
        ExperimentType.SPECTRUM if spectrum_cols else ExperimentType.ENDPOINT
    )

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=file_name.rsplit(".", 1)[-1].lower()
            if "." in file_name
            else None,
            encoding="utf-8",
        ),
        software=SoftwareMetadata(software_name="NanoDrop Eight Software"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number="NanoDrop Eight",
            equipment_serial_number=serial_number,
            device_type="micro-volume UV-Vis spectrophotometer",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=experiment_type,
            protocol_name=application,
            analyst=analyst,
            measurement_time=min(timestamps) if timestamps else None,
            container_type="pedestal",
        ),
        custom_info={
            "application": application,
            "container_type_source": (
                "instrument-intrinsic (NanoDrop Eight reads pedestals); the "
                "export does not state a vessel type"
            ),
            "decimal_separator": "," if "," in table[0] else ".",
            "spectrum_points": len(spectrum_axis) or None,
            "spectrum_range_nm": (
                [spectrum_axis[0], spectrum_axis[-1]] if spectrum_axis else None
            ),
            "sample_rows": len(table) - 1,
            "rows_without_absorbance": rows_without_absorbance,
            "derived_results": derived,
            "derived_results_note": (
                "mass concentration, A260/A280, A260/A230 and unrecognised "
                "vendor columns are calculated results, not photometric "
                "measurements, and are kept here rather than as series"
            ),
            **passthrough,
        },
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
