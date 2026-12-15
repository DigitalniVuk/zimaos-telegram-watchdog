#!/usr/bin/env bash
set -euo pipefail

# ZimaOS installer for Telegram Watchdog + systemd auto-update timer.
# Supports running either from a cloned repo or directly via:
#   curl -fsSL https://raw.githubusercontent.com/DigitalniVuk/zimaos-telegram-watchdog/main/scripts/install-zimaos.sh | sudo bash

APP_NAME="telegram-watchdog"
IMAGE="ghcr.io/digitalnivuk/zimaos-telegram-watchdog:latest"
RAW_BASE="${RAW_BASE:-https://raw.githubusercontent.com/DigitalniVuk/zimaos-telegram-watchdog/main}"
DATA_DIR="/DATA/AppData/telegram-watchdog"
CONFIG_DIR="${DATA_DIR}/config"
UPDATER_BIN="/etc/local/telegram-watchdog-updater.sh"
SYSTEMD_DIR="/etc/systemd/system"

if [[ "${EUID}" -ne 0 ]]; then
    echo "ERROR: Please run this installer as root (e.g. sudo bash scripts/install-zimaos.sh)." >&2
    exit 1
fi

log() {
    printf '[install-zimaos] %s\n' "$*"
}

# Detect local repository root if executed from a file on disk
SCRIPT_DIR=""
REPO_ROOT=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [[ -f "${SCRIPT_DIR}/../docker-compose.yml" ]]; then
        REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
    fi
fi

TMP_DIR="$(mktemp -d /tmp/telegram-watchdog-install.XXXXXX)"
cleanup() {
    rm -rf "${TMP_DIR}"
}
trap cleanup EXIT

fetch_file() {
    local rel_path="$1"
    local dest="$2"
    if [[ -n "${REPO_ROOT}" && -f "${REPO_ROOT}/${rel_path}" ]]; then
        cp "${REPO_ROOT}/${rel_path}" "${dest}"
    else
        curl -fsSL "${RAW_BASE}/${rel_path}" -o "${dest}"
    fi
}

log "Preparing persistent directories under ${DATA_DIR}..."
mkdir -p "${CONFIG_DIR}/plugins" "${CONFIG_DIR}/state" /etc/local

COMPOSE_FILE="${TMP_DIR}/docker-compose.yml"
log "Fetching docker-compose.yml..."
fetch_file "docker-compose.yml" "${COMPOSE_FILE}"
cp "${COMPOSE_FILE}" "${DATA_DIR}/.docker-compose.last.yml"

log "Pulling container image ${IMAGE}..."
docker pull "${IMAGE}"

if command -v casaos-cli >/dev/null 2>&1; then
    if docker inspect "${APP_NAME}" >/dev/null 2>&1; then
        log "Existing '${APP_NAME}' app detected; updating via casaos-cli..."
        casaos-cli app-management apply "${APP_NAME}" -f "${COMPOSE_FILE}" \
            || casaos-cli app-management update app "${APP_NAME}" --force
    else
        log "Installing '${APP_NAME}' via casaos-cli..."
        casaos-cli app-management install -f "${COMPOSE_FILE}"
    fi
else
    log "casaos-cli not found; deploying via docker compose..."
    cp "${COMPOSE_FILE}" "${DATA_DIR}/docker-compose.yml"
    docker compose -p "${APP_NAME}" -f "${DATA_DIR}/docker-compose.yml" up -d
fi

log "Installing auto-updater script to ${UPDATER_BIN}..."
fetch_file "scripts/zimaos-auto-update.sh" "${UPDATER_BIN}"
chmod 0755 "${UPDATER_BIN}"

if command -v systemctl >/dev/null 2>&1 && [[ -d "${SYSTEMD_DIR}" ]]; then
    log "Installing and enabling systemd auto-update timer..."
    fetch_file "scripts/telegram-watchdog-updater.service" "${SYSTEMD_DIR}/telegram-watchdog-updater.service"
    fetch_file "scripts/telegram-watchdog-updater.timer" "${SYSTEMD_DIR}/telegram-watchdog-updater.timer"
    chmod 0644 \
        "${SYSTEMD_DIR}/telegram-watchdog-updater.service" \
        "${SYSTEMD_DIR}/telegram-watchdog-updater.timer"

    systemctl daemon-reload
    systemctl enable --now telegram-watchdog-updater.timer
    log "Timer enabled: checks GHCR every 10 minutes with zero idle RAM."
else
    log "WARN: systemd not available; skipped timer installation."
fi

HOST_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") {print $(i+1); exit}}')"
HOST_IP="${HOST_IP:-localhost}"

cat <<EOF

====================================================================
ZimaOS Telegram Watchdog installed successfully!

  Web UI:        http://${HOST_IP}:8765/
  Config dir:    ${CONFIG_DIR}
  Plugins dir:   ${CONFIG_DIR}/plugins
  Auto-updater:  ${UPDATER_BIN}
  Timer status:  systemctl status telegram-watchdog-updater.timer
  Update logs:   journalctl -u telegram-watchdog-updater.service -n 50
====================================================================
EOF
