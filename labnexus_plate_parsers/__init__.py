"""Plate-reader export parsers shared by the LabNexus server and pyProbe.

Every supported instrument parses to the same :class:`UnifiedPlateReaderOutput`
document, so downstream code never branches on vendor. Pick a model, hand over
the bytes:

    from labnexus_plate_parsers import SpectrometerModel, parse

    result = parse(SpectrometerModel.tecanSpark, data, "run.xlsx")
"""

from labnexus_plate_parsers.models import SpectrometerModel
from labnexus_plate_parsers.registry import (
    SPECS,
    SpectrometerSpec,
    UnknownModel,
    UnsupportedFileType,
    extensions_for,
    models_for_extension,
    parse,
    patterns_for,
    resolve_model,
    spec_for,
)
from labnexus_plate_parsers.schema import (
    AuxiliarySeries,
    DataCube,
    DeviceControl,
    DeviceMetadata,
    Domain,
    ExperimentMetadata,
    ExperimentType,
    FileMetadata,
    InstrumentMetadata,
    Manufacturer,
    Measurement,
    MeasurementGroup,
    MeasurementType,
    Quantity,
    Sample,
    SampleRole,
    ScanPosition,
    Series,
    SoftwareMetadata,
    UnifiedPlateReaderOutput,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    # selection / dispatch
    "SpectrometerModel",
    "SpectrometerSpec",
    "SPECS",
    "parse",
    "resolve_model",
    "spec_for",
    "extensions_for",
    "patterns_for",
    "models_for_extension",
    "UnknownModel",
    "UnsupportedFileType",
    # structured schema
    "UnifiedPlateReaderOutput",
    "InstrumentMetadata",
    "FileMetadata",
    "SoftwareMetadata",
    "DeviceMetadata",
    "ExperimentMetadata",
    "MeasurementGroup",
    "Measurement",
    "DeviceControl",
    "Domain",
    "Series",
    "AuxiliarySeries",
    "DataCube",
    "Sample",
    "Quantity",
    "Manufacturer",
    "MeasurementType",
    "ExperimentType",
    "ScanPosition",
    "SampleRole",
]
