"""Bot buyruqlari, tugmalar, sozlamalar va avtomatik reaksiya logikasi."""

from __future__ import annotations

import html
import logging
import random
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from config import EMOJI_PRESETS, SOCIAL_LINKS, STANDARD_REACTIONS, Config
from database import Database
from telegram_api import TelegramAPI, TelegramAPIError

logger = logging.getLogger(__name__)

CHANCE_STEPS = [100, 75, 50, 30]

GUIDE_TEXT = (
    "1. <code>#reaksiya</code> Buni kanalga yuborsangiz auto reaksiyalarni sozlashingiz mumkin "
    '<a href="https://t.me/Reaksiya_News/114">Batafsil</a> 👈\n'
    "2. <code>#konkurs</code> Buni kanalga yuborasiz 4 xil konkurs qilsa bo'ladi "
    '<a href="https://t.me/Reaksiya_News/16">Batafsil</a> 👈\n'
    "3. <code>#konkurs_stop</code> Buni o'sha konkurs xabarini oxiriga qo'shib tahrirlaysiz konkurs to'xtaydi.\n"
    "4. <code>#konkurs_off</code> Buni o'sha konkurs xabarini oxiriga qo'shib tahrirlaysiz tugmalar o'chadi va qatnashuvchilar ro'yxati chiqadi.\n"
    "5. <code>#random</code> Buni kanalga yuborilsa 0000 dan 9999 gacha random animatsiya qilsa bo'ladi "
    '<a href="https://t.me/Reaksiya_News/15">Batafsil</a> 👈\n'
    "6. <code>#sorovnoma==kanal_admin_idsi</code> Buni kanalga yuborasiz keyin botga o'tib so'rovnomada qatnashuvchilarni ismlarini ro'yxatini kiritasiz keyin tugmali so'rovnoma boshlanadi.\n"
    "Bularni ishga tushurish arafasidamiz\n"
    "1. <code>#like</code>\n"
    "👍+😅+🤨+🧐\n"
    "😎+🤩+🥳+😂\n"
    "2. <code>#ulashish==Do'stlarga ulashish</code>\n"
    "3. <code>#comment==Fikr bildirish</code>\n"
    "👆 Shu hashteglardan foydalanib postni edit qilishingiz yani kanaldagi xabarni tahrirlashingiz kerak 😉"
)

CHANNEL_COMMANDS_TEXT = (
    "📋 <b>Kanal / guruh ichidagi <code>/</code> komandalar:</b>\n\n"
    "🎉 <b>Konkurs oʻtkazish:</b>\n"
    "• <code>/konkurs</code> — 1 gʻoliblik konkurs boshlash\n"
    "• <code>/konkurs iPhone 15</code> — sovrin nomi bilan konkurs\n"
    "• <code>/konkurs 3 | 100 000 soʻm</code> — 3 ta gʻoliblik konkurs\n"
    "• <code>/random</code> — random oʻyini (qoʻshilish + 0000→9999 animatsiya bilan tanlash)\n"
    "• <code>/yakunlash</code> — konkursni yakunlab, tasodifiy gʻolib(lar)ni aniqlash\n"
    "• <code>/bekor</code> — faol konkursni bekor qilish\n"
    "• <code>/ishtirokchilar</code> — qatnashchilar sonini koʻrish\n\n"
    "🔥 <b>Avto-reaksiya boshqaruvi:</b>\n"
    "• <code>/reaksiya 🔥 ❤ 👍</code> — emoji roʻyxatini darhol almashtirish\n"
    "• <code>/rejim</code> — Tasodifiy / Navbatma-navbat rejimini almashtirish\n"
    "• <code>/katta</code> — katta animatsiyani yoqish/oʻchirish\n"
    "• <code>/yoqish</code> — avto-reaksiyani yoqish\n"
    "• <code>/ochirish</code> — avto-reaksiyani oʻchirish\n"
    "• <code>/holat</code> — kanal holati va sozlamalari\n"
    "• <code>/komandalar</code> — barcha komandalar roʻyxati"
)


def _guide_copy_kb(back_cb: str = "main_menu", include_link: bool = False) -> dict[str, Any]:
    """Telefonda bitta bosishda nusxalash (copy_text) tugmalari: faqat /random va /konkurs."""
    rows: list[list[dict[str, Any]]] = [
        [
            {"text": "📋 /random", "copy_text": {"text": "/random"}},
            {"text": "📋 /konkurs", "copy_text": {"text": "/konkurs"}},
        ],
    ]
    if include_link:
        rows.append([{"text": "🔗 Qo'lda ulash (@username)", "callback_data": "link_chat"}])
    rows.append([{"text": "↩️ Orqaga", "callback_data": back_cb}])
    return {"inline_keyboard": rows}


def parse_contest_args(args_text: str) -> tuple[int, str]:
    """
    '/konkurs' argumentlarini ajratadi.
    Masalan:
      '' -> (1, 'Hozircha sir🤫')
      'iPhone 15' -> (1, 'iPhone 15')
      '3 | 50 000 soʻm' -> (3, '50 000 soʻm')
    """
    raw = args_text.strip()
    if not raw:
        return 1, "Hozircha sir🤫"
    if "|" in raw:
        left, right = raw.split("|", 1)
        left_digits = left.strip()
        if left_digits.isdigit():
            count = max(1, min(int(left_digits), 50))
            prize = right.strip() or "Hozircha sir🤫"
            return count, prize
    return 1, raw


def _normalize_emoji(value: str) -> str:
    """Variant selektor (FE0F) ni olib tashlab solishtirish uchun."""
    return value.replace("\ufe0f", "").strip()


_CANONICAL_EMOJI_MAP: dict[str, str] = {
    _normalize_emoji(e): e for e in STANDARD_REACTIONS
}


def parse_reaction_emojis(text: str) -> tuple[list[str], list[str]]:
    """
    Foydalanuvchi yuborgan matndan Telegram qo'llab-quvvatlaydigan emojilarni ajratadi.
    Qaytaradi: (valid_emojis, unknown_tokens)
    """
    raw = text.strip()
    if not raw:
        return [], []

    # Avval uzunroq (ZWJ) emojilarni qidirish uchun uzunlik bo'yicha saralaymiz
    known_sorted = sorted(
        STANDARD_REACTIONS, key=lambda s: len(_normalize_emoji(s)), reverse=True
    )
    remaining = raw.replace(",", " ").replace("\n", " ")
    found: list[str] = []

    norm_remaining = _normalize_emoji(remaining)
    # Matn bo'ylab birma-bir ketma-ketlikda qidiramiz
    idx = 0
    norm_known = [(_normalize_emoji(e), e) for e in known_sorted]
    unknown_buf: list[str] = []

    while idx < len(norm_remaining):
        ch = norm_remaining[idx]
        if ch.isspace():
            idx += 1
            continue
        matched = False
        for norm_e, canon_e in norm_known:
            if norm_remaining.startswith(norm_e, idx):
                if canon_e not in found:
                    found.append(canon_e)
                idx += len(norm_e)
                matched = True
                break
        if not matched:
            unknown_buf.append(ch)
            idx += 1

    unknown_text = "".join(unknown_buf).strip()
    unknown_tokens = [tok for tok in unknown_text.split() if tok]
    return found, unknown_tokens


def _esc(value: Any) -> str:
    return html.escape(str(value or ""))


AI_EMOJI_THEMES: dict[str, tuple[str, list[str]]] = {
    "news": ("📰 Yangiliklar / Axborot", ["👍", "🔥", "❤", "🤔", "🤯", "👀"]),
    "shop": ("🛍 Savdo / Biznes", ["🔥", "❤", "👍", "😍", "💯", "👏"]),
    "fun": ("😂 Memlar / Koʻngilochar", ["🤣", "😁", "🔥", "😱", "👀", "⚡"]),
    "edu": ("📚 Taʼlim / IT", ["👍", "🔥", "👏", "🤝", "💯", "🤓"]),
    "sport": ("⚽ Sport", ["🔥", "🏆", "👏", "⚡", "👍", "🤩"]),
    "motivate": ("✨ Motivatsiya / Hayotiy", ["❤", "🙏", "👍", "🔥", "🥰", "🤗"]),
}


def _parse_active_random_post(msg: dict[str, Any]) -> tuple[int, int, str, int] | None:
    chat_id = int((msg.get("chat") or {}).get("id") or 0)
    msg_id = int(msg.get("message_id") or 0)
    text = str(msg.get("text") or msg.get("caption") or "")
    if not chat_id or not msg_id or "#random" not in text:
        return None
    if "Yakunlandi" in text or "Bekor qilindi" in text:
        return None
    prize_match = re.search(r"Yutuq:\s*(.+)", text)
    prize = prize_match.group(1).strip() if prize_match else "Hozircha sir🤫"
    winners_match = re.search(r"G['ʻ’`]?oliblar soni:\s*(\d+)", text)
    winner_count = max(1, int(winners_match.group(1))) if winners_match else 1
    return chat_id, msg_id, prize, winner_count


def _format_chat_link(chat: dict[str, Any]) -> str:
    title = _esc(chat.get("title") or f"Chat {chat['chat_id']}")
    username = (chat.get("username") or "").lstrip("@")
    if username:
        return f'<a href="https://t.me/{_esc(username)}">{title}</a>'
    return f"<b>{title}</b>"


class MediaGroupCache:
    """Albom (media_group_id) xabarlariga faqat bir marta reaksiya bosish uchun kesh."""

    def __init__(self, max_size: int = 2000, ttl_seconds: int = 600) -> None:
        self._max_size = max_size
        self._ttl = ttl_seconds
        self._items: OrderedDict[tuple[int, str], float] = OrderedDict()
        self._lock = threading.Lock()

    def seen_before(self, chat_id: int, media_group_id: str) -> bool:
        now = time.monotonic()
        key = (chat_id, media_group_id)
        with self._lock:
            # Eski yozuvlarni tozalash
            expired = [k for k, ts in self._items.items() if now - ts > self._ttl]
            for k in expired:
                self._items.pop(k, None)

            if key in self._items:
                self._items.move_to_end(key)
                return True

            self._items[key] = now
            while len(self._items) > self._max_size:
                self._items.popitem(last=False)
            return False


class BotHandler:
    def __init__(
        self,
        config: Config,
        db: Database,
        api: TelegramAPI,
        reaction_apis: list[TelegramAPI] | None = None,
        bot_username: str = "",
    ) -> None:
        self.config = config
        self.db = db
        self.api = api
        self.reaction_apis = reaction_apis or [api]
        self.bot_username = bot_username
        self._media_cache = MediaGroupCache()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="react")
        self._rolling_randoms: set[int] = set()
        self._random_lock = threading.Lock()

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False)

    # ---------- Helpers ----------

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.config.admin_ids

    def get_required_channel(self) -> str:
        val = self.db.get_setting("required_channel", "__UNSET__")
        if val == "__UNSET__":
            return self.config.required_channel
        return val

    def is_subscribed(self, user_id: int) -> bool:
        channel = self.get_required_channel().strip()
        if not channel or self.is_admin(user_id):
            return True
        if not channel.startswith("@") and not channel.lstrip("-").isdigit():
            channel = f"@{channel}"
        try:
            member = self.api.get_chat_member(channel, user_id)
            status = member.get("status", "")
            return status in ("creator", "administrator", "member", "restricted")
        except TelegramAPIError as exc:
            logger.warning("Majburiy obuna tekshiruv xatosi (%s): %s", channel, exc)
            # Kanal sozlamasi noto'g'ri bo'lsa foydalanuvchini bloklab qo'ymaymiz
            return True

    def _safe_send(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        try:
            return self.api.send_message(chat_id, text, reply_markup=reply_markup)
        except TelegramAPIError as exc:
            logger.warning("sendMessage xatosi (%s): %s", chat_id, exc)
            return None

    def _safe_delete(self, chat_id: int | str, message_id: int) -> None:
        try:
            self.api.delete_message(chat_id, message_id)
        except TelegramAPIError as exc:
            logger.debug("deleteMessage o'tkazib yuborildi (%s/%s): %s", chat_id, message_id, exc)

    def _safe_edit_markup(
        self,
        chat_id: int | str,
        message_id: int,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.api.edit_message_reply_markup(chat_id, message_id, reply_markup=reply_markup)
        except TelegramAPIError as exc:
            if "message is not modified" in exc.description.lower():
                return
            logger.warning("editMessageReplyMarkup xatosi (%s/%s): %s", chat_id, message_id, exc)

    def _safe_edit(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.api.edit_message_text(chat_id, message_id, text, reply_markup=reply_markup)
        except TelegramAPIError as exc:
            if "message is not modified" in exc.description.lower():
                return
            logger.warning("editMessageText xatosi (%s/%s): %s", chat_id, message_id, exc)

    def _safe_answer(self, cb_id: str, text: str = "", show_alert: bool = False) -> None:
        try:
            self.api.answer_callback_query(cb_id, text=text, show_alert=show_alert)
        except TelegramAPIError:
            pass

    def _can_manage_chat(self, user_id: int, chat: dict[str, Any]) -> bool:
        return self.is_admin(user_id) or chat.get("owner_id") == user_id

    # ---------- Keyboards ----------

    def _main_menu_kb(self, user_id: int) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = [
            [
                {"text": "👥 Guruhlarim", "callback_data": "my_groups"},
                {"text": "📢 Kanallarim", "callback_data": "my_channels"},
            ],
        ]
        if self.is_admin(user_id):
            rows.append([{"text": "🛠 Admin panel", "callback_data": "admin_panel"}])
        return {"inline_keyboard": rows}

    def _sub_kb(self, channel: str) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = []
        clean = channel.lstrip("@")
        tg_url = f"https://t.me/{clean}" if clean else ""
        added_tg = False
        for label, url in SOCIAL_LINKS:
            if "t.me/" in url and tg_url:
                rows.append([{"text": label, "url": tg_url}])
                added_tg = True
            else:
                rows.append([{"text": label, "url": url}])
        if not added_tg and tg_url:
            rows.insert(0, [{"text": "📢 Telegram kanal", "url": tg_url}])
        rows.append(
            [{"text": "✅ Tekshirish", "callback_data": "check_sub", "style": "success"}]
        )
        return {"inline_keyboard": rows}

    def _sub_text(self, channel: str) -> str:
        return (
            "🔔 <b>Botdan foydalanish uchun quyidagi sahifalarga obuna boʻling:</b>\n\n"
            f"• Telegram: <code>{_esc(channel)}</code>\n"
            "• YouTube: <code>@zohidjonturaqulov</code>\n"
            "• Instagram: <code>@zohidjon_20122012</code>\n\n"
            "Obuna boʻlgach, <b>«✅ Tekshirish»</b> tugmasini bosing 👇\n"
            "<i>(Eslatma: Telegram obunasi avtomatik tekshiriladi; YouTube va Instagram havola orqali ochiladi.)</i>"
        )

    def _chat_settings_kb(self, chat: dict[str, Any]) -> dict[str, Any]:
        cid = chat["chat_id"]
        active_label = "🟢 Faol (oʻchirish)" if chat["is_active"] else "🔴 Oʻchiq (yoqish)"
        mode_label = "🎲 Tasodifiy" if chat["mode"] == "random" else "🔁 Navbatma-navbat"
        big_label = "💥 Katta: Yoqilgan" if chat["is_big"] else "▫️ Katta: Oʻchirilgan"
        max_tokens = len(self.reaction_apis)
        count = min(int(chat.get("react_count") or 1), max_tokens)

        rows: list[list[dict[str, Any]]] = [
            [{"text": active_label, "callback_data": f"chat_toggle:{cid}"}],
            [
                {"text": "😀 Emojilarni sozlash", "callback_data": f"chat_emojis:{cid}"},
                {"text": mode_label, "callback_data": f"chat_mode:{cid}"},
            ],
            [
                {"text": f"🎯 Ehtimollik: {chat['chance']}%", "callback_data": f"chat_chance:{cid}"},
                {"text": big_label, "callback_data": f"chat_big:{cid}"},
            ],
        ]
        if max_tokens > 1:
            rows.append(
                [
                    {
                        "text": f"🔥 Reaksiya soni: {count}/{max_tokens}",
                        "callback_data": f"chat_count:{cid}",
                    }
                ]
            )
        active_contest = self.db.get_latest_active_contest(int(cid))
        if active_contest and active_contest.get("kind") == "random":
            rows.append(
                [
                    {
                        "text": f"🎲 Faol random (#{active_contest['id']})",
                        "callback_data": f"chat_random:{cid}",
                    }
                ]
            )
        rows.append(
            [
                {"text": "🗑 Oʻchirish", "callback_data": f"chat_del_ask:{cid}"},
                {"text": "⬅️ Kanallarim", "callback_data": "my_chats"},
            ]
        )
        return {"inline_keyboard": rows}

    def _emoji_menu_kb(self, chat_id: int) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = []
        preset_items = list(EMOJI_PRESETS.items())
        for i in range(0, len(preset_items), 2):
            pair = preset_items[i : i + 2]
            rows.append(
                [
                    {
                        "text": label,
                        "callback_data": f"chat_preset:{chat_id}:{key}",
                    }
                    for key, (label, _) in pair
                ]
            )
        rows.append(
            [
                {
                    "text": "✍️ Oʻz emojilarimni kiritish",
                    "callback_data": f"chat_custom_emoji:{chat_id}",
                }
            ]
        )
        rows.append([{"text": "⬅️ Orqaga", "callback_data": f"chat_open:{chat_id}"}])
        return {"inline_keyboard": rows}

    def _admin_kb(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [{"text": "📢 Xabar yuborish", "callback_data": "admin_broadcast"}],
                [
                    {"text": "👑 VIP boshqarish", "callback_data": "admin_vip"},
                    {"text": "📣 Majburiy kanal", "callback_data": "admin_req_ch"},
                ],
                [{"text": "🔄 Yangilash", "callback_data": "admin_panel"}],
                [{"text": "⬅️ Asosiy menyu", "callback_data": "main_menu"}],
            ]
        }

    # ---------- Screens ----------

    def _main_text(self, user_id: int, first_name: str) -> str:
        return (
            "👋 Salom! Men #reaksiya bosadigan botman "
            "kanal yoki guruhlarda reaksiya bosaman ✅"
        )

    def _chat_settings_text(self, chat: dict[str, Any]) -> str:
        chat_type = "Kanal" if chat.get("chat_type") == "channel" else "Guruh"
        status = "🟢 Faol" if chat["is_active"] else "🔴 Oʻchirilgan"
        mode = "Tasodifiy" if chat["mode"] == "random" else "Navbatma-navbat"
        emojis = " ".join(chat["emojis"])
        max_tokens = len(self.reaction_apis)
        count = min(int(chat.get("react_count") or 1), max_tokens)

        return (
            f"⚙️ <b>{chat_type} sozlamalari</b>\n\n"
            f"Nomi: {_format_chat_link(chat)}\n"
            f"ID: <code>{chat['chat_id']}</code>\n"
            f"Holat: {status}\n"
            f"Rejim: <b>{mode}</b>\n"
            f"Emojilar: {emojis}\n"
            f"Ehtimollik: <b>{chat['chance']}%</b>\n"
            f"Katta animatsiya: <b>{'Ha' if chat['is_big'] else 'Yoʻq'}</b>\n"
            f"Reaksiya soni (har postga): <b>{count}</b> (max {max_tokens})\n"
            f"Jami bosilgan reaksiyalar: <b>{chat['total_reactions']}</b>"
        )

    def _admin_text(self) -> str:
        stats = self.db.get_stats()
        req = self.get_required_channel() or "Oʻchirilgan"
        return (
            "🛠 <b>Admin panel</b>\n\n"
            f"👤 Foydalanuvchilar: <b>{stats['users']}</b>\n"
            f"👑 VIP foydalanuvchilar: <b>{stats['vip_users']}</b>\n"
            f"📢 Jami kanal/guruhlar: <b>{stats['chats']}</b> (faol: <b>{stats['active_chats']}</b>)\n"
            f"🔥 Jami reaksiyalar: <b>{stats['reactions']}</b>\n"
            f"📅 Oxirgi 24 soatda: <b>{stats['today_reactions']}</b>\n"
            f"🤖 Reaksiya bot tokenlari: <b>{len(self.reaction_apis)} ta</b>\n"
            f"📣 Majburiy kanal: <code>{_esc(req)}</code>"
        )

    # ---------- Reaction Logic ----------

    def _pick_emojis(self, chat: dict[str, Any], count: int) -> list[str]:
        emojis: list[str] = list(chat.get("emojis") or ["👍"])
        if not emojis:
            return []
        target = max(1, min(count, len(self.reaction_apis)))
        if target >= len(emojis):
            chosen = list(emojis)
            if chat.get("mode") == "random":
                random.shuffle(chosen)
            return chosen[:target]

        if chat.get("mode") == "sequential":
            start = self.db.advance_next_index(int(chat["chat_id"]), target, len(emojis))
            return [emojis[(start + i) % len(emojis)] for i in range(target)]

        return random.sample(emojis, target)

    def _process_reaction_task(self, chat: dict[str, Any], message_id: int) -> None:
        chat_id = int(chat["chat_id"])
        desired = int(chat.get("react_count") or 1)
        emojis = self._pick_emojis(chat, desired)
        if not emojis:
            return

        is_big = bool(chat.get("is_big"))
        applied: list[str] = []
        for api_client, emoji in zip(self.reaction_apis, emojis):
            try:
                api_client.set_message_reaction(
                    chat_id=chat_id,
                    message_id=message_id,
                    emoji=emoji,
                    is_big=is_big,
                )
                applied.append(emoji)
            except TelegramAPIError as exc:
                logger.warning(
                    "Reaksiya qo'yib bo'lmadi (chat=%s msg=%s emoji=%s): %s",
                    chat_id,
                    message_id,
                    emoji,
                    exc,
                )
                # Agar chat topilmasa yoki huquq olinib tashlangan bo'lsa logga yoziladi

        if applied:
            self.db.record_reaction(chat_id, message_id, applied)
            logger.info(
                "Reaksiya bosildi: chat=%s msg=%s emojis=%s",
                chat_id,
                message_id,
                " ".join(applied),
            )

    def _maybe_react(self, msg: dict[str, Any], is_channel_post: bool) -> None:
        chat_obj = msg.get("chat") or {}
        chat_id = chat_obj.get("id")
        message_id = msg.get("message_id")
        if not chat_id or not message_id:
            return

        # Xizmat xabarlariga reaksiya bosmaymiz
        service_keys = (
            "new_chat_members",
            "left_chat_member",
            "new_chat_title",
            "new_chat_photo",
            "delete_chat_photo",
            "pinned_message",
            "migrate_to_chat_id",
            "migrate_from_chat_id",
        )
        if any(k in msg for k in service_keys):
            return

        # Albom (media_group) bo'lsa faqat birinchi xabarga reaksiya bosamiz
        media_group_id = msg.get("media_group_id")
        if media_group_id and self._media_cache.seen_before(int(chat_id), str(media_group_id)):
            return

        chat = self.db.get_chat(int(chat_id))
        if not chat:
            # Agar bot allaqachon kanalda bo'lsa, default holatda ro'yxatga olib qo'yamiz
            chat = self.db.upsert_chat(
                chat_id=int(chat_id),
                owner_id=None,
                title=chat_obj.get("title") or "",
                username=chat_obj.get("username") or "",
                chat_type=chat_obj.get("type") or ("channel" if is_channel_post else "supergroup"),
            )
        elif not chat["is_active"]:
            return

        # Egasining /start faolligini tekshirish
        if not self.db.is_owner_active(chat.get("owner_id"), self.config.free_active_days):
            logger.debug("Chat %s egasi nofaol (free muddat tugagan).", chat_id)
            return

        # Ehtimollik tekshiruvi
        chance = int(chat.get("chance") or 100)
        if chance < 100 and random.randint(1, 100) > chance:
            return

        self._pool.submit(self._process_reaction_task, chat, int(message_id))

    # ---------- Entrypoint ----------

    def handle_update(self, update: dict[str, Any]) -> None:
        if "channel_post" in update:
            post = update["channel_post"]
            if self._is_slash_command(post):
                self._handle_chat_command(post, is_channel_post=True)
            else:
                self._maybe_react(post, is_channel_post=True)
        elif "my_chat_member" in update:
            self._handle_my_chat_member(update["my_chat_member"])
        elif "chat_member" in update:
            self._handle_chat_member_update(update["chat_member"])
        elif "callback_query" in update:
            self._handle_callback(update["callback_query"])
        elif "message" in update:
            msg = update["message"]
            chat_type = (msg.get("chat") or {}).get("type", "")
            if chat_type == "private":
                self._handle_private_message(msg)
            elif chat_type in ("group", "supergroup"):
                # Guruhda yozgan haqiqiy odamlarni /bor_odamlar uchun eslab qolamiz
                self._track_message_member(msg)
                if self._is_slash_command(msg):
                    self._handle_chat_command(msg, is_channel_post=False)
                else:
                    self._maybe_react(msg, is_channel_post=False)

    def _track_message_member(self, msg: dict[str, Any]) -> None:
        chat_id = (msg.get("chat") or {}).get("id")
        u = msg.get("from") or {}
        if not chat_id or not u or u.get("is_bot"):
            return
        uid = int(u.get("id", 0))
        if not uid:
            return
        full_name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
        self.db.record_known_member(int(chat_id), uid, full_name, u.get("username") or "")

    def _handle_chat_member_update(self, event: dict[str, Any]) -> None:
        chat_id = (event.get("chat") or {}).get("id")
        new_cm = event.get("new_chat_member") or {}
        u = new_cm.get("user") or {}
        if not chat_id or not u or u.get("is_bot"):
            return
        uid = int(u.get("id", 0))
        if not uid:
            return
        status = new_cm.get("status", "")
        if status in ("creator", "administrator", "member", "restricted"):
            full_name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
            self.db.record_known_member(int(chat_id), uid, full_name, u.get("username") or "")
        elif status in ("left", "kicked"):
            self.db.remove_known_member(int(chat_id), uid)

    # ---------- Channel / Group Slash Commands ----------

    def _is_slash_command(self, msg: dict[str, Any]) -> bool:
        text = (msg.get("text") or "").strip()
        return text.startswith("/") and len(text) > 1

    def _is_chat_admin_sender(self, chat_id: int, msg: dict[str, Any]) -> bool:
        # Anonim admin (kanal nomidan yozgan)
        sender_chat = msg.get("sender_chat") or {}
        if sender_chat.get("id") == chat_id:
            return True
        from_user = msg.get("from") or {}
        user_id = from_user.get("id")
        if not user_id:
            return False
        if self.is_admin(int(user_id)):
            return True
        try:
            member = self.api.get_chat_member(chat_id, int(user_id))
            return member.get("status") in ("creator", "administrator")
        except TelegramAPIError:
            return False

    def _ensure_chat_record(self, msg: dict[str, Any], is_channel_post: bool) -> dict[str, Any]:
        chat_obj = msg.get("chat") or {}
        chat_id = int(chat_obj["id"])
        chat = self.db.get_chat(chat_id)
        if not chat:
            chat = self.db.upsert_chat(
                chat_id=chat_id,
                owner_id=None,
                title=chat_obj.get("title") or f"Chat {chat_id}",
                username=chat_obj.get("username") or "",
                chat_type=chat_obj.get("type") or ("channel" if is_channel_post else "supergroup"),
            )
        return chat

    def _notify_admin_or_chat(
        self,
        chat: dict[str, Any],
        text: str,
        msg: dict[str, Any],
        is_channel_post: bool,
    ) -> None:
        """Barcha javoblarni to'g'ridan-to'g'ri kanal yoki guruhning o'ziga yuboradi."""
        self._safe_send(int(chat["chat_id"]), text)

    def _resolve_random_contest(
        self, contest_id: int, msg: dict[str, Any]
    ) -> dict[str, Any] | None:
        contest = self.db.get_contest(contest_id)
        if contest:
            return contest
        msg_chat_id = int((msg.get("chat") or {}).get("id") or 0)
        msg_id = int(msg.get("message_id") or 0)
        if msg_chat_id and msg_id:
            contest = self.db.get_contest_by_message(msg_chat_id, msg_id)
            if contest:
                return contest
        meta = _parse_active_random_post(msg)
        if meta is not None:
            chat_id, post_id, prize, winner_count = meta
            return self.db.restore_contest(
                contest_id=contest_id,
                chat_id=chat_id,
                message_id=post_id,
                prize=prize,
                winner_count=winner_count,
                kind="random",
            )
        return None

    def _is_random_manager(
        self, chat_id: int, chat: dict[str, Any] | None, user_id: int
    ) -> bool:
        if self.is_admin(user_id):
            return True
        if chat is not None and chat.get("owner_id") == user_id:
            return True
        try:
            member = self.api.get_chat_member(chat_id, user_id)
            return member.get("status") in ("creator", "administrator")
        except TelegramAPIError:
            return False

    def _format_random_participants_alert(
        self, participants: list[dict[str, Any]]
    ) -> str:
        count = len(participants)
        if count == 0:
            return "Hali hech kim qoʻshilmagan."

        header = f"👥 Qatnashchilar ({count} ta):\n"
        max_len = 200
        shown: list[str] = []
        current_len = len(header)

        for idx, p in enumerate(participants, start=1):
            uid = int(p["user_id"])
            p_uname = (p.get("username") or "").lstrip("@")
            name = (p.get("full_name") or "").strip()
            if p_uname:
                label = f"@{p_uname}"
            elif name:
                label = name[:24]
            else:
                label = str(uid)
            line = f"{idx}. {label}"
            remaining = count - idx
            suffix = f"\n…va yana {remaining} ta" if remaining > 0 else ""
            sep_len = 1 if shown else 0
            if current_len + sep_len + len(line) + len(suffix) > max_len:
                if not shown:
                    return (header + f"…jami {count} ta")[:max_len]
                left = count - len(shown)
                return (header + "\n".join(shown) + f"\n…va yana {left} ta")[:max_len]
            shown.append(line)
            current_len += sep_len + len(line)

        return (header + "\n".join(shown))[:max_len]

    def _format_random_participants_messages(
        self,
        contest: dict[str, Any],
        chat: dict[str, Any] | None,
        participants: list[dict[str, Any]],
    ) -> list[str]:
        chat_label = _format_chat_link(chat) if chat else f"<code>{contest['chat_id']}</code>"
        prize = _esc(contest.get("prize") or "")
        count = len(participants)
        header = (
            f"🎲 <b>#random #{contest['id']} qatnashchilari</b>\n"
            f"📣 Chat: {chat_label}\n"
            f"🎁 Yutuq: <i>{prize}</i>\n"
            f"👥 Jami qatnashchilar: <b>{count} ta</b>"
        )
        if not participants:
            return [header + "\n\nHali hech kim qoʻshilmagan."]

        lines = []
        for idx, p in enumerate(participants, start=1):
            uid = int(p["user_id"])
            name = _esc(p.get("full_name") or f"Foydalanuvchi {uid}")
            p_uname = (p.get("username") or "").lstrip("@")
            tag = f" (@{_esc(p_uname)})" if p_uname else ""
            lines.append(
                f'{idx}. <a href="tg://user?id={uid}">{name}</a>{tag} — <code>{uid}</code>'
            )

        messages: list[str] = []
        current = header + "\n\n"
        for line in lines:
            addition = line + "\n"
            if len(current) + len(addition) > 3800 and current != header + "\n\n":
                messages.append(current.rstrip())
                current = addition
            else:
                current += addition
        if current.strip():
            messages.append(current.rstrip())
        return messages

    def _random_post_text(
        self,
        contest: dict[str, Any],
        participant_count: int = 0,
        chat: dict[str, Any] | None = None,
        rolling_code: str | None = None,
    ) -> str:
        prize = _esc(contest["prize"])
        status = contest.get("status", "active")
        winners_n = int(contest.get("winner_count") or 1)
        uname = ((chat or {}).get("username") or "").lstrip("@")
        channel_ref = f"@{_esc(uname)}" if uname else _esc((chat or {}).get("title") or "kanal")

        if rolling_code is not None:
            return (
                "🎲 <b>#random Aylanmoqda...</b>\n\n"
                f"<blockquote>🎰 Raqam: <b>{rolling_code}</b></blockquote>\n"
                f"🎁 Yutuq: <i>{prize}</i>"
            )

        if status == "finished":
            winners: list[dict[str, Any]] = contest.get("winners") or []
            if not winners:
                winners_block = "😔 Qatnashchilar boʻlmagani uchun gʻolib tanlanmadi."
            else:
                lines = []
                for idx, w in enumerate(winners, start=1):
                    uid = int(w["user_id"])
                    name = _esc(w.get("full_name") or f"Foydalanuvchi {uid}")
                    w_uname = (w.get("username") or "").lstrip("@")
                    tag = f" (@{_esc(w_uname)})" if w_uname else ""
                    num = int(w.get("random_number", 0))
                    code_str = f" — <code>{num:04d}</code>" if num else ""
                    lines.append(
                        f"{idx}. <a href=\"tg://user?id={uid}\">{name}</a>{tag}{code_str}"
                    )
                winners_block = "🎉 <b>Random gʻolibi:</b>\n" + "\n".join(lines)
            return (
                "🏁 <b>#random Yakunlandi!</b>\n\n"
                f"🎁 Yutuq: <i>{prize}</i>\n\n"
                f"{winners_block}"
            )

        if status == "cancelled":
            return (
                "❌ <b>#random Bekor qilindi</b>\n\n"
                f"🎁 Yutuq: <i>{prize}</i>"
            )

        return (
            "🎲 <b>#random Boshlandi!</b>\n\n"
            f"<blockquote>❗ Randomda qatnashish uchun ({channel_ref}) ga obuna bo'lib, "
            "quyidagi <b>RANDOMGA QO'SHILISH</b> tugmasini bosing 👇</blockquote>\n\n"
            f"🎁 Yutuq: <i>{prize}</i>\n"
            f"🏆 Gʻoliblar soni: <b>{winners_n}</b>"
        )

    def _random_kb(self, contest_id: int, include_pick: bool = True) -> dict[str, Any]:
        """Kanal/guruhdagi random posti tugmalari."""
        rows: list[list[dict[str, Any]]] = []
        if include_pick:
            rows.append(
                [
                    {
                        "text": "🎲 RANDOMGA QO'SHILISH",
                        "callback_data": f"join_random:{contest_id}",
                        "style": "success",
                    }
                ]
            )
            rows.append(
                [
                    {
                        "text": "🎯 BITTASINI TANLASH (Admin)",
                        "callback_data": f"pick_random:{contest_id}",
                        "style": "primary",
                    }
                ]
            )
        rows.append(
            [
                {
                    "text": "👥 QATNASHCHILAR (Admin)",
                    "callback_data": f"random_participants:{contest_id}",
                }
            ]
        )
        return {"inline_keyboard": rows}

    def _random_admin_text(
        self,
        contest: dict[str, Any],
        chat: dict[str, Any] | None = None,
    ) -> str:
        chat_label = _format_chat_link(chat) if chat else f"<code>{contest['chat_id']}</code>"
        prize = _esc(contest.get("prize") or "")
        winners_n = int(contest.get("winner_count") or 1)
        if contest.get("status") == "finished":
            winners: list[dict[str, Any]] = contest.get("winners") or []
            if not winners:
                winners_block = "😔 Qatnashchilar boʻlmagani uchun gʻolib tanlanmadi."
            else:
                lines = []
                for idx, w in enumerate(winners, start=1):
                    uid = int(w["user_id"])
                    name = _esc(w.get("full_name") or f"Foydalanuvchi {uid}")
                    w_uname = (w.get("username") or "").lstrip("@")
                    tag = f" (@{_esc(w_uname)})" if w_uname else ""
                    num = int(w.get("random_number", 0))
                    code_str = f" — <code>{num:04d}</code>" if num else ""
                    lines.append(
                        f'{idx}. <a href="tg://user?id={uid}">{name}</a>{tag}{code_str}'
                    )
                winners_block = "🎉 <b>Gʻolib(lar):</b>\n" + "\n".join(lines)
            return (
                f"🏁 <b>#random #{contest['id']} yakunlandi</b>\n"
                f"📣 Chat: {chat_label}\n"
                f"🎁 Yutuq: <i>{prize}</i>\n\n"
                f"{winners_block}"
            )
        return (
            f"🔐 <b>#random #{contest['id']} boshqaruvi</b>\n"
            f"📣 Chat: {chat_label}\n"
            f"🎁 Yutuq: <i>{prize}</i>\n"
            f"🏆 Gʻoliblar soni: <b>{winners_n}</b>\n\n"
            "<i>Bu tugmalar faqat sizga (admin/egaga) koʻrinadi.</i>"
        )

    def _random_admin_kb(
        self, contest_id: int, include_pick: bool = True
    ) -> dict[str, Any]:
        """Faqat admin/ega DM siga yuboriladigan boshqaruv tugmalari."""
        rows: list[list[dict[str, Any]]] = []
        if include_pick:
            rows.append(
                [
                    {
                        "text": "🎯 BITTASINI TANLASH",
                        "callback_data": f"pick_random:{contest_id}",
                        "style": "primary",
                    }
                ]
            )
        rows.append(
            [
                {
                    "text": "👥 QATNASHCHILAR",
                    "callback_data": f"random_participants:{contest_id}",
                }
            ]
        )
        return {"inline_keyboard": rows}

    def _get_random_admin_recipients(
        self,
        chat_id: int,
        chat: dict[str, Any] | None,
        msg: dict[str, Any],
        is_channel_post: bool,
    ) -> list[int]:
        recipients: list[int] = []

        def _add(uid_raw: Any) -> None:
            if not uid_raw:
                return
            try:
                uid = int(uid_raw)
            except (TypeError, ValueError):
                return
            if uid > 0 and uid not in recipients:
                recipients.append(uid)

        if not is_channel_post:
            from_user = msg.get("from") or {}
            if not from_user.get("is_bot"):
                _add(from_user.get("id"))

        if chat is not None:
            _add(chat.get("owner_id"))

        try:
            admins = self.api.get_chat_administrators(chat_id)
            if isinstance(admins, list):
                for cm in admins:
                    u = (cm or {}).get("user") or {}
                    if not u.get("is_bot"):
                        _add(u.get("id"))
        except TelegramAPIError as exc:
            logger.debug("getChatAdministrators xatosi (chat=%s): %s", chat_id, exc)

        if not recipients:
            for admin_id in sorted(self.config.admin_ids):
                _add(admin_id)

        return recipients

    def _send_random_admin_panel(
        self,
        contest: dict[str, Any],
        chat: dict[str, Any] | None,
        recipient_id: int,
    ) -> dict[str, Any] | None:
        if not recipient_id:
            return None
        include_pick = contest.get("status", "active") == "active"
        return self._safe_send(
            recipient_id,
            self._random_admin_text(contest, chat=chat),
            reply_markup=self._random_admin_kb(int(contest["id"]), include_pick=include_pick),
        )

    def _run_random_pick(
        self,
        contest: dict[str, Any],
        chat: dict[str, Any] | None,
        animate: bool = True,
    ) -> list[dict[str, Any]]:
        contest_id = int(contest["id"])
        chat_id = int(contest["chat_id"])
        target_msg_id = int(contest.get("message_id") or 0)
        participants = self.db.get_contest_participants(contest_id)
        count = len(participants)
        winners_n = min(int(contest.get("winner_count") or 1), count)

        if animate and target_msg_id and count > 0:
            for _ in range(4):
                code = f"{random.randint(0, 9999):04d}"
                self._safe_edit(
                    chat_id,
                    target_msg_id,
                    self._random_post_text(contest, count, chat=chat, rolling_code=code),
                    reply_markup={"inline_keyboard": []},
                )
                time.sleep(0.45)

        chosen = random.sample(participants, winners_n) if winners_n > 0 else []
        winners: list[dict[str, Any]] = []
        for w in chosen:
            item = dict(w)
            item["random_number"] = random.randint(0, 9999)
            winners.append(item)

        finished = self.db.finish_contest(contest_id, winners, status="finished")
        final_text = self._random_post_text(
            finished, participant_count=count, chat=chat  # type: ignore[arg-type]
        )
        finished_kb = self._random_kb(contest_id, include_pick=False)
        if target_msg_id:
            self._safe_edit(
                chat_id,
                target_msg_id,
                final_text,
                reply_markup=finished_kb,
            )
        else:
            self._safe_send(chat_id, final_text, reply_markup=finished_kb)
        logger.info(
            "Random yakunlandi: chat=%s contest=%s participants=%d winners=%d",
            chat_id,
            contest_id,
            count,
            len(winners),
        )
        return winners

    def _contest_post_text(
        self,
        contest: dict[str, Any],
        participant_count: int = 0,
        chat: dict[str, Any] | None = None,
    ) -> str:
        prize = _esc(contest["prize"])
        status = contest.get("status", "active")
        uname = ((chat or {}).get("username") or "").lstrip("@")
        channel_ref = f"@{_esc(uname)}" if uname else _esc((chat or {}).get("title") or "kanal")

        if status == "finished":
            winners: list[dict[str, Any]] = contest.get("winners") or []
            if not winners:
                winners_block = "😔 Qatnashchilar boʻlmagani uchun gʻolib aniqlanmadi."
            else:
                lines = []
                for idx, w in enumerate(winners, start=1):
                    uid = int(w["user_id"])
                    name = _esc(w.get("full_name") or f"Foydalanuvchi {uid}")
                    w_uname = (w.get("username") or "").lstrip("@")
                    tag = f" (@{_esc(w_uname)})" if w_uname else ""
                    votes = int(w.get("votes") or 0)
                    lines.append(
                        f"{idx}. <a href=\"tg://user?id={uid}\">{name}</a>{tag} — <b>[{votes}]</b> ovoz"
                    )
                winners_block = "🏆 <b>Gʻolib(lar):</b>\n" + "\n".join(lines)
            return (
                "🏁 <b>#konkurs Yakunlandi</b>\n\n"
                f"🎁 Konkursga qo'yilgan yutuqlar <i>{prize}</i>\n"
                f"👥 Jami qatnashchilar: <b>{participant_count}</b>\n\n"
                f"{winners_block}"
            )

        if status == "cancelled":
            return (
                "❌ <b>#konkurs Bekor qilindi</b>\n\n"
                f"🎁 Konkursga qo'yilgan yutuqlar <i>{prize}</i>"
            )

        return (
            "🏆 #konkurs Boshlandi🥳\n\n"
            f"<blockquote>❗ Konkurs shartlari ({channel_ref}) shu kanalga obuna "
            "bo'lish va do'stlaringiz sizga ovoz berishini so'rashdan iborat.</blockquote>\n\n"
            f"🎁Konkursga qo'yilgan yutuqlar <i>{prize}</i>\n\n"
            "<blockquote>➕ Konkursga qo'shilish uchun quyidagi tugmani bosing 👇</blockquote>"
        )

    def _contest_join_kb(
        self,
        contest_id: int,
        participants: list[dict[str, Any]] | None = None,
        chat: dict[str, Any] | None = None,
        message_id: int = 0,
    ) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = []
        # Telegram limitiga mos ravishda eng ko'p ovoz olgan 50 ta qatnashchini tugma qilib chiqaramiz
        for p in (participants or [])[:50]:
            p_uid = int(p["user_id"])
            p_uname = (p.get("username") or "").lstrip("@")
            p_label = f"@{p_uname}" if p_uname else (p.get("full_name") or str(p_uid))
            votes = int(p.get("votes") or 0)
            rows.append(
                [
                    {
                        "text": f"{p_label} - [{votes}]",
                        "callback_data": f"vote_contest:{contest_id}:{p_uid}",
                    }
                ]
            )
        rows.append(
            [
                {
                    "text": "🏆 KONKURSGA QO'SHILISH ➕",
                    "callback_data": f"join_contest:{contest_id}",
                }
            ]
        )
        ch_uname = ((chat or {}).get("username") or "").lstrip("@")
        if ch_uname and message_id:
            rows.append(
                [
                    {
                        "text": "💬 Comment",
                        "url": f"https://t.me/{ch_uname}/{message_id}?comment=1",
                    }
                ]
            )
        return {"inline_keyboard": rows}

    def _handle_chat_command(self, msg: dict[str, Any], is_channel_post: bool) -> None:
        chat_obj = msg.get("chat") or {}
        chat_id = int(chat_obj.get("id", 0))
        msg_id = int(msg.get("message_id", 0))
        text = (msg.get("text") or "").strip()
        if not chat_id or not text:
            return

        # Guruhlarda faqat admin buyruq bera oladi
        if not is_channel_post and not self._is_chat_admin_sender(chat_id, msg):
            return

        parts = text.split(maxsplit=1)
        raw_cmd = parts[0].split("@")[0].lower()
        args = parts[1].strip() if len(parts) > 1 else ""

        chat = self._ensure_chat_record(msg, is_channel_post)

        # Buyruq postini tozalab tashlaymiz (kanal toza turishi uchun)
        if msg_id:
            self._safe_delete(chat_id, msg_id)

        if raw_cmd in ("/konkurs", "/koncurs", "/concurs", "/contest", "/giveaway"):
            winner_count, prize = parse_contest_args(args)
            contest = self.db.create_contest(
                chat_id=chat_id,
                prize=prize,
                winner_count=winner_count,
            )
            sent = self._safe_send(
                chat_id,
                self._contest_post_text(contest, participant_count=0, chat=chat),
                reply_markup=self._contest_join_kb(int(contest["id"]), [], chat=chat),
            )
            if sent and sent.get("message_id"):
                new_mid = int(sent["message_id"])
                self.db.set_contest_message_id(int(contest["id"]), new_mid)
                if (chat.get("username") or "").lstrip("@"):
                    self._safe_edit_markup(
                        chat_id,
                        new_mid,
                        reply_markup=self._contest_join_kb(
                            int(contest["id"]), [], chat=chat, message_id=new_mid
                        ),
                    )
                try:
                    self.api.set_message_reaction(chat_id, new_mid, "🎉", is_big=False)
                except TelegramAPIError:
                    pass
            logger.info(
                "Konkurs boshlandi: chat=%s contest=%s winners=%d",
                chat_id,
                contest["id"],
                winner_count,
            )
            return

        if raw_cmd in ("/random", "/rand"):
            winner_count, prize = parse_contest_args(args)
            contest = self.db.create_contest(
                chat_id=chat_id,
                prize=prize,
                winner_count=winner_count,
                kind="random",
            )
            sent = self._safe_send(
                chat_id,
                self._random_post_text(contest, chat=chat),
                reply_markup=self._random_kb(int(contest["id"])),
            )
            if sent and sent.get("message_id"):
                new_mid = int(sent["message_id"])
                self.db.set_contest_message_id(int(contest["id"]), new_mid)
                try:
                    self.api.set_message_reaction(chat_id, new_mid, "🎉", is_big=False)
                except TelegramAPIError:
                    pass
            # Admin/egaga DM da ham boshqaruv panelini yuboramiz (bazadan owner_id yo'qolsa ham topadi)
            for recipient_id in self._get_random_admin_recipients(
                chat_id, chat, msg, is_channel_post
            ):
                self._send_random_admin_panel(contest, chat, recipient_id)
            logger.info(
                "Random o'yini boshlandi: chat=%s contest=%s winners=%d",
                chat_id,
                contest["id"],
                winner_count,
            )
            return

        if raw_cmd in ("/yakunlash", "/golib", "/winner", "/finish", "/random_tanla"):
            contest = None
            if args.isdigit():
                candidate = self.db.get_contest(int(args))
                if candidate and int(candidate["chat_id"]) == chat_id and candidate["status"] == "active":
                    contest = candidate
            else:
                contest = self.db.get_latest_active_contest(chat_id)

            if not contest:
                self._notify_admin_or_chat(
                    chat,
                    f"ℹ️ {_format_chat_link(chat)} da hozir faol konkurs yoʻq.",
                    msg,
                    is_channel_post,
                )
                return

            if contest.get("kind") == "random":
                self._run_random_pick(contest, chat=chat, animate=True)
                return

            participants = self.db.get_contest_participants(int(contest["id"]))
            count = len(participants)
            winners_n = min(int(contest["winner_count"]), count)
            has_votes = any(int(p.get("votes") or 0) > 0 for p in participants)
            if has_votes:
                # get_contest_participants allaqachon ovoz bo'yicha kamayish tartibida saralangan
                winners = participants[:winners_n]
            else:
                winners = random.sample(participants, winners_n) if winners_n > 0 else []
            finished = self.db.finish_contest(int(contest["id"]), winners, status="finished")
            final_text = self._contest_post_text(
                finished, participant_count=count, chat=chat  # type: ignore[arg-type]
            )

            if contest.get("message_id"):
                self._safe_edit(
                    chat_id,
                    int(contest["message_id"]),
                    final_text,
                    reply_markup={"inline_keyboard": []},
                )
            self._safe_send(chat_id, final_text)
            logger.info(
                "Konkurs yakunlandi: chat=%s contest=%s participants=%d winners=%d",
                chat_id,
                contest["id"],
                count,
                len(winners),
            )
            return

        if raw_cmd in ("/bekor", "/cancel_contest"):
            contest = self.db.get_latest_active_contest(chat_id)
            if not contest:
                self._notify_admin_or_chat(
                    chat,
                    f"ℹ️ {_format_chat_link(chat)} da bekor qilinadigan faol konkurs yoʻq.",
                    msg,
                    is_channel_post,
                )
                return
            cancelled = self.db.finish_contest(int(contest["id"]), [], status="cancelled")
            if contest.get("message_id"):
                self._safe_edit(
                    chat_id,
                    int(contest["message_id"]),
                    self._contest_post_text(cancelled, 0),  # type: ignore[arg-type]
                    reply_markup={"inline_keyboard": []},
                )
            self._notify_admin_or_chat(
                chat,
                f"❌ {_format_chat_link(chat)} dagi #{contest['id']} konkurs bekor qilindi.",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd in ("/ishtirokchilar", "/kstat"):
            contest = self.db.get_latest_active_contest(chat_id)
            if not contest:
                self._notify_admin_or_chat(
                    chat,
                    f"ℹ️ {_format_chat_link(chat)} da faol konkurs yoʻq.",
                    msg,
                    is_channel_post,
                )
                return
            if contest.get("kind") == "random":
                participants = self.db.get_contest_participants(int(contest["id"]))
                messages = self._format_random_participants_messages(contest, chat, participants)
                recipient_id = 0
                if not is_channel_post and (msg.get("from") or {}).get("id"):
                    recipient_id = int(msg["from"]["id"])
                elif chat.get("owner_id"):
                    recipient_id = int(chat["owner_id"])
                if recipient_id:
                    for part in messages:
                        if self._safe_send(recipient_id, part) is None:
                            break
                return
            count = self.db.count_contest_participants(int(contest["id"]))
            self._notify_admin_or_chat(
                chat,
                f"📊 <b>Faol konkurs #{contest['id']}</b> ({_format_chat_link(chat)})\n"
                f"🎁 Sovrin: <b>{_esc(contest['prize'])}</b>\n"
                f"🏆 Gʻoliblar soni: <b>{contest['winner_count']}</b>\n"
                f"👥 Hozircha qatnashchilar: <b>{count}</b>",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd in ("/reaksiya", "/reaction", "/emoji"):
            emojis, unknown = parse_reaction_emojis(args)
            if not emojis:
                self._notify_admin_or_chat(
                    chat,
                    "❌ Emoji kiriting! Masalan: <code>/reaksiya 🔥 ❤ 👍 🎉</code>",
                    msg,
                    is_channel_post,
                )
                return
            self.db.update_chat(chat_id, emojis=emojis, next_index=0)
            note = f"\n⚠️ Eʼtiborsiz: <code>{_esc(' '.join(unknown))}</code>" if unknown else ""
            self._notify_admin_or_chat(
                chat,
                f"✅ {_format_chat_link(chat)} emojilari yangilandi: {' '.join(emojis)}{note}",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd == "/rejim":
            new_mode = "sequential" if chat["mode"] == "random" else "random"
            self.db.update_chat(chat_id, mode=new_mode)
            label = "Tasodifiy" if new_mode == "random" else "Navbatma-navbat"
            self._notify_admin_or_chat(
                chat,
                f"🔁 {_format_chat_link(chat)} rejimi: <b>{label}</b>",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd == "/katta":
            new_big = 0 if chat["is_big"] else 1
            self.db.update_chat(chat_id, is_big=new_big)
            self._notify_admin_or_chat(
                chat,
                f"💥 {_format_chat_link(chat)} katta reaksiya: <b>{'Yoqildi' if new_big else 'Oʻchirildi'}</b>",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd in ("/yoqish", "/on"):
            self.db.update_chat(chat_id, is_active=1)
            self._notify_admin_or_chat(
                chat,
                f"🟢 {_format_chat_link(chat)} da avto-reaksiya <b>yoqildi</b>.",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd in ("/ochirish", "/off"):
            self.db.update_chat(chat_id, is_active=0)
            self._notify_admin_or_chat(
                chat,
                f"🔴 {_format_chat_link(chat)} da avto-reaksiya <b>oʻchirildi</b>.",
                msg,
                is_channel_post,
            )
            return

        if raw_cmd in ("/holat", "/status"):
            updated = self.db.get_chat(chat_id) or chat
            self._notify_admin_or_chat(
                chat,
                self._chat_settings_text(updated),
                msg,
                is_channel_post,
            )
            return

        if raw_cmd in ("/komandalar", "/commands", "/yordam", "/help"):
            self._notify_admin_or_chat(
                chat,
                f"📣 {_format_chat_link(chat)}\n\n{CHANNEL_COMMANDS_TEXT}",
                msg,
                is_channel_post,
            )
            return

        # Noma'lum / buyruq bo'lsa qo'llanma yuborib bezovta qilmaymiz (jim o'tkazib yuboramiz)
        logger.debug("Noma'lum buyruq e'tiborsiz qoldirildi: chat=%s cmd=%s", chat_id, raw_cmd)

    # ---------- Membership Changes ----------

    def _handle_my_chat_member(self, event: dict[str, Any]) -> None:
        chat = event.get("chat") or {}
        chat_id = chat.get("id")
        chat_type = chat.get("type", "")
        if not chat_id or chat_type == "private":
            return

        actor = event.get("from") or {}
        actor_id = actor.get("id")
        if actor_id:
            self.db.upsert_user(
                int(actor_id),
                full_name=f"{actor.get('first_name', '')} {actor.get('last_name', '')}".strip(),
                username=actor.get("username") or "",
            )

        new_status = (event.get("new_chat_member") or {}).get("status", "")
        title = chat.get("title") or f"Chat {chat_id}"
        username = chat.get("username") or ""

        if new_status in ("administrator", "member"):
            existing = self.db.get_chat(int(chat_id))
            if (
                existing is None
                and actor_id
                and not self.is_admin(int(actor_id))
                and not self.db.is_user_vip(int(actor_id))
                and self.db.count_user_chats(int(actor_id)) >= self.config.free_max_chats
            ):
                self._safe_send(
                    int(actor_id),
                    f"⚠️ Bepul tarifda maksimal <b>{self.config.free_max_chats}</b> ta "
                    "kanal/guruh ulash mumkin.\n"
                    f"«{_esc(title)}» ni ulash uchun avval eski kanallardan birini oʻchiring.",
                )
                return

            saved = self.db.upsert_chat(
                chat_id=int(chat_id),
                owner_id=int(actor_id) if actor_id else None,
                title=title,
                username=username,
                chat_type=chat_type,
            )
            self.db.update_chat(int(chat_id), is_active=1)
            saved["is_active"] = 1

            if actor_id:
                warn = ""
                if chat_type == "channel" and new_status != "administrator":
                    warn = (
                        "\n\n⚠️ <i>Muhim: kanalda reaksiya bosish uchun botga "
                        "<b>Administrator</b> huquqini bering!</i>"
                    )
                self._safe_send(
                    int(actor_id),
                    f"✅ {_format_chat_link(saved)} muvaffaqiyatli ulandi!{warn}\n\n"
                    + self._chat_settings_text(saved),
                    reply_markup=self._chat_settings_kb(saved),
                )
        elif new_status in ("left", "kicked"):
            self.db.update_chat(int(chat_id), is_active=0)
            if actor_id:
                self._safe_send(
                    int(actor_id),
                    f"ℹ️ Bot <b>{_esc(title)}</b> dan chiqarildi va avtomatik reaksiyalar toʻxtatildi.",
                )

    # ---------- Private Messages ----------

    def _handle_private_message(self, msg: dict[str, Any]) -> None:
        from_user = msg.get("from") or {}
        user_id = int(from_user.get("id", 0))
        if not user_id:
            return
        first_name = from_user.get("first_name") or "doʻst"
        full_name = f"{first_name} {from_user.get('last_name', '')}".strip()
        username = from_user.get("username") or ""
        text = (msg.get("text") or "").strip()

        # /start bo'lsa bepul muddatni yangilaymiz
        touch_start = text.startswith("/start")
        user = self.db.upsert_user(
            user_id, full_name=full_name, username=username, touch_start=touch_start
        )

        # Majburiy obuna tekshiruvi
        if not self.is_subscribed(user_id):
            req_ch = self.get_required_channel()
            self._safe_send(
                user_id,
                self._sub_text(req_ch),
                reply_markup=self._sub_kb(req_ch),
            )
            return

        # Buyruqlar pending holatni bekor qiladi
        if text.startswith("/"):
            self.db.set_pending(user_id, "", None)
            cmd = text.split()[0].split("@")[0].lower()
            if cmd == "/start":
                self._safe_send(
                    user_id,
                    self._main_text(user_id, first_name),
                    reply_markup=self._main_menu_kb(user_id),
                )
            elif cmd == "/help":
                self._send_help(user_id)
            elif cmd == "/channels":
                self._send_user_chats(user_id)
            elif cmd == "/stats":
                self._send_user_stats(user_id)
            elif cmd == "/cancel":
                self._safe_send(
                    user_id,
                    "Amal bekor qilindi.",
                    reply_markup=self._main_menu_kb(user_id),
                )
            elif cmd == "/admin" and self.is_admin(user_id):
                self._safe_send(
                    user_id,
                    self._admin_text(),
                    reply_markup=self._admin_kb(),
                )
            return

        pending = user.get("pending_action") or ""
        pending_chat_id = user.get("pending_chat_id")

        if pending == "custom_emoji" and pending_chat_id:
            self._process_custom_emoji_input(user_id, int(pending_chat_id), text)
        elif pending == "link_chat":
            self._process_link_chat_input(user_id, msg)
        elif pending == "admin_broadcast" and self.is_admin(user_id):
            self._process_broadcast_input(user_id, text)
        elif pending == "admin_vip" and self.is_admin(user_id):
            self._process_vip_input(user_id, text)
        elif pending == "admin_req_ch" and self.is_admin(user_id):
            self._process_req_channel_input(user_id, text)
        else:
            self._safe_send(
                user_id,
                self._main_text(user_id, first_name),
                reply_markup=self._main_menu_kb(user_id),
            )

    def _process_custom_emoji_input(self, user_id: int, chat_id: int, text: str) -> None:
        chat = self.db.get_chat(chat_id)
        if not chat or not self._can_manage_chat(user_id, chat):
            self.db.set_pending(user_id, "", None)
            self._safe_send(user_id, "Bu kanal topilmadi yoki ruxsat yoʻq.")
            return

        emojis, unknown = parse_reaction_emojis(text)
        if not emojis:
            self._safe_send(
                user_id,
                "❌ Telegram reaksiya sifatida qoʻllab-quvvatlaydigan emoji topilmadi.\n"
                "Masalan: <code>🔥 ❤ 👍 🎉 👏</code>\n"
                "Bekor qilish uchun /cancel yuboring.",
            )
            return

        self.db.set_pending(user_id, "", None)
        updated = self.db.update_chat(chat_id, emojis=emojis, next_index=0)
        note = ""
        if unknown:
            note = f"\n⚠️ Eʼtiborsiz qoldirildi (qoʻllab-quvvatlanmaydi): <code>{_esc(' '.join(unknown))}</code>"
        self._safe_send(
            user_id,
            f"✅ Emojilar yangilandi: {' '.join(emojis)}{note}\n\n"
            + self._chat_settings_text(updated),  # type: ignore[arg-type]
            reply_markup=self._chat_settings_kb(updated),  # type: ignore[arg-type]
        )

    def _process_link_chat_input(self, user_id: int, msg: dict[str, Any]) -> None:
        # Forward qilingan kanal postini yoki @username ni qabul qilamiz
        target: int | str | None = None
        fwd_origin = msg.get("forward_origin") or {}
        if fwd_origin.get("type") == "channel" and isinstance(fwd_origin.get("chat"), dict):
            target = int(fwd_origin["chat"]["id"])
        elif isinstance(msg.get("forward_from_chat"), dict):
            target = int(msg["forward_from_chat"]["id"])
        else:
            raw = (msg.get("text") or "").strip()
            match = re.search(r"(?:https?://t\.me/)?(@?[A-Za-z0-9_]{4,}|-100\d+)", raw)
            if match:
                token = match.group(1)
                if token.lstrip("-").isdigit():
                    target = int(token)
                else:
                    target = token if token.startswith("@") else f"@{token}"

        if target is None:
            self._safe_send(
                user_id,
                "❌ Kanal aniqlanmadi. Kanaldan bitta postni forward qiling yoki "
                "<code>@kanal_nomi</code> yuboring.\nBekor qilish: /cancel",
            )
            return

        try:
            chat_info = self.api.get_chat(target)
        except TelegramAPIError as exc:
            self._safe_send(
                user_id,
                f"❌ Kanal topilmadi yoki bot hali qoʻshilmagan.\nXato: <code>{_esc(exc.description)}</code>",
            )
            return

        cid = int(chat_info["id"])
        # Foydalanuvchi admin ekanini tekshiramiz
        if not self.is_admin(user_id):
            try:
                member = self.api.get_chat_member(cid, user_id)
                if member.get("status") not in ("creator", "administrator"):
                    self._safe_send(
                        user_id,
                        "⛔ Siz bu kanal/guruhning administratori emassiz.",
                    )
                    return
            except TelegramAPIError:
                self._safe_send(
                    user_id,
                    "⚠️ Bot bu kanalda admin emas. Avval botni kanalga admin qilib qoʻshing!",
                )
                return

        if (
            self.db.get_chat(cid) is None
            and not self.is_admin(user_id)
            and not self.db.is_user_vip(user_id)
            and self.db.count_user_chats(user_id) >= self.config.free_max_chats
        ):
            self.db.set_pending(user_id, "", None)
            self._safe_send(
                user_id,
                f"⚠️ Bepul tarifda maksimal <b>{self.config.free_max_chats}</b> ta kanal ulash mumkin.",
            )
            return

        self.db.set_pending(user_id, "", None)
        saved = self.db.upsert_chat(
            chat_id=cid,
            owner_id=user_id,
            title=chat_info.get("title") or f"Chat {cid}",
            username=chat_info.get("username") or "",
            chat_type=chat_info.get("type") or "channel",
        )
        self.db.update_chat(cid, is_active=1)
        saved["is_active"] = 1
        self._safe_send(
            user_id,
            f"✅ {_format_chat_link(saved)} ulandi!\n\n" + self._chat_settings_text(saved),
            reply_markup=self._chat_settings_kb(saved),
        )

    def _process_broadcast_input(self, admin_id: int, text: str) -> None:
        if not text:
            self._safe_send(admin_id, "Boʻsh xabar yuborib boʻlmaydi. /cancel — bekor qilish.")
            return
        self.db.set_pending(admin_id, "", None)
        user_ids = self.db.get_all_user_ids()
        sent = 0
        failed = 0
        for uid in user_ids:
            try:
                self.api.send_message(uid, text)
                sent += 1
            except TelegramAPIError:
                failed += 1
            if (sent + failed) % 25 == 0:
                time.sleep(0.5)
        self._safe_send(
            admin_id,
            f"📢 Xabar yuborish yakunlandi.\n✅ Yetkazildi: <b>{sent}</b>\n❌ Xato: <b>{failed}</b>",
            reply_markup=self._admin_kb(),
        )

    def _process_vip_input(self, admin_id: int, text: str) -> None:
        parts = text.split()
        if len(parts) < 2:
            self._safe_send(
                admin_id,
                "Notoʻgʻri format. Namuna:\n"
                "<code>123456789 30</code> (30 kun)\n"
                "<code>123456789 forever</code> (cheksiz)\n"
                "<code>123456789 0</code> (VIP olib tashlash)",
            )
            return
        try:
            target_id = int(parts[0])
        except ValueError:
            self._safe_send(admin_id, "❌ Foydalanuvchi ID raqam boʻlishi kerak.")
            return

        arg = parts[1].lower()
        if arg in ("forever", "inf", "cheksiz"):
            self.db.set_vip(target_id, None)
            msg = f"👑 <code>{target_id}</code> ga <b>cheksiz VIP</b> berildi."
        else:
            try:
                days = int(arg)
                if days < 0:
                    raise ValueError
            except ValueError:
                self._safe_send(admin_id, "❌ Kun soni musbat raqam yoki 0 boʻlsin.")
                return
            self.db.set_vip(target_id, days)
            if days == 0:
                msg = f"🗑 <code>{target_id}</code> dan VIP olib tashlandi."
            else:
                msg = f"👑 <code>{target_id}</code> ga <b>{days} kunlik VIP</b> berildi."

        self.db.set_pending(admin_id, "", None)
        self._safe_send(admin_id, msg, reply_markup=self._admin_kb())

    def _process_req_channel_input(self, admin_id: int, text: str) -> None:
        val = text.strip()
        if val.lower() in ("off", "none", "o'chir", "ochir", "-"):
            self.db.set_setting("required_channel", "")
            msg = "✅ Majburiy obuna oʻchirildi."
        else:
            if not val.startswith("@") and not val.lstrip("-").isdigit():
                val = f"@{val}"
            self.db.set_setting("required_channel", val)
            msg = f"✅ Majburiy obuna kanali oʻrnatildi: <code>{_esc(val)}</code>"
        self.db.set_pending(admin_id, "", None)
        self._safe_send(admin_id, msg, reply_markup=self._admin_kb())

    # ---------- Info Screens ----------

    def _send_help(self, chat_id: int, edit_msg_id: int | None = None) -> None:
        kb = _guide_copy_kb(back_cb="main_menu", include_link=False)
        if edit_msg_id:
            self._safe_edit(chat_id, edit_msg_id, GUIDE_TEXT, reply_markup=kb)
        else:
            self._safe_send(chat_id, GUIDE_TEXT, reply_markup=kb)

    def _send_user_chats(
        self,
        user_id: int,
        edit_msg_id: int | None = None,
        kind: str = "all",
    ) -> None:
        if kind == "groups":
            chats = self.db.list_user_chats(user_id, ("group", "supergroup"))
            header = "👥 <b>Guruhlaringiz ro'yxati</b>"
            subtitle = "Guruhingizni tanlab reaksiyalarni sozlang."
            add_label = "➕ Guruh qo'shish"
            del_label = "🗑 Guruhni o'chirish"
            guide_label = "📄 Guruh ulash qo'llanmasi"
            guide_cb = "link_guide:groups"
            del_cb = "delete_chat_menu:groups"
            add_url = (
                f"https://t.me/{self.bot_username}?startgroup&admin=manage_chat"
                if self.bot_username
                else ""
            )
        elif kind == "channels":
            chats = self.db.list_user_chats(user_id, ("channel",))
            header = "📢 <b>Kanallaringiz ro'yxati</b>"
            subtitle = "Kanalingizni tanlab reaksiyalarni sozlang."
            add_label = "➕ Kanal qo'shish"
            del_label = "🗑 Kanalni o'chirish"
            guide_label = "📄 Kanal ulash qo'llanmasi"
            guide_cb = "link_guide:channels"
            del_cb = "delete_chat_menu:channels"
            add_url = (
                f"https://t.me/{self.bot_username}"
                "?startchannel&admin=post_messages+edit_messages+delete_messages"
                if self.bot_username
                else ""
            )
        else:
            chats = self.db.list_user_chats(user_id)
            header = "📢 <b>Kanallaringiz va guruhlaringiz</b>"
            subtitle = "Tanlab reaksiyalarni sozlang."
            add_label = "➕ Kanal qo'shish"
            del_label = "🗑 Kanalni o'chirish"
            guide_label = "📄 Kanal ulash qo'llanmasi"
            guide_cb = "link_guide:channels"
            del_cb = "delete_chat_menu:all"
            add_url = (
                f"https://t.me/{self.bot_username}"
                "?startchannel&admin=post_messages+edit_messages+delete_messages"
                if self.bot_username
                else ""
            )

        active_count = sum(1 for c in chats if c["is_active"])
        text = f"{header}\n\n{subtitle}\n\n✅ Faol: <b>{active_count} ta</b>"

        rows: list[list[dict[str, Any]]] = []
        for ch in chats:
            icon = "✅" if ch["is_active"] else "🔴"
            uname = (ch.get("username") or "").lstrip("@")
            label = f"@{uname}" if uname else (ch.get("title") or str(ch["chat_id"]))
            role = "Ega" if ch.get("owner_id") == user_id else "Admin"
            rows.append(
                [
                    {
                        "text": f"{icon} {label} · {role}",
                        "callback_data": f"chat_open:{ch['chat_id']}",
                    }
                ]
            )

        if add_url:
            rows.append([{"text": add_label, "url": add_url}])
        else:
            rows.append([{"text": add_label, "callback_data": "link_chat"}])
        rows.append([{"text": del_label, "callback_data": del_cb}])
        rows.append([{"text": guide_label, "callback_data": guide_cb}])
        rows.append([{"text": "↩️ Orqaga", "callback_data": "main_menu"}])
        kb = {"inline_keyboard": rows}

        if edit_msg_id:
            self._safe_edit(user_id, edit_msg_id, text, reply_markup=kb)
        else:
            self._safe_send(user_id, text, reply_markup=kb)

    def _send_delete_chat_menu(self, user_id: int, msg_id: int, kind: str) -> None:
        if kind == "groups":
            chats = self.db.list_user_chats(user_id, ("group", "supergroup"))
            title = "Guruhni o'chirish"
            back_cb = "my_groups"
        elif kind == "channels":
            chats = self.db.list_user_chats(user_id, ("channel",))
            title = "Kanalni o'chirish"
            back_cb = "my_channels"
        else:
            chats = self.db.list_user_chats(user_id)
            title = "Kanal / guruhni o'chirish"
            back_cb = "my_chats"

        if not chats:
            self._safe_edit(
                user_id,
                msg_id,
                f"🗑 <b>{title}</b>\n\nOʻchirish uchun ulangan chat yoʻq.",
                reply_markup={"inline_keyboard": [[{"text": "↩️ Orqaga", "callback_data": back_cb}]]},
            )
            return

        rows: list[list[dict[str, Any]]] = []
        for ch in chats:
            uname = (ch.get("username") or "").lstrip("@")
            label = f"@{uname}" if uname else (ch.get("title") or str(ch["chat_id"]))
            rows.append([{"text": f"🗑 {label}", "callback_data": f"chat_del_ask:{ch['chat_id']}"}])
        rows.append([{"text": "↩️ Orqaga", "callback_data": back_cb}])
        self._safe_edit(
            user_id,
            msg_id,
            f"🗑 <b>{title}</b>\n\nOʻchirmoqchi boʻlgan chatni tanlang:",
            reply_markup={"inline_keyboard": rows},
        )

    def _send_link_guide(self, user_id: int, msg_id: int, kind: str) -> None:
        back_cb = "my_groups" if kind == "groups" else "my_channels"
        self._safe_edit(
            user_id,
            msg_id,
            GUIDE_TEXT,
            reply_markup=_guide_copy_kb(back_cb=back_cb, include_link=True),
        )

    def _send_user_stats(self, user_id: int, edit_msg_id: int | None = None) -> None:
        user = self.db.get_user(user_id) or {}
        chats = self.db.list_user_chats(user_id)
        channels_cnt = sum(1 for c in chats if c.get("chat_type") == "channel")
        groups_cnt = len(chats) - channels_cnt
        total = sum(int(c["total_reactions"]) for c in chats)
        contests_cnt = self.db.count_user_contests(user_id)
        is_vip = self.db.is_user_vip(user_id)
        vip_until = int(user.get("vip_until") or 0)
        if is_vip and vip_until == 0:
            tarif = "👑 VIP (cheksiz)"
        elif is_vip:
            days_left = max(1, (vip_until - int(time.time()) + 86399) // 86400)
            tarif = f"👑 VIP ({days_left} kun qoldi)"
        else:
            tarif = "🆓 Bepul"

        text = (
            "👤 <b>Profilim</b>\n\n"
            f"🆔 ID: <code>{user_id}</code>\n"
            f"👤 Ism: <b>{_esc(user.get('full_name') or 'Foydalanuvchi')}</b>\n"
            f"🎟 Tarif: {tarif}\n"
            f"📢 Kanallar: <b>{channels_cnt}</b> | 👥 Guruhlar: <b>{groups_cnt}</b>\n"
            f"🔥 Jami bosilgan reaksiyalar: <b>{total}</b>\n"
            f"🎉 Oʻtkazilgan konkurslar: <b>{contests_cnt}</b>"
        )
        kb = {
            "inline_keyboard": [
                [{"text": "↩️ Orqaga", "callback_data": "main_menu"}],
            ]
        }
        if edit_msg_id:
            self._safe_edit(user_id, edit_msg_id, text, reply_markup=kb)
        else:
            self._safe_send(user_id, text, reply_markup=kb)

    def _send_reaction_ai(self, user_id: int, msg_id: int) -> None:
        rows: list[list[dict[str, Any]]] = []
        for key, (label, emojis) in AI_EMOJI_THEMES.items():
            rows.append(
                [
                    {
                        "text": f"{label}  ({' '.join(emojis[:3])})",
                        "callback_data": f"ai_theme:{key}",
                    }
                ]
            )
        rows.append([{"text": "⬅️ Asosiy menyu", "callback_data": "main_menu"}])
        self._safe_edit(
            user_id,
            msg_id,
            "🤖 <b>Reaksiya AI</b>\n\n"
            "Kanal yoki guruhingiz yoʻnalishini tanlang — bot eng mos "
            "reaksiya emojilar toʻplamini darhol qoʻllab beradi:",
            reply_markup={"inline_keyboard": rows},
        )

    def _send_edit_reactions(self, user_id: int, msg_id: int) -> None:
        chats = self.db.list_user_chats(user_id)
        rows: list[list[dict[str, Any]]] = []
        if not chats:
            text = (
                "✏️ <b>Reaksiyalarni oʻzgartirish</b>\n\n"
                "Sizda hali ulangan kanal yoki guruh yoʻq. Avval botni admin qilib qoʻshing."
            )
            rows.append([{"text": "🔗 Qoʻlda ulash", "callback_data": "link_chat"}])
        else:
            text = (
                "✏️ <b>Reaksiyalarni oʻzgartirish</b>\n\n"
                "Emojilarini oʻzgartirmoqchi boʻlgan kanal yoki guruhni tanlang:"
            )
            for ch in chats:
                rows.append(
                    [
                        {
                            "text": f"{ch['title']} — {' '.join(ch['emojis'][:4])}",
                            "callback_data": f"chat_emojis:{ch['chat_id']}",
                        }
                    ]
                )
        rows.append([{"text": "⬅️ Asosiy menyu", "callback_data": "main_menu"}])
        self._safe_edit(user_id, msg_id, text, reply_markup={"inline_keyboard": rows})

    # ---------- Callbacks ----------

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb.get("id", ""))
        from_user = cb.get("from") or {}
        user_id = int(from_user.get("id", 0))
        first_name = from_user.get("first_name") or "doʻst"
        data = str(cb.get("data") or "")
        msg = cb.get("message") or {}
        msg_id = int(msg.get("message_id", 0))

        self.db.upsert_user(
            user_id,
            full_name=f"{first_name} {from_user.get('last_name', '')}".strip(),
            username=from_user.get("username") or "",
        )

        if data.startswith("join_contest:"):
            self._handle_join_contest(cb_id, from_user, msg, data)
            return

        if data.startswith("vote_contest:"):
            self._handle_vote_contest(cb_id, from_user, msg, data)
            return

        if data.startswith("join_random:"):
            self._handle_join_random(cb_id, from_user, msg, data)
            return

        if data.startswith("pick_random:"):
            self._handle_pick_random(cb_id, from_user, msg, data)
            return

        if data.startswith("random_participants:"):
            self._handle_random_participants(cb_id, from_user, msg, data)
            return

        if data == "check_sub":
            if self.is_subscribed(user_id):
                self._safe_answer(cb_id, "✅ Obuna tasdiqlandi!")
                self._safe_edit(
                    user_id,
                    msg_id,
                    self._main_text(user_id, first_name),
                    reply_markup=self._main_menu_kb(user_id),
                )
            else:
                self._safe_answer(cb_id, "Avval kanalga obuna boʻling!", show_alert=True)
            return

        if not self.is_subscribed(user_id):
            req_ch = self.get_required_channel()
            self._safe_answer(cb_id, "Avval kanalga obuna boʻling!", show_alert=True)
            self._safe_edit(
                user_id,
                msg_id,
                self._sub_text(req_ch),
                reply_markup=self._sub_kb(req_ch),
            )
            return

        if data == "main_menu":
            self.db.set_pending(user_id, "", None)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                self._main_text(user_id, first_name),
                reply_markup=self._main_menu_kb(user_id),
            )
        elif data == "my_chats":
            self._safe_answer(cb_id)
            self._send_user_chats(user_id, edit_msg_id=msg_id, kind="all")
        elif data == "my_channels":
            self._safe_answer(cb_id)
            self._send_user_chats(user_id, edit_msg_id=msg_id, kind="channels")
        elif data == "my_groups":
            self._safe_answer(cb_id)
            self._send_user_chats(user_id, edit_msg_id=msg_id, kind="groups")
        elif data.startswith("delete_chat_menu:"):
            self._safe_answer(cb_id)
            kind = data.split(":", 1)[1]
            self._send_delete_chat_menu(user_id, msg_id, kind)
        elif data.startswith("link_guide:"):
            self._safe_answer(cb_id)
            kind = data.split(":", 1)[1]
            self._send_link_guide(user_id, msg_id, kind)
        elif data == "reaction_ai":
            self._safe_answer(cb_id)
            self._send_reaction_ai(user_id, msg_id)
        elif data.startswith("ai_theme:"):
            theme_key = data.split(":", 1)[1]
            if theme_key not in AI_EMOJI_THEMES:
                self._safe_answer(cb_id, "Yoʻnalish topilmadi")
                return
            label, emojis = AI_EMOJI_THEMES[theme_key]
            chats = self.db.list_user_chats(user_id)
            if not chats:
                self._safe_answer(cb_id, "Avval kanal yoki guruh ulang!", show_alert=True)
                self._send_user_chats(user_id, edit_msg_id=msg_id, kind="channels")
                return
            for ch in chats:
                self.db.update_chat(int(ch["chat_id"]), emojis=emojis, next_index=0)
            self._safe_answer(cb_id, f"✅ {len(chats)} ta chatga qoʻllandi!")
            self._safe_edit(
                user_id,
                msg_id,
                f"🤖 <b>Reaksiya AI</b>\n\n"
                f"Tanlangan yoʻnalish: <b>{label}</b>\n"
                f"Emojilar: {' '.join(emojis)}\n\n"
                f"✅ Barcha ulangan <b>{len(chats)}</b> ta kanal/guruhga muvaffaqiyatli qoʻllandi!",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "📢 Kanallarim", "callback_data": "my_channels"}],
                        [{"text": "⬅️ Asosiy menyu", "callback_data": "main_menu"}],
                    ]
                },
            )
        elif data == "edit_reactions":
            self._safe_answer(cb_id)
            self._send_edit_reactions(user_id, msg_id)
        elif data == "free_trial":
            if self.db.claim_free_trial(user_id, days=3):
                self._safe_answer(cb_id, "🥳 3 kunlik VIP faollashtirildi!", show_alert=True)
                self._send_user_stats(user_id, edit_msg_id=msg_id)
            elif self.db.is_user_vip(user_id):
                self._safe_answer(cb_id, "👑 Sizda VIP allaqachon faol!", show_alert=True)
                self._send_user_stats(user_id, edit_msg_id=msg_id)
            else:
                self._safe_answer(
                    cb_id,
                    "Siz bepul sinovdan allaqachon foydalangansiz.",
                    show_alert=True,
                )
        elif data == "my_stats":
            self._safe_answer(cb_id)
            self._send_user_stats(user_id, edit_msg_id=msg_id)
        elif data == "help":
            self._safe_answer(cb_id)
            self._send_help(user_id, edit_msg_id=msg_id)
        elif data == "link_chat":
            self.db.set_pending(user_id, "link_chat", None)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                "🔗 <b>Kanal yoki guruh ulash</b>\n\n"
                "Botni avval kanalingizga admin qilib qoʻshing, soʻng:\n"
                "• Kanaldan bitta postni menga <b>forward</b> qiling, yoki\n"
                "• <code>@kanal_nomi</code> (yoki ID) ni yuboring.\n\n"
                "Bekor qilish: /cancel",
                reply_markup={
                    "inline_keyboard": [[{"text": "⬅️ Orqaga", "callback_data": "main_menu"}]]
                },
            )
        elif data.startswith("chat_"):
            self._handle_chat_callback(cb_id, user_id, msg_id, data)
        elif data.startswith("admin_"):
            self._handle_admin_callback(cb_id, user_id, msg_id, data)
        else:
            self._safe_answer(cb_id)

    def _is_chat_member(self, chat_id: int, user_id: int) -> bool:
        """
        Foydalanuvchi shu kanal yoki guruhga haqiqatan ham obuna/a'zo ekanligini
        qat'iy tekshiradi. Xato bo'lsa xavfsiz tomonga (False) qaytaradi.
        """
        try:
            member = self.api.get_chat_member(chat_id, user_id)
        except TelegramAPIError as exc:
            logger.warning(
                "Obuna tekshiruvi xatosi (chat=%s user=%s): %s", chat_id, user_id, exc
            )
            return False
        status = str(member.get("status") or "")
        if status in ("creator", "administrator", "member"):
            return True
        if status == "restricted":
            return bool(member.get("is_member"))
        return False

    def _handle_join_contest(
        self,
        cb_id: str,
        from_user: dict[str, Any],
        msg: dict[str, Any],
        data: str,
    ) -> None:
        user_id = int(from_user.get("id", 0))
        if not user_id:
            self._safe_answer(cb_id)
            return
        try:
            contest_id = int(data.split(":", 1)[1])
        except (IndexError, ValueError):
            self._safe_answer(cb_id)
            return

        contest = self.db.get_contest(contest_id)
        if not contest or contest.get("status") != "active":
            self._safe_answer(cb_id, "Bu konkurs allaqachon yakunlangan!", show_alert=True)
            return

        chat_id = int(contest["chat_id"])
        # Kanal/guruhga obuna bo'lmaganlar qatnasha olmaydi
        if not self._is_chat_member(chat_id, user_id):
            self._safe_answer(
                cb_id,
                "⛔ Avval kanal yoki guruhga qoʻshiling, keyin qatnashing!",
                show_alert=True,
            )
            return

        first_name = from_user.get("first_name") or "Foydalanuvchi"
        full_name = f"{first_name} {from_user.get('last_name', '')}".strip()
        username = from_user.get("username") or ""

        added = self.db.add_contest_participant(contest_id, user_id, full_name, username)
        self.db.record_known_member(chat_id, user_id, full_name, username)
        participants = self.db.get_contest_participants(contest_id)
        count = len(participants)
        chat = self.db.get_chat(chat_id)
        if added:
            self._safe_answer(cb_id, "✅ Konkursga qoʻshildingiz! Omad tilaymiz!", show_alert=False)
            target_msg_id = int(contest.get("message_id") or msg.get("message_id") or 0)
            if target_msg_id:
                self._safe_edit_markup(
                    chat_id,
                    target_msg_id,
                    reply_markup=self._contest_join_kb(
                        contest_id, participants, chat=chat, message_id=target_msg_id
                    ),
                )
        else:
            self._safe_answer(
                cb_id,
                f"Siz allaqachon qatnashyapsiz! (Jami: {count} ta)",
                show_alert=True,
            )

    def _handle_vote_contest(
        self,
        cb_id: str,
        from_user: dict[str, Any],
        msg: dict[str, Any],
        data: str,
    ) -> None:
        voter_id = int(from_user.get("id", 0))
        if not voter_id:
            self._safe_answer(cb_id)
            return
        parts = data.split(":")
        if len(parts) != 3:
            self._safe_answer(cb_id)
            return
        try:
            contest_id = int(parts[1])
            candidate_id = int(parts[2])
        except ValueError:
            self._safe_answer(cb_id)
            return

        contest = self.db.get_contest(contest_id)
        if not contest or contest.get("status") != "active":
            self._safe_answer(cb_id, "Bu konkurs allaqachon yakunlangan!", show_alert=True)
            return

        chat_id = int(contest["chat_id"])
        # Kanal/guruhga obuna bo'lmaganlar ovoz bera olmaydi
        if not self._is_chat_member(chat_id, voter_id):
            self._safe_answer(
                cb_id,
                "⛔ Ovoz berish uchun avval kanal yoki guruhga qoʻshiling!",
                show_alert=True,
            )
            return

        voted, cand_votes = self.db.cast_contest_vote(contest_id, candidate_id, voter_id)
        if not voted:
            self._safe_answer(
                cb_id,
                "Siz bu konkursda allaqachon ovoz bergansiz!",
                show_alert=True,
            )
            return

        self._safe_answer(cb_id, f"✅ Ovozingiz qabul qilindi! (Nomzod: {cand_votes} ovoz)")
        participants = self.db.get_contest_participants(contest_id)
        chat = self.db.get_chat(chat_id)
        target_msg_id = int(contest.get("message_id") or msg.get("message_id") or 0)
        if target_msg_id:
            self._safe_edit_markup(
                chat_id,
                target_msg_id,
                reply_markup=self._contest_join_kb(
                    contest_id, participants, chat=chat, message_id=target_msg_id
                ),
            )

    def _handle_join_random(
        self,
        cb_id: str,
        from_user: dict[str, Any],
        msg: dict[str, Any],
        data: str,
    ) -> None:
        user_id = int(from_user.get("id", 0))
        if not user_id:
            self._safe_answer(cb_id)
            return
        try:
            contest_id = int(data.split(":", 1)[1])
        except (IndexError, ValueError):
            self._safe_answer(cb_id)
            return

        contest = self._resolve_random_contest(contest_id, msg)
        if not contest:
            self._safe_answer(
                cb_id,
                "⚠️ Bu random bazadan topilmadi. Yangi /random boshlang!",
                show_alert=True,
            )
            return
        if contest.get("status") != "active":
            self._safe_answer(cb_id, "Bu random oʻyini allaqachon yakunlangan!", show_alert=True)
            return

        resolved_id = int(contest["id"])
        chat_id = int(contest["chat_id"])
        # Kanal/guruhga obuna bo'lmaganlar randomga qo'shila olmaydi
        if not self._is_chat_member(chat_id, user_id):
            self._safe_answer(
                cb_id,
                "⛔ Randomda qatnashish uchun avval kanal yoki guruhga qoʻshiling!",
                show_alert=True,
            )
            return

        first_name = from_user.get("first_name") or "Foydalanuvchi"
        full_name = f"{first_name} {from_user.get('last_name', '')}".strip()
        username = from_user.get("username") or ""
        added = self.db.add_contest_participant(resolved_id, user_id, full_name, username)
        self.db.record_known_member(chat_id, user_id, full_name, username)
        if added:
            self._safe_answer(cb_id, "🎲 Randomga qoʻshildingiz!")
        else:
            self._safe_answer(
                cb_id,
                "Siz allaqachon randomdasiz!",
                show_alert=True,
            )

    def _handle_random_participants(
        self,
        cb_id: str,
        from_user: dict[str, Any],
        msg: dict[str, Any],
        data: str,
    ) -> None:
        user_id = int(from_user.get("id", 0))
        if not user_id:
            self._safe_answer(cb_id)
            return
        try:
            contest_id = int(data.split(":", 1)[1])
        except (IndexError, ValueError):
            self._safe_answer(cb_id)
            return

        contest = self._resolve_random_contest(contest_id, msg)
        if not contest:
            self._safe_answer(
                cb_id,
                "⚠️ Bu random bazadan topilmadi. Yangi /random boshlang!",
                show_alert=True,
            )
            return

        chat_id = int(contest["chat_id"])
        chat = self.db.get_chat(chat_id)
        if not self._is_random_manager(chat_id, chat, user_id):
            self._safe_answer(
                cb_id,
                "⛔ Qatnashchilarni faqat admin va kanal egasi koʻra oladi!",
                show_alert=True,
            )
            return

        participants = self.db.get_contest_participants(int(contest["id"]))
        is_private = (msg.get("chat") or {}).get("type") == "private"
        if is_private:
            messages = self._format_random_participants_messages(contest, chat, participants)
            self._safe_answer(cb_id)
            for part in messages:
                if self._safe_send(user_id, part) is None:
                    break
            return
        alert_text = self._format_random_participants_alert(participants)
        self._safe_answer(cb_id, alert_text, show_alert=True)

    def _handle_pick_random(
        self,
        cb_id: str,
        from_user: dict[str, Any],
        msg: dict[str, Any],
        data: str,
    ) -> None:
        user_id = int(from_user.get("id", 0))
        if not user_id:
            self._safe_answer(cb_id)
            return
        try:
            contest_id = int(data.split(":", 1)[1])
        except (IndexError, ValueError):
            self._safe_answer(cb_id)
            return

        contest = self._resolve_random_contest(contest_id, msg)
        if not contest:
            self._safe_answer(
                cb_id,
                "⚠️ Bu random bazadan topilmadi. Yangi /random boshlang!",
                show_alert=True,
            )
            return
        if contest.get("status") != "active":
            self._safe_answer(cb_id, "Bu random oʻyini allaqachon yakunlangan!", show_alert=True)
            return

        resolved_id = int(contest["id"])
        chat_id = int(contest["chat_id"])
        chat = self.db.get_chat(chat_id)
        if not self._is_random_manager(chat_id, chat, user_id):
            self._safe_answer(cb_id, "⛔ Faqat admin gʻolibni tanlay oladi!", show_alert=True)
            return

        count = self.db.count_contest_participants(resolved_id)
        if count == 0:
            self._safe_answer(cb_id, "Hali hech kim qoʻshilmagan!", show_alert=True)
            return

        with self._random_lock:
            if resolved_id in self._rolling_randoms:
                self._safe_answer(cb_id, "🎲 Random allaqachon aylanmoqda...")
                return
            self._rolling_randoms.add(resolved_id)

        is_private = (msg.get("chat") or {}).get("type") == "private"
        dm_msg_id = int(msg.get("message_id") or 0) if is_private else 0

        def _task() -> None:
            try:
                self._run_random_pick(contest, chat, True)
                if dm_msg_id:
                    finished = self.db.get_contest(resolved_id)
                    if finished:
                        self._safe_edit(
                            user_id,
                            dm_msg_id,
                            self._random_admin_text(finished, chat=chat),
                            reply_markup=self._random_admin_kb(resolved_id, include_pick=False),
                        )
            finally:
                with self._random_lock:
                    self._rolling_randoms.discard(resolved_id)

        self._safe_answer(cb_id, "🎲 Random aylanmoqda...")
        # Animatsiyani alohida oqimda bajaramiz (polling bloklanmasligi uchun)
        self._pool.submit(_task)

    def _handle_chat_callback(
        self, cb_id: str, user_id: int, msg_id: int, data: str
    ) -> None:
        parts = data.split(":")
        action = parts[0]
        if len(parts) < 2:
            self._safe_answer(cb_id)
            return
        try:
            chat_id = int(parts[1])
        except ValueError:
            self._safe_answer(cb_id)
            return

        chat = self.db.get_chat(chat_id)
        if not chat or not self._can_manage_chat(user_id, chat):
            self._safe_answer(cb_id, "Kanal topilmadi yoki ruxsat yoʻq!", show_alert=True)
            return

        if action == "chat_open":
            self.db.set_pending(user_id, "", None)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id, msg_id, self._chat_settings_text(chat), self._chat_settings_kb(chat)
            )
        elif action == "chat_random":
            active = self.db.get_latest_active_contest(chat_id)
            if not active or active.get("kind") != "random":
                self._safe_answer(cb_id, "Hozir faol random yoʻq.", show_alert=True)
                return
            self._safe_answer(cb_id, "🎲 Random boshqaruvi ochildi")
            self._send_random_admin_panel(active, chat, user_id)
        elif action == "chat_toggle":
            new_state = 0 if chat["is_active"] else 1
            updated = self.db.update_chat(chat_id, is_active=new_state)
            self._safe_answer(cb_id, "🟢 Yoqildi" if new_state else "🔴 Oʻchirildi")
            self._safe_edit(
                user_id,
                msg_id,
                self._chat_settings_text(updated),  # type: ignore[arg-type]
                self._chat_settings_kb(updated),  # type: ignore[arg-type]
            )
        elif action == "chat_mode":
            new_mode = "sequential" if chat["mode"] == "random" else "random"
            updated = self.db.update_chat(chat_id, mode=new_mode)
            self._safe_answer(cb_id, f"Rejim: {new_mode}")
            self._safe_edit(
                user_id,
                msg_id,
                self._chat_settings_text(updated),  # type: ignore[arg-type]
                self._chat_settings_kb(updated),  # type: ignore[arg-type]
            )
        elif action == "chat_big":
            new_big = 0 if chat["is_big"] else 1
            updated = self.db.update_chat(chat_id, is_big=new_big)
            self._safe_answer(cb_id, "Katta reaksiya yoqildi" if new_big else "Oʻchirildi")
            self._safe_edit(
                user_id,
                msg_id,
                self._chat_settings_text(updated),  # type: ignore[arg-type]
                self._chat_settings_kb(updated),  # type: ignore[arg-type]
            )
        elif action == "chat_chance":
            curr = int(chat.get("chance") or 100)
            try:
                nxt = CHANCE_STEPS[(CHANCE_STEPS.index(curr) + 1) % len(CHANCE_STEPS)]
            except ValueError:
                nxt = 100
            updated = self.db.update_chat(chat_id, chance=nxt)
            self._safe_answer(cb_id, f"Ehtimollik: {nxt}%")
            self._safe_edit(
                user_id,
                msg_id,
                self._chat_settings_text(updated),  # type: ignore[arg-type]
                self._chat_settings_kb(updated),  # type: ignore[arg-type]
            )
        elif action == "chat_count":
            max_tokens = len(self.reaction_apis)
            curr = int(chat.get("react_count") or 1)
            nxt = (curr % max_tokens) + 1
            updated = self.db.update_chat(chat_id, react_count=nxt)
            self._safe_answer(cb_id, f"Reaksiya soni: {nxt}")
            self._safe_edit(
                user_id,
                msg_id,
                self._chat_settings_text(updated),  # type: ignore[arg-type]
                self._chat_settings_kb(updated),  # type: ignore[arg-type]
            )
        elif action == "chat_emojis":
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                f"😀 <b>Emojilarni tanlang</b> ({_format_chat_link(chat)})\n\n"
                f"Hozirgi toʻplam: {' '.join(chat['emojis'])}\n\n"
                "Tayyor toʻplamlardan birini tanlang yoki oʻz emojilaringizni kiriting:",
                reply_markup=self._emoji_menu_kb(chat_id),
            )
        elif action == "chat_preset" and len(parts) >= 3:
            key = parts[2]
            if key not in EMOJI_PRESETS:
                self._safe_answer(cb_id, "Toʻplam topilmadi")
                return
            label, emojis = EMOJI_PRESETS[key]
            updated = self.db.update_chat(chat_id, emojis=emojis, next_index=0)
            self._safe_answer(cb_id, f"{label} tanlandi!")
            self._safe_edit(
                user_id,
                msg_id,
                self._chat_settings_text(updated),  # type: ignore[arg-type]
                self._chat_settings_kb(updated),  # type: ignore[arg-type]
            )
        elif action == "chat_custom_emoji":
            self.db.set_pending(user_id, "custom_emoji", chat_id)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                "✍️ Ushbu kanal uchun ishlatiladigan emojilarni bitta xabarda yuboring.\n\n"
                "Masalan: <code>🔥 ❤ 👍 🎉 👏 💯</code>\n\n"
                "Bekor qilish: /cancel",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "⬅️ Orqaga", "callback_data": f"chat_emojis:{chat_id}"}]
                    ]
                },
            )
        elif action == "chat_del_ask":
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                f"🗑 Rostdan ham {_format_chat_link(chat)} ni roʻyxatdan oʻchirmoqchimisiz?",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "✅ Ha, oʻchirish", "callback_data": f"chat_del_yes:{chat_id}"},
                            {"text": "❌ Bekor qilish", "callback_data": f"chat_open:{chat_id}"},
                        ]
                    ]
                },
            )
        elif action == "chat_del_yes":
            self.db.delete_chat(chat_id)
            self._safe_answer(cb_id, "Oʻchirildi")
            self._send_user_chats(user_id, edit_msg_id=msg_id)
        else:
            self._safe_answer(cb_id)

    def _handle_admin_callback(
        self, cb_id: str, user_id: int, msg_id: int, data: str
    ) -> None:
        if not self.is_admin(user_id):
            self._safe_answer(cb_id, "Ruxsat yoʻq!", show_alert=True)
            return

        if data == "admin_panel":
            self.db.set_pending(user_id, "", None)
            self._safe_answer(cb_id)
            self._safe_edit(user_id, msg_id, self._admin_text(), self._admin_kb())
        elif data == "admin_broadcast":
            self.db.set_pending(user_id, "admin_broadcast", None)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                "📢 Barcha foydalanuvchilarga yuboriladigan xabarni (HTML ruxsat) yozing:\n\n"
                "Bekor qilish: /cancel",
                reply_markup={
                    "inline_keyboard": [[{"text": "⬅️ Admin panel", "callback_data": "admin_panel"}]]
                },
            )
        elif data == "admin_vip":
            self.db.set_pending(user_id, "admin_vip", None)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                "👑 VIP boshqarish:\n\n"
                "Quyidagi formatda yuboring:\n"
                "• <code>123456789 30</code> — 30 kunlik VIP\n"
                "• <code>123456789 forever</code> — cheksiz VIP\n"
                "• <code>123456789 0</code> — VIP olib tashlash\n\n"
                "Bekor qilish: /cancel",
                reply_markup={
                    "inline_keyboard": [[{"text": "⬅️ Admin panel", "callback_data": "admin_panel"}]]
                },
            )
        elif data == "admin_req_ch":
            self.db.set_pending(user_id, "admin_req_ch", None)
            self._safe_answer(cb_id)
            self._safe_edit(
                user_id,
                msg_id,
                "📣 Majburiy obuna kanalini yuboring (masalan: <code>@kanal_nomi</code>).\n"
                "Oʻchirish uchun <code>off</code> yuboring.\n\n"
                "Bekor qilish: /cancel",
                reply_markup={
                    "inline_keyboard": [[{"text": "⬅️ Admin panel", "callback_data": "admin_panel"}]]
                },
            )
        else:
            self._safe_answer(cb_id)
