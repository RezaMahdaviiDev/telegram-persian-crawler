"""Command-line interface and signal handling for the Persian Telegram crawler."""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Sequence

from telegram_crawler.config import CrawlerConfig, parse_args, setup_logging
from telegram_crawler.engine import CrawlerEngine
from telegram_crawler.fetcher import TelegramFetcher
from telegram_crawler.storage import ChannelStorage

logger = logging.getLogger(__name__)


async def async_main(config: CrawlerConfig) -> int:
    """Open storage and fetcher, run the crawler engine, and print a summary."""
    loop = asyncio.get_running_loop()
    stop_count = 0

    logger.info(
        "Starting crawler (workers=%d, watch=%s, history_pages=%d, max_hub_pages=%d)",
        config.workers,
        config.watch,
        config.history_pages,
        config.max_hub_pages,
    )

    with ChannelStorage(
        config.db_path,
        config.output_path,
        config.non_persian_output_path,
    ) as storage:
        async with TelegramFetcher(config) as fetcher:
            engine = CrawlerEngine(config, storage, fetcher)
            engine_task = asyncio.create_task(engine.run())

            def _on_signal(sig_name: str) -> None:
                nonlocal stop_count
                stop_count += 1
                if stop_count == 1:
                    logger.warning(
                        "Received %s; stopping gracefully after in-flight requests "
                        "(send again to force cancel)...",
                        sig_name,
                    )
                    engine.request_stop()
                else:
                    logger.warning(
                        "Received %s again; cancelling active tasks...",
                        sig_name,
                    )
                    engine_task.cancel()

            registered_signals: list[signal.Signals] = []
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, _on_signal, sig.name)
                    registered_signals.append(sig)
                except (NotImplementedError, RuntimeError):
                    pass

            try:
                stats = await engine_task
            except asyncio.CancelledError:
                stats = await storage.get_stats()
                logger.warning("Crawl cancelled; current stats: %s", stats)
            finally:
                for sig in registered_signals:
                    try:
                        loop.remove_signal_handler(sig)
                    except (NotImplementedError, RuntimeError):
                        pass

    print("\n=== Telegram Crawler Summary ===")
    for key in (
        "completed",
        "non_persian",
        "invalid",
        "error",
        "pending",
        "total",
    ):
        if key in stats:
            print(f"  {key:12s}: {stats[key]}")
    for key, value in sorted(stats.items()):
        if key not in {"completed", "non_persian", "invalid", "error", "pending", "total"}:
            print(f"  {key:12s}: {value}")
    print(f"  db_path     : {config.db_path}")
    print(f"  output_path : {config.output_path}")
    print(f"  watch       : {config.watch}")
    print(f"  history_pgs : {config.history_pages} (max_hub_pages={config.max_hub_pages})")
    if config.non_persian_output_path is not None:
        print(f"  non_persian : {config.non_persian_output_path}")

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, configure logging, and run the async crawler."""
    config = parse_args(argv)
    setup_logging(config.log_file, config.log_level)
    return asyncio.run(async_main(config))
