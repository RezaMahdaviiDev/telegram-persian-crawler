"""HTML parser and channel username discovery for Telegram t.me/s/ preview pages."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup, FeatureNotFound, Tag

from telegram_crawler.models import ParsedChannel, normalize_username

# Match @username mentions that are not part of an email address.
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@([A-Za-z0-9_]+)")

# Match Telegram links across official t.me / telegram.me / telegram.dog domains.
_TG_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"')\]\}]+",
    re.IGNORECASE,
)

# Trailing sentence punctuation to strip from matched URLs before normalization.
_TRAILING_URL_PUNCT = ".,;:!?،؛؟"

# Generic fallback og:image markers used by Telegram when no channel avatar is shown.
_GENERIC_OG_IMAGE_MARKERS = ("telegram.org/img/", "t_logo", "tg_logo")

_MAX_SAMPLE_TEXTS = 10


def _make_soup(html: str) -> BeautifulSoup:
    """Parse HTML using lxml when available, falling back to stdlib html.parser."""
    try:
        return BeautifulSoup(html, "lxml")
    except (FeatureNotFound, ImportError):
        return BeautifulSoup(html, "html.parser")


def _extract_multiline_text(element: Tag) -> str:
    """Extract text from an HTML element while converting <br> tags to newlines."""
    for br in element.find_all("br"):
        br.replace_with("\n")
    raw = element.get_text().replace("\r\n", "\n")
    lines = [line.strip() for line in raw.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _scan_text_for_candidates(text: str, candidates: list[str]) -> None:
    """Collect raw @username and Telegram URL candidates from a text string."""
    for match in _MENTION_RE.finditer(text):
        candidates.append(match.group(1))
    for match in _TG_URL_RE.finditer(text):
        url_cand = match.group(0).rstrip(_TRAILING_URL_PUNCT)
        if url_cand:
            candidates.append(url_cand)


def extract_discovered_usernames(
    about: str | None,
    soup: BeautifulSoup | None = None,
    self_username: str | None = None,
) -> list[str]:
    """Extract valid, deduplicated Telegram channel/group usernames from bio and posts.

    Scans ``about`` and, when ``soup`` is provided, the scoped containers
    ``.tgme_channel_info_description`` and ``.tgme_channel_history`` (both visible
    text and ``a[href]`` attributes). Excludes invite links (``+...``, ``joinchat``),
    ``/s/`` preview links, private ``/c/`` links, sticker links, reserved/system names,
    invalid shapes, and ``self_username``.
    """
    raw_candidates: list[str] = []
    if about:
        _scan_text_for_candidates(about, raw_candidates)

    if soup is not None:
        for container in soup.select(
            ".tgme_channel_info_description, .tgme_channel_history"
        ):
            container_text = container.get_text(" ", strip=True)
            if container_text:
                _scan_text_for_candidates(container_text, raw_candidates)
            for link in container.select("a[href]"):
                href = link.get("href")
                if isinstance(href, str) and href.strip():
                    _scan_text_for_candidates(href, raw_candidates)

    self_norm = (
        normalize_username(self_username, allow_s_prefix=True)
        if self_username
        else None
    )

    seen: set[str] = set()
    discovered: list[str] = []
    for candidate in raw_candidates:
        normalized = normalize_username(candidate, allow_s_prefix=False)
        if normalized is None or normalized == self_norm or normalized in seen:
            continue
        seen.add(normalized)
        discovered.append(normalized)

    return discovered


def _extract_subscribers_text(info: Tag, soup: BeautifulSoup) -> str | None:
    """Extract subscriber count text preferring counters labeled as subscribers."""
    counters = info.select(".tgme_channel_info_counter") or soup.select(
        ".tgme_channel_info_counter"
    )
    for counter in counters:
        counter_type = counter.select_one(".counter_type")
        if counter_type and "subscriber" in counter_type.get_text(" ", strip=True).lower():
            text = " ".join(counter.get_text(" ", strip=True).split())
            if text:
                return text

    header_counter = info.select_one(".tgme_header_counter") or soup.select_one(
        ".tgme_header_counter"
    )
    if header_counter:
        text = " ".join(header_counter.get_text(" ", strip=True).split())
        if text:
            return text

    if counters:
        text = " ".join(counters[0].get_text(" ", strip=True).split())
        if text:
            return text

    return None


def _extract_avatar_url(info: Tag, soup: BeautifulSoup) -> str | None:
    """Extract channel avatar URL from photo image elements or non-generic og:image."""
    selectors = (
        ".tgme_channel_info_header .tgme_page_photo_image img[src]",
        ".tgme_page_photo_image img[src]",
    )
    for selector in selectors:
        img = info.select_one(selector) or soup.select_one(selector)
        if img is not None:
            src = img.get("src")
            if isinstance(src, str) and src.strip():
                return src.strip()

    og_image = soup.select_one('meta[property="og:image"]')
    if og_image is not None:
        content = og_image.get("content")
        if isinstance(content, str):
            og_url = content.strip()
            lowered = og_url.lower()
            if og_url and not any(marker in lowered for marker in _GENERIC_OG_IMAGE_MARKERS):
                return og_url

    return None


def parse_channel_page(
    username: str,
    html: str,
    final_url: str | None = None,
) -> ParsedChannel:
    """Parse a Telegram ``t.me/s/<username>`` HTML page into a ``ParsedChannel``."""
    norm_username = normalize_username(username, allow_s_prefix=True) or username.strip().lower()

    if final_url is not None and "/s/" not in urlparse(final_url).path:
        return ParsedChannel(
            username=norm_username,
            is_valid=False,
            invalid_reason="final URL is not a /s/ channel preview",
        )

    if not html or not html.strip():
        return ParsedChannel(
            username=norm_username,
            is_valid=False,
            invalid_reason="empty HTML response",
        )

    soup = _make_soup(html)
    info = soup.select_one(".tgme_channel_info")
    if info is None:
        return ParsedChannel(
            username=norm_username,
            is_valid=False,
            invalid_reason="missing .tgme_channel_info",
        )

    title_el = info.select_one(".tgme_channel_info_header_title")
    title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
    if not title:
        return ParsedChannel(
            username=norm_username,
            is_valid=False,
            invalid_reason="missing channel title",
        )

    header = info.select_one(".tgme_channel_info_header")
    is_verified = bool(
        header.select_one(".verified-icon")
        if header is not None
        else info.select_one(".verified-icon")
    )

    desc_el = info.select_one(".tgme_channel_info_description")
    about: str | None = None
    if desc_el is not None:
        extracted_about = _extract_multiline_text(desc_el)
        if extracted_about:
            about = extracted_about

    subscribers_text = _extract_subscribers_text(info, soup)
    avatar_url = _extract_avatar_url(info, soup)

    sample_texts: list[str] = []
    for msg_el in soup.select(".tgme_widget_message_text"):
        msg_text = _extract_multiline_text(msg_el)
        if msg_text:
            sample_texts.append(msg_text)
            if len(sample_texts) >= _MAX_SAMPLE_TEXTS:
                break

    discovered_usernames = extract_discovered_usernames(
        about=about,
        soup=soup,
        self_username=norm_username,
    )

    return ParsedChannel(
        username=norm_username,
        is_valid=True,
        title=title,
        subscribers_text=subscribers_text,
        about=about,
        avatar_url=avatar_url,
        is_verified=is_verified,
        sample_texts=sample_texts,
        discovered_usernames=discovered_usernames,
    )
