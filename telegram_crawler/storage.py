"""SQLite crawl-queue persistence and streaming JSONL output storage."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TextIO

from .models import (
    ChannelRecord,
    ChannelStatus,
    classify_candidate_priority,
    normalize_username,
    parse_subscribers_count,
)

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

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("priority", "INTEGER NOT NULL DEFAULT 50"),
    ("mention_count", "INTEGER NOT NULL DEFAULT 1"),
    ("discovered_count", "INTEGER NOT NULL DEFAULT 0"),
    ("subscribers_count", "INTEGER"),
    ("pages_crawled", "INTEGER NOT NULL DEFAULT 0"),
    ("last_history_before", "TEXT"),
)

_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_channels_status ON channels(status);
CREATE INDEX IF NOT EXISTS idx_channels_pending_priority ON channels(status, priority DESC);
CREATE INDEX IF NOT EXISTS idx_channels_subscribers ON channels(status, subscribers_count DESC);
CREATE INDEX IF NOT EXISTS idx_channels_hubs ON channels(status, discovered_count DESC);
CREATE INDEX IF NOT EXISTS idx_channels_crawled_at ON channels(status, crawled_at DESC);
CREATE TABLE IF NOT EXISTS discovery_cursors (
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    next_page INTEGER NOT NULL DEFAULT 1,
    exhausted INTEGER NOT NULL DEFAULT 0,
    total_found INTEGER NOT NULL DEFAULT 0,
    last_run_at TEXT,
    PRIMARY KEY (source, query)
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the ``channels`` table, migrate missing columns, and ensure all indexes exist."""
    conn.executescript(_SCHEMA_SQL)
    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(channels);").fetchall()
    }
    for col_name, col_def in _MIGRATION_COLUMNS:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE channels ADD COLUMN {col_name} {col_def};")
    conn.executescript(_INDEXES_SQL)
    conn.commit()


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
        self._save_counter = 0

        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        ensure_schema(self._conn)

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
        *,
        is_seed: bool = False,
    ) -> int:
        """Normalize and insert candidate channels as ``pending``, returning new row count."""
        normalized_rows: list[tuple[str, str, str | None, int]] = []
        seen: set[str] = set()
        for raw in usernames:
            username = normalize_username(raw, allow_s_prefix=False)
            if username and username not in seen:
                seen.add(username)
                priority = classify_candidate_priority(username, is_seed=is_seed)
                normalized_rows.append(
                    (username, ChannelStatus.PENDING.value, discovered_from, priority)
                )

        if not normalized_rows:
            return 0

        async with self._lock:
            existing: set[str] = set()
            usernames_list = [row[0] for row in normalized_rows]
            for i in range(0, len(usernames_list), 500):
                chunk = usernames_list[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT username FROM channels WHERE username IN ({placeholders})",
                    chunk,
                ).fetchall()
                existing.update(row["username"] for row in rows)

            new_rows = [row for row in normalized_rows if row[0] not in existing]
            existing_rows = [row for row in normalized_rows if row[0] in existing]

            newly_inserted = 0
            with self._conn:
                if new_rows:
                    before = self._conn.total_changes
                    self._conn.executemany(
                        """
                        INSERT OR IGNORE INTO channels (
                            username,
                            status,
                            discovered_from,
                            priority,
                            mention_count
                        )
                        VALUES (?, ?, ?, ?, 1)
                        """,
                        new_rows,
                    )
                    newly_inserted = self._conn.total_changes - before

                if existing_rows:
                    update_params = [(row[3], row[0]) for row in existing_rows]
                    if is_seed:
                        self._conn.executemany(
                            """
                            UPDATE channels
                            SET mention_count = mention_count + 1,
                                priority = CASE
                                    WHEN status = 'pending' THEN MAX(priority, ?)
                                    ELSE priority
                                END
                            WHERE username = ?
                            """,
                            update_params,
                        )
                    else:
                        self._conn.executemany(
                            """
                            UPDATE channels
                            SET mention_count = mention_count + 1,
                                priority = CASE
                                    WHEN status = 'pending' THEN MAX(
                                        priority,
                                        MIN(95, MAX(priority, ?) + 10)
                                    )
                                    ELSE priority
                                END
                            WHERE username = ?
                            """,
                            update_params,
                        )
            return newly_inserted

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
            limit = len(self._in_flight) + 1
            cursor = self._conn.execute(
                """
                SELECT username, discovered_from
                FROM channels
                WHERE status = ?
                ORDER BY priority DESC, rowid ASC
                LIMIT ?
                """,
                (ChannelStatus.PENDING.value, limit),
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
        subscribers_count = (
            record.subscribers_count
            if record.subscribers_count is not None
            else parse_subscribers_count(record.subscribers_text)
        )
        async with self._lock:
            with self._conn:
                row = self._conn.execute(
                    """
                    INSERT INTO channels (
                        username,
                        status,
                        title,
                        subscribers_text,
                        subscribers_count,
                        about,
                        avatar_url,
                        is_verified,
                        discovered_from,
                        crawled_at,
                        discovered_count,
                        pages_crawled,
                        last_history_before
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        status = excluded.status,
                        title = excluded.title,
                        subscribers_text = excluded.subscribers_text,
                        subscribers_count = excluded.subscribers_count,
                        about = excluded.about,
                        avatar_url = excluded.avatar_url,
                        is_verified = excluded.is_verified,
                        discovered_from = COALESCE(excluded.discovered_from, channels.discovered_from),
                        crawled_at = excluded.crawled_at,
                        discovered_count = excluded.discovered_count,
                        pages_crawled = excluded.pages_crawled,
                        last_history_before = COALESCE(excluded.last_history_before, channels.last_history_before)
                    RETURNING discovered_from
                    """,
                    (
                        username,
                        record.status.value,
                        record.title,
                        record.subscribers_text,
                        subscribers_count,
                        record.about,
                        record.avatar_url,
                        int(bool(record.is_verified)),
                        record.discovered_from,
                        record.crawled_at,
                        record.discovered_count,
                        record.pages_crawled,
                        record.last_history_before,
                    ),
                ).fetchone()

            self._in_flight.discard(username)
            self._save_counter += 1
            if self._save_counter % 500 == 0:
                self._conn.execute("PRAGMA wal_checkpoint(PASSIVE);")

            if record.status in (ChannelStatus.COMPLETED, ChannelStatus.NON_PERSIAN):
                # Ensure the serialized JSONL reflects canonical username and preserved discovered_from.
                payload = record.to_jsonl_dict()
                payload["username"] = username
                payload["url"] = f"https://t.me/s/{username}"
                payload["subscribers_count"] = subscribers_count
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

    async def get_due_hubs(
        self,
        min_discovered: int = 3,
        stale_hours: float = 12.0,
        limit: int = 20,
    ) -> list[tuple[str, str | None]]:
        """Return stale completed channels that qualify as high-yield or large hubs."""
        if limit <= 0:
            return []
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(hours=stale_hours)).isoformat()
        async with self._lock:
            rows = self._conn.execute(
                """
                SELECT username, last_history_before
                FROM channels
                WHERE status = ?
                  AND (discovered_count >= ? OR COALESCE(subscribers_count, 0) >= 50000)
                  AND (crawled_at IS NULL OR crawled_at <= ?)
                ORDER BY discovered_count DESC, COALESCE(subscribers_count, 0) DESC
                LIMIT ?
                """,
                (ChannelStatus.COMPLETED.value, min_discovered, cutoff_iso, limit),
            ).fetchall()
            return [(row["username"], row["last_history_before"]) for row in rows]

    async def count_pending(self, min_priority: int = 0) -> int:
        """Return the count of pending channels with at least ``min_priority``."""
        async with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM channels WHERE status = ? AND priority >= ?",
                (ChannelStatus.PENDING.value, min_priority),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0

    async def get_deepenable_channels(
        self,
        max_pages: int = 50,
        limit: int = 10,
    ) -> list[tuple[str, str | None, int]]:
        """Return completed channels that have never been paginated or still have history cursors."""
        if limit <= 0:
            return []
        async with self._lock:
            rows = self._conn.execute(
                """
                SELECT username, last_history_before, pages_crawled
                FROM channels
                WHERE status = ?
                  AND (
                      pages_crawled = 0
                      OR (last_history_before IS NOT NULL AND pages_crawled < ?)
                  )
                ORDER BY (pages_crawled = 0) DESC,
                         discovered_count DESC,
                         COALESCE(subscribers_count, 0) DESC,
                         rowid ASC
                LIMIT ?
                """,
                (ChannelStatus.COMPLETED.value, max_pages, limit),
            ).fetchall()
            return [
                (row["username"], row["last_history_before"], int(row["pages_crawled"]))
                for row in rows
            ]

    async def mark_hub_recrawled(
        self,
        username: str,
        extra_discovered: int,
        extra_pages: int,
        last_history_before: str | None,
        crawled_at: str,
        *,
        history_exhausted: bool = False,
    ) -> None:
        """Incrementally update discovery/page counters and recrawl cursor for a hub channel."""
        key = username.strip().lstrip("@").lower()
        async with self._lock:
            with self._conn:
                if history_exhausted:
                    self._conn.execute(
                        """
                        UPDATE channels
                        SET discovered_count = discovered_count + ?,
                            pages_crawled = pages_crawled + ?,
                            last_history_before = NULL,
                            crawled_at = ?
                        WHERE username = ?
                        """,
                        (extra_discovered, extra_pages, crawled_at, key),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE channels
                        SET discovered_count = discovered_count + ?,
                            pages_crawled = pages_crawled + ?,
                            last_history_before = COALESCE(?, last_history_before),
                            crawled_at = ?
                        WHERE username = ?
                        """,
                        (extra_discovered, extra_pages, last_history_before, crawled_at, key),
                    )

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
                    subscribers_count,
                    about,
                    avatar_url,
                    is_verified,
                    discovered_from,
                    crawled_at,
                    mention_count,
                    discovered_count,
                    pages_crawled,
                    last_history_before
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
                subscribers_count=row["subscribers_count"],
                about=row["about"],
                avatar_url=row["avatar_url"],
                is_verified=bool(row["is_verified"]),
                discovered_from=row["discovered_from"],
                crawled_at=row["crawled_at"],
                mention_count=row["mention_count"],
                discovered_count=row["discovered_count"],
                pages_crawled=row["pages_crawled"],
                last_history_before=row["last_history_before"],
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
