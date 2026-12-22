"""Bot sozlamalarini `.env` faylidan va muhit o'zgaruvchilaridan yuklash."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

TOKEN_PATTERN = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{20,}")
FULL_TOKEN_PATTERN = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{20,}$")


def redact_secrets(text: str, extra_secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Matndagi Telegram bot tokenlarni ***REDACTED*** bilan almashtiradi."""
    result = text
    for secret in extra_secrets:
        if secret and secret in result:
            result = result.replace(secret, "***REDACTED***")
    return TOKEN_PATTERN.sub("***REDACTED***", result)


class TokenRedactingFilter(logging.Filter):
    """Log xabarlaridan va tracebacklardan bot tokenlarni yashiruvchi filtr."""

    def __init__(self, extra_secrets: list[str] | tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in extra_secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)
        cleaned = redact_secrets(formatted, self._secrets)
        if cleaned != formatted:
            record.msg = cleaned
            record.args = ()
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text, self._secrets)
        return True


def _load_dotenv(env_path: Path) -> None:
    """Qo'shimcha kutubxonasiz oddiy .env yuklovchi."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _parse_int_set(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            result.add(int(item))
        except ValueError:
            continue
    return result


def _parse_str_list(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


DEFAULT_REQUIRED_CHANNEL = "@zohidjon_youtube"

SOCIAL_LINKS: list[tuple[str, str]] = [
    ("📢 Telegram kanal", "https://t.me/zohidjon_youtube"),
    ("▶️ YouTube kanal", "https://www.youtube.com/@zohidjonturaqulov"),
    ("📸 Instagram", "https://www.instagram.com/zohidjon_20122012/"),
]

# Telegram Bot API ruxsat etgan mashhur standart emoji reaksiyalar
STANDARD_REACTIONS: list[str] = [
    "👍", "👎", "❤", "🔥", "🥰", "👏", "😁", "🤔",
    "🤯", "😱", "🤬", "😢", "🎉", "🤩", "🤮", "💩",
    "🙏", "👌", "🕊", "🤡", "🥱", "🥴", "😍", "🐳",
    "❤‍🔥", "🌚", "🌭", "💯", "🤣", "⚡", "🍌", "🏆",
    "💔", "🤨", "😐", "🍓", "🍾", "💋", "🖕", "😈",
    "😴", "😭", "🤓", "👻", "👨‍💻", "👀", "🎃", "🙈",
    "😇", "😨", "🤝", "✍", "🤗", "🫡", "🎅", "🎄",
    "☃", "💅", "🤪", "🗿", "🆒", "💘", "🙉", "🦄",
    "😘", "💊", "🙊", "😎", "👾", "🤷‍♂", "🤷", "🤷‍♀",
    "😡",
]

EMOJI_PRESETS: dict[str, tuple[str, list[str]]] = {
    "popular": ("🔥 Ommabop", ["🔥", "❤", "👍", "👏", "🎉", "🤩", "💯"]),
    "positive": ("❤️ Pozitiv", ["❤", "🥰", "😍", "🤗", "🙏", "👍", "😇"]),
    "fun": ("😂 Qiziqarli", ["🤣", "😁", "😎", "🤯", "⚡", "🔥", "👀"]),
    "news": ("📰 Yangiliklar", ["👍", "🔥", "❤", "🤔", "😢", "🤯", "👀"]),
    "like": ("👍 Faqat like", ["👍"]),
    "heart": ("❤️ Faqat yurak", ["❤"]),
}

DEFAULT_EMOJIS: list[str] = ["🔥", "❤", "👍", "👏", "🎉", "🤩"]


@dataclass
class Config:
    bot_token: str = field(repr=False)
    admin_ids: set[int] = field(default_factory=set)
    extra_bot_tokens: list[str] = field(default_factory=list, repr=False)
    db_path: Path = field(default_factory=lambda: BASE_DIR / "bot.db")
    free_active_days: int = 7
    free_max_chats: int = 5
    required_channel: str = ""
    guide_url: str = ""
    poll_timeout: int = 15
    log_level: str = "INFO"

    def __repr__(self) -> str:
        return (
            "Config(bot_token='***REDACTED***', "
            f"admin_ids={self.admin_ids!r}, "
            f"extra_bot_tokens_count={len(self.extra_bot_tokens)}, "
            f"db_path={self.db_path!r}, "
            f"free_active_days={self.free_active_days!r}, "
            f"free_max_chats={self.free_max_chats!r}, "
            f"required_channel={self.required_channel!r}, "
            f"poll_timeout={self.poll_timeout!r}, "
            f"log_level={self.log_level!r})"
        )

    @property
    def all_reaction_tokens(self) -> list[str]:
        tokens = [self.bot_token]
        for tok in self.extra_bot_tokens:
            if tok and tok not in tokens:
                tokens.append(tok)
        return tokens


def load_config(env_path: Path | None = None) -> Config:
    _load_dotenv(env_path or (BASE_DIR / ".env"))
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "BOT_TOKEN topilmadi! Render da Environment bo'limiga BOT_TOKEN qo'shing "
            "yoki lokal ishga tushirayotganda muhit o'zgaruvchisi / `.env` bering."
        )
    if not FULL_TOKEN_PATTERN.fullmatch(token):
        raise RuntimeError(
            "BOT_TOKEN formati noto'g'ri! @BotFather dan olingan to'g'ri tokenni "
            "Environment Variables ga kiriting."
        )

    db_raw = os.getenv("DB_PATH", "bot.db").strip() or "bot.db"
    db_path = Path(db_raw)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    def _safe_int(name: str, default: int) -> int:
        raw = os.getenv(name, str(default)).strip()
        try:
            return int(raw)
        except ValueError:
            return default

    return Config(
        bot_token=token,
        admin_ids=_parse_int_set(os.getenv("ADMIN_IDS", "")),
        extra_bot_tokens=_parse_str_list(os.getenv("EXTRA_BOT_TOKENS", "")),
        db_path=db_path,
        free_active_days=max(0, _safe_int("FREE_ACTIVE_DAYS", 7)),
        free_max_chats=max(1, _safe_int("FREE_MAX_CHATS", 5)),
        required_channel=os.getenv("REQUIRED_CHANNEL", DEFAULT_REQUIRED_CHANNEL).strip(),
        guide_url=os.getenv("GUIDE_URL", "").strip(),
        poll_timeout=max(5, _safe_int("POLL_TIMEOUT", 25)),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
