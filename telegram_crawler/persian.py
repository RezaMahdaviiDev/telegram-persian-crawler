"""Persian (Farsi) language detection heuristics for Telegram channels."""

from __future__ import annotations

import re
from collections.abc import Sequence

from telegram_crawler.models import PersianDetectionResult

# Threshold on combined title+about alphabetic characters below which sample post
# texts are also inspected (handles English-branded Persian channels).
_SHORT_HEADER_ALPHA_THRESHOLD = 15

# Minimum ratio of Arabic/Persian script letters among all alphabetic characters
# to consider a channel potentially Persian.
_MIN_ARABIC_SCRIPT_RATIO = 0.15

# Relaxed ratio when an English-branded channel has a short, unambiguously Persian
# bio/title (no Arabic-only or Urdu-only letters and explicit Persian signal).
_RELAXED_ENGLISH_BRAND_RATIO = 0.05

# Positive and negative character sets.
PERSIAN_SPECIFIC_LETTERS: frozenset[str] = frozenset("پچژگ")
PERSIAN_KY_LETTERS: frozenset[str] = frozenset("کی")
ARABIC_ONLY_LETTERS: frozenset[str] = frozenset("ةيكى")
URDU_ONLY_LETTERS: frozenset[str] = frozenset("ٹڈڑںےہۂ")

# Common Persian function words and high-frequency channel topic terms.
PERSIAN_COMMON_WORDS: frozenset[str] = frozenset(
    {
        "است",
        "های",
        "برای",
        "این",
        "ایران",
        "تهران",
        "کشور",
        "استان",
        "شهر",
        "کانال",
        "رسمی",
        "اخبار",
        "خبر",
        "خبرفوری",
        "اخبارفوری",
        "خبرگزاری",
        "می",
        "نمی",
        "خود",
        "خودرو",
        "شود",
        "شده",
        "باشد",
        "باشید",
        "هستیم",
        "هستند",
        "دارد",
        "دارند",
        "بود",
        "شد",
        "کرد",
        "کنید",
        "شوید",
        "خواهد",
        "خواهید",
        "توانید",
        "نیز",
        "همه",
        "همراه",
        "شما",
        "همین",
        "همان",
        "دیگر",
        "ولی",
        "اگر",
        "یا",
        "تا",
        "فناوری",
        "ورزش",
        "در",
        "با",
        "از",
        "به",
        "که",
        "را",
        "آموزش",
        "رایگان",
        "فروش",
        "فروشگاه",
        "خرید",
        "قیمت",
        "تخفیف",
        "سفارش",
        "پشتیبانی",
        "تبلیغات",
        "تعرفه",
        "گسترده",
        "تبادل",
        "فهرست",
        "مجله",
        "هواشناسی",
        "استخدام",
        "دانشگاه",
        "بورس",
        "طلا",
        "سکه",
        "دلار",
        "فیلم",
        "آهنگ",
        "کتاب",
        "بیشتر",
        "بهترین",
        "جدیدترین",
        "اولین",
        "بزرگترین",
    }
)

# Digits and punctuation inside \u0600-\u06FF that should not count as letters.
_EXCLUDED_ARABIC_RANGE_CHARS: frozenset[str] = frozenset(
    [
        *(chr(c) for c in range(0x0660, 0x066A)),  # Arabic-Indic digits
        *(chr(c) for c in range(0x06F0, 0x06FA)),  # Extended Arabic-Indic (Persian) digits
        "\u060c",  # Arabic comma ،
        "\u061b",  # Arabic semicolon ؛
        "\u061f",  # Arabic question mark ؟
        "\u0640",  # Tatweel ـ
    ]
)

# Strip optional Arabic diacritics before splitting into script-letter tokens.
_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")


def _is_arabic_script_letter(ch: str) -> bool:
    """Return True if ``ch`` is an Arabic/Persian script letter in U+0600..U+06FF."""
    return (
        "\u0600" <= ch <= "\u06ff"
        and ch not in _EXCLUDED_ARABIC_RANGE_CHARS
        and ch.isalpha()
    )


def _is_alpha_char(ch: str) -> bool:
    """Return True if ``ch`` is an alphabetic letter (excluding tatweel)."""
    return ch != "\u0640" and ch.isalpha()


def _extract_script_words(text: str) -> list[str]:
    """Extract contiguous Arabic/Persian script letter sequences as words.

    Splits on whitespace, punctuation, digits, and ZWNJ (U+200C) so prefixes/suffixes
    such as ``می‌شود`` or ``کتاب‌های`` yield separate tokens ``می``, ``شود``, ``های``.
    """
    cleaned = _DIACRITICS_RE.sub("", text)
    words: list[str] = []
    current: list[str] = []
    for ch in cleaned:
        if _is_arabic_script_letter(ch):
            current.append(ch)
        elif current:
            words.append("".join(current))
            current.clear()
    if current:
        words.append("".join(current))
    return words


def _analyze_text(text: str) -> tuple[int, int, int, int, int, int, float]:
    """Compute script and vocabulary metrics for a combined text string."""
    alpha_count = 0
    arabic_script_count = 0
    persian_specific_count = 0
    persian_ky_count = 0
    arabic_only_count = 0
    urdu_only_count = 0

    for ch in text:
        if not _is_alpha_char(ch):
            continue
        alpha_count += 1
        if _is_arabic_script_letter(ch):
            arabic_script_count += 1

        if ch in PERSIAN_SPECIFIC_LETTERS:
            persian_specific_count += 1
        elif ch in PERSIAN_KY_LETTERS:
            persian_ky_count += 1
        elif ch in ARABIC_ONLY_LETTERS:
            arabic_only_count += 1
        elif ch in URDU_ONLY_LETTERS:
            urdu_only_count += 1

    words = _extract_script_words(text)
    persian_word_count = sum(1 for word in words if word in PERSIAN_COMMON_WORDS)

    score = (
        persian_specific_count * 3.0
        + persian_ky_count * 0.5
        + persian_word_count * 2.0
        - arabic_only_count * 1.5
        - urdu_only_count * 3.0
    )
    return (
        alpha_count,
        arabic_script_count,
        persian_specific_count,
        arabic_only_count,
        urdu_only_count,
        persian_word_count,
        score,
    )


def detect_persian(
    title: str | None = None,
    about: str | None = None,
    sample_texts: Sequence[str] | None = None,
) -> PersianDetectionResult:
    """Classify whether a Telegram channel is Persian based on title, bio, and sample posts.

    Combines ``title`` and ``about`` first; inspects ``sample_texts`` as fallback context
    when header alphabetic characters are below 15, or when the header contains some
    Arabic/Persian script alongside an English brand but has a low script ratio or
    inconclusive score.
    """
    header_parts = [part for part in (title, about) if part]
    combined = "\n".join(header_parts)
    metrics = _analyze_text(combined)
    (
        alpha_count,
        arabic_script_count,
        persian_specific_count,
        arabic_only_count,
        urdu_only_count,
        persian_word_count,
        score,
    ) = metrics

    if sample_texts:
        sample_parts = [part for part in sample_texts if part]
        if sample_parts:
            header_ratio = arabic_script_count / alpha_count if alpha_count > 0 else 0.0
            needs_sample_fallback = alpha_count < _SHORT_HEADER_ALPHA_THRESHOLD or (
                arabic_script_count > 0
                and (header_ratio < _MIN_ARABIC_SCRIPT_RATIO or score <= 0.0)
            )
            if needs_sample_fallback:
                combined = "\n".join([*header_parts, *sample_parts])
                (
                    alpha_count,
                    arabic_script_count,
                    persian_specific_count,
                    arabic_only_count,
                    urdu_only_count,
                    persian_word_count,
                    score,
                ) = _analyze_text(combined)

    if alpha_count == 0:
        return PersianDetectionResult(
            is_persian=False,
            score=0.0,
            arabic_script_ratio=0.0,
            persian_specific_count=0,
            reason="no alphabetic characters",
        )

    arabic_script_ratio = arabic_script_count / alpha_count

    # Allow English-branded channels with a concise Persian bio/title when
    # unambiguously Persian signals exist and no Arabic/Urdu-only markers appear.
    has_unambiguous_persian = (
        arabic_script_count >= 3
        and arabic_only_count == 0
        and urdu_only_count == 0
        and (persian_specific_count >= 1 or persian_word_count >= 1)
    )
    min_ratio = (
        _RELAXED_ENGLISH_BRAND_RATIO
        if has_unambiguous_persian
        else _MIN_ARABIC_SCRIPT_RATIO
    )

    if arabic_script_ratio < min_ratio:
        return PersianDetectionResult(
            is_persian=False,
            score=score,
            arabic_script_ratio=arabic_script_ratio,
            persian_specific_count=persian_specific_count,
            reason="low Arabic/Persian script ratio",
        )

    # Urdu shares پ/ک/ی with Persian; reject when Urdu-specific letters dominate
    # or appear without supporting Persian vocabulary.
    if urdu_only_count > 0 and (
        urdu_only_count >= 2 or score <= 0.0 or persian_word_count == 0
    ):
        return PersianDetectionResult(
            is_persian=False,
            score=score,
            arabic_script_ratio=arabic_script_ratio,
            persian_specific_count=persian_specific_count,
            reason="Urdu-specific characters detected",
        )

    if score <= 0.0:
        return PersianDetectionResult(
            is_persian=False,
            score=score,
            arabic_script_ratio=arabic_script_ratio,
            persian_specific_count=persian_specific_count,
            reason="non-positive Persian language score",
        )

    return PersianDetectionResult(
        is_persian=True,
        score=score,
        arabic_script_ratio=arabic_script_ratio,
        persian_specific_count=persian_specific_count,
        reason="Persian script and vocabulary detected",
    )


def is_persian_channel(
    title: str | None = None,
    about: str | None = None,
    sample_texts: Sequence[str] | None = None,
) -> bool:
    """Return True if the channel is classified as Persian."""
    return detect_persian(title=title, about=about, sample_texts=sample_texts).is_persian
