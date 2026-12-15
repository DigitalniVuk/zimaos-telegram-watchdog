"""Async Telegram Bot API client with token validation, chat discovery, and command polling."""

from __future__ import annotations

import asyncio
import html
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from app.config import ConfigManager, normalize_chat_ids

logger = logging.getLogger(__name__)

CommandHandler = Callable[[str, str], Awaitable[str | None]]


def _telegram_api_base() -> str:
    return os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")


def _scrub_token(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "***")


def _extract_chat_from_update(update: dict[str, Any]) -> dict[str, str] | None:
    """Extract normalized chat metadata from a Telegram Update object."""
    msg = (
        update.get("message")
        or update.get("edited_message")
        or update.get("channel_post")
        or update.get("edited_channel_post")
        or (update.get("callback_query") or {}).get("message")
    )
    chat = None
    text = ""
    if isinstance(msg, dict):
        chat = msg.get("chat")
        text = str(msg.get("text") or msg.get("caption") or "").strip()
    elif isinstance(update.get("my_chat_member"), dict):
        chat = update["my_chat_member"].get("chat")
        text = "[bot membership updated]"

    if not isinstance(chat, dict) or chat.get("id") is None:
        return None

    chat_id = str(chat["id"])
    chat_type = str(chat.get("type") or "private")
    username = str(chat.get("username") or "").strip()
    title = str(chat.get("title") or "").strip()
    if not title:
        full_name = " ".join(
            part for part in (chat.get("first_name"), chat.get("last_name")) if part
        ).strip()
        title = full_name or (f"@{username}" if username else chat_id)

    return {
        "chat_id": chat_id,
        "title": title,
        "username": username,
        "type": chat_type,
        "last_text": text[:200],
    }


class TelegramClient:
    """Lightweight async Telegram Bot API wrapper using httpx."""

    def __init__(
        self,
        config_manager: ConfigManager,
        command_handler: CommandHandler | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.command_handler = command_handler
        self.bot_info: dict[str, Any] | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._poll_token: str = ""
        self._update_offset: int | None = None
        self._seen_chats: dict[str, dict[str, str]] = {}
        self._poll_lock = asyncio.Lock()

    @property
    def bot_username(self) -> str | None:
        if self.bot_info and self.bot_info.get("username"):
            return str(self.bot_info["username"])
        return None

    @property
    def is_configured(self) -> bool:
        tg = self.config_manager.config.telegram
        return bool(tg.bot_token.strip() and len(tg.chat_ids) > 0)

    def clear_cached_bot_info(self) -> None:
        self.bot_info = None

    def _api_url(self, token: str, method: str) -> str:
        return f"{_telegram_api_base()}/bot{token}/{method}"

    async def validate_token(self, token: str | None = None) -> dict[str, Any]:
        """Call getMe to verify a bot token and return bot identity."""
        resolved = self.config_manager.resolve_token(token)
        if not resolved:
            return {
                "ok": False,
                "username": None,
                "first_name": None,
                "id": None,
                "error": "Bot token is required",
            }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(self._api_url(resolved, "getMe"))
            data = resp.json()
            if resp.status_code == 200 and data.get("ok") and isinstance(data.get("result"), dict):
                info = data["result"]
                if resolved == self.config_manager.config.telegram.bot_token.strip():
                    self.bot_info = info
                return {
                    "ok": True,
                    "username": info.get("username"),
                    "first_name": info.get("first_name"),
                    "id": info.get("id"),
                    "error": None,
                }
            err = data.get("description") or f"Telegram API HTTP {resp.status_code}"
            return {
                "ok": False,
                "username": None,
                "first_name": None,
                "id": None,
                "error": _scrub_token(str(err), resolved),
            }
        except Exception as exc:
            return {
                "ok": False,
                "username": None,
                "first_name": None,
                "id": None,
                "error": _scrub_token(str(exc), resolved),
            }

    async def detect_chats(self, token: str | None = None) -> dict[str, Any]:
        """Fetch recent chats via getUpdates (non-destructive, deduplicated)."""
        resolved = self.config_manager.resolve_token(token)
        if not resolved:
            return {"ok": False, "chats": [], "error": "Bot token is required"}

        was_polling_same = (
            self._poll_task is not None
            and not self._poll_task.done()
            and self._poll_token == resolved
        )
        if was_polling_same:
            await self.stop_polling()

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    self._api_url(resolved, "getUpdates"),
                    params={"timeout": 0, "limit": 50},
                )
            data = resp.json()
            if resp.status_code != 200 or not data.get("ok"):
                err = data.get("description") or f"Telegram API HTTP {resp.status_code}"
                # Fall back to cached chats if poller already consumed updates
                if resolved == self._poll_token and self._seen_chats:
                    return {
                        "ok": True,
                        "chats": list(self._seen_chats.values()),
                        "error": None,
                    }
                return {
                    "ok": False,
                    "chats": [],
                    "error": _scrub_token(str(err), resolved),
                }

            found: dict[str, dict[str, str]] = {}
            if resolved == self._poll_token or resolved == self.config_manager.config.telegram.bot_token.strip():
                found.update(self._seen_chats)

            for update in data.get("result") or []:
                if not isinstance(update, dict):
                    continue
                chat_info = _extract_chat_from_update(update)
                if chat_info:
                    found[chat_info["chat_id"]] = chat_info
                    if resolved == self.config_manager.config.telegram.bot_token.strip():
                        self._seen_chats[chat_info["chat_id"]] = chat_info

            return {"ok": True, "chats": list(found.values()), "error": None}
        except Exception as exc:
            return {
                "ok": False,
                "chats": [],
                "error": _scrub_token(str(exc), resolved),
            }
        finally:
            if was_polling_same:
                await self.start_polling()

    async def send_message(
        self,
        text: str,
        chat_ids: list[str] | str | None = None,
        token: str | None = None,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        """Send an HTML/Markdown formatted message to one or more Telegram chat IDs."""
        tg = self.config_manager.config.telegram
        resolved_token = self.config_manager.resolve_token(token)
        resolved_chats = (
            normalize_chat_ids(chat_ids) if chat_ids is not None else list(tg.chat_ids)
        )
        resolved_parse_mode = parse_mode or tg.parse_mode or "HTML"

        if not resolved_token:
            return {
                "ok": False,
                "results": [],
                "error": "Telegram bot token is not configured",
            }
        if not resolved_chats:
            return {
                "ok": False,
                "results": [],
                "error": "No Telegram chat IDs configured",
            }

        payload_text = text[:4096]
        results: list[dict[str, Any]] = []
        errors: list[str] = []

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                for cid in resolved_chats:
                    try:
                        resp = await client.post(
                            self._api_url(resolved_token, "sendMessage"),
                            json={
                                "chat_id": cid,
                                "text": payload_text,
                                "parse_mode": resolved_parse_mode,
                                "disable_web_page_preview": True,
                            },
                        )
                        data = resp.json()
                        if resp.status_code == 200 and data.get("ok"):
                            msg_id = (data.get("result") or {}).get("message_id")
                            results.append(
                                {
                                    "chat_id": cid,
                                    "ok": True,
                                    "message_id": msg_id,
                                    "error": None,
                                }
                            )
                        else:
                            err = _scrub_token(
                                str(
                                    data.get("description")
                                    or f"HTTP {resp.status_code}"
                                ),
                                resolved_token,
                            )
                            errors.append(f"{cid}: {err}")
                            results.append(
                                {
                                    "chat_id": cid,
                                    "ok": False,
                                    "message_id": None,
                                    "error": err,
                                }
                            )
                    except Exception as exc:
                        err = _scrub_token(str(exc), resolved_token)
                        errors.append(f"{cid}: {err}")
                        results.append(
                            {
                                "chat_id": cid,
                                "ok": False,
                                "message_id": None,
                                "error": err,
                            }
                        )
        except Exception as exc:
            err = _scrub_token(str(exc), resolved_token)
            return {"ok": False, "results": results, "error": err}

        overall_ok = bool(results) and all(r["ok"] for r in results)
        return {
            "ok": overall_ok,
            "results": results,
            "error": "; ".join(errors) if errors else None,
        }

    async def start_polling(self) -> None:
        """Start background long-polling for Telegram bot commands if enabled."""
        if os.environ.get("TELEGRAM_DISABLE_POLLING", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }:
            return
        async with self._poll_lock:
            tg = self.config_manager.config.telegram
            token = tg.bot_token.strip()
            if not token or not tg.enable_commands:
                return
            if self._poll_task is not None and not self._poll_task.done():
                if self._poll_token == token:
                    return
                await self._stop_polling_unlocked()
            self._poll_token = token
            self._poll_task = asyncio.create_task(
                self._poll_loop(token), name="telegram-command-poller"
            )

    async def stop_polling(self) -> None:
        """Stop background command polling gracefully."""
        async with self._poll_lock:
            await self._stop_polling_unlocked()

    async def _stop_polling_unlocked(self) -> None:
        task = self._poll_task
        self._poll_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def restart_polling(self) -> None:
        """Restart poller to pick up updated token/settings."""
        await self.stop_polling()
        self._update_offset = None
        await self.start_polling()

    async def _poll_loop(self, token: str) -> None:
        backoff = 2.0
        timeout = httpx.Timeout(35.0, connect=10.0)
        await asyncio.sleep(0.25)
        while True:
            try:
                params: dict[str, Any] = {
                    "timeout": 25,
                    "allowed_updates": ["message"],
                }
                if self._update_offset is not None:
                    params["offset"] = self._update_offset

                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.get(
                        self._api_url(token, "getUpdates"), params=params
                    )

                if resp.status_code != 200:
                    logger.warning(
                        "Telegram polling HTTP %s; retrying in %.0fs",
                        resp.status_code,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue

                data = resp.json()
                if not data.get("ok"):
                    logger.warning(
                        "Telegram polling error: %s",
                        _scrub_token(str(data.get("description")), token),
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue

                backoff = 2.0
                for update in data.get("result") or []:
                    if not isinstance(update, dict):
                        continue
                    uid = update.get("update_id")
                    if isinstance(uid, int):
                        self._update_offset = uid + 1
                    await self._handle_update(token, update)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug(
                    "Telegram polling transient error: %s",
                    _scrub_token(str(exc), token),
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _handle_update(self, token: str, update: dict[str, Any]) -> None:
        chat_info = _extract_chat_from_update(update)
        if chat_info:
            self._seen_chats[chat_info["chat_id"]] = chat_info

        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        chat = msg.get("chat")
        if not isinstance(chat, dict) or chat.get("id") is None:
            return
        chat_id = str(chat["id"])
        text = str(msg.get("text") or "").strip()
        if not text.startswith("/"):
            return

        # Parse "/cmd@botname args" -> "/cmd"
        cmd_token = text.split()[0].lower()
        cmd = cmd_token.split("@")[0]

        authorized_ids = set(self.config_manager.config.telegram.chat_ids)

        # If no chat_ids configured yet, /start replies with the sender's Chat ID to simplify setup
        if not authorized_ids:
            if cmd == "/start":
                reply = (
                    f"👋 <b>ZimaOS Telegram Watchdog</b>\n\n"
                    f"Your Telegram Chat ID is: <code>{html.escape(chat_id)}</code>\n\n"
                    f"Add this Chat ID in the Watchdog Web UI (or click <i>Detect Chat ID</i>) "
                    f"to authorize alerts and bot commands."
                )
                await self.send_message(reply, chat_ids=[chat_id], token=token)
            return

        # Strictly ignore unauthorized senders once chat_ids are configured
        if chat_id not in authorized_ids:
            return

        if cmd not in {"/start", "/help", "/status", "/temps", "/power", "/watchers"}:
            return

        reply_text: str | None = None
        if self.command_handler is not None:
            try:
                reply_text = await self.command_handler(cmd, chat_id)
            except Exception as exc:
                logger.warning("Command handler failed for %s: %s", cmd, exc)
                reply_text = f"⚠️ Failed to execute <code>{html.escape(cmd)}</code>."

        if reply_text:
            await self.send_message(reply_text, chat_ids=[chat_id], token=token)
