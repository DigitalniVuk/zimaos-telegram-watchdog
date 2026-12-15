"""Async watchdog engine coordinating watcher loops, heartbeats, cooldowns, and alert history."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import time
import uuid
from typing import Any

from app.config import AppConfig, ConfigManager, atomic_write_json
from app.telegram_client import TelegramClient
from app.version import get_git_sha, get_version
from app.watchers.base import BaseWatcher, WatcherResult, utc_now_iso
from app.watchers.registry import RegisteredWatcher, WatcherRegistry
from app.watchers.system_freeze import read_boot_id, read_uptime_seconds

logger = logging.getLogger(__name__)

MAX_HISTORY = 200
HEARTBEAT_LOOP_INTERVAL = 2.0

_STATUS_EMOJI = {
    "ok": "🟢",
    "warning": "🟡",
    "critical": "🔴",
    "unknown": "⚪",
    "disabled": "⚫",
}


class WatchdogEngine:
    """Core async monitoring loop, alerting state machine, and history store."""

    def __init__(
        self,
        config_manager: ConfigManager | None = None,
        telegram_client: TelegramClient | None = None,
        registry: WatcherRegistry | None = None,
    ) -> None:
        self.config_manager = config_manager or ConfigManager()
        self.config: AppConfig = self.config_manager.load()
        self.registry = registry or WatcherRegistry()
        self.telegram = telegram_client or TelegramClient(
            self.config_manager, command_handler=self.handle_telegram_command
        )
        if self.telegram.command_handler is None:
            self.telegram.command_handler = self.handle_telegram_command

        self.results: dict[str, WatcherResult] = {}
        self.history: list[dict[str, Any]] = []
        self._active_alert_status: dict[str, str] = {}
        self._last_alert_time: dict[str, float] = {}
        self._max_stall_seconds: float = 0.0

        self._running: bool = False
        self._background_enabled: bool = True
        self._watcher_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._aux_tasks: set[asyncio.Task[Any]] = set()
        self._wake_event = asyncio.Event()

    @property
    def is_running(self) -> bool:
        return self._running

    def discover_watchers(self) -> dict[str, RegisteredWatcher]:
        return self.registry.discover(plugins_dir=self.config_manager.plugins_dir)

    def load_history(self) -> list[dict[str, Any]]:
        path = self.config_manager.history_path
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    self.history = raw[:MAX_HISTORY]
                    return self.history
            except (OSError, ValueError) as exc:
                logger.warning("Failed to load alert history %s: %s", path, exc)
        self.history = []
        return self.history

    def save_history(self) -> None:
        self.history = self.history[:MAX_HISTORY]
        try:
            self.config_manager.ensure_directories()
            atomic_write_json(self.config_manager.history_path, self.history)
        except OSError as exc:
            logger.warning("Failed to save alert history: %s", exc)

    def clear_history(self) -> int:
        count = len(self.history)
        self.history = []
        self.save_history()
        return count

    def is_watcher_enabled(self, watcher_id: str) -> bool:
        entry = self.registry.get_entry(watcher_id)
        default_val = entry.watcher.default_enabled if entry is not None else True
        saved = self.config.watchers.get(watcher_id)
        if isinstance(saved, dict) and "enabled" in saved:
            return bool(saved["enabled"])
        return default_val

    def get_watcher_config(self, watcher_id: str) -> dict[str, Any]:
        entry = self.registry.get_entry(watcher_id)
        if entry is None:
            return {}
        saved = self.config.watchers.get(watcher_id)
        return entry.watcher.merge_config(saved if isinstance(saved, dict) else None)

    def get_watcher_payload(self, watcher_id: str) -> dict[str, Any]:
        entry = self.registry.get_entry(watcher_id)
        if entry is None:
            raise KeyError(watcher_id)
        watcher = entry.watcher
        state = self.results.get(watcher_id)
        return {
            "id": watcher.id,
            "name": watcher.name,
            "description": watcher.description,
            "category": watcher.category,
            "icon": watcher.icon,
            "enabled": self.is_watcher_enabled(watcher_id),
            "config": self.get_watcher_config(watcher_id),
            "schema": watcher.schema_dicts(),
            "state": state.model_dump(mode="json") if state is not None else None,
            "source": entry.source,
        }

    def list_watchers_payload(self) -> list[dict[str, Any]]:
        return [self.get_watcher_payload(wid) for wid in self.registry.ids()]

    def get_status_payload(self) -> dict[str, Any]:
        watchers_payload = self.list_watchers_payload()
        summary = {"ok": 0, "warning": 0, "critical": 0, "disabled": 0, "unknown": 0}
        for item in watchers_payload:
            if not item["enabled"]:
                summary["disabled"] += 1
            else:
                st = (item["state"] or {}).get("status") or "unknown"
                if st in summary:
                    summary[st] += 1
                else:
                    summary["unknown"] += 1

        cfg = self.config_manager.config
        self.config = cfg
        return {
            "device_name": cfg.device_name,
            "version": get_version(),
            "git_sha": get_git_sha(),
            "uptime_seconds": read_uptime_seconds(),
            "boot_id": read_boot_id(),
            "telegram": {
                "configured": self.telegram.is_configured,
                "bot_username": self.telegram.bot_username,
                "chat_count": len(cfg.telegram.chat_ids),
                "enable_commands": cfg.telegram.enable_commands,
            },
            "summary": summary,
            "watchers": watchers_payload,
            "recent_alerts": self.history[:10],
        }

    def _build_context(
        self, watcher_id: str, *, now: float | None = None, consume_stall: bool = False
    ) -> dict[str, Any]:
        prev = self.results.get(watcher_id)
        stall_val = self._max_stall_seconds
        if consume_stall:
            self._max_stall_seconds = 0.0
        ctx: dict[str, Any] = {
            "config_dir": self.config_manager.config_dir,
            "state_dir": self.config_manager.state_dir,
            "heartbeat_path": self.config_manager.heartbeat_path,
            "previous_status": prev.status if prev is not None else None,
            "stall_lag_seconds": stall_val,
            "device_name": self.config.device_name,
        }
        if now is not None:
            ctx["now"] = now
        return ctx

    def _format_alert_html(
        self,
        *,
        severity: str,
        watcher_name: str,
        title: str,
        message: str,
    ) -> str:
        device = html.escape(self.config.device_name)
        wname = html.escape(watcher_name)
        etitle = html.escape(title)
        emessage = html.escape(message)
        ts = utc_now_iso()

        if severity == "critical":
            badge = "🔴 <b>CRITICAL</b>"
        elif severity == "warning":
            badge = "🟡 <b>WARNING</b>"
        elif severity == "recovery":
            badge = "🟢 <b>RECOVERED</b>"
        else:
            badge = "ℹ️ <b>INFO</b>"

        return (
            f"{badge} — <b>{device}</b>\n"
            f"<b>{etitle}</b>\n"
            f"Watcher: <code>{wname}</code>\n"
            f"{emessage}\n"
            f"<i>{ts}</i>"
        )

    async def _deliver_and_record(
        self,
        *,
        watcher_id: str,
        watcher_name: str,
        severity: str,
        status: str,
        title: str,
        message: str,
    ) -> dict[str, Any]:
        formatted = self._format_alert_html(
            severity=severity,
            watcher_name=watcher_name,
            title=title,
            message=message,
        )

        delivered = False
        delivery_error: str | None = None
        if self.telegram.is_configured:
            send_res = await self.telegram.send_message(formatted)
            delivered = bool(send_res.get("ok"))
            delivery_error = send_res.get("error")
        else:
            delivery_error = "Telegram not configured"

        record: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "timestamp": utc_now_iso(),
            "watcher_id": watcher_id,
            "watcher_name": watcher_name,
            "severity": severity,
            "status": status,
            "title": title,
            "message": message,
            "delivered": delivered,
            "delivery_error": delivery_error,
        }
        self.history.insert(0, record)
        self.history = self.history[:MAX_HISTORY]
        self.save_history()
        return record

    async def evaluate_and_notify(
        self,
        watcher_id: str,
        watcher_name: str,
        result: WatcherResult,
        *,
        now: float | None = None,
        force_notify: bool = False,
    ) -> dict[str, Any] | None:
        """Apply alert state transitions, cooldowns, and recovery notifications."""
        self.config = self.config_manager.config
        prev_active = self._active_alert_status.get(watcher_id)
        now_ts = now if now is not None else time.time()
        cooldown = self.config.global_settings.default_cooldown_seconds

        if result.status in ("warning", "critical"):
            should_send = False
            if force_notify:
                should_send = True
            elif prev_active is None:
                should_send = True
            elif prev_active == "warning" and result.status == "critical":
                should_send = True
            else:
                last_sent = self._last_alert_time.get(watcher_id, 0.0)
                if (now_ts - last_sent) >= cooldown:
                    should_send = True

            self._active_alert_status[watcher_id] = result.status

            if should_send:
                self._last_alert_time[watcher_id] = now_ts
                title = result.alert_title or f"{watcher_name}: {result.status.upper()}"
                message = result.alert_message or result.summary
                return await self._deliver_and_record(
                    watcher_id=watcher_id,
                    watcher_name=watcher_name,
                    severity=result.status,
                    status=result.status,
                    title=title,
                    message=message,
                )
            return None

        if result.status == "ok" and prev_active in ("warning", "critical"):
            self._active_alert_status.pop(watcher_id, None)
            self._last_alert_time.pop(watcher_id, None)
            if self.config.global_settings.notify_recovery:
                return await self._deliver_and_record(
                    watcher_id=watcher_id,
                    watcher_name=watcher_name,
                    severity="recovery",
                    status="ok",
                    title=f"Recovered: {watcher_name}",
                    message=result.summary,
                )
        return None

    async def run_watcher(
        self,
        watcher_id: str,
        *,
        notify: bool = True,
        force_notify: bool = False,
        now: float | None = None,
    ) -> WatcherResult:
        """Execute a single watcher check by ID and optionally evaluate alerts."""
        entry = self.registry.get_entry(watcher_id)
        if entry is None:
            raise KeyError(watcher_id)

        watcher: BaseWatcher = entry.watcher
        merged_cfg = self.get_watcher_config(watcher_id)
        context = self._build_context(
            watcher_id,
            now=now,
            consume_stall=(watcher_id == "system_freeze"),
        )

        try:
            result = await watcher.check(merged_cfg, context)
        except Exception as exc:
            logger.exception("Watcher '%s' raised an exception: %s", watcher_id, exc)
            result = WatcherResult(
                status="unknown",
                summary=f"Watcher error: {exc}",
                metrics={"error": str(exc)},
            )

        self.results[watcher_id] = result
        if notify:
            await self.evaluate_and_notify(
                watcher_id,
                watcher.name,
                result,
                now=now,
                force_notify=force_notify,
            )
        return result

    async def check_all_enabled(
        self, *, notify: bool = True, now: float | None = None
    ) -> dict[str, WatcherResult]:
        """Run all currently enabled watchers sequentially (lightweight for low-RAM hosts)."""
        outcomes: dict[str, WatcherResult] = {}
        for wid in self.registry.ids():
            if not self.is_watcher_enabled(wid):
                continue
            outcomes[wid] = await self.run_watcher(wid, notify=notify, now=now)
        return outcomes

    def reset_watcher_alert_state(self, watcher_id: str) -> None:
        self._active_alert_status.pop(watcher_id, None)
        self._last_alert_time.pop(watcher_id, None)

    def notify_config_changed(self) -> None:
        self.config = self.config_manager.config
        self._wake_event.set()

    def _spawn_aux(self, coro: Any, name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)

    async def start(self, *, start_background_tasks: bool = True) -> None:
        """Initialize watchers, run startup hooks, and launch background loops."""
        if self._running:
            return
        self._background_enabled = start_background_tasks
        self.config = self.config_manager.load()
        self.discover_watchers()
        self.load_history()

        # Run startup hooks (e.g. system_freeze unclean-reboot detection)
        for wid in self.registry.ids():
            if not self.is_watcher_enabled(wid):
                continue
            entry = self.registry.get_entry(wid)
            if entry is None:
                continue
            merged_cfg = self.get_watcher_config(wid)
            context = self._build_context(wid)
            try:
                startup_result = await entry.watcher.on_startup(merged_cfg, context)
            except Exception as exc:
                logger.exception("Watcher '%s' on_startup failed: %s", wid, exc)
                startup_result = None
            if startup_result is not None:
                self.results[wid] = startup_result
                await self.evaluate_and_notify(
                    wid, entry.watcher.name, startup_result, force_notify=True
                )

        self._running = True

        if start_background_tasks:
            self._heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(), name="watchdog-heartbeat-loop"
            )
            self._watcher_task = asyncio.create_task(
                self._watcher_loop(), name="watchdog-check-loop"
            )

            tg = self.config.telegram
            if tg.bot_token.strip():
                self._spawn_aux(
                    self._startup_telegram_tasks(), name="watchdog-telegram-init"
                )

    async def _startup_telegram_tasks(self) -> None:
        """Best-effort bot identity fetch, startup notification, and command polling."""
        try:
            await self.telegram.validate_token()
        except Exception as exc:
            logger.debug("Initial Telegram getMe failed: %s", exc)

        if self.config.global_settings.notify_startup and self.telegram.is_configured:
            device = html.escape(self.config.device_name)
            ver = html.escape(get_version())
            msg = (
                f"🛡️ <b>{device} — Watchdog Started</b>\n"
                f"Version: <code>v{ver}</code>\n"
                f"Active watchers: <code>{sum(1 for w in self.registry.ids() if self.is_watcher_enabled(w))}</code>"
            )
            try:
                await self.telegram.send_message(msg)
            except Exception as exc:
                logger.debug("Startup Telegram notification failed: %s", exc)

        if self._running and self.config.telegram.enable_commands:
            await self.telegram.start_polling()

    async def stop(self) -> None:
        """Gracefully stop background loops and execute watcher shutdown hooks."""
        self._running = False
        self._wake_event.set()

        await self.telegram.stop_polling()

        tasks: list[asyncio.Task[Any]] = []
        for task in (self._watcher_task, self._heartbeat_task, *list(self._aux_tasks)):
            if task is not None and not task.done():
                task.cancel()
                tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._watcher_task = None
        self._heartbeat_task = None
        self._aux_tasks.clear()

        for wid in self.registry.ids():
            if not self.is_watcher_enabled(wid):
                continue
            entry = self.registry.get_entry(wid)
            if entry is None:
                continue
            merged_cfg = self.get_watcher_config(wid)
            context = self._build_context(wid)
            try:
                await entry.watcher.on_shutdown(merged_cfg, context)
            except Exception as exc:
                logger.warning("Watcher '%s' on_shutdown failed: %s", wid, exc)

    async def _heartbeat_loop(self) -> None:
        """Measures event-loop scheduling drift to detect CPU/kernel stalls."""
        loop = asyncio.get_running_loop()
        while self._running:
            t0 = loop.time()
            try:
                await asyncio.sleep(HEARTBEAT_LOOP_INTERVAL)
            except asyncio.CancelledError:
                raise
            elapsed = loop.time() - t0
            drift = max(0.0, elapsed - HEARTBEAT_LOOP_INTERVAL)
            if drift > self._max_stall_seconds:
                self._max_stall_seconds = round(drift, 2)

    async def _watcher_loop(self) -> None:
        """Periodically runs all enabled watchers at the configured check interval."""
        while self._running:
            try:
                await self.check_all_enabled(notify=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Unhandled error in watcher loop: %s", exc)

            interval = max(5, int(self.config_manager.config.global_settings.check_interval_seconds))
            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=float(interval))
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise

    async def handle_telegram_command(self, cmd: str, chat_id: str) -> str:
        """Generate HTML responses for interactive Telegram bot commands."""
        device = html.escape(self.config.device_name)

        if cmd == "/start":
            return (
                f"🛡️ <b>ZimaOS Telegram Watchdog — {device}</b>\n"
                f"Your Chat ID: <code>{html.escape(chat_id)}</code> (authorized ✅)\n\n"
                "Available commands:\n"
                "/status — Overall health &amp; watcher summary\n"
                "/temps — Live temperature sensor readings\n"
                "/power — AC adapter &amp; battery status\n"
                "/watchers — All installed watchers &amp; states\n"
                "/help — Show this help message"
            )

        if cmd == "/help":
            return (
                f"📖 <b>Watchdog Commands ({device})</b>\n"
                "/status — Overall system health &amp; uptime\n"
                "/temps — Live CPU, NVMe &amp; ACPI temperatures\n"
                "/power — Live AC mains &amp; battery status\n"
                "/watchers — List all watchers and states\n"
                "/start — Show your Chat ID &amp; greeting"
            )

        if cmd == "/status":
            await self.check_all_enabled(notify=False)
            uptime_s = int(read_uptime_seconds())
            days, rem = divmod(uptime_s, 86400)
            hours, rem = divmod(rem, 3600)
            mins = rem // 60
            up_str = f"{days}d {hours}h {mins}m" if days else f"{hours}h {mins}m"

            lines = [
                f"🛡️ <b>{device} Status</b> (v{html.escape(get_version())})",
                f"Uptime: <code>{up_str}</code>",
                "",
            ]
            for item in self.list_watchers_payload():
                if not item["enabled"]:
                    continue
                st = (item["state"] or {}).get("status") or "unknown"
                summary = (item["state"] or {}).get("summary") or "Pending"
                emoji = _STATUS_EMOJI.get(st, "⚪")
                lines.append(
                    f"{emoji} <b>{html.escape(item['name'])}</b>: {html.escape(summary)}"
                )
            return "\n".join(lines)

        if cmd == "/temps":
            if self.registry.get("temperature") is None:
                return "⚠️ Temperature watcher is not available."
            res = await self.run_watcher("temperature", notify=False)
            emoji = _STATUS_EMOJI.get(res.status, "⚪")
            lines = [
                f"🌡️ <b>{device} Temperatures</b> {emoji}",
                html.escape(res.summary),
                "",
            ]
            for s in res.metrics.get("sensors") or []:
                lines.append(
                    f"• {html.escape(str(s.get('label')))}: <code>{s.get('temp_c')}°C</code>"
                )
            return "\n".join(lines)

        if cmd == "/power":
            if self.registry.get("ac_power") is None:
                return "⚠️ AC Power watcher is not available."
            res = await self.run_watcher("ac_power", notify=False)
            emoji = _STATUS_EMOJI.get(res.status, "⚪")
            m = res.metrics
            ac_str = (
                "Online ✅"
                if m.get("ac_online") is True
                else "OFFLINE 🔴"
                if m.get("ac_online") is False
                else "Unknown"
            )
            lines = [
                f"⚡ <b>{device} Power Status</b> {emoji}",
                f"AC Mains: <b>{ac_str}</b>",
            ]
            if m.get("battery_present"):
                cap = m.get("battery_capacity")
                bst = html.escape(str(m.get("battery_status") or "Unknown"))
                cap_str = f"{cap}%" if cap is not None else "n/a"
                lines.append(f"Battery: <code>{cap_str}</code> ({bst})")
            lines.append(html.escape(res.summary))
            return "\n".join(lines)

        if cmd == "/watchers":
            lines = [f"🧩 <b>{device} Watchers</b>", ""]
            for item in self.list_watchers_payload():
                enabled = item["enabled"]
                st = (item["state"] or {}).get("status") if enabled else "disabled"
                emoji = _STATUS_EMOJI.get(st or "unknown", "⚪")
                src = "plugin" if item["source"] == "plugin" else "built-in"
                summary = (
                    (item["state"] or {}).get("summary") or "Not checked yet"
                    if enabled
                    else "Disabled"
                )
                lines.append(
                    f"{emoji} <b>{html.escape(item['name'])}</b> "
                    f"(<code>{html.escape(item['id'])}</code>, {src})\n"
                    f"   {html.escape(summary)}"
                )
            return "\n".join(lines)

        return "Unknown command. Send /help for available commands."
