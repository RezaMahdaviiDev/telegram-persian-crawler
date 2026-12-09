"""Tests for the Persian Telegram bot module and CrawlerBotService."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from telegram_crawler.bot import (
    BotConfig,
    CrawlerBotService,
    build_application,
    format_stats_message,
    parse_admin_ids,
)
from telegram_crawler.config import CrawlerConfig
from telegram_crawler.models import ChannelRecord, ChannelStatus
from telegram_crawler.storage import ChannelStorage

_FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _make_config(tmp_path: Path) -> CrawlerConfig:
    seeds_file = tmp_path / "seeds.txt"
    seeds_file.write_text("zoomit_test\n", encoding="utf-8")
    return CrawlerConfig(
        db_path=tmp_path / "crawler.db",
        output_path=tmp_path / "channels_output.jsonl",
        seeds_file=seeds_file,
        workers=2,
        min_delay=0.0,
        max_delay=0.0,
        backoff_base=0.01,
        log_file=tmp_path / "crawler.log",
    )


class _FakeMessage:
    def __init__(self, chat_id: int = 1001) -> None:
        self.chat_id = chat_id
        self.replies: list[dict[str, Any]] = []
        self.documents: list[dict[str, Any]] = []

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        self.replies.append({"text": text, **kwargs})

    async def reply_document(self, document: Any, **kwargs: Any) -> None:
        content = document.read() if hasattr(document, "read") else document
        self.documents.append({"content": content, **kwargs})


class _FakeCallbackQuery:
    def __init__(self, data: str, message: _FakeMessage) -> None:
        self.data = data
        self.message = message
        self.answers: list[dict[str, Any]] = []

    async def answer(self, text: str | None = None, **kwargs: Any) -> None:
        self.answers.append({"text": text, **kwargs})


class _FakeBot:
    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        self.sent_messages.append({"chat_id": chat_id, "text": text, **kwargs})


def _make_update(
    *,
    user_id: int = 42,
    chat_id: int = 1001,
    callback_data: str | None = None,
) -> tuple[Any, _FakeMessage, _FakeCallbackQuery | None]:
    msg = _FakeMessage(chat_id=chat_id)
    cb = _FakeCallbackQuery(callback_data, msg) if callback_data is not None else None
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
        callback_query=cb,
    )
    return update, msg, cb


def test_parse_admin_ids() -> None:
    assert parse_admin_ids(None) == frozenset()
    assert parse_admin_ids("") == frozenset()
    assert parse_admin_ids("111, 222\n333") == frozenset({111, 222, 333})


def test_bot_service_seeds_search_latest_requeue_logs_and_export(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    svc = CrawlerBotService(cfg)

    empty_stats = svc.get_stats()
    assert empty_stats["total"] == 0
    assert empty_stats["is_running"] is False
    assert empty_stats["channels_per_min"] == 0.0
    assert empty_stats["channels_per_hour"] == 0
    assert empty_stats["hubs_count"] == 0

    seed_res = svc.add_seeds(["@zoomit", "https://t.me/s/digiato", "t.me/+bad", "x"])
    assert seed_res["added"] == 2
    assert seed_res["accepted"] == ["zoomit", "digiato"]
    assert seed_res["invalid"] == ["t.me/+bad", "x"]

    # Duplicate insert returns 0 added
    dup_res = svc.add_seeds(["zoomit"])
    assert dup_res["added"] == 0

    # Log reading when missing and when present
    assert svc.read_logs() == []
    cfg.log_file.write_text("line1\nline2\nline3\n", encoding="utf-8")
    assert svc.read_logs(lines=2) == ["line2", "line3"]

    # Check single channel via mocked transport
    persian_html = (_FIXTURES_DIR / "persian_channel.html").read_text(encoding="utf-8")

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/s/zoomit_test":
            return httpx.Response(200, text=persian_html)
        return httpx.Response(404, text="Not found")

    transport = httpx.MockTransport(_handler)

    async def _run_checks() -> None:
        ok_res = await svc.check_single_channel("zoomit_test", transport=transport)
        assert ok_res["ok"] is True
        assert ok_res["record"].status == ChannelStatus.COMPLETED
        assert ok_res["record"].is_verified is True
        assert ok_res["discovered_added"] >= 1

        bad_res = await svc.check_single_channel("missing_chan", transport=transport)
        assert bad_res["ok"] is True
        assert bad_res["record"].status == ChannelStatus.INVALID

        bad_fmt = await svc.check_single_channel("t.me/+invite", transport=transport)
        assert bad_fmt["ok"] is False

    asyncio.run(_run_checks())

    stats = svc.get_stats()
    assert stats["completed"] == 1
    assert stats["invalid"] == 1
    assert stats["verified"] == 1
    assert stats["channels_per_min"] == 0.2
    assert stats["is_running"] is True
    formatted = format_stats_message(stats)
    assert "سرعت:" in formatted
    assert "کانال/دقیقه" in formatted

    latest = svc.latest_channels(limit=5)
    assert len(latest) == 1
    assert latest[0]["username"] == "zoomit_test"

    found = svc.search_channels("فناوری", limit=5)
    assert [row["username"] for row in found] == ["zoomit_test"]

    raw_bytes, count = svc.export_jsonl_bytes()
    assert count == 1
    exported = json.loads(raw_bytes.decode("utf-8").strip())
    assert exported["username"] == "zoomit_test"
    assert exported["is_persian"] is True


def test_bot_service_background_crawl_and_stop(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    svc = CrawlerBotService(cfg)
    persian_html = (_FIXTURES_DIR / "persian_channel.html").read_text(encoding="utf-8")

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/s/zoomit_test":
            return httpx.Response(200, text=persian_html)
        return httpx.Response(404, text="Not found")

    transport = httpx.MockTransport(_handler)
    completed_payloads: list[dict[str, int]] = []

    async def _on_complete(stats: dict[str, int]) -> None:
        completed_payloads.append(stats)

    async def _exercise() -> None:
        assert svc.stop_crawl() is False
        started = await svc.start_crawl(
            max_channels=1,
            on_complete=_on_complete,
            transport=transport,
        )
        assert started is True
        # Second start while running must be rejected
        assert await svc.start_crawl(max_channels=1, transport=transport) is False

        assert svc._crawl_task is not None
        final_stats = await svc._crawl_task
        assert final_stats["completed"] == 1
        assert len(completed_payloads) == 1
        assert svc.is_crawling is False

    asyncio.run(_exercise())


def test_bot_handlers_and_authorization(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    svc = CrawlerBotService(cfg)
    bot_cfg = BotConfig(
        token="123456:TEST_TOKEN",
        admin_ids=frozenset({999}),
        crawler_config=cfg,
    )
    app = build_application(bot_cfg, service=svc)

    # Extract registered handler callbacks by command / pattern
    handlers_by_cmd: dict[str, Any] = {}
    cb_handler = None
    for handler in app.handlers[0]:
        if hasattr(handler, "commands"):
            for cmd in handler.commands:
                handlers_by_cmd[cmd] = handler.callback
        elif hasattr(handler, "pattern"):
            cb_handler = handler.callback

    assert cb_handler is not None

    async def _run_handlers() -> None:
        fake_bot = _FakeBot()
        ctx_empty = SimpleNamespace(args=[], bot=fake_bot)

        # Unauthorized user blocked
        unauth_upd, unauth_msg, _ = _make_update(user_id=123)
        await handlers_by_cmd["start"](unauth_upd, ctx_empty)
        assert "مجاز" in unauth_msg.replies[0]["text"]

        # Authorized user /start
        upd, msg, _ = _make_update(user_id=999)
        await handlers_by_cmd["start"](upd, ctx_empty)
        assert "ربات مدیریت خزنده" in msg.replies[0]["text"]
        assert msg.replies[0]["reply_markup"] is not None

        # /add command
        ctx_add = SimpleNamespace(args=["@varzesh3", "bad"], bot=fake_bot)
        await handlers_by_cmd["add"](upd, ctx_add)
        assert "افزوده‌شده به صف: <code>1</code>" in msg.replies[-1]["text"]

        # /stats command
        await handlers_by_cmd["stats"](upd, ctx_empty)
        assert "کل کانال‌ها: <code>1</code>" in msg.replies[-1]["text"]

        # /export when empty completed/non_persian
        await handlers_by_cmd["export"](upd, ctx_empty)
        assert "رکوردی برای خروجی وجود ندارد" in msg.replies[-1]["text"]

        # Callback query cb:stats
        cb_upd, cb_msg, cb_obj = _make_update(user_id=999, callback_data="cb:stats")
        assert cb_obj is not None
        await cb_handler(cb_upd, ctx_empty)
        assert len(cb_obj.answers) == 1
        assert "وضعیت خزنده" in cb_msg.replies[-1]["text"]

    asyncio.run(_run_handlers())


def test_bot_top_channels_and_hubs_commands(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    now = datetime.now(timezone.utc)

    async def _seed() -> None:
        with ChannelStorage(cfg.db_path, cfg.output_path) as storage:
            await storage.save_result(
                ChannelRecord(
                    username="top_one",
                    status=ChannelStatus.COMPLETED,
                    title="کانال اول",
                    subscribers_text="900K subscribers",
                    subscribers_count=900_000,
                    discovered_count=2,
                    crawled_at=(now - timedelta(minutes=3)).isoformat(),
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="hub_leader",
                    status=ChannelStatus.COMPLETED,
                    title="هاب برتر",
                    subscribers_text="100K subscribers",
                    subscribers_count=100_000,
                    discovered_count=25,
                    crawled_at=(now - timedelta(seconds=15)).isoformat(),
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="foreign_big",
                    status=ChannelStatus.NON_PERSIAN,
                    title="Foreign Big",
                    subscribers_text="5M subscribers",
                    subscribers_count=5_000_000,
                    discovered_count=10,
                    crawled_at=(now - timedelta(minutes=20)).isoformat(),
                )
            )

    asyncio.run(_seed())

    svc = CrawlerBotService(cfg)
    stats = svc.get_stats()
    assert stats["channels_per_min"] == 0.2
    assert stats["channels_per_hour"] == 12
    assert stats["hubs_count"] == 1
    assert stats["is_running"] is True

    top = svc.top_channels(limit=5)
    assert [row["username"] for row in top] == ["top_one", "hub_leader"]

    hubs = svc.top_hubs(limit=5)
    assert [row["username"] for row in hubs] == ["hub_leader", "foreign_big", "top_one"]

    bot_cfg = BotConfig(
        token="123456:TEST_TOKEN",
        admin_ids=frozenset({999}),
        crawler_config=cfg,
    )
    app = build_application(bot_cfg, service=svc)
    handlers_by_cmd: dict[str, Any] = {}
    for handler in app.handlers[0]:
        if hasattr(handler, "commands"):
            for cmd in handler.commands:
                handlers_by_cmd[cmd] = handler.callback

    assert "top" in handlers_by_cmd
    assert "hubs" in handlers_by_cmd

    async def _run() -> None:
        fake_bot = _FakeBot()
        upd, msg, _ = _make_update(user_id=999)

        await handlers_by_cmd["top"](upd, SimpleNamespace(args=["1"], bot=fake_bot))
        top_text = msg.replies[-1]["text"]
        assert "برترین 1 کانال فارسی" in top_text
        assert "@top_one" in top_text
        assert "@hub_leader" not in top_text

        await handlers_by_cmd["hubs"](upd, SimpleNamespace(args=["2"], bot=fake_bot))
        hubs_text = msg.replies[-1]["text"]
        assert "برترین 2 هاب" in hubs_text
        assert "@hub_leader" in hubs_text
        assert "کشف: <code>25</code>" in hubs_text

    asyncio.run(_run())
