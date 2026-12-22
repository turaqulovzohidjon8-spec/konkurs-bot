"""SQLite ma'lumotlar bazasi (thread-safe, WAL rejimi)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from config import DEFAULT_EMOJIS


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._create_tables()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _create_tables(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                is_vip INTEGER DEFAULT 0,
                vip_until INTEGER DEFAULT 0,
                last_start_at INTEGER DEFAULT 0,
                created_at INTEGER DEFAULT 0,
                pending_action TEXT DEFAULT '',
                pending_chat_id INTEGER DEFAULT NULL,
                trial_used INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                owner_id INTEGER,
                title TEXT DEFAULT '',
                username TEXT DEFAULT '',
                chat_type TEXT DEFAULT 'channel',
                is_active INTEGER DEFAULT 1,
                emojis_json TEXT NOT NULL,
                mode TEXT DEFAULT 'random',
                is_big INTEGER DEFAULT 0,
                chance INTEGER DEFAULT 100,
                react_count INTEGER DEFAULT 1,
                next_index INTEGER DEFAULT 0,
                total_reactions INTEGER DEFAULT 0,
                added_at INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reaction_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                emoji TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS contests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER DEFAULT 0,
                prize TEXT NOT NULL,
                winner_count INTEGER DEFAULT 1,
                status TEXT DEFAULT 'active',
                kind TEXT DEFAULT 'vote',
                winners_json TEXT DEFAULT '[]',
                created_at INTEGER NOT NULL,
                ended_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS contest_participants (
                contest_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                joined_at INTEGER NOT NULL,
                PRIMARY KEY (contest_id, user_id),
                FOREIGN KEY (contest_id) REFERENCES contests(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS contest_votes (
                contest_id INTEGER NOT NULL,
                candidate_id INTEGER NOT NULL,
                voter_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (contest_id, voter_id),
                FOREIGN KEY (contest_id) REFERENCES contests(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS known_members (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                last_seen_at INTEGER DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );
            """
        )
        self._conn.commit()
        try:
            self._conn.execute("ALTER TABLE users ADD COLUMN trial_used INTEGER DEFAULT 0")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass
        try:
            self._conn.execute("ALTER TABLE contests ADD COLUMN kind TEXT DEFAULT 'vote'")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass

    # ---------- Settings ----------

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
            self._conn.commit()

    # ---------- Users ----------

    def upsert_user(
        self,
        user_id: int,
        full_name: str = "",
        username: str = "",
        touch_start: bool = False,
    ) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO users (user_id, full_name, username, last_start_at, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (user_id, full_name, username or "", now, now),
                )
            else:
                if touch_start:
                    self._conn.execute(
                        """
                        UPDATE users
                        SET full_name = ?, username = ?, last_start_at = ?
                        WHERE user_id = ?
                        """,
                        (full_name or row["full_name"], username or "", now, user_id),
                    )
                else:
                    self._conn.execute(
                        "UPDATE users SET full_name = ?, username = ? WHERE user_id = ?",
                        (full_name or row["full_name"], username or "", user_id),
                    )
            self._conn.commit()
            return self.get_user(user_id)  # type: ignore[return-value]

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_all_user_ids(self) -> list[int]:
        with self._lock:
            rows = self._conn.execute("SELECT user_id FROM users").fetchall()
            return [int(r["user_id"]) for r in rows]

    def set_pending(
        self, user_id: int, action: str = "", chat_id: int | None = None
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE users SET pending_action = ?, pending_chat_id = ? WHERE user_id = ?",
                (action, chat_id, user_id),
            )
            self._conn.commit()

    def set_vip(self, user_id: int, days: int | None) -> None:
        """days=None -> cheksiz VIP, days=0 -> VIP olib tashlash, days>0 -> muddatli VIP."""
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO users (user_id, created_at, last_start_at) VALUES (?, ?, ?)",
                    (user_id, now, now),
                )
            if days == 0:
                is_vip, vip_until = 0, 0
            elif days is None:
                is_vip, vip_until = 1, 0
            else:
                is_vip, vip_until = 1, now + days * 86400
            self._conn.execute(
                "UPDATE users SET is_vip = ?, vip_until = ? WHERE user_id = ?",
                (is_vip, vip_until, user_id),
            )
            self._conn.commit()

    def is_user_vip(self, user_id: int) -> bool:
        user = self.get_user(user_id)
        if not user or not user["is_vip"]:
            return False
        vip_until = int(user["vip_until"] or 0)
        if vip_until == 0:
            return True
        return vip_until > int(time.time())

    def claim_free_trial(self, user_id: int, days: int = 3) -> bool:
        """Bir martalik bepul VIP sinov muddatini faollashtiradi."""
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT trial_used, is_vip, vip_until FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is None or int(row["trial_used"] or 0) == 1:
                return False
            current_until = int(row["vip_until"] or 0)
            if int(row["is_vip"] or 0) == 1 and current_until == 0:
                return False
            base = max(now, current_until)
            self._conn.execute(
                """
                UPDATE users
                SET is_vip = 1, vip_until = ?, trial_used = 1, last_start_at = ?
                WHERE user_id = ?
                """,
                (base + days * 86400, now, user_id),
            )
            self._conn.commit()
            return True

    def is_owner_active(self, owner_id: int | None, free_active_days: int) -> bool:
        """Bepul foydalanuvchi oxirgi `/start` dan beri faol ekanligini tekshiradi."""
        if not owner_id:
            return True
        if self.is_user_vip(owner_id):
            return True
        if free_active_days <= 0:
            return True
        user = self.get_user(owner_id)
        if not user:
            return True
        last_start = int(user["last_start_at"] or 0)
        if last_start == 0:
            return True
        return (int(time.time()) - last_start) <= free_active_days * 86400

    # ---------- Chats ----------

    def _row_to_chat(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            emojis = json.loads(data.get("emojis_json") or "[]")
            if not isinstance(emojis, list) or not emojis:
                emojis = list(DEFAULT_EMOJIS)
        except json.JSONDecodeError:
            emojis = list(DEFAULT_EMOJIS)
        data["emojis"] = emojis
        return data

    def upsert_chat(
        self,
        chat_id: int,
        owner_id: int | None,
        title: str,
        username: str = "",
        chat_type: str = "channel",
    ) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO chats (
                        chat_id, owner_id, title, username, chat_type,
                        is_active, emojis_json, mode, is_big, chance,
                        react_count, next_index, total_reactions, added_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, 'random', 0, 100, 1, 0, 0, ?, ?)
                    """,
                    (
                        chat_id,
                        owner_id,
                        title,
                        username or "",
                        chat_type,
                        json.dumps(DEFAULT_EMOJIS, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            else:
                new_owner = owner_id if owner_id is not None else row["owner_id"]
                self._conn.execute(
                    """
                    UPDATE chats
                    SET owner_id = ?, title = ?, username = ?, chat_type = ?, updated_at = ?
                    WHERE chat_id = ?
                    """,
                    (new_owner, title, username or "", chat_type, now, chat_id),
                )
            self._conn.commit()
            return self.get_chat(chat_id)  # type: ignore[return-value]

    def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            return self._row_to_chat(row) if row else None

    def list_user_chats(
        self, owner_id: int, chat_types: tuple[str, ...] | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            if chat_types:
                placeholders = ", ".join("?" for _ in chat_types)
                rows = self._conn.execute(
                    f"""
                    SELECT * FROM chats
                    WHERE owner_id = ? AND chat_type IN ({placeholders})
                    ORDER BY added_at DESC
                    """,
                    (owner_id, *chat_types),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM chats WHERE owner_id = ? ORDER BY added_at DESC",
                    (owner_id,),
                ).fetchall()
            return [self._row_to_chat(r) for r in rows]

    def count_user_contests(self, owner_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM contests c
                JOIN chats ch ON ch.chat_id = c.chat_id
                WHERE ch.owner_id = ?
                """,
                (owner_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def count_user_chats(self, owner_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM chats WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def update_chat(self, chat_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "username",
            "is_active",
            "emojis_json",
            "mode",
            "is_big",
            "chance",
            "react_count",
            "next_index",
            "owner_id",
        }
        if "emojis" in fields:
            fields["emojis_json"] = json.dumps(fields.pop("emojis"), ensure_ascii=False)

        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_chat(chat_id)
        updates["updated_at"] = int(time.time())

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [chat_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE chats SET {set_clause} WHERE chat_id = ?", values
            )
            self._conn.commit()
            return self.get_chat(chat_id)

    def delete_chat(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM chats WHERE chat_id = ?", (chat_id,))
            self._conn.commit()

    def advance_next_index(self, chat_id: int, step: int, mod: int) -> int:
        """Navbatma-navbat (sequential) rejim uchun joriy indeksni qaytaradi va oshiradi."""
        if mod <= 0:
            return 0
        with self._lock:
            row = self._conn.execute(
                "SELECT next_index FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            current = int(row["next_index"]) if row else 0
            new_index = (current + step) % mod
            self._conn.execute(
                "UPDATE chats SET next_index = ? WHERE chat_id = ?",
                (new_index, chat_id),
            )
            self._conn.commit()
            return current % mod

    def record_reaction(self, chat_id: int, message_id: int, emojis: list[str]) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                "UPDATE chats SET total_reactions = total_reactions + ? WHERE chat_id = ?",
                (len(emojis), chat_id),
            )
            self._conn.executemany(
                "INSERT INTO reaction_log (chat_id, message_id, emoji, created_at) VALUES (?, ?, ?, ?)",
                [(chat_id, message_id, emoji, now) for emoji in emojis],
            )
            self._conn.commit()

    def get_stats(self) -> dict[str, int]:
        now = int(time.time())
        with self._lock:
            users = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            vip_users = self._conn.execute(
                "SELECT COUNT(*) FROM users WHERE is_vip = 1 AND (vip_until = 0 OR vip_until > ?)",
                (now,),
            ).fetchone()[0]
            chats = self._conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
            active_chats = self._conn.execute(
                "SELECT COUNT(*) FROM chats WHERE is_active = 1"
            ).fetchone()[0]
            reactions = self._conn.execute(
                "SELECT COALESCE(SUM(total_reactions), 0) FROM chats"
            ).fetchone()[0]
            today_reactions = self._conn.execute(
                "SELECT COUNT(*) FROM reaction_log WHERE created_at >= ?",
                (now - 86400,),
            ).fetchone()[0]
            return {
                "users": int(users),
                "vip_users": int(vip_users),
                "chats": int(chats),
                "active_chats": int(active_chats),
                "reactions": int(reactions),
                "today_reactions": int(today_reactions),
            }

    # ---------- Contests ----------

    def _row_to_contest(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["winners"] = json.loads(data.get("winners_json") or "[]")
        except json.JSONDecodeError:
            data["winners"] = []
        return data

    def create_contest(
        self,
        chat_id: int,
        prize: str,
        winner_count: int = 1,
        message_id: int = 0,
        kind: str = "vote",
    ) -> dict[str, Any]:
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO contests (chat_id, message_id, prize, winner_count, status, kind, created_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?)
                """,
                (chat_id, message_id, prize, max(1, winner_count), kind, now),
            )
            self._conn.commit()
            contest_id = int(cur.lastrowid)
            return self.get_contest(contest_id)  # type: ignore[return-value]

    def set_contest_message_id(self, contest_id: int, message_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE contests SET message_id = ? WHERE id = ?",
                (message_id, contest_id),
            )
            self._conn.commit()

    def get_contest(self, contest_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM contests WHERE id = ?", (contest_id,)
            ).fetchone()
            return self._row_to_contest(row) if row else None

    def get_contest_by_message(self, chat_id: int, message_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM contests
                WHERE chat_id = ? AND message_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (chat_id, message_id),
            ).fetchone()
            return self._row_to_contest(row) if row else None

    def restore_contest(
        self,
        contest_id: int,
        chat_id: int,
        message_id: int,
        prize: str,
        winner_count: int = 1,
        kind: str = "random",
    ) -> dict[str, Any] | None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO contests
                    (id, chat_id, message_id, prize, winner_count, status, kind, created_at)
                VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (contest_id, chat_id, message_id, prize, max(1, winner_count), kind, now),
            )
            self._conn.commit()
            return self.get_contest(contest_id)

    def get_latest_active_contest(self, chat_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM contests
                WHERE chat_id = ? AND status = 'active'
                ORDER BY id DESC LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
            return self._row_to_contest(row) if row else None

    def add_contest_participant(
        self,
        contest_id: int,
        user_id: int,
        full_name: str = "",
        username: str = "",
    ) -> bool:
        """Yangi qatnashchi qo'shilsa True, allaqachon qatnashgan bo'lsa False qaytaradi."""
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO contest_participants
                    (contest_id, user_id, full_name, username, joined_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (contest_id, user_id, full_name, username or "", now),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def get_contest_participants(self, contest_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    p.user_id,
                    p.full_name,
                    p.username,
                    p.joined_at,
                    COUNT(v.voter_id) AS votes
                FROM contest_participants p
                LEFT JOIN contest_votes v
                    ON v.contest_id = p.contest_id AND v.candidate_id = p.user_id
                WHERE p.contest_id = ?
                GROUP BY p.user_id
                ORDER BY votes DESC, p.joined_at ASC
                """,
                (contest_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def cast_contest_vote(
        self, contest_id: int, candidate_id: int, voter_id: int
    ) -> tuple[bool, int]:
        """
        Bitta obunachiga konkursda 1 ta ovoz berish huquqini beradi.
        Qaytaradi: (yangi_ovoz_qabul_qilindimi, nomzodning_jami_ovozi).
        """
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO contest_votes
                    (contest_id, candidate_id, voter_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (contest_id, candidate_id, voter_id, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM contest_votes
                WHERE contest_id = ? AND candidate_id = ?
                """,
                (contest_id, candidate_id),
            ).fetchone()
            return cur.rowcount > 0, int(row["cnt"]) if row else 0

    # ---------- Known Members (for /bor_odamlar) ----------

    def record_known_member(
        self,
        chat_id: int,
        user_id: int,
        full_name: str = "",
        username: str = "",
    ) -> None:
        if not chat_id or not user_id:
            return
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO known_members (chat_id, user_id, full_name, username, last_seen_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE known_members.full_name END,
                    username = CASE WHEN excluded.username != '' THEN excluded.username ELSE known_members.username END,
                    last_seen_at = excluded.last_seen_at
                """,
                (chat_id, user_id, full_name, (username or "").lstrip("@"), now),
            )
            self._conn.commit()

    def remove_known_member(self, chat_id: int, user_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM known_members WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
            self._conn.commit()

    def get_known_members(self, chat_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT user_id, full_name, username, last_seen_at
                FROM known_members
                WHERE chat_id = ?
                ORDER BY last_seen_at DESC
                """,
                (chat_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_known_members(self, chat_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM known_members WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def count_contest_participants(self, contest_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM contest_participants WHERE contest_id = ?",
                (contest_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def finish_contest(
        self,
        contest_id: int,
        winners: list[dict[str, Any]],
        status: str = "finished",
    ) -> dict[str, Any] | None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                UPDATE contests
                SET status = ?, winners_json = ?, ended_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(winners, ensure_ascii=False), now, contest_id),
            )
            self._conn.commit()
            return self.get_contest(contest_id)
