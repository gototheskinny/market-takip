from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup

from ..filters import SnackFilter
from ..models import Offer
from ..normalizer import ascii_fold, finalize_offer, parse_price, parse_weight
from .base import BlockedError, PoliteHttpClient

WHOLESALE_PACK_RE = re.compile(
    r"(?:(?:\b|\d)x\s*(\d+)(?!\s*(?:g|gr|kg|ml|lt|l)\b)|(\d+)\s*['’]?(?:lü|lu|li|lı|adet|kutu|paket|pkt|koli|stand|tepsi))\b"
)
WHOLESALE_SLUG_RE = re.compile(r"-(\d+)-(?:lu|li|adet|paket|koli)(?:-|,|$)")
# Joined or spaced weight-before-multiplier patterns (e.g. "35GX48", "125 G x 6", "50g x 24").
WEIGHT_MULT_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:gr|g|kg|ml|lt|l)\s*[x×*]\s*(\d+)\b"
)
WEIGHT_MULT_SLUG_RE = re.compile(
    r"-\d+(?:-\d+)?-(?:gr|g|kg|ml|lt|l)-x-(\d+)(?:-|,|$)"
)
# Reseller multi-pack pages (e.g. "160 gr 3 Adet", "160 Gr 4 Lü", "160 Gr X 4 Adet",
# "180 gr 10'lu", "4 Adet ... 400 G", "3'Lü Ruffles ... 150 Gr", "125 G x 6")
# frequently carry a 1-unit seller price on an N-pack listing.
# Factory packs written as "N x W g" or "Brand N'lü TOTAL_W g" are kept.
RESELLER_SUFFIX_PACK_RE = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:kg|gr|g|ml|lt|l)\b\s*[-–/(,\sx×\*]+\s*(\d+)\s*['’]?(?:lu|li|adet|paket|pkt)\b"
)
RESELLER_LEADING_PACK_RE = re.compile(
    r"^\s*(\d+)\s*(?:['’]?\s*(?:lu|li)|adet|paket|pkt)\b"
)
RESELLER_SUFFIX_SLUG_RE = re.compile(
    r"-\d+-(?:kg|gr|g|ml|lt|l)-(?:x-)?(\d+)-(?:lu|li|adet|paket|pkt|pk)(?:-|,|$)"
)
# Combo / gift bundles joining two products with spaced "+" (e.g. "Raffaello T15 + Rocher T3 - 150 gr"),
# where the parsed weight often covers only one item. Single-product "&" names are preserved.
COMBO_BUNDLE_RE = re.compile(r"[a-z0-9]\s+\+\s+[a-z0-9]")

ALLOWED_AKAKCE_CATS: frozenset[str] = frozenset(
    {
        "cips",
        "cikolata",
        "gofret",
        "kek",
        "sekerleme",
        "biskuvi",
        "kraker",
        "dondurma",
        "kuruyemis",
        "findik-fistik-ezmesi",
        "kakaolu-findik-kremasi",
        "cikolata-kremasi",
        "kruvasan",
        "lokum",
        "helva",
        "patlamis-misir",
        "atistirmalik",
        "jelibon",
        "marshmallow",
        "bar-cikolata",
        "pasta-kek",
        "tatli",
        "draje",
        "seker",
        "kahvaltilik-gevrek",
        "antep-fistigi",
        "cikolata-ve-gofret",
        "seker-ve-sakiz",
        "hazir-tatli",
        "biskuvi-kek-gofret",
    }
)

AKAKCE_NON_FOOD_KEYWORDS: tuple[str, ...] = (
    "salep",
    "kapsul",
    "filtre kahve",
    "bisiklet",
    "koltuk",
    "deodorant",
    "yapay cicek",
    "salincak",
    "gazete",
    "zurna",
    "uyku tulumu",
    "kumanda",
    "batarya",
    "supurge",
    "led",
    "lamba",
    "fener",
)

MIN_AKAKCE_TL_PER_KG = 140.0
MAX_AKAKCE_TL_PER_KG = 3500.0


def _is_wholesale_box(title_fold: str, query_fold: str, href: str = "") -> bool:
    if "wafer master" in query_fold:
        return False
    for m in WHOLESALE_PACK_RE.finditer(title_fold):
        n_str = m.group(1) or m.group(2)
        if n_str and int(n_str) >= 12:
            return True
    for m in WEIGHT_MULT_RE.finditer(title_fold):
        if int(m.group(1)) >= 12:
            return True
    if href:
        path = urlparse(href).path.lower()
        for m in WHOLESALE_SLUG_RE.finditer(path):
            if int(m.group(1)) >= 12:
                return True
        for m in WEIGHT_MULT_SLUG_RE.finditer(path):
            if int(m.group(1)) >= 12:
                return True
    return False


def _is_reseller_multipack(title_fold: str, href: str = "") -> bool:
    """Detect Akakçe reseller multi-pack pages where N>=2 follows weight, multiplies weight, or leads the title."""
    for m in RESELLER_SUFFIX_PACK_RE.finditer(title_fold):
        if int(m.group(1)) >= 2:
            return True
    for m in WEIGHT_MULT_RE.finditer(title_fold):
        if int(m.group(1)) >= 2:
            return True
    m_lead = RESELLER_LEADING_PACK_RE.match(title_fold)
    if m_lead and int(m_lead.group(1)) >= 2:
        return True
    if href:
        path = urlparse(href).path.lower()
        for m in RESELLER_SUFFIX_SLUG_RE.finditer(path):
            if int(m.group(1)) >= 2:
                return True
        for m in WEIGHT_MULT_SLUG_RE.finditer(path):
            if int(m.group(1)) >= 2:
                return True
    return False


def _is_combo_bundle(title_fold: str) -> bool:
    """Detect multi-product combo/gift bundles combining distinct items with spaced '+'."""
    return bool(COMBO_BUNDLE_RE.search(title_fold))


def _is_allowed_akakce_url(href: str) -> bool:
    if not href:
        return True
    path = urlparse(href).path.lstrip("/")
    if not path or path.startswith("arama"):
        return True
    cat = path.split("/", 1)[0].lower()
    return cat in ALLOWED_AKAKCE_CATS


def _has_akakce_non_food_marker(title_fold: str) -> bool:
    for kw in AKAKCE_NON_FOOD_KEYWORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", title_fold):
            return True
    return False


def is_valid_akakce_offer(offer: Offer, snack_filter: SnackFilter) -> bool:
    """Validate an Akakçe benchmark offer (used during scraping and DB refiltering)."""
    if not _is_allowed_akakce_url(offer.url):
        return False
    t_fold = ascii_fold(offer.product_name)
    if _has_akakce_non_food_marker(t_fold):
        return False
    if _is_wholesale_box(t_fold, "", offer.url):
        return False
    if _is_reseller_multipack(t_fold, offer.url):
        return False
    if _is_combo_bundle(t_fold):
        return False
    if offer.gram_or_ml is None or offer.tl_per_kg_or_l is None:
        return False
    if not (MIN_AKAKCE_TL_PER_KG <= offer.tl_per_kg_or_l <= MAX_AKAKCE_TL_PER_KG):
        return False
    keep, _ = snack_filter.evaluate(offer.product_name, offer.brand, require_snack_keyword=True)
    return keep


def search_akakce_for_queries(
    queries: list[str],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    max_per_query: int = 4,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Query akakce.com search results as a general Turkish internet price benchmark."""
    ref_today = today or datetime.now().date()
    offers: list[Offer] = []
    checked: list[tuple[str, int]] = []
    seen_queries: set[str] = set()
    seen_keys: set[str] = set()

    for raw_q in queries:
        q = raw_q.strip()
        if not q or q in seen_queries:
            continue
        seen_queries.add(q)
        search_url = f"https://www.akakce.com/arama/?q={quote_plus(q)}"
        try:
            html = http_client.get_text(search_url)
        except BlockedError:
            break
        except Exception:
            continue

        soup = BeautifulSoup(html, "html.parser")
        q_fold = ascii_fold(q)
        q_anchor = next((t for t in re.findall(r"[a-z0-9]+", q_fold) if len(t) >= 3), "")

        q_offers: list[Offer] = []
        for li in soup.select("ul.pl_v9 li, #APL li, li[data-pr]"):
            if len(q_offers) >= max_per_query:
                break
            h3 = li.select_one("h3")
            pt = li.select_one("span.pt_v9, span.pt_v8")
            if not h3 or not pt:
                continue
            title = h3.get_text(" ", strip=True)
            t_fold = ascii_fold(title)
            if q_anchor and q_anchor not in t_fold:
                continue

            a = li.select_one("a[href]")
            href = (a.get("href") or "").strip() if a else ""
            if not _is_allowed_akakce_url(href):
                continue
            if _has_akakce_non_food_marker(t_fold):
                continue
            if _is_wholesale_box(t_fold, q_fold, href):
                continue
            if _is_reseller_multipack(t_fold, href):
                continue
            if _is_combo_bundle(t_fold):
                continue

            raw_price = pt.get_text(" ", strip=True)
            clean_p = re.sub(r"\s*([.,])\s*", r"\1", raw_price)
            curr_p = parse_price(clean_p)
            if not curr_p:
                continue

            brand = title.split()[0] if title else ""
            keep, _ = snack_filter.evaluate(title, brand, require_snack_keyword=True)
            if not keep:
                continue

            gram_val, unit_kind = parse_weight(title)
            if gram_val is None:
                continue

            full_url = f"https://www.akakce.com{href}" if href.startswith("/") else (href or search_url)
            offer = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name=title,
                brand=brand,
                checkout_price=curr_p,
                regular_price=None,
                gram_or_ml=gram_val,
                unit_kind=unit_kind,
                condition_text="",
                date_text="",
                url=full_url,
                today=ref_today,
                is_snack_baseline=True,
            )
            if offer.tl_per_kg_or_l is None or not (MIN_AKAKCE_TL_PER_KG <= offer.tl_per_kg_or_l <= MAX_AKAKCE_TL_PER_KG):
                continue
            if offer.normalized_key not in seen_keys:
                seen_keys.add(offer.normalized_key)
                q_offers.append(offer)

        offers.extend(q_offers)
        checked.append((q, len(q_offers)))

    return offers, checked
