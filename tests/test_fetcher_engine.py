"""Tests for TelegramFetcher and CrawlerEngine using httpx.MockTransport."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

from telegram_crawler.config import CrawlerConfig
from telegram_crawler.engine import CrawlerEngine
from telegram_crawler.fetcher import TelegramFetcher, load_proxies
from telegram_crawler.models import ChannelRecord, ChannelStatus
from telegram_crawler.storage import ChannelStorage


def _make_channel_html(
    title: str,
    about: str = "",
    subscribers: str = "12.5K subscribers",
    posts: list[str] | None = None,
    verified: bool = False,
    avatar_url: str = "https://cdn.example.com/avatar.jpg",
    before: str | None = None,
    username: str = "chan",
) -> str:
    verified_html = '<i class="verified-icon"></i>' if verified else ""
    posts_html = "\n".join(
        f'<div class="tgme_widget_message_text js-message_text">{text}</div>'
        for text in (posts or [])
    )
    more_html = (
        f'<a class="tme_messages_more js-messages_more" '
        f'href="/s/{username}?before={before}" data-before="{before}">Load more</a>'
        if before is not None
        else ""
    )
    return f"""<!DOCTYPE html>
<html>
<head><meta property="og:image" content="{avatar_url}"></head>
<body>
  <div class="tgme_channel_info">
    <div class="tgme_channel_info_header">
      <i class="tgme_page_photo_image"><img src="{avatar_url}"></i>
      <div class="tgme_channel_info_header_title">
        <span dir="auto">{title}</span>{verified_html}
      </div>
    </div>
    <div class="tgme_channel_info_counters">
      <div class="tgme_channel_info_counter">
        <span class="counter_value">{subscribers.split()[0]}</span>
        <span class="counter_type">subscribers</span>
      </div>
    </div>
    <div class="tgme_channel_info_description">{about}</div>
  </div>
  <div class="tgme_channel_history">
    {more_html}
    {posts_html}
  </div>
</body>
</html>"""


def _make_config(tmp_path: Path, **overrides: object) -> CrawlerConfig:
    seeds_file = tmp_path / "seeds.txt"
    if not seeds_file.exists():
        seeds_file.write_text("", encoding="utf-8")
    defaults: dict[str, object] = {
        "db_path": tmp_path / "crawler.db",
        "output_path": tmp_path / "channels_output.jsonl",
        "non_persian_output_path": None,
        "seeds_file": seeds_file,
        "extra_seeds": [],
        "workers": 2,
        "min_delay": 0.0,
        "max_delay": 0.0,
        "request_timeout": 5.0,
        "max_retries": 2,
        "backoff_base": 0.01,
        "backoff_max": 0.05,
        "max_channels": None,
        "discover_from_non_persian": False,
        "retry_errors": False,
        "log_file": tmp_path / "crawler.log",
    }
    defaults.update(overrides)
    return CrawlerConfig(**defaults)  # type: ignore[arg-type]


def test_persian_channel_and_graph_discovery(tmp_path: Path) -> None:
    """200 valid Persian channel is saved and discovered links are crawled."""
    persian_seed_html = _make_channel_html(
        title="اخبار فناوری ایران",
        about=(
            "کانال رسمی اخبار فناوری و پژوهش برای کاربران فارسی. "
            "کانال همکار: @tech_child_fa و https://t.me/science_fa "
            "و لینک خصوصی https://t.me/+AbCdEf12345"
        ),
        posts=[
            "این یک پیام فارسی درباره هوش مصنوعی و فناوری است.",
            "ارتباط با ما: info@example.com و کانال @tech_child_fa",
        ],
        verified=True,
    )
    child1_html = _make_channel_html(
        title="کانال فناوری کودک",
        about="معرفی ابزارهای برنامه نویسی و فناوری به زبان فارسی",
        posts=["امروز نسخه جدید پایتون منتشر شد و خیلی سریع است."],
    )
    child2_html = _make_channel_html(
        title="علم و دانش فارسی",
        about="مقالات علمی و پژوهشی به زبان فارسی برای همه",
        posts=["پژوهش جدید درباره ستاره‌شناسی منتشر شده است."],
    )

    pages = {
        "/s/seed_persian": persian_seed_html,
        "/s/tech_child_fa": child1_html,
        "/s/science_fa": child2_html,
    }
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        html = pages.get(request.url.path)
        if html is None:
            return httpx.Response(404, request=request)
        return httpx.Response(200, text=html, request=request)

    config = _make_config(
        tmp_path,
        workers=4,  # workers > len(seeds) exercises Condition wakeup
        extra_seeds=["seed_persian"],
    )

    async def scenario() -> dict[str, int]:
        with ChannelStorage(config.db_path, config.output_path) as storage:
            async with TelegramFetcher(
                config, transport=httpx.MockTransport(handler)
            ) as fetcher:
                engine = CrawlerEngine(config, storage, fetcher)
                return await engine.run()

    stats = asyncio.run(scenario())
    assert stats["completed"] == 3
    assert stats["pending"] == 0
    assert set(requested_paths) == {
        "/s/seed_persian",
        "/s/tech_child_fa",
        "/s/science_fa",
    }

    lines = config.output_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    records = {json.loads(line)["username"]: json.loads(line) for line in lines}
    assert records["seed_persian"]["is_persian"] is True
    assert records["seed_persian"]["is_verified"] is True
    assert records["tech_child_fa"]["discovered_from"] == "seed_persian"
    assert records["science_fa"]["discovered_from"] == "seed_persian"


def test_non_persian_channel_and_discovery_toggle(tmp_path: Path) -> None:
    """Non-Persian channels are marked non_persian and only mined when enabled."""
    arabic_html = _make_channel_html(
        title="أخبار التقنية اليوم",
        about="قناة عربية متخصصة في الأخبار والتكنولوجيا @arabic_child",
        posts=["هذه رسالة عربية تحتوي على أخبار مهمة اليوم في عالم التقنية"],
    )
    child_html = _make_channel_html(
        title="کانال فارسی کشف‌شده",
        about="این کانال فقط فارسی است و برای آزمایش ساخته شده است.",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/s/arabic_root":
            return httpx.Response(200, text=arabic_html, request=request)
        if request.url.path == "/s/arabic_child":
            return httpx.Response(200, text=child_html, request=request)
        return httpx.Response(404, request=request)

    # First with discover_from_non_persian=False
    cfg1 = _make_config(
        tmp_path,
        db_path=tmp_path / "c1.db",
        output_path=tmp_path / "out1.jsonl",
        non_persian_output_path=tmp_path / "non1.jsonl",
        extra_seeds=["arabic_root"],
        discover_from_non_persian=False,
    )

    async def run_with_cfg(cfg: CrawlerConfig) -> dict[str, int]:
        with ChannelStorage(
            cfg.db_path, cfg.output_path, cfg.non_persian_output_path
        ) as storage:
            async with TelegramFetcher(
                cfg, transport=httpx.MockTransport(handler)
            ) as fetcher:
                return await CrawlerEngine(cfg, storage, fetcher).run()

    stats1 = asyncio.run(run_with_cfg(cfg1))
    assert stats1["non_persian"] == 1
    assert stats1["completed"] == 0
    assert cfg1.non_persian_output_path is not None
    non_lines = cfg1.non_persian_output_path.read_text(encoding="utf-8").splitlines()
    assert len(non_lines) == 1
    assert json.loads(non_lines[0])["status"] == "non_persian"

    # Now with discover_from_non_persian=True
    cfg2 = _make_config(
        tmp_path,
        db_path=tmp_path / "c2.db",
        output_path=tmp_path / "out2.jsonl",
        extra_seeds=["arabic_root"],
        discover_from_non_persian=True,
    )
    stats2 = asyncio.run(run_with_cfg(cfg2))
    assert stats2["non_persian"] == 1
    assert stats2["completed"] == 1


def test_not_found_and_redirected_away_mark_invalid(tmp_path: Path) -> None:
    """404, 410, and redirects away from /s/ are classified as invalid."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/s/missing_chan":
            return httpx.Response(404, request=request)
        if request.url.path == "/s/gone_chan":
            return httpx.Response(410, request=request)
        if request.url.path == "/s/redirect_chan":
            return httpx.Response(
                302,
                headers={"Location": "https://t.me/redirect_chan"},
                request=request,
            )
        if request.url.path == "/redirect_chan":
            return httpx.Response(200, text="<html><body>user profile</body></html>", request=request)
        return httpx.Response(404, request=request)

    config = _make_config(
        tmp_path,
        extra_seeds=["missing_chan", "gone_chan", "redirect_chan"],
    )

    async def scenario() -> tuple[dict[str, int], list[ChannelStatus | None]]:
        with ChannelStorage(config.db_path, config.output_path) as storage:
            async with TelegramFetcher(
                config, transport=httpx.MockTransport(handler)
            ) as fetcher:
                stats = await CrawlerEngine(config, storage, fetcher).run()
            statuses = []
            for uname in ("missing_chan", "gone_chan", "redirect_chan"):
                rec = await storage.get_channel(uname)
                statuses.append(rec.status if rec else None)
            return stats, statuses

    stats, statuses = asyncio.run(scenario())
    assert stats["invalid"] == 3
    assert statuses == [
        ChannelStatus.INVALID,
        ChannelStatus.INVALID,
        ChannelStatus.INVALID,
    ]


def test_429_retry_and_recovery(tmp_path: Path) -> None:
    """HTTP 429 triggers global cooldown and succeeds on subsequent retry."""
    calls = 0
    persian_html = _make_channel_html(
        title="اخبار گجت و فناوری",
        about="بهترین کانال فارسی درباره تکنولوژی و برنامه نویسی",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0.01"},
                request=request,
            )
        return httpx.Response(200, text=persian_html, request=request)

    config = _make_config(tmp_path, max_retries=2)

    async def scenario():
        async with TelegramFetcher(
            config, transport=httpx.MockTransport(handler)
        ) as fetcher:
            return await fetcher.fetch_channel("tech_persian")

    result = asyncio.run(scenario())
    assert calls == 2
    assert result.error is None
    assert result.status_code == 200
    assert result.attempts == 2
    assert result.html is not None


def test_timeout_marks_error_and_retry_errors_recovers(tmp_path: Path) -> None:
    """Timeout exhausts retries -> error; retry_errors=True requeues and succeeds."""
    should_timeout = True
    persian_html = _make_channel_html(
        title="کانال رسمی ورزش ایران",
        about="جدیدترین اخبار ورزشی و فوتبال ایران به زبان فارسی",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if should_timeout:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, text=persian_html, request=request)

    cfg1 = _make_config(
        tmp_path,
        extra_seeds=["varzesh_test"],
        max_retries=1,
        retry_errors=False,
    )

    async def run_once(cfg: CrawlerConfig) -> tuple[dict[str, int], ChannelStatus | None]:
        with ChannelStorage(cfg.db_path, cfg.output_path) as storage:
            async with TelegramFetcher(
                cfg, transport=httpx.MockTransport(handler)
            ) as fetcher:
                stats = await CrawlerEngine(cfg, storage, fetcher).run()
            rec = await storage.get_channel("varzesh_test")
            return stats, rec.status if rec else None

    stats1, status1 = asyncio.run(run_once(cfg1))
    assert stats1["error"] == 1
    assert status1 == ChannelStatus.ERROR

    # Now recover with retry_errors=True
    should_timeout = False
    cfg2 = _make_config(
        tmp_path,
        extra_seeds=["varzesh_test"],
        max_retries=1,
        retry_errors=True,
    )
    stats2, status2 = asyncio.run(run_once(cfg2))
    assert stats2["error"] == 0
    assert stats2["completed"] == 1
    assert status2 == ChannelStatus.COMPLETED


def test_max_channels_and_resumability_no_duplicates(tmp_path: Path) -> None:
    """max_channels caps a run and second run resumes without duplicate requests."""
    request_counts: dict[str, int] = {}

    pages = {
        "/s/seed_one": _make_channel_html(
            title="کانال اول فارسی",
            about="اخبار فناوری @chan_two و @chan_three در ایران",
        ),
        "/s/chan_two": _make_channel_html(
            title="کانال دوم فارسی",
            about="برنامه نویسی و آموزش پایتون به زبان فارسی",
        ),
        "/s/chan_three": _make_channel_html(
            title="کانال سوم فارسی",
            about="اخبار رسمی فناوری اطلاعات و وب در ایران",
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        request_counts[request.url.path] = request_counts.get(request.url.path, 0) + 1
        html = pages.get(request.url.path)
        if html is None:
            return httpx.Response(404, request=request)
        return httpx.Response(200, text=html, request=request)

    # Run 1: process at most 1 channel (seed_one), discovering chan_two & chan_three as pending
    cfg1 = _make_config(
        tmp_path,
        workers=1,
        extra_seeds=["seed_one"],
        max_channels=1,
    )

    async def run_engine(cfg: CrawlerConfig) -> dict[str, int]:
        with ChannelStorage(cfg.db_path, cfg.output_path) as storage:
            async with TelegramFetcher(
                cfg, transport=httpx.MockTransport(handler)
            ) as fetcher:
                return await CrawlerEngine(cfg, storage, fetcher).run()

    stats1 = asyncio.run(run_engine(cfg1))
    assert stats1["completed"] == 1
    assert stats1["pending"] == 2
    assert request_counts == {"/s/seed_one": 1}

    # Run 2: resume remaining pending channels without re-fetching seed_one
    cfg2 = _make_config(
        tmp_path,
        workers=2,
        extra_seeds=["seed_one"],
        max_channels=None,
    )
    stats2 = asyncio.run(run_engine(cfg2))
    assert stats2["completed"] == 3
    assert stats2["pending"] == 0
    assert request_counts == {
        "/s/seed_one": 1,
        "/s/chan_two": 1,
        "/s/chan_three": 1,
    }


def test_5xx_retries_exhausted_returns_error(tmp_path: Path) -> None:
    """HTTP 503 retries up to max_retries and returns FetchResult with error."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, request=request)

    config = _make_config(tmp_path, max_retries=2)

    async def scenario():
        async with TelegramFetcher(
            config, transport=httpx.MockTransport(handler)
        ) as fetcher:
            return await fetcher.fetch_channel("server_down_chan")

    result = asyncio.run(scenario())
    assert calls == 3
    assert result.attempts == 3
    assert result.status_code == 503
    assert result.error == "HTTP 503"


def test_engine_request_stop_halts_gracefully(tmp_path: Path) -> None:
    """Calling request_stop() halts engine after active item without losing pending rows."""
    pages = {
        "/s/stop_seed": _make_channel_html(
            title="کانال توقف آزمایشی",
            about="اخبار فناوری @next_one و @next_two در ایران",
        ),
        "/s/next_one": _make_channel_html(
            title="کانال بعدی اول",
            about="اخبار فناوری اطلاعات به زبان فارسی",
        ),
        "/s/next_two": _make_channel_html(
            title="کانال بعدی دوم",
            about="پژوهش و علم به زبان فارسی",
        ),
    }

    engine_ref: dict[str, CrawlerEngine] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/s/stop_seed":
            engine_ref["engine"].request_stop()
        html = pages.get(request.url.path)
        return httpx.Response(200, text=html or "", request=request)

    config = _make_config(tmp_path, workers=1, extra_seeds=["stop_seed"])

    async def scenario() -> dict[str, int]:
        with ChannelStorage(config.db_path, config.output_path) as storage:
            async with TelegramFetcher(
                config, transport=httpx.MockTransport(handler)
            ) as fetcher:
                engine = CrawlerEngine(config, storage, fetcher)
                engine_ref["engine"] = engine
                return await engine.run()

    stats = asyncio.run(scenario())
    assert stats["completed"] == 1
    assert stats["pending"] == 2


def test_engine_cancellation_releases_in_flight(tmp_path: Path) -> None:
    """Task cancellation during fetch releases in-flight claim and keeps channel pending."""
    started = asyncio.Event()

    class HangingFetcher(TelegramFetcher):
        async def fetch_channel(self, username: str):
            started.set()
            await asyncio.sleep(60)
            raise AssertionError("unreachable")

    config = _make_config(tmp_path, workers=1, extra_seeds=["hang_chan"])

    async def scenario() -> tuple[ChannelStatus | None, tuple[str, str | None] | None]:
        with ChannelStorage(config.db_path, config.output_path) as storage:
            async with HangingFetcher(config) as fetcher:
                engine = CrawlerEngine(config, storage, fetcher)
                task = asyncio.create_task(engine.run())
                await started.wait()
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                rec = await storage.get_channel("hang_chan")
                reclaimed = await storage.claim_next_pending()
                return (rec.status if rec else None), reclaimed

    status, reclaimed = asyncio.run(scenario())
    assert status == ChannelStatus.PENDING
    assert reclaimed == ("hang_chan", None)


def test_load_proxies_parses_file_and_handles_missing(tmp_path: Path) -> None:
    """load_proxies ignores comments/blanks and returns [] for None or missing files."""
    assert load_proxies(None) == []
    assert load_proxies(tmp_path / "missing.txt") == []

    proxy_file = tmp_path / "proxies.txt"
    proxy_file.write_text(
        "# Comment line\n\n  http://127.0.0.1:8080  \n# another comment\nsocks5://127.0.0.1:1080\n",
        encoding="utf-8",
    )
    assert load_proxies(proxy_file) == [
        "http://127.0.0.1:8080",
        "socks5://127.0.0.1:1080",
    ]


def test_pagination_early_stop_after_two_zero_pages(tmp_path: Path) -> None:
    """Deep pagination stops early once 2 consecutive history pages yield 0 new channels."""
    requested: list[str] = []
    pages = {
        "/s/paginated_fa": _make_channel_html(
            title="کانال صفحه‌بندی فارسی",
            about="اخبار فناوری ایران @child_p1",
            before="300",
            username="paginated_fa",
        ),
        "/s/paginated_fa?before=300": _make_channel_html(
            title="کانال صفحه‌بندی فارسی",
            posts=["معرفی کانال @child_p2 برای همه"],
            before="200",
            username="paginated_fa",
        ),
        "/s/paginated_fa?before=200": _make_channel_html(
            title="کانال صفحه‌بندی فارسی",
            posts=["تکرار لینک قدیمی @child_p1 بدون کانال جدید"],
            before="100",
            username="paginated_fa",
        ),
        "/s/paginated_fa?before=100": _make_channel_html(
            title="کانال صفحه‌بندی فارسی",
            posts=["پست قدیمی بدون لینک جدید در تاریخچه"],
            before="50",
            username="paginated_fa",
        ),
        "/s/paginated_fa?before=50": _make_channel_html(
            title="کانال صفحه‌بندی فارسی",
            posts=["این صفحه نباید درخواست شود @should_not_reach"],
            username="paginated_fa",
        ),
        "/s/child_p1": _make_channel_html(
            title="فرزند اول فارسی",
            about="اخبار فناوری و دانش به زبان فارسی",
        ),
        "/s/child_p2": _make_channel_html(
            title="فرزند دوم فارسی",
            about="تحلیل و آموزش برنامه نویسی به زبان فارسی",
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        target = request.url.path + (f"?{request.url.query.decode()}" if request.url.query else "")
        requested.append(target)
        html = pages.get(target)
        if html is None:
            return httpx.Response(404, request=request)
        return httpx.Response(200, text=html, request=request)

    config = _make_config(
        tmp_path,
        workers=1,
        extra_seeds=["paginated_fa"],
        history_pages=6,
        max_hub_pages=6,
    )

    async def scenario():
        with ChannelStorage(config.db_path, config.output_path) as storage:
            async with TelegramFetcher(
                config, transport=httpx.MockTransport(handler)
            ) as fetcher:
                stats = await CrawlerEngine(config, storage, fetcher).run()
            rec = await storage.get_channel("paginated_fa")
            return stats, rec

    stats, rec = asyncio.run(scenario())
    assert stats["completed"] == 3
    assert "/s/paginated_fa?before=50" not in requested
    assert "/s/should_not_reach" not in requested
    assert rec is not None
    assert rec.pages_crawled == 4
    assert rec.discovered_count == 2


def test_hub_channel_paginates_deeper_than_normal_channel(tmp_path: Path) -> None:
    """Hub channels paginate up to max_hub_pages while normal channels cap at history_pages."""
    requested: list[str] = []
    pages = {
        "/s/normal_fa": _make_channel_html(
            title="کانال عادی فارسی",
            subscribers="1.2K subscribers",
            about="اخبار فناوری ایران @norm_c1",
            before="100",
            username="normal_fa",
        ),
        "/s/normal_fa?before=100": _make_channel_html(
            title="کانال عادی فارسی",
            posts=["معرفی @norm_c2 در تاریخچه"],
            before="90",
            username="normal_fa",
        ),
        "/s/normal_fa?before=90": _make_channel_html(
            title="کانال عادی فارسی",
            posts=["نباید دیده شود @norm_c3"],
            username="normal_fa",
        ),
        "/s/hub_fa": _make_channel_html(
            title="فهرست کانال‌های فارسی",
            subscribers="80K subscribers",
            about="تبلیغات و معرفی کانال @hub_c1 @hub_c2 @hub_c3",
            before="400",
            username="hub_fa",
        ),
        "/s/hub_fa?before=400": _make_channel_html(
            title="فهرست کانال‌های فارسی",
            posts=["معرفی کانال @hub_c4"],
            before="300",
            username="hub_fa",
        ),
        "/s/hub_fa?before=300": _make_channel_html(
            title="فهرست کانال‌های فارسی",
            posts=["معرفی کانال @hub_c5"],
            before="200",
            username="hub_fa",
        ),
        "/s/hub_fa?before=200": _make_channel_html(
            title="فهرست کانال‌های فارسی",
            posts=["معرفی کانال @hub_c6"],
            before="100",
            username="hub_fa",
        ),
        "/s/hub_fa?before=100": _make_channel_html(
            title="فهرست کانال‌های فارسی",
            posts=["فراتر از حد هاب @hub_c7"],
            username="hub_fa",
        ),
    }

    for child in ("norm_c1", "norm_c2", "hub_c1", "hub_c2", "hub_c3", "hub_c4", "hub_c5", "hub_c6"):
        pages[f"/s/{child}"] = _make_channel_html(
            title=f"کانال {child}",
            about="کانال علمی و فناوری به زبان فارسی",
        )

    def handler(request: httpx.Request) -> httpx.Response:
        target = request.url.path + (f"?{request.url.query.decode()}" if request.url.query else "")
        requested.append(target)
        html = pages.get(target)
        if html is None:
            return httpx.Response(404, request=request)
        return httpx.Response(200, text=html, request=request)

    config = _make_config(
        tmp_path,
        workers=2,
        extra_seeds=["normal_fa", "hub_fa"],
        history_pages=2,
        max_hub_pages=4,
        hub_min_discovered=3,
    )

    async def scenario():
        with ChannelStorage(config.db_path, config.output_path) as storage:
            async with TelegramFetcher(
                config, transport=httpx.MockTransport(handler)
            ) as fetcher:
                stats = await CrawlerEngine(config, storage, fetcher).run()
            normal_rec = await storage.get_channel("normal_fa")
            hub_rec = await storage.get_channel("hub_fa")
            return stats, normal_rec, hub_rec

    stats, normal_rec, hub_rec = asyncio.run(scenario())
    assert stats["completed"] == 10
    assert "/s/normal_fa?before=90" not in requested
    assert "/s/hub_fa?before=100" not in requested
    assert normal_rec is not None and normal_rec.pages_crawled == 2
    assert hub_rec is not None and hub_rec.pages_crawled == 4
    assert hub_rec.subscribers_count == 80000


def test_aimd_delay_multiplier_bump_and_decay(tmp_path: Path) -> None:
    """AIMD doubles multiplier on 429 and decays by 0.85x after 50 consecutive 200s."""
    call_count = 0
    html = _make_channel_html(title="کانال آزمایشی", about="توضیحات فارسی کانال")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, request=request)
        return httpx.Response(200, text=html, request=request)

    config = _make_config(tmp_path, max_retries=2, adaptive_delay=True)

    async def scenario() -> tuple[float, float, float]:
        async with TelegramFetcher(
            config, transport=httpx.MockTransport(handler)
        ) as fetcher:
            res1 = await fetcher.fetch_channel("aimd_chan")
            assert res1.status_code == 200
            after_429 = fetcher.current_delay_multiplier

            for _ in range(49):
                res = await fetcher.fetch_channel("aimd_chan")
                assert res.status_code == 200
            after_50_ok = fetcher.current_delay_multiplier

        no_aimd_cfg = _make_config(tmp_path, max_retries=2, adaptive_delay=False)
        call_count_disabled = 0

        def handler_disabled(request: httpx.Request) -> httpx.Response:
            nonlocal call_count_disabled
            call_count_disabled += 1
            if call_count_disabled == 1:
                return httpx.Response(429, headers={"Retry-After": "0"}, request=request)
            return httpx.Response(200, text=html, request=request)

        async with TelegramFetcher(
            no_aimd_cfg, transport=httpx.MockTransport(handler_disabled)
        ) as fetcher_disabled:
            await fetcher_disabled.fetch_channel("aimd_chan")
            disabled_mult = fetcher_disabled.current_delay_multiplier

        return after_429, after_50_ok, disabled_mult

    after_429, after_50_ok, disabled_mult = asyncio.run(scenario())
    assert after_429 == 2.0
    assert abs(after_50_ok - 1.7) < 1e-9
    assert disabled_mult == 1.0


def test_watch_mode_hub_recrawl_and_request_stop(tmp_path: Path) -> None:
    """--watch refills via due hub recrawls and exits cleanly on request_stop()."""
    engine_ref: dict[str, CrawlerEngine] = {}
    crawled_fresh: set[str] = set()

    pages = {
        "/s/hub_watch": _make_channel_html(
            title="کانال جامع تبلیغات فارسی",
            subscribers="90K subscribers",
            about="معرفی کانال @fresh_one",
            before="500",
            username="hub_watch",
        ),
        "/s/hub_watch?before=500": _make_channel_html(
            title="کانال جامع تبلیغات فارسی",
            posts=["معرفی کانال جدید @fresh_two در تاریخچه"],
            username="hub_watch",
        ),
        "/s/fresh_one": _make_channel_html(
            title="کانال تازه اول",
            about="اخبار فناوری و دانش به زبان فارسی",
        ),
        "/s/fresh_two": _make_channel_html(
            title="کانال تازه دوم",
            about="برنامه نویسی و هوش مصنوعی به زبان فارسی",
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        target = request.url.path + (f"?{request.url.query.decode()}" if request.url.query else "")
        if request.url.path in ("/s/fresh_one", "/s/fresh_two"):
            crawled_fresh.add(request.url.path)
            if crawled_fresh == {"/s/fresh_one", "/s/fresh_two"}:
                engine_ref["engine"].request_stop()
        html = pages.get(target)
        if html is None:
            return httpx.Response(404, request=request)
        return httpx.Response(200, text=html, request=request)

    config = _make_config(
        tmp_path,
        workers=2,
        watch=True,
        idle_sleep=0.05,
        hub_min_discovered=3,
        hub_recrawl_hours=12.0,
    )

    async def scenario():
        stale_iso = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with ChannelStorage(config.db_path, config.output_path) as storage:
            await storage.save_result(
                ChannelRecord(
                    username="hub_watch",
                    status=ChannelStatus.COMPLETED,
                    title="کانال جامع تبلیغات فارسی",
                    subscribers_text="90K subscribers",
                    subscribers_count=90000,
                    discovered_count=5,
                    pages_crawled=2,
                    crawled_at=stale_iso,
                )
            )
            async with TelegramFetcher(
                config, transport=httpx.MockTransport(handler)
            ) as fetcher:
                engine = CrawlerEngine(config, storage, fetcher)
                engine_ref["engine"] = engine
                stats = await asyncio.wait_for(engine.run(), timeout=5.0)
            hub_rec = await storage.get_channel("hub_watch")
            return stats, hub_rec

    stats, hub_rec = asyncio.run(scenario())
    assert stats["completed"] == 3
    assert stats["pending"] == 0
    assert hub_rec is not None
    assert hub_rec.discovered_count >= 7
    assert hub_rec.pages_crawled >= 4


