"""Docker container health watcher using direct Unix domain socket HTTP calls via httpx."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx

from app.watchers.base import BaseWatcher, ConfigField, WatcherResult

_EXIT_CODE_RE = re.compile(r"exited\s*\((-?\d+)\)", re.IGNORECASE)


def _parse_exit_code(status_text: str) -> int | None:
    match = _EXIT_CODE_RE.search(status_text or "")
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _parse_watch_list(raw: str) -> set[str]:
    return {item.strip() for item in (raw or "").split(",") if item.strip()}


class DockerHealthWatcher(BaseWatcher):
    """Monitors Docker container states over /var/run/docker.sock without docker-py."""

    id = "docker_health"
    name = "Docker Containers"
    description = (
        "Monitors Docker containers for unhealthy, restarting, or non-zero exit states "
        "directly via the Docker Unix socket."
    )
    category = "containers"
    icon = "box"
    default_enabled = False
    config_schema = [
        ConfigField(
            key="socket_path",
            label="Docker Socket Path",
            type="string",
            default="/var/run/docker.sock",
            description="Path to the mounted Docker daemon Unix socket.",
        ),
        ConfigField(
            key="watch_containers",
            label="Watched Containers",
            type="string",
            default="",
            description="Optional comma-separated container names to watch (leave empty for all).",
        ),
        ConfigField(
            key="alert_on_unhealthy",
            label="Alert on Unhealthy",
            type="boolean",
            default=True,
            description="Alert when a container reports Docker health status 'unhealthy'.",
        ),
        ConfigField(
            key="alert_on_restarting",
            label="Alert on Restarting",
            type="boolean",
            default=True,
            description="Alert when a container is stuck in a restart loop.",
        ),
        ConfigField(
            key="alert_on_failed_exit",
            label="Alert on Non-Zero Exits / OOM",
            type="boolean",
            default=True,
            description="Alert when a container exited with a non-zero status code or OOMKilled.",
        ),
    ]

    async def check(self, config: dict[str, Any], context: dict[str, Any]) -> WatcherResult:
        cfg = self.merge_config(config)
        socket_path = str(cfg.get("socket_path") or "/var/run/docker.sock").strip()
        watch_set = _parse_watch_list(str(cfg.get("watch_containers") or ""))
        alert_unhealthy = bool(cfg.get("alert_on_unhealthy", True))
        alert_restarting = bool(cfg.get("alert_on_restarting", True))
        alert_failed_exit = bool(cfg.get("alert_on_failed_exit", True))

        if not Path(socket_path).exists():
            return WatcherResult(
                status="unknown",
                summary=f"Docker socket not mounted ({socket_path})",
                metrics={
                    "available": False,
                    "total": 0,
                    "running": 0,
                    "unhealthy": 0,
                    "restarting": 0,
                    "failed": 0,
                    "containers": [],
                },
            )

        try:
            transport = httpx.AsyncHTTPTransport(uds=socket_path)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://docker", timeout=5.0
            ) as client:
                resp = await client.get("/containers/json", params={"all": "1"})
                resp.raise_for_status()
                raw_containers = resp.json()
                if not isinstance(raw_containers, list):
                    raw_containers = []

                issues: list[str] = []
                summaries: list[dict[str, Any]] = []
                running_count = 0
                unhealthy_count = 0
                restarting_count = 0
                failed_count = 0
                seen_names: set[str] = set()

                for item in raw_containers:
                    if not isinstance(item, dict):
                        continue
                    names = item.get("Names") or []
                    name = (
                        str(names[0]).lstrip("/")
                        if names
                        else str(item.get("Id", ""))[:12]
                    )
                    if watch_set and name not in watch_set:
                        continue
                    seen_names.add(name)

                    state = str(item.get("State") or "").lower()
                    status_str = str(item.get("Status") or "")
                    status_lower = status_str.lower()
                    is_unhealthy = "(unhealthy)" in status_lower or "unhealthy" in status_lower

                    container_healthy = True

                    if state == "running":
                        running_count += 1
                    if is_unhealthy:
                        unhealthy_count += 1
                        if alert_unhealthy:
                            container_healthy = False
                            issues.append(f"{name}: unhealthy ({status_str})")
                    if state == "restarting":
                        restarting_count += 1
                        if alert_restarting:
                            container_healthy = False
                            issues.append(f"{name}: restarting ({status_str})")
                    elif state == "dead":
                        failed_count += 1
                        container_healthy = False
                        issues.append(f"{name}: dead ({status_str})")
                    elif state == "exited":
                        exit_code = _parse_exit_code(status_str)
                        oom_killed = False
                        if alert_failed_exit and (exit_code is None or exit_code != 0):
                            # Best-effort inspect for OOMKilled detail
                            cid = item.get("Id")
                            if cid:
                                try:
                                    ins = await client.get(f"/containers/{cid}/json")
                                    if ins.status_code == 200:
                                        st_obj = (ins.json() or {}).get("State") or {}
                                        oom_killed = bool(st_obj.get("OOMKilled"))
                                        if exit_code is None and "ExitCode" in st_obj:
                                            exit_code = int(st_obj["ExitCode"])
                                except Exception:
                                    pass
                        if alert_failed_exit and (
                            oom_killed or (exit_code is not None and exit_code != 0)
                        ):
                            failed_count += 1
                            container_healthy = False
                            reason = "OOMKilled" if oom_killed else f"exit code {exit_code}"
                            issues.append(f"{name}: exited ({reason})")

                    summaries.append(
                        {
                            "name": name,
                            "state": state,
                            "status": status_str,
                            "healthy": container_healthy,
                        }
                    )

                # Flag explicitly watched containers that are missing
                for missing_name in sorted(watch_set - seen_names):
                    failed_count += 1
                    issues.append(f"{missing_name}: container not found")
                    summaries.append(
                        {
                            "name": missing_name,
                            "state": "missing",
                            "status": "Not found",
                            "healthy": False,
                        }
                    )
        except Exception as exc:
            return WatcherResult(
                status="unknown",
                summary=f"Docker socket unavailable: {exc}",
                metrics={
                    "available": False,
                    "total": 0,
                    "running": 0,
                    "unhealthy": 0,
                    "restarting": 0,
                    "failed": 0,
                    "containers": [],
                },
            )

        metrics = {
            "available": True,
            "total": len(summaries),
            "running": running_count,
            "unhealthy": unhealthy_count,
            "restarting": restarting_count,
            "failed": failed_count,
            "containers": summaries[:50],
        }

        if issues:
            detail = "; ".join(issues[:6])
            return WatcherResult(
                status="critical",
                summary=f"{len(issues)} container issue(s): {detail}",
                metrics=metrics,
                alert_title="Docker Container Alert",
                alert_message=detail,
            )

        return WatcherResult(
            status="ok",
            summary=f"{running_count}/{len(summaries)} containers running & healthy",
            metrics=metrics,
        )
