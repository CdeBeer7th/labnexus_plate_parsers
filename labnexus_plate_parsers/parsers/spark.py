from __future__ import annotations

import re
from typing import Any

from openpyxl import load_workbook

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

Row = tuple[Any, ...]
WELL_RE = re.compile(r"^[A-Z]{1,2}\d{1,2}$")


# --------------------------------------------------------------------------- #
# Low-level sheet helpers
# --------------------------------------------------------------------------- #
def _load_rows(file) -> list[Row]:
    wb = load_workbook(file, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    return rows


def _cell(row: Row, idx: int | None) -> Any:
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _clean(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _after_colon(v: Any) -> str | None:
    """'Serial number: 0000000000' -> '0000000000'; 'Device: Spark' -> 'Spark'."""
    if isinstance(v, str) and ":" in v:
        return v.split(":", 1)[1].strip()
    return _clean(v)


def _q(value: Any, unit: str | None) -> Quantity | None:
    if not _is_number(value):
        return None
    return Quantity(value=float(value), unit=unit if unit else "(unitless)")


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
class SparkControlParser:
    LABEL_COL = 0
    VALUE_COL = 4
    UNIT_COL = 5

    def __init__(self, content, file_name) -> None:
        self.file_name = file_name
        self.rows = _load_rows(content)
        self.actions_idx = self._find_marker("List of actions")
        self.header_idx = self._find_data_header()
        # Region-scoped key/value maps avoid label collisions across sections.
        self.head_kv = self._kv(0, self.actions_idx)  # top metadata
        self.settings_kv = self._kv(self.actions_idx, self.header_idx)  # action params

    # -- structure discovery ------------------------------------------------ #
    def _find_marker(self, text: str) -> int:
        for i, row in enumerate(self.rows):
            c0 = _cell(row, 0)
            if isinstance(c0, str) and c0.strip().startswith(text):
                return i
        return 0

    def _find_data_header(self) -> int:
        for i, row in enumerate(self.rows):
            c0 = _cell(row, 0)
            if isinstance(c0, str) and c0.strip().startswith("Cycle Nr."):
                return i
        for i, row in enumerate(self.rows):  # endpoint fallback: row of well names
            if any(isinstance(x, str) and WELL_RE.match(x.strip() or "") for x in row):
                return i
        raise ValueError(
            "Could not locate a data header row in the SparkControl export."
        )

    def _kv(self, start: int, stop: int) -> dict[str, tuple[Any, Any]]:
        """{label: (value, unit)} from a label/value/unit block. First win per label."""
        out: dict[str, tuple[Any, Any]] = {}
        for row in self.rows[start:stop]:
            label = _cell(row, self.LABEL_COL)
            if not isinstance(label, str) or not label.strip():
                continue
            key = label.strip().rstrip(":").strip()
            if key not in out:
                out[key] = (_cell(row, self.VALUE_COL), _cell(row, self.UNIT_COL))
        return out

    def _find_label(self, kv: dict, prefix: str) -> str | None:
        return next((k for k in kv if k.lower().startswith(prefix.lower())), None)

    # -- metadata ----------------------------------------------------------- #
    def _metadata(self) -> InstrumentMetadata:
        kv = self.head_kv

        # Method name: row 0 is "Method name: <value>" (all in label cell).
        c0 = _cell(self.rows[0], 0)
        method_name = _after_colon(c0) if isinstance(c0, str) and ":" in c0 else None

        # "Application: SparkControl" in label cell; version in value cell.
        app_label = self._find_label(kv, "Application")
        software = SoftwareMetadata(
            software_name=_after_colon(app_label) if app_label else "SparkControl",
            software_version=_clean(kv[app_label][0]) if app_label else None,
        )

        # "Device: Spark" in label cell; "Serial number: ..." in value cell.
        dev_label = self._find_label(kv, "Device")
        firmware = _clean(kv.get("Firmware", (None, None))[0])
        device = DeviceMetadata(
            manufacturer=Manufacturer.TECAN,
            model_number=_after_colon(dev_label) if dev_label else "Spark",
            equipment_serial_number=_after_colon(kv[dev_label][0])
            if dev_label
            else None,
            firmware_version=firmware,
            supported_measurement_types=self._supported_types(firmware),
        )

        experiment = ExperimentMetadata(
            protocol_name=method_name,
            experiment_type=self._experiment_type(),
            analyst=_clean(self._val(kv, "User")),
            measurement_time=self._measurement_start(),
            container_type=self._container_type(self._val(kv, "Plate")),
            well_count=self._well_count(),
        )

        return InstrumentMetadata(
            file=FileMetadata(file_name=self.file_name, raw_file_format="xlsx"),
            software=software,
            device=device,
            experiment=experiment,
            custom_info=self._custom_info(),
        )

    @staticmethod
    def _val(kv: dict, label: str) -> Any:
        return kv.get(label, (None, None))[0]

    @staticmethod
    def _supported_types(firmware: str | None) -> list[MeasurementType]:
        if not firmware:
            return []
        fw = firmware.upper()
        out: list[MeasurementType] = []
        if "ABS" in fw:
            out.append(MeasurementType.ULTRAVIOLET_ABSORBANCE)
        if "FLUOR" in fw:
            out.append(MeasurementType.FLUORESCENCE)
        if "LUM" in fw:
            out.append(MeasurementType.LUMINESCENCE)
        return out

    def _experiment_type(self) -> ExperimentType | None:
        modes = {
            _clean(_cell(r, 1))
            for r in self.rows[: self.header_idx]
            if isinstance(_cell(r, 0), str) and _cell(r, 0).strip() == "Mode"
        }
        if "Kinetic" in modes:
            return ExperimentType.KINETIC
        return ExperimentType.ENDPOINT

    def _measurement_start(self) -> str | None:
        # Last "Start Time" before the data header = data-acquisition start.
        start = None
        for r in self.rows[: self.header_idx]:
            if isinstance(_cell(r, 0), str) and _cell(r, 0).strip() == "Start Time":
                start = _cell(r, self.VALUE_COL)
        return start

    def _run_end(self) -> str | None:
        for r in self.rows[self.header_idx :]:
            if isinstance(_cell(r, 0), str) and _cell(r, 0).strip() == "End Time":
                return _cell(r, self.VALUE_COL)
        return None

    @staticmethod
    def _container_type(plate: Any) -> str | None:
        if not isinstance(plate, str):
            return None
        m = re.search(
            r"Immulon(\d+)|(\d+)\s*Flat|(\d+)ft|\b(6|12|24|48|96|384|1536)\b", plate
        )
        n = next((g for g in (m.groups() if m else []) if g), None)
        return f"{n}-well plate" if n else plate.strip()

    def _well_count(self) -> int | None:
        header = self.rows[self.header_idx]
        wells = [
            c for c in header if isinstance(c, str) and WELL_RE.match(c.strip() or "")
        ]
        return len(wells) or None

    def _custom_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {}

        def fmt(kv: dict, label: str) -> Any:
            value, unit = kv.get(label, (None, None))
            if value is None:
                return None
            return f"{value} {unit}".strip() if unit else _clean(value)

        for label in (
            "System",
            "Date",
            "Time",
            "Plate",
            "Lid lifter",
            "Humidity Cassette",
            "Smooth mode",
        ):
            v = fmt(self.head_kv, label)
            if v is not None:
                info[label] = v

        for label in ("Plate area", "Part of Plate", "Settle time"):
            v = fmt(self.settings_kv, label)
            if v is not None:
                info[label] = v

        shaking = {
            k.replace("Shaking (Linear) ", "").lower(): fmt(self.settings_kv, k)
            for k in self.settings_kv
            if k.startswith("Shaking")
        }
        if shaking:
            info["shaking"] = shaking

        kinetic = {}
        if self._val(self.settings_kv, "Kinetic duration") is not None:
            kinetic["duration"] = _clean(
                self._val(self.settings_kv, "Kinetic duration")
            )
        if self._val(self.settings_kv, "Interval time") is not None:
            kinetic["interval"] = _clean(self._val(self.settings_kv, "Interval time"))
        if kinetic:
            info["kinetic"] = kinetic

        end = self._run_end()
        if end is not None:
            info["run_end_time"] = _clean(end)
        return info

    # -- data --------------------------------------------------------------- #
    def _read_table(self):
        header = self.rows[self.header_idx]
        idx = {
            (c.strip() if isinstance(c, str) else c): j for j, c in enumerate(header)
        }
        time_col = idx.get("Time [s]")
        temp_col = next(
            (j for c, j in idx.items() if isinstance(c, str) and c.startswith("Temp.")),
            None,
        )
        cycle_col = idx.get("Cycle Nr.", 0)
        well_cols = {
            c: j for c, j in idx.items() if isinstance(c, str) and WELL_RE.match(c)
        }

        times: list[float] = []
        temps: list[float | None] = []
        series: dict[str, list[float | None]] = {w: [] for w in well_cols}

        for n, row in enumerate(self.rows[self.header_idx + 1 :]):
            c0 = _cell(row, cycle_col)
            is_data = _is_number(c0) or (isinstance(c0, str) and c0.strip().isdigit())
            if not is_data:
                break
            t = _cell(row, time_col)
            times.append(float(t) if _is_number(t) else float(n))
            tp = _cell(row, temp_col)
            temps.append(float(tp) if _is_number(tp) else None)
            for w, j in well_cols.items():
                v = _cell(row, j)
                series[w].append(float(v) if _is_number(v) else None)
        return times, temps, series

    def _device_control(self) -> DeviceControl:
        kv = self.settings_kv
        wl_val, wl_unit = kv.get("Measurement wavelength", (None, None))
        flashes = self._val(kv, "Number of flashes")
        return DeviceControl(
            measurement_type=MeasurementType.ULTRAVIOLET_ABSORBANCE,
            detector_wavelength=_q(wl_val, wl_unit or "nm"),
            number_of_averages=int(flashes) if _is_number(flashes) else None,
        )

    def _label_name(self) -> str | None:
        # Last "Name" before the data table = the measurement label ("Label 1").
        name = None
        for r in self.rows[: self.header_idx]:
            if isinstance(_cell(r, 0), str) and _cell(r, 0).strip() == "Name":
                name = _cell(r, 1) or _cell(r, self.VALUE_COL)
        return _clean(name)

    def _measurement_group(
        self,
        times: list[float],
        temps: list[float | None],
        raw_series: dict[str, list[float | None]],
        kinetic: bool,
    ) -> MeasurementGroup:
        dc = self._device_control()

        out_series: list[Series] = []
        for well, ys in raw_series.items():
            if all(v is None for v in ys):  # well outside the measured plate area
                continue
            role = None  # omit 'unknown' to save space; set when a layout is present
            if kinetic:
                out_series.append(Series(location=well, values=ys, sample_role=role))
            else:
                first = next((v for v in ys if v is not None), None)
                out_series.append(Series(location=well, value=first, sample_role=role))

        domain = None
        auxiliary: list[AuxiliarySeries] = []
        if kinetic:
            domain = Domain(name="elapsed time", unit="s", values=times)
            # Temperature coincides exactly with the kinetic domain (same row per
            # cycle) — attach as AuxiliarySeries rather than a separate group.
            if any(t is not None for t in temps):
                auxiliary.append(
                    AuxiliarySeries(
                        name="temperature",
                        unit="C",
                        values=temps,
                    )
                )

        return MeasurementGroup(
            device_control=dc,
            measure_unit="AU",
            domain=domain,
            series=out_series,
            auxiliary=auxiliary,
            plate_well_count=self._well_count(),
            measurement_time=self._measurement_start(),
            analytical_method_identifier=self._label_name(),
        )

    def _temp_group(
        self,
        temps: list[float | None],
        kinetic: bool,
    ) -> MeasurementGroup | None:
        """Return a standalone temperature group for endpoint runs.

        Kinetic runs already carry temperature as an AuxiliarySeries aligned to
        the shared domain, so no separate group is needed there.  For endpoint
        runs the temperature reading has no absorbance domain to coincide with,
        so it becomes its own scalar group.
        """
        if kinetic:
            return None  # already handled as AuxiliarySeries
        first_temp = next((t for t in temps if t is not None), None)
        if first_temp is None:
            return None
        return MeasurementGroup(
            device_control=DeviceControl(measurement_type=MeasurementType.TEMPERATURE),
            measure_unit="C",
            domain=None,
            series=[Series(location="instrument", value=first_temp)],
        )

    # -- entrypoint --------------------------------------------------------- #
    def parse(self) -> UnifiedPlateReaderOutput:
        times, temps, raw_series = self._read_table()
        kinetic = len(times) > 1
        groups: list[MeasurementGroup] = [
            self._measurement_group(times, temps, raw_series, kinetic)
        ]
        temp_group = self._temp_group(temps, kinetic)
        if temp_group is not None:
            groups.append(temp_group)
        return UnifiedPlateReaderOutput(
            metadata=self._metadata(),
            measurement_groups=groups,
        )
