"""Avtomatik testlar (tarmoqqa ulanmasdan ishlaydi)."""

from __future__ import annotations

import logging
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from config import Config, TokenRedactingFilter, redact_secrets
from database import Database
from handlers import BotHandler, MediaGroupCache, parse_contest_args, parse_reaction_emojis
from telegram_api import TelegramAPI, TelegramAPIError


class TestReactionBot(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "test.db"
        self.db = Database(self.db_path)
        self.config = Config(
            bot_token="123:TEST",
            admin_ids={1},
            extra_bot_tokens=["456:EXTRA"],
            db_path=self.db_path,
            free_active_days=7,
            free_max_chats=2,
        )
        self.api = MagicMock()
        self.extra_api = MagicMock()
        self.handler = BotHandler(
            config=self.config,
            db=self.db,
            api=self.api,
            reaction_apis=[self.api, self.extra_api],
            bot_username="test_react_bot",
        )

    def tearDown(self) -> None:
        self.handler.shutdown()
        self.db.close()
        self._tmpdir.cleanup()

    def test_parse_reaction_emojis_handles_variation_selectors(self) -> None:
        valid, unknown = parse_reaction_emojis("🔥 ❤️ 👍, 🎉 xxx")
        self.assertEqual(valid, ["🔥", "❤", "👍", "🎉"])
        self.assertEqual(unknown, ["xxx"])

    def test_media_group_cache_dedup(self) -> None:
        cache = MediaGroupCache(max_size=10, ttl_seconds=60)
        self.assertFalse(cache.seen_before(-1001, "alb1"))
        self.assertTrue(cache.seen_before(-1001, "alb1"))
        self.assertFalse(cache.seen_before(-1001, "alb2"))

    def test_channel_added_and_post_reacted_multi_bot(self) -> None:
        # Bot kanalga admin qilib qo'shildi
        self.handler.handle_update(
            {
                "my_chat_member": {
                    "chat": {"id": -100123, "title": "Test Kanal", "type": "channel", "username": "testkanal"},
                    "from": {"id": 42, "first_name": "Ali", "username": "ali"},
                    "new_chat_member": {"status": "administrator"},
                }
            }
        )
        chat = self.db.get_chat(-100123)
        self.assertIsNotNone(chat)
        self.assertEqual(chat["owner_id"], 42)
        self.assertEqual(chat["is_active"], 1)

        # Navbatma-navbat rejim va 2 ta reaksiya sozlaymiz
        self.db.update_chat(-100123, mode="sequential", emojis=["🔥", "❤", "👍"], react_count=2, is_big=1)

        # Yangi kanal posti
        self.handler._process_reaction_task(self.db.get_chat(-100123), 77)  # type: ignore[arg-type]

        self.api.set_message_reaction.assert_called_once_with(
            chat_id=-100123, message_id=77, emoji="🔥", is_big=True
        )
        self.extra_api.set_message_reaction.assert_called_once_with(
            chat_id=-100123, message_id=77, emoji="❤", is_big=True
        )

        # Ikkinchi postda navbat davom etadi
        self.handler._process_reaction_task(self.db.get_chat(-100123), 78)  # type: ignore[arg-type]
        self.assertEqual(self.api.set_message_reaction.call_args_list[-1].kwargs["emoji"], "👍")
        self.assertEqual(self.extra_api.set_message_reaction.call_args_list[-1].kwargs["emoji"], "🔥")

        updated = self.db.get_chat(-100123)
        self.assertEqual(updated["total_reactions"], 4)

    def test_inactive_free_owner_skips_reaction(self) -> None:
        self.db.upsert_user(99, full_name="Vali", touch_start=True)
        # 10 kun oldin /start bosgan
        old_ts = int(time.time()) - 10 * 86400
        with self.db._lock:
            self.db._conn.execute("UPDATE users SET last_start_at = ? WHERE user_id = 99", (old_ts,))
            self.db._conn.commit()
        self.db.upsert_chat(-100555, 99, "Eski Kanal", chat_type="channel")

        self.assertFalse(self.db.is_owner_active(99, 7))
        # /start bosganda yana faol bo'ladi
        self.db.upsert_user(99, full_name="Vali", touch_start=True)
        self.assertTrue(self.db.is_owner_active(99, 7))

    def test_vip_overrides_free_expiry(self) -> None:
        self.db.upsert_user(55, full_name="VIP", touch_start=True)
        old_ts = int(time.time()) - 30 * 86400
        with self.db._lock:
            self.db._conn.execute("UPDATE users SET last_start_at = ? WHERE user_id = 55", (old_ts,))
            self.db._conn.commit()
        self.assertFalse(self.db.is_owner_active(55, 7))
        self.db.set_vip(55, 30)
        self.assertTrue(self.db.is_user_vip(55))
        self.assertTrue(self.db.is_owner_active(55, 7))
        self.db.set_vip(55, 0)
        self.assertFalse(self.db.is_user_vip(55))

    def test_admin_vip_and_broadcast_flows(self) -> None:
        self.db.upsert_user(1, full_name="Admin", touch_start=True)
        self.db.upsert_user(2, full_name="User", touch_start=True)

        # Admin VIP berishi
        self.db.set_pending(1, "admin_vip", None)
        self.handler.handle_update(
            {"message": {"chat": {"id": 1, "type": "private"}, "from": {"id": 1, "first_name": "Admin"}, "text": "2 15"}}
        )
        self.assertTrue(self.db.is_user_vip(2))

        # Admin xabar yuborishi
        self.api.send_message.reset_mock()
        self.db.set_pending(1, "admin_broadcast", None)
        self.handler.handle_update(
            {"message": {"chat": {"id": 1, "type": "private"}, "from": {"id": 1, "first_name": "Admin"}, "text": "Salom barchaga!"}}
        )
        sent_to = [c.args[0] for c in self.api.send_message.call_args_list]
        self.assertIn(1, sent_to)
        self.assertIn(2, sent_to)

    def test_unauthorized_user_cannot_toggle_chat(self) -> None:
        self.db.upsert_user(10, full_name="Owner", touch_start=True)
        self.db.upsert_chat(-100777, 10, "Secret", chat_type="channel")

        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "cb1",
                    "from": {"id": 20, "first_name": "Stranger"},
                    "data": "chat_toggle:-100777",
                    "message": {"message_id": 5},
                }
            }
        )
        self.assertEqual(self.db.get_chat(-100777)["is_active"], 1)

    def test_token_redaction_and_safe_repr(self) -> None:
        fake_token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345"
        fake_extra = "987654321:ZYXWVUTSRQPONMLKJIHGFEDCBA54321"
        cfg = Config(bot_token=fake_token, extra_bot_tokens=[fake_extra])

        self.assertNotIn(fake_token, repr(cfg))
        self.assertNotIn(fake_extra, repr(cfg))

        api = TelegramAPI(fake_token)
        self.assertNotIn(fake_token, repr(api))

        url_msg = f"Failed GET https://api.telegram.org/bot{fake_token}/getUpdates"
        self.assertNotIn(fake_token, redact_secrets(url_msg))
        err = TelegramAPIError(500, url_msg)
        self.assertNotIn(fake_token, str(err))

        filt = TokenRedactingFilter([fake_token])
        rec = logging.LogRecord("test", logging.ERROR, "", 0, "URL: %s", (url_msg,), None)
        filt.filter(rec)
        self.assertNotIn(fake_token, rec.getMessage())

    def test_parse_contest_args(self) -> None:
        self.assertEqual(parse_contest_args(""), (1, "Hozircha sir🤫"))
        self.assertEqual(parse_contest_args("iPhone 15"), (1, "iPhone 15"))
        self.assertEqual(parse_contest_args("3 | 50 000 so'm"), (3, "50 000 so'm"))
        self.assertEqual(parse_contest_args("0 | Gift"), (1, "Gift"))

    def test_channel_contest_full_lifecycle(self) -> None:
        self.db.upsert_user(42, full_name="Owner", touch_start=True)
        self.db.upsert_chat(-100999, 42, "Konkurs Kanal", username="konkursch", chat_type="channel")
        self.api.send_message.return_value = {"message_id": 501}
        self.api.get_chat_member.return_value = {"status": "member"}

        # 1) Kanalda /konkurs 2 | AirPods Pro yozildi
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 100,
                    "chat": {"id": -100999, "title": "Konkurs Kanal", "type": "channel"},
                    "text": "/konkurs 2 | AirPods Pro",
                }
            }
        )
        # Trigger post o'chirilishi va konkurs posti chiqishi kerak
        self.api.delete_message.assert_called_once_with(-100999, 100)
        contest = self.db.get_latest_active_contest(-100999)
        self.assertIsNotNone(contest)
        self.assertEqual(contest["winner_count"], 2)
        self.assertEqual(contest["prize"], "AirPods Pro")
        self.assertEqual(contest["message_id"], 501)

        # 2) 3 ta foydalanuvchi Qatnashish tugmasini bosadi (bittasi takror)
        cid = contest["id"]
        for uid, name in [(101, "Ali"), (102, "Vali"), (103, "Sami"), (101, "Ali")]:
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"cb_{uid}",
                        "from": {"id": uid, "first_name": name, "username": f"u{uid}"},
                        "data": f"join_contest:{cid}",
                        "message": {"message_id": 501},
                    }
                }
            )
        self.assertEqual(self.db.count_contest_participants(cid), 3)

        # 2.5) Ovoz berish: 102 ga 2 ta ovoz, 101 ga 1 ta ovoz, takror ovoz bloklanadi
        for voter_id, cand_id in [(201, 102), (202, 102), (203, 101), (201, 103)]:
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"vote_{voter_id}_{cand_id}",
                        "from": {"id": voter_id, "first_name": f"Voter{voter_id}"},
                        "data": f"vote_contest:{cid}:{cand_id}",
                        "message": {"message_id": 501},
                    }
                }
            )
        ranked = self.db.get_contest_participants(cid)
        self.assertEqual(ranked[0]["user_id"], 102)
        self.assertEqual(ranked[0]["votes"], 2)
        self.assertEqual(ranked[1]["user_id"], 101)
        self.assertEqual(ranked[1]["votes"], 1)

        # Tugma ko'rinishi screenshotdagi kabi (@username - [ovoz], Qo'shilish, Comment)
        last_markup = self.api.edit_message_reply_markup.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(last_markup[0][0]["text"], "@u102 - [2]")
        self.assertEqual(last_markup[-2][0]["text"], "🏆 KONKURSGA QO'SHILISH ➕")
        self.assertEqual(last_markup[-1][0]["text"], "💬 Comment")
        self.assertIn("https://t.me/konkursch/501", last_markup[-1][0]["url"])

        # 3) Kanalda /yakunlash yoziladi — eng ko'p ovoz olgan 2 ta g'olib tanlanadi
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 105,
                    "chat": {"id": -100999, "title": "Konkurs Kanal", "type": "channel"},
                    "text": "/yakunlash",
                }
            }
        )
        finished = self.db.get_contest(cid)
        self.assertEqual(finished["status"], "finished")
        self.assertEqual(len(finished["winners"]), 2)
        self.assertEqual([w["user_id"] for w in finished["winners"]], [102, 101])
        self.assertEqual(self.api.delete_message.call_args_list[-1].args, (-100999, 105))

    def test_channel_reaction_commands(self) -> None:
        self.db.upsert_user(42, full_name="Owner", touch_start=True)
        self.db.upsert_chat(-100888, 42, "React Kanal", chat_type="channel")

        # /reaksiya
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 10,
                    "chat": {"id": -100888, "title": "React Kanal", "type": "channel"},
                    "text": "/reaksiya ❤ 👍",
                }
            }
        )
        self.assertEqual(self.db.get_chat(-100888)["emojis"], ["❤", "👍"])

        # /ochirish va /yoqish
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 11,
                    "chat": {"id": -100888, "title": "React Kanal", "type": "channel"},
                    "text": "/ochirish",
                }
            }
        )
        self.assertEqual(self.db.get_chat(-100888)["is_active"], 0)
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 12,
                    "chat": {"id": -100888, "title": "React Kanal", "type": "channel"},
                    "text": "/yoqish",
                }
            }
        )
        self.assertEqual(self.db.get_chat(-100888)["is_active"], 1)

        # /komandalar kanal/guruhning o'ziga yuboriladi
        self.api.send_message.reset_mock()
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 13,
                    "chat": {"id": -100888, "title": "React Kanal", "type": "channel"},
                    "text": "/komandalar",
                }
            }
        )
        self.assertEqual(self.api.send_message.call_args.args[0], -100888)
        self.assertIn("/konkurs", self.api.send_message.call_args.args[1])

    def test_group_non_admin_cannot_run_konkurs(self) -> None:
        self.db.upsert_chat(-100777, 1, "Group", chat_type="supergroup")
        self.api.get_chat_member.return_value = {"status": "member"}
        self.handler.handle_update(
            {
                "message": {
                    "message_id": 50,
                    "chat": {"id": -100777, "title": "Group", "type": "supergroup"},
                    "from": {"id": 999, "first_name": "Regular"},
                    "text": "/konkurs Fake",
                }
            }
        )
        self.assertIsNone(self.db.get_latest_active_contest(-100777))

    def test_start_menu_matches_screenshot_and_styles(self) -> None:
        self.handler.handle_update(
            {
                "message": {
                    "chat": {"id": 77, "type": "private"},
                    "from": {"id": 77, "first_name": "Zohidjon"},
                    "text": "/start",
                }
            }
        )
        call_kwargs = self.api.send_message.call_args.kwargs
        sent_text = self.api.send_message.call_args.args[1]
        self.assertEqual(
            sent_text,
            "👋 Salom! Men #reaksiya bosadigan botman kanal yoki guruhlarda reaksiya bosaman ✅",
        )
        rows = call_kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 1)
        self.assertEqual([b["text"] for b in rows[0]], ["👥 Guruhlarim", "📢 Kanallarim"])

    def test_free_trial_once_and_chat_type_filtering(self) -> None:
        self.db.upsert_user(88, full_name="Sinov", touch_start=True)
        self.db.upsert_chat(-1001, 88, "My Channel", chat_type="channel")
        self.db.upsert_chat(-1002, 88, "My Group", chat_type="supergroup")

        self.assertEqual(len(self.db.list_user_chats(88, ("channel",))), 1)
        self.assertEqual(len(self.db.list_user_chats(88, ("group", "supergroup"))), 1)

        # Birinchi marta 3 kunlik sinov beriladi
        self.assertTrue(self.db.claim_free_trial(88, days=3))
        self.assertTrue(self.db.is_user_vip(88))
        # Ikkinchi marta olib bo'lmaydi
        self.assertFalse(self.db.claim_free_trial(88, days=3))

        # Reaksiya AI mavzusi ikkala chatga ham qo'llanadi
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "cb_ai",
                    "from": {"id": 88, "first_name": "Sinov"},
                    "data": "ai_theme:sport",
                    "message": {"message_id": 10},
                }
            }
        )
        self.assertIn("🏆", self.db.get_chat(-1001)["emojis"])
        self.assertIn("🏆", self.db.get_chat(-1002)["emojis"])

    def test_channels_list_matches_screenshot(self) -> None:
        self.db.upsert_user(77, full_name="Zohidjon", touch_start=True)
        self.db.upsert_chat(-10044, 77, "Zohidjon YouTube", username="zohidjon_youtube", chat_type="channel")
        self.api.edit_message_text.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "cb_ch",
                    "from": {"id": 77, "first_name": "Zohidjon"},
                    "data": "my_channels",
                    "message": {"message_id": 12},
                }
            }
        )
        args = self.api.edit_message_text.call_args.args
        kwargs = self.api.edit_message_text.call_args.kwargs
        self.assertIn("Kanallaringiz ro'yxati", args[2])
        self.assertIn("Kanalingizni tanlab reaksiyalarni sozlang.", args[2])
        self.assertIn("Faol: <b>1 ta</b>", args[2])
        labels = [row[0]["text"] for row in kwargs["reply_markup"]["inline_keyboard"]]
        self.assertEqual(
            labels,
            [
                "✅ @zohidjon_youtube · Ega",
                "➕ Kanal qo'shish",
                "🗑 Kanalni o'chirish",
                "📄 Kanal ulash qo'llanmasi",
                "↩️ Orqaga",
            ],
        )

    def test_guide_text_shown_for_help_and_link_guide(self) -> None:
        self.db.upsert_user(77, full_name="Zohidjon", touch_start=True)
        for cb_data in ("help", "link_guide:channels"):
            self.api.edit_message_text.reset_mock()
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"cb_{cb_data}",
                        "from": {"id": 77, "first_name": "Zohidjon"},
                        "data": cb_data,
                        "message": {"message_id": 15},
                    }
                }
            )
            text = self.api.edit_message_text.call_args.args[2]
            self.assertIn("#reaksiya", text)
            self.assertIn("#konkurs_stop", text)
            self.assertIn("#konkurs_off", text)
            self.assertIn("#random", text)
            self.assertIn("#sorovnoma==kanal_admin_idsi", text)
            self.assertIn("#like", text)
            self.assertIn("#ulashish==Do'stlarga ulashish", text)
            self.assertIn("#comment==Fikr bildirish", text)
            self.assertIn('href="https://t.me/Reaksiya_News/114"', text)
            self.assertIn('href="https://t.me/Reaksiya_News/16"', text)
            self.assertIn('href="https://t.me/Reaksiya_News/15"', text)
            kb = self.api.edit_message_text.call_args.kwargs["reply_markup"]["inline_keyboard"]
            copy_texts = [
                btn["copy_text"]["text"]
                for row in kb
                for btn in row
                if "copy_text" in btn
            ]
            self.assertEqual(copy_texts, ["/random", "/konkurs"])

    def test_required_subscription_buttons_and_check(self) -> None:
        self.db.set_setting("required_channel", "@zohidjon_youtube")
        self.api.get_chat_member.return_value = {"status": "left"}
        self.api.send_message.reset_mock()

        self.handler.handle_update(
            {
                "message": {
                    "chat": {"id": 500, "type": "private"},
                    "from": {"id": 500, "first_name": "Mehmon"},
                    "text": "/start",
                }
            }
        )
        rows = self.api.send_message.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertIn("https://t.me/zohidjon_youtube", rows[0][0]["url"])
        self.assertEqual(rows[1][0]["url"], "https://www.youtube.com/@zohidjonturaqulov")
        self.assertEqual(rows[2][0]["url"], "https://www.instagram.com/zohidjon_20122012/")
        self.assertEqual(rows[3][0]["callback_data"], "check_sub")
        self.assertEqual(rows[3][0]["style"], "success")

        # Endi obuna bo'lgach asosiy menyu ochiladi
        self.api.get_chat_member.return_value = {"status": "member"}
        self.api.edit_message_text.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "cb_sub",
                    "from": {"id": 500, "first_name": "Mehmon"},
                    "data": "check_sub",
                    "message": {"message_id": 22},
                }
            }
        )
        self.assertIn("#reaksiya", self.api.edit_message_text.call_args.args[2])

    def test_random_draw_join_and_pick_winner(self) -> None:
        self.db.upsert_user(42, full_name="Owner", touch_start=True)
        self.db.upsert_chat(-100333, 42, "Random Kanal", username="randch", chat_type="channel")
        self.api.send_message.return_value = {"message_id": 801}
        self.api.get_chat_member.return_value = {"status": "member"}

        # 1) /random buyrug'i -> kanal/guruhga 3 ta tugma bilan chiqadi VA
        #    admin/eganing DM siga ham boshqaruv paneli boradi
        self.api.send_message.reset_mock()
        self.api.send_message.return_value = {"message_id": 801}
        self.api.get_chat_administrators.return_value = [
            {"user": {"id": 42, "is_bot": False}},
            {"user": {"id": 55, "is_bot": False}},
            {"user": {"id": 999, "is_bot": True}},
        ]
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 200,
                    "chat": {"id": -100333, "title": "Random Kanal", "type": "channel"},
                    "text": "/random Telegram Premium",
                }
            }
        )
        self.api.delete_message.assert_called_once_with(-100333, 200)
        draw = self.db.get_latest_active_contest(-100333)
        self.assertIsNotNone(draw)
        self.assertEqual(draw["kind"], "random")
        self.assertEqual(draw["prize"], "Telegram Premium")
        self.assertEqual(len(self.api.send_message.call_args_list), 3)
        public_call = self.api.send_message.call_args_list[0]
        dm_targets = [c.args[0] for c in self.api.send_message.call_args_list[1:]]
        self.assertEqual(public_call.args[0], -100333)
        self.assertEqual(dm_targets, [42, 55])
        post_text = public_call.args[1]
        self.assertNotIn("Qatnashchilar:", post_text)
        kb = public_call.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["text"], "🎲 RANDOMGA QO'SHILISH")
        self.assertIn("BITTASINI TANLASH", kb[1][0]["text"])
        self.assertIn("QATNASHCHILAR", kb[2][0]["text"])
        dm_kb = self.api.send_message.call_args_list[1].kwargs["reply_markup"]["inline_keyboard"]
        self.assertIn("BITTASINI TANLASH", dm_kb[0][0]["text"])
        self.assertIn("QATNASHCHILAR", dm_kb[1][0]["text"])

        # 2) 3 ta obunachi randomga qo'shiladi (bittasi takror)
        rid = draw["id"]
        self.api.edit_message_text.reset_mock()
        for uid, name in [(11, "Ali"), (12, "Vali"), (13, "Sami"), (11, "Ali")]:
            self.api.answer_callback_query.reset_mock()
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"rj_{uid}",
                        "from": {"id": uid, "first_name": name, "username": f"r{uid}"},
                        "data": f"join_random:{rid}",
                        "message": {"message_id": 801},
                    }
                }
            )
            ans_text = self.api.answer_callback_query.call_args.kwargs.get("text", "")
            self.assertNotIn("Jami:", ans_text)
        self.assertEqual(self.db.count_contest_participants(rid), 3)
        # Kanal posti qatnashchilar soni bilan yangilanmaydi
        self.api.edit_message_text.assert_not_called()

        # 3) Oddiy foydalanuvchi g'olibni tanlay olmaydi va qatnashchilarni ko'ra olmaydi
        self.api.send_message.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_deny",
                    "from": {"id": 11, "first_name": "Ali"},
                    "data": f"pick_random:{rid}",
                    "message": {"message_id": 801},
                }
            }
        )
        self.assertEqual(self.db.get_contest(rid)["status"], "active")

        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_list_deny",
                    "from": {"id": 11, "first_name": "Ali"},
                    "data": f"random_participants:{rid}",
                    "message": {"message_id": 801},
                }
            }
        )
        self.api.send_message.assert_not_called()
        deny_text = self.api.answer_callback_query.call_args.kwargs.get("text", "")
        self.assertIn("faqat admin va kanal egasi", deny_text.lower())

        # 4) Ega (owner_id=42), bot admini (1) va kanal admini (55) DM siz,
        #    kanal/guruhning o'zida faqat o'ziga ko'rinadigan popup alert oladi
        for mgr_id, member_status in [(42, "left"), (1, "left"), (55, "administrator")]:
            self.api.send_message.reset_mock()
            self.api.answer_callback_query.reset_mock()
            self.api.get_chat_member.return_value = {"status": member_status}
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"rp_list_ok_{mgr_id}",
                        "from": {"id": mgr_id, "first_name": f"Mgr{mgr_id}"},
                        "data": f"random_participants:{rid}",
                        "message": {"message_id": 801},
                    }
                }
            )
            self.api.send_message.assert_not_called()
            alert_kwargs = self.api.answer_callback_query.call_args.kwargs
            self.assertTrue(alert_kwargs.get("show_alert"))
            alert_body = alert_kwargs.get("text", "")
            self.assertIn("Qatnashchilar (3 ta)", alert_body)
            self.assertIn("@r11", alert_body)
            self.assertIn("@r12", alert_body)
            self.assertIn("@r13", alert_body)
            self.assertLessEqual(len(alert_body), 200)

        # 5) Ko'p qatnashchi bo'lsa alert 200 belgidan oshmaydi va "...va yana" qo'shiladi
        many_participants = [
            {"user_id": 1000 + i, "full_name": f"Foydalanuvchi {i}", "username": f"user_long_name_{i}"}
            for i in range(25)
        ]
        long_alert = self.handler._format_random_participants_alert(many_participants)
        self.assertLessEqual(len(long_alert), 200)
        self.assertIn("Qatnashchilar (25 ta)", long_alert)
        self.assertIn("…va yana", long_alert)

        # 5.5) ID mos kelmasa ham (chat_id, message_id) orqali topiladi
        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_fallback_msg",
                    "from": {"id": 42, "first_name": "Owner"},
                    "data": "random_participants:99999",
                    "message": {"chat": {"id": -100333}, "message_id": 801},
                }
            }
        )
        self.assertIn("Qatnashchilar (3 ta)", self.api.answer_callback_query.call_args.kwargs.get("text", ""))

        # 5.6) Eski DB migratsiyasida kind='vote' bo'lib qolgan bo'lsa ham ishlaydi
        with self.db._lock:
            self.db._conn.execute("UPDATE contests SET kind = 'vote' WHERE id = ?", (rid,))
            self.db._conn.commit()
        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_legacy_kind",
                    "from": {"id": 42, "first_name": "Owner"},
                    "data": f"random_participants:{rid}",
                    "message": {"chat": {"id": -100333}, "message_id": 801},
                }
            }
        )
        self.assertIn("Qatnashchilar (3 ta)", self.api.answer_callback_query.call_args.kwargs.get("text", ""))
        with self.db._lock:
            self.db._conn.execute("UPDATE contests SET kind = 'random' WHERE id = ?", (rid,))
            self.db._conn.commit()

        # 5.7) Baza tozalangan (restart bo'lgan) holatda matnsiz xabar bo'lsa tushunarli xabar beradi
        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_missing",
                    "from": {"id": 42, "first_name": "Owner"},
                    "data": "random_participants:88888",
                    "message": {"chat": {"id": -100333}, "message_id": 9999},
                }
            }
        )
        self.assertIn("Yangi /random boshlang", self.api.answer_callback_query.call_args.kwargs.get("text", ""))

        # 5.8) Baza tozalangan bo'lsa ham faol #random posti matnidan avtomatik tiklanadi
        wiped_msg = {
            "chat": {"id": -100444},
            "message_id": 1234,
            "text": (
                "🎲 #random Boshlandi!\n\n"
                "🎁 Yutuq: Yangi Telefon\n"
                "🏆 Gʻoliblar soni: 2"
            ),
        }
        self.api.get_chat_member.return_value = {"status": "member"}
        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rj_restore",
                    "from": {"id": 77, "first_name": "Ali", "username": "ali77"},
                    "data": "join_random:777",
                    "message": wiped_msg,
                }
            }
        )
        self.assertIn("Randomga qoʻshildingiz", self.api.answer_callback_query.call_args.kwargs.get("text", ""))
        restored = self.db.get_contest(777)
        self.assertIsNotNone(restored)
        self.assertEqual(restored["prize"], "Yangi Telefon")
        self.assertEqual(restored["winner_count"], 2)
        self.assertEqual(self.db.count_contest_participants(777), 1)

        # Admin/ega tiklangan randomda qatnashchilarni ko'ra oladi (hatto chats jadvali tozalangan bo'lsa ham)
        self.api.get_chat_member.return_value = {"status": "creator"}
        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_restore",
                    "from": {"id": 42, "first_name": "Owner"},
                    "data": "random_participants:777",
                    "message": wiped_msg,
                }
            }
        )
        self.assertIn("@ali77", self.api.answer_callback_query.call_args.kwargs.get("text", ""))

        # Yakunlangan #random posti qayta tiklanmaydi
        finished_msg = {
            "chat": {"id": -100444},
            "message_id": 1235,
            "text": "🏁 #random Yakunlandi!\n\n🎁 Yutuq: Eski Yutuq",
        }
        self.api.answer_callback_query.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rj_no_restore",
                    "from": {"id": 77, "first_name": "Ali"},
                    "data": "join_random:778",
                    "message": finished_msg,
                }
            }
        )
        self.assertIsNone(self.db.get_contest(778))
        self.assertIn("Yangi /random boshlang", self.api.answer_callback_query.call_args.kwargs.get("text", ""))

        # 6) /ishtirokchilar kanalda yozilsa kanalga emas, egasining DM siga yuboriladi
        self.api.send_message.reset_mock()
        self.api.send_message.return_value = {"message_id": 801}
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 210,
                    "chat": {"id": -100333, "title": "Random Kanal", "type": "channel"},
                    "text": "/ishtirokchilar",
                }
            }
        )
        self.api.send_message.assert_called_once()
        self.assertEqual(self.api.send_message.call_args.args[0], 42)
        self.assertIn("Jami qatnashchilar: <b>3 ta</b>", self.api.send_message.call_args.args[1])

        # 7) Admin DM dagi QATNASHCHILAR tugmasini bossa to'liq ro'yxat DM ga keladi
        self.api.send_message.reset_mock()
        self.api.get_chat_member.return_value = {"status": "left"}
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "rp_dm_list",
                    "from": {"id": 42, "first_name": "Owner"},
                    "data": f"random_participants:{rid}",
                    "message": {"chat": {"id": 42, "type": "private"}, "message_id": 900},
                }
            }
        )
        self.api.send_message.assert_called_once()
        self.assertEqual(self.api.send_message.call_args.args[0], 42)
        self.assertIn("Jami qatnashchilar: <b>3 ta</b>", self.api.send_message.call_args.args[1])

        # 8) chat_settings da faol random tugmasi ko'rinadi va DM panelini qayta ochadi
        settings_kb = self.handler._chat_settings_kb(self.db.get_chat(-100333))  # type: ignore[arg-type]
        cb_data_list = [b.get("callback_data") for r in settings_kb["inline_keyboard"] for b in r]
        self.assertIn("chat_random:-100333", cb_data_list)
        self.api.send_message.reset_mock()
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "cb_open_rand",
                    "from": {"id": 42, "first_name": "Owner"},
                    "data": "chat_random:-100333",
                    "message": {"message_id": 901},
                }
            }
        )
        self.api.send_message.assert_called_once()
        self.assertEqual(self.api.send_message.call_args.args[0], 42)
        reopen_kb = self.api.send_message.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertIn("BITTASINI TANLASH", reopen_kb[0][0]["text"])
        self.assertIn("QATNASHCHILAR", reopen_kb[1][0]["text"])

        # 9) Admin g'olibni tanlaydi — yakuniy postda jami son ko'rinmaydi, QATNASHCHILAR tugmasi qoladi
        self.api.edit_message_text.reset_mock()
        winners = self.handler._run_random_pick(
            self.db.get_contest(rid), self.db.get_chat(-100333), animate=False
        )
        self.assertEqual(len(winners), 1)
        self.assertIn(winners[0]["user_id"], {11, 12, 13})
        self.assertEqual(self.db.get_contest(rid)["status"], "finished")
        final_text = self.api.edit_message_text.call_args.args[2]
        self.assertNotIn("Jami qatnashchilar", final_text)
        final_kb = self.api.edit_message_text.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(final_kb), 1)
        self.assertEqual(final_kb[0][0]["callback_data"], f"random_participants:{rid}")

    def test_webhook_server_validates_secret_and_dispatches(self) -> None:
        import json
        import urllib.error
        import urllib.request
        from main import _start_http_server, make_webhook_secret

        received: list[dict] = []
        secret = make_webhook_secret("123:TEST")
        server = _start_http_server(0, on_update=received.append, webhook_secret=secret)
        port = server.server_address[1]
        try:
            # 1) GET health-check -> 200
            r = urllib.request.urlopen(f"http://127.0.0.1:{port}/")
            self.assertEqual(r.status, 200)

            payload = json.dumps({"update_id": 1, "message": {"text": "/start"}}).encode("utf-8")

            # 2) Noto'g'ri secret -> 403
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook",
                data=payload,
                headers={"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "wrong"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 403)
            self.assertEqual(received, [])

            # 3) To'g'ri secret -> 200 va update qabul qilinadi
            good_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook",
                data=payload,
                headers={"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": secret},
                method="POST",
            )
            r2 = urllib.request.urlopen(good_req)
            self.assertEqual(r2.status, 200)
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["update_id"], 1)
        finally:
            server.shutdown()
            server.server_close()

    def test_koncurs_alias_and_strict_vote_membership(self) -> None:
        from telegram_api import TelegramAPIError

        self.db.upsert_chat(-100501, 42, "Kanal", username="testk", chat_type="channel")
        self.api.send_message.reset_mock()
        self.api.send_message.return_value = {"message_id": 900}

        # 1) /koncurs (typo alias) ham konkurs yaratishi kerak
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 10,
                    "chat": {"id": -100501, "title": "Kanal", "type": "channel"},
                    "text": "/koncurs",
                }
            }
        )
        contest = self.db.get_latest_active_contest(-100501)
        self.assertIsNotNone(contest)
        cid = contest["id"]

        # Nomzod qo'shiladi (a'zo)
        self.api.get_chat_member.return_value = {"status": "member"}
        self.handler.handle_update(
            {
                "callback_query": {
                    "id": "j1",
                    "from": {"id": 10, "first_name": "Nomzod", "username": "nomzod"},
                    "data": f"join_contest:{cid}",
                    "message": {"message_id": 900},
                }
            }
        )

        # 2) Obuna bo'lmagan ('left'), chiqib ketgan restricted va API xatosi ovoz bera olmaydi
        for idx, side_effect in enumerate(
            [
                {"status": "left"},
                {"status": "restricted", "is_member": False},
                TelegramAPIError(400, "Bad Request: user not found"),
            ],
            start=1,
        ):
            if isinstance(side_effect, Exception):
                self.api.get_chat_member.side_effect = side_effect
            else:
                self.api.get_chat_member.side_effect = None
                self.api.get_chat_member.return_value = side_effect
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"v_block_{idx}",
                        "from": {"id": 700 + idx, "first_name": "Begona"},
                        "data": f"vote_contest:{cid}:10",
                        "message": {"message_id": 900},
                    }
                }
            )
        self.assertEqual(self.db.get_contest_participants(cid)[0]["votes"], 0)

        # 3) A'zo faqat 1 marta ovoz bera oladi
        self.api.get_chat_member.side_effect = None
        self.api.get_chat_member.return_value = {"status": "member"}
        for cb_i in range(2):
            self.handler.handle_update(
                {
                    "callback_query": {
                        "id": f"v_ok_{cb_i}",
                        "from": {"id": 801, "first_name": "Aziz"},
                        "data": f"vote_contest:{cid}:10",
                        "message": {"message_id": 900},
                    }
                }
            )
        self.assertEqual(self.db.get_contest_participants(cid)[0]["votes"], 1)

        # 4) Noma'lum / buyruq qo'llanma yubormasligi kerak
        self.api.send_message.reset_mock()
        self.handler.handle_update(
            {
                "channel_post": {
                    "message_id": 11,
                    "chat": {"id": -100501, "title": "Kanal", "type": "channel"},
                    "text": "/noma_lum_buyruq",
                }
            }
        )
        self.api.send_message.assert_not_called()




if __name__ == "__main__":
    unittest.main()
