"""Async BFS crawler engine coordinating workers, storage, parsing, and language detection."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from telegram_crawler.config import CrawlerConfig, load_seeds
from telegram_crawler.fetcher import TelegramFetcher
from telegram_crawler.models import ChannelRecord, ChannelStatus
from telegram_crawler.parser import parse_channel_page
from telegram_crawler.persian import detect_persian
from telegram_crawler.storage import ChannelStorage

logger = logging.getLogger(__name__)


class CrawlerEngine:
    """Coordinates async worker tasks to crawl and discover Persian Telegram channels."""

    def __init__(
        self,
        config: CrawlerConfig,
        storage: ChannelStorage,
        fetcher: TelegramFetcher,
    ) -> None:
        self._config = config
        self._storage = storage
        self._fetcher = fetcher
        self._stop_requested = False
        self._condition: asyncio.Condition | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def request_stop(self) -> None:
        """Request a graceful stop after in-flight channel fetches complete."""
        self._stop_requested = True
        cond = self._condition
        loop = self._loop
        if cond is not None and loop is not None and loop.is_running():
            loop.call_soon_threadsafe(
                lambda: loop.create_task(self._notify_condition(cond))
            )

    @staticmethod
    async def _notify_condition(cond: asyncio.Condition) -> None:
        async with cond:
            cond.notify_all()

    @staticmethod
    def _utc_now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    async def run(self) -> dict[str, int]:
        """Run the crawl until queue exhaustion, `max_channels`, or stop request."""
        self._loop = asyncio.get_running_loop()
        cond = asyncio.Condition()
        self._condition = cond

        if self._config.retry_errors:
            requeued = await self._storage.requeue_errors()
            logger.info("Re-queued %d previously errored channels", requeued)

        seeds = load_seeds(self._config.seeds_file, self._config.extra_seeds)
        added_seeds = await self._storage.add_candidates(seeds, discovered_from=None)
        logger.info(
            "Loaded %d seeds (%d newly queued)",
            len(seeds),
            added_seeds,
        )

        active_workers = 0
        claimed_this_run = 0
        completed_this_run = 0

        async def worker(worker_id: int) -> None:
            nonlocal active_workers, claimed_this_run, completed_this_run

            while True:
                username: str | None = None
                discovered_from: str | None = None

                async with cond:
                    while True:
                        if self._stop_requested:
                            return
                        if (
                            self._config.max_channels is not None
                            and claimed_this_run >= self._config.max_channels
                        ):
                            return

                        claimed = await self._storage.claim_next_pending()
                        if claimed is not None:
                            username, discovered_from = claimed
                            active_workers += 1
                            claimed_this_run += 1
                            break

                        # No pending channel right now; exit only when all workers are idle
                        # so newly discovered candidates from active workers are never missed.
                        if active_workers == 0:
                            cond.notify_all()
                            return
                        await cond.wait()

                saved = False
                try:
                    await self._process_channel(username, discovered_from)
                    saved = True
                    completed_this_run += 1
                    if completed_this_run % 10 == 0:
                        stats = await self._storage.get_stats()
                        logger.info(
                            "Progress: processed=%d | stats=%s",
                            completed_this_run,
                            stats,
                        )
                except asyncio.CancelledError:
                    if not saved and username is not None:
                        await self._storage.release_in_flight(username)
                    raise
                except Exception:
                    logger.exception(
                        "Worker %d encountered unexpected error on @%s",
                        worker_id,
                        username,
                    )
                    if not saved and username is not None:
                        await self._storage.release_in_flight(username)
                finally:
                    async with cond:
                        active_workers -= 1
                        cond.notify_all()

        num_workers = max(1, self._config.workers)
        logger.info(
            "Starting crawl with %d workers (max_channels=%s)",
            num_workers,
            self._config.max_channels,
        )

        try:
            async with asyncio.TaskGroup() as tg:
                for i in range(num_workers):
                    tg.create_task(worker(i + 1))
        finally:
            self._condition = None
            self._loop = None

        stats = await self._storage.get_stats()
        logger.info(
            "Crawl finished (processed_this_run=%d, stopped=%s): %s",
            completed_this_run,
            self._stop_requested,
            stats,
        )
        return stats

    async def _process_channel(
        self,
        username: str,
        discovered_from: str | None,
    ) -> None:
        """Fetch, parse, classify, persist, and enqueue discoveries for one channel."""
        fetch_res = await self._fetcher.fetch_channel(username)
        crawled_at = self._utc_now_iso()

        if fetch_res.error:
            await self._storage.save_result(
                ChannelRecord(
                    username=username,
                    status=ChannelStatus.ERROR,
                    discovered_from=discovered_from,
                    crawled_at=crawled_at,
                )
            )
            logger.warning("Saved @%s as ERROR (%s)", username, fetch_res.error)
            return

        if fetch_res.not_found or fetch_res.redirected_away or not fetch_res.html:
            await self._storage.save_result(
                ChannelRecord(
                    username=username,
                    status=ChannelStatus.INVALID,
                    discovered_from=discovered_from,
                    crawled_at=crawled_at,
                )
            )
            logger.info(
                "Saved @%s as INVALID (not_found=%s, redirected_away=%s)",
                username,
                fetch_res.not_found,
                fetch_res.redirected_away,
            )
            return

        parsed = parse_channel_page(
            username,
            fetch_res.html,
            final_url=fetch_res.final_url,
        )
        if not parsed.is_valid:
            await self._storage.save_result(
                ChannelRecord(
                    username=username,
                    status=ChannelStatus.INVALID,
                    title=parsed.title,
                    subscribers_text=parsed.subscribers_text,
                    about=parsed.about,
                    avatar_url=parsed.avatar_url,
                    is_verified=parsed.is_verified,
                    discovered_from=discovered_from,
                    crawled_at=crawled_at,
                )
            )
            logger.info(
                "Saved @%s as INVALID (%s)",
                username,
                parsed.invalid_reason or "invalid channel page",
            )
            return

        persian_res = detect_persian(
            parsed.title,
            parsed.about,
            parsed.sample_texts,
        )
        status = (
            ChannelStatus.COMPLETED
            if persian_res.is_persian
            else ChannelStatus.NON_PERSIAN
        )

        record = ChannelRecord(
            username=username,
            status=status,
            title=parsed.title,
            subscribers_text=parsed.subscribers_text,
            about=parsed.about,
            avatar_url=parsed.avatar_url,
            is_verified=parsed.is_verified,
            discovered_from=discovered_from,
            crawled_at=crawled_at,
        )
        await self._storage.save_result(record)

        newly_added = 0
        if (
            persian_res.is_persian or self._config.discover_from_non_persian
        ) and parsed.discovered_usernames:
            newly_added = await self._storage.add_candidates(
                parsed.discovered_usernames,
                discovered_from=username,
            )

        logger.info(
            "Saved @%s as %s (title=%r, score=%.2f, discovered=%d, newly_queued=%d)",
            username,
            status.value,
            parsed.title,
            persian_res.score,
            len(parsed.discovered_usernames),
            newly_added,
        )
