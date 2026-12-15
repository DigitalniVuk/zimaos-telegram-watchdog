"""FastAPI application and REST API endpoints for ZimaOS Telegram Watchdog."""

from __future__ import annotations

import html
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import ConfigManager, normalize_chat_ids
from app.engine import WatchdogEngine
from app.version import get_git_sha, get_version

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class TelegramConfigUpdate(BaseModel):
    bot_token: str | None = None
    clear_token: bool = False
    chat_ids: list[str] | str | None = None
    enable_commands: bool | None = None
    parse_mode: str | None = None


class GlobalSettingsUpdate(BaseModel):
    check_interval_seconds: int | None = None
    default_cooldown_seconds: int | None = None
    notify_recovery: bool | None = None
    notify_startup: bool | None = None


class ConfigUpdateRequest(BaseModel):
    device_name: str | None = None
    clear_token: bool = False
    telegram: TelegramConfigUpdate | None = None
    global_settings: GlobalSettingsUpdate | None = None


class TelegramTokenRequest(BaseModel):
    bot_token: str | None = None


class TelegramTestRequest(BaseModel):
    bot_token: str | None = None
    chat_ids: list[str] | str | None = None


class WatcherUpdateRequest(BaseModel):
    enabled: bool | None = None
    config: dict[str, Any] | None = None


class WatcherCheckRequest(BaseModel):
    notify: bool = False


def create_app(
    config_dir: Path | str | None = None,
    *,
    start_background_tasks: bool = True,
) -> FastAPI:
    """Create and wire the FastAPI application with lifespan-managed WatchdogEngine."""

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        engine = WatchdogEngine(config_manager=ConfigManager(config_dir=config_dir))
        application.state.engine = engine
        await engine.start(start_background_tasks=start_background_tasks)
        try:
            yield
        finally:
            await engine.stop()
            application.state.engine = None

    application = FastAPI(
        title="ZimaOS Telegram Watchdog",
        version=get_version(),
        lifespan=lifespan,
    )

    def _get_engine(request: Request) -> WatchdogEngine:
        engine = getattr(request.app.state, "engine", None)
        if engine is None:
            engine = WatchdogEngine(config_manager=ConfigManager(config_dir=config_dir))
            engine.discover_watchers()
            engine.load_history()
            request.app.state.engine = engine
        return engine

    @application.get("/api/health")
    async def api_health() -> dict[str, str]:
        return {
            "status": "ok",
            "version": get_version(),
            "git_sha": get_git_sha(),
        }

    @application.get("/api/status")
    async def api_status(request: Request) -> dict[str, Any]:
        engine = _get_engine(request)
        return engine.get_status_payload()

    @application.get("/api/config")
    async def api_get_config(request: Request) -> dict[str, Any]:
        engine = _get_engine(request)
        return engine.config_manager.get_masked_dict()

    @application.put("/api/config")
    async def api_put_config(
        request: Request,
        payload: ConfigUpdateRequest,
    ) -> dict[str, Any]:
        engine = _get_engine(request)
        prev_tg = engine.config_manager.config.telegram.model_copy(deep=True)

        tg_dict = (
            payload.telegram.model_dump(exclude_unset=True)
            if payload.telegram is not None
            else None
        )
        gs_dict = (
            payload.global_settings.model_dump(exclude_unset=True)
            if payload.global_settings is not None
            else None
        )

        try:
            updated = engine.config_manager.update(
                device_name=payload.device_name,
                telegram=tg_dict,
                global_settings=gs_dict,
                clear_token=payload.clear_token,
            )
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        engine.notify_config_changed()

        token_changed = updated.telegram.bot_token != prev_tg.bot_token
        commands_changed = updated.telegram.enable_commands != prev_tg.enable_commands
        if token_changed:
            engine.telegram.clear_cached_bot_info()

        if engine.is_running and (token_changed or commands_changed):
            if updated.telegram.bot_token and updated.telegram.enable_commands:
                await engine.telegram.restart_polling()
            else:
                await engine.telegram.stop_polling()

        return engine.config_manager.get_masked_dict()

    @application.post("/api/telegram/validate")
    async def api_telegram_validate(
        request: Request,
        body: TelegramTokenRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        engine = _get_engine(request)
        token = body.bot_token if body is not None else None
        return await engine.telegram.validate_token(token)

    @application.post("/api/telegram/detect-chat")
    async def api_telegram_detect_chat(
        request: Request,
        body: TelegramTokenRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        engine = _get_engine(request)
        token = body.bot_token if body is not None else None
        return await engine.telegram.detect_chats(token)

    @application.post("/api/telegram/test")
    async def api_telegram_test(
        request: Request,
        body: TelegramTestRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        engine = _get_engine(request)
        token = body.bot_token if body is not None else None
        chat_ids: list[str] | None = None
        if body is not None and body.chat_ids is not None:
            parsed = normalize_chat_ids(body.chat_ids)
            if parsed:
                chat_ids = parsed

        device = html.escape(engine.config_manager.config.device_name)
        ver = html.escape(get_version())
        text = (
            f"🧪 <b>Test Alert — {device}</b>\n"
            f"ZimaOS Telegram Watchdog is configured and able to deliver alerts.\n"
            f"Version: <code>v{ver}</code>"
        )
        return await engine.telegram.send_message(text, chat_ids=chat_ids, token=token)

    @application.get("/api/watchers")
    async def api_list_watchers(request: Request) -> list[dict[str, Any]]:
        engine = _get_engine(request)
        return engine.list_watchers_payload()

    @application.put("/api/watchers/{watcher_id}")
    async def api_update_watcher(
        request: Request,
        watcher_id: str,
        payload: WatcherUpdateRequest,
    ) -> dict[str, Any]:
        engine = _get_engine(request)
        entry = engine.registry.get_entry(watcher_id)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Watcher '{watcher_id}' not found")

        merged_settings: dict[str, Any] | None = None
        if payload.config is not None:
            merged_settings = entry.watcher.merge_config(payload.config)

        engine.config_manager.update_watcher(
            watcher_id,
            enabled=payload.enabled,
            settings=merged_settings,
        )
        engine.notify_config_changed()

        if engine.is_watcher_enabled(watcher_id):
            await engine.run_watcher(watcher_id, notify=False)
        else:
            engine.reset_watcher_alert_state(watcher_id)

        return engine.get_watcher_payload(watcher_id)

    @application.post("/api/watchers/{watcher_id}/check")
    async def api_check_watcher(
        request: Request,
        watcher_id: str,
        body: WatcherCheckRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        engine = _get_engine(request)
        if engine.registry.get_entry(watcher_id) is None:
            raise HTTPException(status_code=404, detail=f"Watcher '{watcher_id}' not found")

        should_notify = bool(body.notify) if body is not None else False
        result = await engine.run_watcher(
            watcher_id,
            notify=should_notify,
            force_notify=should_notify,
        )
        return result.model_dump(mode="json")

    @application.get("/api/alerts")
    async def api_get_alerts(
        request: Request,
        limit: int | None = Query(default=None, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        engine = _get_engine(request)
        if limit is not None:
            return engine.history[:limit]
        return list(engine.history)

    @application.delete("/api/alerts")
    async def api_clear_alerts(request: Request) -> dict[str, Any]:
        engine = _get_engine(request)
        cleared = engine.clear_history()
        return {"ok": True, "cleared": cleared}

    # Mount static assets safely even if app/static does not exist yet
    application.mount(
        "/static",
        StaticFiles(directory=str(STATIC_DIR), check_dir=False),
        name="static",
    )

    @application.get("/", include_in_schema=False)
    async def serve_index():
        index_file = STATIC_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file, media_type="text/html")
        return HTMLResponse(
            content=(
                "<!doctype html><html><head><title>ZimaOS Telegram Watchdog</title></head>"
                "<body><h1>ZimaOS Telegram Watchdog</h1>"
                "<p>Backend API is running. Web UI assets (app/static/index.html) not found.</p>"
                "<p><a href='/api/health'>/api/health</a> | <a href='/api/status'>/api/status</a></p>"
                "</body></html>"
            ),
            status_code=200,
        )

    @application.get("/{asset_name}", include_in_schema=False)
    async def serve_root_static_fallback(asset_name: str):
        if asset_name in {"styles.css", "app.js", "icon.svg", "favicon.ico"}:
            target = STATIC_DIR / (
                "icon.svg" if asset_name == "favicon.ico" and not (STATIC_DIR / "favicon.ico").is_file() else asset_name
            )
            if target.is_file():
                return FileResponse(target)
        raise HTTPException(status_code=404, detail="Not found")

    return application


app = create_app()
