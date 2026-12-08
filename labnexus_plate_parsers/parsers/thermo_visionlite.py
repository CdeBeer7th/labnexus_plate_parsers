r"""Parser: Thermo Fisher VISIONlite (v1-v5) csv export.

Converts to UnifiedPlateReaderOutput. VISIONlite drives Thermo cuvette
spectrophotometers (Evolution / GENESYS families), so plate layout fields stay
None and the cell/sample label goes in ``Series.location``.

File format
-----------
Encoding   ASCII/UTF-8, OR UTF-16 little-endian WITH a BOM (``FF FE``) - the
           same ``.csv`` extension is used for both, so the BOM is sniffed and
           UTF-16 LE/BE are decoded accordingly.
Delimiter  comma OR tab, decided per file from the first line: tab if the
           first line contains a tab, else comma. (The extension is always
           ``.csv`` even for the tab-separated variant.)
Newlines   CRLF, sometimes LF.
Locale     '.' decimal separator in all observed files; data cells are often
           written with a leading space (``", 0.027"``) and are trimmed.

VISIONlite writes one of two shapes, depending on the application module:

A) TABLE SHAPE - Fixed and Quant applications. No metadata header; line 0 is
   the column header and every later line is one sample::

     Sample Name,500 nm   [A],280 nm   [A],Result
     1,0.027, 0.029, 0.027

   Recognised by the presence of ``Sample Name`` / ``Sample name`` /
   ``Well Position`` in line 0.

   Columns:
     Sample Name / Sample name / Well Position   sample or cell label
     ``<wavelength> nm   [A]``   absorbance at that wavelength (note the
                                 multiple spaces before ``[A]``)
     ``A<wavelength>``           alternative spelling of the same thing
     Absorbance                  absorbance with NO wavelength stated
     Ordinate [A]                Quant only: the absorbance the calibration was
                                 evaluated at (wavelength not stated in the file)
     Dilution factor             Quant only - presence of this column is what
                                 distinguishes Quant from Fixed
     Concentration [<unit>]      Quant only, derived; unit inside the brackets
     Error                       Quant only, derived
     Result                      derived: the application's computed result
                                 (for a single-wavelength Fixed run it simply
                                 restates the absorbance)

B) HEADER + AXIS SHAPE - Scan and Rate applications. Line 0 is a metadata
   header of comma-separated fields, line 1 names the two data columns, and
   the rest is the trace::

     scan_test.csv,x,AzureAD\JamesLeinas,10/7/2024 11:09:36 AM,Evolution Demo,12345,1.00 Demo
     nm,A
     400,0.043

   Header fields by POSITION (the file gives no field names):
     0  source file name as saved by VISIONlite
     1  sample / cell label (e.g. ``x``, ``Cell 2``)
     2  analyst (Windows account, e.g. ``AzureAD\JamesLeinas``)
     3  measurement time, ``M/D/YYYY h:MM:SS AM/PM``
     4-6 three further fields that the export does not label. In the observed
         files they read ``Evolution Demo``, ``12345``, ``1.00 Demo``, which is
         consistent with instrument label / serial number / software version,
         but nothing in the file and no vendor specification consulted this
         session confirms that, so they are NOT written into device metadata - they are preserved verbatim in
         ``custom_info["unlabelled_header_fields"]`` with their positions.

   Line 1 identifies the abscissa and so the read mode:
     ``nm,A``   -> SCAN: absorbance spectrum (supported)
     ``min,A``  -> RATE: kinetic absorbance trace (NOT supported, see below)

Read modes supported:   Fixed, Multi-wavelength Fixed, Quant, Scan.
Read modes NOT supported (both raise ValueError rather than emit a guess):
  * RATE / kinetic (``min,A``). The header names exactly ONE cell, so a
    multi-cell rate run cannot be represented faithfully, no reference
    document exists for the variant in the test corpus, and the corpus files
    themselves are filed as unsupported. Refusing is preferred over emitting
    a time axis whose cell association is unverified.
  * A header-shaped file with fewer than 4 comma-separated fields in line 0
    (a truncated header). Without field 3 there is no measurement time and
    field positions can no longer be trusted, so the file is rejected instead
    of being parsed with shifted fields.

Schema mapping
--------------
* measure_unit "AU": the column labels say ``[A]`` / ``A`` (absorbance units),
  never a milli-prefix.
* Fixed / Quant -> ``domain=None``, one MeasurementGroup per wavelength
  (the shared ``device_control.detector_wavelength`` is what differs), each
  holding one scalar ``Series`` per sample row. ``Absorbance`` and
  ``Ordinate [A]`` columns give a group with ``detector_wavelength=None``
  because the file does not state the wavelength.
* Scan -> a single MeasurementGroup with
  ``Domain(name="wavelength", unit="nm")`` and one Series.
* Series.location: the ``Sample Name``/``Well Position`` cell (table shape) or
  header field 1 (scan). These files carry no separate position column, so the
  sample label is the only per-series identifier available; it is also copied
  to ``sample_identifier``.
* ``Result``, ``Concentration [...]``, ``Error`` and ``Dilution factor`` are
  application outputs / settings, not photometric readings ->
  ``custom_info["derived_results"]``.
* container_type is left None: VISIONlite serves several instrument families
  and the export states no vessel type.
* Fixed/Quant exports carry NO timestamp at all, so
  ``experiment.measurement_time`` stays None (it is not defaulted to an epoch).

Specification sources:
  Both file shapes above, the delimiter and encoding variants, the column
  spellings and the POSITIONAL meaning of the scan header fields were
  reverse-engineered from the raw corpus files
  ``Thermo_VISIONlite_example_fixed.csv``,
  ``Thermo_VISIONlite_example_multiple_wavelengths_fixed.csv``,
  ``Fixed_with_Result_Multi.csv``, ``Fixed_tab_sep.csv`` (UTF-16 LE, tab
  separated), ``Thermo_VISIONlite_example_quant.csv``,
  ``Thermo_VISIONlite_example_scan.csv`` and the two rejected variants
  ``exclude/Thermo_VISIONlite_example_rate.csv`` and
  ``exclude/not_all_headers.csv``. No vendor document consulted this session
  documents the csv field order, so header fields 4-6 are left unmapped.
  * "ThermoFisher Scientific, VISIONlite Configuration Guide", Benchling
    Connect documentation (retrieved this session) - states that Fixed, Quant
    and Scan csv exports are supported and that kinetic (Rate) exports are
    not -
    https://help.benchling.com/hc/en-us/articles/31123523161613-ThermoFisher-Scientific-VISIONlite-Configuration-Guide
  * "VISIONlite Operator Manual", Thermo Fisher Scientific knowledge base.
    Only the search-result URL below was retrieved this session, not the
    document body; consulted for the application names, and no revision or
    publication identifier is asserted for it here -
    https://knowledge1.thermofisher.com/Molecular_Spectroscopy/Molecular_Spectroscopy_Software/VISION_Operator_Manuals/Rev_2.2_-_VISIONlite_Operator_Manual
  * VISIONlite product-specifications brochure, Thermo Fisher Scientific,
    search-result title "Product Specifications VISIONlite software gives you
    complete" (URL retrieved this session; cited by title only, no
    publication identifier asserted) - lists the application modules
    (Fixed, Scan, Rate, Quant, ...) whose names are used above -
    https://tools.thermofisher.com/content/sfs/brochures/D11026~.pdf
  * Benchling allotropy ``thermo_fisher_visionlite`` parser (MIT), supplied
    with this corpus and read as format documentation only, plus its sibling
    ``*.json`` ASM documents used as ground truth for absorbance values,
    wavelengths, sample names and timestamps.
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

_SAMPLE_COLS = ("sample name", "well position", "sample id")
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
    """Decode a VISIONlite csv, honouring a UTF-16 BOM. -> (text, encoding)."""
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
    raw = text.strip()
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return dt.datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _classify_wavelength_columns(
    columns: list[str],
) -> tuple[dict[int, float | None], set[int]]:
    """-> ({column index: wavelength or None}, {derived column indices})."""
    absorbance: dict[int, float | None] = {}
    derived: set[int] = set()
    for idx, raw_name in enumerate(columns):
        name = raw_name.strip().lower()
        if match := _WAVELENGTH_COL_RE.match(name):
            absorbance[idx] = float(match.group(1))
        elif match := _A_PREFIX_COL_RE.match(name):
            absorbance[idx] = float(match.group(1))
        elif name in _UNWAVELENGTHED_COLS:
            absorbance[idx] = None
        elif name:
            derived.add(idx)
    return absorbance, derived


def _build_metadata(
    file_name: str,
    encoding: str,
    delimiter: str,
    mode: str,
    experiment_type: ExperimentType,
    analyst: str | None,
    measurement_time: dt.datetime | None,
    custom: dict[str, Any],
    software_name: str,
    model_number: str | None,
) -> InstrumentMetadata:
    return InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=file_name.rsplit(".", 1)[-1].lower()
            if "." in file_name
            else None,
            encoding=encoding,
        ),
        software=SoftwareMetadata(software_name=software_name),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number=model_number,
            device_type="UV-Vis spectrophotometer",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=experiment_type,
            protocol_name=mode,
            analyst=analyst,
            measurement_time=measurement_time,
        ),
        custom_info={
            "visionlite_application": mode,
            "field_delimiter": "tab" if delimiter == "\t" else "comma",
            **custom,
        },
    )


def _parse_table_shape(  # noqa: C901, PLR0912
    lines: list[str],
    delimiter: str,
    file_name: str,
    encoding: str,
    software_name: str,
    model_number: str | None,
) -> UnifiedPlateReaderOutput:
    """Fixed / Quant: header row + one row per sample."""
    columns = [c.strip() for c in lines[0].split(delimiter)]
    lowered = [c.lower() for c in columns]
    idx_sample = next((i for i, c in enumerate(lowered) if c in _SAMPLE_COLS), None)

    absorbance_cols, derived_cols = _classify_wavelength_columns(columns)
    if idx_sample is not None:
        absorbance_cols.pop(idx_sample, None)
        derived_cols.discard(idx_sample)
    if not absorbance_cols:
        raise ValueError(
            "VISIONlite table export exposes no absorbance column: expected "
            "'<wavelength> nm   [A]', 'A<wavelength>', 'Absorbance' or "
            f"'Ordinate [A]', got {columns!r}"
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
    derived: list[dict[str, Any]] = []
    seen: dict[int, set[str]] = {i: set() for i in absorbance_cols}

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
                    "VISIONlite table export repeats the sample label "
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

    groups: list[MeasurementGroup] = []
    for col_index, wavelength in sorted(
        absorbance_cols.items(), key=lambda kv: (kv[1] is None, kv[1] or 0)
    ):
        if not series_by_col[col_index]:
            continue
        groups.append(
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
        )
    if not groups:
        raise ValueError(
            "VISIONlite table export has absorbance columns but no numeric "
            "values in any sample row."
        )

    metadata = _build_metadata(
        file_name=file_name,
        encoding=encoding,
        delimiter=delimiter,
        mode=mode,
        experiment_type=ExperimentType.ENDPOINT,
        analyst=None,
        measurement_time=None,
        custom={
            "sample_rows": len(lines) - 1,
            "absorbance_columns": [columns[i] for i in sorted(absorbance_cols)],
            "concentration_unit": concentration_unit,
            "measurement_time_note": (
                "Fixed/Quant exports carry no date or time field; left None "
                "rather than defaulted"
            ),
            "derived_results": derived,
            "derived_results_note": (
                "'Result', 'Concentration [...]', 'Error' and 'Dilution "
                "factor' are application outputs or settings, not photometric "
                "series"
            ),
        },
        software_name=software_name,
        model_number=model_number,
    )
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def _parse_header_shape(
    lines: list[str],
    file_name: str,
    encoding: str,
    software_name: str,
    model_number: str | None,
) -> UnifiedPlateReaderOutput:
    """Scan (supported) / Rate (rejected): metadata header + 2-column trace."""
    header_fields = [f.strip() for f in lines[0].split(",")]
    if len(header_fields) < _HEADER_FIELD_COUNT:
        raise ValueError(
            "VISIONlite header line has "
            f"{len(header_fields)} comma-separated fields "
            f"({header_fields!r}); at least {_HEADER_FIELD_COUNT} are required "
            "(file name, sample name, analyst, measurement time). This export "
            "is truncated and is not supported."
        )
    if len(lines) < 3:
        raise ValueError(
            "VISIONlite scan export has a header but no data rows after the "
            "axis line."
        )

    axis_delimiter = "\t" if "\t" in lines[1] else ","
    axis_columns = [c.strip().lower() for c in lines[1].split(axis_delimiter)]
    if axis_columns[0] != "nm":
        raise ValueError(
            f"VISIONlite export declares the abscissa as {axis_columns[0]!r}; "
            "only 'nm' (Scan) is supported. A 'min' abscissa is a Rate "
            "(kinetic) export, which this parser does not support."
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
        raise ValueError("VISIONlite scan export contains no wavelength rows.")

    sample_name = header_fields[1] or None
    location = sample_name or "record 1"
    analyst = header_fields[2] or None
    stamp = _parse_timestamp(header_fields[3])

    groups = [
        MeasurementGroup(
            device_control=DeviceControl(
                measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
            ),
            measure_unit="AU",
            domain=Domain(name="wavelength", unit="nm", values=wavelengths),
            series=[
                Series(location=location, values=values, sample_identifier=sample_name)
            ],
            measurement_time=stamp,
        )
    ]

    metadata = _build_metadata(
        file_name=file_name,
        encoding=encoding,
        delimiter=axis_delimiter,
        mode="Scan",
        experiment_type=ExperimentType.SPECTRUM,
        analyst=analyst,
        measurement_time=stamp,
        custom={
            "source_file_name": header_fields[0] or None,
            "unlabelled_header_fields": {
                f"field_{i}": header_fields[i]
                for i in range(4, len(header_fields))
                if header_fields[i]
            }
            or None,
            "unlabelled_header_fields_note": (
                "header fields beyond position 3 are not named by the export; "
                "they look like instrument label / serial number / software "
                "version but this is unconfirmed, so they are not mapped to "
                "device metadata"
            ),
            "spectrum_points": len(wavelengths),
            "spectrum_range_nm": [wavelengths[0], wavelengths[-1]],
            "measurement_time_raw": header_fields[3] or None,
        },
        software_name=software_name,
        model_number=model_number,
    )
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


def parse_visionlite_file(
    file: Any,
    file_name: str,
    software_name: str = "VISIONlite",
    model_number: str | None = None,
) -> UnifiedPlateReaderOutput:
    """Parse a VISIONlite .csv export into UnifiedPlateReaderOutput.

    ``software_name``/``model_number`` are parameters only so that the
    structurally identical Genesys on-board export can reuse this reader
    without importing across parser modules; the default is VISIONlite.
    """
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text, encoding = _decode(raw)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("VISIONlite export is empty.")

    first = lines[0].lower()
    if any(name in first for name in _SAMPLE_COLS):
        delimiter = "\t" if "\t" in lines[0] else ","
        if len(lines) < 2:
            raise ValueError(
                "VISIONlite table export has a column header but no sample rows."
            )
        return _parse_table_shape(
            lines, delimiter, file_name, encoding, software_name, model_number
        )
    return _parse_header_shape(lines, file_name, encoding, software_name, model_number)
