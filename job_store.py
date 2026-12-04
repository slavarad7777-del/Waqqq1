"""Album receipts for resumable Telegram delivery."""

import json
import sqlite3
import time
from pathlib import Path


class AlbumReceipts:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS album_receipts (
                user_id INTEGER, job TEXT, first INTEGER,
                count INTEGER NOT NULL, total INTEGER NOT NULL,
                state TEXT NOT NULL, message_ids TEXT NOT NULL, updated REAL NOT NULL,
                PRIMARY KEY (user_id, job, first)
            )
        """)
        self.clean_after = 0

    def get(self, user_id: int, job: str, first: int):
        return self.db.execute(
            "SELECT count, total, state FROM album_receipts WHERE user_id = ? AND job = ? AND first = ?",
            (user_id, job, first),
        ).fetchone()

    def save(self, user_id: int, job: str, first: int, count: int, total: int,
             state: str, message_ids: list[int] | None = None) -> None:
        now = time.time()
        with self.db:
            if now > self.clean_after:
                self.db.execute("DELETE FROM album_receipts WHERE updated < ?", (now - 3 * 86400,))
                self.clean_after = now + 3600
            self.db.execute("""
                INSERT INTO album_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, job, first) DO UPDATE SET
                    state = excluded.state, message_ids = excluded.message_ids, updated = excluded.updated
            """, (user_id, job, first, count, total, state, json.dumps(message_ids or []), now))

    def remove(self, user_id: int, job: str, first: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM album_receipts WHERE user_id = ? AND job = ? AND first = ?",
                            (user_id, job, first))

    def close(self) -> None:
        self.db.close()
