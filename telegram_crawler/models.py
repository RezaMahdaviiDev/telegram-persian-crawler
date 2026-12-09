"""Core data models, constants, and username normalization for the Telegram crawler."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any


class ChannelStatus(str, Enum):
    """Lifecycle states for a Telegram channel in the crawl queue."""

    PENDING = "pending"
    COMPLETED = "completed"
    NON_PERSIAN = "non_persian"
    INVALID = "invalid"
    ERROR = "error"


# Telegram public usernames: 5-32 chars, lowercase ASCII letters/digits/underscores,
# must start with a letter, cannot contain "__", and cannot end with "_".
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_]{4,31}$")

# Telegram system routes, official bots, and reserved path segments that are not channels.
RESERVED_USERNAMES: frozenset[str] = frozenset(
    {
        "s",
        "c",
        "iv",
        "bg",
        "k",
        "a",
        "z",
        "joinchat",
        "addstickers",
        "addtheme",
        "addemoji",
        "addlist",
        "share",
        "proxy",
        "socks",
        "setlanguage",
        "confirmphone",
        "login",
        "giftcode",
        "boost",
        "invoice",
        "nft",
        "telegram",
        "support",
        "admin",
        "botfather",
        "spambot",
        "spam",
        "stickers",
        "sticker",
        "gif",
        "vid",
        "pic",
        "bing",
        "wiki",
        "imdb",
        "youtube",
        "like",
        "vote",
        "pollbot",
        "controllerbot",
        "telegraph",
        "instantview",
        "telesco",
        "contact",
        "privacy",
        "tos",
        "faq",
        "blog",
        "press",
        "jobs",
        "apps",
        "desktop",
        "android",
        "ios",
        "macos",
        "web",
        "durov",
        "wallet",
        "fragment",
        "premiumbot",
        "donate",
        "quizbot",
        "gamee",
    }
)

_TELEGRAM_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(.*)$",
    re.IGNORECASE,
)

_DIGIT_TRANSLATION = str.maketrans(
    {
        "۰": "0",
        "۱": "1",
        "۲": "2",
        "۳": "3",
        "۴": "4",
        "۵": "5",
        "۶": "6",
        "۷": "7",
        "۸": "8",
        "۹": "9",
        "٠": "0",
        "١": "1",
        "٢": "2",
        "٣": "3",
        "٤": "4",
        "٥": "5",
        "٦": "6",
        "٧": "7",
        "٨": "8",
        "٩": "9",
        "٬": ",",
        "٫": ".",
        "\u00a0": " ",
        "\u202f": " ",
        "\u200c": " ",
    }
)

_SUBSCRIBERS_RE = re.compile(
    r"(?<![-\w.,])(\d+(?:[,\s]+\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*([KMB])?(?![\w.,])",
    re.IGNORECASE,
)

_LOW_PRIORITY_USERNAME_RE = re.compile(
    r"(?:bot$|_admin(?:$|_)|^admin_|_support(?:$|_)|^support_|^ertebat_|_ertebat_|_ads(?:$|_)|marketer)"
)

_SUBSCRIBER_MULTIPLIERS: dict[str, int] = {
    "K": 1_000,
    "M": 1_000_000,
    "B": 1_000_000_000,
}


def parse_subscribers_count(text: str | None) -> int | None:
    """Parse Telegram subscriber strings like ``'1.31M subscribers'`` or ``'۱۲۳۴'`` into an integer."""
    if not isinstance(text, str):
        return None
    normalized = text.translate(_DIGIT_TRANSLATION).strip()
    if not normalized:
        return None

    match = _SUBSCRIBERS_RE.search(normalized)
    if match is None:
        return None

    number_str = re.sub(r"[,\s]+", "", match.group(1))
    suffix = match.group(2).upper() if match.group(2) else ""
    try:
        value = Decimal(number_str)
    except InvalidOperation:
        return None

    multiplier = _SUBSCRIBER_MULTIPLIERS.get(suffix, 1)
    return int(value * multiplier)


def classify_candidate_priority(username: str, *, is_seed: bool = False) -> int:
    """Assign queue priority: 100 for seeds, 10 for bot/support/admin/ad accounts, 50 otherwise."""
    if is_seed:
        return 100
    lowered = username.strip().lstrip("@").lower()
    if _LOW_PRIORITY_USERNAME_RE.search(lowered):
        return 10
    return 50


def normalize_username(raw: str, *, allow_s_prefix: bool = False) -> str | None:
    """Normalize a raw Telegram username or t.me link into a canonical lowercase username.

    Returns ``None`` if the input is an invite link, private channel link, reserved/system
    username, invalid username shape, or (when ``allow_s_prefix=False``) a ``t.me/s/...`` URL.
    """
    if not isinstance(raw, str):
        return None

    candidate = raw.strip()
    if not candidate:
        return None

    if candidate.startswith("@"):
        candidate = candidate[1:].strip()
        if not candidate:
            return None

    url_match = _TELEGRAM_URL_RE.match(candidate)
    if url_match:
        path = url_match.group(1)
    else:
        # Reject non-Telegram URLs such as https://example.com/zoomit.
        if "://" in candidate:
            return None
        path = candidate

    # Strip ?query and #fragment, then trailing slashes.
    path = re.split(r"[?#]", path, maxsplit=1)[0].rstrip("/")
    if not path:
        return None

    segments = path.split("/")
    if not segments or not segments[0]:
        return None

    # Reject invite links (t.me/+...) immediately.
    if segments[0].startswith("+"):
        return None

    if segments[0].lower() == "s":
        if not allow_s_prefix:
            return None
        segments = segments[1:]
        if not segments or not segments[0]:
            return None

    # Allow at most a trailing numeric post ID (e.g., t.me/zoomit/1234).
    if len(segments) > 2:
        return None
    if len(segments) == 2:
        post_id = segments[1]
        if not (post_id.isascii() and post_id.isdigit()):
            return None

    username = segments[0].lower()
    if not USERNAME_RE.match(username):
        return None
    if "__" in username or username.endswith("_") or username in RESERVED_USERNAMES:
        return None

    return username


@dataclass(slots=True)
class ParsedChannel:
    """Structured fields extracted from a Telegram public channel preview page."""

    username: str
    is_valid: bool
    invalid_reason: str | None = None
    title: str | None = None
    subscribers_text: str | None = None
    about: str | None = None
    avatar_url: str | None = None
    is_verified: bool = False
    sample_texts: list[str] = field(default_factory=list)
    discovered_usernames: list[str] = field(default_factory=list)
    next_before: str | None = None


@dataclass(slots=True)
class ChannelRecord:
    """Persistent representation of a channel in SQLite and JSONL output."""

    username: str
    status: ChannelStatus
    title: str | None = None
    subscribers_text: str | None = None
    about: str | None = None
    avatar_url: str | None = None
    is_verified: bool = False
    discovered_from: str | None = None
    crawled_at: str | None = None
    subscribers_count: int | None = None
    mention_count: int = 1
    discovered_count: int = 0
    pages_crawled: int = 1
    last_history_before: str | None = None

    def to_jsonl_dict(self) -> dict[str, Any]:
        """Serialize this channel record into the JSONL export schema."""
        return {
            "username": self.username,
            "status": self.status.value,
            "is_persian": self.status == ChannelStatus.COMPLETED,
            "title": self.title,
            "subscribers_text": self.subscribers_text,
            "subscribers_count": self.subscribers_count,
            "about": self.about,
            "avatar_url": self.avatar_url,
            "is_verified": bool(self.is_verified),
            "discovered_from": self.discovered_from,
            "crawled_at": self.crawled_at,
            "url": f"https://t.me/s/{self.username}",
        }


@dataclass(slots=True)
class FetchResult:
    """HTTP fetch outcome for a single channel preview request."""

    username: str
    url: str
    final_url: str | None = None
    status_code: int | None = None
    html: str | None = None
    redirected_away: bool = False
    not_found: bool = False
    error: str | None = None
    attempts: int = 1


@dataclass(slots=True)
class PersianDetectionResult:
    """Heuristic language classification outcome for a channel."""

    is_persian: bool
    score: float
    arabic_script_ratio: float
    persian_specific_count: int
    reason: str
