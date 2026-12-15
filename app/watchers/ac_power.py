"""AC mains power and laptop battery watcher reading Linux sysfs power_supply."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import get_host_sys
from app.watchers.base import BaseWatcher, ConfigField, WatcherResult


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _power_supply_dir(sys_root: Path) -> Path | None:
    for candidate in (sys_root / "class" / "power_supply", sys_root / "power_supply"):
        if candidate.is_dir():
            return candidate
    return None


class ACPowerWatcher(BaseWatcher):
    """Monitors AC power adapter online status and battery discharge level."""

    id = "ac_power"
    name = "AC Power & Battery"
    description = (
        "Monitors mains AC power adapter status and laptop battery level to detect power outages."
    )
    category = "power"
    icon = "zap"
    default_enabled = True
    config_schema = [
        ConfigField(
            key="alert_on_battery_low",
            label="Alert on Low Battery",
            type="boolean",
            default=True,
            description="Raise a warning when battery is discharging below the threshold.",
        ),
        ConfigField(
            key="low_battery_pct",
            label="Low Battery Threshold",
            type="number",
            default=20,
            min=5,
            max=95,
            step=5,
            unit="%",
            description="Battery percentage at or below which a low-battery warning triggers.",
        ),
    ]

    async def check(self, config: dict[str, Any], context: dict[str, Any]) -> WatcherResult:
        cfg = self.merge_config(config)
        alert_on_low = bool(cfg.get("alert_on_battery_low", True))
        low_pct = float(cfg.get("low_battery_pct", 20))

        sys_root = Path(context["host_sys"]) if "host_sys" in context else get_host_sys()
        ps_dir = _power_supply_dir(sys_root)
        if ps_dir is None:
            return WatcherResult(
                status="unknown",
                summary="Power supply sysfs directory not found",
                metrics={
                    "ac_online": None,
                    "mains_adapters": [],
                    "battery_present": False,
                    "battery_capacity": None,
                    "battery_status": None,
                    "low_battery": False,
                },
            )

        mains_adapters: list[dict[str, Any]] = []
        batteries: list[dict[str, Any]] = []

        for entry in sorted(ps_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            ps_type = (_read_text(entry / "type") or "").strip().lower()
            if ps_type == "mains":
                online_val = _read_int(entry / "online")
                if online_val is not None:
                    mains_adapters.append(
                        {"name": entry.name, "online": bool(online_val == 1)}
                    )
            elif ps_type == "battery":
                present_val = _read_int(entry / "present")
                present = True if present_val is None else bool(present_val == 1)
                capacity = _read_int(entry / "capacity")
                status_str = _read_text(entry / "status") or "Unknown"
                batteries.append(
                    {
                        "name": entry.name,
                        "present": present,
                        "capacity": capacity,
                        "status": status_str,
                    }
                )

        if not mains_adapters and not batteries:
            return WatcherResult(
                status="unknown",
                summary="No AC mains or battery sensors detected",
                metrics={
                    "ac_online": None,
                    "mains_adapters": [],
                    "battery_present": False,
                    "battery_capacity": None,
                    "battery_status": None,
                    "low_battery": False,
                },
            )

        ac_online: bool | None = (
            any(m["online"] for m in mains_adapters) if mains_adapters else None
        )

        primary_bat = next((b for b in batteries if b["present"]), None)
        battery_present = primary_bat is not None
        battery_capacity: int | None = primary_bat["capacity"] if primary_bat else None
        battery_status: str | None = primary_bat["status"] if primary_bat else None

        is_discharging = (battery_status or "").strip().lower() == "discharging"
        is_low_battery = bool(
            battery_present
            and alert_on_low
            and battery_capacity is not None
            and battery_capacity <= low_pct
            and (is_discharging or ac_online is False)
        )

        metrics: dict[str, Any] = {
            "ac_online": ac_online,
            "mains_adapters": mains_adapters,
            "battery_present": battery_present,
            "battery_capacity": battery_capacity,
            "battery_status": battery_status,
            "low_battery": is_low_battery,
        }

        # Case 1: AC power lost -> critical
        if ac_online is False:
            bat_desc = (
                f"Battery {battery_status or 'Discharging'} at {battery_capacity}%"
                if battery_present and battery_capacity is not None
                else "No battery telemetry available"
            )
            if is_low_battery:
                return WatcherResult(
                    status="critical",
                    summary=f"AC power lost! {bat_desc} (<= {int(low_pct)}%)",
                    metrics=metrics,
                    alert_title="AC Power Lost & Low Battery",
                    alert_message=(
                        f"Mains AC power is offline and battery is critically low "
                        f"({battery_capacity}%, status: {battery_status})."
                    ),
                )
            return WatcherResult(
                status="critical",
                summary=f"AC power lost! {bat_desc}",
                metrics=metrics,
                alert_title="AC Power Lost",
                alert_message=f"Mains AC adapter disconnected or power outage detected. {bat_desc}.",
            )

        # Case 2: Low battery while discharging (e.g. battery-only or insufficient charger) -> warning
        if is_low_battery:
            return WatcherResult(
                status="warning",
                summary=(
                    f"Battery discharging and low: {battery_capacity}% "
                    f"(threshold {int(low_pct)}%)"
                ),
                metrics=metrics,
                alert_title="Low Battery Warning",
                alert_message=(
                    f"Battery is discharging at {battery_capacity}%, "
                    f"at or below the {int(low_pct)}% threshold."
                ),
            )

        # Case 3: Healthy
        parts: list[str] = []
        if ac_online is True:
            parts.append("AC online")
        if battery_present:
            cap_str = f"{battery_capacity}%" if battery_capacity is not None else "n/a"
            parts.append(f"Battery {battery_status} ({cap_str})")
        summary = ", ".join(parts) if parts else "Power status nominal"

        return WatcherResult(status="ok", summary=summary, metrics=metrics)
