"""Unit tests for Persian language detection and Telegram HTML parsing."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

# Ensure the workspace root is importable when invoked as `pytest tests/test_parser_persian.py`.
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from telegram_crawler.parser import (
    extract_discovered_usernames,
    is_hub_channel,
    parse_channel_page,
    parse_history_page,
)
from telegram_crawler.persian import detect_persian, is_persian_channel
from telegram_crawler.seed_finder import (
    CURATED_PERSIAN_SEEDS,
    format_seeds_file,
    verify_seeds_live,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _read_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Persian language detection tests
# ---------------------------------------------------------------------------


def test_detect_persian_with_persian_specific_letters() -> None:
    res = detect_persian(
        title="پخش زنده گجت‌های جدید",
        about="چشم‌انداز فناوری و ژورنال تخصصی",
    )
    assert res.is_persian is True
    assert res.persian_specific_count >= 4
    assert res.score > 0
    assert res.arabic_script_ratio > 0.8
    assert is_persian_channel(title="پخش زنده گجت‌های جدید") is True


def test_detect_persian_without_persian_specific_letters() -> None:
    res = detect_persian(
        title="اخبار رسمی ایران و فناوری",
        about="تحلیل بازار و رسانه های دیجیتال در تهران",
    )
    assert res.is_persian is True
    assert res.persian_specific_count == 0
    assert res.score > 0


def test_detect_persian_mixed_english_brand_and_persian_bio() -> None:
    res = detect_persian(
        title="TechPulse Official",
        about="کانال رسمی اخبار فناوری و هوش مصنوعی برای علاقه‌مندان در ایران",
    )
    assert res.is_persian is True
    assert res.score > 0
    assert 0.15 < res.arabic_script_ratio < 1.0


def test_detect_persian_english_brand_uses_sample_texts_when_header_short() -> None:
    # Combined title + about has < 15 alphabetic characters, so sample_texts are inspected.
    res = detect_persian(
        title="DigiNews",
        about="Tech",
        sample_texts=[
            "امروز اپل گوشی جدید خود را در ایران معرفی کرد.",
            "این کانال برای پوشش اخبار فناوری است.",
        ],
    )
    assert res.is_persian is True
    assert res.score > 0


def test_detect_persian_ignores_sample_texts_when_header_has_enough_alpha_chars() -> None:
    # Combined title + about has >= 15 alphabetic chars (all English), so sample_texts are skipped.
    res = detect_persian(
        title="Global Tech Updates",
        about="Daily English news",
        sample_texts=["این متن فارسی نباید در نظر گرفته شود"],
    )
    assert res.is_persian is False
    assert res.arabic_script_ratio == 0.0


def test_detect_persian_rejects_arabic() -> None:
    res = detect_persian(
        title="أخبار التكنولوجيا العربية",
        about="القناة الرسمية للأخبار التقنية والعلمية في العالم العربي ومصر",
    )
    assert res.is_persian is False
    assert res.score < 0


def test_detect_persian_rejects_arabic_without_marked_letters() -> None:
    res = detect_persian(title="أخبار العالم")
    assert res.is_persian is False
    assert res.score == 0.0


def test_detect_persian_rejects_english_and_russian() -> None:
    en = detect_persian(
        title="Python Developers",
        about="News, tutorials, and libraries for Python programmers.",
    )
    ru = detect_persian(
        title="Новости технологий",
        about="Официальный канал о программировании и науке.",
    )
    assert en.is_persian is False
    assert en.arabic_script_ratio == 0.0
    assert ru.is_persian is False
    assert ru.arabic_script_ratio == 0.0


def test_detect_persian_rejects_urdu() -> None:
    urdu_1 = detect_persian(
        title="پاکستان کی تازہ خبریں",
        about="اردو خبریں اور کھیل کے لیے ہمارا چینل جوائن کریں۔",
    )
    urdu_2 = detect_persian(
        title="پاکستان کے لیے",
        about="روزنامہ ڈان",
    )
    assert urdu_1.is_persian is False
    assert urdu_2.is_persian is False


def test_detect_persian_rejects_empty_digits_punctuation_and_emoji() -> None:
    for title, about in [
        (None, None),
        ("", "   \n\t "),
        ("1234567890", "۱۲۳۴۵۶۷۸۹۰ ٠١٢٣٤٥"),
        ("،؛؟!@#", "🔥🚀💻✨"),
    ]:
        res = detect_persian(title=title, about=about)
        assert res.is_persian is False
        assert res.arabic_script_ratio == 0.0
        assert res.score == 0.0


# ---------------------------------------------------------------------------
# HTML parser and username discovery tests
# ---------------------------------------------------------------------------


def test_parse_valid_persian_channel_fixture() -> None:
    html = _read_fixture("persian_channel.html")
    parsed = parse_channel_page(
        "Zoomit_Test",
        html,
        final_url="https://t.me/s/zoomit_test",
    )

    assert parsed.is_valid is True
    assert parsed.invalid_reason is None
    assert parsed.username == "zoomit_test"
    assert parsed.title == "زومیت | فناوری و علم"
    assert parsed.subscribers_text == "450K subscribers"
    assert parsed.is_verified is True
    assert parsed.avatar_url == "https://cdn4.telegram-cdn.org/file/zoomit_avatar.jpg"
    assert parsed.about is not None
    assert "\n" in parsed.about
    assert "کانال رسمی اخبار فناوری" in parsed.about

    # Up to 10 sample texts even though fixture has 12 messages.
    assert len(parsed.sample_texts) == 10
    assert parsed.sample_texts[0].startswith("گزارش ویژه")
    assert parsed.sample_texts[-1].startswith("پست دهم")

    # Discovery checks: order-preserving, deduplicated, scoped, filtered.
    assert parsed.discovered_usernames == [
        "digiato",
        "varzesh3",
        "tech_iran",
        "persian_science",
        "link_only_chan",
        "khabaronline_ir",
        "post_eleven_chan",
        "isna94",
    ]
    for excluded in (
        "zoomit_test",
        "outside_header_channel",
        "outside_footer_channel",
        "telegram",
        "botfather",
        "ignored_s_prefix",
        "persianpack",
        "zoomit",
        "gmail",
    ):
        assert excluded not in parsed.discovered_usernames

    lang = detect_persian(parsed.title, parsed.about, parsed.sample_texts)
    assert lang.is_persian is True


def test_parse_arabic_channel_fixture_and_fallbacks() -> None:
    html = _read_fixture("arabic_channel.html")
    parsed = parse_channel_page(
        "arabic_news_test",
        html,
        final_url="https://t.me/s/arabic_news_test",
    )

    assert parsed.is_valid is True
    assert parsed.title == "أخبار التكنولوجيا العربية"
    assert parsed.subscribers_text == "85K subscribers"
    assert parsed.is_verified is False
    # Generic telegram.org/img/t_logo.png og:image must be ignored.
    assert parsed.avatar_url is None
    assert parsed.discovered_usernames == ["arabic_partner_ch", "arabtech_daily"]

    lang = detect_persian(parsed.title, parsed.about, parsed.sample_texts)
    assert lang.is_persian is False


def test_parse_invalid_channel_cases() -> None:
    invalid_html = _read_fixture("invalid_channel.html")
    parsed_missing = parse_channel_page(
        "invalid_chan",
        invalid_html,
        final_url="https://t.me/s/invalid_chan",
    )
    assert parsed_missing.is_valid is False
    assert parsed_missing.invalid_reason is not None

    persian_html = _read_fixture("persian_channel.html")
    parsed_redirect = parse_channel_page(
        "zoomit_test",
        persian_html,
        final_url="https://t.me/zoomit_test",
    )
    assert parsed_redirect.is_valid is False

    parsed_empty_html = parse_channel_page("zoomit_test", "   ")
    assert parsed_empty_html.is_valid is False

    empty_title_html = """
    <html><body>
      <div class="tgme_channel_info">
        <div class="tgme_channel_info_header">
          <div class="tgme_channel_info_header_title">   </div>
        </div>
      </div>
    </body></html>
    """
    parsed_empty_title = parse_channel_page("zoomit_test", empty_title_html)
    assert parsed_empty_title.is_valid is False


def test_parse_avatar_og_image_and_counter_fallbacks() -> None:
    html = """
    <html>
      <head>
        <meta property="og:image" content="https://cdn5.telegram-cdn.org/file/custom_og.jpg">
      </head>
      <body>
        <div class="tgme_channel_info">
          <div class="tgme_channel_info_header">
            <div class="tgme_channel_info_header_title">کانال تست</div>
          </div>
          <div class="tgme_channel_info_counters">
            <div class="tgme_channel_info_counter">
              <span class="counter_value">99</span>
              <span class="counter_type">members</span>
            </div>
          </div>
        </div>
      </body>
    </html>
    """
    parsed = parse_channel_page("test_chan", html)
    assert parsed.is_valid is True
    assert parsed.avatar_url == "https://cdn5.telegram-cdn.org/file/custom_og.jpg"
    assert parsed.subscribers_text == "99 members"


def test_extract_discovered_usernames_standalone() -> None:
    about = (
        "Contact admin@example.com or @alpha_chan. "
        "Mirror: t.me/beta_chan, https://t.me/s/skip_this, t.me/+invite123, "
        "t.me/joinchat/XYZ, t.me/c/1234/5, t.me/addstickers/pack, @self_chan."
    )
    soup = BeautifulSoup(
        """
        <div class="tgme_channel_info_description">
          <a href="https://telegram.dog/gamma_chan/42">گاما</a>
        </div>
        <div class="tgme_channel_history">
          <div class="tgme_widget_message_text">با @delta_chan و @alpha_chan</div>
        </div>
        <div class="tgme_footer">
          <a href="https://t.me/outside_chan">Ignore</a>
        </div>
        """,
        "html.parser",
    )
    found = extract_discovered_usernames(about, soup=soup, self_username="self_chan")
    assert found == ["alpha_chan", "beta_chan", "gamma_chan", "delta_chan"]


def test_detect_persian_english_brand_with_short_persian_bio_and_posts() -> None:
    res_bio = detect_persian(
        title="Awesome Tech & Crypto Updates Official Channel",
        about="فناوری",
    )
    assert res_bio.is_persian is True

    res_posts = detect_persian(
        title="Awesome Tech & Crypto Updates Official Channel",
        about="ایران",
        sample_texts=[
            "امروز قیمت ارز دیجیتال در بازار ایران تغییر کرد.",
            "این کانال برای پوشش اخبار فناوری است.",
        ],
    )
    assert res_posts.is_persian is True

    res_persian_ads = detect_persian(
        title="\u200c Do You Know | مجله ™",
        about="سفارش تبلیغات و مطالب معتبر هستند اگر سوال شود اطلاع رسانی خواهد شد",
    )
    assert res_persian_ads.is_persian is True


def test_parse_next_before_extraction() -> None:
    html_data_before = """
    <html><body>
      <div class="tgme_channel_info">
        <div class="tgme_channel_info_header">
          <div class="tgme_channel_info_header_title">کانال تست</div>
        </div>
      </div>
      <div class="tgme_channel_history">
        <a class="tme_messages_more js-messages_more"
           href="/s/test_chan?before=9876"
           data-before="4321">Load more</a>
      </div>
    </body></html>
    """
    parsed_data = parse_channel_page("test_chan", html_data_before)
    assert parsed_data.next_before == "4321"

    html_href_only = """
    <html><body>
      <div class="tgme_channel_info">
        <div class="tgme_channel_info_header">
          <div class="tgme_channel_info_header_title">کانال تست</div>
        </div>
      </div>
      <div class="tgme_channel_history">
        <a href="https://t.me/s/test_chan?before=12345">Older posts</a>
      </div>
    </body></html>
    """
    parsed_href = parse_channel_page("test_chan", html_href_only)
    assert parsed_href.next_before == "12345"

    html_none = _read_fixture("persian_channel.html")
    parsed_none = parse_channel_page("zoomit_test", html_none)
    assert parsed_none.next_before is None


def test_parse_history_page() -> None:
    history_html = """
    <div class="tgme_channel_history">
      <a class="tme_messages_more" href="/s/hub_chan?before=555" data-before="555">More</a>
      <div class="tgme_widget_message">
        <div class="tgme_widget_message_text">معرفی @first_chan و @hub_chan</div>
        <a class="tgme_widget_message_inline_button" href="https://t.me/second_chan">عضویت</a>
      </div>
    </div>
    <header class="tgme_header">
      <a href="https://t.me/outside_header_channel">Ignore</a>
    </header>
    """
    discovered, next_before = parse_history_page("hub_chan", history_html)
    assert discovered == ["first_chan", "second_chan"]
    assert next_before == "555"

    assert parse_history_page("hub_chan", "   ") == ([], None)


def test_extract_discovered_usernames_zwnj_and_extra_widgets() -> None:
    about = "همراهی با @alpha_chan\u200c و متن\u200c@beta_chan\u200cادامه و https://t.me/gamma_chan\u200cمتن"
    soup = BeautifulSoup(
        """
        <header class="tgme_header">
          <a href="https://t.me/outside_header_channel">Ignore</a>
        </header>
        <div class="tgme_channel_history">
          <div class="tgme_widget_message_text">سلام به @delta_chan\u200cعزیز</div>
        </div>
        <a class="tgme_widget_message_inline_button" href="https://t.me/inline_btn_chan">Join</a>
        <div class="tgme_widget_message_forwarded_from_name">
          <a href="https://t.me/forwarded_chan">Forwarded</a>
        </div>
        <div class="tgme_widget_message_link_preview">
          <a href="https://t.me/preview_chan">Preview</a>
        </div>
        """,
        "html.parser",
    )
    found = extract_discovered_usernames(about, soup=soup, self_username="self_chan")
    assert found == [
        "alpha_chan",
        "beta_chan",
        "gamma_chan",
        "delta_chan",
        "inline_btn_chan",
        "forwarded_chan",
        "preview_chan",
    ]
    assert "outside_header_channel" not in found


def test_is_hub_channel() -> None:
    assert is_hub_channel("کانال عادی", "اخبار روز", 1000, 3) is True
    assert is_hub_channel("کانال عادی", "اخبار روز", 1000, 2) is False
    assert is_hub_channel("کانال بزرگ", "اخبار روز", 50_000, 0) is True

    for kw in (
        "تبلیغات",
        "گسترده",
        "تبادل",
        "فهرست",
        "لیست کانال",
        "دایرکتوری",
        "معرفی کانال",
        "تعرفه",
        "بنر",
        "اخبار فوری",
    ):
        assert is_hub_channel(f"کانال {kw}", None, 100, 0) is True
        assert is_hub_channel("کانال تست", f"بخش {kw} ما", 100, 0) is True


def test_curated_persian_seeds_catalog() -> None:
    assert len(CURATED_PERSIAN_SEEDS) >= 180
    assert len(CURATED_PERSIAN_SEEDS) == len(set(CURATED_PERSIAN_SEEDS))
    for hub in (
        "ava_tab",
        "gostarde_maino",
        "rouz_tab",
        "ads_fori",
        "adsfarakav",
        "utbazar",
        "ostanha_tarefe",
    ):
        assert hub in CURATED_PERSIAN_SEEDS


def test_verify_seeds_live_mocked_and_format() -> None:
    persian_html = _read_fixture("persian_channel.html")
    arabic_html = _read_fixture("arabic_channel.html")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/s/digiato":
            return httpx.Response(200, text=persian_html)
        if path == "/s/arabic_chan":
            return httpx.Response(200, text=arabic_html)
        if path == "/s/redirected_chan":
            return httpx.Response(
                302,
                headers={"Location": "https://t.me/redirected_chan"},
            )
        if path == "/redirected_chan":
            return httpx.Response(200, text=persian_html)
        return httpx.Response(404, text="Not found")

    transport = httpx.MockTransport(handler)
    verified = asyncio.run(
        verify_seeds_live(
            ["digiato", "arabic_chan", "redirected_chan", "missing_chan"],
            concurrency=2,
            transport=transport,
        )
    )
    assert len(verified) == 1
    assert verified[0]["username"] == "digiato"
    assert verified[0]["category"] == "Tech, AI & Programming"

    formatted = format_seeds_file(verified)
    assert "# Tech, AI & Programming\ndigiato" in formatted
