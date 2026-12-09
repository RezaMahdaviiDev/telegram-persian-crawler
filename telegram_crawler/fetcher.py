"""Async HTTP fetcher for public Telegram channel preview pages (`t.me/s/<username>`)."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from types import TracebackType
from urllib.parse import urlparse

import httpx

from telegram_crawler.config import CrawlerConfig
from telegram_crawler.models import FetchResult, normalize_username

logger = logging.getLogger(__name__)


class TelegramFetcher:
    """Fetches public Telegram web preview pages with concurrency, jitter, and backoff.

    Supports use as an async context manager (`async with TelegramFetcher(...)`).
    """

    BASE_URL = "https://t.me/s/{username}"

    def __init__(
        self,
        config: CrawlerConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._semaphore = asyncio.Semaphore(max(1, config.workers))
        self._cooldown_lock = asyncio.Lock()
        self._cooldown_until: float = 0.0
        self._closed = False

        headers = {
            "User-Agent": config.user_agent,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "fa-IR,fa;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        self._client = httpx.AsyncClient(
            timeout=config.request_timeout,
            follow_redirects=True,
            headers=headers,
            transport=transport,
        )

    async def __aenter__(self) -> TelegramFetcher:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying `httpx.AsyncClient`."""
        if not self._closed:
            self._closed = True
            await self._client.aclose()

    async def _wait_for_cooldown(self) -> None:
        """Sleep until any active global rate-limit cooldown has elapsed."""
        while True:
            remaining = self._cooldown_until - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(remaining)

    async def _extend_cooldown(self, delay: float) -> None:
        """Advance the shared monotonic cooldown timestamp if `delay` extends past it."""
        if delay <= 0:
            return
        async with self._cooldown_lock:
            target = time.monotonic() + delay
            if target > self._cooldown_until:
                self._cooldown_until = target

    async def _sleep_jitter(self) -> None:
        """Sleep a random per-attempt jitter between `min_delay` and `max_delay`."""
        if self._config.max_delay <= 0:
            return
        low = max(0.0, min(self._config.min_delay, self._config.max_delay))
        high = max(low, self._config.max_delay)
        delay = random.uniform(low, high)
        if delay > 0:
            await asyncio.sleep(delay)

    def _compute_backoff(self, attempt: int) -> float:
        """Compute exponential backoff with small bounded jitter."""
        base = max(0.0, self._config.backoff_base)
        cap = max(base, self._config.backoff_max)
        exp_delay = min(cap, base * (2**attempt))
        jitter_cap = min(1.0, base * 0.25) if base > 0 else 0.0
        jitter = random.uniform(0.0, jitter_cap) if jitter_cap > 0 else 0.0
        return exp_delay + jitter

    @staticmethod
    def _parse_retry_after(header_value: str | None) -> float | None:
        """Return numeric `Retry-After` seconds if valid, otherwise `None`."""
        if not header_value:
            return None
        stripped = header_value.strip()
        try:
            seconds = float(stripped)
        except ValueError:
            return None
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return seconds

    async def fetch_channel(self, username: str) -> FetchResult:
        """Fetch `https://t.me/s/<username>` with retries, cooldowns, and redirect checks."""
        clean_username = (
            normalize_username(username, allow_s_prefix=True)
            or username.strip().lstrip("@").lower()
        )
        url = self.BASE_URL.format(username=clean_username)
        max_attempts = max(1, self._config.max_retries + 1)
        last_error: str | None = None
        last_status: int | None = None
        last_final_url: str | None = None

        for attempt in range(max_attempts):
            attempts_made = attempt + 1
            await self._wait_for_cooldown()

            async with self._semaphore:
                await self._wait_for_cooldown()
                await self._sleep_jitter()

                try:
                    resp = await self._client.get(url)
                except httpx.TimeoutException as exc:
                    last_error = f"Timeout requesting {url}: {exc}"
                    logger.warning(
                        "Timeout fetching @%s (attempt %d/%d): %s",
                        clean_username,
                        attempts_made,
                        max_attempts,
                        exc,
                    )
                    if attempt < max_attempts - 1:
                        await asyncio.sleep(self._compute_backoff(attempt))
                        continue
                    return FetchResult(
                        username=clean_username,
                        url=url,
                        final_url=last_final_url,
                        status_code=last_status,
                        error=last_error,
                        attempts=attempts_made,
                    )
                except httpx.RequestError as exc:
                    last_error = f"Request error for {url}: {exc}"
                    logger.warning(
                        "Request error fetching @%s (attempt %d/%d): %s",
                        clean_username,
                        attempts_made,
                        max_attempts,
                        exc,
                    )
                    if attempt < max_attempts - 1:
                        await asyncio.sleep(self._compute_backoff(attempt))
                        continue
                    return FetchResult(
                        username=clean_username,
                        url=url,
                        final_url=last_final_url,
                        status_code=last_status,
                        error=last_error,
                        attempts=attempts_made,
                    )

            last_status = resp.status_code
            last_final_url = str(resp.url)

            if resp.status_code == 200:
                path = urlparse(last_final_url).path
                if not path.startswith("/s/"):
                    logger.info(
                        "Channel @%s redirected away from /s/ to %s",
                        clean_username,
                        last_final_url,
                    )
                    return FetchResult(
                        username=clean_username,
                        url=url,
                        final_url=last_final_url,
                        status_code=200,
                        html=resp.text,
                        redirected_away=True,
                        attempts=attempts_made,
                    )
                return FetchResult(
                    username=clean_username,
                    url=url,
                    final_url=last_final_url,
                    status_code=200,
                    html=resp.text,
                    attempts=attempts_made,
                )

            if resp.status_code in (404, 410):
                logger.info(
                    "Channel @%s not found (HTTP %d)",
                    clean_username,
                    resp.status_code,
                )
                return FetchResult(
                    username=clean_username,
                    url=url,
                    final_url=last_final_url,
                    status_code=resp.status_code,
                    not_found=True,
                    attempts=attempts_made,
                )

            if resp.status_code == 429:
                retry_after = self._parse_retry_after(resp.headers.get("Retry-After"))
                delay = (
                    retry_after
                    if retry_after is not None
                    else self._compute_backoff(attempt)
                )
                await self._extend_cooldown(delay)
                last_error = "HTTP 429 Too Many Requests"
                logger.warning(
                    "Rate limited (429) fetching @%s (attempt %d/%d); "
                    "global cooldown %.2fs (Retry-After=%r)",
                    clean_username,
                    attempts_made,
                    max_attempts,
                    delay,
                    resp.headers.get("Retry-After"),
                )
                if attempt < max_attempts - 1:
                    # Global cooldown already covers `delay`; next attempt waits on it.
                    continue
                return FetchResult(
                    username=clean_username,
                    url=url,
                    final_url=last_final_url,
                    status_code=429,
                    error=last_error,
                    attempts=attempts_made,
                )

            if 500 <= resp.status_code < 600:
                delay = self._compute_backoff(attempt)
                last_error = f"HTTP {resp.status_code}"
                logger.warning(
                    "Server error HTTP %d fetching @%s (attempt %d/%d); retrying in %.2fs",
                    resp.status_code,
                    clean_username,
                    attempts_made,
                    max_attempts,
                    delay,
                )
                if attempt < max_attempts - 1:
                    await asyncio.sleep(delay)
                    continue
                return FetchResult(
                    username=clean_username,
                    url=url,
                    final_url=last_final_url,
                    status_code=resp.status_code,
                    error=last_error,
                    attempts=attempts_made,
                )

            # Non-retryable client status codes (e.g. 400, 403)
            logger.warning(
                "Unexpected HTTP %d fetching @%s",
                resp.status_code,
                clean_username,
            )
            return FetchResult(
                username=clean_username,
                url=url,
                final_url=last_final_url,
                status_code=resp.status_code,
                error=f"HTTP {resp.status_code}",
                attempts=attempts_made,
            )

        return FetchResult(
            username=clean_username,
            url=url,
            final_url=last_final_url,
            status_code=last_status,
            error=last_error or "Unknown fetch failure",
            attempts=max_attempts,
        )
