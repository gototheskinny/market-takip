from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

from ..filters import SnackFilter
from ..models import ConditionType, MarketRunResult, Offer, OfferStatus
from ..normalizer import ascii_fold, finalize_offer, parse_price, parse_weight
from .base import BlockedError, PoliteHttpClient

DEFAULT_SNAPSHOT_MAX_AGE_HOURS = 30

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
    two_word_brands = {
        ("kahve", "dunyasi"),
        ("tarim", "kredi"),
        ("master", "potato"),
        ("cizmeci", "time"),
    }
    if (tokens[0] in ("by", "la", "el", "de") and len(tokens) >= 3) or (
        len(tokens) >= 3 and (tokens[0], tokens[1]) in two_word_brands
    ):
        limit = 3
    else:
        limit = 2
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


def serialize_offer_snapshot(o: Offer) -> dict[str, Any]:
    return {
        "market": o.market,
        "source": o.source,
        "product_name": o.product_name,
        "brand": o.brand,
        "gram_or_ml": o.gram_or_ml,
        "unit_kind": o.unit_kind,
        "regular_price": o.regular_price,
        "checkout_price": o.checkout_price,
        "effective_unit_price": o.effective_unit_price,
        "tl_per_kg_or_l": o.tl_per_kg_or_l,
        "discount_pct_own": o.discount_pct_own,
        "condition_type": o.condition_type.value,
        "condition_text": o.condition_text,
        "min_qty": o.min_qty,
        "status": o.status.value,
        "valid_from": o.valid_from.isoformat() if o.valid_from else None,
        "valid_to": o.valid_to.isoformat() if o.valid_to else None,
        "url": o.url,
        "poster_url": o.poster_url,
        "normalized_key": o.normalized_key,
        "is_snack_baseline": o.is_snack_baseline,
        "extreme_only": o.extreme_only,
    }


def deserialize_offer_snapshot(d: dict[str, Any], ref_today: Optional[date] = None) -> Optional[Offer]:
    if not isinstance(d, dict):
        return None
    name = str(d.get("product_name") or "").strip()
    checkout_raw = d.get("checkout_price")
    if not name or checkout_raw is None:
        return None
    try:
        checkout_price = float(checkout_raw)
    except (TypeError, ValueError):
        return None

    today_val = ref_today or datetime.now().date()
    vf: Optional[date] = None
    vt: Optional[date] = None
    try:
        if d.get("valid_from"):
            vf = date.fromisoformat(str(d["valid_from"]))
        if d.get("valid_to"):
            vt = date.fromisoformat(str(d["valid_to"]))
    except ValueError:
        vf, vt = None, None
    if vt is not None and vt < today_val:
        return None

    try:
        cond_type = ConditionType(str(d.get("condition_type") or ConditionType.CASH_SINGLE.value))
    except ValueError:
        cond_type = ConditionType.CASH_SINGLE
    try:
        status = OfferStatus(str(d.get("status") or OfferStatus.ACTIVE.value))
    except ValueError:
        status = OfferStatus.ACTIVE

    if vt is not None and vt == today_val and status == OfferStatus.ACTIVE:
        status = OfferStatus.ENDING_TODAY
    elif vf is not None and vf > today_val:
        status = OfferStatus.UPCOMING

    eff_raw = d.get("effective_unit_price")
    eff_price = float(eff_raw) if eff_raw is not None else checkout_price
    gram_raw = d.get("gram_or_ml")
    reg_raw = d.get("regular_price")
    tl_kg_raw = d.get("tl_per_kg_or_l")
    disc_raw = d.get("discount_pct_own")

    return Offer(
        market=str(d.get("market") or "Yunus Online"),
        source=str(d.get("source") or "yunusonline.com"),
        product_name=name,
        brand=str(d.get("brand") or ""),
        gram_or_ml=float(gram_raw) if gram_raw is not None else None,
        unit_kind=str(d.get("unit_kind") or "g"),
        regular_price=float(reg_raw) if reg_raw is not None else None,
        checkout_price=checkout_price,
        effective_unit_price=eff_price,
        tl_per_kg_or_l=float(tl_kg_raw) if tl_kg_raw is not None else None,
        discount_pct_own=float(disc_raw) if disc_raw is not None else None,
        condition_type=cond_type,
        condition_text=str(d.get("condition_text") or ""),
        min_qty=int(d.get("min_qty") or 1),
        status=status,
        valid_from=vf,
        valid_to=vt,
        url=str(d.get("url") or ""),
        poster_url=str(d.get("poster_url") or ""),
        normalized_key=str(d.get("normalized_key") or ""),
        is_snack_baseline=bool(d.get("is_snack_baseline", False)),
        extreme_only=bool(d.get("extreme_only", False)),
    )


def save_yunus_snapshot(
    path: Path,
    run_result: MarketRunResult,
    extra_offers: Optional[list[Offer]] = None,
    verified_queries: Optional[list[tuple[str, int]]] = None,
) -> dict[str, Any]:
    dedup: dict[tuple[str, str, str, str], Offer] = {}
    for o in list(run_result.offers) + list(extra_offers or []):
        k = (o.market, o.normalized_key, o.status.value, o.condition_type.value)
        prev = dedup.get(k)
        if prev is None or o.effective_unit_price < prev.effective_unit_price:
            dedup[k] = o

    payload = {
        "version": 1,
        "market": "Yunus Online",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "raw_count": int(run_result.raw_count),
        "note": run_result.note,
        "verified_queries": [[str(q), int(cnt)] for q, cnt in (verified_queries or [])],
        "offers": [serialize_offer_snapshot(o) for o in dedup.values()],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def load_yunus_snapshot(
    path: Path,
    max_age_hours: int = DEFAULT_SNAPSHOT_MAX_AGE_HOURS,
    today: Optional[date] = None,
) -> Optional[tuple[MarketRunResult, list[tuple[str, int]]]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    gen_raw = str(data.get("generated_at_utc") or "").strip()
    if not gen_raw:
        return None
    try:
        gen_dt = datetime.fromisoformat(gen_raw.replace("Z", "+00:00"))
        if gen_dt.tzinfo is None:
            gen_dt = gen_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

    age_hours = (datetime.now(timezone.utc) - gen_dt).total_seconds() / 3600.0
    if age_hours < -2.0 or age_hours > max_age_hours:
        return None

    ref_today = today or datetime.now().date()
    offers: list[Offer] = []
    for raw_item in data.get("offers") or []:
        o = deserialize_offer_snapshot(raw_item, ref_today=ref_today)
        if o is not None:
            offers.append(o)
    if not offers:
        return None

    verified_queries: list[tuple[str, int]] = []
    for x in data.get("verified_queries") or []:
        if isinstance(x, (list, tuple)) and len(x) == 2:
            verified_queries.append((str(x[0]), int(x[1])))

    orig_note = str(data.get("note") or "").strip()
    note = f"TR cihaz snapshot ({age_hours:.1f}s önce)" + (f" — {orig_note}" if orig_note else "")
    res = MarketRunResult(
        market="Yunus Online",
        source="yunusonline.com (TR snapshot)",
        status="OK",
        offers=offers,
        raw_count=max(len(offers), int(data.get("raw_count") or 0)),
        kept_count=len(offers),
        duration_sec=0.0,
        note=note,
    )
    return res, verified_queries
