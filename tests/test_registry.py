"""Every supported instrument parses its real export into a valid document.

The fixtures are genuine vendor exports, one per model, so these tests are the
contract both the server and pyProbe rely on: if a parser regresses, or the
registry stops routing a model to the right parser, this fails.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from labnexus_plate_parsers import (
    SPECS,
    SpectrometerModel,
    UnifiedPlateReaderOutput,
    UnknownModel,
    UnsupportedFileType,
    extensions_for,
    models_for_extension,
    parse,
    patterns_for,
    resolve_model,
    spec_for,
)

FIXTURES = Path(__file__).parent / "fixtures"

#: One real export per supported instrument.
FIXTURE_FOR = {
    SpectrometerModel.multiSkanSkyHigh: "multiskansky.xlsx",
    SpectrometerModel.spectroStarNano: "spectrostarnano.xlsx",
    SpectrometerModel.tecanSpark: "tecan_spark.xlsx",
    SpectrometerModel.tecanSparkControl: "tecan_sparkcontrol.xlsx",
    SpectrometerModel.tecanMagellan: "tecan_magellan.xlsx",
    SpectrometerModel.biotekEpoch2: "biotek_epoch2.xlsx",
    SpectrometerModel.spectraMax190: "spectramax_190.txt",
    SpectrometerModel.multiskanSpectrum1500: "multiskan_spectrum_1500.txt",
}


def test_every_model_is_registered():
    """A new enum member without a parser should fail loudly, not at runtime."""
    assert set(SPECS) == set(SpectrometerModel)


def test_every_model_has_a_fixture():
    assert set(FIXTURE_FOR) == set(SpectrometerModel)


@pytest.mark.parametrize("model", list(SpectrometerModel), ids=lambda m: m.name)
def test_parses_real_export(model: SpectrometerModel):
    path = FIXTURES / FIXTURE_FOR[model]
    result = parse(model, path.read_bytes(), path.name)

    assert isinstance(result, UnifiedPlateReaderOutput)
    assert result.schema_version == "2.0.0"
    assert result.measurement_groups, f"{model.name} produced no measurement groups"
    assert result.measurement_count > 0
    # Round-tripping through JSON is what actually crosses the wire.
    assert UnifiedPlateReaderOutput.model_validate_json(result.model_dump_json())


@pytest.mark.parametrize("model", list(SpectrometerModel), ids=lambda m: m.name)
def test_expand_matches_series_count(model: SpectrometerModel):
    path = FIXTURES / FIXTURE_FOR[model]
    result = parse(model, path.read_bytes(), path.name)
    assert len(result.expand()) == result.measurement_count


@pytest.mark.parametrize("model", list(SpectrometerModel), ids=lambda m: m.name)
def test_file_name_is_recorded(model: SpectrometerModel):
    path = FIXTURES / FIXTURE_FOR[model]
    result = parse(model, path.read_bytes(), path.name)
    assert result.metadata.file.file_name == path.name


class TestResolveModel:
    @pytest.mark.parametrize("model", list(SpectrometerModel), ids=lambda m: m.name)
    def test_round_trips_value_and_name(self, model: SpectrometerModel):
        assert resolve_model(model.value) is model
        assert resolve_model(model.name) is model
        assert resolve_model(model) is model

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("tecan-spark", SpectrometerModel.tecanSpark),
            ("TECAN SPARK", SpectrometerModel.tecanSpark),
            ("tecan_magellan", SpectrometerModel.tecanMagellan),
            ("biotek epoch 2", SpectrometerModel.biotekEpoch2),
            ("spectramax190", SpectrometerModel.spectraMax190),
            (
                "Molecular Devices SpectraMax 190",
                SpectrometerModel.spectraMax190,
            ),
        ],
    )
    def test_accepts_loose_spelling(self, text: str, expected: SpectrometerModel):
        assert resolve_model(text) is expected

    def test_rejects_unknown(self):
        with pytest.raises(UnknownModel) as excinfo:
            resolve_model("Hitachi U-2000")
        # The message has to be useful in a CLI, so it lists the alternatives.
        assert "multiSkanSkyHigh" in str(excinfo.value)


class TestFileTypeGuard:
    def test_rejects_wrong_extension(self):
        with pytest.raises(UnsupportedFileType) as excinfo:
            parse(SpectrometerModel.tecanSpark, b"anything", "run.txt")
        error = excinfo.value
        assert error.extension == "txt"
        assert error.accepted == ("xlsx", "xls")
        assert "expected xlsx/xls" in str(error)

    def test_rejects_missing_extension(self):
        with pytest.raises(UnsupportedFileType):
            parse(SpectrometerModel.spectraMax190, b"anything", "run")

    def test_extension_check_is_case_insensitive(self):
        path = FIXTURES / FIXTURE_FOR[SpectrometerModel.biotekEpoch2]
        assert parse(SpectrometerModel.biotekEpoch2, path.read_bytes(), "RUN.XLSX")


class TestSpecMetadata:
    def test_patterns_are_globs(self):
        assert patterns_for(SpectrometerModel.tecanSpark) == ("*.xlsx", "*.xls")
        assert patterns_for(SpectrometerModel.spectraMax190) == ("*.txt",)

    def test_extensions_have_no_dots(self):
        for model in SpectrometerModel:
            assert all(not e.startswith(".") for e in extensions_for(model))

    def test_models_for_extension_tolerates_a_leading_dot(self):
        assert models_for_extension(".txt") == models_for_extension("txt")

    def test_txt_models(self):
        assert set(models_for_extension("txt")) == {
            SpectrometerModel.spectraMax190,
            SpectrometerModel.multiskanSpectrum1500,
        }

    def test_spark_variants_share_one_parser(self):
        assert (
            spec_for(SpectrometerModel.tecanSpark).parser
            is spec_for(SpectrometerModel.tecanSparkControl).parser
        )
