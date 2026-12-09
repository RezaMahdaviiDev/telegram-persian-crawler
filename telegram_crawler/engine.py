"""Async BFS crawler engine coordinating workers, storage, parsing, and language detection."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from telegram_crawler.config import CrawlerConfig, load_seeds
from telegram_crawler.fetcher import TelegramFetcher
from telegram_crawler.models import ChannelRecord, ChannelStatus, parse_subscribers_count
from telegram_crawler.parser import is_hub_channel, parse_channel_page, parse_history_page
from telegram_crawler.persian import detect_persian
from telegram_crawler.storage import ChannelStorage
from telegram_crawler.web_discoverer import LyzemDiscoverer

logger = logging.getLogger(__name__)


class CrawlerEngine:
    """Coordinates async worker tasks to crawl and discover Persian Telegram channels."""

    def __init__(
        self,
        config: CrawlerConfig,
        storage: ChannelStorage,
        fetcher: TelegramFetcher,
        discoverer: LyzemDiscoverer | None = None,
    ) -> None:
        self._config = config
        self._storage = storage
        self._fetcher = fetcher
        self._discoverer = discoverer
        self._active_discoverer: LyzemDiscoverer | None = None
        self._refill_lock = asyncio.Lock()
        self._stop_requested = False
        self._condition: asyncio.Condition | None = None
        self._stop_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def request_stop(self) -> None:
        """Request a graceful stop after in-flight channel fetches complete."""
        self._stop_requested = True
        cond = self._condition
        stop_event = self._stop_event
        loop = self._loop
        if loop is not None and loop.is_running():
            if stop_event is not None:
                loop.call_soon_threadsafe(stop_event.set)
            if cond is not None:
                loop.call_soon_threadsafe(
                    lambda: loop.create_task(self._notify_condition(cond))
                )

    @staticmethod
    async def _notify_condition(cond: asyncio.Condition) -> None:
        async with cond:
            cond.notify_all()

    async def _wake_workers(self) -> None:
        cond = self._condition
        if cond is not None:
            async with cond:
                cond.notify_all()

    @staticmethod
    def _utc_now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    async def _idle_sleep(self) -> None:
        """Sleep up to ``config.idle_sleep`` in <=1s increments, waking immediately on stop."""
        total = max(0.0, float(self._config.idle_sleep))
        deadline = time.monotonic() + total
        stop_event = self._stop_event
        while not self._stop_requested:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            step = min(1.0, remaining)
            if stop_event is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=step)
                    return
                except asyncio.TimeoutError:
                    continue
            else:
                await asyncio.sleep(step)

    async def _recrawl_hub(self, hub_username: str, last_before: str | None) -> int:
        """Recrawl a hub's latest page (and up to 2 ``?before=`` pages) for new channels."""
        fetch_res = await self._fetcher.fetch_channel(hub_username)
        crawled_at = self._utc_now_iso()

        if fetch_res.error or fetch_res.not_found or fetch_res.redirected_away or not fetch_res.html:
            await self._storage.mark_hub_recrawled(
                hub_username,
                extra_discovered=0,
                extra_pages=0,
                last_history_before=None,
                crawled_at=crawled_at,
            )
            return 0

        parsed = parse_channel_page(
            hub_username,
            fetch_res.html,
            final_url=fetch_res.final_url,
        )
        if not parsed.is_valid:
            await self._storage.mark_hub_recrawled(
                hub_username,
                extra_discovered=0,
                extra_pages=1,
                last_history_before=None,
                crawled_at=crawled_at,
            )
            return 0

        total_added = 0
        if parsed.discovered_usernames:
            total_added += await self._storage.add_candidates(
                parsed.discovered_usernames,
                discovered_from=hub_username,
            )

        extra_pages = 1
        next_before = parsed.next_before or last_before
        latest_before = next_before
        history_pages = 0
        zero_streak = 0

        while history_pages < 2 and next_before and not self._stop_requested:
            page_res = await self._fetcher.fetch_channel_page(hub_username, before=next_before)
            if page_res.error or page_res.not_found or page_res.redirected_away or not page_res.html:
                break
            page_disc, next_before = parse_history_page(hub_username, page_res.html)
            extra_pages += 1
            history_pages += 1
            if next_before:
                latest_before = next_before
            added_page = (
                await self._storage.add_candidates(page_disc, discovered_from=hub_username)
                if page_disc
                else 0
            )
            total_added += added_page
            if added_page == 0:
                zero_streak += 1
            else:
                zero_streak = 0
            if zero_streak >= 2:
                break

        await self._storage.mark_hub_recrawled(
            hub_username,
            extra_discovered=total_added,
            extra_pages=extra_pages,
            last_history_before=latest_before,
            crawled_at=crawled_at,
        )
        return total_added

    async def _deepen_channel(
        self,
        username: str,
        last_before: str | None,
        pages_crawled: int,
    ) -> int:
        """Backfill unpaginated legacy channels or continue deeper ``?before=`` history."""
        crawled_at = self._utc_now_iso()
        total_added = 0
        extra_pages = 0
        next_before = last_before
        latest_before: str | None = last_before
        history_exhausted = False

        if pages_crawled == 0 or not next_before:
            fetch_res = await self._fetcher.fetch_channel(username)
            if fetch_res.error or fetch_res.not_found or fetch_res.redirected_away or not fetch_res.html:
                await self._storage.mark_hub_recrawled(
                    username,
                    extra_discovered=0,
                    extra_pages=1,
                    last_history_before=None,
                    crawled_at=crawled_at,
                    history_exhausted=True,
                )
                return 0

            parsed = parse_channel_page(
                username,
                fetch_res.html,
                final_url=fetch_res.final_url,
            )
            extra_pages += 1
            if not parsed.is_valid:
                await self._storage.mark_hub_recrawled(
                    username,
                    extra_discovered=0,
                    extra_pages=extra_pages,
                    last_history_before=None,
                    crawled_at=crawled_at,
                    history_exhausted=True,
                )
                return 0

            if parsed.discovered_usernames:
                total_added += await self._storage.add_candidates(
                    parsed.discovered_usernames,
                    discovered_from=username,
                )
            next_before = parsed.next_before
            latest_before = next_before
            if not next_before:
                history_exhausted = True

        history_steps = 0
        zero_streak = 0
        while history_steps < 5 and next_before and not self._stop_requested:
            page_res = await self._fetcher.fetch_channel_page(username, before=next_before)
            if page_res.error:
                break
            if page_res.not_found or page_res.redirected_away or not page_res.html:
                history_exhausted = True
                break
            page_disc, next_before = parse_history_page(username, page_res.html)
            extra_pages += 1
            history_steps += 1
            if next_before:
                latest_before = next_before
            else:
                history_exhausted = True
                latest_before = None

            added_page = (
                await self._storage.add_candidates(page_disc, discovered_from=username)
                if page_disc
                else 0
            )
            total_added += added_page
            if added_page == 0:
                zero_streak += 1
            else:
                zero_streak = 0
            if zero_streak >= 2:
                history_exhausted = True
                latest_before = None
                break

        await self._storage.mark_hub_recrawled(
            username,
            extra_discovered=total_added,
            extra_pages=extra_pages,
            last_history_before=latest_before,
            crawled_at=crawled_at,
            history_exhausted=history_exhausted,
        )
        return total_added

    async def _refill_queue(self) -> int:
        """Replenish pending channels via seeds, external web discovery, backfill, and due hubs."""
        async with self._refill_lock:
            total_added = 0

            seeds = load_seeds(self._config.seeds_file, self._config.extra_seeds)
            added_seeds = await self._storage.add_candidates(
                seeds,
                discovered_from=None,
                is_seed=True,
            )
            if added_seeds > 0:
                logger.info("Refill queued %d new seeds", added_seeds)
                total_added += added_seeds
                await self._wake_workers()

            if self._active_discoverer is not None and not self._stop_requested:
                try:
                    ext_usernames = await self._active_discoverer.discover_batch(pages_budget=8)
                except Exception:
                    logger.exception("External web discovery batch failed")
                    ext_usernames = []
                if ext_usernames:
                    added_ext = await self._storage.add_candidates(
                        ext_usernames,
                        discovered_from="lyzem_search",
                    )
                    if added_ext > 0:
                        logger.info(
                            "Web discovery found %d channels (%d newly queued)",
                            len(ext_usernames),
                            added_ext,
                        )
                        total_added += added_ext
                        await self._wake_workers()

            if not self._stop_requested:
                deepenable = await self._storage.get_deepenable_channels(
                    max_pages=self._config.max_deep_pages,
                    limit=5,
                )
                deep_added = 0
                for uname, last_before, pages_crawled in deepenable:
                    if self._stop_requested:
                        break
                    deep_added += await self._deepen_channel(uname, last_before, pages_crawled)
                if deep_added > 0:
                    logger.info(
                        "Deep backfill scanned %d channels and queued %d new candidates",
                        len(deepenable),
                        deep_added,
                    )
                    total_added += deep_added
                    await self._wake_workers()

            if total_added == 0 and not self._stop_requested:
                due_hubs = await self._storage.get_due_hubs(
                    min_discovered=self._config.hub_min_discovered,
                    stale_hours=self._config.hub_recrawl_hours,
                    limit=5,
                )
                hub_added = 0
                for hub_username, last_before in due_hubs:
                    if self._stop_requested:
                        break
                    hub_added += await self._recrawl_hub(hub_username, last_before)
                if hub_added > 0:
                    logger.info(
                        "Hub recrawl scanned %d due hubs and queued %d new channels",
                        len(due_hubs),
                        hub_added,
                    )
                    total_added += hub_added
                    await self._wake_workers()

            return total_added

    async def run(self) -> dict[str, int]:
        """Run the crawl until queue exhaustion, `max_channels`, or stop request."""
        self._loop = asyncio.get_running_loop()
        cond = asyncio.Condition()
        stop_event = asyncio.Event()
        self._condition = cond
        self._stop_event = stop_event
        if self._stop_requested:
            stop_event.set()

        if self._config.retry_errors:
            requeued = await self._storage.requeue_errors()
            logger.info("Re-queued %d previously errored channels", requeued)

        seeds = load_seeds(self._config.seeds_file, self._config.extra_seeds)
        added_seeds = await self._storage.add_candidates(
            seeds,
            discovered_from=None,
            is_seed=True,
        )
        logger.info(
            "Loaded %d seeds (%d newly queued)",
            len(seeds),
            added_seeds,
        )

        active_workers = 0
        refilling = False
        claimed_this_run = 0
        completed_this_run = 0
        run_started_at = time.monotonic()

        async def worker(worker_id: int) -> None:
            nonlocal active_workers, refilling, claimed_this_run, completed_this_run

            while True:
                username: str | None = None
                discovered_from: str | None = None
                do_refill = False

                async with cond:
                    while True:
                        if self._stop_requested:
                            return
                        if (
                            self._config.max_channels is not None
                            and claimed_this_run >= self._config.max_channels
                        ):
                            return

                        if not refilling:
                            claimed = await self._storage.claim_next_pending()
                            if claimed is not None:
                                username, discovered_from = claimed
                                active_workers += 1
                                claimed_this_run += 1
                                break

                        # No pending channel right now; act only when all workers are idle
                        # so newly discovered candidates from active workers are never missed.
                        if active_workers == 0 and not refilling:
                            if not self._config.watch:
                                cond.notify_all()
                                return
                            refilling = True
                            do_refill = True
                            break
                        await cond.wait()

                if do_refill:
                    try:
                        added = await self._refill_queue()
                        if added == 0 and not self._stop_requested:
                            await self._idle_sleep()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception("Worker %d failed during watch refill cycle", worker_id)
                        if not self._stop_requested:
                            await self._idle_sleep()
                    finally:
                        async with cond:
                            refilling = False
                            cond.notify_all()
                    continue

                saved = False
                try:
                    assert username is not None
                    await self._process_channel(username, discovered_from)
                    saved = True
                    completed_this_run += 1
                    if completed_this_run % 25 == 0:
                        elapsed_min = max((time.monotonic() - run_started_at) / 60.0, 1e-6)
                        rate_per_min = completed_this_run / elapsed_min
                        delay_mult = getattr(self._fetcher, "current_delay_multiplier", 1.0)
                        stats = await self._storage.get_stats()
                        logger.info(
                            "Progress: processed=%d | rate_per_min=%.1f | delay_mult=%.2fx | stats=%s",
                            completed_this_run,
                            rate_per_min,
                            delay_mult,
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
            "Starting crawl with %d workers (max_channels=%s, watch=%s, web_discovery=%s, history_pages=%d, max_hub_pages=%d)",
            num_workers,
            self._config.max_channels,
            self._config.watch,
            self._config.enable_web_discovery or self._discoverer is not None,
            self._config.history_pages,
            self._config.max_hub_pages,
        )

        owns_discoverer = False
        if self._discoverer is not None:
            self._active_discoverer = self._discoverer
        elif self._config.enable_web_discovery:
            self._active_discoverer = LyzemDiscoverer(self._config.db_path)
            owns_discoverer = True

        async def _feeder_loop() -> None:
            while not self._stop_requested:
                if (
                    self._config.max_channels is not None
                    and claimed_this_run >= self._config.max_channels
                ):
                    return
                try:
                    pending_high = await self._storage.count_pending(min_priority=50)
                    if pending_high < self._config.low_watermark:
                        await self._refill_queue()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Proactive queue feeder iteration failed")

                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                    return
                except asyncio.TimeoutError:
                    continue

        try:
            if owns_discoverer and self._active_discoverer is not None:
                await self._active_discoverer.__aenter__()

            async with asyncio.TaskGroup() as tg:
                feeder_task = (
                    tg.create_task(_feeder_loop())
                    if self._config.watch
                    else None
                )
                worker_tasks = [tg.create_task(worker(i + 1)) for i in range(num_workers)]
                await asyncio.gather(*worker_tasks)
                if feeder_task is not None and not feeder_task.done():
                    feeder_task.cancel()
        finally:
            if owns_discoverer and self._active_discoverer is not None:
                await self._active_discoverer.aclose()
            self._active_discoverer = None
            self._condition = None
            self._stop_event = None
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

        subscribers_count = parse_subscribers_count(parsed.subscribers_text)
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

        should_discover = (
            persian_res.is_persian or self._config.discover_from_non_persian
        )
        pages_crawled = 1
        last_before = parsed.next_before
        total_newly_queued = 0

        if should_discover:
            newly_added = (
                await self._storage.add_candidates(
                    parsed.discovered_usernames,
                    discovered_from=username,
                )
                if parsed.discovered_usernames
                else 0
            )
            total_newly_queued = newly_added
            if newly_added > 0:
                await self._wake_workers()

            target_pages = (
                self._config.max_hub_pages
                if is_hub_channel(
                    parsed.title,
                    parsed.about,
                    subscribers_count,
                    len(parsed.discovered_usernames),
                    self._config.hub_min_discovered,
                )
                else self._config.history_pages
            )
            next_before = parsed.next_before
            zero_streak = 0

            while (
                pages_crawled < target_pages
                and next_before
                and not self._stop_requested
            ):
                page_res = await self._fetcher.fetch_channel_page(
                    username,
                    before=next_before,
                )
                if (
                    page_res.error
                    or page_res.not_found
                    or page_res.redirected_away
                    or not page_res.html
                ):
                    break

                page_disc, next_before = parse_history_page(username, page_res.html)
                pages_crawled += 1
                if next_before:
                    last_before = next_before

                added_page = (
                    await self._storage.add_candidates(
                        page_disc,
                        discovered_from=username,
                    )
                    if page_disc
                    else 0
                )
                total_newly_queued += added_page
                if added_page > 0:
                    await self._wake_workers()

                if added_page == 0:
                    zero_streak += 1
                else:
                    zero_streak = 0
                if zero_streak >= 2:
                    break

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
            subscribers_count=subscribers_count,
            discovered_count=total_newly_queued,
            pages_crawled=pages_crawled,
            last_history_before=last_before,
        )
        await self._storage.save_result(record)

        logger.info(
            "Saved @%s as %s (title=%r, score=%.2f, pages=%d, discovered=%d, newly_queued=%d)",
            username,
            status.value,
            parsed.title,
            persian_res.score,
            pages_crawled,
            len(parsed.discovered_usernames),
            total_newly_queued,
        )
