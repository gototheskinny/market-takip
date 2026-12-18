from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any, Optional

from bs4 import BeautifulSoup

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer, OfferStatus
from ..normalizer import finalize_offer, parse_price, parse_turkish_date_range, parse_weight
from .base import BlockedError, PoliteHttpClient

PANDA_BRANDS = [
    ("BİM", "bim"),
    ("A101", "a-101"),
    ("ŞOK", "sok"),
    ("Tarım Kredi Koop", "tarim-kredi-kooperatif"),
    ("Migros", "migros"),
    ("Getir / GetirBüyük", "getir"),
    ("Yunus Online", "yunus-market"),
]

VISION_ALWAYS_MARKETS = {
    "Tarım Kredi Koop",
    "A101",
    "ŞOK",
    "Getir / GetirBüyük",
    "Yunus Online",
}

# Skip non-food / pet / electronics / extra brochure slugs immediately
SKIP_SLUGS = (
    "pati-",
    "teknoloji",
    "ev-yasam",
    "kozmetik",
    "giyim",
    "oto-",
    "bahce",
    "kisisel-bakim",
    "elektronik",
    "aldin-aldin-ekstra",
    "ekstra-brosuru",
    "internete-ozel",
    "bebek",
    "anne-bebek",
    "temizlik",
    "kirtasiye",
    "mobilya",
    "beyaz-esya",
    "ceyiz",
    "mutfak",
    "spor",
)


def _date_text_from_slug(slug: str) -> str:
    # Check two-month slugs BEFORE same-month slugs so '...-2026-05-ocak-2027' doesn't match '26-05 ocak 2027'
    m2 = re.search(r"(\d{1,2})-([a-z]+)-(\d{4})-(\d{1,2})-([a-z]+)-(\d{4})", slug)
    if m2:
        return f"{m2.group(1)} {m2.group(2)} {m2.group(3)} - {m2.group(4)} {m2.group(5)} {m2.group(6)}"
    m = re.search(r"(?<!\d)(\d{1,2})-(\d{1,2})-([a-z]+)-(\d{4})", slug)
    if m:
        return f"{m.group(1)}-{m.group(2)} {m.group(3)} {m.group(4)}"
    return ""


def _brochure_priority(href: str) -> int:
    low = href.lower()
    if any(tok in low for tok in ("facebook-paylasimi", "instagram-postu", "sosyal-medya", "story", "reel")):
        return 2
    if any(
        tok in low
        for tok in (
            "aldin-aldin",
            "haftanin-yildizlari",
            "haftanin-firsatlari",
            "aktuel",
            "katalog",
            "brosur",
            "indirimli-urunler",
            "indirim-brosuru",
            "firsat",
        )
    ):
        return 0
    return 1


def _extract_brochure_posters(bhtml: str, brand_slug: str, max_pages: int = 16) -> list[str]:
    urls = list(
        dict.fromkeys(
            re.findall(
                rf"https://d32aaotujjatu1\.cloudfront\.net/brochures/{re.escape(brand_slug)}/[^\"'\s<>\\]+-order\d+\.webp",
                bhtml,
            )
        )
    )
    if not urls:
        return []
    groups: dict[str, list[str]] = {}
    for u in urls:
        pref = re.sub(r"-order\d+\.webp$", "", u)
        groups.setdefault(pref, []).append(u)
    first_group = next(iter(groups.values()))
    first_group.sort(key=lambda u: int(m.group(1)) if (m := re.search(r"-order(\d+)\.webp$", u)) else 0)
    return first_group[:max_pages]


def _guess_brand_from_title(name: str) -> str:
    tokens = name.strip().split()
    return tokens[0] if tokens else ""


def run_indirimcipanda(
    cfg: dict[str, Any],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    only_slugs: Optional[set[str]] = None,
    cached_brochures: Optional[dict[str, dict[str, Any]]] = None,
) -> list[MarketRunResult]:
    """
    Collects upcoming & active brochure highlight items (HTML text) AND
    full-page poster URLs (for Gemini Vision) from indirimcipanda.com.
    """
    ref_today = today or datetime.now().date()
    results: list[MarketRunResult] = []
    bro_cache = cached_brochures or {}

    brands_to_scan = [b for b in PANDA_BRANDS if only_slugs is None or b[1] in only_slugs]
    for market_name, slug in brands_to_scan:
        t0 = time.monotonic()
        offers: list[Offer] = []
        pending_posters: list[dict[str, Any]] = []
        scanned_brochures: list[dict[str, Any]] = []
        seen_poster_urls: set[str] = set()
        filtered_counts: dict[str, int] = {}
        raw_count = 0
        cached_hits = 0
        list_url = f"https://indirimcipanda.com/brosurler/{slug}"

        try:
            html = http_client.get_text(list_url)
            soup = BeautifulSoup(html, "html.parser")
            prefix = f"/brosur/{slug}-"
            bro_links: list[str] = []
            for a in soup.select("a[href^='/brosur/']"):
                href = a.get("href", "").split("?")[0]
                if not href.startswith(prefix):
                    continue
                if any(sk in href for sk in SKIP_SLUGS):
                    continue
                if href not in bro_links:
                    bro_links.append(href)

            bro_links.sort(key=_brochure_priority)

            # Inspect up to 6 newest active/upcoming brochures per brand
            inspected = 0
            for href in bro_links:
                if inspected >= 6:
                    break
                date_str = _date_text_from_slug(href)
                vf, vt, status = parse_turkish_date_range(date_str, today=ref_today)
                if vt is not None and vt < ref_today:
                    continue

                bro_url = f"https://indirimcipanda.com{href}"
                cached_entry = bro_cache.get(bro_url)
                if cached_entry is not None:
                    inspected += 1
                    cached_hits += 1
                    c_date = cached_entry.get("date_text") or date_str
                    c_vf = cached_entry.get("valid_from") or vf
                    c_vt = cached_entry.get("valid_to") or vt
                    c_status = status
                    if c_vf or c_vt:
                        _, _, c_status = parse_turkish_date_range(c_date, today=ref_today)
                    if c_status == OfferStatus.UPCOMING or market_name in VISION_ALWAYS_MARKETS:
                        for purl in cached_entry.get("poster_urls", []):
                            if purl in seen_poster_urls:
                                continue
                            seen_poster_urls.add(purl)
                            pending_posters.append(
                                {
                                    "market": market_name,
                                    "source": "indirimcipanda.com (Vision)",
                                    "poster_url": purl,
                                    "date_text": c_date,
                                    "valid_from": c_vf,
                                    "valid_to": c_vt,
                                    "url": bro_url,
                                }
                            )
                    continue

                bhtml = http_client.get_text(bro_url)
                bsoup = BeautifulSoup(bhtml, "html.parser")
                inspected += 1

                # Refine date text from page H1/title if slug lacked it
                h1 = bsoup.select_one("h1")
                if h1 and not date_str:
                    date_str = h1.get_text(" ", strip=True)
                    vf, vt, status = parse_turkish_date_range(date_str, today=ref_today)

                # 1. Extract HTML text highlight products (no OCR needed!)
                for card in bsoup.select("a[class*='productCard_link']"):
                    name_el = card.select_one("strong[class*='productCard_name']")
                    price_el = card.select_one("span[class*='productCard_price']")
                    if not name_el or not price_el:
                        continue
                    pname = name_el.get_text(" ", strip=True)
                    del_el = price_el.select_one("del")
                    old_p = parse_price(del_el.get_text(strip=True)) if del_el else None
                    if del_el:
                        del_el.decompose()
                    curr_p = parse_price(price_el.get_text(" ", strip=True))
                    if not curr_p:
                        continue
                    raw_count += 1
                    brand = _guess_brand_from_title(pname)
                    keep, reason = snack_filter.evaluate(pname, brand, require_snack_keyword=True)
                    if not keep:
                        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                        continue
                    gram_val, unit_kind = parse_weight(pname)
                    offers.append(
                        finalize_offer(
                            market=market_name,
                            source="indirimcipanda.com",
                            product_name=pname,
                            brand=brand,
                            checkout_price=curr_p,
                            regular_price=old_p,
                            gram_or_ml=gram_val,
                            unit_kind=unit_kind,
                            condition_text="",
                            date_text=date_str,
                            url=bro_url,
                            today=ref_today,
                        )
                    )

                # 2. Collect full-page brochure poster URLs for Gemini Vision (prioritize UPCOMING & Tarım Kredi / ŞOK / A101)
                poster_urls: list[str] = []
                if status == OfferStatus.UPCOMING or market_name in VISION_ALWAYS_MARKETS:
                    poster_urls = _extract_brochure_posters(bhtml, slug, max_pages=16)
                    for purl in poster_urls:
                        if purl in seen_poster_urls:
                            continue
                        seen_poster_urls.add(purl)
                        pending_posters.append(
                            {
                                "market": market_name,
                                "source": "indirimcipanda.com (Vision)",
                                "poster_url": purl,
                                "date_text": date_str,
                                "valid_from": vf,
                                "valid_to": vt,
                                "url": bro_url,
                            }
                        )

                scanned_brochures.append(
                    {
                        "brochure_url": bro_url,
                        "market": market_name,
                        "date_text": date_str,
                        "valid_from": vf,
                        "valid_to": vt,
                        "poster_urls": poster_urls,
                    }
                )

            cache_note = f" ({cached_hits} önbellekten)" if cached_hits > 0 else ""
            results.append(
                MarketRunResult(
                    market=market_name,
                    source="indirimcipanda.com",
                    status="OK",
                    offers=offers,
                    pending_posters=pending_posters,
                    scanned_brochures=scanned_brochures,
                    raw_count=raw_count,
                    kept_count=len(offers),
                    filtered_counts=filtered_counts,
                    duration_sec=time.monotonic() - t0,
                    note=f"{inspected} broşür tarandı{cache_note}, {len(pending_posters)} afiş görseli tespit edildi",
                )
            )
        except BlockedError as exc:
            results.append(
                MarketRunResult(
                    market=market_name,
                    source="indirimcipanda.com",
                    status="BLOCKED",
                    offers=offers,
                    pending_posters=pending_posters,
                    raw_count=raw_count,
                    kept_count=len(offers),
                    filtered_counts=filtered_counts,
                    duration_sec=time.monotonic() - t0,
                    note=str(exc),
                )
            )
        except Exception as exc:
            results.append(
                MarketRunResult(
                    market=market_name,
                    source="indirimcipanda.com",
                    status="ERROR",
                    offers=offers,
                    pending_posters=pending_posters,
                    raw_count=raw_count,
                    kept_count=len(offers),
                    filtered_counts=filtered_counts,
                    duration_sec=time.monotonic() - t0,
                    note=f"{type(exc).__name__}: {exc}",
                )
            )

    return results
