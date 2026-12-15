"""System freeze, unclean reboot recovery, hung D-state process, and dead-man's-switch watcher."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import atomic_write_json, get_config_dir, get_host_proc
from app.watchers.base import BaseWatcher, ConfigField, WatcherResult, utc_now_iso

logger = logging.getLogger(__name__)


def read_boot_id(proc_root: Path | None = None) -> str:
    root = proc_root if proc_root is not None else get_host_proc()
    try:
        val = (root / "sys" / "kernel" / "random" / "boot_id").read_text(encoding="utf-8").strip()
        return val or "unknown"
    except OSError:
        return "unknown"


def read_uptime_seconds(proc_root: Path | None = None) -> float:
    root = proc_root if proc_root is not None else get_host_proc()
    try:
        raw = (root / "uptime").read_text(encoding="utf-8").strip()
        return round(float(raw.split()[0]), 1)
    except (OSError, ValueError, IndexError):
        return 0.0


def read_cpu_count(proc_root: Path | None = None) -> int:
    root = proc_root if proc_root is not None else get_host_proc()
    try:
        cpuinfo = (root / "cpuinfo").read_text(encoding="utf-8", errors="ignore")
        count = sum(1 for line in cpuinfo.splitlines() if line.startswith("processor"))
        if count > 0:
            return count
    except OSError:
        pass
    return os.cpu_count() or 1


def read_loadavg(proc_root: Path | None = None) -> tuple[float, float, float] | None:
    root = proc_root if proc_root is not None else get_host_proc()
    try:
        parts = (root / "loadavg").read_text(encoding="utf-8").strip().split()
        return float(parts[0]), float(parts[1]), float(parts[2])
    except (OSError, ValueError, IndexError):
        return None


def scan_d_state_processes(proc_root: Path | None = None) -> list[tuple[int, str]]:
    """Scan $HOST_PROC/[0-9]*/stat for processes currently in uninterruptible sleep ('D')."""
    root = proc_root if proc_root is not None else get_host_proc()
    found: list[tuple[int, str]] = []
    if not root.is_dir():
        return found

    try:
        entries = list(root.iterdir())
    except OSError:
        return found

    for entry in entries:
        if not entry.name.isdigit():
            continue
        stat_file = entry / "stat"
        try:
            content = stat_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        lparen = content.find("(")
        rparen = content.rfind(")")
        if lparen == -1 or rparen == -1 or rparen <= lparen:
            continue
        comm = content[lparen + 1 : rparen]
        rest = content[rparen + 2 :].split()
        if not rest:
            continue
        if rest[0] == "D":
            found.append((int(entry.name), comm))
    return found


def read_heartbeat(heartbeat_path: Path) -> dict[str, Any] | None:
    if not heartbeat_path.is_file():
        return None
    try:
        data = json.loads(heartbeat_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_heartbeat(
    heartbeat_path: Path,
    *,
    clean_shutdown: bool = False,
    proc_root: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    payload = {
        "boot_id": read_boot_id(proc_root),
        "timestamp": round(now if now is not None else time.time(), 3),
        "iso_time": utc_now_iso(),
        "uptime_seconds": read_uptime_seconds(proc_root),
        "clean_shutdown": bool(clean_shutdown),
    }
    try:
        atomic_write_json(heartbeat_path, payload)
    except OSError as exc:
        logger.warning("Failed to write heartbeat file %s: %s", heartbeat_path, exc)
    return payload


class SystemFreezeWatcher(BaseWatcher):
    """Detects unclean reboots, scheduler stalls, hung D-state processes, and high load."""

    id = "system_freeze"
    name = "System Freeze & Heartbeat"
    description = (
        "Detects unclean reboots/freeze recoveries, hung D-state processes, "
        "scheduler stalls, extreme load, and pings an optional dead-man's-switch URL."
    )
    category = "reliability"
    icon = "shield-alert"
    default_enabled = True
    config_schema = [
        ConfigField(
            key="downtime_alert_seconds",
            label="Unclean Downtime Threshold",
            type="number",
            default=120,
            min=15,
            max=86400,
            step=15,
            unit="s",
            description="Minimum unclean gap (without clean shutdown) that triggers a recovery alert.",
        ),
        ConfigField(
            key="stall_threshold_seconds",
            label="Scheduler Stall Threshold",
            type="number",
            default=10,
            min=2,
            max=300,
            step=1,
            unit="s",
            description="Event-loop drift above this threshold flags a system/CPU stall.",
        ),
        ConfigField(
            key="hung_process_seconds",
            label="Hung D-State Process Threshold",
            type="number",
            default=60,
            min=10,
            max=3600,
            step=10,
            unit="s",
            description="Seconds a process must remain stuck in D-state before alerting.",
        ),
        ConfigField(
            key="load_per_core_warning",
            label="Load/Core Warning",
            type="number",
            default=3.0,
            min=0.5,
            max=20.0,
            step=0.5,
            unit="x/core",
            description="1-minute load average per CPU core warning threshold.",
        ),
        ConfigField(
            key="load_per_core_critical",
            label="Load/Core Critical",
            type="number",
            default=6.0,
            min=1.0,
            max=50.0,
            step=0.5,
            unit="x/core",
            description="1-minute load average per CPU core critical threshold.",
        ),
        ConfigField(
            key="deadman_url",
            label="Dead-Man's-Switch URL",
            type="string",
            default="",
            description="Optional HTTP GET heartbeat URL (e.g. Healthchecks.io) pinged on healthy ticks.",
        ),
    ]

    def __init__(self) -> None:
        self._d_state_since: dict[tuple[int, str], float] = {}
        self._startup_checked: bool = False
        self._last_deadman_ok: bool | None = None

    def _resolve_heartbeat_path(self, context: dict[str, Any]) -> Path:
        if "heartbeat_path" in context and context["heartbeat_path"]:
            return Path(context["heartbeat_path"])
        if "state_dir" in context and context["state_dir"]:
            return Path(context["state_dir"]) / "heartbeat.json"
        return get_config_dir() / "state" / "heartbeat.json"

    def inspect_previous_heartbeat(
        self,
        config: dict[str, Any],
        heartbeat_path: Path,
        proc_root: Path | None = None,
        now: float | None = None,
    ) -> WatcherResult | None:
        """Compare previous persisted heartbeat with current boot_id & clock to detect unclean reboot."""
        cfg = self.merge_config(config)
        downtime_threshold = float(cfg.get("downtime_alert_seconds", 120))
        prev = read_heartbeat(heartbeat_path)
        current_boot_id = read_boot_id(proc_root)
        current_uptime = read_uptime_seconds(proc_root)
        now_ts = now if now is not None else time.time()

        if not prev:
            return None
        if prev.get("clean_shutdown") is True:
            return None

        prev_ts = float(prev.get("timestamp", now_ts))
        gap_seconds = max(0.0, now_ts - prev_ts)
        prev_boot_id = str(prev.get("boot_id") or "")
        boot_changed = bool(
            prev_boot_id
            and current_boot_id
            and prev_boot_id != current_boot_id
            and prev_boot_id != "unknown"
            and current_boot_id != "unknown"
        )

        if not boot_changed and gap_seconds < downtime_threshold:
            return None

        metrics = {
            "unclean_reboot": True,
            "boot_changed": boot_changed,
            "previous_boot_id": prev_boot_id,
            "boot_id": current_boot_id,
            "downtime_seconds": round(gap_seconds, 1),
            "uptime_seconds": current_uptime,
        }

        if boot_changed:
            return WatcherResult(
                status="critical",
                summary=(
                    f"Unclean reboot detected! Boot ID changed after {int(gap_seconds)}s "
                    "without clean shutdown."
                ),
                metrics=metrics,
                alert_title="Unclean Reboot / Freeze Recovery Detected",
                alert_message=(
                    f"Host rebooted unexpectedly without a graceful shutdown "
                    f"(last heartbeat {int(gap_seconds)}s ago; boot ID changed from "
                    f"{prev_boot_id[:8]} to {current_boot_id[:8]})."
                ),
            )

        return WatcherResult(
            status="critical",
            summary=(
                f"Unclean downtime detected: {int(gap_seconds)}s gap without graceful shutdown."
            ),
            metrics=metrics,
            alert_title="Unexpected Downtime / Possible System Freeze",
            alert_message=(
                f"Watchdog recovered after an unclean gap of {int(gap_seconds)}s "
                f"(threshold: {int(downtime_threshold)}s) without clean shutdown."
            ),
        )

    async def on_startup(
        self, config: dict[str, Any], context: dict[str, Any]
    ) -> WatcherResult | None:
        proc_root = Path(context["host_proc"]) if "host_proc" in context else get_host_proc()
        hb_path = self._resolve_heartbeat_path(context)
        now_ts = float(context["now"]) if "now" in context else time.time()
        self._startup_checked = True
        alert = self.inspect_previous_heartbeat(config, hb_path, proc_root=proc_root, now=now_ts)
        write_heartbeat(hb_path, clean_shutdown=False, proc_root=proc_root, now=now_ts)
        return alert

    async def on_shutdown(
        self, config: dict[str, Any], context: dict[str, Any]
    ) -> None:
        proc_root = Path(context["host_proc"]) if "host_proc" in context else get_host_proc()
        hb_path = self._resolve_heartbeat_path(context)
        now_ts = float(context["now"]) if "now" in context else time.time()
        write_heartbeat(hb_path, clean_shutdown=True, proc_root=proc_root, now=now_ts)

    async def _ping_deadman(self, url: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
                resp = await client.get(url)
            ok = 200 <= resp.status_code < 400
            if not ok:
                logger.warning("Dead-man's-switch ping returned HTTP %s", resp.status_code)
            return ok
        except Exception as exc:
            logger.warning("Dead-man's-switch ping failed: %s", exc)
            return False

    async def check(self, config: dict[str, Any], context: dict[str, Any]) -> WatcherResult:
        cfg = self.merge_config(config)
        stall_threshold = float(cfg.get("stall_threshold_seconds", 10))
        hung_threshold = float(cfg.get("hung_process_seconds", 60))
        load_warn = float(cfg.get("load_per_core_warning", 3.0))
        load_crit = max(load_warn, float(cfg.get("load_per_core_critical", 6.0)))
        deadman_url = str(cfg.get("deadman_url") or "").strip()

        proc_root = Path(context["host_proc"]) if "host_proc" in context else get_host_proc()
        hb_path = self._resolve_heartbeat_path(context)
        now_ts = float(context["now"]) if "now" in context else time.time()

        # If on_startup wasn't called directly (e.g. unit test calling check()), inspect once
        if not self._startup_checked:
            self._startup_checked = True
            startup_alert = self.inspect_previous_heartbeat(
                cfg, hb_path, proc_root=proc_root, now=now_ts
            )
            write_heartbeat(hb_path, clean_shutdown=False, proc_root=proc_root, now=now_ts)
            if startup_alert is not None:
                return startup_alert
        else:
            write_heartbeat(hb_path, clean_shutdown=False, proc_root=proc_root, now=now_ts)

        issues: list[tuple[str, str]] = []  # (severity, detail)

        # 1. Event-loop / scheduler stall lag
        stall_lag = float(
            context.get("stall_lag_seconds", context.get("max_stall_seconds", 0.0)) or 0.0
        )
        if stall_lag > stall_threshold:
            sev = "critical" if stall_lag >= stall_threshold * 2 else "warning"
            issues.append(
                (sev, f"Scheduler stall lag {stall_lag:.1f}s (> {stall_threshold:.0f}s)")
            )

        # 2. Hung D-state processes
        current_d = scan_d_state_processes(proc_root)
        current_d_set = set(current_d)
        # Drop processes that exited D-state
        for key in list(self._d_state_since):
            if key not in current_d_set:
                del self._d_state_since[key]

        hung_processes: list[dict[str, Any]] = []
        for proc_key in current_d:
            first_seen = self._d_state_since.setdefault(proc_key, now_ts)
            stuck_for = max(0.0, now_ts - first_seen)
            if stuck_for >= hung_threshold:
                hung_processes.append(
                    {
                        "pid": proc_key[0],
                        "name": proc_key[1],
                        "stuck_seconds": round(stuck_for, 1),
                    }
                )

        if hung_processes:
            names = ", ".join(
                f"{p['name']}({p['pid']}) {int(p['stuck_seconds'])}s"
                for p in hung_processes[:5]
            )
            sev = (
                "critical"
                if len(hung_processes) >= 3
                or any(p["stuck_seconds"] >= hung_threshold * 2 for p in hung_processes)
                else "warning"
            )
            issues.append((sev, f"Hung D-state process(es): {names}"))

        # 3. Load average per CPU core
        cpu_cores = read_cpu_count(proc_root)
        loadavg = read_loadavg(proc_root)
        load_1m = loadavg[0] if loadavg else None
        load_5m = loadavg[1] if loadavg else None
        load_15m = loadavg[2] if loadavg else None
        load_per_core = (
            round(load_1m / max(1, cpu_cores), 2) if load_1m is not None else None
        )

        if load_per_core is not None:
            if load_per_core >= load_crit:
                issues.append(
                    (
                        "critical",
                        f"Critical CPU load: {load_1m:.2f} ({load_per_core:.2f}/core >= {load_crit:.1f})",
                    )
                )
            elif load_per_core >= load_warn:
                issues.append(
                    (
                        "warning",
                        f"High CPU load: {load_1m:.2f} ({load_per_core:.2f}/core >= {load_warn:.1f})",
                    )
                )

        # Combine status
        if any(sev == "critical" for sev, _ in issues):
            status = "critical"
        elif any(sev == "warning" for sev, _ in issues):
            status = "warning"
        else:
            status = "ok"

        # 4. Ping optional external dead-man's-switch URL on healthy ticks
        deadman_ping_ok: bool | None = self._last_deadman_ok
        if deadman_url and status == "ok" and context.get("ping_deadman", True):
            deadman_ping_ok = await self._ping_deadman(deadman_url)
            self._last_deadman_ok = deadman_ping_ok

        boot_id = read_boot_id(proc_root)
        uptime_seconds = read_uptime_seconds(proc_root)
        metrics: dict[str, Any] = {
            "boot_id": boot_id,
            "uptime_seconds": uptime_seconds,
            "cpu_cores": cpu_cores,
            "load_1m": load_1m,
            "load_5m": load_5m,
            "load_15m": load_15m,
            "load_per_core": load_per_core,
            "stall_lag_seconds": round(stall_lag, 2),
            "d_state_count": len(current_d),
            "hung_processes": hung_processes,
            "deadman_configured": bool(deadman_url),
            "deadman_ping_ok": deadman_ping_ok,
        }

        if status != "ok":
            details = "; ".join(msg for _, msg in issues)
            title = (
                "Critical Freeze / Overload Risk"
                if status == "critical"
                else "System Responsiveness Warning"
            )
            return WatcherResult(
                status=status,
                summary=details,
                metrics=metrics,
                alert_title=title,
                alert_message=details,
            )

        load_str = f"{load_1m:.2f} ({load_per_core:.2f}/core)" if load_1m is not None else "n/a"
        return WatcherResult(
            status="ok",
            summary=f"Responsive — load {load_str}, {len(current_d)} D-state, stall {stall_lag:.1f}s",
            metrics=metrics,
        )
