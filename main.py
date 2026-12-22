"""Avtomatik reaksiyalar Telegram botini ishga tushirish nuqtasi (lokal va Render uchun)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from config import TokenRedactingFilter, load_config
from database import Database
from handlers import BotHandler
from telegram_api import TelegramAPI, TelegramAPIError

# DIQQAT: Bu faylni ommaviy (public) GitHub repozitoriyasiga yuklamang!
# Render da Environment Variables -> BOT_TOKEN berilsa, o'sha qiymat ustunlik qiladi.
DEFAULT_BOT_TOKEN = "9246881382:AAGpmGBykqW9pH9h9d3IZ0NLEIqcj3z0AWs"
os.environ.setdefault("BOT_TOKEN", DEFAULT_BOT_TOKEN)

ALLOWED_UPDATES = ["message", "channel_post", "callback_query", "my_chat_member", "chat_member"]


def setup_logging(level_name: str, secrets: list[str] | tuple[str, ...] = ()) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redactor = TokenRedactingFilter(secrets)
    root = logging.getLogger()
    root.addFilter(redactor)
    for log_handler in root.handlers:
        log_handler.addFilter(redactor)


def make_webhook_secret(bot_token: str) -> str:
    """BOT_TOKEN asosida barqaror (restartdan keyin o'zgarmaydigan) maxfiy kalit."""
    return hmac.new(b"reaksiyalar-webhook", bot_token.encode("utf-8"), hashlib.sha256).hexdigest()


def _start_http_server(
    port: int,
    on_update: Callable[[dict[str, Any]], None] | None = None,
    webhook_secret: str = "",
) -> ThreadingHTTPServer:
    """
    Render Web Service uchun ko'p oqimli HTTP server:
    - GET / va HEAD / -> 200 OK (health-check)
    - POST /webhook   -> Telegram webhook yangilanishlarini qabul qiladi
    """
    logger = logging.getLogger("http")

    class BotHTTPHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"OK - Reaksiyalar bot ishlamoqda"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0].rstrip("/")
            if on_update is None or path != "/webhook":
                self.send_response(404)
                self.end_headers()
                return

            if webhook_secret:
                incoming_secret = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
                if not hmac.compare_digest(incoming_secret, webhook_secret):
                    logger.warning("Webhook noto'g'ri secret_token bilan keldi.")
                    self.send_response(403)
                    self.end_headers()
                    return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > 2 * 1024 * 1024:
                self.send_response(400)
                self.end_headers()
                return

            try:
                raw = self.rfile.read(length)
                update = json.loads(raw.decode("utf-8"))
                if not isinstance(update, dict):
                    raise ValueError("Update dict bo'lishi kerak")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                self.send_response(400)
                self.end_headers()
                return

            # Update ni avval fonda ishlaydigan navbatga qo'yamiz, keyin darhol 200 OK qaytaramiz
            on_update(update)
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), BotHTTPHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="http")
    thread.start()
    return server


def _connect_bot_with_retry(
    api: TelegramAPI, logger: logging.Logger, is_running: Callable[[], bool]
) -> dict[str, Any] | None:
    """Vaqtinchalik tarmoq uzilishlarida bot to'xtab qolmasdan qayta ulanadi."""
    delay = 2
    while is_running():
        try:
            return api.get_me()
        except TelegramAPIError as exc:
            if exc.code == 401:
                logger.error("BOT_TOKEN noto'g'ri (401 Unauthorized): %s", exc)
                return None
            logger.warning("getMe xatosi (%s). %ds dan keyin qayta uriniladi...", exc, delay)
            time.sleep(delay)
            delay = min(delay * 2, 15)
    return None


def main() -> int:
    try:
        config = load_config()
    except RuntimeError as exc:
        print(f"XATOLIK: {exc}", file=sys.stderr)
        return 1

    setup_logging(config.log_level, secrets=config.all_reaction_tokens)
    logger = logging.getLogger("bot")

    running = True

    def _stop(signum: int, _frame: object) -> None:
        nonlocal running
        logger.info("To'xtatish signali olindi (%s). Yakunlanmoqda...", signum)
        running = False

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)

    db = Database(config.db_path)
    api = TelegramAPI(config.bot_token)
    update_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="upd")

    me = _connect_bot_with_retry(api, logger, lambda: running)
    if me is None:
        update_pool.shutdown(wait=False)
        db.close()
        return 1

    bot_username = str(me.get("username") or "")
    logger.info("Asosiy bot ishga tushmoqda: @%s (id=%s)", bot_username, me.get("id"))

    # Telegram "/" menyusida komandalarni ro'yxatdan o'tkazamiz
    try:
        api.set_my_commands(
            [
                {"command": "start", "description": "Botni ishga tushirish / asosiy menyu"},
                {"command": "channels", "description": "Ulangan kanallar va sozlamalar"},
                {"command": "stats", "description": "Shaxsiy statistika"},
                {"command": "help", "description": "Yordam va kanal komandalari"},
                {"command": "konkurs", "description": "Kanalda konkurs boshlash"},
                {"command": "random", "description": "Random o'yini (qo'shilish + tanlash)"},
                {"command": "yakunlash", "description": "Faol konkurs/randomni yakunlash"},
                {"command": "bekor", "description": "Faol konkursni bekor qilish"},
                {"command": "ishtirokchilar", "description": "Konkurs qatnashchilari soni"},
                {"command": "reaksiya", "description": "Kanal emojilarini almashtirish"},
                {"command": "rejim", "description": "Tasodifiy / Navbatma-navbat rejimi"},
                {"command": "katta", "description": "Katta reaksiya animatsiyasi"},
                {"command": "yoqish", "description": "Avto-reaksiyani yoqish"},
                {"command": "ochirish", "description": "Avto-reaksiyani o'chirish"},
                {"command": "holat", "description": "Kanal holati"},
                {"command": "komandalar", "description": "Barcha kanal komandalari"},
            ]
        )
    except TelegramAPIError as exc:
        logger.warning("setMyCommands ogohlantirishi: %s", exc)

    # Ixtiyoriy qo'shimcha reaksiya botlarini tekshiramiz
    reaction_apis: list[TelegramAPI] = [api]
    for idx, extra_token in enumerate(config.extra_bot_tokens, start=1):
        if extra_token == config.bot_token:
            continue
        extra_api = TelegramAPI(extra_token)
        try:
            extra_me = extra_api.get_me()
            reaction_apis.append(extra_api)
            logger.info(
                "Qo'shimcha reaksiya bot #%d ulandi: @%s",
                idx,
                extra_me.get("username"),
            )
        except TelegramAPIError as exc:
            logger.warning("Qo'shimcha token #%d ishlamadi: %s", idx, exc)

    handler = BotHandler(
        config=config,
        db=db,
        api=api,
        reaction_apis=reaction_apis,
        bot_username=bot_username,
    )

    def dispatch_update(update: dict[str, Any]) -> None:
        update_id = update.get("update_id")

        def _run() -> None:
            try:
                handler.handle_update(update)
            except Exception:
                logger.exception("Update qayta ishlashda kutilmagan xato: %s", update_id)

        update_pool.submit(_run)

    # Render da WEBHOOK rejimi (server uxlasa ham so'rov kelganda avtomatik uyg'onib ishlaydi!)
    port_raw = os.getenv("PORT", "").strip()
    webhook_base = (
        os.getenv("WEBHOOK_URL", "").strip()
        or os.getenv("RENDER_EXTERNAL_URL", "").strip()
    ).rstrip("/")
    use_polling = os.getenv("USE_POLLING", "").strip() == "1"
    use_webhook = bool(webhook_base and port_raw.isdigit() and not use_polling)

    http_server: ThreadingHTTPServer | None = None
    if use_webhook:
        port = int(port_raw)
        secret = make_webhook_secret(config.bot_token)
        http_server = _start_http_server(port, on_update=dispatch_update, webhook_secret=secret)
        webhook_url = f"{webhook_base}/webhook"
        logger.info("HTTP webhook server ishga tushdi: 0.0.0.0:%d", port)
        try:
            api.set_webhook(webhook_url, secret_token=secret, allowed_updates=ALLOWED_UPDATES)
            logger.info("Webhook ulandi: %s (so'rov kelganda bot darhol ishlaydi!)", webhook_url)
        except TelegramAPIError as exc:
            logger.error("setWebhook xatosi (%s). Polling ga o'tilmoqda...", exc)
            use_webhook = False
    elif port_raw.isdigit():
        port = int(port_raw)
        http_server = _start_http_server(port)
        logger.info("Health-check HTTP server ishga tushdi: 0.0.0.0:%d", port)

    if use_webhook:
        while running:
            time.sleep(1.0)
    else:
        # Webhook bo'lsa o'chirib long-polling ga o'tamiz
        try:
            api.delete_webhook(drop_pending_updates=False)
        except TelegramAPIError as exc:
            logger.warning("deleteWebhook ogohlantirishi: %s", exc)

        offset: int | None = None
        backoff = 1.0
        logger.info(
            "Bot tayyor! Long polling boshlandi. Ulangan reaksiya tokenlari: %d",
            len(reaction_apis),
        )

        while running:
            try:
                updates = api.get_updates(
                    offset=offset,
                    timeout=config.poll_timeout,
                    allowed_updates=ALLOWED_UPDATES,
                )
                backoff = 1.0
            except TelegramAPIError as exc:
                if exc.code == 409:
                    logger.error(
                        "409 Conflict: shu BOT_TOKEN bilan boshqa joyda (masalan Render yoki "
                        "boshqa terminalda) ham bot ishlayapti! Birini to'xtating."
                    )
                    time.sleep(5)
                elif exc.code == 401:
                    logger.error("BOT_TOKEN bekor qilingan yoki noto'g'ri (401).")
                    break
                else:
                    logger.warning("getUpdates xatosi: %s (%.1fs kutish)", exc, backoff)
                    time.sleep(backoff)
                    backoff = min(backoff * 1.5, 10.0)
                continue
            except Exception:
                logger.exception("getUpdates kutilmagan xato (davom etmoqda)")
                time.sleep(2.0)
                continue

            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                dispatch_update(update)

    handler.shutdown()
    update_pool.shutdown(wait=False)
    if http_server:
        http_server.shutdown()
        http_server.server_close()
    db.close()
    logger.info("Bot to'xtatildi.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
