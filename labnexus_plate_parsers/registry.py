"""One table mapping every supported instrument to its parser.

Callers should not import parser modules directly. They pick a
:class:`~labnexus_plate_parsers.models.SpectrometerModel` and hand the raw file
bytes to :func:`parse`; everything else - which extensions that instrument
exports, whether the parser wants a binary stream or the bytes themselves - is
this module's problem.

Keeping the table here rather than in a web handler is what lets the server and
the pyProbe client agree on the supported-model list without either one owning
it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from labnexus_plate_parsers.models import SpectrometerModel
from labnexus_plate_parsers.parsers.biotek_epoch2 import parse_epoch2_file
from labnexus_plate_parsers.parsers.multiskan_spectrum_1500 import (
    parse_multiskan_spectrum_file,
)
from labnexus_plate_parsers.parsers.multiskansky import parse_multiskan_file
from labnexus_plate_parsers.parsers.spark import SparkControlParser
from labnexus_plate_parsers.parsers.spectramax_190 import parse_spectramax_file
from labnexus_plate_parsers.parsers.spectrostarnano import parse_spectrostar_file
from labnexus_plate_parsers.parsers.tecan_magellan import parse_magellan_file
from labnexus_plate_parsers.schema import UnifiedPlateReaderOutput

__all__ = [
    "SpectrometerSpec",
    "UnsupportedFileType",
    "UnknownModel",
    "SPECS",
    "spec_for",
    "resolve_model",
    "extensions_for",
    "patterns_for",
    "models_for_extension",
    "parse",
]


class UnsupportedFileType(ValueError):
    """The file's extension is not one the chosen instrument exports."""

    def __init__(
        self,
        model: SpectrometerModel,
        extension: str,
        accepted: tuple[str, ...],
    ) -> None:
        self.model = model
        self.extension = extension
        self.accepted = accepted
        super().__init__(
            f"Wrong file format for {model.value}: "
            f"expected {'/'.join(accepted)}, got {extension or '(none)'}"
        )


class UnknownModel(ValueError):
    """A user-supplied string did not name a supported instrument."""


#: Parsers take either a binary stream or the raw bytes. ``wants_stream`` says
#: which, so :func:`parse` can hand each one what it expects.
ParserFn = Callable[[Any, str], UnifiedPlateReaderOutput]


@dataclass(frozen=True)
class SpectrometerSpec:
    """Everything the rest of the system needs to know about one instrument."""

    model: SpectrometerModel
    extensions: tuple[str, ...]
    parser: ParserFn
    wants_stream: bool
    software: str

    @property
    def patterns(self) -> tuple[str, ...]:
        """Glob patterns matching this instrument's exports, e.g. ``('*.xlsx',)``."""
        return tuple(f"*.{ext}" for ext in self.extensions)

    def parse(self, data: bytes, file_name: str) -> UnifiedPlateReaderOutput:
        payload: Any = BytesIO(data) if self.wants_stream else data
        return self.parser(payload, file_name)


def _spark(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Adapt SparkControlParser's class interface to the plain-callable shape."""
    return SparkControlParser(file, file_name).parse()


SPECS: dict[SpectrometerModel, SpectrometerSpec] = {
    spec.model: spec
    for spec in (
        SpectrometerSpec(
            model=SpectrometerModel.multiSkanSkyHigh,
            extensions=("xlsx", "xls"),
            parser=parse_multiskan_file,
            wants_stream=True,
            software="SkanIt",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.spectroStarNano,
            extensions=("xlsx", "xls"),
            parser=parse_spectrostar_file,
            wants_stream=True,
            software="MARS",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.tecanSpark,
            extensions=("xlsx", "xls"),
            parser=_spark,
            wants_stream=True,
            software="SparkControl",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.tecanSparkControl,
            extensions=("xlsx", "xls"),
            parser=_spark,
            wants_stream=True,
            software="SparkControl",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.tecanMagellan,
            extensions=("xlsx", "xls"),
            parser=parse_magellan_file,
            wants_stream=True,
            software="Magellan",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.biotekEpoch2,
            extensions=("xlsx", "xls"),
            parser=parse_epoch2_file,
            wants_stream=True,
            software="Gen5",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.spectraMax190,
            extensions=("txt",),
            parser=parse_spectramax_file,
            wants_stream=False,
            software="SoftMax Pro",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.multiskanSpectrum1500,
            extensions=("txt",),
            parser=parse_multiskan_spectrum_file,
            wants_stream=False,
            software="SkanIt",
        ),
    )
}


def spec_for(model: SpectrometerModel) -> SpectrometerSpec:
    try:
        return SPECS[model]
    except KeyError:  # pragma: no cover - only reachable if the enum grows
        raise UnknownModel(f"No parser registered for {model!r}") from None


def _slug(text: str) -> str:
    """Fold a label to a comparable form: lowercase alphanumerics only."""
    return "".join(ch for ch in text.lower() if ch.isalnum())


def resolve_model(value: str | SpectrometerModel) -> SpectrometerModel:
    """Look up an instrument from a human-typed string.

    Accepts the enum value (``"Tecan Spark"``), the enum member name
    (``"tecanSpark"``), or any spacing/case/punctuation variant of either, so
    ``--queue ~/data=tecan-spark`` works as well as the exact label does.
    """
    if isinstance(value, SpectrometerModel):
        return value

    wanted = _slug(value)
    for model in SpectrometerModel:
        if wanted in (_slug(model.value), _slug(model.name)):
            return model

    known = ", ".join(m.name for m in SpectrometerModel)
    raise UnknownModel(f"Unknown spectrometer {value!r}. Known models: {known}")


def extensions_for(model: SpectrometerModel) -> tuple[str, ...]:
    return spec_for(model).extensions


def patterns_for(model: SpectrometerModel) -> tuple[str, ...]:
    return spec_for(model).patterns


def models_for_extension(extension: str) -> tuple[SpectrometerModel, ...]:
    """Every instrument that exports files with this extension (no leading dot)."""
    ext = extension.lower().lstrip(".")
    return tuple(m for m, spec in SPECS.items() if ext in spec.extensions)


def parse(
    model: SpectrometerModel | str,
    data: bytes,
    file_name: str,
) -> UnifiedPlateReaderOutput:
    """Parse *data* as an export from *model*.

    Raises :class:`UnsupportedFileType` when ``file_name``'s extension is not one
    the instrument produces, and :class:`UnknownModel` for an unrecognised model
    string. Parser-specific failures surface as whatever the parser raises.
    """
    resolved = resolve_model(model)
    spec = spec_for(resolved)

    extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if extension not in spec.extensions:
        raise UnsupportedFileType(resolved, extension, spec.extensions)

    return spec.parse(data, file_name)
