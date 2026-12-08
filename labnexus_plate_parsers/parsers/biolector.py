r"""Parser: m2p-labs / Beckman Coulter BioLector I, II, Pro and XT raw exports.

Converts the raw result files written by the BioLector's own control software
into UnifiedPlateReaderOutput.  The only software identification the files
themselves carry is a version string: "FILE_VERSION" (BioLector I),
"[biolection_version]" / "[hmi_version]" (BioLector II/Pro) and
"HmiVersion" / "CsvFileVersion" (XT).  Accordingly software_name is set to
"BioLection" only for the II/Pro layout, whose own key names it, and is left
None for the BioLector I and XT layouts, which name no software at all.

EVIDENCE BASE FOR THIS DESCRIPTION
  Every layout statement below was reverse-engineered from the raw corpus
  files listed under "Specification sources" and cross-read against the
  bundled bletl source (reference_implementations/bletl_src/parsing/bl1.py and
  blpro.py), which is the reference parser for the BioLector I/II/Pro raw
  formats.  No vendor file-format specification was available; the vendor
  pages that were consulted are product pages and do not document the export
  layout.  bletl itself contains no XT parser, so the XT layout (Layout C)
  rests on the corpus file alone and is flagged as such where it matters.

The BioLector is an online-monitoring microbioreactor: a shaken microtiter
plate (FlowerPlate) is scanned well-by-well, cycle after cycle, through a set
of optical "filtersets" (also called measurement channels).  Every filterset
is an independent kinetic trace over the whole plate, so one raw file holds
one time series per (filterset, well) pair.

Three distinct on-disk layouts exist.  All three are semicolon-delimited text;
only the XT is wrapped in a zip container.

================================================================================
GENERATION DETECTION (first bytes / first line)
================================================================================
  bytes start with "PK\x03\x04"      -> zip container  -> BioLector XT
  first line starts "FILENAME;"      -> BioLector I  ("BL1", FILE_VERSION 3.3)
  first line starts "=====process="  -> BioLector II / Pro (BioLection 3.x)
  first line starts "=====parameters" -> REJECTED: file re-saved/edited by the
                                        BioLection analysis software (the raw
                                        measurement table has been replaced by
                                        a wide, already-processed matrix).
  first line starts "FILE NAME;"     -> REJECTED: "*_TRANSFORM_CALI*.csv"
                                        calibrated/transformed BioLection
                                        export (see "Rejected variants").

II vs. Pro cannot be read off a dedicated model field - the two write the same
BioLection 3.x container.  They are told apart by the column set of the data
table, cross-checked against the filter-module id range:
  * "Temp_up" / "Temp_down" / "Temp_water" columns   -> BioLector Pro
  * "T_UC_HumSensor_analog" / "T_WB_heating_rod" columns (the Pro names
    absent)                                          -> BioLector II
  * if neither or both, the filter-module id range decides: all 2xx -> Pro,
    all 4xx -> II (ranges as OBSERVED IN THIS CORPUS only: 2xx Pro, 4xx II,
    5xx XT).
  * if nothing discriminates, model_number stays "BioLector II/Pro".
Note the column set also varies WITHIN a generation: the Pro files here are
24 columns wide at hmi_version 1.133 and 44 columns wide (adding "Ch1-MP" ..
"Ch5-FB" microfluidics channels) at 1.131, so the microfluidics columns are
recorded as evidence but are not used to decide.  All evidence, including the
resolved model, is written to custom_info["generation_detection"].

================================================================================
LAYOUT A - BioLector I  (".csv", latin-1, CRLF, ';' separator, '.' decimal)
================================================================================
Fixed-position header, lines 0..10 (field indices are 0-based, ';'-split):

  0   FILENAME;<instrument-side path of the file>
  1   PROTOCOL;<protocol name>
  2   FILE_VERSION;3.3;            <- only "3.3" is supported
  3   DATE START;YYYY-MM-DD;HH:MM:SS
  4   DATE END;YYYY-MM-DD;HH:MM:SS;;Last Reading;<int>;Timestamp;<int>
      (DATE END == DATE START means the run did not finish; then it is dropped)
  5   DEVICE;<device id, e.g. "CX_0096A9B" or "BL098-CX_177C8B">
  6   USER;<user>;COMMENT;<comment or "no comment available">
  7   PLATETYPE;<e.g. MTP-48-Flowerplate>;LOT;<lot, e.g. "1724-hc-Temp30"
      or "UNKOWN"/"UNKNOWN" (sic) when unset>
  8   MTP ROWS;<int>               <- physical plate rows (6 for a FlowerPlate)
  9   MTP COLUMNS;<int>            <- physical plate columns (8)
  10  FILTERSETS;<n>;REFERENCE_MODE;<n>;MULTI_PMT;<n>;
  11  (blank)

Then the filterset block.  Its header line starts with "FILTERSET;":

  FILTERSET;FILTERNAME;EX [nm];EM [nm];LAYOUT;FILTERNR;GAIN;
  PHASESTATISTICSSIGMA;SIGNALQUALITYTOLERANCE;REFERENCE VALUE;EM2 [nm];GAIN2;
  PROCESS PARAMETER

One line per filterset follows (note the leading space in " 1;Biomass;..."),
padded with empty fields once the filtersets run out.  Columns 12/13 of EVERY
line in this block carry an unrelated key/value list of process setpoints,
which continues past the last filterset line:

  ;;;;;;;;;;;;SET TEMPERATURE [<degree sign>C];30.00
  ;;;;;;;;;;;;SET HUMIDITY [rH];95.00
  ;;;;;;;;;;;;SET O2 [%];20.95
  ;;;;;;;;;;;;SET CO2 [%];0.00
  ;;;;;;;;;;;;SET SHAKER FREQUENCY [rpm];1400.00
  ;;;;;;;;;;;;SET CYCLE TIME [min];10
  ;;;;;;;;;;;;SET EXP TIME [h];-1        <- -1 / large negative = "unset"

The measurement table starts at the line beginning "READING;WELLNUM":

  READING;WELLNUM;CONTENT;DESCRIPTION;FILTERSET;TIME [h];AMPLITUDE;PHASE;
  ACT TEMP [<degree>C];ACT HUMIDITY [rH];ACT O2 [%];ACT CO2 [%];COMMENTS
  [;TEMP CHAMBER;TEMP TABLE;TEMP BOTTLE]      <- 3 optional trailing columns

Row kinds are keyed by the first field:
  "R"    reference (blank/lamp) reading of ONE filterset, written immediately
         before that filterset's well block; WELLNUM empty.
  "C<n>" measurement of one well in cycle <n> (n is 1-based, not zero padded).
  "K"    event/comment line (WELLNUM/FILTERSET empty, text in COMMENTS);
         these lines have one extra trailing field.
TIME [h] is elapsed hours since DATE START (0.01973 h = 71.028 s).  Wells are
scanned in a serpentine order (A01..A08, B08..B01, C01..), so every well of a
cycle carries its own timestamp; see "Time axis" below.

================================================================================
LAYOUT B - BioLector II / Pro  (".csv", UTF-8, BOM optional, ';' separator)
================================================================================
An ini-like metadata head followed by one flat measurement table.  Section
headers are lines wrapped in '=' of varying width (the count of '=' and the
inner spacing carry no meaning):

  =====process=====            [process]  run-level ids + referencing values
  =====protocol=====
  ====== main ======           [main]     protocol name, user, comment, plate
  ====== channels ======       [channels] [no_filterset] <n>
  ===== measurement channels ===== (repeated, all keys share one section dict)
  ====== process ======        [process]  setpoints (temperature/humidity/...)
  =====temperature-profile=====, ... , =====pause-profile=====
  =====LAM=====, ====== microfluidics settings ======
  ====== fermentations ======  [fermentations] [no_fermentation] <n>
  ===== fermentation =====     (repeated, 48/32x) well -> content mapping
  =====data=====               <- measurement table starts on the NEXT line
  =====end_process=====        [end_process] [end_date_time] YYYY-MM-DD, HH:MM:SS

Settings are "[key] value" lines; the value may be empty.  Keys inside the
repeated sections are prefixed with a zero-padded ordinal, so all repeats can
be merged into one dict per section name without collisions:
  [01_name] Biomass       [01_filter_id] 201   [01_filter_type] Intensity
  [01_gain_1] 3           [01_gain_2] 1        [01_calibration]
  [001_well] A01          [001_content] X1     [001_description]
Reference values/gains live in [process] under a NAME-suffixed key, e.g.
  [01_reference_value_Biomass] 121.779999   [01_reference_gain_Biomass] 4
  [02_reference_value_pH(HP8)] 100.000000   [02_gain_pH(HP8)] 7
Relevant [process]/[main] keys: start_date_time ("YYYY-MM-DD, HH:MM:SS"),
hardware_id, file_version_number (only "0.0.0" is supported), hmi_version,
internal_referencing, is_compressed, referencing, biolection_version, mtp,
mtp-rows, mtp-columns, mtp-lot, layout, temperature, humidity, frequency,
cycle-time (s), exp-time, o2, co2.

The data section's FIRST line is its own column header and IS used by this
parser (it differs between II and Pro, and between file versions):
  Type;Cycle;Well;Filterset;Time;Amp_1;Amp_2;AmpRef_1;AmpRef_2;Phase;Cal;
  <generation-specific environment/diagnostics columns...>
Row kinds (first field): "M" measurement, "R" reference, "P" process/
environment sample, "C" comment/event, "F" fluidics, "N" valve/module action.
Field counts vary by row kind (e.g. 40 for M, 45 for P, 25 for F, 6 for N) and
may be shorter than the header; missing trailing fields are read as empty.
Only lines whose second character is ';' (i.e. a one-character row type) are
data rows - this skips repeated in-table header lines.
  * Cycle  - zero-padded 1-based integer.
  * Well   - zero-padded 1-based well ORDINAL ("001"), resolved to an address
             through the [fermentation] "<ord>_well" map.  This map is also
             correct for MF32 microfluidics plates (where only rows C..F are
             cultivation wells), so no positional well-numbering rule is used.
  * Filterset - zero-padded filterset number ("01"), matching "<nn>_no".
  * Time   - INTEGER SECONDS since start (not hours as in Layout A).
  * Amp_1/Amp_2   - raw detector amplitude(s) of the two PMT/gain stages.
  * AmpRef_1/_2   - the device's internally referenced amplitude, i.e.
                    Amp_1 * REFERENCE_VALUE / (R-row Amp_1 of that cycle).
                    Derived, therefore NOT emitted (see "Raw-only policy").
  * Phase  - phase shift in degrees (the optode read-out of pH/DO channels).
  * Cal    - the device's calibrated pH / DO(%) value; derived, NOT emitted.
  * "REFOVERLD" may appear instead of a number in AmpRef_1/AmpRef_2 (reference
    detector overload).  Such rows are kept (Amp_1 is unaffected) and counted
    in custom_info["data_quality"]["refoverld_rows"].
  * Sentinels -9999.00 and -1000.00 in environment columns mean "not
    measured" and become None in the auxiliary traces.

================================================================================
LAYOUT C - BioLector XT  (".zip" container, CsvFileVersion "1.0.0")
================================================================================
Zip members (prefix = the run's seed name):
  <seed>.meta                 JSON: BioLectorId, XtId, CsvFileVersion, Start,
                              End (ISO-8601 with offset), HmiVersion, Id,
                              ProcessId, ProtocolId, SeedName
  <seed>.csv                  the measurement table (UTF-8, ';' separated)
  <seed>.json                 the protocol: Name, Comment, LotId, CycleTime
                              ("HH:MM:SS"), InitialTemperature, InitialRpm,
                              UseHumidityControl, GassingMode, Microplate
                              {Name, ChipType, CultivationLabels[]},
                              Layout {MeasuredCultivationLabels[],
                              CultivationLabelDescriptionsMap, start volumes},
                              Channels[] {Id, Name, Gain1, Gain2, Calibration,
                              Filter{Id, Name, FilterType, Gain}}
  <seed>_filterlist.json      catalogue of the instrument's filter modules:
                              {Id, Name, FilterType, Ex, Em, Em2, Gain, ...};
                              the ONLY place XT excitation/emission
                              wavelengths appear - looked up by Filter.Id
  <seed>_filterconfig.json    filter wheel position -> FilterId
  <seed>_filtersettings.json  per-filter LedRelativePower/PhaseOffset/RefValue
  <seed>_settings.ini         instrument service settings (not read)
  <seed>.log, <seed>*.scripts firmware log / Lua profile scripts (not read)

The CSV's first line is its own column header, same dialect as Layout B:
  Type;Cycle;Well;Filterset;Time;Amp_1;Amp_2;AmpRef_1;AmpRef_2;Phase;Cal;
  T-MTP;O2;CO2;Shaker;Service;User_Comment;Sys_Comment;Reservoir;MF_Volume;
  TotalVolume;T_UC_PT100;T_LC_PT100;T_WB_heating_pad;...
Differences from Layout B:
  * "Well" is already an ALPHANUMERIC address ("A01"), not an ordinal.
  * "Cycle"/"Time" are zero-padded ("001", "000066"); Time is still seconds.
  * "Filterset" is NOT zero-padded ("1") and refers to Channels[].Id.
  * Row kind "I" (instrument info) additionally occurs; cycle "000" holds
    pre-run F/C rows.
  * The physical plate grid is not stated numerically: rows/columns are taken
    from the extent of Microplate.CultivationLabels (e.g. A01..F08 -> 6x8).

================================================================================
SCHEMA MAPPING
================================================================================
* One MeasurementGroup per OPTICAL filterset (never per well): the group's
  device_control carries that filterset's measurement type, wavelengths (only
  where the file states them), and detector_gain; `domain` is that filterset's
  own elapsed-time axis in seconds; one Series per well.  A file with two
  Biomass filtersets at different gains yields two groups.
* measurement_type per filterset:
    scattered-light biomass  -> MeasurementType.TURBIDITY,     unit "AU"
    other intensity channels -> MeasurementType.FLUORESCENCE,  unit "RFU"
  Layout B/C state the kind in "<nn>_filter_type" / Filter.FilterType
  ("Intensity" | "pH" | "DO"); an Intensity channel is classified as biomass
  when its name starts with "Biomass" or "BS".  Layout A has no type column,
  so the FILTERNAME is used: "Biomass"/"BS*" -> turbidity, "pH*" -> pH optode,
  "pO2*"/"DO*" -> DO optode, anything else -> fluorescence (e.g. "GFP").
* Wavelengths: EX/EM come from the filterset table (Layout A) or from
  <seed>_filterlist.json via Filter.Id (Layout C).  Layout B states NO
  wavelengths anywhere, so they stay None rather than being guessed from the
  filter id.  For scattered light (ex == em) the value is reported as BOTH
  excitation_wavelength and detector_wavelength; for fluorescence as
  excitation_wavelength / emission_wavelength.
* pH and DO optode channels are NOT emitted as measurement groups.  Their
  read-out is a phase shift in degrees, for which schema v2 offers no
  MeasurementType (absorbance/fluorescence/luminescence/turbidity/temperature
  all misdescribe it), and the calibrated pH/DO value is a derived quantity.
  They are instead recorded verbatim under
  custom_info["optode_channels"] = [{filterset, name, filter_type, gain,
  excitation_nm, emission_nm, quantity: "phase shift", unit: "deg",
  times_s: [...], phase_by_well: {"A01": [...], ...}, calibration: {...}}],
  so no measured number is lost.
* Auxiliary traces on every group, aligned to that group's domain and taken
  from the same rows the domain came from: "temperature" (C, from the primary
  compartment sensor: ACT TEMP / Temp_up / T-MTP / T_UC_PT100, whichever the
  generation writes - the column actually used is named in
  custom_info["temperature_source_column"]), further "temperature (<column>)"
  traces for the remaining temperature sensors, "humidity" (%), "O2" (%),
  "CO2" (%), "shaker" (rpm) and, where the file has R rows for that filterset,
  "reference amplitude" (the per-cycle blank reading, same unit as the group).
* Temperature is never emitted as a well series.
* ExperimentMetadata: experiment_type=KINETIC, measurement_time=run start,
  container_type=plate type string, plate_layout_rows/_columns = the PHYSICAL
  grid (MTP ROWS/COLUMNS, [mtp-rows]/[mtp-columns], or the extent of the XT
  CultivationLabels), well_count = rows*columns.  The number of wells actually
  cultivated (32 on an MF32 plate) is a separate custom_info entry.
* Every remaining vendor field is copied into metadata.custom_info, including
  the full filterset table, process setpoints, event/comment log, lot numbers
  and per-well optode calibration coefficients.

RAW-ONLY POLICY
  Only quantities present verbatim in the file are emitted as measurements.
  The series values are the RAW, UNREFERENCED detector amplitude (Layout A
  "AMPLITUDE", Layout B/C "Amp_1").  The device- or software-derived
  quantities - AmpRef_1/AmpRef_2 (internally referenced amplitude) and Cal
  (calibrated pH/DO) - are deliberately not emitted, matching this suite's
  rejection of BioLection TRANSFORM/calibrated exports.  Because the per-cycle
  blank reading is kept as the "reference amplitude" auxiliary trace and the
  filterset's REFERENCE VALUE is in custom_info, a consumer can reproduce the
  referenced signal exactly as
      referenced = Amp_1 * reference_value / reference_amplitude(cycle)

TIME AXIS (a documented approximation)
  The BioLector scans wells sequentially, so within one cycle each well has
  its own timestamp (they drift later by up to the plate scan duration).  A
  MeasurementGroup has exactly one shared `domain`, so for each cycle this
  parser uses the SMALLEST time value present in that cycle's filterset block
  - i.e. the timestamp of the first well read, a value taken verbatim from the
  file.  The magnitude of what this collapses is measured and reported per
  filterset in custom_info["time_axis"]; the per-well timestamps remain in the
  raw file.  Cycle order follows the file; a repeated (cycle, well) entry
  keeps the first occurrence and is counted in custom_info["data_quality"].

REJECTED VARIANTS (raise ValueError)
  * "=====parameters=====" head: BioLection-edited/exported matrix.
  * "FILE NAME;" head: *_TRANSFORM_CALIBIOMASS_CALIPH_*.csv - a BioLection
    export of CALIBRATED biomass/pH/DO in a wide "WELL No.;CONTENT;...;
    READING ->" matrix, with a different header dialect (dotted dates,
    FILTERNO instead of FILTERNR, extra Calibration/Criterion columns).
    Emitting it would present transformed values as raw measurements.
  * BioLector I FILE_VERSION other than "3.3"; BioLector II/Pro
    file_version_number other than "0.0.0"; XT CsvFileVersion other
    than "1.0.0" (unknown dialect - refuse rather than mis-parse).
  * a zip without a "*.meta" member, or any file whose head matches none of
    the known layouts.
  * a file with no measurement rows at all.

Specification sources:
  PRIMARY (the layouts above were derived from these):
  * The raw corpus files, read byte-wise:
      Layout A: raw_data/biolector/BL1/JH_ShakerSteps_20170302_070206.csv,
        NT_1400_BS20BS10_15min_20160222_151645.csv,
        NT_1200rpm_30C_DO-GFP75-pH-BS10_12min_20171221_121339.csv,
        example_with_cal_data_NT_1400rpm_30C_BS20-pH-DO_10min_20180607_115856.csv
        (all FILE_VERSION 3.3)
      Layout B: raw_data/biolector/BLII/16-SiS_1200rpm_BS4_DO_pH_30C-SiS-
        2020-04-29-13-48-38.csv (biolection_version 3.18.4.0) and
        raw_data/biolector/BLPro/*.csv (biolection_version 3.16.74.0 /
        hmi_version 1.131-1.133; all file_version_number 0.0.0)
      Layout C: raw_data/biolector/BLXT/4_BG_test.zip
        (CsvFileVersion 1.0.0, HmiVersion 1.6.1)
      Rejected variants: raw_data/biolector/BL1/NT_1400_BS20BS10_15min_
        20160222_151645_TRANSFORM_CALIBIOMASS_CALIPH_CALI....csv and
        raw_data/biolector/incompatible_files/BL2-file-saved-with-biolection.csv
  * bletl source bundled with this corpus as format documentation:
    reference_implementations/bletl_src/parsing/bl1.py (header field positions,
    filterset block extent, R/C/K row kinds, referencing formula) and
    .../blpro.py (section/setting grammar, row kinds, well-ordinal mapping,
    seconds-based time axis, REFOVERLD handling).  It carries no XT parser.
  * "bletl - A Python package for integrating BioLector microcultivation
    devices in the Design-Build-Test-Learn cycle", Engineering in Life
    Sciences (publisher page retrieved this session):
    https://analyticalsciencejournals.onlinelibrary.wiley.com/doi/full/10.1002/elsc.202100108
    open-access copy: https://pmc.ncbi.nlm.nih.gov/articles/PMC8961055/
  * bletl documentation (parsing entry points and data structures):
    https://bletl.readthedocs.io/en/latest/

  CONSULTED BUT NOT LOAD-BEARING (vendor product pages located by search this
  session; titles as returned.  They describe the instrument, not the export
  file layout, and no statement above is taken from them):
  * "BioLector XT Microbioreactor" - https://www.beckman.com/microbioreactor/biolector-xt
  * "BioLector XT Modules" - https://www.beckman.com/microbioreactor/biolector-xt/modules
  * "Calibration Data Sheets" - https://www.beckman.com/microbioreactor/biolector-xt/calibration

  Terminology used above (FlowerPlate, filterset, Biomass/scattered light,
  pH(HP8) and DO(PSt3) optodes, MTP-48-Flowerplate / MTP_MF32-FlowerPlate,
  gain, referencing) is taken verbatim from the corpus files' own field names
  and values, not from vendor documentation.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import zipfile
from typing import Any

from labnexus_plate_parsers.schema import (
    AuxiliarySeries,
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

__all__ = ["parse_biolector_file"]

# Environment sentinels used by the BioLection firmware for "not measured".
_ENV_SENTINELS = (-9999.0, -1000.0)

_SUPPORTED_BL1_VERSIONS = ("3.3",)
_SUPPORTED_BLPRO_VERSIONS = ("0.0.0",)
_SUPPORTED_XT_VERSIONS = ("1.0.0",)

# Primary compartment-temperature column, per generation, in priority order.
_PRIMARY_TEMP_COLUMNS = ("T-MTP", "Temp_up", "T_UC_PT100")
# Further temperature sensors that are carried as extra auxiliary traces.
_OTHER_TEMP_COLUMNS = (
    "Temp_down",
    "Temp_water",
    "T_LC_PT100",
    "T_UC_PT100",
    "T_WB_heating_pad",
    "T_WB_heating_rod",
    "T_UC_HumSensor_analog",
    "T_UC_HumSensor_digital",
)
_BIOMASS_NAME_PREFIXES = ("biomass", "bs")
_PH_NAME_PREFIXES = ("ph",)
_DO_NAME_PREFIXES = ("po2", "do", "o2-hc")


# --------------------------------------------------------------------------- #
# small scalar helpers
# --------------------------------------------------------------------------- #
def _f(text: Any) -> float | None:
    """Parse a numeric cell; '' / whitespace / non-numeric -> None."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _i(text: Any) -> int | None:
    v = _f(text)
    return int(v) if v is not None else None


def _env(text: Any) -> float | None:
    """Like :func:`_f`, but maps the firmware's 'not measured' sentinels."""
    v = _f(text)
    if v is None or v in _ENV_SENTINELS:
        return None
    return v


def _s(text: Any) -> str | None:
    if text is None:
        return None
    s = str(text).strip()
    return s or None


def _field(row: list[str], idx: int | None) -> str:
    """Column access that tolerates rows shorter than the header."""
    if idx is None or idx < 0 or idx >= len(row):
        return ""
    return row[idx]


def _dt(value: str | None, fmt: str) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.strptime(value.strip(), fmt)
    except ValueError:
        return None


def _grid_from_addresses(addresses: list[str]) -> tuple[int | None, int | None]:
    """Physical (rows, columns) from the extent of a list of well addresses."""
    rows: set[str] = set()
    cols: set[int] = set()
    for a in addresses:
        m = re.fullmatch(r"([A-Za-z]+)0*(\d+)", a.strip())
        if m:
            rows.add(m.group(1).upper())
            cols.add(int(m.group(2)))
    if not rows or not cols:
        return None, None
    return len(rows), max(cols)


# --------------------------------------------------------------------------- #
# intermediate, generation-independent representation
# --------------------------------------------------------------------------- #
class _Channel:
    """One filterset / measurement channel and its collected readings."""

    def __init__(
        self,
        number: int,
        name: str | None,
        kind: str,
        *,
        filter_id: str | None = None,
        gain: float | None = None,
        gain_2: float | None = None,
        excitation_nm: float | None = None,
        emission_nm: float | None = None,
        reference_value: float | None = None,
        reference_gain: float | None = None,
        calibration: Any = None,
        raw: dict[str, Any] | None = None,
    ) -> None:
        self.number = number
        self.name = name
        self.kind = kind  # "biomass" | "fluorescence" | "ph" | "do"
        self.filter_id = filter_id
        self.gain = gain
        self.gain_2 = gain_2
        self.excitation_nm = excitation_nm
        self.emission_nm = emission_nm
        self.reference_value = reference_value
        self.reference_gain = reference_gain
        self.calibration = calibration
        self.raw = raw or {}
        # cycle -> {well: (time_s, amplitude, phase)}
        self.cycles: dict[int, dict[str, tuple[float | None, float | None, float | None]]] = {}
        self.cycle_order: list[int] = []
        # cycle -> environment dict of the row that defined the cycle's time
        self.cycle_env: dict[int, dict[str, float | None]] = {}
        self.cycle_reference: dict[int, float | None] = {}
        self.duplicate_rows = 0

    def add(
        self,
        cycle: int,
        well: str,
        time_s: float | None,
        amplitude: float | None,
        phase: float | None,
        env: dict[str, float | None],
        reference: float | None,
    ) -> None:
        block = self.cycles.get(cycle)
        if block is None:
            block = self.cycles[cycle] = {}
            self.cycle_order.append(cycle)
            self.cycle_reference[cycle] = reference
        if well in block:
            self.duplicate_rows += 1
            return
        block[well] = (time_s, amplitude, phase)
        # The cycle's domain point is the earliest well time in the block; keep
        # the environment readings of that same row.
        prev = self.cycle_env.get(cycle)
        if prev is None or (
            time_s is not None
            and prev.get("_time") is not None
            and time_s < float(prev["_time"])  # type: ignore[arg-type]
        ):
            env = dict(env)
            env["_time"] = time_s
            self.cycle_env[cycle] = env


class _Run:
    """Everything one raw file says, in a generation-independent shape."""

    def __init__(self) -> None:
        self.model_number: str = "BioLector"
        self.generation: str = "unknown"
        self.software_name: str | None = None
        self.software_version: str | None = None
        self.device_identifier: str | None = None
        self.raw_file_format: str = "csv"
        self.encoding: str | None = None
        self.protocol_name: str | None = None
        self.experiment_identifier: str | None = None
        self.analyst: str | None = None
        self.start: dt.datetime | None = None
        self.container_type: str | None = None
        self.plate_rows: int | None = None
        self.plate_columns: int | None = None
        self.channels: list[_Channel] = []
        self.well_contents: dict[str, str] = {}
        self.well_descriptions: dict[str, str] = {}
        self.temperature_column: str | None = None
        self.other_temperature_columns: list[str] = []
        self.custom: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self.refoverld_rows = 0
        self.original_file_path: str | None = None


# --------------------------------------------------------------------------- #
# channel classification
# --------------------------------------------------------------------------- #
def _classify(name: str | None, filter_type: str | None) -> str:
    """Map a filterset to 'biomass' | 'fluorescence' | 'ph' | 'do'."""
    n = (name or "").strip().lower()
    t = (filter_type or "").strip().lower()
    if t == "ph":
        return "ph"
    if t in ("do", "o2"):
        return "do"
    if t == "intensity":
        return "biomass" if n.startswith(_BIOMASS_NAME_PREFIXES) else "fluorescence"
    # No filter_type column (BioLector I): classify by filter name.
    if n.startswith(_BIOMASS_NAME_PREFIXES):
        return "biomass"
    if n.startswith(_PH_NAME_PREFIXES):
        return "ph"
    if n.startswith(_DO_NAME_PREFIXES):
        return "do"
    return "fluorescence"


# --------------------------------------------------------------------------- #
# Layout A: BioLector I
# --------------------------------------------------------------------------- #
def _parse_bl1(text: str, run: _Run) -> None:  # noqa: C901, PLR0912, PLR0915
    lines = text.split("\n")
    header_idx = None
    for i, line in enumerate(lines):
        if line.startswith("READING;WELLNUM"):
            header_idx = i
            break
    if header_idx is None:
        raise ValueError(
            "BioLector I file has no 'READING;WELLNUM' measurement-table header; "
            "this is not a raw BioLector I export."
        )

    head = [line.rstrip("\r") for line in lines[:header_idx]]

    def hfield(row: int, idx: int) -> str:
        if row >= len(head):
            return ""
        parts = head[row].split(";")
        return parts[idx] if idx < len(parts) else ""

    version = _s(hfield(2, 1))
    if version not in _SUPPORTED_BL1_VERSIONS:
        raise ValueError(
            f"Unsupported BioLector I FILE_VERSION {version!r}; "
            f"supported: {', '.join(_SUPPORTED_BL1_VERSIONS)}."
        )

    run.generation = "BL1"
    run.model_number = "BioLector I"
    # The BioLector I header names no software, only a file version.
    run.software_name = None
    run.software_version = version
    run.original_file_path = _s(hfield(0, 1))
    run.protocol_name = _s(hfield(1, 1))
    run.device_identifier = _s(hfield(5, 1))
    run.analyst = _s(hfield(6, 1))
    run.start = _dt(f"{hfield(3, 1)} {hfield(3, 2)}", "%Y-%m-%d %H:%M:%S")
    end = _dt(f"{hfield(4, 1)} {hfield(4, 2)}", "%Y-%m-%d %H:%M:%S")
    run.container_type = _s(hfield(7, 1))
    run.plate_rows = _i(hfield(8, 1))
    run.plate_columns = _i(hfield(9, 1))

    comment = _s(hfield(6, 3))
    if comment == "no comment available":
        comment = None

    run.custom.update(
        {
            "file_version": version,
            "date_end": end.isoformat() if (end and end != run.start) else None,
            "last_reading": _i(hfield(4, 5)),
            "firmware_timestamp": _s(hfield(4, 7)),
            "user_comment": comment,
            "plate_lot": _s(hfield(7, 3)),
            "n_filtersets_declared": _i(hfield(10, 1)),
            "reference_mode": _s(hfield(10, 3)),
            "multi_pmt": _s(hfield(10, 5)),
        }
    )

    # ---- filterset block + the process-setpoint key/value list in cols 12/13
    fs_start = None
    for i, line in enumerate(head):
        if line.startswith("FILTERSET;"):
            fs_start = i
            break
    if fs_start is None:
        raise ValueError("BioLector I file has no 'FILTERSET;' block.")

    fs_header = head[fs_start].split(";")
    fs_rows: list[list[str]] = []
    setpoints: dict[str, str | None] = {}
    for line in head[fs_start + 1 :]:
        if not line.strip(";").strip():
            break
        parts = line.split(";")
        key = _s(parts[12]) if len(parts) > 12 else None
        if key:
            setpoints[key] = _s(parts[13]) if len(parts) > 13 else None
        if _s(parts[0]):
            fs_rows.append(parts)
    run.custom["process_setpoints"] = setpoints

    filtersets_raw: list[dict[str, Any]] = []
    for parts in fs_rows:
        record = {
            fs_header[j].strip(): _s(parts[j])
            for j in range(min(len(fs_header), len(parts)))
            if fs_header[j].strip() and fs_header[j].strip() != "PROCESS PARAMETER"
        }
        filtersets_raw.append(record)
        number = _i(record.get("FILTERSET"))
        if number is None:
            continue
        name = record.get("FILTERNAME")
        run.channels.append(
            _Channel(
                number=number,
                name=name,
                kind=_classify(name, None),
                filter_id=record.get("FILTERNR"),
                gain=_f(record.get("GAIN")),
                gain_2=_f(record.get("GAIN2")),
                excitation_nm=_f(record.get("EX [nm]")),
                emission_nm=_f(record.get("EM [nm]")),
                reference_value=_f(record.get("REFERENCE VALUE")),
                calibration=None,
                raw=record,
            )
        )
    run.custom["filtersets"] = filtersets_raw

    # ---- measurement table
    cols = [c.strip() for c in lines[header_idx].rstrip("\r").split(";")]
    idx = {name: i for i, name in enumerate(cols)}
    i_reading = idx.get("READING", 0)
    i_well = idx.get("WELLNUM")
    i_content = idx.get("CONTENT")
    i_desc = idx.get("DESCRIPTION")
    i_fs = idx.get("FILTERSET")
    i_time = idx.get("TIME [h]")
    i_amp = idx.get("AMPLITUDE")
    i_phase = idx.get("PHASE")
    i_comment = idx.get("COMMENTS")
    env_cols = {
        "temperature": next((c for c in cols if c.startswith("ACT TEMP")), None),
        "humidity": next((c for c in cols if c.startswith("ACT HUMIDITY")), None),
        "O2": next((c for c in cols if c.startswith("ACT O2")), None),
        "CO2": next((c for c in cols if c.startswith("ACT CO2")), None),
    }
    run.temperature_column = env_cols["temperature"]
    run.other_temperature_columns = [
        c for c in ("TEMP CHAMBER", "TEMP TABLE", "TEMP BOTTLE") if c in idx
    ]

    by_number = {c.number: c for c in run.channels}
    last_reference: dict[int, float | None] = {}
    seen_cycles: set[tuple[int, int]] = set()

    for line in lines[header_idx + 1 :]:
        line = line.rstrip("\r")
        if not line.strip(";").strip():
            continue
        row = line.split(";")
        kind = _field(row, i_reading).strip()
        if not kind:
            continue
        if kind == "R":
            fs = _i(_field(row, i_fs))
            if fs is not None:
                last_reference[fs] = _f(_field(row, i_amp))
            continue
        if kind == "K":
            run.events.append(
                {
                    "time_s": (
                        round(t * 3600.0, 3)
                        if (t := _f(_field(row, i_time))) is not None
                        else None
                    ),
                    "text": _s(_field(row, i_comment)),
                }
            )
            continue
        if not kind.startswith("C"):
            continue
        cycle = _i(kind[1:])
        fs = _i(_field(row, i_fs))
        well = _s(_field(row, i_well))
        if cycle is None or fs is None or well is None:
            continue
        channel = by_number.get(fs)
        if channel is None:
            channel = by_number[fs] = _Channel(fs, None, "fluorescence")
            run.channels.append(channel)
        hours = _f(_field(row, i_time))
        env = {
            label: _env(_field(row, idx[col]))
            for label, col in env_cols.items()
            if col is not None
        }
        for col in run.other_temperature_columns:
            env[f"temperature ({col})"] = _env(_field(row, idx[col]))
        key = (fs, cycle)
        channel.add(
            cycle=cycle,
            well=well,
            time_s=round(hours * 3600.0, 3) if hours is not None else None,
            amplitude=_f(_field(row, i_amp)),
            phase=_f(_field(row, i_phase)),
            env=env,
            reference=last_reference.get(fs) if key not in seen_cycles else None,
        )
        seen_cycles.add(key)
        content = _s(_field(row, i_content))
        if content:
            run.well_contents.setdefault(well, content)
        desc = _s(_field(row, i_desc))
        if desc:
            run.well_descriptions.setdefault(well, desc)

    run.channels.sort(key=lambda c: c.number)


# --------------------------------------------------------------------------- #
# Layout B: BioLector II / Pro
# --------------------------------------------------------------------------- #
def _parse_blpro_metadata(lines: list[str]) -> tuple[dict[str, dict[str, str]], int]:
    meta: dict[str, dict[str, str]] = {}
    section: str | None = None
    data_start: int | None = None
    for i, line in enumerate(lines):
        stripped = line.rstrip("\r")
        if stripped.startswith("="):
            section = stripped.strip().strip("=").strip()
            if data_start is None and section == "data":
                data_start = i + 1
            continue
        if stripped.startswith("[") and "]" in stripped:
            if section is None:
                raise ValueError(
                    "BioLector II/Pro file has a setting before any section header."
                )
            key, _, value = stripped.partition("]")
            meta.setdefault(section, {})[key.lstrip("[").strip()] = value.strip()
    if data_start is None:
        raise ValueError(
            "BioLector II/Pro file has no '=====data=====' section; "
            "the measurement table is missing."
        )
    return meta, data_start


def _parse_blpro(text: str, run: _Run) -> None:  # noqa: C901, PLR0912, PLR0915
    lines = text.split("\n")
    meta, data_start = _parse_blpro_metadata(lines)
    process = meta.get("process", {})
    main = meta.get("main", {})

    version = _s(process.get("file_version_number"))
    if version not in _SUPPORTED_BLPRO_VERSIONS:
        raise ValueError(
            f"Unsupported BioLector II/Pro file_version_number {version!r}; "
            f"supported: {', '.join(_SUPPORTED_BLPRO_VERSIONS)}."
        )

    run.generation = "BLII/BLPro"
    run.software_name = "BioLection"
    run.software_version = _s(main.get("biolection_version")) or _s(
        process.get("hmi_version")
    )
    run.device_identifier = _s(process.get("hardware_id"))
    run.experiment_identifier = _s(process.get("process"))
    run.protocol_name = _s(main.get("name"))
    run.analyst = _s(main.get("user"))
    run.start = _dt(process.get("start_date_time"), "%Y-%m-%d, %H:%M:%S")
    run.container_type = _s(main.get("mtp"))
    run.plate_rows = _i(main.get("mtp-rows"))
    run.plate_columns = _i(main.get("mtp-columns"))

    # ---- well ordinal -> address, content, description
    ferment = meta.get("fermentation", {})
    ordinal_to_well: dict[str, str] = {}
    for key, value in ferment.items():
        ordinal, _, field = key.partition("_")
        if field == "well" and value:
            ordinal_to_well[ordinal] = value
    for key, value in ferment.items():
        ordinal, _, field = key.partition("_")
        well = ordinal_to_well.get(ordinal)
        if not well or not value:
            continue
        if field == "content":
            run.well_contents[well] = value
        elif field == "description":
            run.well_descriptions[well] = value

    # ---- channels
    channel_meta = meta.get("measurement channels", {})
    grouped: dict[int, dict[str, str]] = {}
    for key, value in channel_meta.items():
        ordinal, _, field = key.partition("_")
        number = _i(ordinal)
        if number is None:
            continue
        grouped.setdefault(number, {})[field] = value
    for number in sorted(grouped):
        record = grouped[number]
        name = _s(record.get("name"))
        reference_value = reference_gain = None
        for key, value in process.items():
            if key.startswith(f"{number:02d}_reference_value"):
                reference_value = _f(value)
            elif key.startswith(f"{number:02d}_reference_gain"):
                reference_gain = _f(value)
        run.channels.append(
            _Channel(
                number=number,
                name=name,
                kind=_classify(name, record.get("filter_type")),
                filter_id=_s(record.get("filter_id")),
                gain=_f(record.get("gain_1")),
                gain_2=_f(record.get("gain_2")),
                # BioLection 3.x states no excitation/emission wavelength.
                excitation_nm=None,
                emission_nm=None,
                reference_value=reference_value,
                reference_gain=reference_gain,
                calibration=_s(record.get("calibration")),
                raw=dict(record),
            )
        )

    # ---- data table (the file's own header line)
    header_line = lines[data_start].rstrip("\r") if data_start < len(lines) else ""
    if not header_line.startswith("Type;"):
        raise ValueError(
            "BioLector II/Pro data section does not start with a 'Type;...' "
            "column header."
        )
    cols = [c.strip() for c in header_line.split(";")]
    idx = {name: i for i, name in enumerate(cols)}
    _read_generation_b_table(
        lines[data_start + 1 :], cols, idx, run, well_map=ordinal_to_well
    )

    # ---- II vs Pro
    filter_ids = [c.filter_id for c in run.channels if c.filter_id]
    pro_columns = [c for c in ("Temp_up", "Temp_down", "Temp_water") if c in idx]
    two_columns = [
        c for c in ("T_UC_HumSensor_analog", "T_WB_heating_rod") if c in idx
    ]
    id_hint = None
    if filter_ids and all(i.startswith("2") for i in filter_ids):
        id_hint = "BioLector Pro"
    elif filter_ids and all(i.startswith("4") for i in filter_ids):
        id_hint = "BioLector II"

    if pro_columns and not two_columns:
        run.model_number = "BioLector Pro"
    elif two_columns and not pro_columns:
        run.model_number = "BioLector II"
    elif id_hint:
        run.model_number = id_hint
    else:
        run.model_number = "BioLector II/Pro"
    run.custom["generation_detection"] = {
        "basis": "data-table column set, cross-checked against filter-module ids",
        "pro_like_columns": pro_columns,
        "ii_like_columns": two_columns,
        "microfluidics_columns": [
            c for c in cols if c.startswith("Ch") and "-" in c
        ],
        "filter_ids": filter_ids,
        "filter_id_hint": id_hint,
        "resolved_model": run.model_number,
    }

    run.custom.update(
        {
            "file_version_number": version,
            "hmi_version": _s(process.get("hmi_version")),
            "biolection_version": _s(main.get("biolection_version")),
            "hardware_id": _s(process.get("hardware_id")),
            "internal_referencing": _s(process.get("internal_referencing")),
            "referencing": _s(process.get("referencing")),
            "is_compressed": _s(process.get("is_compressed")),
            "user_comment": _s(main.get("comment")),
            "plate_lot": _s(main.get("mtp-lot")),
            "layout": _s(main.get("layout")),
            "date_end": (
                end.isoformat()
                if (
                    end := _dt(
                        meta.get("end_process", {}).get("end_date_time"),
                        "%Y-%m-%d, %H:%M:%S",
                    )
                )
                else None
            ),
            "n_cultivation_wells": _i(meta.get("fermentations", {}).get("no_fermentation")),
            "n_filtersets_declared": _i(meta.get("channels", {}).get("no_filterset")),
            "process_setpoints": {
                k: v
                for k, v in process.items()
                if k
                in (
                    "temperature",
                    "humidity",
                    "frequency",
                    "cycle-time",
                    "exp-time",
                    "temp-after-exp",
                    "o2",
                    "co2",
                    "evacuation-time",
                )
            },
            "microfluidics": meta.get("microfluidics settings", {}) or None,
            "lam": meta.get("LAM", {}) or None,
            "well_optode_calibration": _collect_well_calibration(ferment),
            "data_columns": cols,
        }
    )


def _collect_well_calibration(ferment: dict[str, str]) -> dict[str, dict[str, str]]:
    """Per-well optode calibration coefficients from the fermentation section."""
    out: dict[str, dict[str, str]] = {}
    for key, value in ferment.items():
        parts = key.split("_", 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out.setdefault(f"{parts[0]}_{parts[1]}", {})[parts[2]] = value
    return out


def _read_generation_b_table(  # noqa: C901, PLR0912
    rows: list[str],
    cols: list[str],
    idx: dict[str, int],
    run: _Run,
    *,
    well_map: dict[str, str] | None = None,
) -> None:
    """Read an "M/R/P/C/F/N/I"-keyed BioLection 3.x or XT measurement table."""
    i_type = idx.get("Type", 0)
    i_cycle = idx.get("Cycle")
    i_well = idx.get("Well")
    i_fs = idx.get("Filterset")
    i_time = idx.get("Time")
    i_amp = idx.get("Amp_1")
    i_phase = idx.get("Phase")
    i_ampref1 = idx.get("AmpRef_1")
    i_ampref2 = idx.get("AmpRef_2")
    i_user_comment = idx.get("User_Comment")
    i_sys_comment = idx.get("Sys_Comment")

    temp_col = next((c for c in _PRIMARY_TEMP_COLUMNS if c in idx), None)
    run.temperature_column = temp_col
    other_temps = [
        c for c in _OTHER_TEMP_COLUMNS if c in idx and c != temp_col
    ]
    run.other_temperature_columns = other_temps
    env_cols: dict[str, str] = {}
    if temp_col:
        env_cols["temperature"] = temp_col
    for name in ("Humidity", "O2", "CO2", "Shaker"):
        if name in idx:
            env_cols[{"Humidity": "humidity", "Shaker": "shaker"}.get(name, name)] = name
    for col in other_temps:
        env_cols[f"temperature ({col})"] = col

    by_number = {c.number: c for c in run.channels}
    last_reference: dict[int, float | None] = {}
    seen_cycles: set[tuple[int, int]] = set()

    for line in rows:
        line = line.rstrip("\r")
        if len(line) < 2 or line[1] != ";":
            # Section markers, repeated headers and trailing settings lines.
            continue
        row = line.split(";")
        kind = _field(row, i_type).strip()
        if kind == "R":
            fs = _i(_field(row, i_fs))
            if fs is not None:
                last_reference[fs] = _f(_field(row, i_amp))
            continue
        if kind == "C":
            run.events.append(
                {
                    "time_s": _f(_field(row, i_time)),
                    "text": _s(_field(row, i_user_comment))
                    or _s(_field(row, i_sys_comment)),
                }
            )
            continue
        if kind != "M":
            continue
        cycle = _i(_field(row, i_cycle))
        fs = _i(_field(row, i_fs))
        raw_well = _s(_field(row, i_well))
        if cycle is None or fs is None or raw_well is None:
            continue
        well = well_map.get(raw_well, raw_well) if well_map else raw_well
        channel = by_number.get(fs)
        if channel is None:
            channel = by_number[fs] = _Channel(fs, None, "fluorescence")
            run.channels.append(channel)
        if "REFOVERLD" in (_field(row, i_ampref1), _field(row, i_ampref2)):
            run.refoverld_rows += 1
        env = {
            label: _env(_field(row, idx[col])) for label, col in env_cols.items()
        }
        key = (fs, cycle)
        channel.add(
            cycle=cycle,
            well=well,
            time_s=_f(_field(row, i_time)),
            amplitude=_f(_field(row, i_amp)),
            phase=_f(_field(row, i_phase)),
            env=env,
            reference=last_reference.get(fs) if key not in seen_cycles else None,
        )
        seen_cycles.add(key)

    run.channels.sort(key=lambda c: c.number)


# --------------------------------------------------------------------------- #
# Layout C: BioLector XT
# --------------------------------------------------------------------------- #
def _parse_xt(raw: bytes, run: _Run) -> None:  # noqa: C901, PLR0912, PLR0915
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        meta_name = next((n for n in names if n.lower().endswith(".meta")), None)
        if meta_name is None:
            raise ValueError(
                "Zip archive has no '*.meta' member; not a BioLector XT export "
                f"(members: {', '.join(names[:8])})."
            )
        meta = json.loads(archive.read(meta_name).decode("utf-8-sig"))
        version = _s(meta.get("CsvFileVersion"))
        if version not in _SUPPORTED_XT_VERSIONS:
            raise ValueError(
                f"Unsupported BioLector XT CsvFileVersion {version!r}; "
                f"supported: {', '.join(_SUPPORTED_XT_VERSIONS)}."
            )
        seed = meta_name[: -len(".meta")]
        csv_name = next(
            (n for n in names if n == f"{seed}.csv"),
            next((n for n in names if n.lower().endswith(".csv")), None),
        )
        if csv_name is None:
            raise ValueError("BioLector XT archive has no '*.csv' measurement table.")

        def load_json(suffix: str) -> Any:
            name = next((n for n in names if n == f"{seed}{suffix}"), None)
            if name is None:
                return None
            try:
                return json.loads(archive.read(name).decode("utf-8-sig"))
            except (ValueError, KeyError):
                return None

        protocol = load_json(".json") or {}
        filter_list = load_json("_filterlist.json") or []
        filter_settings = load_json("_filtersettings.json") or []
        filter_config = load_json("_filterconfig.json") or []
        csv_text = archive.read(csv_name).decode("utf-8-sig", errors="replace")

    run.generation = "XT"
    run.model_number = "BioLector XT"
    run.raw_file_format = "zip"
    run.encoding = "utf-8"
    # The XT container names no software product, only an HMI version.
    run.software_name = None
    run.software_version = _s(meta.get("HmiVersion"))
    run.device_identifier = _s(meta.get("BioLectorId"))
    run.experiment_identifier = (
        str(meta["ProcessId"]) if meta.get("ProcessId") is not None else None
    )
    run.protocol_name = _s(protocol.get("Name")) or _s(meta.get("SeedName"))
    run.analyst = _s(protocol.get("UserName"))
    start = _s(meta.get("Start"))
    if start:
        try:
            run.start = dt.datetime.fromisoformat(start)
        except ValueError:
            run.start = None

    microplate = protocol.get("Microplate") or {}
    run.container_type = _s(microplate.get("Name"))
    labels = [str(x) for x in (microplate.get("CultivationLabels") or [])]
    run.plate_rows, run.plate_columns = _grid_from_addresses(labels)

    layout = protocol.get("Layout") or {}
    for well, description in (layout.get("CultivationLabelDescriptionsMap") or {}).items():
        if description:
            run.well_descriptions[str(well)] = str(description)

    filters_by_id = {f.get("Id"): f for f in filter_list if isinstance(f, dict)}
    settings_by_id = {f.get("Id"): f for f in filter_settings if isinstance(f, dict)}

    for channel in protocol.get("Channels") or []:
        number = _i(channel.get("Id"))
        if number is None:
            continue
        spec = channel.get("Filter") or {}
        catalogue = filters_by_id.get(spec.get("Id")) or {}
        name = _s(channel.get("Name")) or _s(spec.get("Name"))
        excitation = _f(catalogue.get("Ex"))
        emission = _f(catalogue.get("Em"))
        settings = settings_by_id.get(spec.get("Id")) or {}
        run.channels.append(
            _Channel(
                number=number,
                name=name,
                kind=_classify(_s(spec.get("Name")) or name, _s(spec.get("FilterType"))),
                filter_id=str(spec.get("Id")) if spec.get("Id") is not None else None,
                gain=_f(channel.get("Gain1")),
                gain_2=_f(channel.get("Gain2")),
                excitation_nm=excitation if excitation and excitation > 0 else None,
                emission_nm=emission if emission and emission > 0 else None,
                reference_value=_f(settings.get("RefValue")),
                reference_gain=_f(catalogue.get("ReferencingGain")),
                calibration=channel.get("Calibration"),
                raw={
                    "channel_name": name,
                    "filter": spec,
                    "filter_catalogue": {
                        k: catalogue.get(k)
                        for k in ("Name", "FilterType", "Ex", "Em", "Em2", "Gain")
                    },
                    "filter_settings": settings,
                },
            )
        )

    csv_lines = csv_text.split("\n")
    if not csv_lines or not csv_lines[0].startswith("Type;"):
        raise ValueError(
            "BioLector XT csv does not start with a 'Type;...' column header."
        )
    cols = [c.strip() for c in csv_lines[0].rstrip("\r").split(";")]
    idx = {name: i for i, name in enumerate(cols)}
    _read_generation_b_table(csv_lines[1:], cols, idx, run)

    run.custom.update(
        {
            "csv_file_version": version,
            "biolector_id": _s(meta.get("BioLectorId")),
            "xt_id": _s(meta.get("XtId")),
            "hmi_version": _s(meta.get("HmiVersion")),
            "process_id": meta.get("ProcessId"),
            "protocol_id": _s(meta.get("ProtocolId")),
            "run_id": _s(meta.get("Id")),
            "seed_name": _s(meta.get("SeedName")),
            "date_end": _s(meta.get("End")),
            "user_comment": _s(protocol.get("Comment")),
            "plate_lot": (
                str(protocol["LotId"]) if protocol.get("LotId") is not None else None
            ),
            "plate_chip_type": _s(microplate.get("ChipType")),
            "n_cultivation_wells": len(labels) or None,
            "n_measured_wells": len(layout.get("MeasuredCultivationLabels") or [])
            or None,
            "process_setpoints": {
                k: protocol.get(k)
                for k in (
                    "CycleTime",
                    "ExperimentTime",
                    "InitialTemperature",
                    "InitialRpm",
                    "InitialO2",
                    "InitialCO2",
                    "InitialFlowRate",
                    "UseHumidityControl",
                    "GassingMode",
                )
            },
            "filter_wheel_config": filter_config or None,
            "start_volumes_ul": layout.get("CultivationLabelStartVolumeMicroLiterMap")
            or None,
            "max_volumes_ul": microplate.get("MaxVolumesInMicroLiter") or None,
            "optode_position_map": microplate.get("CultivationOptodePositionMap")
            or None,
            "archive_members": names,
            "data_columns": cols,
        }
    )


# --------------------------------------------------------------------------- #
# schema assembly
# --------------------------------------------------------------------------- #
_UNIT_BY_KIND = {
    "biomass": "AU",
    "fluorescence": "RFU",
}
_TYPE_BY_KIND = {
    "biomass": MeasurementType.TURBIDITY,
    "fluorescence": MeasurementType.FLUORESCENCE,
}
_AUX_UNITS = {
    "humidity": "%",
    "O2": "%",
    "CO2": "%",
    "shaker": "rpm",
}


def _channel_axis(
    channel: _Channel,
) -> tuple[list[int], list[float], list[str]]:
    """Cycle list, shared time axis (s) and sorted well list for one channel."""
    cycles = [c for c in channel.cycle_order if channel.cycles.get(c)]
    times: list[float] = []
    kept: list[int] = []
    for cycle in cycles:
        candidates = [
            t for (t, _a, _p) in channel.cycles[cycle].values() if t is not None
        ]
        if not candidates:
            continue
        kept.append(cycle)
        times.append(min(candidates))
    wells = sorted({w for cycle in kept for w in channel.cycles[cycle]})
    return kept, times, wells


def _time_axis_diagnostics(channel: _Channel, cycles: list[int]) -> dict[str, Any]:
    spreads = []
    for cycle in cycles:
        candidates = [
            t for (t, _a, _p) in channel.cycles[cycle].values() if t is not None
        ]
        if len(candidates) > 1:
            spreads.append(max(candidates) - min(candidates))
    return {
        "domain_rule": "per cycle, the earliest well read time in the block",
        "n_cycles": len(cycles),
        "max_intra_cycle_spread_s": round(max(spreads), 3) if spreads else None,
        "mean_intra_cycle_spread_s": (
            round(sum(spreads) / len(spreads), 3) if spreads else None
        ),
    }


def _auxiliary_for(
    channel: _Channel, cycles: list[int], unit: str
) -> list[AuxiliarySeries]:
    labels: list[str] = []
    for cycle in cycles:
        for label in channel.cycle_env.get(cycle, {}):
            if label != "_time" and label not in labels:
                labels.append(label)
    out: list[AuxiliarySeries] = []
    for label in labels:
        values = [channel.cycle_env.get(c, {}).get(label) for c in cycles]
        if all(v is None for v in values):
            continue
        aux_unit = "C" if label.startswith("temperature") else _AUX_UNITS.get(label, "")
        out.append(
            AuxiliarySeries(name=label, unit=aux_unit or "(unitless)", values=values)
        )
    reference = [channel.cycle_reference.get(c) for c in cycles]
    if any(v is not None for v in reference):
        out.append(
            AuxiliarySeries(name="reference amplitude", unit=unit, values=reference)
        )
    return out


def _build_document(run: _Run, file_name: str) -> UnifiedPlateReaderOutput:
    groups: list[MeasurementGroup] = []
    optodes: list[dict[str, Any]] = []
    time_axis_info: dict[str, Any] = {}
    channel_info: list[dict[str, Any]] = []
    measurement_types: list[MeasurementType] = []

    well_count = (
        run.plate_rows * run.plate_columns
        if run.plate_rows and run.plate_columns
        else None
    )

    for channel in run.channels:
        cycles, times, wells = _channel_axis(channel)
        label = f"{channel.number:02d}:{channel.name or 'unnamed'}"
        channel_info.append(
            {
                "filterset": channel.number,
                "name": channel.name,
                "classified_as": channel.kind,
                "filter_id": channel.filter_id,
                "gain": channel.gain,
                "gain_2": channel.gain_2,
                "excitation_nm": channel.excitation_nm,
                "emission_nm": channel.emission_nm,
                "reference_value": channel.reference_value,
                "reference_gain": channel.reference_gain,
                "n_cycles": len(cycles),
                "n_wells": len(wells),
                "emitted_as_measurement_group": channel.kind in _TYPE_BY_KIND,
                "vendor_fields": channel.raw or None,
            }
        )
        if not cycles or not wells:
            continue

        if channel.kind not in _TYPE_BY_KIND:
            optodes.append(
                {
                    "filterset": channel.number,
                    "name": channel.name,
                    "filter_type": channel.kind,
                    "filter_id": channel.filter_id,
                    "gain": channel.gain,
                    "excitation_nm": channel.excitation_nm,
                    "emission_nm": channel.emission_nm,
                    "quantity": "phase shift",
                    "unit": "deg",
                    "reason_not_a_measurement_group": (
                        "optode phase shift has no MeasurementType in schema v2; "
                        "the calibrated pH/DO value in the file is derived data"
                    ),
                    "times_s": times,
                    "phase_by_well": {
                        well: [
                            channel.cycles[c].get(well, (None, None, None))[2]
                            for c in cycles
                        ]
                        for well in wells
                    },
                    "calibration": channel.calibration,
                }
            )
            continue

        unit = _UNIT_BY_KIND[channel.kind]
        measurement_type = _TYPE_BY_KIND[channel.kind]
        if measurement_type not in measurement_types:
            measurement_types.append(measurement_type)

        excitation = (
            Quantity(value=channel.excitation_nm, unit="nm")
            if channel.excitation_nm
            else None
        )
        emission = (
            Quantity(value=channel.emission_nm, unit="nm")
            if channel.emission_nm
            else None
        )
        if channel.kind == "biomass":
            # Scattered light: excitation and detection share one wavelength.
            detector = emission or excitation
            control = DeviceControl(
                measurement_type=measurement_type,
                detector_wavelength=detector,
                excitation_wavelength=excitation,
                detector_gain=(
                    f"{channel.gain:g}" if channel.gain is not None else None
                ),
            )
        else:
            control = DeviceControl(
                measurement_type=measurement_type,
                excitation_wavelength=excitation,
                emission_wavelength=emission,
                detector_gain=(
                    f"{channel.gain:g}" if channel.gain is not None else None
                ),
            )

        series = [
            Series(
                location=well,
                values=[
                    channel.cycles[c].get(well, (None, None, None))[1] for c in cycles
                ],
                sample_identifier=run.well_contents.get(well),
            )
            for well in wells
        ]
        groups.append(
            MeasurementGroup(
                device_control=control,
                measure_unit=unit,
                domain=Domain(name="elapsed time", unit="s", values=times),
                series=series,
                auxiliary=_auxiliary_for(channel, cycles, unit),
                plate_well_count=well_count,
                measurement_time=run.start,
                analytical_method_identifier=channel.name,
            )
        )
        time_axis_info[label] = _time_axis_diagnostics(channel, cycles)

    if not groups and not optodes:
        raise ValueError(
            "No measurement rows found in BioLector file "
            f"(detected generation: {run.generation})."
        )

    custom: dict[str, Any] = {
        "biolector_generation": run.generation,
        "channels": channel_info,
        "time_axis": time_axis_info,
        "temperature_source_column": run.temperature_column,
        "event_log": run.events or None,
        "data_quality": {
            "duplicate_measurement_rows": sum(
                c.duplicate_rows for c in run.channels
            ),
            "refoverld_rows": run.refoverld_rows,
        },
        "well_contents": run.well_contents or None,
        "well_descriptions": run.well_descriptions or None,
        "values_reported": (
            "raw unreferenced detector amplitude; the device's referenced "
            "amplitude (AmpRef_*) and calibrated optode values (Cal) are not "
            "emitted"
        ),
    }
    if optodes:
        custom["optode_channels"] = optodes
    custom.update(run.custom)
    custom = {k: v for k, v in custom.items() if v is not None}

    metadata = InstrumentMetadata(
        file=FileMetadata(
            file_name=file_name,
            original_file_path=run.original_file_path,
            raw_file_format=run.raw_file_format,
            encoding=run.encoding,
        ),
        software=SoftwareMetadata(
            software_name=run.software_name,
            software_version=run.software_version,
        ),
        device=DeviceMetadata(
            manufacturer=Manufacturer.BECKMAN_COULTER,
            model_number=run.model_number,
            device_identifier=run.device_identifier,
            device_type="microbioreactor",
            supported_measurement_types=measurement_types,
        ),
        experiment=ExperimentMetadata(
            experiment_identifier=run.experiment_identifier,
            experiment_type=ExperimentType.KINETIC,
            protocol_name=run.protocol_name,
            analyst=run.analyst,
            measurement_time=run.start,
            container_type=run.container_type,
            well_count=well_count,
            plate_layout_rows=run.plate_rows,
            plate_layout_columns=run.plate_columns,
        ),
        custom_info=custom,
    )
    return UnifiedPlateReaderOutput(metadata=metadata, measurement_groups=groups)


# --------------------------------------------------------------------------- #
# entrypoint
# --------------------------------------------------------------------------- #
def parse_biolector_file(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Parse a raw BioLector I/II/Pro/XT export into UnifiedPlateReaderOutput.

    Accepts the raw ``bytes`` or a binary stream. Raises ``ValueError`` for
    BioLection-edited or calibrated (TRANSFORM) exports, unsupported file
    versions and files that are not BioLector raw results at all.
    """
    if isinstance(file, (bytes, bytearray)):
        raw = bytes(file)
    else:
        raw = file.read() if hasattr(file, "read") else bytes(file)

    if not raw.strip():
        raise ValueError("Empty file: not a BioLector export.")

    run = _Run()

    if raw[:4] == b"PK\x03\x04":
        _parse_xt(raw, run)
        return _build_document(run, file_name)

    if raw[:3] == b"\xef\xbb\xbf":
        text, encoding = raw.decode("utf-8-sig", errors="replace"), "utf-8-sig"
    else:
        try:
            text, encoding = raw.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            text, encoding = raw.decode("latin-1"), "latin-1"
    run.encoding = encoding

    first = text.split("\n", 1)[0].strip()
    if first.startswith("FILENAME;"):
        run.encoding = "latin-1"
        _parse_bl1(raw.decode("latin-1"), run)
    elif first.startswith("FILE NAME;"):
        raise ValueError(
            "This is a BioLection TRANSFORM export (calibrated biomass/pH/DO in "
            "a wide 'WELL No.;...;READING ->' matrix), not a raw BioLector "
            "result file. Calibrated/transformed exports are not supported "
            "because their values are derived, not measured."
        )
    elif first.startswith("="):
        if "parameter" in first.lower():
            raise ValueError(
                "This file was re-saved by the BioLection analysis software "
                "(it starts with '=====parameters====='), so the raw "
                "measurement table has been replaced by a processed matrix. "
                "Please provide the instrument's raw result file."
            )
        _parse_blpro(text, run)
    else:
        raise ValueError(
            "Unrecognised BioLector file head "
            f"{first[:60]!r}: expected 'FILENAME;' (BioLector I), "
            "'=====process=====' (BioLector II/Pro) or a zip archive "
            "(BioLector XT)."
        )

    return _build_document(run, file_name)
