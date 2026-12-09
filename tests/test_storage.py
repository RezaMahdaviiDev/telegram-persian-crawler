"""Tests for models, config, seed loading, and SQLite/JSONL storage."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

# Ensure the workspace root is importable when invoked as `pytest tests/test_storage.py`.
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from telegram_crawler.config import (
    DEFAULT_SEEDS,
    load_seeds,
    parse_args,
    setup_logging,
)
from telegram_crawler.models import (
    ChannelRecord,
    ChannelStatus,
    normalize_username,
)
from telegram_crawler.storage import ChannelStorage


def test_normalize_username_valid_and_invalid() -> None:
    # Valid inputs
    assert normalize_username("  @Zoomit  ") == "zoomit"
    assert normalize_username("https://t.me/Zoomit_News") == "zoomit_news"
    assert normalize_username("http://www.telegram.me/varzesh3/12345") == "varzesh3"
    assert normalize_username("https://telegram.dog/digiato?start=abc#msg") == "digiato"
    assert normalize_username("t.me/isna94/99/") == "isna94"

    # /s/ prefix handling
    assert normalize_username("https://t.me/s/zoomit") is None
    assert normalize_username("https://t.me/s/zoomit", allow_s_prefix=True) == "zoomit"
    assert normalize_username("https://t.me/s/zoomit/42?single", allow_s_prefix=True) == "zoomit"
    assert normalize_username("https://t.me/s/", allow_s_prefix=True) is None
    assert normalize_username("https://t.me/s/zoomit/extra", allow_s_prefix=True) is None

    # Invalid links and usernames
    assert normalize_username("") is None
    assert normalize_username("   ") is None
    assert normalize_username("https://t.me/+AbCdEf12345") is None
    assert normalize_username("https://t.me/joinchat/AbCdEf") is None
    assert normalize_username("https://t.me/c/123456/789") is None
    assert normalize_username("https://t.me/addstickers/my_pack") is None
    assert normalize_username("https://t.me/zoomit/not_a_number") is None
    assert normalize_username("https://example.com/zoomit") is None
    assert normalize_username("user@domain.com") is None
    assert normalize_username("abcd") is None  # too short (<5)
    assert normalize_username("a" * 33) is None  # too long (>32)
    assert normalize_username("1zoomit") is None  # starts with digit
    assert normalize_username("_zoomit") is None  # starts with underscore
    assert normalize_username("zoomit_") is None  # ends with underscore
    assert normalize_username("zoom__it") is None  # double underscore
    assert normalize_username("BotFather") is None  # reserved
    assert normalize_username("telegram") is None  # reserved
    assert normalize_username("share") is None  # reserved


def test_channel_record_to_jsonl_dict() -> None:
    persian = ChannelRecord(
        username="zoomit",
        status=ChannelStatus.COMPLETED,
        title="زومیت",
        subscribers_text="250K subscribers",
        about="فناوری",
        avatar_url="https://cdn.example/avatar.jpg",
        is_verified=True,
        discovered_from=None,
        crawled_at="2026-12-09T10:00:00+00:00",
    )
    d = persian.to_jsonl_dict()
    assert d == {
        "username": "zoomit",
        "status": "completed",
        "is_persian": True,
        "title": "زومیت",
        "subscribers_text": "250K subscribers",
        "about": "فناوری",
        "avatar_url": "https://cdn.example/avatar.jpg",
        "is_verified": True,
        "discovered_from": None,
        "crawled_at": "2026-12-09T10:00:00+00:00",
        "url": "https://t.me/s/zoomit",
    }

    non_persian = ChannelRecord(username="bbcnews", status=ChannelStatus.NON_PERSIAN)
    assert non_persian.to_jsonl_dict()["is_persian"] is False


def test_load_seeds_and_defaults(tmp_path: Path) -> None:
    seeds_path = tmp_path / "seeds.txt"
    seeds_path.write_text(
        "\n".join(
            [
                "# Comment line",
                "",
                "@Zoomit  # inline comment",
                "https://t.me/s/digiato",
                "zoomit",  # duplicate
                "https://t.me/+invite",  # invalid
                "varzesh3",
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_seeds(seeds_path, extra_seeds=["@isna94", "digiato", "botfather"])
    assert loaded == ["zoomit", "digiato", "varzesh3", "isna94"]

    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("# only comments\n\n", encoding="utf-8")
    assert load_seeds(empty_file, use_defaults_if_empty=True) == list(DEFAULT_SEEDS)
    assert load_seeds(empty_file, use_defaults_if_empty=False) == []
    assert load_seeds(tmp_path / "missing.txt", use_defaults_if_empty=True) == list(DEFAULT_SEEDS)


def test_parse_args_and_setup_logging(tmp_path: Path) -> None:
    cfg = parse_args(
        [
            "--db",
            str(tmp_path / "state.db"),
            "--output",
            str(tmp_path / "out.jsonl"),
            "--non-persian-output",
            str(tmp_path / "non_fa.jsonl"),
            "--seeds-file",
            str(tmp_path / "seeds.txt"),
            "--seed",
            "zoomit",
            "--seed",
            "digiato",
            "--workers",
            "5",
            "--min-delay",
            "0.2",
            "--max-delay",
            "0.8",
            "--timeout",
            "15",
            "--max-retries",
            "4",
            "--max-channels",
            "100",
            "--discover-from-non-persian",
            "--retry-errors",
            "--log-file",
            str(tmp_path / "logs" / "crawl.log"),
            "--log-level",
            "DEBUG",
        ]
    )
    assert cfg.db_path == tmp_path / "state.db"
    assert cfg.output_path == tmp_path / "out.jsonl"
    assert cfg.non_persian_output_path == tmp_path / "non_fa.jsonl"
    assert cfg.extra_seeds == ["zoomit", "digiato"]
    assert cfg.workers == 5
    assert cfg.min_delay == 0.2
    assert cfg.max_delay == 0.8
    assert cfg.request_timeout == 15.0
    assert cfg.max_retries == 4
    assert cfg.max_channels == 100
    assert cfg.discover_from_non_persian is True
    assert cfg.retry_errors is True
    assert cfg.log_level == "DEBUG"

    logger = setup_logging(cfg.log_file, cfg.log_level)
    logger.info("شروع خزنده")
    for handler in list(logger.handlers):
        handler.flush()
        logger.removeHandler(handler)
        handler.close()

    log_text = cfg.log_file.read_text(encoding="utf-8")
    assert "شروع خزنده" in log_text


def test_storage_schema_and_deduplication(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    out_path = tmp_path / "out.jsonl"

    async def scenario() -> None:
        with ChannelStorage(db_path, out_path) as storage:
            added1 = await storage.add_candidates(
                ["@Zoomit", "zoomit", "https://t.me/s/digiato", "https://t.me/digiato", "varzesh3", "bad!"],
                discovered_from=None,
            )
            # t.me/s/digiato is rejected by allow_s_prefix=False, https://t.me/digiato is accepted
            assert added1 == 3

            added2 = await storage.add_candidates(["zoomit", "isna94"], discovered_from="zoomit")
            assert added2 == 1

            stats = await storage.get_stats()
            assert stats["pending"] == 4
            assert stats["total"] == 4

    asyncio.run(scenario())

    conn = sqlite3.connect(db_path)
    journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(journal_mode).lower() == "wal"
    indexes = [row[1] for row in conn.execute("PRAGMA index_list('channels');").fetchall()]
    assert "idx_channels_status" in indexes
    conn.close()


def test_storage_concurrent_claims_and_release(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    out_path = tmp_path / "out.jsonl"

    async def scenario() -> None:
        with ChannelStorage(db_path, out_path) as storage:
            await storage.add_candidates(["zoomit", "digiato", "varzesh3", "isna94"])

            claims = await asyncio.gather(
                storage.claim_next_pending(),
                storage.claim_next_pending(),
                storage.claim_next_pending(),
                storage.claim_next_pending(),
                storage.claim_next_pending(),
            )
            claimed_names = [c[0] for c in claims if c is not None]
            assert len(claimed_names) == 4
            assert len(set(claimed_names)) == 4
            assert claims.count(None) == 1

            # Release one claim and confirm it can be claimed again.
            await storage.release_in_flight("varzesh3")
            reclaimed = await storage.claim_next_pending()
            assert reclaimed == ("varzesh3", None)

    asyncio.run(scenario())


def test_storage_save_jsonl_non_persian_and_requeue(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    out_path = tmp_path / "out.jsonl"
    non_fa_path = tmp_path / "non_persian.jsonl"

    async def scenario() -> None:
        with ChannelStorage(db_path, out_path, non_fa_path) as storage:
            await storage.add_candidates(["zoomit"], discovered_from=None)
            await storage.add_candidates(["english_tech", "dead_chan", "flaky_chan"], discovered_from="zoomit")

            # Save COMPLETED with discovered_from preserved from earlier insert (None -> None, or zoomit -> zoomit)
            await storage.save_result(
                ChannelRecord(
                    username="zoomit",
                    status=ChannelStatus.COMPLETED,
                    title="زومیت",
                    subscribers_text="200K",
                    about="رسانه فناوری فارسی",
                    is_verified=True,
                    discovered_from=None,
                    crawled_at="2026-12-09T10:10:00+00:00",
                )
            )

            # Save NON_PERSIAN with discovered_from=None -> preserves "zoomit" from DB
            await storage.save_result(
                ChannelRecord(
                    username="english_tech",
                    status=ChannelStatus.NON_PERSIAN,
                    title="English Tech",
                    discovered_from=None,
                    crawled_at="2026-12-09T10:11:00+00:00",
                )
            )

            # Save INVALID and ERROR (must NOT appear in JSONL outputs)
            await storage.save_result(
                ChannelRecord(username="dead_chan", status=ChannelStatus.INVALID, crawled_at="2026-12-09T10:12:00+00:00")
            )
            await storage.save_result(
                ChannelRecord(username="flaky_chan", status=ChannelStatus.ERROR, crawled_at="2026-12-09T10:13:00+00:00")
            )

            eng_rec = await storage.get_channel("english_tech")
            assert eng_rec is not None
            assert eng_rec.discovered_from == "zoomit"

            stats_before = await storage.get_stats()
            assert stats_before == {
                "pending": 0,
                "completed": 1,
                "non_persian": 1,
                "invalid": 1,
                "error": 1,
                "total": 4,
            }

            requeued = await storage.requeue_errors()
            assert requeued == 1
            claimed = await storage.claim_next_pending()
            assert claimed == ("flaky_chan", "zoomit")

    asyncio.run(scenario())

    out_lines = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]
    assert len(out_lines) == 2
    assert out_lines[0]["username"] == "zoomit"
    assert out_lines[0]["title"] == "زومیت"
    assert out_lines[0]["is_persian"] is True
    assert out_lines[1]["username"] == "english_tech"
    assert out_lines[1]["is_persian"] is False
    assert out_lines[1]["discovered_from"] == "zoomit"

    # Verify ensure_ascii=False wrote literal UTF-8 Persian text
    raw_out = out_path.read_text(encoding="utf-8")
    assert "زومیت" in raw_out
    assert "\\u" not in raw_out

    non_fa_lines = [json.loads(line) for line in non_fa_path.read_text(encoding="utf-8").splitlines()]
    assert len(non_fa_lines) == 1
    assert non_fa_lines[0]["username"] == "english_tech"


def test_storage_resumability_across_reopen(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    out_path = tmp_path / "out.jsonl"

    async def first_run() -> None:
        with ChannelStorage(db_path, out_path) as storage:
            await storage.add_candidates(["zoomit", "digiato"])
            c1 = await storage.claim_next_pending()
            c2 = await storage.claim_next_pending()
            assert c1 == ("zoomit", None)
            assert c2 == ("digiato", None)

            # Complete only zoomit; simulate crash leaving digiato in-flight (still pending in DB).
            await storage.save_result(
                ChannelRecord(username="zoomit", status=ChannelStatus.COMPLETED, title="زومیت")
            )

    async def second_run() -> None:
        with ChannelStorage(db_path, out_path) as storage:
            # digiato should be claimable again; zoomit must NOT be re-claimed.
            claimed = await storage.claim_next_pending()
            assert claimed == ("digiato", None)
            assert await storage.claim_next_pending() is None

            await storage.save_result(
                ChannelRecord(username="digiato", status=ChannelStatus.COMPLETED, title="دیجیاتو")
            )
            stats = await storage.get_stats()
            assert stats["completed"] == 2
            assert stats["pending"] == 0

    asyncio.run(first_run())
    asyncio.run(second_run())

    out_lines = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]
    assert [row["username"] for row in out_lines] == ["zoomit", "digiato"]
