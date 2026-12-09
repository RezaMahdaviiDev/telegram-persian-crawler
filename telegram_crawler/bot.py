"""Persian Telegram bot for controlling and monitoring the Telegram channel crawler."""

from __future__ import annotations

import argparse
import asyncio
import html
import io
import json
import logging
import os
import re
import sqlite3
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import httpx
from dotenv import load_dotenv
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from .config import CrawlerConfig, setup_logging
from .engine import CrawlerEngine
from .fetcher import TelegramFetcher
from .models import ChannelRecord, ChannelStatus, normalize_username
from .parser import parse_channel_page
from .persian import detect_persian
from .storage import ChannelStorage, ensure_schema

logger = logging.getLogger(__name__)

_MAX_TG_MESSAGE_LEN = 3900

_CHANNEL_COLUMNS = (
    "username, status, title, subscribers_text, subscribers_count, "
    "discovered_count, about, avatar_url, is_verified, discovered_from, crawled_at"
)

_STATUS_LABELS_FA: dict[str, str] = {
    ChannelStatus.COMPLETED.value: "فارسی (تکمیل‌شده)",
    ChannelStatus.NON_PERSIAN.value: "غیرفارسی",
    ChannelStatus.PENDING.value: "در صف انتظار",
    ChannelStatus.INVALID.value: "نامعتبر / خصوصی",
    ChannelStatus.ERROR.value: "خطا",
}


@dataclass(slots=True)
class BotConfig:
    """Configuration for running the crawler Telegram bot."""

    token: str
    admin_ids: frozenset[int]
    crawler_config: CrawlerConfig


def parse_admin_ids(raw: str | None) -> frozenset[int]:
    """Parse a comma/space-separated list of numeric Telegram user IDs."""
    if not raw:
        return frozenset()
    ids: set[int] = set()
    for part in re.split(r"[\s,;]+", raw.strip()):
        if not part:
            continue
        ids.add(int(part))
    return frozenset(ids)


class CrawlerBotService:
    """Encapsulates database queries, single-channel checks, and background crawl control."""

    def __init__(self, crawler_config: CrawlerConfig) -> None:
        self._config = crawler_config
        self._active_engine: CrawlerEngine | None = None
        self._crawl_task: asyncio.Task[dict[str, int]] | None = None

    @property
    def is_crawling(self) -> bool:
        """Return whether a background crawl task is currently running."""
        return self._crawl_task is not None and not self._crawl_task.done()

    @contextmanager
    def _db_session(self) -> Iterator[sqlite3.Connection]:
        db_path = self._config.db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            ensure_schema(conn)
            conn.commit()
            yield conn
        finally:
            conn.close()

    def get_stats(self) -> dict[str, Any]:
        """Return channel counts, crawl speed, hubs count, last crawl timestamp, and run state."""
        stats: dict[str, Any] = {status.value: 0 for status in ChannelStatus}
        stats["total"] = 0
        stats["verified"] = 0
        stats["last_crawled_at"] = None
        stats["channels_per_min"] = 0.0
        stats["channels_per_hour"] = 0
        stats["hubs_count"] = 0
        stats["is_running"] = self.is_crawling

        now = datetime.now(timezone.utc)
        cutoff_10m = (now - timedelta(minutes=10)).isoformat()
        cutoff_90s = (now - timedelta(seconds=90)).isoformat()

        with self._db_session() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM channels GROUP BY status"
            ).fetchall()
            total = 0
            for row in rows:
                count = int(row["cnt"])
                stats[row["status"]] = count
                total += count
            stats["total"] = total

            extra = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN is_verified = 1 THEN 1 ELSE 0 END) AS verified_cnt,
                    MAX(crawled_at) AS last_crawled_at,
                    SUM(CASE WHEN crawled_at IS NOT NULL AND julianday(crawled_at) >= julianday(?) THEN 1 ELSE 0 END) AS recent_10m_cnt,
                    SUM(CASE WHEN crawled_at IS NOT NULL AND julianday(crawled_at) >= julianday(?) THEN 1 ELSE 0 END) AS recent_90s_cnt,
                    SUM(CASE WHEN status = 'completed' AND COALESCE(discovered_count, 0) >= 3 THEN 1 ELSE 0 END) AS hubs_cnt
                FROM channels
                """,
                (cutoff_10m, cutoff_90s),
            ).fetchone()
            if extra is not None:
                stats["verified"] = int(extra["verified_cnt"] or 0)
                stats["last_crawled_at"] = extra["last_crawled_at"]
                recent_10m = int(extra["recent_10m_cnt"] or 0)
                recent_90s = int(extra["recent_90s_cnt"] or 0)
                cpm = round(recent_10m / 10.0, 1)
                stats["channels_per_min"] = cpm
                stats["channels_per_hour"] = int(round(cpm * 60))
                stats["hubs_count"] = int(extra["hubs_cnt"] or 0)
                stats["is_running"] = self.is_crawling or (recent_90s > 0)

        return stats

    def add_seeds(self, raw_tokens: Iterable[str]) -> dict[str, Any]:
        """Normalize candidate channels and insert unseen entries as ``pending``."""
        accepted: list[str] = []
        invalid: list[str] = []
        seen: set[str] = set()

        for raw in raw_tokens:
            for token in re.split(r"[\s,;]+", str(raw).strip()):
                if not token:
                    continue
                normalized = normalize_username(token, allow_s_prefix=True)
                if normalized is None:
                    invalid.append(token)
                elif normalized not in seen:
                    seen.add(normalized)
                    accepted.append(normalized)

        added = 0
        if accepted:
            rows = [(uname, ChannelStatus.PENDING.value, None) for uname in accepted]
            with self._db_session() as conn:
                before = conn.total_changes
                with conn:
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO channels (username, status, discovered_from)
                        VALUES (?, ?, ?)
                        """,
                        rows,
                    )
                added = conn.total_changes - before

        return {"added": added, "accepted": accepted, "invalid": invalid}

    def search_channels(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search channels by username, title, or about text."""
        q = query.strip()
        if not q:
            return []
        like = f"%{q}%"
        with self._db_session() as conn:
            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                WHERE LOWER(username) LIKE LOWER(?)
                   OR LOWER(COALESCE(title, '')) LIKE LOWER(?)
                   OR LOWER(COALESCE(about, '')) LIKE LOWER(?)
                ORDER BY (status = 'completed') DESC, (crawled_at IS NULL) ASC, crawled_at DESC
                LIMIT ?
                """,
                (like, like, like, max(1, min(limit, 25))),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def latest_channels(
        self,
        limit: int = 10,
        status: str | None = ChannelStatus.COMPLETED.value,
    ) -> list[dict[str, Any]]:
        """Return the most recently crawled channels (defaults to Persian ``completed``)."""
        capped = max(1, min(limit, 25))
        with self._db_session() as conn:
            if status:
                rows = conn.execute(
                    f"""
                    SELECT {_CHANNEL_COLUMNS}
                    FROM channels
                    WHERE status = ?
                    ORDER BY (crawled_at IS NULL) ASC, crawled_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (status, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT {_CHANNEL_COLUMNS}
                    FROM channels
                    ORDER BY (crawled_at IS NULL) ASC, crawled_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (capped,),
                ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def top_channels(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return top Persian ``completed`` channels ordered by subscriber count."""
        capped = max(1, min(limit, 25))
        with self._db_session() as conn:
            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                WHERE status = ?
                ORDER BY COALESCE(subscribers_count, -1) DESC, rowid DESC
                LIMIT ?
                """,
                (ChannelStatus.COMPLETED.value, capped),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def top_hubs(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return top hub channels ordered by newly discovered channel count."""
        capped = max(1, min(limit, 25))
        with self._db_session() as conn:
            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                WHERE COALESCE(discovered_count, 0) > 0
                ORDER BY discovered_count DESC, COALESCE(subscribers_count, -1) DESC, rowid DESC
                LIMIT ?
                """,
                (capped,),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def requeue_errors(self) -> int:
        """Reset all ``error`` channels back to ``pending``."""
        with self._db_session() as conn:
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE channels
                    SET status = ?, crawled_at = NULL
                    WHERE status = ?
                    """,
                    (ChannelStatus.PENDING.value, ChannelStatus.ERROR.value),
                )
            return cursor.rowcount

    def read_logs(self, lines: int = 20) -> list[str]:
        """Read the tail of the configured crawler log file."""
        log_path = self._config.log_file
        if not log_path.exists():
            return []
        capped = max(1, min(lines, 100))
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            return list(deque((line.rstrip("\r\n") for line in fh), maxlen=capped))

    def export_jsonl_bytes(self, status: str | None = None) -> tuple[bytes, int]:
        """Export crawled channels as UTF-8 JSONL bytes and return ``(data, count)``."""
        valid_statuses = {s.value for s in ChannelStatus}
        if status and status.lower() in valid_statuses:
            statuses: tuple[str, ...] = (status.lower(),)
        else:
            statuses = (ChannelStatus.COMPLETED.value, ChannelStatus.NON_PERSIAN.value)

        placeholders = ", ".join("?" for _ in statuses)
        with self._db_session() as conn:
            rows = conn.execute(
                f"""
                SELECT {_CHANNEL_COLUMNS}
                FROM channels
                WHERE status IN ({placeholders})
                ORDER BY rowid ASC
                """,
                statuses,
            ).fetchall()

        lines = [json.dumps(self._row_to_dict(row), ensure_ascii=False) for row in rows]
        payload = ("\n".join(lines) + "\n") if lines else ""
        return payload.encode("utf-8"), len(lines)

    async def check_single_channel(
        self,
        username_raw: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        """Fetch, parse, classify, and persist a single Telegram channel immediately."""
        username = normalize_username(username_raw, allow_s_prefix=True)
        if username is None:
            return {"ok": False, "error": "نام کاربری یا لینک کانال معتبر نیست."}

        crawled_at = datetime.now(timezone.utc).isoformat()
        check_cfg = replace(self._config, min_delay=0.0, max_delay=0.0)

        with ChannelStorage(
            self._config.db_path,
            self._config.output_path,
            self._config.non_persian_output_path,
        ) as storage:
            async with TelegramFetcher(check_cfg, transport=transport) as fetcher:
                fetch_res = await fetcher.fetch_channel(username)

            if fetch_res.error:
                record = ChannelRecord(
                    username=username,
                    status=ChannelStatus.ERROR,
                    crawled_at=crawled_at,
                )
                await storage.save_result(record)
                return {
                    "ok": True,
                    "record": record,
                    "discovered_added": 0,
                    "discovered_total": 0,
                    "detail": fetch_res.error,
                }

            if fetch_res.not_found or fetch_res.redirected_away or not fetch_res.html:
                record = ChannelRecord(
                    username=username,
                    status=ChannelStatus.INVALID,
                    crawled_at=crawled_at,
                )
                await storage.save_result(record)
                return {
                    "ok": True,
                    "record": record,
                    "discovered_added": 0,
                    "discovered_total": 0,
                    "detail": "صفحه پیش‌نمایش عمومی در دسترس نیست یا کانال وجود ندارد.",
                }

            parsed = parse_channel_page(
                username,
                fetch_res.html,
                final_url=fetch_res.final_url,
            )
            if not parsed.is_valid:
                record = ChannelRecord(
                    username=username,
                    status=ChannelStatus.INVALID,
                    crawled_at=crawled_at,
                )
                await storage.save_result(record)
                return {
                    "ok": True,
                    "record": record,
                    "discovered_added": 0,
                    "discovered_total": 0,
                    "detail": parsed.invalid_reason or "کانال نامعتبر است.",
                }

            lang = detect_persian(parsed.title, parsed.about, parsed.sample_texts)
            status = ChannelStatus.COMPLETED if lang.is_persian else ChannelStatus.NON_PERSIAN
            record = ChannelRecord(
                username=username,
                status=status,
                title=parsed.title,
                subscribers_text=parsed.subscribers_text,
                about=parsed.about,
                avatar_url=parsed.avatar_url,
                is_verified=parsed.is_verified,
                crawled_at=crawled_at,
            )
            await storage.save_result(record)

            added = 0
            if parsed.discovered_usernames and (
                lang.is_persian or self._config.discover_from_non_persian
            ):
                added = await storage.add_candidates(
                    parsed.discovered_usernames,
                    discovered_from=username,
                )

            return {
                "ok": True,
                "record": record,
                "discovered_added": added,
                "discovered_total": len(parsed.discovered_usernames),
                "detail": lang.reason,
            }

    async def start_crawl(
        self,
        max_channels: int | None = None,
        on_complete: Callable[[dict[str, int]], Awaitable[None]] | None = None,
        on_error: Callable[[Exception], Awaitable[None]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> bool:
        """Launch ``CrawlerEngine`` in a background asyncio task if idle."""
        if self.is_crawling:
            return False

        run_config = (
            replace(self._config, max_channels=max_channels)
            if max_channels is not None
            else self._config
        )

        async def _runner() -> dict[str, int]:
            try:
                with ChannelStorage(
                    run_config.db_path,
                    run_config.output_path,
                    run_config.non_persian_output_path,
                ) as storage:
                    async with TelegramFetcher(run_config, transport=transport) as fetcher:
                        engine = CrawlerEngine(run_config, storage, fetcher)
                        self._active_engine = engine
                        stats = await engine.run()
                if on_complete is not None:
                    await on_complete(stats)
                return stats
            except Exception as exc:
                logger.exception("Background crawl task failed")
                if on_error is not None:
                    await on_error(exc)
                raise
            finally:
                self._active_engine = None

        self._crawl_task = asyncio.create_task(_runner())
        return True

    def stop_crawl(self) -> bool:
        """Request a graceful stop for the running background crawl, if any."""
        if not self.is_crawling or self._active_engine is None:
            return False
        self._active_engine.request_stop()
        return True

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        username = row["username"]
        status = row["status"]
        return {
            "username": username,
            "status": status,
            "is_persian": status == ChannelStatus.COMPLETED.value,
            "title": row["title"],
            "subscribers_text": row["subscribers_text"],
            "subscribers_count": row["subscribers_count"],
            "discovered_count": int(row["discovered_count"] or 0),
            "about": row["about"],
            "avatar_url": row["avatar_url"],
            "is_verified": bool(row["is_verified"]),
            "discovered_from": row["discovered_from"],
            "crawled_at": row["crawled_at"],
            "url": f"https://t.me/s/{username}",
        }


def _main_keyboard(is_running: bool) -> InlineKeyboardMarkup:
    crawl_button = (
        InlineKeyboardButton("⏹ توقف خزنده", callback_data="cb:stop")
        if is_running
        else InlineKeyboardButton("▶️ شروع خزنده", callback_data="cb:crawl")
    )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 آمار لحظه‌ای", callback_data="cb:stats"),
                crawl_button,
            ],
            [
                InlineKeyboardButton("🆕 آخرین کانال‌ها", callback_data="cb:latest"),
                InlineKeyboardButton("📥 خروجی JSONL", callback_data="cb:export"),
            ],
            [
                InlineKeyboardButton("📜 لاگ‌های اخیر", callback_data="cb:logs"),
                InlineKeyboardButton("🔁 تلاش مجدد خطاها", callback_data="cb:requeue"),
            ],
        ]
    )


def _truncate_html_safe(text: str, limit: int = _MAX_TG_MESSAGE_LEN) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 24] + "\n... (ادامه کوتاه شد)"


def format_stats_message(stats: dict[str, Any]) -> str:
    """Format crawler statistics as an HTML-safe Persian Telegram message."""
    state_str = "🟢 در حال خزش" if stats.get("is_running") else "⚪ متوقف"
    last_crawled = html.escape(str(stats.get("last_crawled_at") or "—"))
    cpm = stats.get("channels_per_min", 0.0)
    cph = stats.get("channels_per_hour", 0)
    hubs_count = stats.get("hubs_count", 0)
    return (
        "<b>📊 وضعیت خزنده کانال‌های تلگرام</b>\n"
        f"• وضعیت اجرا: {state_str}\n"
        f"• سرعت: <code>{cpm}</code> کانال/دقیقه (<code>{cph}</code>/ساعت)\n"
        f"• کل کانال‌ها: <code>{stats.get('total', 0)}</code>\n"
        f"• ✅ فارسی (تکمیل‌شده): <code>{stats.get('completed', 0)}</code>\n"
        f"• 🕸 هاب‌های کشف: <code>{hubs_count}</code>\n"
        f"• ⏳ در صف انتظار: <code>{stats.get('pending', 0)}</code>\n"
        f"• 🌐 غیرفارسی: <code>{stats.get('non_persian', 0)}</code>\n"
        f"• ⛔ نامعتبر / خصوصی: <code>{stats.get('invalid', 0)}</code>\n"
        f"• ⚠️ خطا: <code>{stats.get('error', 0)}</code>\n"
        f"• ☑️ تاییدشده (تیک آبی): <code>{stats.get('verified', 0)}</code>\n"
        f"• 🕒 آخرین خزش: <code>{last_crawled}</code>"
    )


def format_channels_list(
    items: list[dict[str, Any]],
    header: str,
) -> str:
    """Format a list of channel rows as an HTML-safe Persian Telegram message."""
    if not items:
        return f"<b>{html.escape(header)}</b>\nموردی یافت نشد."

    lines = [f"<b>{html.escape(header)}</b>\n"]
    for idx, item in enumerate(items, start=1):
        uname = html.escape(str(item["username"]))
        title = html.escape(str(item.get("title") or f"@{item['username']}"))
        verified = " ☑️" if item.get("is_verified") else ""
        subs = html.escape(str(item.get("subscribers_text") or "نامشخص"))
        disc = int(item.get("discovered_count") or 0)
        disc_part = f" | کشف: <code>{disc}</code>" if disc > 0 else ""
        status_label = _STATUS_LABELS_FA.get(
            str(item.get("status")),
            html.escape(str(item.get("status"))),
        )
        lines.append(
            f"{idx}. <b>{title}</b>{verified} — "
            f"<a href=\"https://t.me/s/{uname}\">@{uname}</a>\n"
            f"   وضعیت: {status_label} | اعضا: <code>{subs}</code>{disc_part}"
        )
    return _truncate_html_safe("\n".join(lines))


def format_single_check_message(result: dict[str, Any]) -> str:
    """Format the result of ``check_single_channel`` for Telegram."""
    if not result.get("ok"):
        return f"❌ {html.escape(str(result.get('error') or 'خطای نامشخص'))}"

    rec: ChannelRecord = result["record"]
    uname = html.escape(rec.username)
    status_label = _STATUS_LABELS_FA.get(rec.status.value, rec.status.value)
    title = html.escape(rec.title or f"@{rec.username}")
    verified = " ☑️" if rec.is_verified else ""
    subs = html.escape(rec.subscribers_text or "—")
    about_raw = (rec.about or "").strip()
    if len(about_raw) > 250:
        about_raw = about_raw[:250] + "…"
    about = html.escape(about_raw or "—")

    return _truncate_html_safe(
        f"<b>🔍 نتیجه بررسی <a href=\"https://t.me/s/{uname}\">@{uname}</a></b>\n"
        f"• عنوان: <b>{title}</b>{verified}\n"
        f"• وضعیت: <b>{html.escape(status_label)}</b>\n"
        f"• اعضا: <code>{subs}</code>\n"
        f"• کانال‌های کشف‌شده جدید: <code>{result.get('discovered_added', 0)}</code> "
        f"(از <code>{result.get('discovered_total', 0)}</code> لینک)\n"
        f"• توضیحات:\n{about}"
    )


def _is_authorized(bot_config: BotConfig, update: Update) -> bool:
    if not bot_config.admin_ids:
        return True
    user = update.effective_user
    return user is not None and user.id in bot_config.admin_ids


async def _reject_unauthorized(update: Update) -> None:
    msg = "⛔ شما مجاز به استفاده از این ربات نیستید."
    if update.callback_query is not None:
        await update.callback_query.answer(msg, show_alert=True)
    elif update.effective_message is not None:
        await update.effective_message.reply_text(msg)


def _parse_count_arg(args: Sequence[str] | None, default: int, maximum: int) -> int:
    """Parse an optional bounded integer count argument from a bot command."""
    if not args:
        return default
    try:
        return max(1, min(maximum, int(args[0])))
    except ValueError:
        return default


def _help_text() -> str:
    return (
        "<b>🤖 ربات مدیریت خزنده کانال‌های فارسی تلگرام</b>\n\n"
        "دستورات قابل استفاده:\n"
        "• /stats — آمار لحظه‌ای دیتابیس و صف\n"
        "• /crawl [تعداد] — شروع خزش در پس‌زمینه (مثلاً <code>/crawl 50</code>)\n"
        "• /stop — توقف امن خزنده\n"
        "• /add &lt;یوزرنیم یا لینک&gt; — افزودن یک یا چند کانال به صف\n"
        "• /check &lt;یوزرنیم&gt; — بررسی فوری یک کانال و ذخیره آن\n"
        "• /search &lt;عبارت&gt; — جستجو در کانال‌های ذخیره‌شده\n"
        "• /latest [تعداد] — نمایش آخرین کانال‌های فارسی\n"
        "• /top [تعداد] — برترین کانال‌های فارسی بر اساس تعداد اعضا\n"
        "• /hubs [تعداد] — برترین هاب‌های کشف کانال\n"
        "• /requeue — بازگرداندن کانال‌های خطادار به صف\n"
        "• /logs [تعداد خط] — مشاهده آخرین لاگ‌ها\n"
        "• /export [وضعیت] — دریافت فایل خروجی <code>JSONL</code>"
    )


def build_application(
    bot_config: BotConfig,
    service: CrawlerBotService | None = None,
) -> Application:
    """Create the ``python-telegram-bot`` ``Application`` with all handlers registered."""
    svc = service or CrawlerBotService(bot_config.crawler_config)

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        await update.effective_message.reply_text(
            _help_text(),
            parse_mode="HTML",
            reply_markup=_main_keyboard(svc.is_crawling),
        )

    async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        stats = svc.get_stats()
        await update.effective_message.reply_text(
            format_stats_message(stats),
            parse_mode="HTML",
            reply_markup=_main_keyboard(svc.is_crawling),
        )

    async def _launch_crawl(
        chat_id: int | None,
        max_channels: int | None,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> str:
        async def _on_complete(final_stats: dict[str, int]) -> None:
            if chat_id is not None:
                text = "✅ <b>خزش به پایان رسید.</b>\n\n" + format_stats_message(
                    {**final_stats, "is_running": False}
                )
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=_main_keyboard(False),
                )

        async def _on_error(exc: Exception) -> None:
            if chat_id is not None:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=f"❌ خطا در اجرای خزنده: <code>{html.escape(str(exc))}</code>",
                    parse_mode="HTML",
                )

        started = await svc.start_crawl(
            max_channels=max_channels,
            on_complete=_on_complete,
            on_error=_on_error,
        )
        if not started:
            return "⏳ خزنده هم‌اکنون در حال اجرا است."
        limit_note = f" (حداکثر {max_channels} کانال)" if max_channels else ""
        return f"▶️ خزنده در پس‌زمینه شروع به کار کرد{limit_note}."

    async def crawl_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return

        max_channels: int | None = None
        if context.args:
            try:
                max_channels = int(context.args[0])
                if max_channels <= 0:
                    raise ValueError
            except ValueError:
                await update.effective_message.reply_text(
                    "❌ تعداد کانال باید یک عدد صحیح مثبت باشد. مثال: <code>/crawl 50</code>",
                    parse_mode="HTML",
                )
                return

        chat_id = update.effective_chat.id if update.effective_chat else None
        msg = await _launch_crawl(chat_id, max_channels, context)
        await update.effective_message.reply_text(
            msg,
            parse_mode="HTML",
            reply_markup=_main_keyboard(svc.is_crawling),
        )

    async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        stopped = svc.stop_crawl()
        msg = (
            "⏹ درخواست توقف امن ارسال شد؛ پس از اتمام درخواست‌های در حال انجام متوقف می‌شود."
            if stopped
            else "⚪ خزنده در حال حاضر فعال نیست."
        )
        await update.effective_message.reply_text(
            msg,
            reply_markup=_main_keyboard(svc.is_crawling),
        )

    async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        if not context.args:
            await update.effective_message.reply_text(
                "لطفاً یوزرنیم یا لینک کانال‌ها را وارد کنید.\nمثال: <code>/add @zoomit digiato</code>",
                parse_mode="HTML",
            )
            return

        res = svc.add_seeds(context.args)
        await update.effective_message.reply_text(
            f"✅ افزوده‌شده به صف: <code>{res['added']}</code>\n"
            f"• معتبر: <code>{len(res['accepted'])}</code>\n"
            f"• نامعتبر: <code>{len(res['invalid'])}</code>",
            parse_mode="HTML",
        )

    async def check_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        if not context.args:
            await update.effective_message.reply_text(
                "لطفاً یوزرنیم کانال را وارد کنید.\nمثال: <code>/check zoomit</code>",
                parse_mode="HTML",
            )
            return

        result = await svc.check_single_channel(context.args[0])
        await update.effective_message.reply_text(
            format_single_check_message(result),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    async def search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        if not context.args:
            await update.effective_message.reply_text(
                "لطفاً عبارت جستجو را وارد کنید.\nمثال: <code>/search فناوری</code>",
                parse_mode="HTML",
            )
            return

        query = " ".join(context.args)
        items = svc.search_channels(query, limit=10)
        await update.effective_message.reply_text(
            format_channels_list(items, f"🔎 نتایج جستجو برای «{query}»"),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    async def latest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return

        limit = _parse_count_arg(context.args, default=10, maximum=20)
        items = svc.latest_channels(limit=limit)
        await update.effective_message.reply_text(
            format_channels_list(items, f"🆕 آخرین {len(items)} کانال فارسی"),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    async def top_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return

        limit = _parse_count_arg(context.args, default=10, maximum=25)
        items = svc.top_channels(limit=limit)
        await update.effective_message.reply_text(
            format_channels_list(items, f"🏆 برترین {len(items)} کانال فارسی (بر اساس اعضا)"),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    async def hubs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return

        limit = _parse_count_arg(context.args, default=10, maximum=25)
        items = svc.top_hubs(limit=limit)
        await update.effective_message.reply_text(
            format_channels_list(items, f"🕸 برترین {len(items)} هاب کشف کانال"),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    async def requeue_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return
        count = svc.requeue_errors()
        await update.effective_message.reply_text(
            f"🔁 تعداد <code>{count}</code> کانال خطادار به صف انتظار بازگردانده شد.",
            parse_mode="HTML",
        )

    async def logs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return

        count = 20
        if context.args:
            try:
                count = max(1, min(50, int(context.args[0])))
            except ValueError:
                count = 20

        lines = svc.read_logs(lines=count)
        if not lines:
            await update.effective_message.reply_text("📜 هنوز لاگی ثبت نشده است.")
            return

        body = html.escape("\n".join(lines))
        text = _truncate_html_safe(f"<b>📜 آخرین لاگ‌ها:</b>\n<pre>{body}</pre>")
        await update.effective_message.reply_text(text, parse_mode="HTML")

    async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        if update.effective_message is None:
            return

        status_arg = context.args[0] if context.args else None
        data, count = svc.export_jsonl_bytes(status=status_arg)
        if count == 0:
            await update.effective_message.reply_text("📭 رکوردی برای خروجی وجود ندارد.")
            return

        buf = io.BytesIO(data)
        buf.name = "channels_export.jsonl"
        await update.effective_message.reply_document(
            document=buf,
            filename="channels_export.jsonl",
            caption=f"📥 خروجی JSONL شامل {count} کانال",
        )

    async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(bot_config, update):
            await _reject_unauthorized(update)
            return
        query = update.callback_query
        if query is None or query.message is None:
            return
        await query.answer()

        action = query.data or ""
        if action == "cb:stats":
            stats = svc.get_stats()
            await query.message.reply_text(
                format_stats_message(stats),
                parse_mode="HTML",
                reply_markup=_main_keyboard(svc.is_crawling),
            )
        elif action == "cb:crawl":
            chat_id = query.message.chat_id
            msg = await _launch_crawl(chat_id, None, context)
            await query.message.reply_text(
                msg,
                parse_mode="HTML",
                reply_markup=_main_keyboard(svc.is_crawling),
            )
        elif action == "cb:stop":
            stopped = svc.stop_crawl()
            msg = (
                "⏹ درخواست توقف امن ارسال شد."
                if stopped
                else "⚪ خزنده در حال حاضر فعال نیست."
            )
            await query.message.reply_text(
                msg,
                reply_markup=_main_keyboard(svc.is_crawling),
            )
        elif action == "cb:latest":
            items = svc.latest_channels(limit=10)
            await query.message.reply_text(
                format_channels_list(items, f"🆕 آخرین {len(items)} کانال فارسی"),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        elif action == "cb:requeue":
            count = svc.requeue_errors()
            await query.message.reply_text(
                f"🔁 تعداد <code>{count}</code> کانال خطادار به صف بازگشت.",
                parse_mode="HTML",
            )
        elif action == "cb:logs":
            lines = svc.read_logs(lines=20)
            if not lines:
                await query.message.reply_text("📜 هنوز لاگی ثبت نشده است.")
                return
            body = html.escape("\n".join(lines))
            await query.message.reply_text(
                _truncate_html_safe(f"<b>📜 آخرین لاگ‌ها:</b>\n<pre>{body}</pre>"),
                parse_mode="HTML",
            )
        elif action == "cb:export":
            data, count = svc.export_jsonl_bytes()
            if count == 0:
                await query.message.reply_text("📭 رکوردی برای خروجی وجود ندارد.")
                return
            buf = io.BytesIO(data)
            buf.name = "channels_export.jsonl"
            await query.message.reply_document(
                document=buf,
                filename="channels_export.jsonl",
                caption=f"📥 خروجی JSONL شامل {count} کانال",
            )

    async def _post_init(application: Application) -> None:
        commands = [
            BotCommand("start", "منوی اصلی و راهنما"),
            BotCommand("stats", "آمار لحظه‌ای خزنده"),
            BotCommand("crawl", "شروع خزش در پس‌زمینه"),
            BotCommand("stop", "توقف امن خزنده"),
            BotCommand("add", "افزودن کانال جدید به صف"),
            BotCommand("check", "بررسی فوری یک کانال"),
            BotCommand("search", "جستجو در کانال‌های ذخیره‌شده"),
            BotCommand("latest", "آخرین کانال‌های فارسی"),
            BotCommand("top", "برترین کانال‌ها بر اساس اعضا"),
            BotCommand("hubs", "برترین هاب‌های کشف کانال"),
            BotCommand("requeue", "تلاش مجدد کانال‌های خطادار"),
            BotCommand("logs", "مشاهده لاگ‌های اخیر"),
            BotCommand("export", "دریافت خروجی JSONL"),
        ]
        try:
            await application.bot.set_my_commands(commands)
        except Exception:
            logger.warning("Could not register Telegram bot command menu", exc_info=True)

    app = ApplicationBuilder().token(bot_config.token).post_init(_post_init).build()
    app.add_handler(CommandHandler(["start", "help"], start_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler(["crawl", "run"], crawl_cmd))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler(["add", "seed"], add_cmd))
    app.add_handler(CommandHandler("check", check_cmd))
    app.add_handler(CommandHandler("search", search_cmd))
    app.add_handler(CommandHandler("latest", latest_cmd))
    app.add_handler(CommandHandler("top", top_cmd))
    app.add_handler(CommandHandler("hubs", hubs_cmd))
    app.add_handler(CommandHandler("requeue", requeue_cmd))
    app.add_handler(CommandHandler("logs", logs_cmd))
    app.add_handler(CommandHandler("export", export_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler, pattern=r"^cb:"))
    return app


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for the Telegram crawler bot."""
    parser = argparse.ArgumentParser(
        description="Run the Persian Telegram bot for controlling the channel crawler."
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Telegram Bot API token (defaults to TELEGRAM_BOT_TOKEN from .env/environment).",
    )
    parser.add_argument(
        "--admin-ids",
        default=None,
        help="Comma-separated numeric Telegram user IDs allowed to control the bot "
        "(defaults to TELEGRAM_ADMIN_IDS).",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("crawler.db"),
        help="Path to the SQLite crawler database (default: crawler.db).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("channels_output.jsonl"),
        help="Path to the JSONL output file (default: channels_output.jsonl).",
    )
    parser.add_argument(
        "--non-persian-output",
        type=Path,
        default=None,
        help="Optional separate JSONL output path for non-Persian channels.",
    )
    parser.add_argument(
        "--seeds-file",
        type=Path,
        default=Path("seeds.txt"),
        help="Path to the seed channels file (default: seeds.txt).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=3,
        help="Number of concurrent crawl workers (default: 3).",
    )
    parser.add_argument(
        "--min-delay",
        type=float,
        default=1.5,
        help="Minimum random delay in seconds between requests (default: 1.5).",
    )
    parser.add_argument(
        "--max-delay",
        type=float,
        default=4.0,
        help="Maximum random delay in seconds between requests (default: 4.0).",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("crawler.log"),
        help="Path to the log file (default: crawler.log).",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: INFO).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Load environment variables, parse arguments, and run the Telegram bot."""
    load_dotenv()
    args = build_arg_parser().parse_args(argv)

    token = (args.token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        raise SystemExit(
            "Error: TELEGRAM_BOT_TOKEN is not set. Provide --token or set it in .env."
        )

    admin_raw = args.admin_ids if args.admin_ids is not None else os.getenv("TELEGRAM_ADMIN_IDS")
    admin_ids = parse_admin_ids(admin_raw)

    crawler_cfg = CrawlerConfig(
        db_path=args.db,
        output_path=args.output,
        non_persian_output_path=args.non_persian_output,
        seeds_file=args.seeds_file,
        workers=max(1, args.workers),
        min_delay=max(0.0, args.min_delay),
        max_delay=max(0.0, args.max_delay),
        log_file=args.log_file,
        log_level=args.log_level,
    )
    setup_logging(crawler_cfg.log_file, crawler_cfg.log_level)

    bot_cfg = BotConfig(
        token=token,
        admin_ids=admin_ids,
        crawler_config=crawler_cfg,
    )
    app = build_application(bot_cfg)
    logger.info("Starting Telegram bot polling (admin restrictions: %s)", bool(admin_ids))
    app.run_polling(drop_pending_updates=True)
    return 0
