"""Curated Persian Telegram channel seed catalog and live `/s/` preview verifier."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

from telegram_crawler.models import normalize_username
from telegram_crawler.parser import parse_channel_page
from telegram_crawler.persian import detect_persian

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Diverse candidate catalog grouped by category (deduplicated into CURATED_PERSIAN_SEEDS).
SEED_CATEGORIES: dict[str, tuple[str, ...]] = {
    "News & Current Affairs": (
        "isna94",
        "khabaronline_ir",
        "mehrnews",
        "akhbarefori",
        "akharinkhabar",
        "saberin_ir",
        "saberin",
        "akhbar_montakhab",
        "khabare_vije",
        "iranni_news",
        "iranfnews",
        "akhbare_moheem",
        "khabar_furei",
        "khabar_fouri",
        "akhbarfouri",
        "khabari",
        "haftsobh_news",
        "farsna",
        "irna_1313",
        "yjcnewschannel",
        "tabnak",
        "entekhab_ir",
        "fararu_com",
        "hamshahrinews",
        "etemadonline",
        "sharghdaily",
        "jamarannews",
        "bartarinha_ir",
        "serfan_jahateetelae",
        "akhbaremovasagh_ir",
        "newsfori",
        "farse_news1",
        "khabr_onlin",
        "khabariran",
        "irannews",
        "irankhabar",
        "havades_roz",
        "hadesehnegar",
        "talkhandesiyasi",
    ),
    "Tech, AI & Programming": (
        "digiato",
        "techrato",
        "sakhtafzarmag",
        "gadgetnews_net",
        "toranji_ir",
        "vigiato",
        "zoomg_ir",
        "gamefa",
        "peivast",
        "itna_ir",
        "ictna",
        "shanbe_mag",
        "quera_ir",
        "faradars",
        "maktabkhooneh",
        "sabzlearn",
        "roocket",
        "daneshjooyar",
        "python_ir",
        "irpython",
        "linux_ir",
        "ai_iran",
        "arvancloud",
        "cafebazaar",
        "digikala",
        "snapp_official",
        "snappbox",
        "torob_ir",
        "divar_official",
        "rooziato_com",
        "niazcom_ir",
        "tick_v2ray",
        "marzshekan",
    ),
    "Finance, Bourse, Crypto & Gold": (
        "agahcom",
        "kianbrokerage",
        "kianfinancialgroup",
        "feghtesad",
        "feghtesadradio",
        "ecoiran_webtv",
        "eco_voice",
        "rahavard365",
        "sena_news",
        "donya_e_eqtesad",
        "eghtesadonline",
        "tejaratnews",
        "bourse24ir",
        "sahamyab",
        "mofid_securities",
        "bankmelli_ir",
        "en_bank_ir",
        "omidinvestmentbank",
        "arzdigital",
        "mihanblockchain",
        "nobitexmarket",
        "wallex_ir",
        "bitpin",
        "arz_fouri",
        "stock_fouri",
        "dolar_403",
        "economic_news_channel",
        "aghaye_eghtesad",
        "nabzehbazaar",
        "eghtesadroom",
        "nerkh_foris",
        "akhbaretalaa",
        "currency_goold",
        "dollartala1",
        "sahandarb",
        "exonyx",
        "rionex",
        "arongroupsbroker",
    ),
    "Sports": (
        "varzesh3",
        "varzesh3_site",
        "anten",
        "khabar_varzeshee",
        "tarafdari",
        "footballi_net",
        "fotball360",
        "footballbartar3t",
        "perspolisirfans",
        "esteghlallinews",
        "sorkh1967",
        "esteghlal_ss",
        "esteghlalpage",
        "esteghlal",
        "havadari_soorkh",
        "tirax_tur",
        "persepolisfc_irann",
        "havadaranpersepoliss",
        "sportbaadnews",
        "sportbadnews",
        "persiansbarcaa",
        "dashaghnews",
        "goall_center",
        "sportnavad",
        "pasegoal",
        "sobhvarzeshi",
        "league2football_ir",
        "league3football_ir",
        "realmadrid_ir",
        "sepahan_official",
    ),
    "Cinema, Series, Music & Books": (
        "filimo",
        "namava",
        "filmnet_ir",
        "cinemadaily",
        "digimoviez",
        "zarfilm",
        "ketabrah",
        "taaghche",
        "fidibo",
        "ketab_baz",
        "sher_o_adab",
        "radiojavan",
        "musicema",
        "nava_ir",
        "beeptunes",
        "bpluspodcast",
        "channellb",
        "animotionart",
        "artist_scoop",
        "wallpaper_4k3d",
        "persiansvideos",
    ),
    "Education, Konkoor & Language": (
        "kanoonir",
        "ghalamchi",
        "gaj_ir",
        "kheilisabz",
        "konkoor_ir",
        "zaban_amoozi",
        "english_farsi",
        "ielts_iran",
        "uttweet",
        "sharif_daily",
        "amirkabir_uni",
        "daneshgah_tehran",
        "iraninovin_official",
        "mreza_danaei",
        "nymkat",
    ),
    "Humor, Lifestyle, Health & Auto": (
        "gizmiztel",
        "kafiha",
        "ajibvalivaghaei",
        "midanesti",
        "irwonders",
        "parazit",
        "gilin_gilin",
        "teleboon",
        "aalijnab",
        "jaleb",
        "herochnl",
        "harfehesaabei",
        "cafebehtarin",
        "majaleh_bedanim",
        "ajayebe_jahann",
        "tweetychannel",
        "persianstweett",
        "bayadbedoni",
        "big_world",
        "ancientir",
        "lastsecondtours",
        "snapptrip",
        "alibaba_ir",
        "arobus_ir",
        "majalepezeshki",
        "doctor_tel",
        "ettelaatdrug",
        "behdasht_iran",
        "woorld_he",
        "khodro_akhbar",
        "nabzkhodroo",
        "automobileprice",
        "asrekhodro",
        "khodrobank",
    ),
    "Iran 31 Provinces News": (
        "akhbartehran",           # Tehran
        "havades_ttehran",        # Tehran
        "alborz_news",            # Alborz
        "karaj_news",             # Alborz
        "esfahan_news",           # Isfahan
        "isfahan_akhbar",         # Isfahan
        "mashhad_news",           # Khorasan Razavi
        "mashhad_fori",           # Khorasan Razavi
        "shiraz_news",            # Fars
        "fars_akhbar",            # Fars
        "tabriz_news",            # East Azerbaijan
        "tabriz_akhbar",          # East Azerbaijan
        "urmia_news",             # West Azerbaijan
        "mazandaran_news",        # Mazandaran
        "gilan_news",             # Gilan
        "ahvaz_news",             # Khuzestan
        "khouzestan_news",        # Khuzestan
        "kermanshah19",           # Kermanshah
        "kerman_news",            # Kerman
        "hormozgan_news",         # Hormozgan
        "qom_news",               # Qom
        "yazd_news",              # Yazd
        "arak_news",              # Markazi
        "qazvin_news",            # Qazvin
        "hamedan_news",           # Hamedan
        "lorestan_news",          # Lorestan
        "kurdistan_news",         # Kurdistan
        "ardabil_news",           # Ardabil
        "zanjan_news",            # Zanjan
        "golestan_news",          # Golestan
        "akhbarkhorasanshomali",  # North Khorasan
        "khorasanjonobi_news",    # South Khorasan
        "semnan_news",            # Semnan
        "bushehr_news",           # Bushehr
        "chb_news",               # Chaharmahal & Bakhtiari
        "kohgiluyeh_news",        # Kohgiluyeh & Boyer-Ahmad
        "ilam_news",              # Ilam
        "zahedan_news",           # Sistan & Baluchestan
        "baluchestan_news",       # Sistan & Baluchestan
        "akhbarhavashenasii",     # National weather
    ),
    "High-Yield Ad, Exchange & Directory Hubs": (
        "ava_tab",
        "gostarde_maino",
        "rouz_tab",
        "ads_fori",
        "adsfarakav",
        "utbazar",
        "ostanha_tarefe",
        "ads_tehrannews",
        "zomorodtb",
        "akharinkhabarads2",
        "mojezetabligh",
        "ads_fouri2",
        "khabar_marketing",
        "adskafiha",
        "aalijnab_tb",
        "tarfand_tc",
        "artizhengroup",
        "adsartizhen",
        "ertebat_tablighat",
        "tabligh_5",
        "ad_midanesti",
        "tch_ads",
        "sorkh_ads",
        "t_adst",
        "dashaghnewsadch",
        "kermanshahads",
        "utadd",
        "lnsta_ads",
        "tab_com",
    ),
}


def _build_curated_seeds() -> tuple[str, ...]:
    """Flatten and normalize ``SEED_CATEGORIES`` preserving category order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for usernames in SEED_CATEGORIES.values():
        for raw in usernames:
            norm = normalize_username(raw, allow_s_prefix=True)
            if norm and norm not in seen:
                seen.add(norm)
                ordered.append(norm)
    return tuple(ordered)


def _build_category_lookup() -> dict[str, str]:
    """Map normalized seed usernames back to their primary category."""
    lookup: dict[str, str] = {}
    for category, usernames in SEED_CATEGORIES.items():
        for raw in usernames:
            norm = normalize_username(raw, allow_s_prefix=True)
            if norm and norm not in lookup:
                lookup[norm] = category
    return lookup


CURATED_PERSIAN_SEEDS: tuple[str, ...] = _build_curated_seeds()
_CATEGORY_BY_USERNAME: dict[str, str] = _build_category_lookup()


async def _check_single_seed(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    username: str,
) -> dict[str, Any] | None:
    """Fetch ``t.me/s/<username>`` and return metadata dict if live & Persian."""
    url = f"https://t.me/s/{username}"
    async with semaphore:
        try:
            response = await client.get(url)
        except httpx.HTTPError:
            return None

    final_url = str(response.url)
    if response.status_code != 200 or "/s/" not in response.url.path:
        return None

    parsed = parse_channel_page(username, response.text, final_url=final_url)
    if not parsed.is_valid:
        return None

    lang = detect_persian(
        title=parsed.title,
        about=parsed.about,
        sample_texts=parsed.sample_texts,
    )
    if not lang.is_persian:
        return None

    return {
        "username": parsed.username,
        "title": parsed.title,
        "subscribers_text": parsed.subscribers_text,
        "about": parsed.about,
        "is_verified": parsed.is_verified,
        "discovered_count": len(parsed.discovered_usernames),
        "category": _CATEGORY_BY_USERNAME.get(parsed.username, "Other"),
    }


async def verify_seeds_live(
    candidates: Sequence[str],
    concurrency: int = 6,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Verify candidate Telegram channels live via ``t.me/s/`` web preview.

    Returns a list of dicts for active channels with ``/s/`` previews that pass
    ``detect_persian``, preserving the input candidate order.
    """
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in candidates:
        norm = normalize_username(raw, allow_s_prefix=True)
        if norm and norm not in seen:
            seen.add(norm)
            normalized.append(norm)

    if not normalized:
        return []

    semaphore = asyncio.Semaphore(max(1, concurrency))
    headers = {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept-Language": "fa,en-US;q=0.9,en;q=0.8",
    }
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=15.0,
        headers=headers,
        transport=transport,
    ) as client:
        tasks = [
            _check_single_seed(client, semaphore, username)
            for username in normalized
        ]
        results = await asyncio.gather(*tasks)

    return [item for item in results if item is not None]


def format_seeds_file(verified: Sequence[dict[str, Any]]) -> str:
    """Format verified seed channels into a categorized ``seeds.txt`` document."""
    lines = [
        "# Verified live Persian Telegram seed channels (one username per line).",
        "# Blank lines and comments starting with # are ignored.",
        f"# Total verified seeds: {len(verified)}",
        "",
    ]

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in verified:
        category = str(item.get("category") or "Other")
        grouped.setdefault(category, []).append(item)

    for category, items in grouped.items():
        lines.append(f"# {category}")
        for item in items:
            lines.append(str(item["username"]))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify curated Persian Telegram seeds live and write seeds.txt."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("seeds.txt"),
        help="Destination path for verified seeds (default: seeds.txt)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=6,
        help="Maximum concurrent HTTP verification requests (default: 6)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint to verify ``CURATED_PERSIAN_SEEDS`` and update ``seeds.txt``."""
    args = _build_cli_parser().parse_args(argv)
    print(f"Verifying {len(CURATED_PERSIAN_SEEDS)} candidate Persian channels...")
    verified = asyncio.run(
        verify_seeds_live(CURATED_PERSIAN_SEEDS, concurrency=args.concurrency)
    )
    content = format_seeds_file(verified)
    args.output.write_text(content, encoding="utf-8")
    print(
        f"Verified {len(verified)}/{len(CURATED_PERSIAN_SEEDS)} live Persian channels -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
