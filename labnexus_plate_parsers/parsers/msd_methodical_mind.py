r"""Parser: Meso Scale Discovery (MSD) Methodical Mind luminescence (ECL) .txt export.

Converts one or more "==========Data==========" tables in a Methodical Mind
plate-reader export to UnifiedPlateReaderOutput. This is the raw-instrument
export (not the post-processed "MSD Workbench" table format handled by
`msd_workbench.py`).

Encoding / line endings: plain text, `\r\n` in most files but pure `\n` in at
least one corpus file (`methodical_test_5_mulitple_spot_tables.txt`); this
parser splits on universal newlines rather than assuming `\r\n`.

Known quirks, all observed directly in this corpus and handled explicitly:
  - Some header lines use the two literal characters backslash+"t" instead of
    a real tab after the "key :" prefix (e.g. `Plate #  :\t1` with a literal
    `\` and `t`, not a tab byte) - every header line has any literal `\t`
    text substituted for a real tab before parsing.
  - A file may open with a `Digital_Signature:<base64 blob>` line; it is
    dropped rather than parsed as a header key.
  - `methodical_test_data_in_filename.txt`'s own `FileName` VALUE contains the
    literal substring "=Data=" (`...2023-09-08-1=Data=33933.txt`). The data
    section marker is therefore matched as a *full line* of `=` characters
    wrapping the word "Data" (`^=+Data=+$`), never a substring search,
    so this filename does not get mistaken for the marker.

One file = one or more repeated blocks, each shaped:
  <header lines as "key :\t value">
  Spot     :\t   <>                       (optional; spot-position legend)
  Legend   :\t<1>   <8>                   (only when the plate is multi-spot)
            \t   <>
            ...
  SpotID   :\t<int>  |  all
  ==========Data==================...===  (marker line, `^=+Data=+$`)
  <blank>\t1\t2\t...\tN\t                 (column-number header row)
  A \t<v1>\t<v2>\t...\t<vN>               (row-letter label + one value per
                                            well column)
  <blank label>\t<v1>...                  (continuation row: same well-row,
                                            next spot in raster order - only
                                            for a single-block multi-spot
                                            plate; see below)
  ...
  ==========Processing==========...====   (footer; any line of `=` characters
                                            ends the data block)
  <next block repeats from "key :" header, or EOF>

Multi-spot representation (2 patterns seen in this corpus, both supported):
  1. One block per spot: the plate is read once per spot, each block reporting
     the same well grid but a different literal `SpotID` integer
     (`methodical_test_5_mulitple_spot_tables.txt`, SpotID 1/3/8/10 across 4
     blocks sharing one Barcode1). Spot index = that integer, taken directly.
  2. One block, multiple raster rows per well-row-letter: `SpotID` is the
     literal string "all" and each well-row-letter is followed by
     (spots-per-well - 1) unlabelled continuation lines, each one further
     reading for the SAME well row across ALL columns
     (`methodical_test_4_missing_spots.txt`, "96 Multi-Spot 10"). Spot index
     here = the 1-based position of that raster row within its well-row-label
     group, in file order. Hand-verified against the file's own spot legend:
     well A1's first two non-blank raster rows carry values 489674 and
     628082, at raster positions 1 and 3 - exactly the legend's populated
     spots `<1>` and `<3>` (`<8>`/`<10>` follow at raster positions 8 and 10).
     A blank cell at a given raster position (no digits) is a spot the
     instrument did not read for that well and is dropped, not zero-filled.
  Either way, `Series.location` is the well address alone ("A1") when every
  well in the file resolves to exactly one spot, or the well address suffixed
  with the spot number ("A1#1", "A1#3") whenever the file has more than one
  spot per well anywhere - so a caller can never mistake a composite location
  for a plain one and vice versa within one document.

Multiple physical plates in one file: blocks are grouped into one
MeasurementGroup per distinct `Barcode1` (well-plate identifier); a file
whose blocks all share one barcode (the multi-spot cases above) yields one
group, and `sample_identifier` is `"<well_plate_id>_<well>"`, following the
convention confirmed against this corpus's ASM ground truth (e.g.
`2CM0BA4513_A1`).

Well count / plate layout: `plate_layout_rows`/`plate_layout_columns` and
`well_count` are computed from the *observed* extent of the data table itself
(number of distinct row-letters seen x number of columns in the column-header
row) - this is the only layout information Methodical Mind exports; there is
no separate plate-map section as in the Thermo Multiskan family.

Detection type is always luminescence (ECL) for this instrument family; no
absorbance/fluorescence variant of Methodical Mind exists in this corpus or
in the reference implementation bundled for this task.

Specification sources actually consulted this session:
  - `reference_implementations/methodical_mind/*.py` (Benchling `allotropy`
    project, MIT-licensed, bundled with this corpus for format documentation)
    - read directly; source of the header-quirk handling (literal `\t`,
      `Digital_Signature` stripping, spot-legend parsing, ffill-by-row-label)
      and of the raster-position-as-spot-index convention confirmed below.
  - A `web_search` this session for Methodical Mind export documentation
    surfaced a Benchling "Meso Scale Diagnostics, Methodical Mind
    Configuration Guide" (https://help.benchling.com/hc/en-us/articles/25403837151373)
    and MSD's own "Data Analysis Toolbox User's Guide"
    (https://www.mesoscale.com/~/media/files/manuals/dat%20users%20guide%203.pdf)
    by title/URL only - neither page's content was fetched this session, so
    no specific claim below is attributed to either; they are named here only
    as leads for a future reader.
Everything else in this docstring (the block-repeat grammar, the multi-spot
raster-position convention, the well-count/layout inference) is
reverse-engineered directly from the corpus files and cross-checked against
`methodical_test_4_missing_spots.json`, the sibling ASM ground truth.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from labnexus_plate_parsers.schema import (
    DeviceMetadata,
    DeviceControl,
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

_DATA_MARKER_RE = re.compile(r"^=+Data=+$")
_FOOTER_RE = re.compile(r"^=+.*=+$|^=+$")
_ROW_LABEL_RE = re.compile(r"^[A-Z]+$")


def _fix_literal_tabs(line: str) -> str:
    return line.replace("\\t", "\t")


def _split_blocks(lines: list[str]) -> list[list[str]]:
    """Split the file into per-block line lists, each ending right after its
    data table (i.e. including header lines + data rows, excluding the
    trailing '===...' footer sections - which may themselves contain further
    key:value tables of per-sector processing parameters - and excluding
    everything up to the next block's own 'FileName' line, which reliably
    opens every block in this corpus)."""
    starts = [i for i, line in enumerate(lines) if line.strip().startswith("FileName")]
    if not starts:
        return []
    bounds = [*starts, len(lines)]
    blocks: list[list[str]] = []
    for start, end in zip(bounds[:-1], bounds[1:], strict=False):
        block_lines = lines[start:end]
        j = 0
        while j < len(block_lines) and not _DATA_MARKER_RE.match(
            block_lines[j].strip()
        ):
            j += 1
        if j >= len(block_lines):
            continue  # no data table in this block; skip
        header_lines = block_lines[:j]
        j += 1  # skip marker line
        data_start = j  # data_lines[0] is the column-number title row
        while j < len(block_lines) and not _FOOTER_RE.match(block_lines[j].strip()):
            j += 1
        data_lines = block_lines[data_start:j]
        blocks.append(header_lines + ["\x00DATA\x00"] + data_lines)
    return blocks


def _extract_legend(header_lines: list[str]) -> tuple[list[str], list[int]]:
    for i, line in enumerate(header_lines):
        if line.startswith("Spot") and i + 1 < len(header_lines) and header_lines[
            i + 1
        ].startswith("Legend"):
            legend_text = "\n".join(header_lines[i:-1])
            spots = sorted(int(s) for s in re.findall(r"(\d+)", legend_text))
            remaining = header_lines[:i] + header_lines[-1:]
            return remaining, spots
    return header_lines, []


def _parse_header_kv(header_lines: list[str]) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in header_lines:
        if "Digital_Signature" in line:
            continue
        fixed = _fix_literal_tabs(line)
        if ":" not in fixed:
            continue
        key, _, value = fixed.partition(":")
        key = key.strip()
        value = value.strip()
        if key and value:
            kv[key] = value
    return kv


def _parse_measurement_time(text: str | None) -> datetime | None:
    if not text:
        return None
    # e.g. "09/08/2023\t13:39:33 EDT" -> normalise tab to space, drop tz abbrev
    parts = text.replace("\t", " ").split()
    if len(parts) >= 2:
        date_part, time_part = parts[0], parts[1]
        for fmt in ("%m/%d/%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
            try:
                return datetime.strptime(f"{date_part} {time_part}", fmt)
            except ValueError:
                continue
    return None


def _parse_data_table(
    data_lines: list[str],
) -> tuple[list[str], dict[str, list[list[str]]]]:
    """Returns (column_names, {row_label: [raster_subrow_cells, ...]})."""
    if not data_lines:
        return [], {}
    title_cells = data_lines[0].split("\t")
    columns = [c.strip() for c in title_cells[1:] if c.strip()]

    rows: dict[str, list[list[str]]] = {}
    last_label: str | None = None
    for line in data_lines[1:]:
        if not line.strip():
            continue
        cells = line.split("\t")
        label = cells[0].strip()
        if not label:
            label = last_label
        else:
            last_label = label
        if label is None or not _ROW_LABEL_RE.match(label):
            continue
        rows.setdefault(label, []).append(cells[1:])
    return columns, rows


def parse_msd_methodical_mind_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:  # noqa: C901, PLR0912, PLR0915
    """Parse an MSD Methodical Mind .txt export into UnifiedPlateReaderOutput."""
    raw = file.read() if hasattr(file, "read") else bytes(file)
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()

    raw_blocks = _split_blocks(lines)
    if not raw_blocks:
        raise ValueError(
            "No Methodical Mind data block ('==========Data==========') found "
            "in this file."
        )

    per_block: list[dict[str, Any]] = []
    for block in raw_blocks:
        split_at = block.index("\x00DATA\x00")
        header_lines = block[:split_at]
        data_lines = block[split_at + 1 :]
        header_lines, spots = _extract_legend(header_lines)
        kv = _parse_header_kv(header_lines)
        columns, rows = _parse_data_table(data_lines)
        per_block.append(
            {"kv": kv, "spots": spots, "columns": columns, "rows": rows}
        )

    if not per_block[0]["columns"]:
        raise ValueError("Methodical Mind data table has no well columns.")

    # -- collect (well_plate_id, well, spot, value) readings across all blocks --
    readings: list[dict[str, Any]] = []
    row_labels_seen: set[str] = set()
    n_columns = 0
    for block in per_block:
        kv = block["kv"]
        well_plate_id = kv.get("Barcode1", "").strip("<>")
        columns = block["columns"]
        n_columns = max(n_columns, len(columns))
        spot_id_raw = kv.get("SpotID", "").strip()
        fixed_spot_id: int | None
        try:
            fixed_spot_id = int(spot_id_raw)
        except ValueError:
            fixed_spot_id = None

        for label, subrows in block["rows"].items():
            row_labels_seen.add(label)
            for raster_idx, subrow in enumerate(subrows):
                spot_num = fixed_spot_id if fixed_spot_id is not None else raster_idx + 1
                for col_idx, col_name in enumerate(columns):
                    if col_idx >= len(subrow):
                        continue
                    cell = subrow[col_idx].strip()
                    if not cell:
                        continue
                    try:
                        value = float(cell)
                    except ValueError:
                        continue
                    readings.append(
                        {
                            "well_plate_id": well_plate_id,
                            "well": f"{label}{col_name}",
                            "spot": spot_num,
                            "value": value,
                            "kv": kv,
                        }
                    )

    if not readings:
        raise ValueError("No numeric well readings found in this Methodical Mind export.")

    multi_spot = len({(r["well_plate_id"], r["well"]) for r in readings}) < len(
        readings
    )

    groups: list[MeasurementGroup] = []
    plate_ids = sorted({r["well_plate_id"] for r in readings})
    first_kv = per_block[0]["kv"]
    for plate_id in plate_ids:
        plate_readings = [r for r in readings if r["well_plate_id"] == plate_id]
        series: list[Series] = []
        for r in plate_readings:
            loc = r["well"] if not multi_spot else f"{r['well']}#{r['spot']}"
            series.append(
                Series(
                    location=loc,
                    value=r["value"],
                    sample_identifier=f"{plate_id}_{r['well']}" if plate_id else r["well"],
                    group_identifier=plate_id or None,
                )
            )
        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(measurement_type=MeasurementType.LUMINESCENCE),
                measure_unit="RLU",
                series=series,
                plate_well_count=len(row_labels_seen) * n_columns or None,
            )
        )

    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else "txt"
    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            raw_file_format=ext,
            original_file_path=first_kv.get("FileName"),
        ),
        software=SoftwareMetadata(
            software_name="Methodical Mind", software_version=first_kv.get("Version")
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.MESO_SCALE_DISCOVERY,
            model_number=first_kv.get("Model"),
            equipment_serial_number=first_kv.get("Serial #"),
            supported_measurement_types=[MeasurementType.LUMINESCENCE],
        ),
        experiment=ExperimentMetadata(
            experiment_type=ExperimentType.ENDPOINT,
            analyst=first_kv.get("User"),
            measurement_time=_parse_measurement_time(first_kv.get("Read Time")),
            well_count=(len(row_labels_seen) * n_columns) or None,
            plate_layout_rows=len(row_labels_seen) or None,
            plate_layout_columns=n_columns or None,
        ),
        custom_info={
            k: v
            for k, v in first_kv.items()
            if k
            not in {
                "FileName",
                "Version",
                "Model",
                "Serial #",
                "User",
                "Read Time",
                "Barcode1",
            }
        },
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
