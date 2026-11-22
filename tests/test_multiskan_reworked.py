"""Multiskan Sky exports whose 'Absorbance results' sheet was reworked by hand.

Users often replace SkanIt's wide results sheet with a tidy
``Time_min | A10 | B10 ...`` table for their own notebooks, leaving the
long-format 'Raw data <wavelength> nm' sheet untouched. Every reading is still
in the workbook, so the parser falls back to the raw sheet instead of refusing.
The rework is reproduced here from the real fixture, so no extra binary file is
committed.
"""

from __future__ import annotations

import io
from pathlib import Path

import openpyxl
import pytest

from labnexus_plate_parsers import SpectrometerModel, parse
from labnexus_plate_parsers.schema import MeasurementType

FIXTURE = Path(__file__).parent / "fixtures" / "multiskansky.xlsx"


def _absorbance(output):
    return {
        g.series[0].location: (g.domain.values, g.series[0].values)
        for g in output.measurement_groups
        if g.device_control.measurement_type is MeasurementType.ULTRAVIOLET_ABSORBANCE
    }


def _reworked(drop: tuple[str, ...] = ()) -> bytes:
    """The fixture with its wide sheet replaced by a tidy table."""
    wb = openpyxl.load_workbook(FIXTURE)
    original = parse(SpectrometerModel.multiSkanSkyHigh, FIXTURE.read_bytes(), FIXTURE.name)
    series = _absorbance(original)
    del wb["Absorbance results"]
    ws = wb.create_sheet("Absorbance results", 0)
    wells = list(series)
    ws.append(["Time_min", *wells])
    n = len(next(iter(series.values()))[0])
    for i in range(n):
        ws.append([round(i * 0.1, 3), *(series[w][1][i] for w in wells)])
    for name in drop:
        del wb[name]
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_reworked_results_sheet_falls_back_to_raw_data():
    output = parse(SpectrometerModel.multiSkanSkyHigh, _reworked(), "reworked.xlsx")
    assert output.metadata.custom_info["data_source_sheet"] == "raw data (fallback)"
    wells = _absorbance(output)
    original = _absorbance(
        parse(SpectrometerModel.multiSkanSkyHigh, FIXTURE.read_bytes(), FIXTURE.name)
    )
    assert set(wells) == set(original)
    for well, (times, values) in wells.items():
        assert values == original[well][1], well
        assert times == sorted(times)
        assert len(times) == len(original[well][0])


def test_raw_fallback_keeps_wavelength_and_temperature():
    output = parse(SpectrometerModel.multiSkanSkyHigh, _reworked(), "reworked.xlsx")
    absorbance = [
        g
        for g in output.measurement_groups
        if g.device_control.measurement_type is MeasurementType.ULTRAVIOLET_ABSORBANCE
    ]
    assert {g.device_control.detector_wavelength.value for g in absorbance} == {340.0}
    assert any(
        g.device_control.measurement_type is MeasurementType.TEMPERATURE
        for g in output.measurement_groups
    )


def test_missing_layout_and_run_log_are_tolerated():
    output = parse(
        SpectrometerModel.multiSkanSkyHigh,
        _reworked(drop=("Plate layout", "Run log")),
        "trimmed.xlsx",
    )
    assert _absorbance(output)


def test_no_usable_sheet_still_refuses():
    wb = openpyxl.load_workbook(io.BytesIO(_reworked()))
    for name in list(wb.sheetnames):
        if name.lower().startswith("raw data"):
            del wb[name]
    buffer = io.BytesIO()
    wb.save(buffer)
    with pytest.raises(ValueError, match="Raw data"):
        parse(SpectrometerModel.multiSkanSkyHigh, buffer.getvalue(), "broken.xlsx")


#: A real reworked export from the Wessels (2025) thesis repository
#: (github.com/Francel12-w/Francel-MSc-Thesis, CoaBC/PPCS, Run1 CTP 1 mM), same
#: instrument serial as ``multiskansky.xlsx``. Its 'Absorbance results' sheet is
#: the student's own Time_min table; the raw-data sheet is untouched.
WESSELS = Path(__file__).parent / "fixtures" / "multiskansky_reworked_wessels.xlsx"


def test_real_reworked_export_matches_students_table():
    output = parse(SpectrometerModel.multiSkanSkyHigh, WESSELS.read_bytes(), WESSELS.name)
    assert output.metadata.device.equipment_serial_number == "1530-00516C"
    wells = _absorbance(output)
    rows = list(openpyxl.load_workbook(WESSELS, read_only=True)["Absorbance results"].values)
    header = rows[0]
    assert header[0] == "Time_min"
    for column, well in enumerate(header[1:], start=1):
        times, values = wells[str(well).replace(" ", "")]
        table = [row[column] for row in rows[1:] if row[0] is not None]
        assert values[: len(table)] == table
        # The raw sheet keeps the real per-well scan offset; the table is nominal.
        nominal = [row[0] * 60 for row in rows[1:] if row[0] is not None]
        assert all(-1e-6 <= t - n < 6 for t, n in zip(times, nominal, strict=False))


def test_hand_edit_is_flagged_as_broken_provenance():
    output = parse(SpectrometerModel.multiSkanSkyHigh, _reworked(), "reworked.xlsx")
    provenance = output.metadata.custom_info["provenance"]
    assert provenance["status"] == "hand_edited"
    assert provenance["edited_sheets"] == ["Absorbance results"]
    assert provenance["data_recovered_from"] == ["Raw data 340 nm"]


def test_untouched_export_has_no_provenance_flag():
    output = parse(SpectrometerModel.multiSkanSkyHigh, FIXTURE.read_bytes(), FIXTURE.name)
    assert "provenance" not in output.metadata.custom_info
