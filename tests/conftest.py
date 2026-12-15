"""Shared pytest fixtures for isolated config, fake /host/sys, and fake /host/proc."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _make_pid_stat(pid: int, comm: str, state: str) -> str:
    """Create a realistic Linux /proc/<pid>/stat line."""
    # Fields after '(comm)': state ppid pgrp session tty_nr tpgid flags ...
    return f"{pid} ({comm}) {state} 1 {pid} {pid} 0 -1 4194304 10 0 0 0 5 2 0 0 20 0 1 0 100 1048576 256\n"


@pytest.fixture()
def config_dir(tmp_path: Path) -> Path:
    """Isolated temporary CONFIG_DIR with state/ and plugins/ subdirectories."""
    cfg = tmp_path / "config"
    (cfg / "state").mkdir(parents=True, exist_ok=True)
    (cfg / "plugins").mkdir(parents=True, exist_ok=True)
    return cfg


@pytest.fixture()
def fake_host_sys(tmp_path: Path) -> Path:
    """Fake /host/sys matching an ASUS VivoBook E410MA laptop layout."""
    sys_root = tmp_path / "host_sys"

    # AC power adapter (online)
    _write_text(sys_root / "power_supply" / "AC0" / "type", "Mains\n")
    _write_text(sys_root / "power_supply" / "AC0" / "online", "1\n")

    # Laptop battery (healthy, full)
    _write_text(sys_root / "power_supply" / "BAT0" / "type", "Battery\n")
    _write_text(sys_root / "power_supply" / "BAT0" / "present", "1\n")
    _write_text(sys_root / "power_supply" / "BAT0" / "status", "Full\n")
    _write_text(sys_root / "power_supply" / "BAT0" / "capacity", "100\n")

    # NVMe hwmon sensor (hwmon3)
    _write_text(sys_root / "hwmon" / "hwmon3" / "name", "nvme\n")
    _write_text(sys_root / "hwmon" / "hwmon3" / "temp1_label", "Composite\n")
    _write_text(sys_root / "hwmon" / "hwmon3" / "temp1_input", "38000\n")

    # Intel coretemp hwmon sensor (hwmon4)
    _write_text(sys_root / "hwmon" / "hwmon4" / "name", "coretemp\n")
    _write_text(sys_root / "hwmon" / "hwmon4" / "temp1_label", "Package id 0\n")
    _write_text(sys_root / "hwmon" / "hwmon4" / "temp1_input", "46000\n")
    _write_text(sys_root / "hwmon" / "hwmon4" / "temp2_label", "Core 0\n")
    _write_text(sys_root / "hwmon" / "hwmon4" / "temp2_input", "44000\n")
    _write_text(sys_root / "hwmon" / "hwmon4" / "temp3_label", "Core 1\n")
    _write_text(sys_root / "hwmon" / "hwmon4" / "temp3_input", "43000\n")

    # ACPI thermal zone (thermal_zone0)
    _write_text(sys_root / "thermal" / "thermal_zone0" / "type", "acpitz\n")
    _write_text(sys_root / "thermal" / "thermal_zone0" / "temp", "45000\n")

    return sys_root


@pytest.fixture()
def fake_host_proc(tmp_path: Path) -> Path:
    """Fake /host/proc with loadavg, meminfo, vmstat, boot_id, uptime, cpuinfo, and sample PIDs."""
    proc_root = tmp_path / "host_proc"

    _write_text(proc_root / "loadavg", "0.40 0.35 0.30 1/180 4321\n")
    _write_text(proc_root / "uptime", "7200.50 14000.25\n")
    _write_text(
        proc_root / "cpuinfo",
        "processor\t: 0\nmodel name\t: Intel Celeron N4020\n\n"
        "processor\t: 1\nmodel name\t: Intel Celeron N4020\n",
    )
    _write_text(
        proc_root / "meminfo",
        "MemTotal:        4000000 kB\n"
        "MemFree:         1500000 kB\n"
        "MemAvailable:    2400000 kB\n"
        "Buffers:          200000 kB\n"
        "Cached:           700000 kB\n",
    )
    _write_text(
        proc_root / "vmstat",
        "nr_free_pages 375000\n"
        "pgfault 123456\n"
        "oom_kill 0\n",
    )
    _write_text(
        proc_root / "sys" / "kernel" / "random" / "boot_id",
        "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n",
    )

    # Sample PIDs: sleeping, running ('R'), and uninterruptible sleep ('D')
    _write_text(proc_root / "101" / "stat", _make_pid_stat(101, "systemd", "S"))
    _write_text(proc_root / "202" / "stat", _make_pid_stat(202, "python3", "R"))
    _write_text(proc_root / "303" / "stat", _make_pid_stat(303, "nfsd-io", "D"))

    return proc_root


@pytest.fixture()
def fake_hostname_file(tmp_path: Path) -> Path:
    return _write_text(tmp_path / "host_hostname", "zimaos-test-box\n")


@pytest.fixture()
def isolated_env(
    monkeypatch: pytest.MonkeyPatch,
    config_dir: Path,
    fake_host_sys: Path,
    fake_host_proc: Path,
    fake_hostname_file: Path,
) -> dict[str, Path]:
    """Wire CONFIG_DIR, HOST_SYS, HOST_PROC, HOST_HOSTNAME_FILE, and disable live polling."""
    monkeypatch.setenv("CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("HOST_SYS", str(fake_host_sys))
    monkeypatch.setenv("HOST_PROC", str(fake_host_proc))
    monkeypatch.setenv("HOST_HOSTNAME_FILE", str(fake_hostname_file))
    monkeypatch.setenv("TELEGRAM_DISABLE_POLLING", "1")
    monkeypatch.setenv("APP_VERSION", "1.2.3-test")
    monkeypatch.setenv("GIT_SHA", "abc1234")
    return {
        "config_dir": config_dir,
        "host_sys": fake_host_sys,
        "host_proc": fake_host_proc,
        "hostname_file": fake_hostname_file,
    }


@pytest.fixture()
def api_client(isolated_env: dict[str, Path]):
    """FastAPI TestClient backed by an isolated temporary environment without background loops."""
    from app.main import create_app

    app = create_app(
        config_dir=isolated_env["config_dir"],
        start_background_tasks=False,
    )
    with TestClient(app) as client:
        yield client


def make_pid_stat(pid: int, comm: str, state: str) -> str:
    """Public helper for tests that mutate fake /host/proc/<pid>/stat files."""
    return _make_pid_stat(pid, comm, state)


def make_fake_statvfs(total_gb: float, used_pct: float) -> Any:
    """Create a deterministic statvfs-like object for disk usage watcher tests."""

    class _FakeStatVFS:
        f_bsize = 4096
        f_frsize = 4096
        f_blocks = int((total_gb * (1024**3)) // 4096)
        f_bfree = int(round(f_blocks * (1.0 - used_pct / 100.0)))
        f_bavail = f_bfree

    return _FakeStatVFS()
