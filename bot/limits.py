"""Stored Telegram request budgets."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


class Limits:
    def __init__(
        self, path: Path, owner_ids: set[int], *, per_user: int = 10, shared: int = 100,
        owner_daily: int = 0, timezone: str = "Asia/Nicosia",
    ):
        self.path = path
        self.owner_ids = owner_ids
        self.per_user = per_user
        self.shared = shared
        self.owner_daily = owner_daily
        self.timezone = ZoneInfo(timezone)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS requests (
                    chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL, day TEXT NOT NULL, owner INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS requests_day ON requests(day, user_id);
                CREATE TABLE IF NOT EXISTS notebook_login_alerts (owner_id INTEGER PRIMARY KEY);
            """)

    def notified_of_login_failure(self) -> set[int]:
        with closing(sqlite3.connect(self.path)) as db:
            return {owner_id for (owner_id,) in db.execute("SELECT owner_id FROM notebook_login_alerts")}

    def remember_login_alert(self, owner_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO notebook_login_alerts VALUES (?)", (owner_id,))

    def clear_login_alerts(self) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM notebook_login_alerts")

    def day(self):
        return datetime.now(self.timezone).date()

    def remaining(self, user_id: int) -> tuple[int | None, int | None]:
        with closing(sqlite3.connect(self.path)) as db:
            return self._remaining(db, user_id, self.day().isoformat())

    def _remaining(self, db: sqlite3.Connection, user_id: int, day: str) -> tuple[int | None, int | None]:
        is_owner = user_id in self.owner_ids
        if is_owner and self.owner_daily == 0:
            return None, None
        (used,) = db.execute(
            "SELECT count(*) FROM requests WHERE day = ? AND user_id = ?", (day, user_id)
        ).fetchone()
        if is_owner:
            return max(0, self.owner_daily - used), None
        (shared_used,) = db.execute(
            "SELECT count(*) FROM requests WHERE day = ? AND owner = 0", (day,)
        ).fetchone()
        return max(0, self.per_user - used), max(0, self.shared - shared_used)

    def reserve(self, chat_id: int, message_id: int, user_id: int) -> str:
        today = self.day()
        day = today.isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM requests WHERE day < ?", ((today - timedelta(days=2)).isoformat(),))
            if db.execute(
                "SELECT 1 FROM requests WHERE chat_id = ? AND message_id = ?", (chat_id, message_id)
            ).fetchone():
                return "duplicate"
            personal, shared = self._remaining(db, user_id, day)
            if personal == 0:
                return "personal"
            if shared == 0:
                return "shared"
            db.execute(
                "INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
                (chat_id, message_id, user_id, day, int(user_id in self.owner_ids)),
            )
            return "accepted"
