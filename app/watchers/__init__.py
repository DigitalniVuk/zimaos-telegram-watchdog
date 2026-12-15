"""Modular watchers package for ZimaOS Telegram Watchdog."""

from app.watchers.base import BaseWatcher, ConfigField, WatcherResult
from app.watchers.registry import RegisteredWatcher, WatcherRegistry, discover_watchers

__all__ = [
    "BaseWatcher",
    "ConfigField",
    "WatcherResult",
    "RegisteredWatcher",
    "WatcherRegistry",
    "discover_watchers",
]
