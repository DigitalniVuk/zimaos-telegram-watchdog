"""Hardware temperature watcher reading Linux hwmon and thermal_zone sysfs nodes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.config import get_host_sys
from app.watchers.base import BaseWatcher, ConfigField, WatcherResult

_TEMP_INPUT_RE = re.compile(r"^temp(\d+)_input$")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_millidegrees_c(path: Path) -> float | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    temp_c = value / 1000.0
    # Filter bogus disconnected sensor readings
    if temp_c < -50.0 or temp_c > 200.0:
        return None
    return round(temp_c, 1)


def _find_subdir(sys_root: Path, name: str) -> Path | None:
    for candidate in (sys_root / "class" / name, sys_root / name):
        if candidate.is_dir():
            return candidate
    return None


def _read_hwmon_sensors(sys_root: Path) -> list[dict[str, Any]]:
    sensors: list[dict[str, Any]] = []
    hwmon_root = _find_subdir(sys_root, "hwmon")
    if hwmon_root is None:
        return sensors

    for hwmon_dir in sorted(hwmon_root.iterdir(), key=lambda p: p.name):
        if not hwmon_dir.is_dir():
            continue
        chip = _read_text(hwmon_dir / "name") or hwmon_dir.name
        temp_inputs: list[tuple[int, Path]] = []
        try:
            for item in hwmon_dir.iterdir():
                m = _TEMP_INPUT_RE.match(item.name)
                if m:
                    temp_inputs.append((int(m.group(1)), item))
        except OSError:
            continue

        temp_inputs.sort(key=lambda pair: pair[0])
        for idx, input_path in temp_inputs:
            temp_c = _read_millidegrees_c(input_path)
            if temp_c is None:
                continue
            raw_label = _read_text(hwmon_dir / f"temp{idx}_label")
            if raw_label:
                label = f"{chip}: {raw_label}"
            elif len(temp_inputs) == 1:
                label = chip
            else:
                label = f"{chip} temp{idx}"
            sensors.append(
                {
                    "id": f"{hwmon_dir.name}_temp{idx}",
                    "chip": chip,
                    "label": label,
                    "temp_c": temp_c,
                    "source": "hwmon",
                }
            )
    return sensors


def _read_thermal_zone_sensors(
    sys_root: Path, existing_chips: set[str]
) -> list[dict[str, Any]]:
    sensors: list[dict[str, Any]] = []
    thermal_root = _find_subdir(sys_root, "thermal")
    if thermal_root is None:
        return sensors

    for zone_dir in sorted(thermal_root.iterdir(), key=lambda p: p.name):
        if not zone_dir.is_dir() or not zone_dir.name.startswith("thermal_zone"):
            continue
        zone_type = _read_text(zone_dir / "type") or zone_dir.name
        # Supplement hwmon without duplicating chips already covered by hwmon
        if existing_chips and zone_type.lower() in existing_chips:
            continue
        temp_c = _read_millidegrees_c(zone_dir / "temp")
        if temp_c is None:
            continue
        sensors.append(
            {
                "id": zone_dir.name,
                "chip": zone_type,
                "label": f"{zone_type} ({zone_dir.name})",
                "temp_c": temp_c,
                "source": "thermal",
            }
        )
    return sensors


class TemperatureWatcher(BaseWatcher):
    """Monitors CPU, NVMe, and ACPI temperatures with warning/critical thresholds and hysteresis."""

    id = "temperature"
    name = "System Temperatures"
    description = (
        "Monitors CPU (coretemp), NVMe SSD, and ACPI thermal sensors with configurable hysteresis."
    )
    category = "hardware"
    icon = "thermometer"
    default_enabled = True
    config_schema = [
        ConfigField(
            key="warning_c",
            label="Warning Threshold",
            type="number",
            default=70,
            min=30,
            max=110,
            step=1,
            unit="°C",
            description="Temperature at or above which a warning is raised.",
        ),
        ConfigField(
            key="critical_c",
            label="Critical Threshold",
            type="number",
            default=85,
            min=40,
            max=120,
            step=1,
            unit="°C",
            description="Temperature at or above which a critical alert is raised.",
        ),
        ConfigField(
            key="hysteresis_c",
            label="Hysteresis",
            type="number",
            default=5,
            min=0,
            max=20,
            step=1,
            unit="°C",
            description="Degrees below threshold required before an alert clears.",
        ),
    ]

    def __init__(self) -> None:
        self._last_status: str = "ok"

    async def check(self, config: dict[str, Any], context: dict[str, Any]) -> WatcherResult:
        cfg = self.merge_config(config)
        warn_c = float(cfg.get("warning_c", 70))
        crit_c = max(warn_c, float(cfg.get("critical_c", 85)))
        hyst_c = max(0.0, float(cfg.get("hysteresis_c", 5)))

        sys_root = Path(context["host_sys"]) if "host_sys" in context else get_host_sys()
        hwmon_sensors = _read_hwmon_sensors(sys_root)
        existing_chips = {s["chip"].lower() for s in hwmon_sensors}
        thermal_sensors = _read_thermal_zone_sensors(sys_root, existing_chips)
        sensors = hwmon_sensors + thermal_sensors

        if not sensors:
            return WatcherResult(
                status="unknown",
                summary="No temperature sensors found",
                metrics={
                    "sensors": [],
                    "max_c": None,
                    "max_sensor": None,
                    "warning_c": warn_c,
                    "critical_c": crit_c,
                    "hysteresis_c": hyst_c,
                },
            )

        hottest = max(sensors, key=lambda s: s["temp_c"])
        max_c = float(hottest["temp_c"])
        max_sensor = str(hottest["label"])

        prev_status = str(context.get("previous_status") or self._last_status or "ok")

        if max_c >= crit_c:
            status = "critical"
        elif prev_status == "critical" and max_c > (crit_c - hyst_c):
            status = "critical"
        elif max_c >= warn_c:
            status = "warning"
        elif prev_status in ("warning", "critical") and max_c > (warn_c - hyst_c):
            status = "warning"
        else:
            status = "ok"

        self._last_status = status

        metrics = {
            "sensors": sensors,
            "max_c": max_c,
            "max_sensor": max_sensor,
            "warning_c": warn_c,
            "critical_c": crit_c,
            "hysteresis_c": hyst_c,
        }

        if status == "critical":
            hot_list = ", ".join(
                f"{s['label']}={s['temp_c']:.1f}°C"
                for s in sorted(sensors, key=lambda x: x["temp_c"], reverse=True)[:4]
            )
            return WatcherResult(
                status="critical",
                summary=f"Critical temp: {max_c:.1f}°C ({max_sensor})",
                metrics=metrics,
                alert_title=f"Critical Temperature ({max_c:.1f}°C)",
                alert_message=(
                    f"Peak temperature reached {max_c:.1f}°C on {max_sensor} "
                    f"(critical >= {crit_c:.0f}°C). Readings: {hot_list}."
                ),
            )

        if status == "warning":
            hot_list = ", ".join(
                f"{s['label']}={s['temp_c']:.1f}°C"
                for s in sorted(sensors, key=lambda x: x["temp_c"], reverse=True)[:4]
            )
            return WatcherResult(
                status="warning",
                summary=f"High temp: {max_c:.1f}°C ({max_sensor})",
                metrics=metrics,
                alert_title=f"High Temperature Warning ({max_c:.1f}°C)",
                alert_message=(
                    f"Peak temperature reached {max_c:.1f}°C on {max_sensor} "
                    f"(warning >= {warn_c:.0f}°C). Readings: {hot_list}."
                ),
            )

        return WatcherResult(
            status="ok",
            summary=f"Peak {max_c:.1f}°C ({max_sensor}) across {len(sensors)} sensors",
            metrics=metrics,
        )
