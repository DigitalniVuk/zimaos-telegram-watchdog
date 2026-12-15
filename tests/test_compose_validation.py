"""Validation tests for ZimaOS docker-compose.yml manifests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_PATHS = [
    REPO_ROOT / "docker-compose.yml",
    REPO_ROOT / "Apps" / "telegram-watchdog" / "docker-compose.yml",
]


def _parse_volume(vol: Any) -> dict[str, Any]:
    """Normalize both short-form ('src:dst:ro') and long-form dict volume specs."""
    if isinstance(vol, dict):
        return {
            "source": str(vol.get("source", "")),
            "target": str(vol.get("target", "")),
            "read_only": bool(vol.get("read_only", False)),
        }
    if isinstance(vol, str):
        parts = vol.split(":")
        source = parts[0] if len(parts) >= 1 else ""
        target = parts[1] if len(parts) >= 2 else ""
        mode = parts[2] if len(parts) >= 3 else ""
        return {
            "source": source,
            "target": target,
            "read_only": "ro" in mode.split(","),
        }
    raise AssertionError(f"Unsupported volume definition: {vol!r}")


@pytest.mark.parametrize("compose_path", COMPOSE_PATHS, ids=["root", "app-store"])
def test_compose_valid_yaml_and_zimaos_schema(compose_path: Path) -> None:
    assert compose_path.is_file(), f"Missing compose file: {compose_path}"
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    # Top-level x-casaos metadata
    casaos = data.get("x-casaos")
    assert isinstance(casaos, dict), "Missing top-level x-casaos block"

    main_service_name = casaos.get("main")
    assert isinstance(main_service_name, str) and main_service_name
    services = data.get("services")
    assert isinstance(services, dict) and main_service_name in services

    title = casaos.get("title")
    assert isinstance(title, dict) and title.get("en_US"), "Missing x-casaos.title.en_US"

    port_map = str(casaos.get("port_map", ""))
    assert port_map == "8765", f"Expected port_map '8765', got {port_map!r}"

    icon = casaos.get("icon")
    assert isinstance(icon, str) and icon.startswith("https://") and icon.endswith("icon.svg")

    architectures = casaos.get("architectures")
    assert isinstance(architectures, list)
    assert "amd64" in architectures
    assert "arm64" in architectures

    # Main service validation
    svc = services[main_service_name]
    assert isinstance(svc, dict)
    assert svc.get("restart") == "unless-stopped"
    assert "ghcr.io/" in str(svc.get("image", ""))

    # Validate required mounts
    raw_volumes = svc.get("volumes")
    assert isinstance(raw_volumes, list) and len(raw_volumes) >= 3
    volumes = [_parse_volume(v) for v in raw_volumes]

    config_mounts = [v for v in volumes if v["target"] == "/config"]
    assert len(config_mounts) == 1, "Expected exactly one /config volume mount"
    assert config_mounts[0]["source"].startswith("/DATA/AppData/"), (
        f"Config volume must persist under /DATA/AppData/, got {config_mounts[0]['source']!r}"
    )
    assert config_mounts[0]["read_only"] is False, "/config mount must be writable"

    sys_mounts = [v for v in volumes if v["source"] == "/sys"]
    assert len(sys_mounts) == 1, "Expected host /sys mount"
    assert sys_mounts[0]["target"] == "/host/sys"
    assert sys_mounts[0]["read_only"] is True, "/sys mount must be read-only"

    proc_mounts = [v for v in volumes if v["source"] == "/proc"]
    assert len(proc_mounts) == 1, "Expected host /proc mount"
    assert proc_mounts[0]["target"] == "/host/proc"
    assert proc_mounts[0]["read_only"] is True, "/proc mount must be read-only"

    # Port exposure matches port_map
    ports = svc.get("ports")
    assert isinstance(ports, list) and len(ports) >= 1
    exposed_targets = {
        str(p["target"]) if isinstance(p, dict) else str(p).split(":")[-1].split("/")[0]
        for p in ports
    }
    assert port_map in exposed_targets

    # Service-level x-casaos documentation
    svc_casaos = svc.get("x-casaos")
    assert isinstance(svc_casaos, dict)
    assert isinstance(svc_casaos.get("volumes"), list) and svc_casaos["volumes"]
    assert isinstance(svc_casaos.get("ports"), list) and svc_casaos["ports"]
    assert isinstance(svc_casaos.get("envs"), list) and svc_casaos["envs"]

    # Resource limits defined for low-RAM laptop
    limits = svc.get("deploy", {}).get("resources", {}).get("limits", {})
    assert limits.get("memory"), "Expected deploy.resources.limits.memory to be set"


def test_root_and_app_store_compose_match() -> None:
    root_data = yaml.safe_load(COMPOSE_PATHS[0].read_text(encoding="utf-8"))
    store_data = yaml.safe_load(COMPOSE_PATHS[1].read_text(encoding="utf-8"))
    assert root_data == store_data, (
        "docker-compose.yml and Apps/telegram-watchdog/docker-compose.yml must remain identical"
    )
