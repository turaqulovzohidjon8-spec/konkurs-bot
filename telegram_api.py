"""Standart kutubxona asosidagi yengil Telegram Bot API klienti."""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any

from config import redact_secrets

logger = logging.getLogger(__name__)


class TelegramAPIError(RuntimeError):
    def __init__(self, code: int, description: str, retry_after: int | None = None) -> None:
        safe_desc = redact_secrets(str(description))
        super().__init__(f"Telegram API {code}: {safe_desc}")
        self.code = code
        self.description = safe_desc
        self.retry_after = retry_after


class TelegramAPI:
    def __init__(self, token: str, timeout: int = 35) -> None:
        self.token = token
        self.timeout = timeout
        self.base_url = f"https://api.telegram.org/bot{token}"

    def __repr__(self) -> str:
        return f"TelegramAPI(token='***REDACTED***', timeout={self.timeout!r})"

    def call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        timeout: int | None = None,
        retries: int = 2,
    ) -> Any:
        url = f"{self.base_url}/{method}"
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req_timeout = timeout if timeout is not None else self.timeout

        for attempt in range(retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    raw = resp.read().decode("utf-8")
                data = json.loads(raw)
                if not data.get("ok"):
                    params = data.get("parameters") or {}
                    retry_after = params.get("retry_after")
                    raise TelegramAPIError(
                        int(data.get("error_code", 0)),
                        redact_secrets(
                            str(data.get("description", "Unknown error")),
                            (self.token,),
                        ),
                        retry_after=int(retry_after) if retry_after is not None else None,
                    )
                return data.get("result")
            except urllib.error.HTTPError as exc:
                raw_err = exc.read().decode("utf-8", errors="replace")
                try:
                    err_data = json.loads(raw_err)
                except json.JSONDecodeError:
                    err_data = {}
                desc = redact_secrets(
                    str(err_data.get("description") or raw_err or exc.reason),
                    (self.token,),
                )
                params = err_data.get("parameters") or {}
                retry_after = params.get("retry_after")
                if exc.code == 429 and retry_after and attempt < retries:
                    wait_s = min(int(retry_after), 15)
                    logger.warning("429 rate limit (%s): %ss kutilmoqda...", method, wait_s)
                    time.sleep(wait_s)
                    continue
                raise TelegramAPIError(
                    exc.code,
                    desc,
                    retry_after=int(retry_after) if retry_after is not None else None,
                ) from exc
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ) as exc:
                if attempt < retries:
                    time.sleep(1.0 + attempt)
                    continue
                raise TelegramAPIError(
                    0, redact_secrets(str(exc), (self.token,))
                ) from exc

        raise TelegramAPIError(0, "Request retries exhausted")

    def get_me(self) -> dict[str, Any]:
        return self.call("getMe", timeout=15)

    def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 15,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        return self.call("getUpdates", payload, timeout=timeout + 10, retries=0)

    def set_webhook(
        self,
        url: str,
        secret_token: str = "",
        allowed_updates: list[str] | None = None,
    ) -> bool:
        payload: dict[str, Any] = {
            "url": url,
            "drop_pending_updates": False,
        }
        if secret_token:
            payload["secret_token"] = secret_token
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        return bool(self.call("setWebhook", payload, timeout=15))

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self.call("sendMessage", payload, timeout=15)

    def edit_message_text(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self.call("editMessageText", payload, timeout=15)

    def edit_message_reply_markup(
        self,
        chat_id: int | str,
        message_id: int,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": reply_markup or {"inline_keyboard": []},
        }
        return self.call("editMessageReplyMarkup", payload, timeout=15)

    def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        return bool(
            self.call(
                "deleteMessage",
                {"chat_id": chat_id, "message_id": message_id},
                timeout=10,
            )
        )

    def set_my_commands(self, commands: list[dict[str, str]]) -> bool:
        return bool(
            self.call("setMyCommands", {"commands": commands}, timeout=10)
        )

    def answer_callback_query(
        self,
        callback_query_id: str,
        text: str = "",
        show_alert: bool = False,
    ) -> bool:
        payload: dict[str, Any] = {
            "callback_query_id": callback_query_id,
            "show_alert": show_alert,
        }
        if text:
            payload["text"] = text
        return bool(self.call("answerCallbackQuery", payload, timeout=10))

    def get_chat_member(self, chat_id: int | str, user_id: int) -> dict[str, Any]:
        return self.call(
            "getChatMember", {"chat_id": chat_id, "user_id": user_id}, timeout=10
        )

    def get_chat_administrators(self, chat_id: int | str) -> list[dict[str, Any]]:
        return self.call("getChatAdministrators", {"chat_id": chat_id}, timeout=10)

    def get_chat(self, chat_id: int | str) -> dict[str, Any]:
        return self.call("getChat", {"chat_id": chat_id}, timeout=10)

    def set_message_reaction(
        self,
        chat_id: int | str,
        message_id: int,
        emoji: str,
        is_big: bool = False,
    ) -> bool:
        """
        Telegram Bot API qoidasi: bitta bot token bitta xabarga maksimal 1 ta
        oddiy emoji reaksiya bosa oladi.
        """
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reaction": [{"type": "emoji", "emoji": emoji}],
            "is_big": bool(is_big),
        }
        return bool(self.call("setMessageReaction", payload, timeout=10, retries=1))

    def delete_webhook(self, drop_pending_updates: bool = False) -> bool:
        return bool(
            self.call(
                "deleteWebhook",
                {"drop_pending_updates": drop_pending_updates},
                timeout=10,
            )
        )
