"""Continuous external Persian Telegram channel discovery via open search indexes."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import urllib.parse
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

import httpx

from telegram_crawler.models import normalize_username
from telegram_crawler.storage import ensure_schema

logger = logging.getLogger(__name__)

LYZEM_EXCLUDED_USERNAMES: frozenset[str] = frozenset(
    {
        "lyzembot",
        "lyzemcom",
        "mlyzembot",
        "editorpost_bot",
        "lyzem",
    }
)

_TG_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/([A-Za-z0-9_+/\-?&=.]+)",
    re.IGNORECASE,
)

_PERSIAN_TOKEN_RE = re.compile(r"[\u0600-\u06ff]{4,}")

_KEYWORD_STOPWORDS: frozenset[str] = frozenset(
    {
        "کانال",
        "رسمی",
        "ایران",
        "تلگرام",
        "اخبار",
        "جدید",
        "فوری",
        "گروه",
        "سایت",
        "پشتیبانی",
        "تبلیغات",
        "اصلی",
        "تازه",
        "برای",
        "همه",
        "ترین",
        "های",
        "می",
        "شود",
        "است",
        "این",
        "نیز",
        "خود",
        "ایران",
    }
)

# High-diversity Persian keyword catalog across directories, all 31 Iranian provinces/cities,
# finance, tech, sports, media, education, lifestyle, commerce, and community topics.
PERSIAN_SEARCH_KEYWORDS: tuple[str, ...] = (
    # Directories, ad hubs & channel exchanges
    "لینکدونی",
    "تبلیغات تلگرام",
    "تبادل",
    "گسترده",
    "معرفی کانال",
    "لیست کانال",
    "دایرکتوری",
    "تعرفه تبلیغات",
    "ثبت کانال",
    "کانال یاب",
    "کانال رسمی",
    "پکیج تبلیغاتی",
    "تبلیغ",
    "بنر تبلیغاتی",
    "ریپورتاژ",
    "کانال خبری",
    "کانال آموزشی",
    "کانال تفریحی",
    "کانال فروشگاهی",
    "گروه تلگرام",
    # 31 Iranian provinces & major cities
    "تهران",
    "مشهد",
    "اصفهان",
    "شیراز",
    "تبریز",
    "کرج",
    "اهواز",
    "قم",
    "کرمانشاه",
    "ارومیه",
    "رشت",
    "زاهدان",
    "همدان",
    "کرمان",
    "یزد",
    "اردبیل",
    "بندرعباس",
    "اراک",
    "قزوین",
    "زنجان",
    "سنندج",
    "خرم‌آباد",
    "گرگان",
    "ساری",
    "بوشهر",
    "بجنورد",
    "بیرجند",
    "سمنان",
    "ایلام",
    "یاسوج",
    "شهرکرد",
    "کاشان",
    "بابل",
    "آمل",
    "نیشابور",
    "سبزوار",
    "دزفول",
    "آبادان",
    "کیش",
    "قشم",
    "لاهیجان",
    "انزلی",
    "مراغه",
    "خوی",
    "بروجرد",
    "ملایر",
    "ساوه",
    "سبزوار",
    "ورامین",
    "شهریار",
    "اسلامشهر",
    "پرند",
    "اندیشه",
    "شاهرود",
    "دامغان",
    "رفسنجان",
    "سیرجان",
    "جیرفت",
    "چابهار",
    "ایرانشهر",
    "مهاباد",
    "بوکان",
    "سقز",
    "بانه",
    "قائم‌شهر",
    "رامسر",
    "نوشهر",
    "تنکابن",
    "گرمسار",
    "گنبد",
    "آستارا",
    "لارستان",
    "مرودشت",
    "کازرون",
    "جهرم",
    "نجف‌آباد",
    "خمینی‌شهر",
    "شاهین‌شهر",
    "ماهدشت",
    "فردیس",
    # News & current affairs
    "اخبار فوری",
    "خبرگزاری",
    "سیاسی",
    "اقتصادی",
    "حوادث",
    "هواشناسی",
    "آب و هوا",
    "ترافیک",
    "یارانه",
    "حقوق بازنشستگان",
    "وام ازدواج",
    "اخبار بانک",
    "اخبار خودرو",
    "اخبار مسکن",
    "اخبار فناوری",
    # Finance, markets & crypto
    "بورس",
    "فرابورس",
    "سیگنال بورس",
    "ارز دیجیتال",
    "بیت کوین",
    "تتر",
    "اتریوم",
    "ایردراپ",
    "فارکس",
    "تحلیل تکنیکال",
    "قیمت دلار",
    "قیمت طلا",
    "سکه",
    "نقره",
    "صندوق سرمایه‌گذاری",
    "رمز ارز",
    "کریپتو",
    "صرافی",
    "اقتصاد",
    "مالیات",
    "حسابداری",
    "بیمه",
    "وام",
    # Tech, programming & AI
    "فناوری",
    "تکنولوژی",
    "برنامه‌نویسی",
    "هوش مصنوعی",
    "پایتون",
    "جاوااسکریپت",
    "لینوکس",
    "امنیت سایبری",
    "هک و امنیت",
    "طراحی سایت",
    "سئو",
    "دیجیتال مارکتینگ",
    "استارتاپ",
    "اپلیکیشن",
    "اندروید",
    "آیفون",
    "اپل",
    "شیائومی",
    "سامسونگ",
    "لپ تاپ",
    "کامپیوتر",
    "موبایل",
    "رباتیک",
    "دیتا ساینس",
    "طراحی رابط کاربری",
    "فریلنسری",
    # Sports
    "فوتبال",
    "ورزش",
    "استقلال",
    "پرسپولیس",
    "تراکتور",
    "سپاهان",
    "لیگ برتر",
    "لیگ قهرمانان",
    "فوتسال",
    "والیبال",
    "بسکتبال",
    "کشتی",
    "تکواندو",
    "بدنسازی",
    "فیتنس",
    "کوهنوردی",
    "دوچرخه سواری",
    "پخش زنده",
    "خلاصه بازی",
    # Culture, cinema, music & books
    "فیلم",
    "سریال",
    "سینما",
    "انیمه",
    "دوبله فارسی",
    "زیرنویس فارسی",
    "مستند",
    "انیمیشن",
    "موسیقی",
    "آهنگ جدید",
    "آهنگ قدیمی",
    "رپ فارسی",
    "سنتی",
    "پاپ",
    "نوستالژی",
    "پادکست",
    "کتاب",
    "کتاب صوتی",
    "رمان",
    "شعر",
    "ادبیات",
    "تاریخ ایران",
    "تاریخ جهان",
    "باستان‌شناسی",
    "فلسفه",
    "روانشناسی",
    "توسعه فردی",
    "انگیزشی",
    "موفقیت",
    "عکاسی",
    "نقاشی",
    "طراحی",
    "گرافیک",
    "فتوشاپ",
    "تدوین",
    "پریمیر",
    "معماری",
    "دکوراسیون",
    # Education, university & languages
    "کنکور",
    "کنکور تجربی",
    "کنکور ریاضی",
    "کنکور انسانی",
    "دانشگاه",
    "دانشجویی",
    "جزوه",
    "پایان‌نامه",
    "مقاله علمی",
    "زبان انگلیسی",
    "آیلتس",
    "تافل",
    "مکالمه انگلیسی",
    "آلمانی",
    "فرانسوی",
    "عربی",
    "ترکی استانبولی",
    "ریاضی",
    "فیزیک",
    "شیمی",
    "زیست‌شناسی",
    "المپیاد",
    "برنامه‌ریزی درسی",
    "معلم",
    "آموزش رایگان",
    "دوره آموزشی",
    # Health, medicine & lifestyle
    "پزشکی",
    "سلامت",
    "تغذیه",
    "رژیم لاغری",
    "دندانپزشکی",
    "داروخانه",
    "طب سنتی",
    "گیاهان دارویی",
    "روانپزشکی",
    "پوست و مو",
    "زیبایی",
    "آرایشی",
    "عطر و ادکلن",
    "آشپزی",
    "شیرینی‌پزی",
    "کافه",
    "رستوران",
    "گردشگری",
    "طبیعت‌گردی",
    "بومگردی",
    "کودک و نوجوان",
    "تربیت فرزند",
    "حیوانات خانگی",
    "دامپزشکی",
    # Commerce, jobs, industry & services
    "استخدام",
    "کاریابی",
    "آگهی استخدام",
    "فروشگاه اینترنتی",
    "ارزانسرا",
    "حراج",
    "عمده فروشی",
    "پوشاک",
    "کیف و کفش",
    "ساعت",
    "لوازم خانگی",
    "دکوراسیون داخلی",
    "املاک",
    "خرید و فروش",
    "خودرو کارکرده",
    "لوازم یدکی",
    "موتورسیکلت",
    "مهاجرت",
    "ویزا",
    "پناهندگی",
    "مهاجرت تحصیلی",
    "کارآفرینی",
    "کسب و کار",
    "واردات و صادرات",
    "گمرک",
    "حمل و نقل",
    "کشاورزی",
    "باغبانی",
    "دامداری",
    "صنعت",
    "نفت و گاز",
    "پتروشیمی",
    "ساختمان",
    "برق و الکترونیک",
    "مکانیک",
    "حقوقی",
    "وکالت",
    "مشاوره حقوقی",
    # Entertainment & gaming
    "طنز",
    "جوک",
    "فان",
    "کلیپ خنده‌دار",
    "استندآپ",
    "گیم",
    "پلی‌استیشن",
    "گیمینگ",
    "پابجی",
    "کالاف دیوتی",
    "والپیپر",
    "استیکر",
    "پروفایل",
    "متن زیبا",
    "دلنوشته",
    # Religious & charity
    "مذهبی",
    "قرآن",
    "مداحی",
    "خیریه",
    "نیکوکاری",
)


def extract_lyzem_usernames(html: str) -> list[str]:
    """Extract normalized public Telegram usernames from a Lyzem search HTML page."""
    if not html:
        return []

    seen: set[str] = set()
    usernames: list[str] = []
    for match in _TG_LINK_RE.finditer(html):
        raw = match.group(0)
        normalized = normalize_username(raw, allow_s_prefix=True)
        if (
            normalized is None
            or normalized in LYZEM_EXCLUDED_USERNAMES
            or normalized in seen
        ):
            continue
        seen.add(normalized)
        usernames.append(normalized)
    return usernames


class LyzemDiscoverer:
    """Resumable Persian Telegram channel discoverer backed by Lyzem search & SQLite cursors."""

    SEARCH_URL = "https://lyzem.com/search?q={query}&p={page}"

    def __init__(
        self,
        db_path: Path | str,
        *,
        keywords: Iterable[str] | None = None,
        max_pages_per_keyword: int = 25,
        delay: float = 0.8,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self._initial_keywords = tuple(keywords) if keywords is not None else PERSIAN_SEARCH_KEYWORDS
        self.max_pages_per_keyword = max(1, int(max_pages_per_keyword))
        self.delay = max(0.0, float(delay))
        self.timeout = max(1.0, float(timeout))
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        ensure_schema(self._conn)

    async def __aenter__(self) -> LyzemDiscoverer:
        self._ensure_client()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept-Language": "fa-IR,fa;q=0.9,en-US;q=0.8,en;q=0.7",
                },
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the HTTP client and SQLite connection."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._conn.close()

    def seed_keywords(self, keywords: Iterable[str]) -> int:
        """Insert initial discovery keywords into ``discovery_cursors`` if not present."""
        rows: list[tuple[str, str]] = []
        seen: set[str] = set()
        for kw in keywords:
            cleaned = " ".join(str(kw).split()).strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                rows.append(("lyzem", cleaned))
        if not rows:
            return 0

        before = self._conn.total_changes
        with self._conn:
            self._conn.executemany(
                """
                INSERT OR IGNORE INTO discovery_cursors (source, query, next_page, exhausted)
                VALUES (?, ?, 1, 0)
                """,
                rows,
            )
        return self._conn.total_changes - before

    def harvest_dynamic_keywords(self, limit: int = 50) -> int:
        """Extract frequent Persian words from completed channel titles as new search keywords."""
        if limit <= 0:
            return 0
        rows = self._conn.execute(
            """
            SELECT title
            FROM channels
            WHERE status = 'completed' AND title IS NOT NULL
            ORDER BY rowid DESC
            LIMIT 2000
            """
        ).fetchall()

        counts: Counter[str] = Counter()
        for row in rows:
            title = str(row["title"])
            for tok in _PERSIAN_TOKEN_RE.findall(title):
                if tok not in _KEYWORD_STOPWORDS:
                    counts[tok] += 1

        if not counts:
            return 0

        candidates = [word for word, _ in counts.most_common(limit * 2)]
        existing = {
            row["query"]
            for row in self._conn.execute(
                "SELECT query FROM discovery_cursors WHERE source = 'lyzem'"
            ).fetchall()
        }
        fresh = [word for word in candidates if word not in existing][:limit]
        return self.seed_keywords(fresh)

    async def discover_batch(self, pages_budget: int = 8) -> list[str]:
        """Fetch up to ``pages_budget`` Lyzem search pages and advance persisted cursors."""
        if pages_budget <= 0:
            return []

        client = self._ensure_client()
        async with self._lock:
            self.seed_keywords(self._initial_keywords)
            cursors = self._conn.execute(
                """
                SELECT query, next_page
                FROM discovery_cursors
                WHERE source = 'lyzem' AND exhausted = 0
                ORDER BY next_page ASC, rowid ASC
                LIMIT ?
                """,
                (pages_budget,),
            ).fetchall()

            if not cursors:
                harvested = self.harvest_dynamic_keywords(limit=50)
                if harvested > 0:
                    logger.info(
                        "Harvested %d dynamic Persian keywords from channel titles",
                        harvested,
                    )
                    cursors = self._conn.execute(
                        """
                        SELECT query, next_page
                        FROM discovery_cursors
                        WHERE source = 'lyzem' AND exhausted = 0
                        ORDER BY next_page ASC, rowid ASC
                        LIMIT ?
                        """,
                        (pages_budget,),
                    ).fetchall()

        if not cursors:
            return []

        discovered: list[str] = []
        seen: set[str] = set()

        for idx, row in enumerate(cursors):
            query = str(row["query"])
            page = int(row["next_page"])
            if idx > 0 and self.delay > 0:
                await asyncio.sleep(self.delay)

            encoded = urllib.parse.quote(query)
            url = self.SEARCH_URL.format(query=encoded, page=page)
            now_iso = datetime.now(timezone.utc).isoformat()

            try:
                resp = await client.get(url)
            except httpx.HTTPError as exc:
                logger.warning("Lyzem request error for q=%r p=%d: %s", query, page, exc)
                continue

            if resp.status_code in (429, 500, 502, 503, 504):
                logger.warning(
                    "Lyzem returned HTTP %d for q=%r p=%d; stopping batch early",
                    resp.status_code,
                    query,
                    page,
                )
                break

            if resp.status_code == 404:
                async with self._lock:
                    with self._conn:
                        self._conn.execute(
                            """
                            UPDATE discovery_cursors
                            SET exhausted = 1, last_run_at = ?
                            WHERE source = 'lyzem' AND query = ?
                            """,
                            (now_iso, query),
                        )
                continue

            if resp.status_code != 200:
                logger.warning("Lyzem unexpected HTTP %d for q=%r p=%d", resp.status_code, query, page)
                continue

            page_usernames = extract_lyzem_usernames(resp.text)
            for uname in page_usernames:
                if uname not in seen:
                    seen.add(uname)
                    discovered.append(uname)

            exhausted = (
                1
                if (len(page_usernames) == 0 or page >= self.max_pages_per_keyword)
                else 0
            )
            async with self._lock:
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE discovery_cursors
                        SET next_page = ?,
                            exhausted = ?,
                            total_found = total_found + ?,
                            last_run_at = ?
                        WHERE source = 'lyzem' AND query = ?
                        """,
                        (page + 1, exhausted, len(page_usernames), now_iso, query),
                    )

        return discovered
