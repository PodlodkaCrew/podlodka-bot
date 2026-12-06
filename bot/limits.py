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
        team_chat_id: int | None = None, team_per_user: int = 40, team_shared: int = 200,
    ):
        self.path = path
        self.owner_ids = owner_ids
        self.per_user = per_user
        self.shared = shared
        self.owner_daily = owner_daily
        self.team_chat_id = team_chat_id
        self.team_per_user = team_per_user
        self.team_shared = team_shared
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

    def remaining(self, user_id: int, chat_id: int | None = None) -> tuple[int | None, int | None]:
        with closing(sqlite3.connect(self.path)) as db:
            return self._remaining(db, user_id, self.day().isoformat(), chat_id)

    def _remaining(self, db: sqlite3.Connection, user_id: int, day: str,
                   chat_id: int | None) -> tuple[int | None, int | None]:
        if user_id in self.owner_ids:
            if self.owner_daily == 0:
                return None, None
            (used,) = db.execute(
                "SELECT count(*) FROM requests WHERE day = ? AND user_id = ?", (day, user_id)
            ).fetchone()
            return max(0, self.owner_daily - used), None

        team = self.team_chat_id is not None and chat_id == self.team_chat_id
        scope = "chat_id = ?" if team else "chat_id IS NOT ?"
        used, shared_used = db.execute(
            f"""
            SELECT count(*) FILTER (WHERE user_id = ?), count(*) FILTER (WHERE owner = 0)
            FROM requests WHERE day = ? AND {scope}
            """,
            (user_id, day, self.team_chat_id),
        ).fetchone()
        per_user, shared = (self.team_per_user, self.team_shared) if team else (self.per_user, self.shared)
        return max(0, per_user - used), max(0, shared - shared_used)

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
            personal, shared = self._remaining(db, user_id, day, chat_id)
            if personal == 0:
                return "personal"
            if shared == 0:
                return "shared"
            db.execute(
                "INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
                (chat_id, message_id, user_id, day, int(user_id in self.owner_ids)),
            )
            return "accepted"
