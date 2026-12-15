"""RAM, disk usage, and Linux OOM-killer delta watcher."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.config import get_config_dir, get_host_proc
from app.watchers.base import BaseWatcher, ConfigField, WatcherResult


def _parse_meminfo(proc_root: Path) -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        content = (proc_root / "meminfo").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return values
    for line in content.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            values[key.strip()] = int(parts[0])
        except ValueError:
            continue
    return values


def _parse_oom_kill(proc_root: Path) -> int | None:
    try:
        content = (proc_root / "vmstat").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for line in content.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "oom_kill":
            try:
                return int(parts[1])
            except ValueError:
                return None
    return None


def _resolve_disk_path(configured_path: str) -> str:
    cleaned = (configured_path or "").strip()
    if cleaned:
        return cleaned
    host_data = Path("/host/data")
    if host_data.exists():
        return str(host_data)
    cfg_dir = get_config_dir()
    if cfg_dir.exists():
        return str(cfg_dir)
    return "/"


class ResourcesWatcher(BaseWatcher):
    """Monitors host RAM usage, disk utilization, and kernel OOM-killer deltas."""

    id = "resources"
    name = "Memory, Disk & OOM"
    description = (
        "Monitors host RAM utilization, storage disk usage, and newly triggered kernel OOM kills."
    )
    category = "system"
    icon = "cpu"
    default_enabled = True
    config_schema = [
        ConfigField(
            key="ram_warning_pct",
            label="RAM Warning",
            type="number",
            default=85,
            min=50,
            max=99,
            step=1,
            unit="%",
            description="RAM usage percentage that triggers a warning.",
        ),
        ConfigField(
            key="ram_critical_pct",
            label="RAM Critical",
            type="number",
            default=95,
            min=60,
            max=100,
            step=1,
            unit="%",
            description="RAM usage percentage that triggers a critical alert.",
        ),
        ConfigField(
            key="disk_warning_pct",
            label="Disk Warning",
            type="number",
            default=85,
            min=50,
            max=99,
            step=1,
            unit="%",
            description="Disk usage percentage that triggers a warning.",
        ),
        ConfigField(
            key="disk_critical_pct",
            label="Disk Critical",
            type="number",
            default=95,
            min=60,
            max=100,
            step=1,
            unit="%",
            description="Disk usage percentage that triggers a critical alert.",
        ),
        ConfigField(
            key="disk_path",
            label="Disk Path",
            type="string",
            default="",
            description="Filesystem path to check (empty auto-selects /host/data or CONFIG_DIR).",
        ),
        ConfigField(
            key="alert_on_oom",
            label="Alert on OOM Kills",
            type="boolean",
            default=True,
            description="Raise a critical alert whenever new kernel OOM kills are recorded.",
        ),
    ]

    def __init__(self) -> None:
        self._last_oom_kill: int | None = None

    async def check(self, config: dict[str, Any], context: dict[str, Any]) -> WatcherResult:
        cfg = self.merge_config(config)
        ram_warn = float(cfg.get("ram_warning_pct", 85))
        ram_crit = max(ram_warn, float(cfg.get("ram_critical_pct", 95)))
        disk_warn = float(cfg.get("disk_warning_pct", 85))
        disk_crit = max(disk_warn, float(cfg.get("disk_critical_pct", 95)))
        alert_on_oom = bool(cfg.get("alert_on_oom", True))
        disk_path = _resolve_disk_path(str(cfg.get("disk_path") or ""))

        proc_root = Path(context["host_proc"]) if "host_proc" in context else get_host_proc()

        issues: list[tuple[str, str]] = []

        # 1. RAM usage from $HOST_PROC/meminfo
        mem = _parse_meminfo(proc_root)
        ram_pct: float | None = None
        ram_used_mb: float | None = None
        ram_total_mb: float | None = None

        mem_total = mem.get("MemTotal")
        if mem_total and mem_total > 0:
            if "MemAvailable" in mem:
                mem_avail = mem["MemAvailable"]
            else:
                mem_avail = (
                    mem.get("MemFree", 0)
                    + mem.get("Buffers", 0)
                    + mem.get("Cached", 0)
                )
            used_kb = max(0, mem_total - mem_avail)
            ram_pct = round((used_kb / mem_total) * 100.0, 1)
            ram_used_mb = round(used_kb / 1024.0, 1)
            ram_total_mb = round(mem_total / 1024.0, 1)

            if ram_pct >= ram_crit:
                issues.append(
                    ("critical", f"Critical RAM usage: {ram_pct:.1f}% ({ram_used_mb:.0f}/{ram_total_mb:.0f} MB)")
                )
            elif ram_pct >= ram_warn:
                issues.append(
                    ("warning", f"High RAM usage: {ram_pct:.1f}% ({ram_used_mb:.0f}/{ram_total_mb:.0f} MB)")
                )

        # 2. Disk usage via os.statvfs
        disk_pct: float | None = None
        disk_used_gb: float | None = None
        disk_total_gb: float | None = None
        try:
            st = os.statvfs(disk_path)
            block_size = st.f_frsize or st.f_bsize
            total_bytes = st.f_blocks * block_size
            used_bytes = max(0, (st.f_blocks - st.f_bfree) * block_size)
            if total_bytes > 0:
                disk_pct = round((used_bytes / total_bytes) * 100.0, 1)
                disk_used_gb = round(used_bytes / (1024**3), 2)
                disk_total_gb = round(total_bytes / (1024**3), 2)

                if disk_pct >= disk_crit:
                    issues.append(
                        (
                            "critical",
                            f"Critical disk usage on {disk_path}: {disk_pct:.1f}% ({disk_used_gb:.1f}/{disk_total_gb:.1f} GB)",
                        )
                    )
                elif disk_pct >= disk_warn:
                    issues.append(
                        (
                            "warning",
                            f"High disk usage on {disk_path}: {disk_pct:.1f}% ({disk_used_gb:.1f}/{disk_total_gb:.1f} GB)",
                        )
                    )
        except OSError:
            pass

        # 3. Kernel OOM killer counter delta from $HOST_PROC/vmstat
        oom_total = _parse_oom_kill(proc_root)
        oom_delta = 0
        if oom_total is not None:
            if self._last_oom_kill is not None and oom_total > self._last_oom_kill:
                oom_delta = oom_total - self._last_oom_kill
            self._last_oom_kill = oom_total
            if alert_on_oom and oom_delta > 0:
                issues.append(
                    ("critical", f"Kernel OOM killer triggered ({oom_delta} new kill(s), total {oom_total})")
                )

        metrics: dict[str, Any] = {
            "ram_pct": ram_pct,
            "ram_used_mb": ram_used_mb,
            "ram_total_mb": ram_total_mb,
            "disk_pct": disk_pct,
            "disk_used_gb": disk_used_gb,
            "disk_total_gb": disk_total_gb,
            "disk_path": disk_path,
            "oom_kill_total": oom_total,
            "oom_kill_delta": oom_delta,
        }

        if ram_pct is None and disk_pct is None and oom_total is None:
            return WatcherResult(
                status="unknown",
                summary="Unable to read host memory or disk telemetry",
                metrics=metrics,
            )

        if any(sev == "critical" for sev, _ in issues):
            status = "critical"
        elif any(sev == "warning" for sev, _ in issues):
            status = "warning"
        else:
            status = "ok"

        if status != "ok":
            detail = "; ".join(msg for _, msg in issues)
            title = (
                "Critical System Resource Alert"
                if status == "critical"
                else "System Resource Warning"
            )
            return WatcherResult(
                status=status,
                summary=detail,
                metrics=metrics,
                alert_title=title,
                alert_message=detail,
            )

        parts: list[str] = []
        if ram_pct is not None:
            parts.append(f"RAM {ram_pct:.1f}%")
        if disk_pct is not None:
            parts.append(f"Disk {disk_pct:.1f}%")
        if oom_total is not None:
            parts.append(f"OOM {oom_total}")
        return WatcherResult(
            status="ok",
            summary=", ".join(parts) if parts else "Resources nominal",
            metrics=metrics,
        )
