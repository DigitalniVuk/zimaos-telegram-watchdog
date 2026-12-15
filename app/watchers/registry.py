"""Auto-discovery registry for built-in watchers and user drop-in .py plugins."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import inspect
import logging
import pkgutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.watchers.base import BaseWatcher

logger = logging.getLogger(__name__)

BUILTIN_ORDER = [
    "ac_power",
    "temperature",
    "system_freeze",
    "resources",
    "docker_health",
]
_SKIP_MODULES = {"base", "registry", "__init__"}


@dataclass
class RegisteredWatcher:
    watcher: BaseWatcher
    source: Literal["builtin", "plugin"]


def _extract_watcher_classes(module: object) -> list[type[BaseWatcher]]:
    found: list[type[BaseWatcher]] = []
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if (
            issubclass(obj, BaseWatcher)
            and obj is not BaseWatcher
            and not inspect.isabstract(obj)
            and getattr(obj, "id", "").strip()
            and obj.__module__ == getattr(module, "__name__", None)
        ):
            found.append(obj)
    return found


class WatcherRegistry:
    """Discovers built-in watchers and safely loads drop-in plugin modules."""

    def __init__(self) -> None:
        self._entries: dict[str, RegisteredWatcher] = {}
        self.plugin_errors: dict[str, str] = {}

    def discover(self, plugins_dir: Path | None = None) -> dict[str, RegisteredWatcher]:
        """Discover all built-in watchers and optional drop-in plugins."""
        discovered: dict[str, RegisteredWatcher] = {}
        self.plugin_errors = {}

        # 1. Discover built-in watchers inside app/watchers/
        import app.watchers as watchers_pkg

        pkg_paths = list(getattr(watchers_pkg, "__path__", []))
        builtin_items: dict[str, RegisteredWatcher] = {}

        for mod_info in pkgutil.iter_modules(pkg_paths):
            if mod_info.name.startswith("_") or mod_info.name in _SKIP_MODULES:
                continue
            mod_name = f"app.watchers.{mod_info.name}"
            try:
                module = importlib.import_module(mod_name)
                for cls in _extract_watcher_classes(module):
                    instance = cls()
                    builtin_items[instance.id] = RegisteredWatcher(
                        watcher=instance, source="builtin"
                    )
            except Exception as exc:
                logger.exception("Failed to load built-in watcher module %s: %s", mod_name, exc)

        # Deterministic ordering for built-ins
        for wid in BUILTIN_ORDER:
            if wid in builtin_items:
                discovered[wid] = builtin_items.pop(wid)
        for wid in sorted(builtin_items):
            discovered[wid] = builtin_items[wid]

        # 2. Discover user drop-in .py plugins in CONFIG_DIR/plugins/
        if plugins_dir is not None and plugins_dir.is_dir():
            for py_file in sorted(plugins_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                try:
                    file_hash = hashlib.sha256(str(py_file.resolve()).encode("utf-8")).hexdigest()[:10]
                    mod_name = f"watchdog_plugin_{py_file.stem}_{file_hash}"
                    spec = importlib.util.spec_from_file_location(mod_name, py_file)
                    if spec is None or spec.loader is None:
                        raise ImportError(f"Unable to build import spec for {py_file}")
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[mod_name] = module
                    spec.loader.exec_module(module)
                    classes = _extract_watcher_classes(module)
                    if not classes:
                        logger.warning("Plugin %s defines no BaseWatcher subclasses.", py_file.name)
                    for cls in classes:
                        instance = cls()
                        discovered[instance.id] = RegisteredWatcher(
                            watcher=instance, source="plugin"
                        )
                        logger.info("Loaded plugin watcher '%s' from %s", instance.id, py_file)
                except Exception as exc:
                    self.plugin_errors[py_file.name] = str(exc)
                    logger.error("Failed to load watcher plugin %s: %s", py_file, exc)

        self._entries = discovered
        return dict(self._entries)

    def get_entry(self, watcher_id: str) -> RegisteredWatcher | None:
        return self._entries.get(watcher_id)

    def get(self, watcher_id: str) -> BaseWatcher | None:
        entry = self._entries.get(watcher_id)
        return entry.watcher if entry is not None else None

    def entries(self) -> list[RegisteredWatcher]:
        return list(self._entries.values())

    def watchers(self) -> list[BaseWatcher]:
        return [e.watcher for e in self._entries.values()]

    def ids(self) -> list[str]:
        return list(self._entries.keys())


def discover_watchers(plugins_dir: Path | None = None) -> dict[str, RegisteredWatcher]:
    """Convenience function returning a freshly discovered watcher mapping."""
    registry = WatcherRegistry()
    return registry.discover(plugins_dir=plugins_dir)
