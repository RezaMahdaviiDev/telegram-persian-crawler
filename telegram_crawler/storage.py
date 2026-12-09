"""SQLite crawl-queue persistence and streaming JSONL output storage."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

from .models import ChannelRecord, ChannelStatus, normalize_username

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS channels (
    username TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN ('pending', 'completed', 'non_persian', 'invalid', 'error')),
    title TEXT,
    subscribers_text TEXT,
    about TEXT,
    avatar_url TEXT,
    is_verified INTEGER NOT NULL DEFAULT 0,
    discovered_from TEXT,
    crawled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_channels_status ON channels(status);
"""


class ChannelStorage:
    """Resumable SQLite queue and UTF-8 JSONL writer for crawled Telegram channels.

    Concurrency between async workers is coordinated with an ``asyncio.Lock`` and an
    in-memory ``_in_flight`` set. Unfinished rows remain ``pending`` in SQLite so that
    an abrupt crash leaves them ready to resume on the next run.
    """

    def __init__(
        self,
        db_path: Path | str,
        output_path: Path | str,
        non_persian_output_path: Path | str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.output_path = Path(output_path)
        self.non_persian_output_path = (
            Path(non_persian_output_path) if non_persian_output_path is not None else None
        )

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        if self.non_persian_output_path is not None:
            self.non_persian_output_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = asyncio.Lock()
        self._in_flight: set[str] = set()
        self._closed = False

        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

        self._output_fp: TextIO = self.output_path.open("a", encoding="utf-8")
        self._non_persian_fp: TextIO | None = (
            self.non_persian_output_path.open("a", encoding="utf-8")
            if self.non_persian_output_path is not None
            else None
        )

    async def add_candidates(
        self,
        usernames: Iterable[str],
        discovered_from: str | None = None,
    ) -> int:
        """Normalize and insert candidate channels as ``pending``, returning new row count."""
        normalized_rows: list[tuple[str, str, str | None]] = []
        seen: set[str] = set()
        for raw in usernames:
            username = normalize_username(raw, allow_s_prefix=False)
            if username and username not in seen:
                seen.add(username)
                normalized_rows.append((username, ChannelStatus.PENDING.value, discovered_from))

        if not normalized_rows:
            return 0

        async with self._lock:
            before = self._conn.total_changes
            with self._conn:
                self._conn.executemany(
                    """
                    INSERT OR IGNORE INTO channels (username, status, discovered_from)
                    VALUES (?, ?, ?)
                    """,
                    normalized_rows,
                )
            return self._conn.total_changes - before

    async def requeue_errors(self) -> int:
        """Reset all ``error`` channels back to ``pending`` and return the count."""
        async with self._lock:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE channels
                    SET status = ?, crawled_at = NULL
                    WHERE status = ?
                    """,
                    (ChannelStatus.PENDING.value, ChannelStatus.ERROR.value),
                )
            return cursor.rowcount

    async def claim_next_pending(self) -> tuple[str, str | None] | None:
        """Claim the next ``pending`` channel not currently in flight, or return ``None``."""
        async with self._lock:
            cursor = self._conn.execute(
                """
                SELECT username, discovered_from
                FROM channels
                WHERE status = ?
                ORDER BY rowid ASC
                """,
                (ChannelStatus.PENDING.value,),
            )
            for row in cursor:
                username = row["username"]
                if username not in self._in_flight:
                    self._in_flight.add(username)
                    return username, row["discovered_from"]
            return None

    async def release_in_flight(self, username: str) -> None:
        """Release an in-flight claim without modifying its SQLite status."""
        async with self._lock:
            self._in_flight.discard(username.lower())

    async def save_result(self, record: ChannelRecord) -> None:
        """Persist a crawled channel record and stream JSONL output when applicable."""
        username = record.username.lower()
        async with self._lock:
            with self._conn:
                row = self._conn.execute(
                    """
                    INSERT INTO channels (
                        username,
                        status,
                        title,
                        subscribers_text,
                        about,
                        avatar_url,
                        is_verified,
                        discovered_from,
                        crawled_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        status = excluded.status,
                        title = excluded.title,
                        subscribers_text = excluded.subscribers_text,
                        about = excluded.about,
                        avatar_url = excluded.avatar_url,
                        is_verified = excluded.is_verified,
                        discovered_from = COALESCE(excluded.discovered_from, channels.discovered_from),
                        crawled_at = excluded.crawled_at
                    RETURNING discovered_from
                    """,
                    (
                        username,
                        record.status.value,
                        record.title,
                        record.subscribers_text,
                        record.about,
                        record.avatar_url,
                        int(bool(record.is_verified)),
                        record.discovered_from,
                        record.crawled_at,
                    ),
                ).fetchone()

            self._in_flight.discard(username)

            if record.status in (ChannelStatus.COMPLETED, ChannelStatus.NON_PERSIAN):
                # Ensure the serialized JSONL reflects canonical username and preserved discovered_from.
                payload = record.to_jsonl_dict()
                payload["username"] = username
                payload["url"] = f"https://t.me/s/{username}"
                if row is not None:
                    payload["discovered_from"] = row["discovered_from"]
                line = json.dumps(payload, ensure_ascii=False) + "\n"
                self._output_fp.write(line)
                self._output_fp.flush()

                if (
                    self._non_persian_fp is not None
                    and record.status == ChannelStatus.NON_PERSIAN
                ):
                    self._non_persian_fp.write(line)
                    self._non_persian_fp.flush()

    async def get_channel(self, username: str) -> ChannelRecord | None:
        """Fetch a single channel record by username, or ``None`` if absent."""
        key = username.strip().lstrip("@").lower()
        async with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    username,
                    status,
                    title,
                    subscribers_text,
                    about,
                    avatar_url,
                    is_verified,
                    discovered_from,
                    crawled_at
                FROM channels
                WHERE username = ?
                """,
                (key,),
            ).fetchone()
            if row is None:
                return None
            return ChannelRecord(
                username=row["username"],
                status=ChannelStatus(row["status"]),
                title=row["title"],
                subscribers_text=row["subscribers_text"],
                about=row["about"],
                avatar_url=row["avatar_url"],
                is_verified=bool(row["is_verified"]),
                discovered_from=row["discovered_from"],
                crawled_at=row["crawled_at"],
            )

    async def get_stats(self) -> dict[str, int]:
        """Return channel counts grouped by status along with the overall total."""
        stats: dict[str, int] = {status.value: 0 for status in ChannelStatus}
        stats["total"] = 0
        async with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM channels GROUP BY status"
            ).fetchall()
            total = 0
            for row in rows:
                count = int(row["cnt"])
                stats[row["status"]] = count
                total += count
            stats["total"] = total
            return stats

    def close(self) -> None:
        """Close open JSONL file handles and the SQLite connection."""
        if self._closed:
            return
        self._closed = True
        try:
            self._output_fp.flush()
            self._output_fp.close()
        finally:
            try:
                if self._non_persian_fp is not None:
                    self._non_persian_fp.flush()
                    self._non_persian_fp.close()
            finally:
                self._conn.close()

    def __enter__(self) -> ChannelStorage:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()
