"""Unit tests for all built-in watchers and the watcher auto-discovery registry."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.watchers.ac_power import ACPowerWatcher
from app.watchers.docker_health import DockerHealthWatcher
from app.watchers.registry import WatcherRegistry
from app.watchers.resources import ResourcesWatcher
from app.watchers.system_freeze import SystemFreezeWatcher, read_heartbeat, write_heartbeat
from app.watchers.temperature import TemperatureWatcher
from tests.conftest import make_fake_statvfs, make_pid_stat


# ---------------------------------------------------------------------------
# AC Power & Battery Watcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac_power_online_loss_and_recovery(isolated_env: dict[str, Path]) -> None:
    watcher = ACPowerWatcher()
    ac_online_file = isolated_env["host_sys"] / "power_supply" / "AC0" / "online"
    bat_status_file = isolated_env["host_sys"] / "power_supply" / "BAT0" / "status"
    bat_cap_file = isolated_env["host_sys"] / "power_supply" / "BAT0" / "capacity"

    # 1. AC online -> ok
    res_ok = await watcher.check({}, {})
    assert res_ok.status == "ok"
    assert res_ok.metrics["ac_online"] is True
    assert res_ok.metrics["battery_present"] is True
    assert res_ok.metrics["battery_capacity"] == 100
    assert res_ok.metrics["low_battery"] is False

    # 2. AC loss -> critical
    ac_online_file.write_text("0\n", encoding="utf-8")
    bat_status_file.write_text("Discharging\n", encoding="utf-8")
    bat_cap_file.write_text("78\n", encoding="utf-8")

    res_loss = await watcher.check({}, {})
    assert res_loss.status == "critical"
    assert res_loss.metrics["ac_online"] is False
    assert res_loss.metrics["battery_capacity"] == 78
    assert res_loss.alert_title == "AC Power Lost"
    assert res_loss.alert_message is not None

    # 3. AC recovery -> ok
    ac_online_file.write_text("1\n", encoding="utf-8")
    bat_status_file.write_text("Charging\n", encoding="utf-8")

    res_recovered = await watcher.check({}, {})
    assert res_recovered.status == "ok"
    assert res_recovered.metrics["ac_online"] is True
    assert "AC online" in res_recovered.summary


@pytest.mark.asyncio
async def test_ac_power_low_battery_warning_while_discharging(
    isolated_env: dict[str, Path],
) -> None:
    watcher = ACPowerWatcher()
    ps_dir = isolated_env["host_sys"] / "power_supply"
    # Simulate battery discharging at 15% even while AC reports online (e.g., weak charger)
    (ps_dir / "BAT0" / "status").write_text("Discharging\n", encoding="utf-8")
    (ps_dir / "BAT0" / "capacity").write_text("15\n", encoding="utf-8")

    res_warn = await watcher.check(
        {"alert_on_battery_low": True, "low_battery_pct": 20}, {}
    )
    assert res_warn.status == "warning"
    assert res_warn.metrics["low_battery"] is True
    assert res_warn.alert_title == "Low Battery Warning"

    # Disabling low-battery alert suppresses the warning
    res_suppressed = await watcher.check(
        {"alert_on_battery_low": False, "low_battery_pct": 20}, {}
    )
    assert res_suppressed.status == "ok"
    assert res_suppressed.metrics["low_battery"] is False

    # AC loss + low battery -> critical combined alert
    (ps_dir / "AC0" / "online").write_text("0\n", encoding="utf-8")
    res_crit = await watcher.check(
        {"alert_on_battery_low": True, "low_battery_pct": 20}, {}
    )
    assert res_crit.status == "critical"
    assert res_crit.metrics["low_battery"] is True
    assert "Low Battery" in (res_crit.alert_title or "")


# ---------------------------------------------------------------------------
# Temperature Watcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_temperature_multi_sensor_and_thresholds(
    isolated_env: dict[str, Path],
) -> None:
    watcher = TemperatureWatcher()
    sys_root = isolated_env["host_sys"]
    pkg_temp = sys_root / "hwmon" / "hwmon4" / "temp1_input"

    # Normal temps -> ok, all 3 chip families reported (coretemp, nvme, acpitz)
    res_ok = await watcher.check({"warning_c": 70, "critical_c": 85, "hysteresis_c": 5}, {})
    assert res_ok.status == "ok"
    assert res_ok.metrics["max_c"] == 46.0
    chips = {s["chip"] for s in res_ok.metrics["sensors"]}
    assert {"coretemp", "nvme", "acpitz"}.issubset(chips)
    assert len(res_ok.metrics["sensors"]) == 5

    # Warning threshold
    pkg_temp.write_text("73500\n", encoding="utf-8")
    res_warn = await watcher.check({"warning_c": 70, "critical_c": 85, "hysteresis_c": 5}, {})
    assert res_warn.status == "warning"
    assert res_warn.metrics["max_c"] == 73.5
    assert "Package id 0" in res_warn.metrics["max_sensor"]
    assert res_warn.alert_title is not None

    # Critical threshold
    pkg_temp.write_text("88000\n", encoding="utf-8")
    res_crit = await watcher.check({"warning_c": 70, "critical_c": 85, "hysteresis_c": 5}, {})
    assert res_crit.status == "critical"
    assert res_crit.metrics["max_c"] == 88.0
    assert res_crit.alert_title is not None


@pytest.mark.asyncio
async def test_temperature_hysteresis_behavior(isolated_env: dict[str, Path]) -> None:
    watcher = TemperatureWatcher()
    pkg_temp = isolated_env["host_sys"] / "hwmon" / "hwmon4" / "temp1_input"
    cfg = {"warning_c": 70, "critical_c": 85, "hysteresis_c": 5}

    # Enter critical at 86°C
    pkg_temp.write_text("86000\n", encoding="utf-8")
    assert (await watcher.check(cfg, {})).status == "critical"

    # Drop to 82°C (> 85 - 5 = 80°C): stays critical due to hysteresis
    pkg_temp.write_text("82000\n", encoding="utf-8")
    assert (await watcher.check(cfg, {})).status == "critical"

    # Drop to 79°C (<= 80°C, >= 70°C): steps down to warning
    pkg_temp.write_text("79000\n", encoding="utf-8")
    assert (await watcher.check(cfg, {})).status == "warning"

    # Drop to 67°C (> 70 - 5 = 65°C): stays warning due to hysteresis
    pkg_temp.write_text("67000\n", encoding="utf-8")
    assert (await watcher.check(cfg, {})).status == "warning"

    # Drop to 65°C (<= 65°C): clears back to ok
    pkg_temp.write_text("65000\n", encoding="utf-8")
    assert (await watcher.check(cfg, {})).status == "ok"


# ---------------------------------------------------------------------------
# System Freeze & Heartbeat Watcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_system_freeze_unclean_reboot_and_clean_shutdown(
    isolated_env: dict[str, Path],
) -> None:
    proc_root = isolated_env["host_proc"]
    hb_path = isolated_env["config_dir"] / "state" / "heartbeat.json"

    # Case 1: Previous heartbeat had clean_shutdown=False and different boot_id -> critical alert
    hb_path.write_text(
        json.dumps(
            {
                "boot_id": "11111111-2222-3333-4444-555555555555",
                "timestamp": 1000.0,
                "uptime_seconds": 5000.0,
                "clean_shutdown": False,
            }
        ),
        encoding="utf-8",
    )
    watcher = SystemFreezeWatcher()
    alert = await watcher.on_startup(
        {"downtime_alert_seconds": 120},
        {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1045.0},
    )
    assert alert is not None
    assert alert.status == "critical"
    assert alert.metrics["unclean_reboot"] is True
    assert alert.metrics["boot_changed"] is True
    assert "Unclean Reboot" in (alert.alert_title or "")

    # Verify graceful shutdown marks clean_shutdown=True
    await watcher.on_shutdown(
        {}, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1100.0}
    )
    saved_hb = read_heartbeat(hb_path)
    assert saved_hb is not None
    assert saved_hb["clean_shutdown"] is True

    # Case 2: Next startup after clean_shutdown=True does NOT false-alert even with new boot_id
    (proc_root / "sys" / "kernel" / "random" / "boot_id").write_text(
        "99999999-8888-7777-6666-555555555555\n", encoding="utf-8"
    )
    watcher2 = SystemFreezeWatcher()
    no_alert = await watcher2.on_startup(
        {"downtime_alert_seconds": 120},
        {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1600.0},
    )
    assert no_alert is None

    # Case 3: Unclean downtime gap (> downtime_alert_seconds) with same boot_id -> critical
    write_heartbeat(hb_path, clean_shutdown=False, proc_root=proc_root, now=2000.0)
    watcher3 = SystemFreezeWatcher()
    gap_alert = await watcher3.on_startup(
        {"downtime_alert_seconds": 120},
        {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 2300.0},
    )
    assert gap_alert is not None
    assert gap_alert.status == "critical"
    assert gap_alert.metrics["boot_changed"] is False
    assert gap_alert.metrics["downtime_seconds"] == 300.0


@pytest.mark.asyncio
async def test_system_freeze_hung_d_state_load_and_stall(
    isolated_env: dict[str, Path],
) -> None:
    proc_root = isolated_env["host_proc"]
    hb_path = isolated_env["config_dir"] / "state" / "heartbeat.json"
    watcher = SystemFreezeWatcher()
    cfg = {
        "hung_process_seconds": 60,
        "stall_threshold_seconds": 10,
        "load_per_core_warning": 3.0,
        "load_per_core_critical": 6.0,
    }

    # First check registers PID 303 ('nfsd-io') in D-state at t=1000 (0s stuck -> ok)
    res0 = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1000.0}
    )
    assert res0.status == "ok"
    assert res0.metrics["d_state_count"] == 1
    assert res0.metrics["hung_processes"] == []

    # At t=1030 (30s < 60s): still ok
    res1 = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1030.0}
    )
    assert res1.status == "ok"

    # At t=1065 (65s >= 60s): hung process triggers warning
    res2 = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1065.0}
    )
    assert res2.status == "warning"
    assert len(res2.metrics["hung_processes"]) == 1
    assert res2.metrics["hung_processes"][0]["pid"] == 303
    assert res2.metrics["hung_processes"][0]["name"] == "nfsd-io"

    # At t=1125 (125s >= 120s): escalates to critical
    res3 = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1125.0}
    )
    assert res3.status == "critical"

    # Process exits D-state -> clears back to ok
    (proc_root / "303" / "stat").write_text(make_pid_stat(303, "nfsd-io", "S"), encoding="utf-8")
    res_clear = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1140.0}
    )
    assert res_clear.status == "ok"
    assert res_clear.metrics["d_state_count"] == 0

    # High load average (2 CPU cores in fake cpuinfo): 6.5 -> 3.25/core (warning)
    (proc_root / "loadavg").write_text("6.50 4.00 2.00 4/180 4321\n", encoding="utf-8")
    res_load_warn = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1155.0}
    )
    assert res_load_warn.status == "warning"
    assert res_load_warn.metrics["cpu_cores"] == 2
    assert res_load_warn.metrics["load_per_core"] == 3.25

    # Critical load average: 13.0 -> 6.50/core (critical)
    (proc_root / "loadavg").write_text("13.00 9.00 5.00 12/180 4321\n", encoding="utf-8")
    res_load_crit = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1170.0}
    )
    assert res_load_crit.status == "critical"
    assert res_load_crit.metrics["load_per_core"] == 6.5

    # Reset load to normal and test scheduler stall lag
    (proc_root / "loadavg").write_text("0.40 0.35 0.30 1/180 4321\n", encoding="utf-8")
    res_stall_warn = await watcher.check(
        cfg,
        {
            "heartbeat_path": hb_path,
            "host_proc": proc_root,
            "now": 1185.0,
            "stall_lag_seconds": 12.5,
        },
    )
    assert res_stall_warn.status == "warning"
    assert res_stall_warn.metrics["stall_lag_seconds"] == 12.5

    res_stall_crit = await watcher.check(
        cfg,
        {
            "heartbeat_path": hb_path,
            "host_proc": proc_root,
            "now": 1200.0,
            "stall_lag_seconds": 24.0,
        },
    )
    assert res_stall_crit.status == "critical"
    assert res_stall_crit.metrics["stall_lag_seconds"] == 24.0


@pytest.mark.asyncio
async def test_system_freeze_deadman_url_ping(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc_root = isolated_env["host_proc"]
    hb_path = isolated_env["config_dir"] / "state" / "heartbeat.json"
    pinged: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pinged.append(str(request.url))
        return httpx.Response(200, text="OK")

    mock_transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def _patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = mock_transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("app.watchers.system_freeze.httpx.AsyncClient", _patched_client)

    watcher = SystemFreezeWatcher()
    cfg = {"deadman_url": "https://hc-ping.example/test-uuid"}

    # Healthy tick pings dead-man's-switch URL
    res_ok = await watcher.check(
        cfg, {"heartbeat_path": hb_path, "host_proc": proc_root, "now": 1000.0}
    )
    assert res_ok.status == "ok"
    assert res_ok.metrics["deadman_configured"] is True
    assert res_ok.metrics["deadman_ping_ok"] is True
    assert pinged == ["https://hc-ping.example/test-uuid"]

    # Unhealthy tick (critical stall) must NOT ping dead-man's-switch URL
    res_crit = await watcher.check(
        cfg,
        {
            "heartbeat_path": hb_path,
            "host_proc": proc_root,
            "now": 1015.0,
            "stall_lag_seconds": 30.0,
        },
    )
    assert res_crit.status == "critical"
    assert len(pinged) == 1


# ---------------------------------------------------------------------------
# Resources Watcher (RAM, Disk, OOM)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resources_ram_disk_and_oom_delta(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc_root = isolated_env["host_proc"]
    watcher = ResourcesWatcher()
    cfg = {
        "ram_warning_pct": 85,
        "ram_critical_pct": 95,
        "disk_warning_pct": 85,
        "disk_critical_pct": 95,
        "disk_path": str(isolated_env["config_dir"]),
        "alert_on_oom": True,
    }

    # Baseline: RAM 40%, Disk 45%, OOM 0 -> ok
    monkeypatch.setattr(os, "statvfs", lambda _p: make_fake_statvfs(100.0, 45.0))
    res_ok = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_ok.status == "ok"
    assert res_ok.metrics["ram_pct"] == 40.0
    assert res_ok.metrics["disk_pct"] == 45.0
    assert res_ok.metrics["oom_kill_delta"] == 0

    # RAM warning (88% used -> 480,000 / 4,000,000 kB available)
    (proc_root / "meminfo").write_text(
        "MemTotal:        4000000 kB\nMemAvailable:     480000 kB\n", encoding="utf-8"
    )
    res_ram_warn = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_ram_warn.status == "warning"
    assert res_ram_warn.metrics["ram_pct"] == 88.0

    # RAM critical (96% used -> 160,000 / 4,000,000 kB available)
    (proc_root / "meminfo").write_text(
        "MemTotal:        4000000 kB\nMemAvailable:     160000 kB\n", encoding="utf-8"
    )
    res_ram_crit = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_ram_crit.status == "critical"
    assert res_ram_crit.metrics["ram_pct"] == 96.0

    # Restore RAM to normal; test Disk warning & critical
    (proc_root / "meminfo").write_text(
        "MemTotal:        4000000 kB\nMemAvailable:    2400000 kB\n", encoding="utf-8"
    )
    monkeypatch.setattr(os, "statvfs", lambda _p: make_fake_statvfs(100.0, 88.0))
    res_disk_warn = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_disk_warn.status == "warning"
    assert res_disk_warn.metrics["disk_pct"] == 88.0

    monkeypatch.setattr(os, "statvfs", lambda _p: make_fake_statvfs(100.0, 97.0))
    res_disk_crit = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_disk_crit.status == "critical"
    assert res_disk_crit.metrics["disk_pct"] == 97.0

    # Restore Disk to normal; increment vmstat oom_kill 0 -> 3 => critical delta
    monkeypatch.setattr(os, "statvfs", lambda _p: make_fake_statvfs(100.0, 40.0))
    (proc_root / "vmstat").write_text("nr_free_pages 375000\noom_kill 3\n", encoding="utf-8")
    res_oom = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_oom.status == "critical"
    assert res_oom.metrics["oom_kill_total"] == 3
    assert res_oom.metrics["oom_kill_delta"] == 3

    # Steady oom_kill=3 on next tick -> delta 0 -> ok
    res_oom_steady = await watcher.check(cfg, {"host_proc": proc_root})
    assert res_oom_steady.status == "ok"
    assert res_oom_steady.metrics["oom_kill_delta"] == 0


# ---------------------------------------------------------------------------
# Docker Health Watcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_docker_health_missing_socket_and_mocked_containers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watcher = DockerHealthWatcher()

    # Missing socket reports unknown gracefully
    res_missing = await watcher.check(
        {"socket_path": str(tmp_path / "missing.sock")}, {}
    )
    assert res_missing.status == "unknown"
    assert res_missing.metrics["available"] is False

    # Create a dummy path to satisfy Path(socket_path).exists() and mock httpx.AsyncClient
    fake_sock = tmp_path / "docker.sock"
    fake_sock.write_text("", encoding="utf-8")

    containers_payload: list[dict[str, Any]] = [
        {"Id": "aaa111", "Names": ["/jellyfin"], "State": "running", "Status": "Up 2 hours (healthy)"},
        {"Id": "bbb222", "Names": ["/immich"], "State": "running", "Status": "Up 10 minutes (unhealthy)"},
        {"Id": "ccc333", "Names": ["/worker"], "State": "exited", "Status": "Exited (137) 1 minute ago"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/containers/json":
            return httpx.Response(200, json=containers_payload)
        if request.url.path == "/containers/ccc333/json":
            return httpx.Response(200, json={"State": {"OOMKilled": True, "ExitCode": 137}})
        return httpx.Response(404)

    mock_transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def _patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = mock_transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("app.watchers.docker_health.httpx.AsyncClient", _patched_client)

    res_fail = await watcher.check({"socket_path": str(fake_sock)}, {})
    assert res_fail.status == "critical"
    assert res_fail.metrics["available"] is True
    assert res_fail.metrics["unhealthy"] == 1
    assert res_fail.metrics["failed"] == 1
    assert "OOMKilled" in (res_fail.alert_message or "")

    # Filtering to only the healthy container returns ok
    res_filtered = await watcher.check(
        {"socket_path": str(fake_sock), "watch_containers": "jellyfin"}, {}
    )
    assert res_filtered.status == "ok"
    assert res_filtered.metrics["total"] == 1


# ---------------------------------------------------------------------------
# Watcher Registry & Dynamic Plugin Discovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_builtin_and_custom_plugin_discovery(
    isolated_env: dict[str, Path],
) -> None:
    plugins_dir = isolated_env["config_dir"] / "plugins"

    # Drop a valid custom plugin
    (plugins_dir / "custom_ping.py").write_text(
        """
from app.watchers.base import BaseWatcher, ConfigField, WatcherResult

class CustomPingWatcher(BaseWatcher):
    id = "custom_ping"
    name = "Custom Ping Check"
    description = "Dynamic plugin test watcher."
    category = "network"
    icon = "wifi"
    default_enabled = True
    config_schema = [
        ConfigField(key="target", label="Target", type="string", default="1.1.1.1"),
    ]

    async def check(self, config, context):
        cfg = self.merge_config(config)
        return WatcherResult(
            status="ok",
            summary=f"Reachable {cfg['target']}",
            metrics={"target": cfg["target"]},
        )
""".lstrip(),
        encoding="utf-8",
    )

    # Drop a broken plugin to verify error isolation
    (plugins_dir / "broken_plugin.py").write_text(
        "raise RuntimeError('intentional plugin load failure')\n",
        encoding="utf-8",
    )

    registry = WatcherRegistry()
    discovered = registry.discover(plugins_dir=plugins_dir)

    # All 5 built-ins are auto-discovered
    for builtin_id in ("ac_power", "temperature", "system_freeze", "resources", "docker_health"):
        assert builtin_id in discovered
        assert discovered[builtin_id].source == "builtin"

    # Custom plugin is discovered and runnable
    assert "custom_ping" in discovered
    assert discovered["custom_ping"].source == "plugin"
    plugin_result = await discovered["custom_ping"].watcher.check({"target": "10.0.0.1"}, {})
    assert plugin_result.status == "ok"
    assert plugin_result.metrics["target"] == "10.0.0.1"

    # Broken plugin error is recorded without crashing discovery
    assert "broken_plugin.py" in registry.plugin_errors
