"""Tests for the Flask RTL Persian web dashboard."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from telegram_crawler.dashboard import create_app
from telegram_crawler.models import ChannelRecord, ChannelStatus
from telegram_crawler.storage import ChannelStorage


def _seed_sample_db(db_path: Path, output_path: Path) -> None:
    async def _populate() -> None:
        with ChannelStorage(db_path, output_path) as storage:
            await storage.add_candidates(["pending_one"])
            await storage.save_result(
                ChannelRecord(
                    username="zoomit",
                    status=ChannelStatus.COMPLETED,
                    title="زومیت",
                    subscribers_text="250K subscribers",
                    about="اخبار فناوری و تکنولوژی",
                    avatar_url="https://cdn.example.com/zoomit.jpg",
                    is_verified=True,
                    discovered_from=None,
                    crawled_at="2026-12-09T10:00:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="digiato",
                    status=ChannelStatus.COMPLETED,
                    title="دیجیاتو",
                    subscribers_text="180K subscribers",
                    about="پوشش دنیای فناوری",
                    avatar_url=None,
                    is_verified=False,
                    discovered_from="zoomit",
                    crawled_at="2026-12-09T10:01:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="engnews",
                    status=ChannelStatus.NON_PERSIAN,
                    title="English News",
                    subscribers_text="50K subscribers",
                    about="World updates",
                    is_verified=False,
                    discovered_from="zoomit",
                    crawled_at="2026-12-09T10:02:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="bad_chan",
                    status=ChannelStatus.INVALID,
                    crawled_at="2026-12-09T10:03:00+00:00",
                )
            )
            await storage.save_result(
                ChannelRecord(
                    username="flaky_chan",
                    status=ChannelStatus.ERROR,
                    crawled_at="2026-12-09T10:04:00+00:00",
                )
            )

    asyncio.run(_populate())


def test_dashboard_index_and_empty_stats(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    log_path = tmp_path / "missing.log"
    app = create_app(db_path=db_path, log_file=log_path)
    client = app.test_client()

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    html = index_resp.get_data(as_text=True)
    assert 'dir="rtl"' in html
    assert "داشبورد خزنده کانال‌های تلگرام" in html

    stats_resp = client.get("/api/stats")
    assert stats_resp.status_code == 200
    assert stats_resp.get_json() == {
        "pending": 0,
        "completed": 0,
        "non_persian": 0,
        "invalid": 0,
        "error": 0,
        "total": 0,
        "verified": 0,
        "last_crawled_at": None,
    }

    logs_resp = client.get("/api/logs")
    assert logs_resp.status_code == 200
    assert logs_resp.get_json() == {"lines": []}


def test_dashboard_stats_channels_filters_and_pagination(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    output_path = tmp_path / "channels_output.jsonl"
    _seed_sample_db(db_path, output_path)

    app = create_app(db_path=db_path, log_file=tmp_path / "crawler.log")
    client = app.test_client()

    stats = client.get("/api/stats").get_json()
    assert stats["total"] == 6
    assert stats["completed"] == 2
    assert stats["non_persian"] == 1
    assert stats["pending"] == 1
    assert stats["invalid"] == 1
    assert stats["error"] == 1
    assert stats["verified"] == 1
    assert stats["last_crawled_at"] == "2026-12-09T10:04:00+00:00"

    # Filter by status + verified
    res_verified = client.get("/api/channels?status=completed&verified=1").get_json()
    assert res_verified["total"] == 1
    assert res_verified["items"][0]["username"] == "zoomit"
    assert res_verified["items"][0]["is_verified"] is True

    # Search by Persian text in title/about
    res_search = client.get("/api/channels?q=دیجیاتو").get_json()
    assert res_search["total"] == 1
    assert res_search["items"][0]["username"] == "digiato"

    # Pagination
    page1 = client.get("/api/channels?per_page=2&page=1").get_json()
    page2 = client.get("/api/channels?per_page=2&page=2").get_json()
    assert page1["total"] == 6
    assert page1["pages"] == 3
    assert len(page1["items"]) == 2
    assert len(page2["items"]) == 2
    assert {i["username"] for i in page1["items"]}.isdisjoint(
        {i["username"] for i in page2["items"]}
    )


def test_dashboard_seeds_requeue_logs_and_export(tmp_path: Path) -> None:
    db_path = tmp_path / "crawler.db"
    output_path = tmp_path / "channels_output.jsonl"
    log_path = tmp_path / "crawler.log"
    _seed_sample_db(db_path, output_path)
    log_path.write_text(
        "2026-12-09 10:00:00 INFO Starting crawler\n"
        "2026-12-09 10:00:02 INFO Crawled zoomit\n"
        "2026-12-09 10:00:05 WARNING Rate limit 429\n",
        encoding="utf-8",
    )

    app = create_app(db_path=db_path, log_file=log_path)
    client = app.test_client()

    # POST /api/seeds with mixed valid, duplicate, and invalid entries
    seed_resp = client.post(
        "/api/seeds",
        json={"text": "@zoomit\nhttps://t.me/s/varzesh3\nt.me/+invite123\nbad"},
    ).get_json()
    assert seed_resp["added"] == 1
    assert seed_resp["accepted"] == ["zoomit", "varzesh3"]
    assert seed_resp["invalid"] == ["t.me/+invite123", "bad"]

    # POST /api/requeue-errors
    requeue_resp = client.post("/api/requeue-errors").get_json()
    assert requeue_resp == {"requeued": 1}
    stats_after = client.get("/api/stats").get_json()
    assert stats_after["error"] == 0
    assert stats_after["pending"] == 3  # pending_one + varzesh3 + flaky_chan

    # GET /api/logs?lines=2
    logs_resp = client.get("/api/logs?lines=2").get_json()
    assert logs_resp["lines"] == [
        "2026-12-09 10:00:02 INFO Crawled zoomit",
        "2026-12-09 10:00:05 WARNING Rate limit 429",
    ]

    # GET /api/export/jsonl
    export_resp = client.get("/api/export/jsonl")
    assert export_resp.status_code == 200
    assert "attachment" in export_resp.headers["Content-Disposition"]
    lines = [
        json.loads(line)
        for line in export_resp.get_data(as_text=True).strip().splitlines()
    ]
    assert [row["username"] for row in lines] == ["zoomit", "digiato", "engnews"]
    assert lines[0]["is_persian"] is True
    assert lines[2]["is_persian"] is False
