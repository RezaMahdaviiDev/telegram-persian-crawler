"""Configuration, seed loading, logging setup, and CLI argument parsing."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .models import normalize_username

DEFAULT_SEEDS: tuple[str, ...] = (
    "zoomit",
    "digiato",
    "varzesh3",
    "isna94",
    "khabaronline_ir",
    "asriran_official",
    "tasnimnews",
    "mehrnews",
    "akhbarefori",
    "tgju_org",
)


@dataclass
class CrawlerConfig:
    """Runtime settings for the Telegram Persian channel crawler."""

    db_path: Path = Path("crawler.db")
    output_path: Path = Path("channels_output.jsonl")
    non_persian_output_path: Path | None = None
    seeds_file: Path = Path("seeds.txt")
    extra_seeds: list[str] = field(default_factory=list)
    workers: int = 3
    min_delay: float = 1.5
    max_delay: float = 4.0
    request_timeout: float = 20.0
    max_retries: int = 3
    backoff_base: float = 2.0
    backoff_max: float = 60.0
    max_channels: int | None = None
    discover_from_non_persian: bool = False
    retry_errors: bool = False
    history_pages: int = 2
    max_hub_pages: int = 15
    hub_min_discovered: int = 3
    hub_recrawl_hours: float = 12.0
    watch: bool = False
    idle_sleep: float = 30.0
    enable_web_discovery: bool = False
    low_watermark: int = 200
    max_deep_pages: int = 50
    proxy_file: Path | None = None
    adaptive_delay: bool = True
    log_file: Path = Path("crawler.log")
    log_level: str = "INFO"
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )


def load_seeds(
    seeds_file: Path | None,
    extra_seeds: Sequence[str] = (),
    use_defaults_if_empty: bool = True,
) -> list[str]:
    """Load, normalize, and deduplicate seed channel usernames while preserving order."""
    raw_candidates: list[str] = []

    if seeds_file is not None and seeds_file.exists():
        text = seeds_file.read_text(encoding="utf-8")
        for line in text.splitlines():
            # Strip full-line or inline # comments before normalizing.
            cleaned = line.split("#", 1)[0].strip()
            if cleaned:
                raw_candidates.append(cleaned)

    raw_candidates.extend(extra_seeds)

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_candidates:
        username = normalize_username(raw, allow_s_prefix=True)
        if username and username not in seen:
            seen.add(username)
            normalized.append(username)

    if not normalized and use_defaults_if_empty:
        for raw in DEFAULT_SEEDS:
            username = normalize_username(raw, allow_s_prefix=True)
            if username and username not in seen:
                seen.add(username)
                normalized.append(username)

    return normalized


def setup_logging(log_file: Path, log_level: str = "INFO") -> logging.Logger:
    """Configure UTF-8 file and console logging for the ``telegram_crawler`` package."""
    log_file = Path(log_file)
    log_file.parent.mkdir(parents=True, exist_ok=True)

    level_name = log_level.upper()
    numeric_level = getattr(logging, level_name, None)
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO

    logger = logging.getLogger("telegram_crawler")
    logger.setLevel(numeric_level)

    # Clear existing handlers so repeated setup calls (e.g. in tests) do not duplicate output.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=20 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(numeric_level)
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for the Telegram channel crawler."""
    parser = argparse.ArgumentParser(
        prog="telegram-crawler",
        description="Crawl public Persian Telegram channels via t.me/s/<username>.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("crawler.db"),
        help="Path to the SQLite state database (default: crawler.db).",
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
        "--seed",
        action="append",
        dest="extra_seeds",
        default=[],
        help="Additional seed username or t.me link (repeatable).",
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
        "--timeout",
        type=float,
        default=20.0,
        help="HTTP request timeout in seconds (default: 20.0).",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=3,
        help="Maximum retry attempts for transient errors and 429s (default: 3).",
    )
    parser.add_argument(
        "--max-channels",
        type=int,
        default=None,
        help="Maximum number of channels to process in this run.",
    )
    parser.add_argument(
        "--discover-from-non-persian",
        action="store_true",
        help="Also enqueue channel mentions discovered on non-Persian channels.",
    )
    parser.add_argument(
        "--retry-errors",
        action="store_true",
        help="Re-queue previously failed ('error') channels as 'pending' on startup.",
    )
    parser.add_argument(
        "--history-pages",
        type=int,
        default=2,
        help="Number of preview history pages to fetch per channel (default: 2).",
    )
    parser.add_argument(
        "--max-hub-pages",
        type=int,
        default=15,
        help="Maximum history pages to crawl when recrawling a hub channel (default: 15).",
    )
    parser.add_argument(
        "--hub-min-discovered",
        type=int,
        default=3,
        help="Minimum discovered channels to qualify as a hub (default: 3).",
    )
    parser.add_argument(
        "--hub-recrawl-hours",
        type=float,
        default=12.0,
        help="Hours before a hub channel becomes eligible for recrawl (default: 12.0).",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Keep running in watch mode to recrawl stale hubs and new candidates.",
    )
    parser.add_argument(
        "--idle-sleep",
        type=float,
        default=30.0,
        help="Sleep duration in seconds when idle in watch mode (default: 30.0).",
    )
    parser.add_argument(
        "--enable-web-discovery",
        action="store_true",
        help="Enable continuous external Persian channel discovery (Lyzem search).",
    )
    parser.add_argument(
        "--low-watermark",
        type=int,
        default=200,
        help="Proactively refill queue when high-priority pending drops below this count (default: 200).",
    )
    parser.add_argument(
        "--max-deep-pages",
        type=int,
        default=50,
        help="Maximum cumulative history pages to backfill per completed channel (default: 50).",
    )
    parser.add_argument(
        "--proxy-file",
        type=Path,
        default=None,
        help="Optional path to a file containing HTTP/SOCKS proxy URLs.",
    )
    parser.add_argument(
        "--no-adaptive-delay",
        dest="adaptive_delay",
        action="store_false",
        default=True,
        help="Disable adaptive request delay scaling.",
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
        help="Logging level (DEBUG, INFO, WARNING, ERROR; default: INFO).",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> CrawlerConfig:
    """Parse CLI arguments into a ``CrawlerConfig`` instance."""
    parser = build_arg_parser()
    ns = parser.parse_args(list(argv) if argv is not None else None)
    return CrawlerConfig(
        db_path=ns.db,
        output_path=ns.output,
        non_persian_output_path=ns.non_persian_output,
        seeds_file=ns.seeds_file,
        extra_seeds=list(ns.extra_seeds),
        workers=ns.workers,
        min_delay=ns.min_delay,
        max_delay=ns.max_delay,
        request_timeout=ns.timeout,
        max_retries=ns.max_retries,
        max_channels=ns.max_channels,
        discover_from_non_persian=ns.discover_from_non_persian,
        retry_errors=ns.retry_errors,
        history_pages=ns.history_pages,
        max_hub_pages=ns.max_hub_pages,
        hub_min_discovered=ns.hub_min_discovered,
        hub_recrawl_hours=ns.hub_recrawl_hours,
        watch=ns.watch,
        idle_sleep=ns.idle_sleep,
        enable_web_discovery=ns.enable_web_discovery,
        low_watermark=ns.low_watermark,
        max_deep_pages=ns.max_deep_pages,
        proxy_file=ns.proxy_file,
        adaptive_delay=ns.adaptive_delay,
        log_file=ns.log_file,
        log_level=ns.log_level,
    )
