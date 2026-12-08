r"""Parser: BMG LABTECH MARS (Data Analysis) *.csv / *.CSV export.

Converts to UnifiedPlateReaderOutput. The files this targets are the
character-separated ("ASCII"/CSV) MARS export in a PLATE-GRID shape: a
`Key: Value` metadata header, a detection-mode label, a `Raw Data (...)`
label, then a column-header row and one line per plate row. It is a different
code path from `spectrostarnano.py`, which handles the MARS *xlsx*
"List, sorted by wells" export; the two formats share only their `Key: Value`
metadata vocabulary.

Everything below was derived from the raw files and the reference
implementation in this corpus - see the PROVENANCE NOTE under
`Specification sources:`. Where a statement generalises beyond what the corpus
files show, it is marked as such and the parser treats it defensively rather
than relying on it.

--------------------------------------------------------------------------
FILE FORMAT
--------------------------------------------------------------------------
Encoding / bytes
  Plain 7-bit ASCII in every corpus file. Decoded as utf-8 with a BOM strip,
  falling back to latin-1, because MARS writes whatever the Windows ANSI code
  page is when a Test name / sample ID carries an accent (e.g. cp1252 'µ').

Delimiter
  A single comma in all eight corpus files. The delimiter is nevertheless
  SNIFFED rather than hard-coded - whichever of `,` `;` `\t` yields the most
  fields on the widest line wins - because semicolon-separated BMG exports are
  referred to by the existing `spectrostarnano.py` module docstring in this
  package; that broader claim is NOT verified by any file here. Fields are
  never quoted in the corpus, but the stdlib `csv` reader is used so quoting is
  handled if present.

Line endings
  CRLF in most exports; the "MARS V3.40 V2 Output" variant writes bare LF.
  Both are accepted (splitting is done on `\n` after stripping `\r`).

Row padding
  Most exports pad EVERY line with empty fields out to the width of the widest
  line (so a 384-well file has 25 fields on every line). The MARS <= V4.0
  "Missing line end separators" variant does NOT pad: header lines carry only
  their real fields and plate rows stop at the last value they contain, so the
  file is jagged. Short rows are therefore right-padded with `None` to the
  column-header width; they are NOT an error.

Section layout (line indices are those of the corpus files, but nothing
positional is relied on except the two-line spacing described below):

  0   User: <analyst>,Path: <data directory>,Test run no.: <n>[,,,...]
  1   Test name: <protocol>,Date: <d>,Time: <t>[,,,...]
  2   (blank)
  3   ID1: <id1>[,ID2: <id2>][,ID3: <id3>][,,,...]
  4   <read-mode label>            e.g. "Absorbance" / "Fluorescence (FI)"
  5   (blank)                            / "Luminescence"
  6   Raw Data (<filters>)         e.g. "Raw Data (580/620)", "Raw Data (484)",
  7   (blank)                            "Raw Data (450 1)", "Raw Data  (450)",
                                         "Raw Data (No filter)"
  8   ,1,2,3,...,<n_columns>[,]    <- COLUMN HEADER ROW: first field empty,
                                      remaining fields the physical column
                                      numbers of the plate, optionally with one
                                      trailing empty field
  9+  <row label>,<v1>,<v2>,...    <- one line per plate row present
  ...
  EOF (a trailing blank line is normal)

  Metadata is `Key: Value` (colon SPACE) and several pairs share one line; the
  key set and the line they sit on vary between MARS versions, so the whole
  header block (everything above the first column-header row) is scanned cell
  by cell and every cell containing ": " is split once on the FIRST ": ".
  `Path: C:\Program Files (x86)\...` survives this because a Windows drive
  colon is never followed by a space.

Read mode
  Signalled by a bare label line (no `Key: Value`) in the header block, taken
  verbatim from the MARS detection-mode name: `Absorbance`,
  `Fluorescence (FI)`, `Luminescence`. It is the ONLY statement of the signal
  type in the file; the `Raw Data (...)` line states the optic settings only.

Filter / wavelength line
  `Raw Data` optionally followed by whitespace and a parenthesised filter
  description. Forms handled (whitespace between `Raw Data` and `(` is 1..n):
    (No filter)        -> no wavelengths (unfiltered luminescence)
    (<em>)             -> single wavelength; the read wavelength
    (<ex>/<em>)        -> excitation / emission pair  (filter-based FI)
    (<ex>-<bw>/<em>-<bw>) -> monochromator pair with bandwidths
    (<w> <i>)          -> absorbance only: wavelength <w> and the MARS
                          chromatic/measurement index <i> (see DECISIONS)
  A bare `Raw Data` with no parenthesis is accepted and yields no wavelengths.

Well addresses
  Row label + column number, e.g. `A1`, `P24`, `e48`. The row label is the
  literal label MARS printed in the first field; column numbers are the
  literal integers from the column-header row (so a plate read in a
  non-1-based column window still maps correctly). Rows 1..26 are labelled
  `A`..`Z`; the 1536-well corpus file shows that the scheme then CONTINUES
  WITH LOWER CASE, `a`..`z`, for rows 27..52 - its printed rows are
  A, G, M, S, Y, e (1, 7, 13, 19, 25, 31 on a 32-row plate) and its last well
  is `e48`, which the sibling ASM document confirms. Row labels are therefore
  treated as CASE-SENSITIVE (`e` is row 31, `E` is row 5) and are never
  upper-cased. The task brief anticipated a two-letter `AA`, `AB`, ... scheme
  for 1536-well plates; no file in this corpus uses it, so it is accepted as a
  tolerant fallback (27, 28, ...) but is UNVERIFIED.

Sentinel / empty values
  An empty field means the well was not part of the read - MARS prints the
  whole physical plate grid and leaves unread wells blank. Such wells are
  omitted from the output entirely (an endpoint Series must carry a scalar).
  `OVRFLW` / `Overflow` / `Over` / `-` / `NaN` are saturation or no-value
  sentinels and are likewise treated as "no reading".

Locale / decimal convention
  Every corpus file uses `.` as the decimal mark and no thousands grouping, so
  that is the only convention VERIFIED here. `0,234` (comma decimal) and
  `1.234,56` (dot thousands + comma decimal) are also coerced, matching the
  locale tolerance the existing `spectrostarnano.py` module already applies to
  BMG data; comma-decimal MARS output is not exercised by any file in this
  corpus. Such an export would necessarily use `;` or tab as its field
  delimiter, which the sniffer handles.

Dates
  `Date: <a>/<b>/<yyyy>` plus `Time: <hh>:<mm>:<ss>[ AM|PM]`. The corpus shows
  two different component orders, so the order is not fixed by the format:
  `29/02/2016` with a 24-hour time (D/M/Y) and `10/16/2024`, `5/14/2021`,
  `6/18/2026` with a 12-hour AM/PM time (M/D/Y). Order is resolved by:
  (1) if one component is > 12 it must be the day - this alone settles four of
  the five dated corpus files; (2) otherwise the clock is used as a tie-break,
  a 12-hour AM/PM time reading as M/D/Y and a 24-hour time as D/M/Y. Rule (2)
  is an INFERENCE from the correlation seen in this corpus, not a documented
  vendor behaviour; whenever it is load-bearing the assumption is recorded in
  `custom_info["date_order_assumed"]` so a consumer can see it. The one corpus
  file whose components are both <= 12 (`03/03/2016`) yields the same calendar
  date either way, and no assumption is recorded for it.

--------------------------------------------------------------------------
READ MODES SUPPORTED
--------------------------------------------------------------------------
  Absorbance, Fluorescence (FI), Luminescence - all as ENDPOINT plate grids
  (one value per well). This covers every export in the corpus.

READ MODES / VARIANTS NOT SUPPORTED (a clear ValueError is raised)
  * Kinetic and spectral MARS CSV exports. Those come from the *Table View*
    export, whose data block starts with a `Well` / `Content` header and lays
    cycles or wavelengths across the columns; the plate-grid block detector
    below will not match it, and a `Well`-headed table is rejected explicitly.
    Supporting it would require the xlsx-style column logic in
    `spectrostarnano.py`, and no CSV example exists in the corpus to verify
    the time-axis convention against.
  * Well-scan exports (matrix of scan points per well).
  * Detection modes other than the three above (Fluorescence Polarisation,
    TRF/TR-FRET, AlphaScreen, Nephelometry/Scattered light). Their unit and
    wavelength semantics cannot be verified against any file here, so the
    label is reported in the error rather than guessed at.
  * Exports whose metadata uses a delimiter other than `Key: Value` - the
    `errors/file_with_no_delimiter_malformed.csv` variant writes `Key = Value`,
    which leaves the run un-attributable (no date, no analyst, no test name);
    it is rejected rather than parsed into a document with empty metadata.

--------------------------------------------------------------------------
SCHEMA-MAPPING DECISIONS
--------------------------------------------------------------------------
* ONE MeasurementGroup PER `Raw Data` BLOCK. The three group-defining keys
  (device_control, measure_unit, domain) are constant across a plate grid, so
  a single-block file yields exactly one group. The block scanner is written
  for N blocks so that a multi-wavelength / multi-filterset export opens a new
  group per block; every corpus file contains exactly one block.
* ENDPOINT, so `domain=None` and every `Series` carries a scalar `value`.
  Wells that MARS left blank are dropped (not emitted with `value=None`),
  which is what the schema requires for a domain-less group.
* measure_unit: absorbance -> `"AU"`, fluorescence -> `"RFU"`,
  luminescence -> `"RLU"`. The file states no unit for any mode, and the
  absorbance values (0.012 - 2.50) are plainly optical density, so `"AU"` is
  used rather than `"mAU"` (the allotropy reference emits `mAU` for the same
  bytes; that scales the value by 1000 with no support from the file).
* ABSORBANCE `Raw Data (<w> <i>)`: `<w>` is mapped to
  `device_control.detector_wavelength` and `<i>` to
  `custom_info["raw_data_chromatic_index"]`. Evidence: `BMG Labtech format.CSV`
  is a 450 nm ELISA plate (OD 0.012 - 0.836) whose label is `Raw Data (450 1)`,
  while `PHERAstar output file.CSV` is the same assay type with `Raw Data
  (450)`; reading `1` as a detector wavelength (as the allotropy reference
  does, giving 1 nm) is not physically meaningful. For FLUORESCENCE the same
  space-separated form is an excitation/emission pair, which is how MARS
  writes filter pairs on some instrument series, so the read mode selects the
  interpretation.
* FLUORESCENCE `(<ex>/<em>)`: `excitation_wavelength=<ex>`,
  `emission_wavelength=<em>`, and `detector_wavelength=<em>` as well (the
  emission filter IS the detector setting) so that consumers that only look at
  `detector_wavelength` still see the right number.
* PLATE GEOMETRY. `plate_layout_columns` is the number of column headers MARS
  printed (trailing empty field stripped); the Microplate View export always
  prints the full physical plate width. `plate_layout_rows` is NOT the number
  of row lines present - the 1536-well file prints only rows A, G, M, S, Y, e
  - so it is taken from the standard SBS plate that the printed column count
  implies (12 -> 8x12, 24 -> 16x24, 48 -> 32x48, ...), and then cross-checked
  against the observed row extent. If the observed extent exceeds that plate
  the disagreement is surfaced in
  `custom_info["plate_geometry_mismatch"]` and the observed extent is used
  instead; the observed extent never SHRINKS the plate. Both the observed row
  extent and the printed column count are always recorded in `custom_info`.
  (The allotropy reference instead reports rows x columns of the block it
  happened to read - 104 for a 96-well plate, 288 for the 1536-well plate -
  which is the count of printed cells, not a plate geometry.)
* `metadata.experiment.experiment_identifier` <- `Test ID` when present;
  `protocol_name` <- `Test name`; `analyst` <- `User`;
  `measurement_time` <- `Date` + `Time`. `Test run no.`, `Path`, `ID1..ID3`,
  the read-mode label and the raw-data label all go to `custom_info`.
* `device.model_number` is left None. The reader series is NOT stated in the
  file; the `Path` field often contains the control-software install directory
  (`...\BMG\PHERAstar\User\Data`, `...\BMG\CLARIOstar\User\Data`) but it is
  just as often a user data folder (`C:\Users\Lab user\Documents\Discovery\
  Data`), so it is recorded verbatim in `custom_info["path"]` - and, only when
  it matches the `\BMG\<name>\User\Data` shape, additionally as
  `custom_info["control_software_directory"]` - rather than promoted to a
  model number.
* `software.software_version` is left None. The MARS version appears only in a
  FILE NAME in this corpus ("MARS V3.40 V2 Output ..."), never in the bytes.
* No per-well sample identity exists in this export (the Microplate View raw
  grid has no Content row), so `Series.sample_identifier` and
  `Series.sample_role` are left unset rather than synthesised from `ID1` as
  the allotropy reference does.

Specification sources:
  PROVENANCE NOTE. Every statement about the byte-level layout above
  (delimiters, line endings, row padding, section order, the `Key: Value`
  metadata convention, the `Raw Data (...)` filter forms, the A-Z/a-z row
  labelling, sentinel handling and the date-order ambiguity) was
  reverse-engineered from the raw corpus files listed below together with the
  MIT-licensed allotropy reference implementation shipped in the same archive.
  No vendor manual was fetched or read in full during this work; the BMG /
  Agilent documents listed afterwards were located by web search and are cited
  as the applicable vendor documentation for the MARS export function BY TITLE
  AND URL ONLY. No chapter, section or page of them is relied on for any claim
  made above, and none of their content is paraphrased here.

  Primary evidence (read directly, in `raw_data/bmg_mars/`):
  * `16-02-29 14-34-46 Transcreener ADP2 FI.csv` - 384-well fluorescence,
    comma-padded CRLF, `Raw Data (580/620)`.
  * `MARS V3.40 V2 Output Missing line end separators.csv` - the same run
    exported without row padding and with bare-LF line endings (source of the
    jagged-row rule).
  * `16-03-03 13-25-45 472 QC 384 FI.csv`,
    `16-03-03 16-54-03 472 ABS 384 QC.csv` - sparse 384-well FI and absorbance
    (`Raw Data (485/520)`, `Raw Data (484)`).
  * `24-10-16 15-09-52 Luminescence 1536.csv` - 1536-well luminescence,
    `Raw Data (No filter)`, row labels A/G/M/S/Y/e (source of the lower-case
    row-label rule).
  * `BMG Labtech format.CSV` (`Raw Data (450 1)`) and
    `PHERAstar output file.CSV` (`Raw Data  (450)`) - 96-well absorbance;
    together the evidence for reading a trailing integer as a chromatic index
    rather than a wavelength.
  * `errors/file_with_no_delimiter_malformed.csv` - the `Key = Value` variant
    this parser rejects.
  * The sibling `*.json` ASM documents produced by allotropy for each of the
    above, used as ground truth for well addresses, well values, wavelengths
    and timestamps.
  * Benchling `allotropy` project, MIT licensed, `parsers/bmg_mars/`
    (bmg_mars_reader.py, bmg_mars_structure.py), in
    `reference_implementations/bmg_mars/` - read as format documentation for
    the header/`Raw Data` block boundary and the filter-string forms. See
    ALLOTROPY_LICENSE.txt.

  Applicable vendor documentation (located by web search this session; cited
  by title and URL, not read in full):
  * BMG LABTECH, "Omega Software Manual - Part III: MARS Data Analysis",
    version 5.11 (document number 0415F0045A per the file name).
    https://med-fom-avgaylab.sites.olt.ubc.ca/files/2018/04/0415F0045A-Software-Manual-Omega-5.11-Part-III.pdf
  * BMG LABTECH, "Software Manual - Part III: MARS Data Analysis",
    version 2.10 (PHERAstar).
    https://medicine.umich.edu/sites/default/files/PHERAstar_data%20analysis.pdf
  * BMG LABTECH, "Software Manual - Part II: Control Software", version 2.20
    (OPTIMA; document number 0413F0011A per the file name).
    https://www.tmd.ac.jp/cmn/gene/center/0413F0011A%20%20Software%20Manual%20OPTIMA%20Part%20II.pdf
  * Agilent Technologies, "MitoXpress Xtra & pH-Xtra Assay Data Visualization
    Tool User Guide" (publication S7888-10014 per the file name) - a
    third-party guide that documents exporting from MARS for downstream tools.
    https://www.agilent.com/cs/library/usermanuals/public/usermanual-data-visualization-tool-mitoxpress-phxtra-S7888-10014-en-agilent.pdf
  * Benchling, "BMG LabTech, MARS Configuration Guide".
    https://help.benchling.com/hc/en-us/articles/29043817765517-BMG-LabTech-MARS-Configuration-Guide
"""

from __future__ import annotations

import csv
import datetime as dt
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
    Quantity,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

# --------------------------------------------------------------------------- #
# Format constants
# --------------------------------------------------------------------------- #

#: Detection-mode labels MARS prints as a bare line, mapped to the schema's
#: measurement type and the unit the schema prescribes for that signal.
_READ_MODES: dict[str, tuple[MeasurementType, str]] = {
    "absorbance": (MeasurementType.ULTRAVIOLET_ABSORBANCE, "AU"),
    "fluorescence (fi)": (MeasurementType.FLUORESCENCE, "RFU"),
    "fluorescence": (MeasurementType.FLUORESCENCE, "RFU"),
    "luminescence": (MeasurementType.LUMINESCENCE, "RLU"),
}

#: Detection modes MARS can export but this parser deliberately refuses (see
#: the module docstring): their unit / wavelength semantics are unverifiable
#: against the corpus.
_UNSUPPORTED_READ_MODES: tuple[str, ...] = (
    "fluorescence polarisation",
    "fluorescence polarization",
    "time-resolved fluorescence",
    "tr-fret",
    "alphascreen",
    "nephelometry",
    "scattered light",
    "afc",
    "brightness",
)

#: Standard SBS plate geometries keyed by column count: columns -> (rows, cols).
_PLATE_BY_COLUMNS: dict[int, tuple[int, int]] = {
    3: (2, 3),  # 6
    4: (3, 4),  # 12
    6: (4, 6),  # 24
    8: (6, 8),  # 48
    12: (8, 12),  # 96
    24: (16, 24),  # 384
    48: (32, 48),  # 1536
    72: (48, 72),  # 3456
}

#: Values that mean "no reading here".
_NO_VALUE: frozenset[str] = frozenset(
    {"", "-", "nan", "n/a", "na", "ovrflw", "overflow", "over", "under", "undrflw"}
)

_CANDIDATE_DELIMITERS: tuple[str, ...] = (",", ";", "\t")

_RAW_DATA_RE = re.compile(r"^\s*Raw\s*Data\b(?:\s*\((?P<filters>[^)]*)\))?\s*$", re.I)
_KV_SPLIT = ": "

# Filter-string forms, tried in order. Each yields
# (excitation, excitation_bw, emission, emission_bw, trailing_index).
_F_NO_FILTER = re.compile(r"^no\s*filter$", re.I)
_F_PAIR_BW = re.compile(
    r"^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)$"
)
_F_PAIR = re.compile(r"^(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)$")
_F_TWO_TOKEN = re.compile(r"^(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)$")
_F_SINGLE_BW = re.compile(r"^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)$")
_F_SINGLE = re.compile(r"^(\d+(?:\.\d+)?)$")

_ROW_LABEL_RE = re.compile(r"^(?:[A-Za-z]|[A-Z]{2})$")
_TIME_RE = re.compile(
    r"^(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([AaPp])\.?[Mm]\.?)?$"
)
_DATE_RE = re.compile(r"^(\d{1,4})[/.-](\d{1,2})[/.-](\d{1,4})$")


# --------------------------------------------------------------------------- #
# Low-level helpers
# --------------------------------------------------------------------------- #
def _decode(raw: bytes) -> tuple[str, str]:
    """Return (text, encoding_label). utf-8 (BOM-tolerant) with latin-1 fallback."""
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def _sniff_delimiter(lines: list[str]) -> str:
    """Pick the delimiter that best explains the file.

    MARS lets the user choose the separator in the export dialog, so the
    delimiter is inferred from the line that splits into the most fields
    (the column-header row or a plate row, both of which are wide).
    """
    best, best_count = _CANDIDATE_DELIMITERS[0], -1
    for delim in _CANDIDATE_DELIMITERS:
        count = max((line.count(delim) for line in lines), default=0)
        if count > best_count:
            best, best_count = delim, count
    return best


def _to_float(cell: Any) -> float | None:
    """Locale-tolerant numeric coercion; None for blanks and sentinels."""
    if cell is None:
        return None
    if isinstance(cell, (int, float)):
        return float(cell)
    text = str(cell).strip()
    if text.lower() in _NO_VALUE:
        return None
    text = text.replace(" ", "").replace("\u00a0", "")
    if "," in text and "." in text:  # '1.234,56' -> dot groups, comma decimal
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:  # '0,234' -> comma is the decimal mark
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _row_index(label: str) -> int | None:
    """MARS row label -> 1-based row number.

    `A`..`Z` are rows 1..26 and MARS continues with lower case `a`..`z` for
    rows 27..52 (a 1536-well plate needs 32 rows, so its last row is `f`).
    A two-upper-letter `AA`, `AB`, ... label is accepted as 27, 28, ... for
    tolerance; no corpus file uses it.
    """
    if not label or not _ROW_LABEL_RE.match(label):
        return None
    if len(label) == 1:
        ch = label[0]
        if "A" <= ch <= "Z":
            return ord(ch) - ord("A") + 1
        return ord(ch) - ord("a") + 27
    return 26 + (ord(label[1]) - ord("A") + 1)


def _strip_trailing_blanks(fields: list[str]) -> list[str]:
    out = list(fields)
    while out and out[-1].strip() == "":
        out.pop()
    return out


# --------------------------------------------------------------------------- #
# Header block
# --------------------------------------------------------------------------- #
def _read_header_pairs(rows: list[list[str]]) -> tuple[dict[str, str], list[str]]:
    """Split a header block into `Key: Value` pairs and bare label cells.

    Every non-empty cell is inspected: cells containing ": " are split once on
    the FIRST occurrence (so `Path: C:\\Program Files...` keeps its drive
    letter), the rest are returned as bare labels in file order.
    """
    pairs: dict[str, str] = {}
    labels: list[str] = []
    for row in rows:
        for cell in row:
            text = (cell or "").strip()
            if not text:
                continue
            if _KV_SPLIT in text:
                key, value = text.split(_KV_SPLIT, 1)
                pairs[key.strip().rstrip(":").lower()] = value.strip()
            elif text.endswith(":"):
                # 'ID2:' with nothing after it - an empty, declared field.
                pairs[text[:-1].strip().lower()] = ""
            else:
                labels.append(text)
    return pairs, labels


def _resolve_read_mode(labels: list[str]) -> tuple[str, MeasurementType, str]:
    """Find the detection-mode label and map it. Raises on unknown/unsupported."""
    for label in labels:
        key = label.strip().lower()
        if key in _READ_MODES:
            mtype, unit = _READ_MODES[key]
            return label.strip(), mtype, unit
    for label in labels:
        key = label.strip().lower()
        for bad in _UNSUPPORTED_READ_MODES:
            if bad in key:
                raise ValueError(
                    f"BMG MARS detection mode {label.strip()!r} is not supported "
                    "by this parser: its signal unit and wavelength semantics "
                    "cannot be verified against the reference corpus. Supported "
                    "modes: Absorbance, Fluorescence (FI), Luminescence."
                )
    raise ValueError(
        "no BMG MARS detection-mode label (Absorbance / Fluorescence (FI) / "
        "Luminescence) found in the file header; header labels seen: "
        f"{labels[:8]!r}"
    )


def _parse_filters(
    filters: str | None, mtype: MeasurementType
) -> tuple[dict[str, float | None], dict[str, Any]]:
    """Interpret a `Raw Data (...)` filter string.

    Returns (wavelength fields, extra custom_info). The read mode selects the
    interpretation of the space-separated two-number form (see docstring).
    """
    fields: dict[str, float | None] = {
        "excitation_wavelength": None,
        "excitation_bandwidth": None,
        "emission_wavelength": None,
        "detector_wavelength": None,
        "detector_bandwidth": None,
    }
    extra: dict[str, Any] = {}
    if filters is None:
        return fields, extra
    text = filters.strip()
    if not text or _F_NO_FILTER.match(text):
        return fields, extra

    m = _F_PAIR_BW.match(text)
    if m:
        fields["excitation_wavelength"] = float(m.group(1))
        fields["excitation_bandwidth"] = float(m.group(2))
        fields["emission_wavelength"] = float(m.group(3))
        fields["detector_wavelength"] = float(m.group(3))
        fields["detector_bandwidth"] = float(m.group(4))
        return fields, extra

    m = _F_PAIR.match(text)
    if m:
        fields["excitation_wavelength"] = float(m.group(1))
        fields["emission_wavelength"] = float(m.group(2))
        fields["detector_wavelength"] = float(m.group(2))
        return fields, extra

    m = _F_TWO_TOKEN.match(text)
    if m:
        if mtype is MeasurementType.ULTRAVIOLET_ABSORBANCE:
            # '450 1' = 450 nm, chromatic/measurement index 1.
            fields["detector_wavelength"] = float(m.group(1))
            extra["raw_data_chromatic_index"] = float(m.group(2))
        else:
            fields["excitation_wavelength"] = float(m.group(1))
            fields["emission_wavelength"] = float(m.group(2))
            fields["detector_wavelength"] = float(m.group(2))
        return fields, extra

    m = _F_SINGLE_BW.match(text)
    if m:
        fields["detector_wavelength"] = float(m.group(1))
        fields["detector_bandwidth"] = float(m.group(2))
        if mtype is MeasurementType.FLUORESCENCE:
            fields["emission_wavelength"] = float(m.group(1))
        return fields, extra

    m = _F_SINGLE.match(text)
    if m:
        fields["detector_wavelength"] = float(m.group(1))
        if mtype is MeasurementType.FLUORESCENCE:
            fields["emission_wavelength"] = float(m.group(1))
        return fields, extra

    # Unrecognised optic description: keep it verbatim, invent no wavelength.
    extra["raw_data_filters_unparsed"] = text
    return fields, extra


# --------------------------------------------------------------------------- #
# Date / time
# --------------------------------------------------------------------------- #
def _parse_datetime(
    date_text: str | None, time_text: str | None
) -> tuple[dt.datetime | None, str | None]:
    """Combine the MARS `Date` and `Time` fields; returns (dt, order_assumption)."""
    if not date_text:
        return None, None
    m = _DATE_RE.match(date_text.strip())
    if not m:
        return None, None
    a, b, c = (int(m.group(1)), int(m.group(2)), int(m.group(3)))

    hour = minute = second = 0
    meridiem: str | None = None
    if time_text:
        tm = _TIME_RE.match(time_text.strip())
        if tm:
            hour, minute = int(tm.group(1)), int(tm.group(2))
            second = int(tm.group(3) or 0)
            meridiem = (tm.group(4) or "").upper() or None
            if meridiem == "P" and hour < 12:
                hour += 12
            elif meridiem == "A" and hour == 12:
                hour = 0

    # Year position: MARS writes a 4-digit year, last in every corpus file.
    if a > 31:
        year, first, secondf = a, b, c  # Y/M/D
        month, day = first, secondf
        assumption = None
    else:
        year = c
        assumption = None
        if a > 12:
            day, month = a, b  # D/M/Y, unambiguous
        elif b > 12:
            month, day = a, b  # M/D/Y, unambiguous
        elif meridiem is not None:
            month, day = a, b  # 12-hour clock -> US-style install -> M/D/Y
            assumption = "M/D/Y (inferred from 12-hour AM/PM time)"
        else:
            day, month = a, b  # 24-hour clock -> D/M/Y
            assumption = "D/M/Y (inferred from 24-hour time)"
        if assumption is not None and a == b:
            assumption = None  # both readings give the same date
    try:
        return dt.datetime(year, month, day, hour, minute, second), assumption
    except ValueError:
        return None, None


# --------------------------------------------------------------------------- #
# Data-block detection
# --------------------------------------------------------------------------- #
def _is_column_header(fields: list[str]) -> bool:
    """A plate-grid column-header row: empty first field then column numbers."""
    trimmed = _strip_trailing_blanks(fields)
    if len(trimmed) < 2 or trimmed[0].strip() != "":
        return False
    nums = [c.strip() for c in trimmed[1:]]
    if not all(c.isdigit() for c in nums):
        return False
    values = [int(c) for c in nums]
    return len(values) >= 2 and all(
        later > earlier for earlier, later in zip(values, values[1:])
    )


def _find_blocks(rows: list[list[str]]) -> list[tuple[int, list[int], int]]:
    """Locate every plate-grid block.

    Returns [(column_header_row_index, column_numbers, last_data_row_index)].
    """
    blocks: list[tuple[int, list[int], int]] = []
    idx = 0
    while idx < len(rows):
        if _is_column_header(rows[idx]):
            columns = [int(c.strip()) for c in _strip_trailing_blanks(rows[idx])[1:]]
            end = idx
            probe = idx + 1
            while probe < len(rows):
                first = (rows[probe][0] if rows[probe] else "").strip()
                if _row_index(first) is None:
                    break
                end = probe
                probe += 1
            if end > idx:
                blocks.append((idx, columns, end))
            idx = end + 1
            continue
        idx += 1
    return blocks


def _label_above(
    rows: list[list[str]], header_idx: int
) -> tuple[str | None, str | None]:
    """Nearest `Raw Data...` label line above `header_idx`.

    Returns (label_line, filter_string). The filter string is None when the
    label carries no parenthesis. Padded exports fill the rest of the label
    line with empty fields, so only the first non-empty CELL is inspected -
    never the raw text of the line.
    """
    for i in range(header_idx - 1, -1, -1):
        cells = [c.strip() for c in rows[i] if (c or "").strip()]
        if not cells:
            continue
        m = _RAW_DATA_RE.match(cells[0])
        if m:
            return cells[0], m.group("filters")
        break
    return None, None


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
def _geometry(
    columns: list[int], row_labels: list[str]
) -> tuple[int, int, int, dict[str, Any] | None]:
    """Return (rows, cols, well_count, mismatch_info) for the physical plate."""
    n_cols = len(columns)
    observed_rows = max((_row_index(r) or 0) for r in row_labels) if row_labels else 0
    std = _PLATE_BY_COLUMNS.get(n_cols)
    mismatch: dict[str, Any] | None = None
    if std is None:
        rows_, cols_ = max(observed_rows, 1), max(n_cols, 1)
        mismatch = {
            "reason": "printed column count does not match a standard SBS plate",
            "printed_columns": n_cols,
            "observed_row_extent": observed_rows,
        }
    else:
        rows_, cols_ = std
        if observed_rows > rows_:
            mismatch = {
                "reason": "observed row extent exceeds the plate implied by the "
                "printed column count",
                "implied_plate": f"{rows_}x{cols_}",
                "observed_row_extent": observed_rows,
            }
            rows_ = observed_rows
    return rows_, cols_, rows_ * cols_, mismatch


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
def parse_bmg_mars_file(  # noqa: C901, PLR0912, PLR0915
    file: Any,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse a BMG LABTECH MARS plate-grid CSV export into UnifiedPlateReaderOutput."""
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    text, encoding = _decode(raw)
    line_ending = "CRLF" if "\r\n" in text else "LF"
    raw_lines = [line.rstrip("\r") for line in text.split("\n")]
    if not any(line.strip() for line in raw_lines):
        raise ValueError("BMG MARS CSV export is empty")

    delimiter = _sniff_delimiter(raw_lines)
    rows: list[list[str]] = list(
        csv.reader(io.StringIO("\n".join(raw_lines)), delimiter=delimiter)
    )

    # Reject the Table-View (wells x cycles) layout up front: it is a genuinely
    # different shape, not a damaged plate grid.
    for row in rows[:40]:
        if row and row[0].strip().lower() == "well":
            raise ValueError(
                "this is a BMG MARS 'Table View' export (data block begins with a "
                "'Well' header, wells down the rows and cycles/wavelengths across "
                "the columns). This parser targets the 'Microplate View' plate-grid "
                "CSV export; kinetic and spectral Table-View CSVs are not supported."
            )

    blocks = _find_blocks(rows)
    if not blocks:
        raise ValueError(
            "no BMG MARS plate-grid data block found: expected a column-header row "
            "of the form ',1,2,3,...' followed by one line per plate row"
        )

    first_header_idx = blocks[0][0]
    pairs, labels = _read_header_pairs(rows[:first_header_idx])
    if not pairs:
        raise ValueError(
            "BMG MARS CSV header block contains no 'Key: Value' pairs (expected "
            "e.g. 'User: ...', 'Test name: ...', 'Date: ...'). The run cannot be "
            "attributed, so the file is rejected rather than parsed with empty "
            "metadata - this is the signature of the malformed export variant that "
            "writes 'Key = Value'."
        )

    read_mode_label, mtype, measure_unit = _resolve_read_mode(labels)

    measurement_time, date_assumption = _parse_datetime(
        pairs.get("date"), pairs.get("time")
    )

    # ---- build one group per plate-grid block --------------------------- #
    groups: list[MeasurementGroup] = []
    all_row_labels: list[str] = []
    all_columns: list[int] = []
    raw_data_labels: list[str] = []
    filter_extras: dict[str, Any] = {}
    geometry_mismatch: dict[str, Any] | None = None
    plate_rows = plate_cols = well_count = None

    for header_idx, columns, last_row_idx in blocks:
        label_line, filters = _label_above(rows, header_idx)
        if label_line is None:
            raise ValueError(
                "BMG MARS plate-grid block at line "
                f"{header_idx + 1} is not preceded by a 'Raw Data ...' label line; "
                "only raw measurement blocks are converted by this parser"
            )
        raw_data_labels.append(label_line)
        wl, extra = _parse_filters(filters, mtype)
        filter_extras.update(extra)

        block_row_labels: list[str] = []
        series: list[Series] = []
        for r in range(header_idx + 1, last_row_idx + 1):
            fields = rows[r]
            label = (fields[0] if fields else "").strip()
            if _row_index(label) is None:
                continue
            block_row_labels.append(label)
            for offset, col in enumerate(columns, start=1):
                cell = fields[offset] if offset < len(fields) else ""
                value = _to_float(cell)
                if value is None:
                    continue  # well not read / saturated: omit, never fabricate
                series.append(Series(location=f"{label}{col}", value=value))

        if not series:
            raise ValueError(
                f"BMG MARS plate-grid block at line {header_idx + 1} contains no "
                "numeric well values"
            )

        all_row_labels.extend(block_row_labels)
        all_columns = columns
        plate_rows, plate_cols, well_count, mismatch = _geometry(
            columns, block_row_labels
        )
        geometry_mismatch = geometry_mismatch or mismatch

        groups.append(
            MeasurementGroup(
                device_control=DeviceControl(
                    measurement_type=mtype,
                    detector_wavelength=(
                        Quantity(value=wl["detector_wavelength"], unit="nm")
                        if wl["detector_wavelength"] is not None
                        else None
                    ),
                    excitation_wavelength=(
                        Quantity(value=wl["excitation_wavelength"], unit="nm")
                        if wl["excitation_wavelength"] is not None
                        else None
                    ),
                    emission_wavelength=(
                        Quantity(value=wl["emission_wavelength"], unit="nm")
                        if wl["emission_wavelength"] is not None
                        else None
                    ),
                    detector_bandwidth=(
                        Quantity(value=wl["detector_bandwidth"], unit="nm")
                        if wl["detector_bandwidth"] is not None
                        else None
                    ),
                    excitation_bandwidth=(
                        Quantity(value=wl["excitation_bandwidth"], unit="nm")
                        if wl["excitation_bandwidth"] is not None
                        else None
                    ),
                ),
                measure_unit=measure_unit,
                domain=None,  # endpoint: one scalar per well
                series=series,
                plate_well_count=well_count,
                measurement_time=measurement_time,
                analytical_method_identifier=label_line,
            )
        )

    # ---- run-level metadata --------------------------------------------- #
    path_value = pairs.get("path")
    control_dir = None
    if path_value:
        m = re.search(r"[\\/]BMG[\\/]([^\\/]+)[\\/]User[\\/]Data\s*$", path_value)
        if m:
            control_dir = m.group(1)

    custom_info: dict[str, Any] = {
        "read_mode_label": read_mode_label,
        "raw_data_labels": raw_data_labels,
        "test_run_no": pairs.get("test run no."),
        "path": path_value,
        "control_software_directory": control_dir,
        "id1": pairs.get("id1"),
        "id2": pairs.get("id2"),
        "id3": pairs.get("id3"),
        "date_text": pairs.get("date"),
        "time_text": pairs.get("time"),
        "date_order_assumed": date_assumption,
        "printed_column_numbers": all_columns,
        "observed_row_labels": all_row_labels,
        "observed_row_extent": (
            max((_row_index(r) or 0) for r in all_row_labels)
            if all_row_labels
            else None
        ),
        "plate_geometry_mismatch": geometry_mismatch,
        "csv_delimiter": delimiter,
        "csv_line_ending": line_ending,
        "n_raw_data_blocks": len(blocks),
    }
    custom_info.update(filter_extras)
    # Any header key we did not map explicitly is still preserved.
    mapped = {
        "user",
        "path",
        "test run no.",
        "test name",
        "date",
        "time",
        "id1",
        "id2",
        "id3",
        "test id",
    }
    for key, value in pairs.items():
        if key not in mapped:
            custom_info.setdefault(f"header_{key}", value)

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=str(file_name).replace("\\", "/").rsplit("/", maxsplit=1)[-1],
            raw_file_format="csv",
            encoding=encoding,
        ),
        software=SoftwareMetadata(software_name="MARS"),
        device=DeviceMetadata(
            manufacturer=Manufacturer.BMG_LABTECH,
            model_number=None,  # the reader series is not stated in this export
            supported_measurement_types=[mtype],
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=pairs.get("test id") or None,
            experiment_type=ExperimentType.ENDPOINT,
            protocol_name=pairs.get("test name") or None,
            analyst=pairs.get("user") or None,
            measurement_time=measurement_time,
            container_type=(f"{well_count}-well plate" if well_count else None),
            well_count=well_count,
            plate_layout_rows=plate_rows,
            plate_layout_columns=plate_cols,
        ),
        custom_info=custom_info,
    )

    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)
