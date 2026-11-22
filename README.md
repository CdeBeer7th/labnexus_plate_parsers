# labnexus-plate-parsers

Parsers that turn plate-reader exports from eight instruments into one unified,
validated structured schema (`UnifiedPlateReaderOutput`).

Shared by [labnexus_server](https://github.com/CdeBeer7th/labnexus_server) and
the [pyProbe](https://github.com/CdeBeer7th/labnexus_pyprobe) bench client so
both agree on the supported-instrument list and produce byte-identical output.

## Usage

```python
from labnexus_plate_parsers import SpectrometerModel, parse

result = parse(SpectrometerModel.tecanSpark, raw_bytes, "run.xlsx")
print(result.measurement_count)
print(result.model_dump_json())
```

Selecting an instrument from user input, and finding out what it exports:

```python
from labnexus_plate_parsers import resolve_model, patterns_for

model = resolve_model("tecan-spark")      # also "Tecan Spark", "tecanSpark"
patterns_for(model)                        # ('*.xlsx', '*.xls')
```

`parse()` raises `UnsupportedFileType` when the extension does not match the
instrument, and `UnknownModel` for an unrecognised model string.

## Supported instruments

| Model | Export | Software |
|---|---|---|
| ThermoFischer Multiskan SkyHigh | xlsx/xls | SkanIt |
| BMG Labtech SPECTROStar Nano | xlsx/xls | MARS |
| Tecan Spark | xlsx/xls | SparkControl |
| Tecan Spark (SparkControl) | xlsx/xls | SparkControl |
| Tecan Magellan | xlsx/xls | Magellan |
| Agilent Biotek Epoch 2 | xlsx/xls | Gen5 |
| Molecular Devices SpectraMax 190 | txt | SoftMax Pro |
| ThermoFischer Multiskan Spectrum 1500 | txt | SkanIt |

## Hand-edited exports

A parser reads the file the instrument wrote. When a user has reworked that
file (the Multiskan Sky case: the wide `Absorbance results` sheet replaced by a
hand-made `Time_min | A10 | ...` table), the Multiskan parser recovers the
readings from the untouched `Raw data <wavelength> nm` sheet and records the
interference in `metadata.custom_info["provenance"]`:

```json
{"status": "hand_edited", "edited_sheets": ["Absorbance results"],
 "missing_sheets": [], "evidence": "...", "data_recovered_from": ["Raw data 340 nm"]}
```

The readings are intact, but the file is no longer a primary record: whatever
existed only in the reworked sheet is lost and nothing says who changed what.
Consumers should show this to users rather than treat the file as raw data.
Untouched exports carry no `provenance` key.

## Schema

`UnifiedPlateReaderOutput` is columnar: shared acquisition settings and the
shared x-axis (time for kinetics, wavelength for spectra) live once on each
`MeasurementGroup`, and each well's `Series` carries only its own values. Call
`.expand()` on a group or the document to rehydrate self-describing per-well
`Measurement` records.
