r"""Parser: Biolog-style ".asc" kinetic plate export -> UnifiedPlateReaderOutput.

Tab-separated kinetic optical-density tables of Biolog Phenotype MicroArray
(PM) style 96-well plates, as consumed by the AMiGA growth-analysis package.
The format is a bare matrix: one row per well address, one column per
timepoint, and - in some writers - a two-line head carrying the timepoints.
There is no instrument, protocol, wavelength, unit or plate-type field
anywhere in the file.

================================================================================
FILE LAYOUT
================================================================================
Encoding (sniffed from the first two bytes, never assumed):
  * "FF FE" -> UTF-16 little-endian with BOM (Windows "Unicode text" export).
    Every character is two bytes; naive byte-wise reading yields NUL-separated
    text, so this must be decoded as UTF-16 before splitting.
  * "FE FF" -> UTF-16 big-endian with BOM.
  * "EF BB BF" -> UTF-8 with BOM.
  * otherwise -> single-byte text; decoded as UTF-8 with a latin-1 fallback.
Line endings are CRLF in every corpus file. Separator: a single TAB. Decimal
separator: '.' (period). Empty trailing fields occur because every line ends
with a TAB, which also means the field count is one higher than the number of
timepoints; those trailing empties are dropped, not read as gaps.

Two head variants exist and both must be handled, because the presence of the
head is what decides whether a real time axis exists:

  VARIANT 1 - with head (3 extra lines):
    line 0   "Well positions<TAB>Raw data<TAB><TAB>..."   (title row; the
             remaining fields are empty padding out to the row width)
    line 1   "<TAB>0s<TAB>600s<TAB>1200s<TAB>1800s<TAB>2401s<TAB>..."
             the elapsed-time axis: an integer followed by a literal 's'
             (seconds), first field empty (it sits above the well-id column).
             Values are wall-clock sample times, so they are near-regular but
             NOT exactly regular (600 s nominal interval appears as 2401 s,
             7801 s, 13201 s ... where the reader drifted by a second).
    lines 2..N-2   the well rows (see below)
    last line      "Date of measurement: YYYY-MM-DD/Time of measurement:
                    HH:MM:SS"  - a single field, no TABs; this is the ONLY
                    timestamp in the file. Note it may differ from the date in
                    the file name (a run started on the 21st can be stored as
                    "...-06-22"), so the file-name date is never used.

  VARIANT 2 - headless:
    the file starts directly with the first well row and has no title row, no
    time axis and no trailing timestamp line.

Well rows (both variants):
    "<well><TAB><value><TAB><value>..."
  * <well> is an uppercase row letter followed by a 1-based, NOT zero-padded
    column number: "A1" ... "A12", "B1" ... "H12".
  * Rows appear in row-major order (A1..A12, B1..B12, ..., H1..H12); the
    corpus files all hold exactly 96 rows, i.e. a full 8x12 plate. The grid
    extent is taken from the well addresses actually present, never assumed.
  * Values are optical densities written with up to 3 decimals and with
    trailing zeros stripped ("0.1" rather than "0.100"). An empty field
    between values would be a gap and is carried as None.
  * All well rows have the same field count; a row whose length differs from
    the time axis is padded with None on the right so the series stays aligned
    to the domain.

================================================================================
TIME-AXIS AMBIGUITY (deliberately not resolved)
================================================================================
A headless file states no sampling interval anywhere - not in the data, not in
a sidecar it can see, not in its own name. This parser therefore does NOT
invent one. Instead:
  * head present  -> Domain(name="elapsed time", unit="s") with the parsed
                     "<int>s" values verbatim.
  * head absent   -> Domain(name="index", unit="(unitless)") with values
                     0, 1, 2, ... (the reading ordinal, which is all the file
                     asserts), and
                     custom_info["time_axis"]["interval_stated_in_file"] =
                     False so a consumer can supply the interval out of band.
Inferring "600 s because a sibling file happened to use 600 s" would fabricate
a quantity for a file that does not contain it, and the corpus proves the
nominal interval is not even constant within one run.

================================================================================
SCHEMA MAPPING
================================================================================
* One MeasurementGroup: a single read mode, one shared axis, 96 series.
* measurement_type = ULTRAVIOLET_ABSORBANCE ("absorbance"), measure_unit "AU".
  The file labels the values only as "Raw data" and states no wavelength, no
  unit and no read mode. Optical density of a dye/turbidity plate assay is an
  absorbance-style photometric reading, so absorbance/AU is the least-assuming
  mapping available in the vocabulary; detector_wavelength stays None rather
  than guessing 590 nm or 750 nm, and
  custom_info["read_mode_signalled_in_file"] = False records that the choice
  is the parser's, not the file's.
* Series.location is the well address exactly as written ("A1", not "A01").
* No sample_identifier / sample_role: the well annotations (substrate,
  concentration, isolate, control flag) of this corpus live in SEPARATE
  tab-separated sidecar files (e.g. "2020-06-22-R1.txt" next to
  "2020-06-22-R1.asc", plus a run-level "meta.txt"). The parser contract is
  one file in, one document out, and the parser only ever receives this file's
  bytes, so it cannot read a sidecar. Those columns are therefore left for the
  caller to attach; the sidecars are NOT accepted as input (a tab-separated
  annotation table raises ValueError - it has no numeric series).
* experiment_type = KINETIC; measurement_time = the parsed
  "Date of measurement:.../Time of measurement:..." trailer when present.
* plate_layout_rows / plate_layout_columns / well_count come from the extent
  of the well addresses present (8 x 12 -> 96 for every corpus file).
* Nothing is written into metadata.device beyond the manufacturer: the file
  names no instrument, model or serial number.

REJECTED INPUTS (raise ValueError)
  * a file with no parsable well rows.
  * a well row containing a non-numeric, non-empty cell. Every cell of a real
    export is a number, so this catches the sidecar annotation tables (whose
    rows also start with "A1", "B1", ... but continue with substrate names)
    and would also catch a writer that marks bad readings with a text sentinel
    such as "OVRFLW" - an unsupported variant this parser refuses rather than
    silently turning into gaps.
  * a file whose well rows disagree in length with each other.
  * an empty file.

Specification sources:
  PRIMARY (the layout above was derived from these):
  * The raw corpus files, read byte-wise:
      with head:    raw_data/biolog_asc/2020-06-22-R1.asc,
                    2020-06-22-R2.asc, CD2015_PM1-2.asc  (UTF-16LE)
      headless:     raw_data/biolog_asc/2020-06-22-R3.asc (UTF-16LE),
                    CD2015_PM1-1.asc (single-byte)
      sidecars:     raw_data/biolog_asc/2020-06-22-R*.txt, meta.txt
  * AMiGA input-data documentation, which specifies this table shape for
    plate-reader input (tab-separated; well IDs as an uppercase letter plus a
    number; an optional first row of timepoints), retrieved this session:
    https://firasmidani.github.io/amiga/doc/organization.html
  * "AMiGA: Software for Automated Analysis of Microbial Growth Assays",
    mSystems (publisher page retrieved this session; author list not checked,
    so cited by title only):
    https://journals.asm.org/doi/10.1128/msystems.00508-21
    open-access copy: https://www.ncbi.nlm.nih.gov/pmc/articles/PMC8409736/
  No vendor (Biolog) file-format specification was retrieved; the writer that
  produced these files is not identified inside them, so the layout rests on
  the corpus files and the AMiGA input specification.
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

__all__ = ["parse_biolog_asc_file"]

_WELL_RE = re.compile(r"^([A-Z])(\d{1,2})$")
_TIME_RE = re.compile(r"^(\d+)\s*s$", re.IGNORECASE)
_TIMESTAMP_RE = re.compile(
    r"Date of measurement:\s*(\S+)\s*/\s*Time of measurement:\s*(\S+)"
)
_TITLE_FIRST_CELL = "well positions"


def _decode(raw: bytes) -> tuple[str, str]:
    """Decode by BOM sniffing; returns (text, encoding-label)."""
    if raw[:2] == b"\xff\xfe":
        return raw.decode("utf-16"), "utf-16-le"
    if raw[:2] == b"\xfe\xff":
        return raw.decode("utf-16"), "utf-16-be"
    if raw[:3] == b"\xef\xbb\xbf":
        return raw.decode("utf-8-sig"), "utf-8-sig"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def _strip_trailing_empty(fields: list[str]) -> list[str]:
    out = list(fields)
    while out and not out[-1].strip():
        out.pop()
    return out


def _value(cell: str) -> float | None:
    s = cell.strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_biolog_asc_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a Biolog-style ``.asc`` kinetic export into UnifiedPlateReaderOutput.

    Accepts the raw ``bytes`` or a binary stream. Raises ``ValueError`` when the
    file holds no well rows (for instance the tab-separated well-annotation
    sidecars shipped alongside these exports).
    """
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    if not raw.strip():
        raise ValueError("Empty file: not a Biolog .asc kinetic export.")

    text, encoding = _decode(raw)
    lines = text.splitlines()

    title_row: list[str] | None = None
    time_row: list[str] | None = None
    timestamp: dt.datetime | None = None
    timestamp_text: str | None = None
    well_rows: list[tuple[str, list[str]]] = []
    unparsed_lines: list[str] = []

    for line in lines:
        if not line.strip():
            continue
        fields = line.split("\t")
        head = fields[0].strip()
        if len(fields) == 1:
            match = _TIMESTAMP_RE.search(head)
            if match:
                timestamp_text = head
                timestamp = _parse_timestamp(match)
            else:
                unparsed_lines.append(head[:120])
            continue
        if head.lower() == _TITLE_FIRST_CELL:
            title_row = fields
            continue
        if not head and time_row is None and _looks_like_time_row(fields):
            time_row = fields
            continue
        if _WELL_RE.match(head.upper()):
            cells = fields[1:]
            for cell in _strip_trailing_empty(cells):
                if cell.strip() and _value(cell) is None:
                    raise ValueError(
                        "Biolog .asc export must hold only numeric readings, but "
                        f"well row {head!r} contains the non-numeric cell "
                        f"{cell.strip()[:30]!r}. Refusing to parse: this is "
                        "either a well-annotation table rather than a kinetic "
                        "export, or an unsupported variant that marks bad "
                        "readings with a text sentinel."
                    )
            well_rows.append((head.upper(), cells))
            continue
        unparsed_lines.append(line[:120])

    if not well_rows:
        raise ValueError(
            "No well rows found in Biolog .asc export: expected tab-separated "
            "lines beginning with a well address such as 'A1'. This file looks "
            "like a well-annotation sidecar or another format entirely "
            f"(first line: {lines[0][:80]!r} )."
        )

    widths = {len(_strip_trailing_empty(cells)) for _w, cells in well_rows}
    if len(widths) != 1:
        raise ValueError(
            "Biolog .asc well rows have inconsistent lengths "
            f"({sorted(widths)}); refusing to guess how to align them."
        )
    n_points = widths.pop()
    if n_points == 0:
        raise ValueError("Biolog .asc export has well rows but no readings.")

    # ---- domain: real seconds when the head states them, else the ordinal
    times: list[float] | None = None
    if time_row is not None:
        parsed = [
            float(m.group(1))
            for cell in _strip_trailing_empty(time_row)[1:]
            if (m := _TIME_RE.match(cell.strip()))
        ]
        if len(parsed) == n_points:
            times = parsed

    if times is not None:
        domain = Domain(name="elapsed time", unit="s", values=times)
        interval_stated = True
    else:
        domain = Domain(
            name="index",
            unit="(unitless)",
            values=[float(i) for i in range(n_points)],
        )
        interval_stated = False

    series = [
        Series(
            location=well,
            values=[_value(c) for c in _pad(cells, n_points)],
        )
        for well, cells in well_rows
    ]

    rows = sorted({w[0] for w, _c in well_rows})
    columns = [int(_WELL_RE.match(w).group(2)) for w, _c in well_rows]  # type: ignore[union-attr]
    n_rows = len(rows) or None
    n_columns = max(columns) if columns else None
    well_count = n_rows * n_columns if (n_rows and n_columns) else None

    custom: dict[str, Any] = {
        "has_header_block": title_row is not None,
        "title_row_labels": (
            _strip_trailing_empty(title_row) if title_row is not None else None
        ),
        "time_axis": {
            "interval_stated_in_file": interval_stated,
            "domain": domain.name,
            "unit": domain.unit,
            "n_points": n_points,
            "source": (
                "'<int>s' cells of the file's second line"
                if interval_stated
                else "reading ordinal - the file states no sampling interval, "
                "so none was assumed"
            ),
        },
        "read_mode_signalled_in_file": False,
        "values_reported": (
            "optical density as written in the file ('Raw data'); no unit, "
            "wavelength or read mode is stated, mapped to absorbance/AU"
        ),
        "measurement_timestamp_line": timestamp_text,
        "n_wells_in_file": len(well_rows),
        "well_annotations": (
            "not in this file; the corpus ships them in a tab-separated "
            "sidecar of the same stem (Well/Plate_ID/Substrate/Concentration/"
            "Isolate/Ribotype/Group/Control) which the parser does not read"
        ),
    }
    if unparsed_lines:
        custom["unparsed_lines"] = unparsed_lines
    custom = {k: v for k, v in custom.items() if v is not None}

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format="asc",
            encoding=encoding,
        ),
        software=SoftwareMetadata(),
        device=DeviceMetadata(
            manufacturer=Manufacturer.BIOLOG,
            device_type="microplate reader",
            supported_measurement_types=[MeasurementType.ULTRAVIOLET_ABSORBANCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.KINETIC,
            measurement_time=timestamp,
            well_count=well_count,
            plate_layout_rows=n_rows,
            plate_layout_columns=n_columns,
        ),
        custom_info=custom,
    )

    group = MeasurementGroup(
        device_control=DeviceControl(
            measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
        ),
        measure_unit="AU",
        domain=domain,
        series=series,
        plate_well_count=well_count,
        measurement_time=timestamp,
    )
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=[group])


def _pad(cells: list[str], n: int) -> list[str]:
    trimmed = _strip_trailing_empty(cells)
    if len(trimmed) >= n:
        return trimmed[:n]
    return trimmed + [""] * (n - len(trimmed))


def _looks_like_time_row(fields: list[str]) -> bool:
    cells = [c.strip() for c in _strip_trailing_empty(fields)[1:]]
    return bool(cells) and all(_TIME_RE.match(c) for c in cells)


def _parse_timestamp(match: re.Match[str]) -> dt.datetime | None:
    date_text, time_text = match.group(1), match.group(2)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            return dt.datetime.strptime(f"{date_text} {time_text}", fmt)
        except ValueError:
            continue
    return None
