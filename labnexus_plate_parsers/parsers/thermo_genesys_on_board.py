r"""Parser: Thermo Fisher GENESYS on-board software csv export.

Converts to UnifiedPlateReaderOutput. This is the export written by the
software running ON the instrument (observed from a GENESYS 150-class
UV-Vis), as opposed to the PC application VISIONlite. Cuvette instrument, so
plate layout fields stay None.

Relationship to the VISIONlite export
-------------------------------------
The two formats are structurally the SAME table, which is why they are
documented and mapped the same way here - but this module is deliberately
self-contained (the parser contract forbids importing another parser module),
and it differs from the VISIONlite module in three respects that matter:

  * the sample-label column is spelled ``Well Position``, not ``Sample Name``;
  * the absorbance column is spelled ``Absorbance`` with NO wavelength, so
    ``device_control.detector_wavelength`` is None rather than a number;
  * ``software.software_name`` is the on-board software, and no VISIONlite
    version applies.

File format
-----------
Encoding   UTF-16 little-endian WITH BOM (``FF FE``) in the observed file;
           UTF-16 BE and UTF-8 (with or without BOM) are also accepted, since
           the extension (``.csv``) does not distinguish them.
Delimiter  TAB in the observed file, despite the ``.csv`` extension. Sniffed
           per file from line 0: tab if present, else comma.
Newlines   CRLF.
Locale     '.' decimal separator.

Layout - TABLE SHAPE (the observed Fixed export)::

  Well Position<TAB>Absorbance<TAB>Result
  WD10369453 1<TAB>0.7373<TAB>0.7373
  WD10369454 1<TAB>0.75649<TAB>0.75649

  Well Position   sample/cell label. In the observed file it is a sample
                  barcode followed by the cell-changer position
                  (``WD10369453 1``), recorded verbatim - the export does not
                  separate the two, so this parser does not split them.
  Absorbance      absorbance, wavelength not stated
  <w> nm   [A]    absorbance at a stated wavelength (alternative spelling,
                  same as the VISIONlite Fixed export)
  A<w>            another spelling of the same
  Dilution factor / Ordinate [A] / Concentration [<unit>] / Error
                  Quant-style columns; presence of ``Dilution factor`` marks a
                  Quant run
  Result          the software's computed result - derived, not photometric
                  (in the observed Fixed file it merely restates Absorbance)

Layout - HEADER SHAPE. A leading metadata line of comma-separated fields
(file name, sample/cell name, analyst, measurement time, then unlabelled
fields) followed by ``nm,A`` and a wavelength/absorbance trace. This shape is
handled identically to the VISIONlite scan export. NOTE: no GENESYS on-board
file of this shape exists in the test corpus, so the handling is inferred from
the shared layout and is NOT verified against ground truth; a ``min`` abscissa
(kinetic/Rate) is rejected.

Read modes supported:   Fixed (verified), Quant (inferred from the shared
                        column layout), Scan (inferred, see above).
Read modes NOT supported: kinetic/Rate (``min`` abscissa) and a truncated
                        metadata header with fewer than 4 fields - both raise
                        ValueError.

Schema mapping
--------------
* measure_unit "AU" (columns are labelled ``Absorbance`` / ``[A]`` / ``A``).
* Table shape -> ``domain=None``, one MeasurementGroup per absorbance column,
  one scalar ``Series`` per row. Header shape -> one group with
  ``Domain(name="wavelength", unit="nm")``.
* Series.location = the ``Well Position`` cell verbatim; also copied to
  ``sample_identifier``.
* ``Result``, ``Concentration [...]``, ``Error``, ``Dilution factor`` ->
  ``custom_info["derived_results"]``.
* No timestamp exists in the table-shape export, so
  ``experiment.measurement_time`` stays None (the file name may contain a
  date, but a file name is not instrument data and is not parsed for one).
* container_type left None: the export states no vessel type, and the
  ``Well Position`` wording does not establish one.
* device.model_number left None: the file body never names the instrument.
  The corpus file NAME begins ``Genesys150_``, which is recorded as-is in
  ``metadata.file.file_name`` but not promoted to a model number.

Specification sources:
  The layout above was reverse-engineered from the single raw corpus file
  ``Genesys150_ExampleFile_Fixed_10_2_2024_1_57_42_PM.csv`` (UTF-16 LE,
  tab-separated) together with the VISIONlite corpus files, which share the
  table and header shapes. No vendor document consulted this session
  documents this export's field order.
  * "ThermoFisher Scientific, VISIONlite Configuration Guide", Benchling
    Connect documentation (retrieved this session) - describes the
    Fixed/Quant/Scan csv table shapes this export shares, and that kinetic
    exports are unsupported -
    https://help.benchling.com/hc/en-us/articles/31123523161613-ThermoFisher-Scientific-VISIONlite-Configuration-Guide
  * Benchling allotropy ``thermo_fisher_genesys_on_board`` parser (MIT),
    supplied with this corpus and read as format documentation only - it
    reuses the VISIONlite reader verbatim, which is the evidence that the two
    formats are one layout - plus its sibling ``*.json`` ASM document used as
    ground truth for the 28 absorbance values and sample labels.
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

_SOFTWARE_NAME = "GENESYS on-board software"
_SAMPLE_COLS = ("well position", "sample name", "sample id")
_WAVELENGTH_COL_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*nm\s*\[a\]$")
_A_PREFIX_COL_RE = re.compile(r"^a(\d+(?:\.\d+)?)$")
_UNWAVELENGTHED_COLS = ("absorbance", "ordinate [a]", "ordinate")
_CONCENTRATION_COL_RE = re.compile(r"^concentration\s*\[(.*)\]$")
_HEADER_FIELD_COUNT = 4
_TIMESTAMP_FORMATS = (
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
)


def _decode(raw: bytes) -> tuple[str, str]:
    if raw[:2] == b"\xff\xfe":
        return raw[2:].decode("utf-16-le", errors="replace"), "utf-16-le"
    if raw[:2] == b"\xfe\xff":
        return raw[2:].decode("utf-16-be", errors="replace"), "utf-16-be"
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8", errors="replace"), "utf-8"
    return raw.decode("utf-8", errors="replace"), "utf-8"


def _to_float(text: str | None) -> float | None:
    if text is None:
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return None if value != value else value


def _parse_timestamp(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return dt.datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    return None


def _metadata(
    file_name: str,
    encoding: str,
    mode: str,
    experiment_type: ExperimentType,
    analyst: str | None,
    stamp: dt.datetime | None,
    custom: dict[str, Any],
) -> InstrumentMetadata:
    return InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=file_name.rsplit(".", 1)[-1].lower()
            if "." in file_name
            else None,
            encoding=encoding,
        ),
        software=SoftwareMetadata(software_name=_SOFTWARE_NAME),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number=None,
            device_type="UV-Vis spectrophotometer",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=experiment_type,
            protocol_name=mode,
            analyst=analyst,
            measurement_time=stamp,
        ),
        custom_info={"application": mode, **custom},
    )


def _parse_table_shape(
    lines: list[str],
    delimiter: str,
    file_name: str,
    encoding: str,
) -> UnifiedPlateReaderOutput:
    columns = [c.strip() for c in lines[0].split(delimiter)]
    lowered = [c.lower() for c in columns]
    idx_sample = next((i for i, c in enumerate(lowered) if c in _SAMPLE_COLS), None)

    absorbance_cols: dict[int, float | None] = {}
    derived_cols: set[int] = set()
    for idx, name in enumerate(lowered):
        if idx == idx_sample or not name:
            continue
        if match := _WAVELENGTH_COL_RE.match(name):
            absorbance_cols[idx] = float(match.group(1))
        elif match := _A_PREFIX_COL_RE.match(name):
            absorbance_cols[idx] = float(match.group(1))
        elif name in _UNWAVELENGTHED_COLS:
            absorbance_cols[idx] = None
        else:
            derived_cols.add(idx)

    if not absorbance_cols:
        raise ValueError(
            "GENESYS on-board table export exposes no absorbance column: "
            "expected 'Absorbance', '<wavelength> nm   [A]', 'A<wavelength>' "
            f"or 'Ordinate [A]', got {columns!r}"
        )

    mode = "Quant" if "dilution factor" in lowered else "Fixed"
    concentration_unit = next(
        (
            match.group(1)
            for c in lowered
            if (match := _CONCENTRATION_COL_RE.match(c))
        ),
        None,
    )

    series_by_col: dict[int, list[Series]] = {i: [] for i in absorbance_cols}
    seen: dict[int, set[str]] = {i: set() for i in absorbance_cols}
    derived: list[dict[str, Any]] = []

    for row_index, line in enumerate(lines[1:], start=1):
        fields = [f.strip() for f in line.split(delimiter)]
        sample = (
            fields[idx_sample]
            if idx_sample is not None and idx_sample < len(fields)
            else ""
        )
        location = sample or f"record {row_index}"
        for col_index in absorbance_cols:
            value = _to_float(fields[col_index] if col_index < len(fields) else None)
            if value is None:
                continue
            if location in seen[col_index]:
                raise ValueError(
                    "GENESYS on-board export repeats the sample label "
                    f"{location!r} in column {columns[col_index]!r}; series "
                    "locations must be unique within a group."
                )
            seen[col_index].add(location)
            series_by_col[col_index].append(
                Series(location=location, value=value, sample_identifier=sample or None)
            )
        record: dict[str, Any] = {"location": location}
        for col_index in sorted(derived_cols):
            if col_index < len(fields) and fields[col_index]:
                record[columns[col_index]] = fields[col_index]
        if len(record) > 1:
            derived.append(record)

    groups = [
        MeasurementGroup(
            device_control=DeviceControl(
                measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
                detector_wavelength=(
                    Quantity(value=wavelength, unit="nm")
                    if wavelength is not None
                    else None
                ),
            ),
            measure_unit="AU",
            series=series_by_col[col_index],
            analytical_method_identifier=columns[col_index],
        )
        for col_index, wavelength in sorted(
            absorbance_cols.items(), key=lambda kv: (kv[1] is None, kv[1] or 0)
        )
        if series_by_col[col_index]
    ]
    if not groups:
        raise ValueError(
            "GENESYS on-board export has absorbance columns but no numeric "
            "values in any row."
        )

    metadata = _metadata(
        file_name=file_name,
        encoding=encoding,
        mode=mode,
        experiment_type=ExperimentType.ENDPOINT,
        analyst=None,
        stamp=None,
        custom={
            "field_delimiter": "tab" if delimiter == "\t" else "comma",
            "sample_rows": len(lines) - 1,
            "absorbance_columns": [columns[i] for i in sorted(absorbance_cols)],
            "concentration_unit": concentration_unit,
            "detector_wavelength_note": (
                "the 'Absorbance' column states no wavelength, so "
                "device_control.detector_wavelength is left None"
            )
            if None in absorbance_cols.values()
            else None,
            "measurement_time_note": (
                "this export carries no date or time field; left None rather "
                "than defaulted or taken from the file name"
            ),
            "derived_results": derived,
            "derived_results_note": (
                "'Result', 'Concentration [...]', 'Error' and 'Dilution "
                "factor' are software outputs or settings, not photometric "
                "series"
            ),
        },
    )
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def _parse_header_shape(
    lines: list[str],
    file_name: str,
    encoding: str,
) -> UnifiedPlateReaderOutput:
    header_fields = [f.strip() for f in lines[0].split(",")]
    if len(header_fields) < _HEADER_FIELD_COUNT:
        raise ValueError(
            "GENESYS on-board header line has "
            f"{len(header_fields)} comma-separated fields ({header_fields!r}); "
            f"at least {_HEADER_FIELD_COUNT} are required (file name, sample "
            "name, analyst, measurement time). This export is truncated and is "
            "not supported."
        )
    if len(lines) < 3:
        raise ValueError(
            "GENESYS on-board scan export has a header but no data rows after "
            "the axis line."
        )
    axis_delimiter = "\t" if "\t" in lines[1] else ","
    axis_columns = [c.strip().lower() for c in lines[1].split(axis_delimiter)]
    if axis_columns[0] != "nm":
        raise ValueError(
            f"GENESYS on-board export declares the abscissa as "
            f"{axis_columns[0]!r}; only 'nm' (Scan) is supported. A 'min' "
            "abscissa is a kinetic export, which this parser does not support."
        )

    wavelengths: list[float] = []
    values: list[float | None] = []
    for line in lines[2:]:
        fields = [f.strip() for f in line.split(axis_delimiter)]
        wavelength = _to_float(fields[0] if fields else None)
        if wavelength is None:
            continue
        wavelengths.append(wavelength)
        values.append(_to_float(fields[1] if len(fields) > 1 else None))
    if not wavelengths:
        raise ValueError("GENESYS on-board scan export contains no wavelength rows.")

    sample_name = header_fields[1] or None
    stamp = _parse_timestamp(header_fields[3])
    groups = [
        MeasurementGroup(
            device_control=DeviceControl(
                measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
            ),
            measure_unit="AU",
            domain=Domain(name="wavelength", unit="nm", values=wavelengths),
            series=[
                Series(
                    location=sample_name or "record 1",
                    values=values,
                    sample_identifier=sample_name,
                )
            ],
            measurement_time=stamp,
        )
    ]
    metadata = _metadata(
        file_name=file_name,
        encoding=encoding,
        mode="Scan",
        experiment_type=ExperimentType.SPECTRUM,
        analyst=header_fields[2] or None,
        stamp=stamp,
        custom={
            "source_file_name": header_fields[0] or None,
            "unlabelled_header_fields": {
                f"field_{i}": header_fields[i]
                for i in range(4, len(header_fields))
                if header_fields[i]
            }
            or None,
            "unlabelled_header_fields_note": (
                "header fields beyond position 3 are not named by the export "
                "and are not mapped to device metadata"
            ),
            "spectrum_points": len(wavelengths),
            "spectrum_range_nm": [wavelengths[0], wavelengths[-1]],
            "verification_note": (
                "no GENESYS on-board scan export was available in the test "
                "corpus; this shape is handled per the identical VISIONlite "
                "scan layout and is unverified against ground truth"
            ),
        },
    )
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def parse_genesys_on_board_file(
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a GENESYS on-board .csv export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text, encoding = _decode(raw)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("GENESYS on-board export is empty.")

    first = lines[0].lower()
    if any(name in first for name in _SAMPLE_COLS):
        if len(lines) < 2:
            raise ValueError(
                "GENESYS on-board table export has a column header but no "
                "data rows."
            )
        delimiter = "\t" if "\t" in lines[0] else ","
        return _parse_table_shape(lines, delimiter, file_name, encoding)
    return _parse_header_shape(lines, file_name, encoding)
