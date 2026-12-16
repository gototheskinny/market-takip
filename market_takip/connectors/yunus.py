from __future__ import annotations

import os
import re
import time
from datetime import date, datetime
from typing import Any, Optional

from bs4 import BeautifulSoup

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import ascii_fold, finalize_offer, parse_price, parse_weight
from .base import BlockedError, PoliteHttpClient

YUNUS_CATEGORIES = [
    ("Çikolata", "https://www.yunusonline.com/cikolata-t-324"),
    ("Gofret", "https://www.yunusonline.com/gofret-t-328"),
    ("Cips", "https://www.yunusonline.com/cips-t-314"),
    ("Kek", "https://www.yunusonline.com/kek-t-316"),
    ("Kuruyemiş", "https://www.yunusonline.com/kuruyemis-t-318"),
    ("Şekerleme", "https://www.yunusonline.com/sekerleme-t-377"),
    ("Krem Çikolata", "https://www.yunusonline.com/krem-cikolata-ezmeler-t-183"),
    ("Dondurma", "https://www.yunusonline.com/dondurmalar-t-275"),
]

YUNUS_CAMPAIGNS_URL = "https://www.yunusonline.com/campaigns"
YUNUS_SEARCH_URL = "https://www.yunusonline.com/search-query"

DISTINCTIVE_SINGLE_BRANDS = {
    "snickers",
    "twix",
    "nutymax",
    "toffifee",
    "raffaello",
    "nutella",
    "tadelle",
    "mars",
    "bounty",
    "canga",
    "luppo",
    "bonte",
    "cipso",
    "patos",
    "patito",
    "cerezos",
    "cerezza",
}

QUERY_STOP_WORDS = {
    "cikolata",
    "gofret",
    "cips",
    "kek",
    "bar",
    "patates",
    "misir",
    "klasik",
    "sade",
    "sutlu",
    "bitter",
    "mega",
    "boy",
    "paket",
    "cesitleri",
    "yumusak",
    "seker",
    "aromali",
    "kapli",
    "dolgulu",
    "kabuklu",
    "mini",
    "extra",
    "ekstra",
    "promosyon",
}


def _condition_from_campaign_slug(slug: str) -> str:
    s = ascii_fold(slug)
    m_al_ode = re.search(r"(\d+)-al-(\d+)-ode", s)
    if m_al_ode:
        return f"{m_al_ode.group(1)} Al {m_al_ode.group(2)} Öde"
    if "1-alana-1-bedava" in s:
        return "1 Alana 1 Bedava"
    m_2nd = re.search(r"(?:2-si|ikincisi)-(?:yuzde-)?(\d+)", s)
    if m_2nd:
        return f"2.si %{m_2nd.group(1)}"
    m_pct = re.search(r"yuzde-(\d+)", s)
    if m_pct:
        return f"%{m_pct.group(1)} İndirim"
    return ""


def build_yunus_query(brand: str, product_name: str) -> str:
    combined = ascii_fold(f"{brand} {product_name}")
    combined = re.sub(r"['’]", "", combined)
    combined = re.sub(
        r"\b\d+(?:[.,]\d+)?\s*(?:x\s*\d+(?:[.,]\d+)?\s*)?(?:kg|gr|g|ml|lt|l|li|lu)\b",
        " ",
        combined,
    )
    combined = re.sub(r"\b\d+\s*[x×\*]\s*\d+\b", " ", combined)
    tokens: list[str] = []
    for t in re.findall(r"[a-z0-9]+", combined):
        if t.isdigit() or len(t) <= 1 or t in QUERY_STOP_WORDS:
            continue
        if t not in tokens:
            tokens.append(t)
    if not tokens:
        return ""
    if tokens[0] in DISTINCTIVE_SINGLE_BRANDS:
        return tokens[0]
    limit = 3 if (tokens[0] in ("by", "la", "el", "de") and len(tokens) >= 3) else 2
    q = " ".join(tokens[:limit])
    return q if len(q) >= 3 else ""


def _parse_yunus_cards(
    html: str,
    snack_filter: SnackFilter,
    ref_today: date,
    seen_urls: set[str],
    filtered_counts: dict[str, int],
    *,
    base_url: str,
    condition_text: str = "",
    force_campaign: bool = False,
    source_label: str = "yunusonline.com",
) -> tuple[list[Offer], int]:
    soup = BeautifulSoup(html, "html.parser")
    offers: list[Offer] = []
    raw_count = 0
    for card in soup.select("div.item.product-cart-wrap"):
        img_a = card.select_one(".product-img a[href]")
        prod_href = img_a["href"] if img_a else ""
        prod_url = f"https://www.yunusonline.com{prod_href}" if prod_href.startswith("/") else prod_href
        if prod_url and prod_url in seen_urls:
            continue
        if prod_url:
            seen_urls.add(prod_url)

        title_el = card.select_one(".product-content-wrap a")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if not title:
            img_el = card.select_one("img[alt]")
            title = img_el.get("alt", "").strip() if img_el else ""
        if not title:
            continue

        brand_el = card.select_one(".product-badges span a, .product-badges span")
        brand = brand_el.get_text(" ", strip=True) if brand_el else ""

        price_el = card.select_one(".product-rate-cover span, .product-price span")
        old_el = card.select_one(".product-rate-cover del, .old-price")
        curr_p = parse_price(price_el.get_text(" ", strip=True)) if price_el else None
        old_p = parse_price(old_el.get_text(" ", strip=True)) if old_el else None
        if not curr_p:
            continue

        raw_count += 1
        keep, reason = snack_filter.evaluate(title, brand, require_snack_keyword=False)
        if not keep:
            filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
            continue

        gram_val, unit_kind = parse_weight(title)
        offers.append(
            finalize_offer(
                market="Yunus Online",
                source=source_label,
                product_name=title,
                brand=brand,
                checkout_price=curr_p,
                regular_price=old_p,
                gram_or_ml=gram_val,
                unit_kind=unit_kind,
                condition_text=condition_text,
                date_text="",
                url=prod_url or base_url,
                today=ref_today,
                is_snack_baseline=(False if force_campaign else (old_p is None)),
            )
        )
    return offers, raw_count


def run_yunus(
    cfg: dict[str, Any],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    today: Optional[date] = None,
) -> MarketRunResult:
    t0 = time.monotonic()
    ref_today = today or datetime.now().date()
    offers: list[Offer] = []
    filtered_counts: dict[str, int] = {}
    raw_count = 0
    seen_urls: set[str] = set()
    camp_pages_read = 0
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    def _fetch(url: str) -> str:
        if in_ci:
            return http_client.get_text(url, timeout=6.0, max_retries=0)
        return http_client.get_text(url)

    try:
        for _cat_name, base_url in YUNUS_CATEGORIES:
            html = _fetch(base_url)
            cat_offers, cat_raw = _parse_yunus_cards(
                html,
                snack_filter,
                ref_today,
                seen_urls,
                filtered_counts,
                base_url=base_url,
            )
            offers.extend(cat_offers)
            raw_count += cat_raw

        # Campaign discovery (/campaigns -> -c-XXXX)
        try:
            camp_html = _fetch(YUNUS_CAMPAIGNS_URL)
            camp_soup = BeautifulSoup(camp_html, "html.parser")
            camp_hrefs: list[str] = []
            for a in camp_soup.select("a[href]"):
                href = (a.get("href") or "").split("?")[0]
                if re.search(r"-c-\d+$", href) and href not in camp_hrefs:
                    camp_hrefs.append(href)

            for href in camp_hrefs:
                slug_text = re.sub(r"-c-\d+$", "", href.strip("/")).replace("-", " ")
                keep, _ = snack_filter.evaluate(slug_text, "", require_snack_keyword=True)
                if not keep:
                    continue
                full_camp_url = f"https://www.yunusonline.com{href}" if href.startswith("/") else href
                try:
                    c_html = _fetch(full_camp_url)
                except BlockedError:
                    raise
                except Exception:
                    continue
                camp_pages_read += 1
                cond_txt = _condition_from_campaign_slug(href)
                seen_campaign_urls: set[str] = set()
                c_offers, c_raw = _parse_yunus_cards(
                    c_html,
                    snack_filter,
                    ref_today,
                    seen_campaign_urls,
                    filtered_counts,
                    base_url=full_camp_url,
                    condition_text=cond_txt,
                    force_campaign=True,
                    source_label="yunusonline.com (kampanya)",
                )
                offers.extend(c_offers)
                raw_count += c_raw
        except BlockedError:
            raise
        except Exception:
            pass

        return MarketRunResult(
            market="Yunus Online",
            source="yunusonline.com",
            status="OK",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{len(YUNUS_CATEGORIES)} kategori + {camp_pages_read} kampanya tarandı (baz + indirim karşılaştırma)",
        )
    except BlockedError as exc:
        return MarketRunResult(
            market="Yunus Online",
            source="yunusonline.com",
            status="BLOCKED",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=str(exc),
        )
    except Exception as exc:
        return MarketRunResult(
            market="Yunus Online",
            source="yunusonline.com",
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )


def search_yunus_for_queries(
    queries: list[str],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    today: Optional[date] = None,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Run targeted POST /search-query lookups on Yunus Online for unmatched standout deals."""
    ref_today = today or datetime.now().date()
    found_offers: list[Offer] = []
    checked: list[tuple[str, int]] = []
    seen_queries: set[str] = set()
    seen_urls: set[str] = set()
    filtered_counts: dict[str, int] = {}
    consecutive_failures = 0

    for raw_q in queries:
        q = raw_q.strip()
        if not q or q in seen_queries:
            continue
        seen_queries.add(q)
        try:
            html = http_client.post_form(YUNUS_SEARCH_URL, data={"query": q})
            consecutive_failures = 0
        except BlockedError:
            break
        except Exception:
            consecutive_failures += 1
            if consecutive_failures >= 2:
                break
            continue
        q_offers, _ = _parse_yunus_cards(
            html,
            snack_filter,
            ref_today,
            seen_urls,
            filtered_counts,
            base_url=YUNUS_SEARCH_URL,
            source_label="yunusonline.com (arama)",
        )
        found_offers.extend(q_offers)
        checked.append((q, len(q_offers)))

    return found_offers, checked
