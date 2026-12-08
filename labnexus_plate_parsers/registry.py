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
from labnexus_plate_parsers.parsers.agilent_gen5 import (
    parse_agilent_gen5_csv_file,
    parse_agilent_gen5_file,
)
from labnexus_plate_parsers.parsers.biolector import parse_biolector_file
from labnexus_plate_parsers.parsers.biolog_asc import parse_biolog_asc_file
from labnexus_plate_parsers.parsers.biotek_epoch2 import parse_epoch2_file
from labnexus_plate_parsers.parsers.bmg_mars import parse_bmg_mars_file
from labnexus_plate_parsers.parsers.bmg_smart_control import (
    parse_bmg_smart_control_file,
)
from labnexus_plate_parsers.parsers.moldev_softmax_pro import (
    parse_moldev_softmax_pro_file,
)
from labnexus_plate_parsers.parsers.msd_methodical_mind import (
    parse_msd_methodical_mind_file,
)
from labnexus_plate_parsers.parsers.msd_workbench import parse_msd_workbench_file
from labnexus_plate_parsers.parsers.multiskan_spectrum_1500 import (
    parse_multiskan_spectrum_file,
)
from labnexus_plate_parsers.parsers.multiskansky import parse_multiskan_file
from labnexus_plate_parsers.parsers.perkin_elmer_envision import parse_envision_file
from labnexus_plate_parsers.parsers.revvity_kaleido import parse_kaleido_file
from labnexus_plate_parsers.parsers.spark import SparkControlParser
from labnexus_plate_parsers.parsers.spectramax_190 import parse_spectramax_file
from labnexus_plate_parsers.parsers.spectrostarnano import parse_spectrostar_file
from labnexus_plate_parsers.parsers.tecan_magellan import parse_magellan_file
from labnexus_plate_parsers.parsers.thermo_genesys30 import parse_genesys30_file
from labnexus_plate_parsers.parsers.thermo_genesys_on_board import (
    parse_genesys_on_board_file,
)
from labnexus_plate_parsers.parsers.thermo_nanodrop_8000 import (
    parse_nanodrop_8000_file,
)
from labnexus_plate_parsers.parsers.thermo_nanodrop_eight import (
    parse_nanodrop_eight_file,
)
from labnexus_plate_parsers.parsers.thermo_nanodrop_one import parse_nanodrop_one_file
from labnexus_plate_parsers.parsers.thermo_qubit import (
    parse_qubit4_file,
    parse_qubit_flex_file,
)
from labnexus_plate_parsers.parsers.thermo_skanit_report import (
    parse_skanit_report_file,
)
from labnexus_plate_parsers.parsers.thermo_visionlite import parse_visionlite_file
from labnexus_plate_parsers.parsers.unchained_labs_lunatic import parse_lunatic_file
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


def _gen5_dispatch(file: Any, file_name: str) -> UnifiedPlateReaderOutput:
    """Agilent Gen5 exports as either tab-delimited .txt or comma .csv.

    Both dialects share the ``agilentGen5`` model entry (extensions ("txt",
    "csv")); dispatch on the file's extension to the entrypoint built for that
    dialect.
    """
    extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if extension == "csv":
        return parse_agilent_gen5_csv_file(file, file_name)
    return parse_agilent_gen5_file(file, file_name)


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
        # ---------------------------------------------------------------- #
        # Added instruments (raw-corpus-verified; see PARSER_COVERAGE_REPORT.md)
        # ---------------------------------------------------------------- #
        SpectrometerSpec(
            model=SpectrometerModel.agilentGen5,
            extensions=("txt", "csv"),
            parser=_gen5_dispatch,
            wants_stream=False,
            software="Gen5",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.softMaxPro,
            extensions=("txt",),
            parser=parse_moldev_softmax_pro_file,
            wants_stream=False,
            software="SoftMax Pro",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.perkinElmerEnvision,
            extensions=("csv",),
            parser=parse_envision_file,
            wants_stream=False,
            software="EnVision Workstation",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.revvityKaleido,
            extensions=("csv",),
            parser=parse_kaleido_file,
            wants_stream=False,
            software="Kaleido",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.bmgMars,
            extensions=("csv",),
            parser=parse_bmg_mars_file,
            wants_stream=False,
            software="MARS",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.bmgSmartControl,
            extensions=("xlsx",),
            parser=parse_bmg_smart_control_file,
            wants_stream=False,
            software="SMART Control",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoGenesys30,
            extensions=("csv", "tsv"),
            parser=parse_genesys30_file,
            wants_stream=False,
            software="Genesys30",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoGenesysOnBoard,
            extensions=("csv",),
            parser=parse_genesys_on_board_file,
            wants_stream=False,
            software="Genesys On-Board",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoVisionlite,
            extensions=("csv",),
            parser=parse_visionlite_file,
            wants_stream=False,
            software="VISIONlite",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoNanodropOne,
            extensions=("csv", "xlsx"),
            parser=parse_nanodrop_one_file,
            wants_stream=False,
            software="NanoDrop One",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoNanodrop8000,
            extensions=("txt",),
            parser=parse_nanodrop_8000_file,
            wants_stream=False,
            software="NanoDrop 8000",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoNanodropEight,
            extensions=("txt",),
            parser=parse_nanodrop_eight_file,
            wants_stream=False,
            software="NanoDrop Eight",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoSkanItReport,
            extensions=("xlsx",),
            parser=parse_skanit_report_file,
            wants_stream=True,
            software="SkanIt",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoQubit4,
            extensions=("csv", "xlsx"),
            parser=parse_qubit4_file,
            wants_stream=False,
            software="Qubit 4 software",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.thermoQubitFlex,
            extensions=("csv", "xlsx"),
            parser=parse_qubit_flex_file,
            wants_stream=False,
            software="Qubit Flex software",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.unchainedLabsLunatic,
            extensions=("csv", "xlsx"),
            parser=parse_lunatic_file,
            wants_stream=False,
            software="Lunatic/Stunner Client",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.msdMethodicalMind,
            extensions=("txt",),
            parser=parse_msd_methodical_mind_file,
            wants_stream=False,
            software="Methodical Mind",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.msdWorkbench,
            extensions=("csv", "xlsx"),
            parser=parse_msd_workbench_file,
            wants_stream=False,
            software="MSD Discovery Workbench",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.biolector,
            extensions=("csv", "zip"),
            parser=parse_biolector_file,
            wants_stream=False,
            software="BioLection / BioLector XT HMI",
        ),
        SpectrometerSpec(
            model=SpectrometerModel.biologAsc,
            extensions=("asc",),
            parser=parse_biolog_asc_file,
            wants_stream=False,
            software="",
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
