"""SQLite: підписки користувачів і останні відомі графіки."""
from __future__ import annotations

import sqlite3
import time
from datetime import date
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions (
    chat_id    INTEGER NOT NULL,
    region     TEXT    NOT NULL,
    grp        TEXT    NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (chat_id, region, grp)
);
CREATE TABLE IF NOT EXISTS schedules (
    region     TEXT NOT NULL,
    grp        TEXT NOT NULL,
    day        TEXT NOT NULL,
    slots      TEXT NOT NULL,
    updated    TEXT,
    seen_at    INTEGER NOT NULL,
    PRIMARY KEY (region, grp, day)
);
CREATE TABLE IF NOT EXISTS regions_state (
    region       TEXT PRIMARY KEY,
    content_hash TEXT,
    checked_at   INTEGER
);
CREATE TABLE IF NOT EXISTS users (
    chat_id    INTEGER PRIMARY KEY,
    kind       TEXT,             -- private / group / supergroup / channel
    username   TEXT,
    name       TEXT,             -- ім'я та прізвище або назва групи
    first_seen INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL,
    blocked    INTEGER NOT NULL DEFAULT 0,
    night_sound INTEGER NOT NULL DEFAULT 0  -- 1: нічні розсилки зі звуком
);
CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS photo_cache (
    key     TEXT PRIMARY KEY,
    file_id TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)
        if "night_sound" not in {r[1] for r in self.db.execute("PRAGMA table_info(users)")}:  # стара база
            self.db.execute("ALTER TABLE users ADD COLUMN night_sound INTEGER NOT NULL DEFAULT 0")
        # підписники, що з'явилися до появи таблиці users
        self.db.execute(
            "INSERT OR IGNORE INTO users(chat_id, first_seen, last_seen) "
            "SELECT chat_id, MIN(created_at), MAX(created_at) FROM subscriptions GROUP BY chat_id"
        )
        self.db.commit()

    # ------------------------------------------------------------ підписки
    def subscribe(self, chat_id: int, region: str, grp: str) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO subscriptions(chat_id, region, grp, created_at) VALUES (?,?,?,?)",
            (chat_id, region, grp, int(time.time())),
        )
        self.db.commit()
        return cur.rowcount > 0

    def unsubscribe(self, chat_id: int, region: str | None = None, grp: str | None = None) -> int:
        if region is None:
            cur = self.db.execute("DELETE FROM subscriptions WHERE chat_id=?", (chat_id,))
        else:
            cur = self.db.execute(
                "DELETE FROM subscriptions WHERE chat_id=? AND region=? AND grp=?", (chat_id, region, grp)
            )
        self.db.commit()
        return cur.rowcount

    def user_subscriptions(self, chat_id: int) -> list[tuple[str, str]]:
        rows = self.db.execute(
            "SELECT region, grp FROM subscriptions WHERE chat_id=? ORDER BY created_at", (chat_id,)
        ).fetchall()
        return [(r, g) for r, g in rows]

    def subscribers(self, region: str, grp: str) -> list[int]:
        rows = self.db.execute(
            "SELECT chat_id FROM subscriptions WHERE region=? AND grp=?", (region, grp)
        ).fetchall()
        return [r[0] for r in rows]

    def all_subscriptions(self) -> list[tuple[int, str, str]]:
        return self.db.execute(
            "SELECT s.chat_id, s.region, s.grp FROM subscriptions s "
            "LEFT JOIN users u ON u.chat_id = s.chat_id WHERE COALESCE(u.blocked, 0) = 0 "
            "ORDER BY s.chat_id, s.created_at"
        ).fetchall()

    # ------------------------------------------------------------ користувачі
    def touch_user(self, chat_id: int, kind: str | None, username: str | None, name: str | None) -> None:
        now = int(time.time())
        self.db.execute(
            "INSERT INTO users(chat_id, kind, username, name, first_seen, last_seen, blocked) "
            "VALUES (?,?,?,?,?,?,0) ON CONFLICT(chat_id) DO UPDATE SET "
            "kind=COALESCE(excluded.kind, kind), username=excluded.username, "
            "name=COALESCE(excluded.name, name), last_seen=excluded.last_seen, blocked=0",
            (chat_id, kind, username, name, now, now),
        )
        self.db.commit()

    def update_user_info(self, chat_id: int, kind: str | None, username: str | None, name: str | None) -> None:
        self.db.execute(
            "UPDATE users SET kind=COALESCE(?, kind), username=COALESCE(?, username), name=COALESCE(?, name) "
            "WHERE chat_id=?",
            (kind, username, name, chat_id),
        )
        self.db.commit()

    def night_sound(self, chat_id: int) -> bool:
        row = self.db.execute("SELECT night_sound FROM users WHERE chat_id=?", (chat_id,)).fetchone()
        return bool(row and row[0])

    def set_night_sound(self, chat_id: int, on: bool) -> None:
        now = int(time.time())
        self.db.execute(
            "INSERT INTO users(chat_id, first_seen, last_seen, night_sound) VALUES (?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET night_sound=excluded.night_sound",
            (chat_id, now, now, int(on)),
        )
        self.db.commit()

    def mark_blocked(self, chat_id: int) -> None:
        self.db.execute("UPDATE users SET blocked=1 WHERE chat_id=?", (chat_id,))
        self.db.execute("DELETE FROM subscriptions WHERE chat_id=?", (chat_id,))
        self.db.commit()

    def users_without_info(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT chat_id FROM users WHERE name IS NULL AND blocked=0")]

    def active_user_ids(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT chat_id FROM users WHERE blocked=0")]

    def users_list(self, limit: int = 40) -> list[tuple]:
        return self.db.execute(
            "SELECT u.chat_id, u.kind, u.username, u.name, u.first_seen, u.last_seen, u.blocked, "
            "GROUP_CONCAT(s.region || ':' || s.grp, ', ') "
            "FROM users u LEFT JOIN subscriptions s ON s.chat_id = u.chat_id "
            "GROUP BY u.chat_id ORDER BY u.last_seen DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def stats(self) -> dict:
        now = int(time.time())
        q = lambda sql, *a: self.db.execute(sql, a).fetchone()[0]  # noqa: E731
        return {
            "users": q("SELECT COUNT(*) FROM users"),
            "active": q("SELECT COUNT(*) FROM users WHERE blocked=0"),
            "blocked": q("SELECT COUNT(*) FROM users WHERE blocked=1"),
            "groups": q("SELECT COUNT(*) FROM users WHERE kind IN ('group','supergroup','channel')"),
            "subscribed": q("SELECT COUNT(DISTINCT chat_id) FROM subscriptions"),
            "subscriptions": q("SELECT COUNT(*) FROM subscriptions"),
            "new_day": q("SELECT COUNT(*) FROM users WHERE first_seen >= ?", now - 86400),
            "new_week": q("SELECT COUNT(*) FROM users WHERE first_seen >= ?", now - 7 * 86400),
            "seen_day": q("SELECT COUNT(*) FROM users WHERE last_seen >= ?", now - 86400),
            "by_queue": self.db.execute(
                "SELECT region, grp, COUNT(*) c FROM subscriptions GROUP BY region, grp ORDER BY c DESC LIMIT 15"
            ).fetchall(),
        }

    # ------------------------------------------------------------ адміни / службові
    def is_admin(self, user_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM admins WHERE user_id=?", (user_id,)).fetchone() is not None

    def add_admin(self, user_id: int) -> None:
        self.db.execute("INSERT OR IGNORE INTO admins(user_id) VALUES (?)", (user_id,))
        self.db.commit()

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))
        self.db.commit()

    # ------------------------------------------------------------ графіки
    def region_initialized(self, region: str) -> bool:
        return self.db.execute("SELECT 1 FROM regions_state WHERE region=?", (region,)).fetchone() is not None

    def region_hash(self, region: str) -> str | None:
        row = self.db.execute("SELECT content_hash FROM regions_state WHERE region=?", (region,)).fetchone()
        return row[0] if row else None

    def set_region_state(self, region: str, content_hash: str | None) -> None:
        self.db.execute(
            "INSERT INTO regions_state(region, content_hash, checked_at) VALUES (?,?,?) "
            "ON CONFLICT(region) DO UPDATE SET content_hash=excluded.content_hash, checked_at=excluded.checked_at",
            (region, content_hash, int(time.time())),
        )
        self.db.commit()

    def get_slots(self, region: str, grp: str, day: date) -> str | None:
        row = self.db.execute(
            "SELECT slots FROM schedules WHERE region=? AND grp=? AND day=?", (region, grp, day.isoformat())
        ).fetchone()
        return row[0] if row else None

    def day_has_outages(self, region: str, day: date) -> bool:
        """Чи є серед збережених графіків цього дня хоч одне відключення."""
        return self.db.execute(
            "SELECT 1 FROM schedules WHERE region=? AND day=? AND instr(slots, '1') > 0 LIMIT 1",
            (region, day.isoformat()),
        ).fetchone() is not None

    def save_slots(self, region: str, grp: str, day: date, slots: str, updated: str | None) -> None:
        self.db.execute(
            "INSERT INTO schedules(region, grp, day, slots, updated, seen_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(region, grp, day) DO UPDATE SET slots=excluded.slots, updated=excluded.updated, "
            "seen_at=excluded.seen_at",
            (region, grp, day.isoformat(), slots, updated, int(time.time())),
        )

    def commit(self) -> None:
        self.db.commit()

    def prune(self, before: date) -> None:
        self.db.execute("DELETE FROM schedules WHERE day < ?", (before.isoformat(),))
        self.db.execute("DELETE FROM photo_cache WHERE substr(key, 1, 10) < ?", (before.isoformat(),))
        self.db.commit()

    # ------------------------------------------------------------ кеш фото
    def get_photo(self, key: str) -> str | None:
        row = self.db.execute("SELECT file_id FROM photo_cache WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def save_photo(self, key: str, file_id: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO photo_cache(key, file_id) VALUES (?,?)", (key, file_id))
        self.db.commit()
