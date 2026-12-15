"""Unit tests for WatchdogEngine alert state machine, cooldowns, recovery, and history."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.config import ConfigManager
from app.engine import MAX_HISTORY, WatchdogEngine
from app.telegram_client import TelegramClient
from app.watchers.base import WatcherResult


class _FakeTelegram(TelegramClient):
    """In-memory TelegramClient capturing outgoing alerts without network I/O."""

    def __init__(self, config_manager: ConfigManager) -> None:
        super().__init__(config_manager)
        self.sent_messages: list[dict[str, Any]] = []

    async def send_message(
        self,
        text: str,
        chat_ids: list[str] | str | None = None,
        token: str | None = None,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        resolved = (
            [chat_ids]
            if isinstance(chat_ids, str)
            else list(chat_ids)
            if chat_ids is not None
            else list(self.config_manager.config.telegram.chat_ids)
        )
        self.sent_messages.append({"text": text, "chat_ids": resolved})
        return {
            "ok": True,
            "results": [{"chat_id": cid, "ok": True, "message_id": 1, "error": None} for cid in resolved],
            "error": None,
        }


def _make_configured_engine(
    config_dir: Path,
    *,
    cooldown: int = 300,
    notify_recovery: bool = True,
) -> tuple[WatchdogEngine, _FakeTelegram]:
    cm = ConfigManager(config_dir=config_dir)
    cm.load()
    cm.update(
        device_name="zimaos-lab",
        telegram={
            "bot_token": "123456789:TEST_TOKEN_ABCDEF_9999",
            "chat_ids": ["111222333"],
            "enable_commands": True,
        },
        global_settings={
            "default_cooldown_seconds": cooldown,
            "notify_recovery": notify_recovery,
        },
    )
    tg = _FakeTelegram(cm)
    engine = WatchdogEngine(config_manager=cm, telegram_client=tg)
    engine.discover_watchers()
    engine.load_history()
    return engine, tg


@pytest.mark.asyncio
async def test_alert_transitions_cooldown_escalation_and_recovery(
    isolated_env: dict[str, Path],
) -> None:
    engine, tg = _make_configured_engine(
        isolated_env["config_dir"], cooldown=300, notify_recovery=True
    )

    ok_result = WatcherResult(status="ok", summary="AC online, Battery Full (100%)")
    crit_result = WatcherResult(
        status="critical",
        summary="AC power lost!",
        alert_title="AC Power Lost",
        alert_message="Mains AC disconnected.",
    )
    warn_result = WatcherResult(
        status="warning",
        summary="High temp: 72.0°C",
        alert_title="High Temperature Warning",
        alert_message="CPU at 72.0°C.",
    )

    # Initial ok -> no notification
    assert await engine.evaluate_and_notify("ac_power", "AC Power", ok_result, now=1000.0) is None
    assert len(tg.sent_messages) == 0

    # ok -> critical triggers Telegram alert immediately
    rec1 = await engine.evaluate_and_notify("ac_power", "AC Power", crit_result, now=1010.0)
    assert rec1 is not None
    assert rec1["severity"] == "critical"
    assert rec1["delivered"] is True
    assert len(tg.sent_messages) == 1
    assert "AC Power Lost" in tg.sent_messages[0]["text"]

    # Repeated critical within cooldown (1010 + 100 < 1010 + 300) is suppressed
    rec2 = await engine.evaluate_and_notify("ac_power", "AC Power", crit_result, now=1110.0)
    assert rec2 is None
    assert len(tg.sent_messages) == 1

    # Repeated critical after cooldown elapsed (1010 + 305 >= 1010 + 300) resends
    rec3 = await engine.evaluate_and_notify("ac_power", "AC Power", crit_result, now=1315.0)
    assert rec3 is not None
    assert rec3["severity"] == "critical"
    assert len(tg.sent_messages) == 2

    # critical -> ok sends recovery alert when notify_recovery=True
    rec4 = await engine.evaluate_and_notify("ac_power", "AC Power", ok_result, now=1330.0)
    assert rec4 is not None
    assert rec4["severity"] == "recovery"
    assert rec4["status"] == "ok"
    assert len(tg.sent_messages) == 3
    assert "RECOVERED" in tg.sent_messages[2]["text"]

    # Subsequent ok stays silent
    assert await engine.evaluate_and_notify("ac_power", "AC Power", ok_result, now=1345.0) is None
    assert len(tg.sent_messages) == 3

    # Escalation: warning -> critical notifies immediately even inside cooldown
    assert await engine.evaluate_and_notify("temperature", "Temperatures", warn_result, now=2000.0) is not None
    assert len(tg.sent_messages) == 4
    crit_temp = WatcherResult(
        status="critical",
        summary="Critical temp: 88.0°C",
        alert_title="Critical Temperature",
        alert_message="CPU at 88.0°C.",
    )
    rec_esc = await engine.evaluate_and_notify("temperature", "Temperatures", crit_temp, now=2015.0)
    assert rec_esc is not None
    assert rec_esc["severity"] == "critical"
    assert len(tg.sent_messages) == 5


@pytest.mark.asyncio
async def test_recovery_alert_suppressed_when_notify_recovery_disabled(
    isolated_env: dict[str, Path],
) -> None:
    engine, tg = _make_configured_engine(
        isolated_env["config_dir"], cooldown=300, notify_recovery=False
    )

    crit = WatcherResult(status="critical", summary="AC power lost!", alert_title="AC Power Lost")
    ok = WatcherResult(status="ok", summary="AC online")

    assert await engine.evaluate_and_notify("ac_power", "AC Power", crit, now=100.0) is not None
    assert len(tg.sent_messages) == 1

    # Recovery clears active state silently without sending Telegram alert
    assert await engine.evaluate_and_notify("ac_power", "AC Power", ok, now=120.0) is None
    assert len(tg.sent_messages) == 1

    # Next critical triggers fresh alert immediately because active state was cleared
    assert await engine.evaluate_and_notify("ac_power", "AC Power", crit, now=130.0) is not None
    assert len(tg.sent_messages) == 2


@pytest.mark.asyncio
async def test_history_persistence_and_cap(isolated_env: dict[str, Path]) -> None:
    engine, _tg = _make_configured_engine(isolated_env["config_dir"], cooldown=0)
    total_events = MAX_HISTORY + 15

    for idx in range(total_events):
        res = WatcherResult(
            status="critical",
            summary=f"Event #{idx}",
            alert_title=f"Alert #{idx}",
            alert_message=f"Details for event #{idx}",
        )
        await engine.evaluate_and_notify(
            "temperature",
            "System Temperatures",
            res,
            now=float(1000 + idx),
            force_notify=True,
        )

    assert len(engine.history) == MAX_HISTORY
    # Newest-first ordering
    assert engine.history[0]["title"] == f"Alert #{total_events - 1}"
    assert engine.history[-1]["title"] == f"Alert #{total_events - MAX_HISTORY}"

    # Verify history.json on disk is capped and reloadable by a new engine instance
    history_path = isolated_env["config_dir"] / "state" / "history.json"
    assert history_path.is_file()
    persisted = json.loads(history_path.read_text(encoding="utf-8"))
    assert len(persisted) == MAX_HISTORY

    reloaded_engine = WatchdogEngine(config_manager=ConfigManager(isolated_env["config_dir"]))
    reloaded = reloaded_engine.load_history()
    assert len(reloaded) == MAX_HISTORY
    assert reloaded[0]["title"] == f"Alert #{total_events - 1}"

    # Clear history removes in-memory and persisted entries
    cleared = reloaded_engine.clear_history()
    assert cleared == MAX_HISTORY
    assert reloaded_engine.history == []
    assert json.loads(history_path.read_text(encoding="utf-8")) == []


@pytest.mark.asyncio
async def test_telegram_command_authorization_and_responses(
    isolated_env: dict[str, Path],
) -> None:
    engine, tg = _make_configured_engine(isolated_env["config_dir"])

    # Unauthorized chat is strictly ignored once chat_ids are configured
    await tg._handle_update(
        "tok",
        {"update_id": 1, "message": {"chat": {"id": 999999, "type": "private"}, "text": "/status"}},
    )
    assert len(tg.sent_messages) == 0

    # Authorized chat receives responses for all interactive commands
    for cmd in ("/start", "/help", "/status", "/temps", "/power", "/watchers"):
        before = len(tg.sent_messages)
        await tg._handle_update(
            "tok",
            {"update_id": 2, "message": {"chat": {"id": 111222333, "type": "private"}, "text": cmd}},
        )
        assert len(tg.sent_messages) == before + 1
        assert tg.sent_messages[-1]["chat_ids"] == ["111222333"]

    # When chat_ids is empty, /start replies with sender's Chat ID to simplify setup
    engine.config_manager.update(telegram={"chat_ids": []})
    before = len(tg.sent_messages)
    await tg._handle_update(
        "tok",
        {"update_id": 3, "message": {"chat": {"id": 555666, "type": "private"}, "text": "/start"}},
    )
    assert len(tg.sent_messages) == before + 1
    assert "555666" in tg.sent_messages[-1]["text"]
