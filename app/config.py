"""Configuration management, host path resolution, and atomic JSON persistence."""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)


def get_config_dir() -> Path:
    """Resolve the persistent configuration directory from CONFIG_DIR env var."""
    return Path(os.environ.get("CONFIG_DIR", "").strip() or "/config")


def get_host_sys() -> Path:
    """Resolve host sysfs root (HOST_SYS -> /host/sys -> /sys)."""
    env = os.environ.get("HOST_SYS", "").strip()
    if env:
        p = Path(env)
        if p.exists() or env != "/host/sys":
            return p
    host_sys = Path("/host/sys")
    return host_sys if host_sys.exists() else Path("/sys")


def get_host_proc() -> Path:
    """Resolve host procfs root (HOST_PROC -> /host/proc -> /proc)."""
    env = os.environ.get("HOST_PROC", "").strip()
    if env:
        p = Path(env)
        if p.exists() or env != "/host/proc":
            return p
    host_proc = Path("/host/proc")
    return host_proc if host_proc.exists() else Path("/proc")


def default_device_name() -> str:
    """Determine a friendly default device name from host hostname files or socket."""
    candidates: list[Path] = []
    env_file = os.environ.get("HOST_HOSTNAME_FILE", "").strip()
    if env_file:
        candidates.append(Path(env_file))
    candidates.extend([Path("/host/hostname"), Path("/etc/hostname")])

    for path in candidates:
        try:
            if path.is_file():
                name = path.read_text(encoding="utf-8").strip()
                if name:
                    return name
        except OSError:
            continue

    try:
        name = socket.gethostname().strip()
        if name:
            return name
    except OSError:
        pass
    return "zimaos"


def normalize_chat_ids(raw: Any) -> list[str]:
    """Normalize chat IDs from a list or comma/whitespace-separated string."""
    if raw is None:
        return []
    items: list[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[\s,;]+", raw.strip())
        items = [p.strip() for p in parts if p.strip()]
    elif isinstance(raw, (list, tuple, set)):
        for entry in raw:
            if entry is None:
                continue
            text = str(entry).strip()
            if not text:
                continue
            for part in re.split(r"[\s,;]+", text):
                if part.strip():
                    items.append(part.strip())
    else:
        text = str(raw).strip()
        if text:
            items = [text]

    seen: set[str] = set()
    result: list[str] = []
    for cid in items:
        if cid not in seen:
            seen.add(cid)
            result.append(cid)
    return result


def mask_token(token: str) -> str:
    """Return a safely masked representation of a Telegram bot token."""
    cleaned = (token or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 10:
        if len(cleaned) <= 4:
            return "*" * len(cleaned)
        return f"{cleaned[:2]}...{cleaned[-2:]}"
    return f"{cleaned[:6]}...{cleaned[-4:]}"


def is_masked_token(candidate: str | None, actual: str) -> bool:
    """Return True if candidate matches the masked form of the stored token."""
    if not candidate or not actual:
        return False
    return candidate.strip() == mask_token(actual)


def atomic_write_json(path: Path, data: Any, mode: int | None = None) -> None:
    """Atomically write JSON data via a sibling temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


class TelegramConfig(BaseModel):
    bot_token: str = ""
    chat_ids: list[str] = Field(default_factory=list)
    enable_commands: bool = True
    parse_mode: str = "HTML"

    @field_validator("bot_token", mode="before")
    @classmethod
    def _clean_token(cls, value: Any) -> str:
        return "" if value is None else str(value).strip()

    @field_validator("chat_ids", mode="before")
    @classmethod
    def _clean_chat_ids(cls, value: Any) -> list[str]:
        return normalize_chat_ids(value)

    @field_validator("parse_mode", mode="before")
    @classmethod
    def _clean_parse_mode(cls, value: Any) -> str:
        val = ("" if value is None else str(value).strip()) or "HTML"
        return val if val in {"HTML", "Markdown", "MarkdownV2"} else "HTML"


class GlobalSettings(BaseModel):
    check_interval_seconds: int = Field(default=15, ge=5, le=3600)
    default_cooldown_seconds: int = Field(default=300, ge=0, le=86400)
    notify_recovery: bool = True
    notify_startup: bool = True


class AppConfig(BaseModel):
    device_name: str = Field(default_factory=default_device_name)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    global_settings: GlobalSettings = Field(default_factory=GlobalSettings)
    watchers: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @field_validator("device_name", mode="before")
    @classmethod
    def _clean_device_name(cls, value: Any) -> str:
        text = "" if value is None else str(value).strip()
        return text or default_device_name()


class ConfigManager:
    """Loads, validates, masks, and atomically persists Watchdog configuration."""

    def __init__(self, config_dir: Path | str | None = None) -> None:
        self._explicit_dir: Path | None = (
            Path(config_dir) if config_dir is not None else None
        )
        self._config: AppConfig | None = None

    @property
    def config_dir(self) -> Path:
        return self._explicit_dir if self._explicit_dir is not None else get_config_dir()

    @property
    def config_path(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def state_dir(self) -> Path:
        return self.config_dir / "state"

    @property
    def heartbeat_path(self) -> Path:
        return self.state_dir / "heartbeat.json"

    @property
    def history_path(self) -> Path:
        return self.state_dir / "history.json"

    @property
    def plugins_dir(self) -> Path:
        return self.config_dir / "plugins"

    def ensure_directories(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> AppConfig:
        """Load config from disk or initialize defaults if missing/corrupt."""
        self.ensure_directories()
        if self.config_path.is_file():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                self._config = AppConfig.model_validate(raw)
                return self._config
            except Exception as exc:
                logger.warning("Failed to load %s (%s); using defaults.", self.config_path, exc)
        self._config = AppConfig()
        return self._config

    @property
    def config(self) -> AppConfig:
        if self._config is None:
            return self.load()
        return self._config

    def save(self, config: AppConfig | None = None) -> AppConfig:
        """Persist configuration atomically to config.json."""
        if config is not None:
            self._config = config
        cfg = self.config
        self.ensure_directories()
        atomic_write_json(self.config_path, cfg.model_dump(mode="json"), mode=0o600)
        return cfg

    def get_masked_dict(self) -> dict[str, Any]:
        """Return config dictionary safe for Web UI / REST API exposure."""
        cfg = self.config
        data = cfg.model_dump(mode="json")
        token = cfg.telegram.bot_token.strip()
        data["telegram"]["bot_token"] = mask_token(token)
        data["telegram"]["has_token"] = bool(token)
        return data

    def resolve_token(self, provided_token: str | None = None) -> str:
        """Resolve an API-supplied token, falling back to stored token if omitted or masked."""
        existing = self.config.telegram.bot_token.strip()
        if provided_token is None:
            return existing
        candidate = provided_token.strip()
        if not candidate or is_masked_token(candidate, existing):
            return existing
        return candidate

    def update(
        self,
        *,
        device_name: str | None = None,
        telegram: dict[str, Any] | None = None,
        global_settings: dict[str, Any] | None = None,
        watchers: dict[str, dict[str, Any]] | None = None,
        clear_token: bool = False,
    ) -> AppConfig:
        """Apply partial updates while carefully preserving or clearing bot_token."""
        cfg = self.config.model_copy(deep=True)

        if device_name is not None:
            cleaned_name = str(device_name).strip()
            if cleaned_name:
                cfg.device_name = cleaned_name

        should_clear_token = bool(clear_token)
        if telegram is not None:
            if telegram.get("clear_token"):
                should_clear_token = True

            if should_clear_token:
                cfg.telegram.bot_token = ""
            elif "bot_token" in telegram and telegram["bot_token"] is not None:
                raw_tok = str(telegram["bot_token"]).strip()
                if raw_tok and not is_masked_token(raw_tok, cfg.telegram.bot_token):
                    cfg.telegram.bot_token = raw_tok

            if "chat_ids" in telegram and telegram["chat_ids"] is not None:
                cfg.telegram.chat_ids = normalize_chat_ids(telegram["chat_ids"])

            if "enable_commands" in telegram and telegram["enable_commands"] is not None:
                cfg.telegram.enable_commands = bool(telegram["enable_commands"])

            if "parse_mode" in telegram and telegram["parse_mode"] is not None:
                pm = str(telegram["parse_mode"]).strip()
                if pm in {"HTML", "Markdown", "MarkdownV2"}:
                    cfg.telegram.parse_mode = pm
        elif should_clear_token:
            cfg.telegram.bot_token = ""

        if global_settings is not None:
            merged_gs = cfg.global_settings.model_dump()
            for key in (
                "check_interval_seconds",
                "default_cooldown_seconds",
                "notify_recovery",
                "notify_startup",
            ):
                if key in global_settings and global_settings[key] is not None:
                    merged_gs[key] = global_settings[key]
            cfg.global_settings = GlobalSettings.model_validate(merged_gs)

        if watchers is not None:
            cfg.watchers.update(watchers)

        return self.save(cfg)

    def update_watcher(
        self, watcher_id: str, enabled: bool | None = None, settings: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Update and persist a single watcher's configuration block."""
        cfg = self.config.model_copy(deep=True)
        existing = dict(cfg.watchers.get(watcher_id, {}))
        if settings is not None:
            for k, v in settings.items():
                if k != "enabled":
                    existing[k] = v
        if enabled is not None:
            existing["enabled"] = bool(enabled)
        cfg.watchers[watcher_id] = existing
        self.save(cfg)
        return existing
