r"""Parser: Thermo Fisher GENESYS 30 on-instrument csv / tsv scan export.

Converts to UnifiedPlateReaderOutput. The GENESYS 30 is a single-beam visible
cuvette spectrophotometer that writes scans to a USB drive, so plate layout
fields stay None.

File format
-----------
Encoding   ASCII (decoded as latin-1 so no byte can fail). No BOM observed.
Delimiter  TAB in the ``.tsv`` variant, comma in the ``.csv`` variant. The two
           are otherwise byte-for-byte equivalent. The delimiter is sniffed
           from line 0 (tab if present, else comma) rather than trusted from
           the extension.
Newlines   LF in the observed files; CRLF tolerated.
Locale     '.' decimal separator.

Layout - a key/value metadata block, a separator line, then the trace::

  Scan<SEP>Scan_20230914_160142.tsv<SEP>
  Mode<SEP>ABS<SEP>
  Lower<SEP>325<SEP>
  Upper<SEP>480<SEP>
  Length<SEP>156<SEP>
  <separator line>
  wavelength(nm) <SEP> ABS <SEP> %T
  325.0<SEP>2.385<SEP>0.41
  ...

The separator line is EMPTY in the ``.tsv`` variant and ``,,`` in the ``.csv``
variant, i.e. a row of empty fields in both; it is detected as "a line whose
fields are all empty" and consumed. Metadata lines are ``key<SEP>value`` with
one trailing empty field. Column names in the trace header carry surrounding
spaces (``"wavelength(nm) "``, ``" ABS "``, ``" %T"``) and are trimmed.

Metadata keys:
  Scan    the file name the instrument assigned, ``Scan_<YYYYMMDD>_<HHMMSS>``
          plus the container extension. This is the ONLY place a timestamp
          appears, so ``experiment.measurement_time`` is parsed from it (local
          instrument clock, no zone stated -> naive datetime) and the literal
          string is kept in ``custom_info["scan_name"]``.
  Mode    detection mode. ``ABS`` in the supported files.
  Lower   first wavelength of the scan range, nm
  Upper   last wavelength of the scan range, nm
  Length  number of sampled points (matches the row count)

Read modes supported:   ABS scan (absorbance vs wavelength).
Read modes NOT supported (raise ValueError rather than emit a guess):
  * ``Mode`` other than ``ABS`` (e.g. a %T-primary or concentration scan): the
    corpus contains no example, so the column layout of those exports is
    unverified.
  * The instrument's fixed-wavelength / "Live" measurement lists (the
    ``S1``..``S10`` result rows shown on the instrument display). Those are a
    different export with no ``Scan``/``Mode`` header; the parser rejects any
    file lacking the metadata block.

Schema mapping
--------------
* One MeasurementGroup: ``Domain(name="wavelength", unit="nm")`` from the
  ``wavelength(nm)`` column, one ``Series`` from the ``ABS`` column.
  measure_unit "AU" - the column is labelled ``ABS`` with no milli-prefix.
* The ``%T`` column is percent transmittance, an exact algebraic restatement
  of ABS (``%T = 100 * 10**-A``), not an independent photometric channel, and
  the schema has no transmittance measurement type. It is therefore NOT
  emitted as a series; the full column is preserved in
  ``custom_info["percent_transmittance"]`` alongside the wavelength axis.
* Series.location: the export carries NO sample or cuvette identifier at all,
  so the location is the fixed literal ``"cuvette"`` - a container label, not
  an invented sample id. ``sample_identifier`` is left None.
* container_type "cuvette": instrument-intrinsic (the GENESYS 30 accepts
  cuvettes in a single cell holder). Not stated in the file, so it is flagged
  in ``custom_info["container_type_source"]``.
* ``Lower``/``Upper``/``Length`` are settings, not data; they go to
  ``custom_info`` and are cross-checked against the parsed axis, with any
  disagreement surfaced in ``custom_info["header_axis_mismatch"]`` rather
  than silently resolved.

Specification sources:
  The layout above (metadata keys, the all-empty separator line, the
  space-padded trace header and the ``Scan_<YYYYMMDD>_<HHMMSS>`` name) was
  reverse-engineered from the raw corpus files
  ``thermo_fisher_genesys30_example_01.tsv`` and
  ``thermo_fisher_genesys30_example_02.csv``. No vendor document consulted
  this session specifies the exported columns field by field.
  * "GENESYS 30 Spectrophotometer User Guide" (269-317300 Rev A / 269-317301
    Rev A; identifiers as they appear in the retrieved document titles),
    Thermo Fisher Scientific (retrieved this session; consulted for the
    instrument's scan mode, cuvette cell holder and USB data export) -
    https://knowledge1.thermofisher.com/Molecular_Spectroscopy/Ultraviolet-Visible_and_Visible_UV-Vis_and_Vis_Spectrophotometry/GENESYS/GENESYS_User_Guides/269-317300_-_Rev_A_-_GENESYS_30_Spectrophotometer_User_Guide
  * "ThermoFisher Scientific, Genesys30 Configuration Guide", Benchling
    Connect documentation (retrieved this session) - confirms csv/tsv scan
    exports as the machine-readable route -
    https://help.benchling.com/hc/en-us/articles/29765849112973-ThermoFisher-Scientific-Genesys30-Configuration-Guide
  * Benchling allotropy ``thermo_fisher_genesys30`` parser (MIT), supplied
    with this corpus and read as format documentation only, plus its sibling
    ``*.json`` ASM documents used as ground truth for the wavelength axis,
    absorbance values and the header-derived timestamp.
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
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

_SCAN_NAME_RE = re.compile(r"_(\d{8})_(\d{6})")
_SUPPORTED_MODES = ("abs",)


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


def _parse_scan_timestamp(scan_name: str | None) -> dt.datetime | None:
    """'Scan_20230914_160142.tsv' -> 2023-09-14 16:01:42 (naive)."""
    if not scan_name:
        return None
    match = _SCAN_NAME_RE.search(scan_name)
    if not match:
        return None
    try:
        return dt.datetime.strptime(
            match.group(1) + match.group(2), "%Y%m%d%H%M%S"
        )
    except ValueError:
        return None


def parse_genesys30_file(  # noqa: C901, PLR0912
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a GENESYS 30 .csv/.tsv scan export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text = raw.decode("latin-1", errors="replace")
    lines = text.splitlines()
    if not lines:
        raise ValueError("GENESYS 30 export is empty.")

    delimiter = "\t" if "\t" in lines[0] else ","

    header: dict[str, str] = {}
    cursor = 0
    while cursor < len(lines):
        fields = [f.strip() for f in lines[cursor].split(delimiter)]
        if not any(fields):  # the all-empty separator row
            cursor += 1
            break
        if len(fields) < 2 or not fields[0]:
            break
        header[fields[0]] = fields[1]
        cursor += 1

    if "Scan" not in header or "Mode" not in header:
        raise ValueError(
            "Not a GENESYS 30 scan export: the leading metadata block must "
            "contain 'Scan' and 'Mode' keys, got "
            f"{sorted(header)!r}"
        )

    mode = header.get("Mode", "")
    if mode.strip().lower() not in _SUPPORTED_MODES:
        raise ValueError(
            f"GENESYS 30 export declares Mode={mode!r}; only 'ABS' "
            "(absorbance) scans are supported."
        )

    while cursor < len(lines) and not any(
        f.strip() for f in lines[cursor].split(delimiter)
    ):
        cursor += 1
    if cursor >= len(lines):
        raise ValueError("GENESYS 30 export has a metadata block but no data table.")

    columns = [c.strip() for c in lines[cursor].split(delimiter)]
    lowered = [c.lower() for c in columns]
    try:
        idx_wavelength = next(
            i for i, c in enumerate(lowered) if c.startswith("wavelength")
        )
        idx_abs = lowered.index("abs")
    except (StopIteration, ValueError):
        raise ValueError(
            "GENESYS 30 data table must have 'wavelength(nm)' and 'ABS' "
            f"columns, got {columns!r}"
        ) from None
    idx_transmittance = lowered.index("%t") if "%t" in lowered else None

    wavelengths: list[float] = []
    absorbances: list[float | None] = []
    transmittances: list[float | None] = []
    for line in lines[cursor + 1 :]:
        fields = line.split(delimiter)
        if not any(f.strip() for f in fields):
            continue
        wavelength = _to_float(fields[idx_wavelength] if idx_wavelength < len(fields) else None)
        if wavelength is None:
            continue
        wavelengths.append(wavelength)
        absorbances.append(
            _to_float(fields[idx_abs] if idx_abs < len(fields) else None)
        )
        if idx_transmittance is not None:
            transmittances.append(
                _to_float(
                    fields[idx_transmittance]
                    if idx_transmittance < len(fields)
                    else None
                )
            )

    if not wavelengths:
        raise ValueError("GENESYS 30 export contains no wavelength rows.")
    if all(a is None for a in absorbances):
        raise ValueError("GENESYS 30 export contains no absorbance values.")

    lower = _to_float(header.get("Lower"))
    upper = _to_float(header.get("Upper"))
    length = _to_float(header.get("Length"))
    mismatch: dict[str, Any] = {}
    if lower is not None and lower != wavelengths[0]:
        mismatch["lower"] = {"header": lower, "table": wavelengths[0]}
    if upper is not None and upper != wavelengths[-1]:
        mismatch["upper"] = {"header": upper, "table": wavelengths[-1]}
    if length is not None and int(length) != len(wavelengths):
        mismatch["length"] = {"header": int(length), "table": len(wavelengths)}

    scan_name = header.get("Scan")
    stamp = _parse_scan_timestamp(scan_name)

    groups = [
        MeasurementGroup(
            device_control=DeviceControl(
                measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
            ),
            measure_unit="AU",
            domain=Domain(name="wavelength", unit="nm", values=wavelengths),
            series=[Series(location="cuvette", values=absorbances)],
            measurement_time=stamp,
            analytical_method_identifier=scan_name,
        )
    ]

    known_keys = {"Scan", "Mode", "Lower", "Upper", "Length"}
    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=file_name.rsplit(".", 1)[-1].lower()
            if "." in file_name
            else None,
            encoding="latin-1",
        ),
        software=SoftwareMetadata(software_name="GENESYS 30 instrument software"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.THERMO_FISHER,
            model_number="GENESYS 30",
            device_type="UV-Vis spectrophotometer",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.SPECTRUM,
            experiment_identifier=scan_name,
            protocol_name="Scan",
            measurement_time=stamp,
            container_type="cuvette",
        ),
        custom_info={
            "scan_name": scan_name,
            "mode": mode,
            "operating_minimum_nm": lower,
            "operating_maximum_nm": upper,
            "number_of_sampled_points": int(length) if length is not None else None,
            "header_axis_mismatch": mismatch or None,
            "container_type_source": (
                "instrument-intrinsic (GENESYS 30 is a cuvette "
                "spectrophotometer); the export does not state a vessel type"
            ),
            "location_source": (
                "the export carries no sample or cuvette identifier; the "
                "series location is the literal 'cuvette'"
            ),
            "percent_transmittance": (
                {
                    "unit": "%",
                    "note": (
                        "algebraically derived from ABS (%T = 100 * 10**-A); "
                        "kept here rather than as a series because the schema "
                        "has no transmittance measurement type"
                    ),
                    "values": transmittances,
                }
                if idx_transmittance is not None
                else None
            ),
            **{k: v for k, v in header.items() if k not in known_keys},
        },
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
