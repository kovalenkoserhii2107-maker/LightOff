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

    def stats(self) -> tuple[int, int]:
        users = self.db.execute("SELECT COUNT(DISTINCT chat_id) FROM subscriptions").fetchone()[0]
        subs = self.db.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
        return users, subs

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
