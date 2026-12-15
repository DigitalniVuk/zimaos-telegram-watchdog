# ZimaOS Telegram Watchdog

Lightweight, modular hardware, power, thermal, and freeze watchdog for **ZimaOS** with instant **Telegram** alerts, interactive bot commands, drop-in Python watcher plugins, and a zero-CDN Web UI.

Built to run comfortably on low-power, low-RAM home servers (such as 4 GB Celeron laptops) by reading `/sys`, `/proc`, and `/var/run/docker.sock` directly without heavy monitoring agents.

---

## Features

- **AC Power & Battery Watchdog (`ac_power`)** — Detects AC power loss (`critical`), low battery while discharging (`warning`), and AC power recovery (`ok`) directly from `/sys/class/power_supply`.
- **Temperature Watchdog (`temperature`)** — Monitors `hwmon` (`coretemp`, `nvme`, `acpitz`) and `thermal_zone` sensors with configurable warning/critical thresholds and hysteresis to prevent alert flapping.
- **System Freeze & Unclean Reboot Watchdog (`system_freeze`)** — Detects unclean reboots / power cuts via persistent heartbeat & `boot_id`, event-loop stall lag, hung `D`-state (uninterruptible sleep) processes, high load average per CPU core, and optional external dead-man's-switch heartbeat URLs (e.g., Healthchecks.io).
- **System Resources Watchdog (`resources`)** — Tracks host RAM %, disk usage %, and new kernel OOM kills (`/proc/vmstat`).
- **Docker Container Health Watchdog (`docker_health`, optional)** — Queries the read-only Docker socket to catch `unhealthy`, `restarting`, OOM-killed, or non-zero-exited containers.
- **Modular Plugin System** — Drop custom `.py` watcher modules into `/DATA/AppData/telegram-watchdog/config/plugins/` and they automatically appear in the Web UI with generated configuration controls.
- **Zero-CDN Web UI (`:8765`)** — Works 100% offline on your LAN with live status cards, dynamic watcher settings, one-click Telegram Chat ID detection, test alert button, and alert history.
- **Interactive Telegram Bot Commands** — Query live host telemetry directly from Telegram.
- **Zero-Idle-RAM Auto-Updates** — Lightweight systemd timer checks GHCR every 10 minutes, updates only when a new image digest is published, and prunes old images.

---

## Installation on ZimaOS

### Option 1: One-Command Install (Recommended)

Installs the native ZimaOS app via `casaos-cli`, creates `/DATA/AppData/telegram-watchdog/config`, and enables the 10-minute systemd auto-update timer:

```bash
curl -fsSL https://raw.githubusercontent.com/DigitalniVuk/zimaos-telegram-watchdog/main/scripts/install-zimaos.sh | sudo bash
```

### Option 2: ZimaOS Web UI / `casaos-cli` Manual Install

Using `casaos-cli`:

```bash
sudo mkdir -p /DATA/AppData/telegram-watchdog/config/plugins
curl -fsSL https://raw.githubusercontent.com/DigitalniVuk/zimaos-telegram-watchdog/main/docker-compose.yml -o /tmp/telegram-watchdog.yml
sudo casaos-cli app-management install -f /tmp/telegram-watchdog.yml
```

Or in the ZimaOS Web UI: open **App Store -> Install a customized app -> Import** and paste the contents of [`docker-compose.yml`](docker-compose.yml).

### Option 3: Standard Docker Compose (Any Linux Host)

```bash
git clone https://github.com/DigitalniVuk/zimaos-telegram-watchdog.git
cd zimaos-telegram-watchdog
docker compose up -d
```

---

## Web UI Setup

1. Open `http://<zimaos-ip>:8765/` in your browser.
2. Go to **Telegram & Settings**:
   - Create a bot via [@BotFather](https://t.me/BotFather) on Telegram and copy the Bot Token.
   - Paste the token into **Bot Token** and click **Verify Token** to confirm your `@bot_username`.
   - Open your new bot in Telegram and send `/start`.
   - Back in the Web UI, click **Detect Chat ID** and click your chat to add its numeric ID automatically.
   - Click **Save Settings**, then **Send Test Alert** to verify delivery.
3. Go to **Dashboard & Watchers** to toggle individual watchers on/off, adjust thresholds (temperatures, battery %, load limits, cooldowns, dead-man URL), or trigger immediate on-demand checks.

All configuration, alert history, and heartbeat state are persisted under `/DATA/AppData/telegram-watchdog/config`.

---

## Telegram Bot Commands

When **Enable Interactive Commands** is turned on in the Web UI, authorized `chat_ids` can query the server directly from Telegram:

| Command | Description |
| :--- | :--- |
| `/start` | Displays your numeric Telegram Chat ID (handy during initial setup) |
| `/help` | Lists available bot commands |
| `/status` | Overall server health, uptime, and watcher summary |
| `/temps` | Current CPU, NVMe, and thermal zone temperatures |
| `/power` | AC power adapter status and battery charge/discharge state |
| `/watchers` | Status summary of every enabled watcher |

Unauthorized chats are ignored for telemetry commands.

---

## CI/CD & Auto-Update Workflow

### GitHub Actions (`.github/workflows/ci-and-publish.yml`)

- Every push to `main` and pull request runs `pytest -v`, shell syntax checks (`bash -n`), and Compose parity checks on Python 3.12.
- On pushes to `main` (or manual `workflow_dispatch`), after tests pass, GitHub Actions builds and publishes a multi-arch (`linux/amd64`, `linux/arm64`) image to:
  - `ghcr.io/digitalnivuk/zimaos-telegram-watchdog:latest`
  - `ghcr.io/digitalnivuk/zimaos-telegram-watchdog:sha-<short>`

### ZimaOS Auto-Updater (`scripts/zimaos-auto-update.sh`)

Instead of running a memory-hungry updater container 24/7, `install-zimaos.sh` installs:

- `/etc/local/telegram-watchdog-updater.sh`
- `/etc/systemd/system/telegram-watchdog-updater.service`
- `/etc/systemd/system/telegram-watchdog-updater.timer`

Every 10 minutes (`OnUnitActiveSec=10min`, low CPU & idle I/O priority):

1. Runs `docker pull --quiet ghcr.io/digitalnivuk/zimaos-telegram-watchdog:latest`.
2. Compares the running container's Image ID against the pulled image's ID (and checks for upstream `docker-compose.yml` changes).
3. If unchanged, exits immediately with **zero container restarts**.
4. If updated, applies the update via `casaos-cli app-management update app telegram-watchdog --force` (falling back to `casaos-cli app-management apply` / `docker compose` if needed), checks `/api/health`, and runs `docker image prune -f` so old layers never fill up the NVMe drive.

Useful commands on ZimaOS:

```bash
# Check auto-update timer schedule
systemctl status telegram-watchdog-updater.timer

# View recent auto-update logs
journalctl -u telegram-watchdog-updater.service -n 50 --no-pager

# Trigger an immediate update check manually
sudo systemctl start telegram-watchdog-updater.service
```

---

## Writing a Drop-In Custom Watcher Plugin

Drop any `.py` file containing a `BaseWatcher` subclass into `/DATA/AppData/telegram-watchdog/config/plugins/` and restart the container (files prefixed with `_` are ignored). The registry automatically discovers it, isolates any import errors, and renders its `config_schema` fields in the Web UI.

Example `/DATA/AppData/telegram-watchdog/config/plugins/http_endpoint.py`:

```python
from __future__ import annotations

import httpx

from app.watchers.base import BaseWatcher, ConfigField, WatcherResult


class HttpEndpointWatcher(BaseWatcher):
    id = "http_endpoint"
    name = "Local Service HTTP Check"
    description = "Alerts if a local HTTP endpoint stops responding with 2xx."
    category = "network"
    icon = "globe"
    default_enabled = True
    config_schema = [
        ConfigField(
            key="url",
            label="Target URL",
            type="string",
            default="http://127.0.0.1:80/",
            description="HTTP/HTTPS URL to probe on each check interval.",
        ),
        ConfigField(
            key="timeout_seconds",
            label="Timeout",
            type="number",
            default=5,
            min=1,
            max=30,
            step=1,
            unit="s",
            description="Request timeout in seconds.",
        ),
    ]

    async def check(self, config: dict, context: dict) -> WatcherResult:
        url = str(config.get("url", "http://127.0.0.1:80/")).strip()
        timeout = float(config.get("timeout_seconds", 5))

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(url)
            if 200 <= resp.status_code < 300:
                return WatcherResult(
                    status="ok",
                    summary=f"{url} responded HTTP {resp.status_code}",
                    metrics={"status_code": resp.status_code, "url": url},
                )
            return WatcherResult(
                status="critical",
                summary=f"{url} returned HTTP {resp.status_code}",
                metrics={"status_code": resp.status_code, "url": url},
                alert_title="HTTP Endpoint Error",
                alert_message=f"Endpoint {url} returned status {resp.status_code}.",
            )
        except Exception as exc:
            return WatcherResult(
                status="critical",
                summary=f"{url} unreachable: {exc}",
                metrics={"url": url, "error": str(exc)},
                alert_title="HTTP Endpoint Down",
                alert_message=f"Failed to reach {url}: {exc}",
            )
```

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TZ` | `Europe/Belgrade` | Container timezone for logs and timestamps |
| `CONFIG_DIR` | `/config` | Persistent directory for `config.json`, `state/`, and `plugins/` |
| `HOST_SYS` | `/host/sys` | Read-only host `/sys` mount point |
| `HOST_PROC` | `/host/proc` | Read-only host `/proc` mount point |
| `HOST_HOSTNAME_FILE` | `/host/hostname` | Read-only host `/etc/hostname` mount point |
| `APP_VERSION` | `0.1.0` | Application version injected at Docker build time |
| `GIT_SHA` | `dev` | Git commit short SHA injected at Docker build time |

---

## Local Development

```bash
python3 -m venv /tmp/venv-tw
source /tmp/venv-tw/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

# Run tests
pytest -v

# Run locally with a scratch config directory
CONFIG_DIR=/tmp/tw-config HOST_SYS=/sys HOST_PROC=/proc uvicorn app.main:app --reload --port 8765
```
