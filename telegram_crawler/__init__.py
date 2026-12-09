"""Telegram Persian channel crawler package."""

from .config import CrawlerConfig, DEFAULT_SEEDS, load_seeds, parse_args, setup_logging
from .models import (
    ChannelRecord,
    ChannelStatus,
    FetchResult,
    ParsedChannel,
    PersianDetectionResult,
    RESERVED_USERNAMES,
    USERNAME_RE,
    normalize_username,
)
from .storage import ChannelStorage

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ChannelRecord",
    "ChannelStatus",
    "ChannelStorage",
    "CrawlerConfig",
    "DEFAULT_SEEDS",
    "FetchResult",
    "ParsedChannel",
    "PersianDetectionResult",
    "RESERVED_USERNAMES",
    "USERNAME_RE",
    "load_seeds",
    "normalize_username",
    "parse_args",
    "setup_logging",
]
