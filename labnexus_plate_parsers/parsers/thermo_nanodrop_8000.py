r"""Parser: Thermo Fisher NanoDrop 8000 (NanoDrop 8000 software) txt export.

Converts to UnifiedPlateReaderOutput. The NanoDrop 8000 is an 8-channel
micro-volume PEDESTAL spectrophotometer, so plate layout fields stay None and
the pedestal/well address goes in ``Series.location``.

File format
-----------
Encoding   ASCII / Windows-1252 in practice; decoded as latin-1 so no byte can
           fail. No BOM observed.
Delimiter  TAB. Extension ``.txt``.
Newlines   CRLF.
Locale     '.' decimal separator. Numbers may be plain (``0.185``) or in
           scientific notation with an explicit sign on the exponent
           (``2.500E+1``, ``1.000E+0``). ``NaN`` appears as a literal cell
           value in calculated columns and is treated as "not reported".
Headers    Column names carry TRAILING SPACES in the export (``"Well "``,
           ``"Date "``, ``"conc. "``); every name is trimmed before matching,
           and matching is case-insensitive because capitalisation varies
           between software builds (``conc.``/``Conc.``, ``units``/``Units``).

Layout. This is the "Report Table Only" / "Report & Standards Tables" export
produced from the NanoDrop 8000 Data Viewer:

  line 0        column header (tab separated)
  lines 1..n    one row per sample read
  (blank line)                     <- only in the Report & Standards export
  standards header + rows          <- standard-curve definition block

The optional trailing block is recognised by the blank separator line; parsing
of measurements stops there. Its header is the standard-curve table
(``Sample  ID | Curve Type | Ref conc | Ref Abs | Std 1 conc | ...``) and its
rows describe the calibration, not photometric readings, so they are not
emitted as series - only recorded in ``custom_info`` (see below).

Report columns (all optional; unrecognised ones are preserved verbatim):

  Plate ID   free-text plate/run label -> Series.well_plate_identifier context,
             kept in custom_info (the schema's Series has no plate field)
  Well       pedestal address, e.g. ``A1`` -> Series.location
  Sample ID  -> Series.sample_identifier
  User ID    analyst
  Date       ``M/D/YYYY``
  Time       ``h:MM AM/PM``
  conc.      mass concentration (derived)
  units      the unit of ``conc.``, e.g. ``ng/ul``, ``mg/ml``
  NA Type    nucleic-acid application, e.g. ``DNA-50`` -> protocol name

Absorbance columns come in two mutually compatible styles; both are read:

  a) fixed names   ``A230`` ``A260`` ``A280`` ``A280 10mm``
                   -> wavelength from the digits. The ``10mm`` suffix states
                      the 10 mm-equivalent pathlength and is mapped to
                      device_control.pathlength = 10 mm.
  b) indexed pairs ``nm 1``/``Abs 1``, ``nm 2``/``Abs 2``, ...
                   -> wavelength from the ``nm <i>`` cell (per row), absorbance
                      from the matching ``Abs <i>`` cell. Unused pairs are
                      blank and skipped.

Derived / instrument-setting columns (never emitted as series):
  ``260/280`` ``260/230`` (purity ratios), ``E 1%``,
  ``Ext. Coeff x10e3``, ``Ext.C. (L/(mol*cm))``, ``Mol. Wt. kDa``,
  ``M.W. (g/mol)``, ``Factor``, ``Conc. Factor (ng/ul)``,
  ``Cursor Pos.``/``Cursor nm`` + ``Cursor abs.`` (the wavelength the on-screen
  cursor sits at and its absorbance - a restatement of one of the columns
  above), ``Formula Name <i>``/``Formula <i>``/``Formula Value <i>``
  (user-defined arithmetic), and ``340 raw``.

  ``340 raw`` is deliberately NOT mapped as a measurement: it is the
  uncorrected raw reading at 340 nm used for baseline correction, and the
  export does not state how it relates to the (corrected) A260/A280 columns.
  Emitting it as a peer absorbance series would silently mix corrected and
  uncorrected values, so its value is preserved in custom_info instead.

Schema mapping
--------------
* Read mode: fixed-wavelength absorbance, endpoint only. This export carries
  no spectrum and no kinetic axis (full spectra live in the ``.nd8`` binary
  full report, which this parser does not read).
* measure_unit "AU"; the file gives absorbance with no unit prefix.
* One MeasurementGroup per (detector wavelength, row timestamp): rows sharing
  a wavelength and timestamp collapse into one columnar group, distinct
  timestamps keep their own group so per-sample times survive. A group is
  split again if a location would repeat inside it.
* ``domain=None``, scalar ``Series.value`` (endpoint).
* Series.location precedence: ``Well``, else ``Sample ID``, else
  ``record <n>`` (1-based row position - a positional fallback used only when
  the export reports no well, as in the mRNA-style files).
* container_type "pedestal" (instrument-intrinsic, not stated in the file;
  flagged in custom_info).

Specification sources:
  The column layout above (trailing-space header names, the two absorbance
  column styles, the blank-line-separated standards block, the derived-column
  inventory and the ``M/D/YYYY`` + ``h:MM AM/PM`` split timestamp) was
  reverse-engineered from the raw corpus files
  ``Thermo_NanoDrop_8000_example01.txt`` .. ``example04.txt`` and
  ``Thermo_NanoDrop_mRNA.txt`` (the ``nm <i>``/``Abs <i>`` style). No vendor
  document consulted this session specifies the report columns field by field;
  in particular the names "Report Table Only" / "Report & Standards Tables"
  are taken from the Benchling guide below, not from a Thermo manual.
  * "ThermoFisher Scientific, NanoDrop 8000 Configuration Guide", Benchling
    Connect documentation (retrieved this session) - enumerates the export
    choices offered by the NanoDrop 8000 Data Viewer and identifies the
    tab-separated report table as the machine-readable one -
    https://help.benchling.com/hc/en-us/articles/29520721074061-ThermoFisher-Scientific-NanoDrop-8000-Configuration-Guide
  * Benchling allotropy ``thermo_fisher_nanodrop_8000`` parser (MIT), supplied
    with this corpus and read as format documentation only, plus its sibling
    ``*.json`` ASM documents used as ground truth for absorbance values,
    wavelengths, well addresses and timestamps.
"""

from __future__ import annotations

import datetime as dt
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
    Quantity,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_FIXED_ABS_RE = re.compile(r"^a(\d{3})(?:\s+(\d+)\s*mm)?$")
_NM_INDEX_RE = re.compile(r"^nm\s*(\d+)$")
_ABS_INDEX_RE = re.compile(r"^abs\s*(\d+)$")

_DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d")
_TIME_FORMATS = ("%I:%M %p", "%I:%M:%S %p", "%H:%M:%S", "%H:%M")

_STANDARDS_MARKERS = ("curve type", "std 1 conc", "ref conc")


def _to_float(text: str | None) -> float | None:
    """'' / 'NaN' -> None; '2.500E+1' -> 25.0."""
    if text is None:
        return None
    cleaned = text.strip()
    if not cleaned or cleaned.lower() in ("nan", "n/a", "na", "-"):
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return None if value != value else value  # drop NaN


def _parse_datetime(date_text: str | None, time_text: str | None) -> dt.datetime | None:
    """Combine the separate Date and Time columns; None if unparsable."""
    if not date_text:
        return None
    date_value: dt.date | None = None
    for fmt in _DATE_FORMATS:
        try:
            date_value = dt.datetime.strptime(date_text.strip(), fmt).date()
            break
        except ValueError:
            continue
    if date_value is None:
        return None
    if not time_text:
        return dt.datetime.combine(date_value, dt.time())
    for fmt in _TIME_FORMATS:
        try:
            time_value = dt.datetime.strptime(time_text.strip(), fmt).time()
        except ValueError:
            continue
        return dt.datetime.combine(date_value, time_value)
    return dt.datetime.combine(date_value, dt.time())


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


def parse_nanodrop_8000_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a NanoDrop 8000 .txt report export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text = raw.decode("latin-1", errors="replace")
    all_lines = text.splitlines()
    if not all_lines:
        raise ValueError("NanoDrop 8000 export is empty.")

    # First block only: stop at the blank separator that precedes the optional
    # standard-curve table.
    block: list[str] = []
    trailing: list[str] = []
    in_trailing = False
    for line in all_lines:
        if not in_trailing and not line.strip():
            in_trailing = True
            continue
        (trailing if in_trailing else block).append(line)
    if len(block) < 2:
        raise ValueError(
            "No NanoDrop 8000 report table found (need a column-header line "
            "followed by at least one sample row)."
        )

    columns = [c.strip() for c in block[0].split("\t")]
    lowered = [c.lower() for c in columns]

    by_name: dict[str, int] = {}
    for idx, name in enumerate(lowered):
        by_name.setdefault(name, idx)

    def col(*names: str) -> int | None:
        for name in names:
            if name in by_name:
                return by_name[name]
        return None

    idx_well = col("well")
    idx_sample = col("sample id", "sample")
    idx_plate = col("plate id")
    idx_user = col("user id", "username", "user name")
    idx_date = col("date")
    idx_time = col("time")
    idx_conc = col("conc.", "conc", "concentration")
    idx_units = col("units", "unit")
    idx_natype = col("na type")

    fixed_abs: dict[int, tuple[float, float | None]] = {}
    nm_pairs: dict[str, dict[str, int]] = {}
    consumed: set[int] = set()
    for idx, name in enumerate(lowered):
        if match := _FIXED_ABS_RE.match(name):
            fixed_abs[idx] = (float(match.group(1)), float(match.group(2)) if match.group(2) else None)
            consumed.add(idx)
        elif match := _NM_INDEX_RE.match(name):
            nm_pairs.setdefault(match.group(1), {})["nm"] = idx
            consumed.add(idx)
        elif match := _ABS_INDEX_RE.match(name):
            nm_pairs.setdefault(match.group(1), {})["abs"] = idx
            consumed.add(idx)
    nm_pairs = {k: v for k, v in nm_pairs.items() if "nm" in v and "abs" in v}

    if not fixed_abs and not nm_pairs:
        raise ValueError(
            "NanoDrop 8000 export exposes no absorbance columns: expected "
            "'A<wavelength>' columns or 'nm <i>'/'Abs <i>' pairs, got "
            f"{columns!r}"
        )

    for idx in (
        idx_well,
        idx_sample,
        idx_plate,
        idx_user,
        idx_date,
        idx_time,
        idx_conc,
        idx_units,
        idx_natype,
    ):
        if idx is not None:
            consumed.add(idx)

    def cell(fields: list[str], idx: int | None) -> str | None:
        if idx is None or idx >= len(fields):
            return None
        value = fields[idx].strip()
        return value or None

    builder = _GroupBuilder()
    derived: list[dict[str, Any]] = []
    timestamps: list[dt.datetime] = []
    analysts: list[str] = []
    plate_ids: list[str] = []
    na_types: list[str] = []
    rows_without_absorbance = 0

    for row_index, line in enumerate(block[1:], start=1):
        if not line.strip():
            continue
        fields = line.split("\t")
        stamp = _parse_datetime(cell(fields, idx_date), cell(fields, idx_time))
        if stamp is not None:
            timestamps.append(stamp)
        if analyst := cell(fields, idx_user):
            analysts.append(analyst)
        if plate_id := cell(fields, idx_plate):
            plate_ids.append(plate_id)
        if na_type := cell(fields, idx_natype):
            na_types.append(na_type)

        sample_id = cell(fields, idx_sample)
        location = cell(fields, idx_well) or sample_id or f"record {row_index}"
        stamp_key = stamp.isoformat() if stamp else None

        readings: list[tuple[float, float | None, float]] = []
        for col_index, (wavelength, pathlength) in sorted(
            fixed_abs.items(), key=lambda kv: kv[1][0]
        ):
            value = _to_float(cell(fields, col_index))
            if value is not None:
                readings.append((wavelength, pathlength, value))
        for pair in nm_pairs.values():
            wavelength = _to_float(cell(fields, pair["nm"]))
            value = _to_float(cell(fields, pair["abs"]))
            if wavelength is not None and value is not None:
                readings.append((wavelength, None, value))

        if not readings:
            rows_without_absorbance += 1
        for wavelength, pathlength, value in readings:
            builder.add(
                (wavelength, pathlength, stamp_key),
                Series(location=location, value=value, sample_identifier=sample_id),
                wavelength=wavelength,
                pathlength=pathlength,
                measurement_time=stamp,
            )

        record: dict[str, Any] = {
            "location": location,
            "sample_identifier": sample_id,
            "well_plate_identifier": cell(fields, idx_plate),
            "measurement_time": stamp_key,
        }
        conc = _to_float(cell(fields, idx_conc))
        if conc is not None or idx_conc is not None:
            record["mass_concentration"] = {
                "value": conc,
                "unit": cell(fields, idx_units),
            }
        for idx, name in enumerate(columns):
            if idx in consumed:
                continue
            record[name] = cell(fields, idx)
        derived.append(record)

    groups: list[MeasurementGroup] = []
    for meta, series in builder.groups():
        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                    detector_wavelength=Quantity(value=meta["wavelength"], unit="nm"),
                    pathlength=(
                        Quantity(value=meta["pathlength"], unit="mm")
                        if meta["pathlength"] is not None
                        else None
                    ),
                ),
                measure_unit="AU",
                series=series,
                measurement_time=meta["measurement_time"],
            )
        )

    if not groups:
        raise ValueError(
            "NanoDrop 8000 export has absorbance columns but no numeric "
            "absorbance values in any sample row."
        )

    standards_block: list[str] = []
    if trailing and any(
        marker in trailing[0].lower() for marker in _STANDARDS_MARKERS
    ):
        standards_block = trailing

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format="txt",
            encoding="latin-1",
        ),
        software=SoftwareMetadata(software_name="NanoDrop 8000"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number="NanoDrop 8000",
            device_type="micro-volume UV-Vis spectrophotometer",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.ENDPOINT,
            experiment_identifier=plate_ids[0] if plate_ids else None,
            protocol_name=na_types[0] if na_types else None,
            analyst=analysts[0] if analysts else None,
            measurement_time=min(timestamps) if timestamps else None,
            container_type="pedestal",
        ),
        custom_info={
            "container_type_source": (
                "instrument-intrinsic (NanoDrop 8000 reads pedestals); the "
                "export does not state a vessel type"
            ),
            "sample_rows": len(block) - 1,
            "rows_without_absorbance": rows_without_absorbance,
            "standards_block_rows": len(standards_block) - 1
            if standards_block
            else 0,
            "standards_block_note": (
                "the 'Report & Standards Tables' export appends a "
                "standard-curve definition table after a blank line; it "
                "describes the calibration, not photometric readings, and is "
                "not emitted as series"
            )
            if standards_block
            else None,
            "derived_results": derived,
            "derived_results_note": (
                "mass concentration, purity ratios, extinction coefficients, "
                "cursor position, user formulas and '340 raw' are calculated "
                "or setting values, not photometric series"
            ),
        },
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
