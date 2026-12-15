"""Base abstractions and schemas for modular watchdog checks."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

StatusType = Literal["ok", "warning", "critical", "unknown"]
FieldType = Literal["number", "boolean", "string", "select"]


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class ConfigField(BaseModel):
    """Declarative configuration schema field rendered automatically in the Web UI."""

    key: str
    label: str
    type: FieldType
    default: Any = None
    min: float | int | None = None
    max: float | int | None = None
    step: float | int | None = None
    unit: str | None = None
    description: str = ""
    options: list[dict[str, str] | str] | None = None


class WatcherResult(BaseModel):
    """Structured output returned by every watcher check."""

    status: StatusType
    summary: str
    metrics: dict[str, Any] = Field(default_factory=dict)
    alert_title: str | None = None
    alert_message: str | None = None
    checked_at: str = Field(default_factory=utc_now_iso)


def _coerce_field_value(field: ConfigField, raw: Any) -> Any:
    """Safely coerce an incoming config value to match a ConfigField's declared type."""
    if raw is None:
        return field.default
    if field.type == "boolean":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        text = str(raw).strip().lower()
        if text in {"true", "1", "yes", "on"}:
            return True
        if text in {"false", "0", "no", "off", ""}:
            return False
        return bool(field.default)
    if field.type == "number":
        try:
            if isinstance(field.default, int) and not isinstance(field.default, bool):
                if isinstance(raw, (int, float)) and float(raw).is_integer():
                    return int(raw)
                val = float(raw)
                return int(val) if val.is_integer() else val
            return float(raw)
        except (TypeError, ValueError):
            return field.default
    if field.type in ("string", "select"):
        return str(raw)
    return raw


class BaseWatcher(ABC):
    """Abstract base class for built-in and drop-in custom watchers."""

    id: str = ""
    name: str = ""
    description: str = ""
    category: str = "system"
    icon: str = "activity"
    default_enabled: bool = True
    config_schema: list[ConfigField] = []

    @classmethod
    def default_config(cls) -> dict[str, Any]:
        """Return default key-value settings defined by config_schema."""
        return {field.key: field.default for field in cls.config_schema}

    @classmethod
    def merge_config(cls, saved: dict[str, Any] | None = None) -> dict[str, Any]:
        """Merge saved settings over schema defaults with safe type coercion."""
        merged = cls.default_config()
        if not saved:
            return merged
        schema_by_key = {f.key: f for f in cls.config_schema}
        for key, value in saved.items():
            if key == "enabled":
                continue
            if key in schema_by_key:
                merged[key] = _coerce_field_value(schema_by_key[key], value)
            else:
                merged[key] = value
        return merged

    @classmethod
    def schema_dicts(cls) -> list[dict[str, Any]]:
        """Serialize config_schema to JSON-friendly dicts for the Web UI."""
        return [field.model_dump(mode="json") for field in cls.config_schema]

    @abstractmethod
    async def check(self, config: dict[str, Any], context: dict[str, Any]) -> WatcherResult:
        """Execute the watcher check and return a WatcherResult."""

    async def on_startup(
        self, config: dict[str, Any], context: dict[str, Any]
    ) -> WatcherResult | None:
        """Optional hook called once when the engine starts."""
        return None

    async def on_shutdown(
        self, config: dict[str, Any], context: dict[str, Any]
    ) -> None:
        """Optional hook called when the engine stops gracefully."""
        return None
