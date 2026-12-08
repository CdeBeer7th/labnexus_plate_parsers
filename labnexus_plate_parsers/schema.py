from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


# --------------------------------------------------------------------------- #
# Controlled vocabularies
# --------------------------------------------------------------------------- #
class Manufacturer(str, Enum):
    THERMO_FISHER = "Thermo Fisher Scientific"
    BMG_LABTECH = "BMG Labtech"
    TECAN = "Tecan"
    MOLECULAR_DEVICES = "Molecular Devices"
    AGILENT_BIOTEK = "Agilent BioTek"
    BECKMAN_COULTER = "Beckman Coulter"
    BIOLOG = "Biolog"
    MESO_SCALE_DISCOVERY = "Meso Scale Discovery"
    PERKIN_ELMER = "PerkinElmer"
    REVVITY = "Revvity"
    UNCHAINED_LABS = "Unchained Labs"
    OTHER = "Other"


class MeasurementType(str, Enum):
    ULTRAVIOLET_ABSORBANCE = "absorbance"
    FLUORESCENCE = "fluorescence"
    LUMINESCENCE = "luminescence"
    TURBIDITY = "turbidity"  # scattering / optical-density style reads
    TEMPERATURE = "temperature"  # instrument/compartment environmental trace


class ExperimentType(str, Enum):
    ENDPOINT = "endpoint"
    KINETIC = "kinetic"
    SPECTRUM = "spectrum"
    WELL_SCAN = "well_scan"


class ScanPosition(str, Enum):
    TOP = "top"
    BOTTOM = "bottom"


class SampleRole(str, Enum):
    SAMPLE = "sample"
    BLANK = "blank"
    CONTROL = "control"
    STANDARD = "standard"
    UNKNOWN = "unknown"


# --------------------------------------------------------------------------- #
# Primitive: value + unit (ASM "quantity-value" pattern)
# --------------------------------------------------------------------------- #
class Quantity(BaseModel):
    """A numeric value paired with its unit, e.g. {value: 600, unit: 'nm'}."""

    model_config = ConfigDict(extra="forbid")

    value: float
    unit: str = Field(description="UCUM-style unit, or '(unitless)' / '#'.")


# --------------------------------------------------------------------------- #
# Metadata sub-objects
# --------------------------------------------------------------------------- #
class FileMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_name: str | None = None
    file_identifier: str | None = Field(
        default=None, description="ASM file identifier / UUID of the converted run."
    )
    original_file_path: str | None = None
    raw_file_format: str | None = Field(
        default=None, description="Source format: 'xlsx', 'txt', 'csv', 'tsv', ..."
    )
    encoding: str | None = None
    checksum: str | None = None


class SoftwareMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    software_name: str | None = Field(
        default=None,
        description="Acquisition/analysis software, e.g. 'SkanIt', 'MARS', "
        "'SparkControl', 'Magellan', 'SoftMax Pro', 'Gen5'.",
    )
    software_version: str | None = None
    asm_converter_name: str | None = None
    asm_converter_version: str | None = None


class DeviceMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manufacturer: Manufacturer = Manufacturer.OTHER
    model_number: str | None = Field(
        default=None,
        description="e.g. 'Multiskan SkyHigh', 'SPECTROstar Nano', 'Spark', "
        "'SpectraMax 190', 'Epoch 2', 'Multiskan Spectrum 1500'.",
    )
    device_identifier: str | None = None
    equipment_serial_number: str | None = None
    firmware_version: str | None = None
    device_type: str = "microplate reader"
    supported_measurement_types: list[MeasurementType] = Field(default_factory=list)


class ExperimentMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_identifier: str | None = None
    experiment_type: ExperimentType | None = None
    protocol_name: str | None = None
    analyst: str | None = None
    measurement_time: datetime | None = Field(
        default=None, description="Run start time as reported by the instrument."
    )
    container_type: str | None = Field(
        default=None, description="e.g. '96-well plate', '384-well plate', 'cuvette'."
    )
    well_count: int | None = Field(default=None, gt=0)
    plate_layout_columns: int | None = Field(
        default=None,
        gt=0,
        description="Plate width in vessels (number of columns), e.g. 12 for a "
        "96-well plate in standard 8x12 format. Inferred from the physical grid "
        "extent of the instrument's plate-layout map, not from the read/marked "
        "wells alone.",
    )
    plate_layout_rows: int | None = Field(
        default=None,
        gt=0,
        description="Plate height in vessels (number of rows), e.g. 8 for a "
        "96-well plate in standard 8x12 format. Inferred from the physical grid "
        "extent of the instrument's plate-layout map, not from the read/marked "
        "wells alone.",
    )


class InstrumentMetadata(BaseModel):
    """
    Single nested object aggregating ALL run-level metadata.

    This is the unifying container the rest of the format hangs off of: every
    instrument populates the same four sub-objects, leaving unknown fields None.
    """

    model_config = ConfigDict(extra="forbid")

    file: FileMetadata = Field(default_factory=FileMetadata)
    software: SoftwareMetadata = Field(default_factory=SoftwareMetadata)
    device: DeviceMetadata = Field(default_factory=DeviceMetadata)
    experiment: ExperimentMetadata = Field(default_factory=ExperimentMetadata)
    custom_info: dict[str, Any] = Field(
        default_factory=dict,
        description="Catch-all for vendor metadata without a dedicated field "
        "(plate area, shaking/kinetic settings, lid, humidity, system, etc.). "
        "Mirrors the ASM 'custom information document' concept.",
    )


# --------------------------------------------------------------------------- #
# Measurement-level objects
# --------------------------------------------------------------------------- #
# Measurement-level objects  (v2: columnar / shared-context layout)
#
# Compression rationale: in a plate read, every well in a group shares the same
# acquisition settings and the same x-axis (time for kinetics, wavelength for
# spectra). v1 stored those once *per well*, duplicating the whole time axis 45x
# in this file. v2 hoists shared context onto the group and leaves each well with
# only its own values -> the irreducible data.
# --------------------------------------------------------------------------- #
class DeviceControl(BaseModel):
    """Instrument settings shared by every series in a group ('how it was read')."""

    model_config = ConfigDict(extra="forbid")

    measurement_type: MeasurementType
    detector_wavelength: Quantity | None = None
    excitation_wavelength: Quantity | None = None
    emission_wavelength: Quantity | None = None
    detector_bandwidth: Quantity | None = None
    excitation_bandwidth: Quantity | None = None
    scan_position: ScanPosition | None = None
    number_of_averages: int | None = Field(default=None, gt=0)
    detector_gain: str | None = None
    integration_time: Quantity | None = None
    detector_distance: Quantity | None = None
    compartment_temperature: Quantity | None = None
    pathlength: Quantity | None = None
    pathlength_corrected: bool | None = None


# --------------------------------------------------------------------------- #
# Expanded (self-describing) per-well forms
#
# These are the inverse of the columnar layout: each Measurement carries its own
# sample, device_control and data inline, with nothing hoisted to a group. They
# are what `MeasurementGroup.expand()` / `UnifiedPlateReaderOutput.expand()`
# rehydrate to, for tools that want one self-contained record per well.
# --------------------------------------------------------------------------- #
class Sample(BaseModel):
    """The 'what was read' metadata for a single well / cuvette."""

    model_config = ConfigDict(extra="forbid")

    location_identifier: str = Field(
        description="Well address, e.g. 'A1', or cuvette id."
    )
    sample_identifier: str | None = None
    well_plate_identifier: str | None = None
    sample_role: SampleRole = SampleRole.UNKNOWN
    group_identifier: str | None = None
    description: str | None = None


class DataCube(BaseModel):
    """Self-describing series for one well (null-aware measure values)."""

    model_config = ConfigDict(extra="forbid")

    dimension_name: str = Field(description="e.g. 'elapsed time' or 'wavelength'.")
    dimension_unit: str = Field(description="e.g. 's' or 'nm'.")
    dimension_values: list[float] = Field(min_length=1)
    measure_unit: str = Field(
        description="Unit of the measured signal, e.g. 'AU', 'RFU'."
    )
    measure_values: list[float | None] = Field(
        min_length=1, description="Parallel to dimension_values; null for gaps."
    )

    @model_validator(mode="after")
    def _equal_length(self) -> DataCube:
        if len(self.dimension_values) != len(self.measure_values):
            raise ValueError(
                "dimension_values and measure_values must have equal length "
                f"({len(self.dimension_values)} != {len(self.measure_values)})"
            )
        return self


class Measurement(BaseModel):
    """One self-describing reading of one well: a scalar `value` or a `data_cube`."""

    model_config = ConfigDict(extra="forbid")

    sample: Sample
    device_control: DeviceControl
    value: Quantity | None = None
    data_cube: DataCube | None = None
    measurement_time: datetime | None = None

    @model_validator(mode="after")
    def _has_a_result(self) -> Measurement:
        if (self.value is None) == (self.data_cube is None):
            raise ValueError(
                "a Measurement must carry exactly one of `value` or `data_cube`"
            )
        return self


# --------------------------------------------------------------------------- #
# Compressed (columnar) forms
# --------------------------------------------------------------------------- #
class Domain(BaseModel):
    """
    Shared x-axis stored ONCE per group: time for kinetics, wavelength for spectra.

    Every kinetic/spectral series' `values` aligns positionally to `values` here,
    so the axis is never repeated per well.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="e.g. 'elapsed time' or 'wavelength'.")
    unit: str = Field(description="e.g. 's' or 'nm'.")
    values: list[float] = Field(min_length=1)


class Series(BaseModel):
    """
    One well's results. Either a `values` vector aligned to the group `domain`
    (kinetic/spectral) or a scalar `value` (endpoint) - never both.

    Optional fields are omitted when absent/default, so a typical well serializes
    to just {"location": "A1", "values": [...]}.
    """

    model_config = ConfigDict(extra="forbid")

    location: str = Field(description="Well address, e.g. 'A1', or cuvette id.")
    values: list[float | None] | None = Field(
        default=None,
        description="Vector aligned to the group `domain`. Use null for a missing "
        "reading at a given domain point so length stays aligned.",
    )
    value: float | None = None
    sample_identifier: str | None = None
    sample_role: SampleRole | None = Field(
        default=None, description="Omit when unknown/unspecified."
    )
    group_identifier: str | None = None

    @model_validator(mode="after")
    def _exactly_one_result(self) -> Series:
        if (self.values is None) == (self.value is None):
            raise ValueError("Series must carry exactly one of `values` or `value`")
        return self


class AuxiliarySeries(BaseModel):
    """A shared environmental trace aligned to the group `domain` (e.g. temperature)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="e.g. 'temperature'.")
    unit: str = Field(description="e.g. 'C'.")
    values: list[float | None] = Field(
        min_length=1, description="Aligned to the group `domain`; null for gaps."
    )


class MeasurementGroup(BaseModel):
    """
    A set of series read together under one shared context (device_control +
    domain + measure_unit). This is where v2 removes the per-well redundancy.
    """

    model_config = ConfigDict(extra="forbid")

    device_control: DeviceControl
    measure_unit: str = Field(
        description="Unit shared by all series, e.g. 'AU', 'RFU'."
    )
    domain: Domain | None = Field(
        default=None,
        description="Shared axis for kinetic/spectral series; None for endpoint.",
    )
    series: list[Series] = Field(min_length=1)
    auxiliary: list[AuxiliarySeries] = Field(default_factory=list)

    plate_well_count: int | None = Field(default=None, gt=0)
    measurement_time: datetime | None = None
    analytical_method_identifier: str | None = None

    @model_validator(mode="after")
    def _check_alignment(self) -> MeasurementGroup:
        n = len(self.domain.values) if self.domain else None
        if n is not None:
            for s in self.series:
                if s.values is not None and len(s.values) != n:
                    raise ValueError(
                        f"series '{s.location}' has {len(s.values)} points; "
                        f"domain has {n}"
                    )
            for a in self.auxiliary:
                if len(a.values) != n:
                    raise ValueError(
                        f"auxiliary '{a.name}' has {len(a.values)} points; domain has {n}"
                    )
        else:  # endpoint: series must be scalar
            for s in self.series:
                if s.value is None:
                    raise ValueError(
                        f"series '{s.location}' needs a scalar `value` when no domain is set"
                    )
        return self

    def expand(self) -> list[Measurement]:
        """Rehydrate this group to self-describing per-well `Measurement` records.

        Inverse of the columnar compression: re-attaches the shared device_control,
        domain axis and measure_unit to every well. Null gaps in `values` are
        preserved. Auxiliary traces stay group-level (not duplicated per well).
        """
        out: list[Measurement] = []
        for s in self.series:
            sample = Sample(
                location_identifier=s.location,
                sample_identifier=s.sample_identifier,
                sample_role=s.sample_role or SampleRole.UNKNOWN,
                group_identifier=s.group_identifier,
            )
            if s.values is not None:
                axis = self.domain or Domain(
                    name="index",
                    unit="(unitless)",
                    values=[float(i) for i in range(len(s.values))],
                )
                cube = DataCube(
                    dimension_name=axis.name,
                    dimension_unit=axis.unit,
                    dimension_values=list(axis.values),
                    measure_unit=self.measure_unit,
                    measure_values=list(s.values),
                )
                m = Measurement(
                    sample=sample,
                    device_control=self.device_control,
                    data_cube=cube,
                    measurement_time=self.measurement_time,
                )
            else:
                m = Measurement(
                    sample=sample,
                    device_control=self.device_control,
                    value=Quantity(value=s.value, unit=self.measure_unit),
                    measurement_time=self.measurement_time,
                )
            out.append(m)
        return out


# --------------------------------------------------------------------------- #
# Top-level document
# --------------------------------------------------------------------------- #
class UnifiedPlateReaderOutput(BaseModel):
    """Root object: the full unified export for a single run/file (v2, columnar)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "2.0.0"
    metadata: InstrumentMetadata = Field(default_factory=InstrumentMetadata)
    measurement_groups: list[MeasurementGroup] = Field(default_factory=list)

    @property
    def measurement_count(self) -> int:
        return sum(len(g.series) for g in self.measurement_groups)

    def expand(self) -> list[Measurement]:
        """Flatten all groups to self-describing per-well `Measurement` records."""
        out: list[Measurement] = []
        for group in self.measurement_groups:
            out.extend(group.expand())
        return out
