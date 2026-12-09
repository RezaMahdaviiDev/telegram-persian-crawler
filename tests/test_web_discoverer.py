"""Tests for LyzemDiscoverer, deep backfill storage queries, and engine feeder."""

from __future__ import annotations

import asyncio
import sqlite3
import urllib.parse
from pathlib import Path

import httpx

from telegram_crawler.config import CrawlerConfig
from telegram_crawler.engine import CrawlerEngine
from telegram_crawler.fetcher import TelegramFetcher
from telegram_crawler.models import ChannelRecord, ChannelStatus
from telegram_crawler.storage import ChannelStorage
from telegram_crawler.web_discoverer import LyzemDiscoverer, extract_lyzem_usernames


def _make_channel_html(title: str, bio: str, next_before: str | None = None) -> str:
    more_link = (
        f'<a class="tme_messages_more" href="/s/test?before={next_before}" '
        f'data-before="{next_before}">Load more</a>'
        if next_before
        else ""
    )
    return f"""
    <html>
      <body>
        <div class="tgme_channel_info">
          <div class="tgme_channel_info_header">
            <div class="tgme_channel_info_header_title"><span>{title}</span></div>
          </div>
          <div class="tgme_channel_info_counter">
            <span class="counter_value">10K</span>
            <span class="counter_type">subscribers</span>
          </div>
          <div class="tgme_channel_info_description">{bio}</div>
        </div>
        <div class="tgme_channel_history">
          {more_link}
          <div class="tgme_widget_message_text">مطالب رسمی فناوری و اخبار ایران</div>
        </div>
      </body>
    </html>
    """


def test_extract_lyzem_usernames_filters_and_normalizes() -> None:
    html = """
    <a href="https://t.me/lyzembot">bot</a>
    <a href="https://t.me/lyzemcom">site</a>
    <a href="https://t.me/s/FarsiTechNews/123">tech</a>
    <a href="https://telegram.me/bazar_bourse">bourse</a>
    <a href="https://t.me/+invite123">invite</a>
    <a href="https://t.me/farsitechnews">dup</a>
    """
    assert extract_lyzem_usernames(html) == ["farsitechnews", "bazar_bourse"]


def test_lyzem_discoverer_pagination_persistence_and_dynamic_keywords(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    out_path = tmp_path / "out.jsonl"

    async def _seed_titles() -> None:
        with ChannelStorage(db_path, out_path) as storage:
            await storage.save_result(
                ChannelRecord(
                    username="ch_one",
                    status=ChannelStatus.COMPLETED,
                    title="برنامه‌نویسی پایتون و هوش مصنوعی",
                    crawled_at="2026-12-09T10:00:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="ch_two",
                    status=ChannelStatus.COMPLETED,
                    title="آموزش پایتون پیشرفته",
                    crawled_at="2026-12-09T10:01:00+00:00",
                )
            )

    asyncio.run(_seed_titles())

    def _handler(req: httpx.Request) -> httpx.Response:
        qs = urllib.parse.parse_qs(req.url.query.decode("utf-8"))
        q = qs.get("q", [""])[0]
        p = qs.get("p", ["1"])[0]
        if q == "پایتون" and p == "1":
            return httpx.Response(200, text='<a href="https://t.me/python_ir">p1</a>')
        if q == "پایتون" and p == "2":
            return httpx.Response(200, text="<div>no results</div>")
        return httpx.Response(200, text=f'<a href="https://t.me/chan_{abs(hash(q)) % 10000}_a">x</a>')

    transport = httpx.MockTransport(_handler)

    async def _run() -> None:
        async with LyzemDiscoverer(
            db_path,
            keywords=["پایتون"],
            delay=0.0,
            max_pages_per_keyword=5,
            transport=transport,
        ) as disc:
            batch1 = await disc.discover_batch(pages_budget=1)
            assert batch1 == ["python_ir"]

        # Reopen to confirm SQLite cursor persisted at next_page=2
        async with LyzemDiscoverer(
            db_path,
            keywords=["پایتون"],
            delay=0.0,
            max_pages_per_keyword=5,
            transport=transport,
        ) as disc2:
            batch2 = await disc2.discover_batch(pages_budget=1)
            assert batch2 == []

            row = disc2._conn.execute(
                "SELECT next_page, exhausted, total_found FROM discovery_cursors WHERE query = 'پایتون'"
            ).fetchone()
            assert row is not None
            assert row["next_page"] == 3
            assert row["exhausted"] == 1
            assert row["total_found"] == 1

            # Check dynamic harvesting from completed titles once initial keywords are exhausted
            harvested = disc2.harvest_dynamic_keywords(limit=10)
            assert harvested >= 1

    asyncio.run(_run())


def test_storage_get_deepenable_channels_and_history_exhausted(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    out_path = tmp_path / "out.jsonl"

    async def _run() -> None:
        with ChannelStorage(db_path, out_path) as storage:
            await storage.save_result(
                ChannelRecord(
                    username="legacy_chan",
                    status=ChannelStatus.COMPLETED,
                    title="کانال قدیمی",
                    pages_crawled=0,
                    discovered_count=10,
                    crawled_at="2026-12-09T10:00:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="cursor_chan",
                    status=ChannelStatus.COMPLETED,
                    title="کانال دارای ادامه",
                    pages_crawled=2,
                    discovered_count=5,
                    last_history_before="500",
                    crawled_at="2026-12-09T10:01:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="done_chan",
                    status=ChannelStatus.COMPLETED,
                    title="کانال تمام‌شده",
                    pages_crawled=2,
                    last_history_before=None,
                    crawled_at="2026-12-09T10:02:00+00:00",
                )
            )

            deepenable = await storage.get_deepenable_channels(max_pages=20, limit=10)
            assert [row[0] for row in deepenable] == ["legacy_chan", "cursor_chan"]

            await storage.mark_hub_recrawled(
                "cursor_chan",
                extra_discovered=2,
                extra_pages=3,
                last_history_before=None,
                crawled_at="2026-12-09T10:05:00+00:00",
                history_exhausted=True,
            )
            deepenable2 = await storage.get_deepenable_channels(max_pages=20, limit=10)
            assert [row[0] for row in deepenable2] == ["legacy_chan"]

    asyncio.run(_run())


def test_engine_watch_with_web_discovery_and_backfill(tmp_path: Path) -> None:
    seeds_file = tmp_path / "seeds.txt"
    seeds_file.write_text("seed_one\n", encoding="utf-8")

    cfg = CrawlerConfig(
        db_path=tmp_path / "crawler.db",
        output_path=tmp_path / "channels_output.jsonl",
        seeds_file=seeds_file,
        workers=2,
        min_delay=0.0,
        max_delay=0.0,
        backoff_base=0.01,
        history_pages=1,
        max_hub_pages=2,
        watch=True,
        enable_web_discovery=True,
        low_watermark=5,
        idle_sleep=0.05,
        log_file=tmp_path / "crawler.log",
    )

    def _tg_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/s/seed_one":
            return httpx.Response(
                200,
                text=_make_channel_html("کانال اول", "کانال فناوری ایران"),
            )
        if req.url.path == "/s/lyzem_found_ch":
            return httpx.Response(
                200,
                text=_make_channel_html("کانال کشف‌شده", "اخبار فناوری و برنامه‌نویسی ایران"),
            )
        return httpx.Response(404, text="Not found")

    def _lyzem_handler(req: httpx.Request) -> httpx.Response:
        if "p=1" in str(req.url):
            return httpx.Response(200, text='<a href="https://t.me/lyzem_found_ch">found</a>')
        return httpx.Response(200, text="empty")

    async def _run() -> None:
        with ChannelStorage(cfg.db_path, cfg.output_path) as storage:
            async with (
                TelegramFetcher(cfg, transport=httpx.MockTransport(_tg_handler)) as fetcher,
                LyzemDiscoverer(
                    cfg.db_path,
                    delay=0.0,
                    max_pages_per_keyword=2,
                    transport=httpx.MockTransport(_lyzem_handler),
                ) as discoverer,
            ):
                engine = CrawlerEngine(cfg, storage, fetcher, discoverer=discoverer)
                task = asyncio.create_task(engine.run())
                for _ in range(40):
                    await asyncio.sleep(0.05)
                    ch = await storage.get_channel("lyzem_found_ch")
                    if ch is not None and ch.status == ChannelStatus.COMPLETED:
                        break
                engine.request_stop()
                stats = await asyncio.wait_for(task, timeout=3.0)
                assert stats["completed"] >= 2

    asyncio.run(_run())
