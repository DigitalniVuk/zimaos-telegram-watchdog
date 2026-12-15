"""FastAPI TestClient integration tests for ZimaOS Telegram Watchdog REST API & Web UI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient


def _patch_telegram_httpx(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    """Route httpx.AsyncClient calls inside app.telegram_client through a MockTransport."""
    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def _mock_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr("app.telegram_client.httpx.AsyncClient", _mock_client)


# ---------------------------------------------------------------------------
# Health, Status & Web UI
# ---------------------------------------------------------------------------


def test_health_status_and_web_ui(api_client: TestClient) -> None:
    resp_health = api_client.get("/api/health")
    assert resp_health.status_code == 200
    health = resp_health.json()
    assert health["status"] == "ok"
    assert health["version"] == "1.2.3-test"
    assert health["git_sha"] == "abc1234"

    resp_status = api_client.get("/api/status")
    assert resp_status.status_code == 200
    status = resp_status.json()
    assert status["device_name"] == "zimaos-test-box"
    assert status["version"] == "1.2.3-test"
    assert status["git_sha"] == "abc1234"
    assert status["boot_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert status["uptime_seconds"] == 7200.5
    assert status["telegram"]["configured"] is False
    assert status["telegram"]["chat_count"] == 0
    assert isinstance(status["summary"], dict)
    for key in ("ok", "warning", "critical", "disabled", "unknown"):
        assert key in status["summary"]
    assert isinstance(status["watchers"], list) and len(status["watchers"]) >= 5
    assert isinstance(status["recent_alerts"], list)

    resp_ui = api_client.get("/")
    assert resp_ui.status_code == 200
    assert "text/html" in resp_ui.headers["content-type"]
    assert "ZimaOS Telegram Watchdog" in resp_ui.text
    assert "/static/styles.css" in resp_ui.text
    assert "/static/app.js" in resp_ui.text
    assert "not found" not in resp_ui.text.lower()

    # Static assets served cleanly with zero external CDN dependencies
    resp_css = api_client.get("/static/styles.css")
    assert resp_css.status_code == 200
    assert "text/css" in resp_css.headers["content-type"]

    resp_js = api_client.get("/static/app.js")
    assert resp_js.status_code == 200
    assert "javascript" in resp_js.headers["content-type"]

    resp_icon = api_client.get("/static/icon.svg")
    assert resp_icon.status_code == 200
    assert "svg" in resp_icon.headers["content-type"]


# ---------------------------------------------------------------------------
# Config GET / PUT & Bot Token Masking / Preservation / Clearing
# ---------------------------------------------------------------------------


def test_config_masking_preservation_and_clear_token(
    api_client: TestClient, isolated_env: dict[str, Path]
) -> None:
    secret_token = "123456789:ABCDEF_secret_token_wxyz"

    # Initial state: no token
    r0 = api_client.get("/api/config")
    assert r0.status_code == 200
    cfg0 = r0.json()
    assert cfg0["telegram"]["bot_token"] == ""
    assert cfg0["telegram"]["has_token"] is False

    # Save token + chat_ids + settings
    r1 = api_client.put(
        "/api/config",
        json={
            "device_name": "zimaos-livingroom",
            "telegram": {
                "bot_token": secret_token,
                "chat_ids": ["100001", "200002"],
                "enable_commands": True,
            },
            "global_settings": {
                "check_interval_seconds": 20,
                "default_cooldown_seconds": 180,
                "notify_recovery": True,
                "notify_startup": False,
            },
        },
    )
    assert r1.status_code == 200
    cfg1 = r1.json()
    assert cfg1["device_name"] == "zimaos-livingroom"
    assert cfg1["telegram"]["has_token"] is True
    assert cfg1["telegram"]["bot_token"] == "123456...wxyz"
    assert secret_token not in json.dumps(cfg1)
    assert cfg1["telegram"]["chat_ids"] == ["100001", "200002"]
    assert cfg1["global_settings"]["check_interval_seconds"] == 20
    assert cfg1["global_settings"]["notify_startup"] is False

    # GET /api/config returns masked token, never raw token
    r_get = api_client.get("/api/config")
    assert r_get.status_code == 200
    assert r_get.json()["telegram"]["bot_token"] == "123456...wxyz"
    assert r_get.json()["telegram"]["has_token"] is True

    # PUT omitting bot_token preserves existing stored token
    r2 = api_client.put(
        "/api/config",
        json={
            "device_name": "zimaos-updated",
            "telegram": {"chat_ids": ["100001"]},
        },
    )
    assert r2.status_code == 200
    assert r2.json()["device_name"] == "zimaos-updated"
    assert r2.json()["telegram"]["has_token"] is True
    assert r2.json()["telegram"]["bot_token"] == "123456...wxyz"

    # PUT echoing back the masked bot_token preserves existing stored token
    r3 = api_client.put(
        "/api/config",
        json={"telegram": {"bot_token": "123456...wxyz", "enable_commands": False}},
    )
    assert r3.status_code == 200
    assert r3.json()["telegram"]["has_token"] is True
    assert r3.json()["telegram"]["bot_token"] == "123456...wxyz"
    assert r3.json()["telegram"]["enable_commands"] is False

    # Verify raw token remained intact on disk before clearing
    disk_cfg = json.loads((isolated_env["config_dir"] / "config.json").read_text(encoding="utf-8"))
    assert disk_cfg["telegram"]["bot_token"] == secret_token

    # PUT with top-level clear_token=True clears stored token
    r4 = api_client.put("/api/config", json={"clear_token": True})
    assert r4.status_code == 200
    assert r4.json()["telegram"]["has_token"] is False
    assert r4.json()["telegram"]["bot_token"] == ""

    # Re-save token and verify nested telegram.clear_token=True also clears it
    api_client.put("/api/config", json={"telegram": {"bot_token": secret_token}})
    r5 = api_client.put("/api/config", json={"telegram": {"clear_token": True}})
    assert r5.status_code == 200
    assert r5.json()["telegram"]["has_token"] is False
    assert r5.json()["telegram"]["bot_token"] == ""

    # Validation error on out-of-range check_interval_seconds returns 422
    r_invalid = api_client.put(
        "/api/config", json={"global_settings": {"check_interval_seconds": 1}}
    )
    assert r_invalid.status_code == 422


# ---------------------------------------------------------------------------
# Telegram Endpoints (validate, detect-chat, test) with mocked httpx
# ---------------------------------------------------------------------------


def test_telegram_validate_detect_and_test_endpoints(
    api_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "987654321:MOCK_BOT_TOKEN_XYZ9"
    sent_payloads: list[dict[str, Any]] = []

    def telegram_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if f"/bot{token}/getMe" in url:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "id": 987654321,
                        "is_bot": True,
                        "first_name": "ZimaWatchdog",
                        "username": "zima_watchdog_bot",
                    },
                },
            )
        if "/botbad-token/getMe" in url:
            return httpx.Response(
                401,
                json={"ok": False, "error_code": 401, "description": "Unauthorized"},
            )
        if f"/bot{token}/getUpdates" in url:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "update_id": 100,
                            "message": {
                                "chat": {
                                    "id": 424242,
                                    "type": "private",
                                    "first_name": "Alex",
                                    "username": "alexdev",
                                },
                                "text": "/start",
                            },
                        },
                        {
                            "update_id": 101,
                            "message": {
                                "chat": {
                                    "id": 424242,
                                    "type": "private",
                                    "first_name": "Alex",
                                    "username": "alexdev",
                                },
                                "text": "/status",
                            },
                        },
                        {
                            "update_id": 102,
                            "message": {
                                "chat": {
                                    "id": -100999888,
                                    "type": "supergroup",
                                    "title": "Homelab Alerts",
                                },
                                "text": "hello",
                            },
                        },
                    ],
                },
            )
        if f"/bot{token}/sendMessage" in url:
            body = json.loads(request.content.decode("utf-8"))
            sent_payloads.append(body)
            return httpx.Response(
                200,
                json={"ok": True, "result": {"message_id": 777}},
            )
        return httpx.Response(404, json={"ok": False, "description": "Not Found"})

    _patch_telegram_httpx(monkeypatch, telegram_handler)

    # 1. Validate with explicit valid token
    rv_ok = api_client.post("/api/telegram/validate", json={"bot_token": token})
    assert rv_ok.status_code == 200
    assert rv_ok.json() == {
        "ok": True,
        "username": "zima_watchdog_bot",
        "first_name": "ZimaWatchdog",
        "id": 987654321,
        "error": None,
    }

    # 2. Validate with invalid token returns ok=False
    rv_bad = api_client.post("/api/telegram/validate", json={"bot_token": "bad-token"})
    assert rv_bad.status_code == 200
    assert rv_bad.json()["ok"] is False
    assert rv_bad.json()["error"] is not None

    # 3. Save token + chat_id so subsequent endpoints can omit bot_token / chat_ids
    api_client.put(
        "/api/config",
        json={"telegram": {"bot_token": token, "chat_ids": ["424242"]}},
    )

    # Validate without body uses saved token and populates bot_username in /api/status
    rv_saved = api_client.post("/api/telegram/validate", json={})
    assert rv_saved.status_code == 200
    assert rv_saved.json()["ok"] is True
    assert api_client.get("/api/status").json()["telegram"]["bot_username"] == "zima_watchdog_bot"

    # 4. Detect chats deduplicates chat_id=424242 and includes supergroup
    rd = api_client.post("/api/telegram/detect-chat", json={})
    assert rd.status_code == 200
    rd_json = rd.json()
    assert rd_json["ok"] is True
    by_id = {c["chat_id"]: c for c in rd_json["chats"]}
    assert set(by_id.keys()) == {"424242", "-100999888"}
    assert by_id["424242"]["username"] == "alexdev"
    assert by_id["424242"]["last_text"] == "/status"
    assert by_id["-100999888"]["title"] == "Homelab Alerts"

    # 5. Send test alert using saved config
    rt = api_client.post("/api/telegram/test", json={})
    assert rt.status_code == 200
    rt_json = rt.json()
    assert rt_json["ok"] is True
    assert len(rt_json["results"]) == 1
    assert rt_json["results"][0]["chat_id"] == "424242"
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["chat_id"] == "424242"
    assert "Test Alert" in sent_payloads[0]["text"]


# ---------------------------------------------------------------------------
# Watchers & Alert History Endpoints
# ---------------------------------------------------------------------------


def test_watchers_endpoints_and_alerts_lifecycle(
    api_client: TestClient, isolated_env: dict[str, Path]
) -> None:
    # GET /api/watchers lists all built-in watchers with schemas
    rw = api_client.get("/api/watchers")
    assert rw.status_code == 200
    watchers = rw.json()
    by_id = {w["id"]: w for w in watchers}
    assert {"ac_power", "temperature", "system_freeze", "resources", "docker_health"}.issubset(
        by_id.keys()
    )
    assert by_id["ac_power"]["enabled"] is True
    assert by_id["docker_health"]["enabled"] is False
    assert isinstance(by_id["temperature"]["schema"], list) and len(by_id["temperature"]["schema"]) >= 3

    # PUT /api/watchers/{id} updates config & immediately executes check when enabled
    ru = api_client.put(
        "/api/watchers/temperature",
        json={"enabled": True, "config": {"warning_c": 65, "critical_c": 80, "hysteresis_c": 4}},
    )
    assert ru.status_code == 200
    updated_temp = ru.json()
    assert updated_temp["config"]["warning_c"] == 65
    assert updated_temp["config"]["critical_c"] == 80
    assert updated_temp["state"] is not None
    assert updated_temp["state"]["status"] == "ok"

    # PUT on unknown watcher returns 404
    assert api_client.put("/api/watchers/does_not_exist", json={"enabled": False}).status_code == 404

    # Trigger AC power loss in fake sysfs, then POST /api/watchers/ac_power/check
    (isolated_env["host_sys"] / "power_supply" / "AC0" / "online").write_text("0\n", encoding="utf-8")

    # notify=False does not record alert in history
    rc_silent = api_client.post("/api/watchers/ac_power/check", json={"notify": False})
    assert rc_silent.status_code == 200
    assert rc_silent.json()["status"] == "critical"
    assert api_client.get("/api/alerts").json() == []

    # notify=True records alert in history
    rc_notify = api_client.post("/api/watchers/ac_power/check", json={"notify": True})
    assert rc_notify.status_code == 200
    assert rc_notify.json()["status"] == "critical"

    # POST check on unknown watcher returns 404
    assert api_client.post("/api/watchers/nonexistent/check", json={}).status_code == 404

    # GET /api/alerts returns recorded alert with expected schema
    alerts = api_client.get("/api/alerts").json()
    assert len(alerts) == 1
    alert = alerts[0]
    for key in (
        "id",
        "timestamp",
        "watcher_id",
        "watcher_name",
        "severity",
        "status",
        "title",
        "message",
        "delivered",
        "delivery_error",
    ):
        assert key in alert
    assert alert["watcher_id"] == "ac_power"
    assert alert["severity"] == "critical"

    # Trigger a second alert to verify limit query param & newest-first order
    rc_notify2 = api_client.post("/api/watchers/ac_power/check", json={"notify": True})
    assert rc_notify2.status_code == 200
    assert len(api_client.get("/api/alerts").json()) == 2
    assert len(api_client.get("/api/alerts?limit=1").json()) == 1

    # DELETE /api/alerts clears alert history
    r_del = api_client.delete("/api/alerts")
    assert r_del.status_code == 200
    assert r_del.json() == {"ok": True, "cleared": 2}
    assert api_client.get("/api/alerts").json() == []
