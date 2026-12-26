from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import ascii_fold, finalize_offer, parse_price, parse_weight
from .base import BlockedError, PoliteHttpClient
from .yunus import deserialize_offer_snapshot, serialize_offer_snapshot

MIGROS_SANAL_BASE = "https://www.migros.com.tr"
MIGROS_HEMEN_BASE = "https://www.migros.com.tr/hemen"
MIGROS_SANAL_CATEGORIES_URL = "https://www.migros.com.tr/rest/categories"
MIGROS_SANAL_DONDURMA_PRETTY = "dondurma-c-41b"
MIGROS_HEMEN_DONDURMA_PRETTY = "dondurma-c-11280"

MIGROS_SANAL_SEARCH_URL = "https://www.migros.com.tr/rest/search/screens/products"
MIGROS_HEMEN_SEARCH_URL = "https://www.migros.com.tr/rest/hemen/search/screens/products"

DEFAULT_MIGROS_SNAPSHOT_MAX_AGE_HOURS = 36.0

# (label, url_template, max_pages, require_snack_keyword, is_mcc)
MIGROS_SANAL_FEEDS: list[tuple[str, str, int, bool, bool]] = [
    (
        "Money İndirimleri (Atıştırmalık)",
        "https://www.migros.com.tr/rest/search/screens/atistirmalik-c-113fb?indirim=MCC&sirala=indirim-yuzdesine-gore&sayfa={page}",
        5,
        False,
        True,
    ),
    (
        "Çoklu İndirimler (Atıştırmalık)",
        "https://www.migros.com.tr/rest/search/screens/atistirmalik-c-113fb?indirim=CROSS_DISCOUNT&sirala=indirim-yuzdesine-gore&sayfa={page}",
        2,
        False,
        False,
    ),
    (
        "Tüm İndirimler (Atıştırmalık)",
        "https://www.migros.com.tr/rest/search/screens/tum-indirimli-urunler-dt-0?kategoriler=70651&sirala=cok-satanlar&sayfa={page}",
        3,
        True,
        False,
    ),
    (
        "Dondurma (Sanal Market)",
        f"https://www.migros.com.tr/rest/search/screens/{MIGROS_SANAL_DONDURMA_PRETTY}?sirala=indirim-yuzdesine-gore&sayfa={{page}}",
        2,
        False,
        False,
    ),
]

MIGROS_HEMEN_FEEDS: list[tuple[str, str, int, bool, bool]] = [
    (
        "Money İndirimleri (Atıştırmalık)",
        "https://www.migros.com.tr/rest/hemen/search/screens/atistirmalik-c-1125b?indirim=MCC&sirala=indirim-yuzdesine-gore&sayfa={page}",
        4,
        False,
        True,
    ),
    (
        "Çoklu İndirimler (Atıştırmalık)",
        "https://www.migros.com.tr/rest/hemen/search/screens/atistirmalik-c-1125b?indirim=CROSS_DISCOUNT&sirala=indirim-yuzdesine-gore&sayfa={page}",
        2,
        False,
        False,
    ),
    (
        "Dondurma (Migros Hemen)",
        f"https://www.migros.com.tr/rest/hemen/search/screens/{MIGROS_HEMEN_DONDURMA_PRETTY}?sirala=indirim-yuzdesine-gore&sayfa={{page}}",
        2,
        False,
        False,
    ),
]

_BASKET_SEPETTE_PRICE_RE = re.compile(
    r"^(\d+(?:[.,]\d+)?\s*tl\s*(?:ve\s*uzeri\s*)?sepette)\s*(\d+(?:[.,]\d+)?)\s*tl$",
    re.IGNORECASE,
)


def _kurus_to_tl(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return round(val / 100.0, 2)


def _extract_category_text(item: dict[str, Any]) -> str:
    names: list[str] = []
    cat = item.get("category")
    if isinstance(cat, dict):
        cn = str(cat.get("name") or "").strip()
        if cn:
            names.append(cn)
    elif isinstance(cat, str) and cat.strip():
        names.append(cat.strip())

    asc = item.get("categoryAscendants")
    if isinstance(asc, list):
        for node in asc:
            if isinstance(node, dict):
                an = str(node.get("name") or "").strip()
                if an and an not in names:
                    names.append(an)
    return " · ".join(names)


def _extract_promo_and_prices(
    item: dict[str, Any],
    *,
    is_mcc: bool = False,
) -> tuple[Optional[float], Optional[float], str]:
    """
    Convert Migros kuruş prices + crmDiscountTags + badges into
    (checkout_price, regular_price, condition_text).
    """
    regular_price = _kurus_to_tl(item.get("regularPrice"))
    shown_price = _kurus_to_tl(item.get("shownPrice"))
    checkout_price = shown_price or regular_price
    if checkout_price is None:
        return None, None, ""

    if regular_price is not None and regular_price <= checkout_price:
        regular_price = None

    cond_parts: list[str] = []
    seen_conds: set[str] = set()

    def _add_cond(txt: str) -> None:
        cleaned = txt.strip()
        if not cleaned:
            return
        k = ascii_fold(cleaned)
        if k not in seen_conds:
            seen_conds.add(k)
            cond_parts.append(cleaned)

    # 1. CRM discount tags (e.g., "3 Al 2 Öde", "50 TL SEPETTE 69,9 TL", "Sepette 1 adet hediye")
    crm_tags = item.get("crmDiscountTags")
    if isinstance(crm_tags, list):
        for tag_obj in crm_tags:
            tag = (
                str(tag_obj.get("tag") or "").strip()
                if isinstance(tag_obj, dict)
                else str(tag_obj or "").strip()
            )
            if not tag:
                continue
            folded = ascii_fold(tag)
            m_basket = _BASKET_SEPETTE_PRICE_RE.match(folded)
            if m_basket:
                promo_p = parse_price(m_basket.group(2))
                if promo_p is not None and promo_p < checkout_price:
                    prev_reg = regular_price or checkout_price
                    regular_price = max(prev_reg, checkout_price)
                    checkout_price = promo_p
                # Preserve threshold text without the trailing price so parse_condition classifies BASKET_THRESHOLD
                thresh_label = re.sub(r"\s*\d+(?:[.,]\d+)?\s*tl\s*$", "", tag, flags=re.IGNORECASE).strip()
                _add_cond(thresh_label or "Sepette")
                continue
            if "sepette" in folded and "hediye" in folded and ("1 adet" in folded or "1 urun" in folded):
                _add_cond(f"2 Al 1 Öde ({tag})")
                continue
            _add_cond(tag)

    # 2. Badges (CROSS_PROMOTED -> "2 Al 1 Öde", "3 Al 2 Öde", "2.si %50", etc.)
    badges = item.get("badges")
    if isinstance(badges, list):
        for badge in badges:
            if not isinstance(badge, dict):
                continue
            b_name = str(badge.get("name") or "").strip().upper()
            b_val = str(badge.get("value") or "").strip()
            if not b_val:
                continue
            b_folded = ascii_fold(b_val)
            if b_name == "PRICE_PROMOTED" or b_name == "MIGROSKOP":
                continue
            if b_name == "CROSS_PROMOTED":
                if b_folded == "birlikte al":
                    continue
                _add_cond(b_val)
                continue
            if "money" in b_folded or "2.si" in b_folded or re.search(r"\d+\s*al\s*\d+\s*ode", b_folded):
                _add_cond(b_val)

    # 3. Loyalty / Money Club Card discount indicator when no stronger promo condition is present
    if not cond_parts and regular_price is not None and regular_price > checkout_price:
        if item.get("loyaltyPromotionId") or is_mcc:
            _add_cond("Money ile")

    condition_text = " · ".join(cond_parts)
    return checkout_price, regular_price, condition_text


def _parse_migros_product(
    item: dict[str, Any],
    *,
    market: str,
    source: str,
    url_base: str,
    fallback_url: str,
    snack_filter: SnackFilter,
    ref_today: date,
    filtered_counts: dict[str, int],
    require_snack_keyword: bool = False,
    is_mcc: bool = False,
) -> tuple[Optional[Offer], bool]:
    """Parse one `storeProductInfos` JSON entry. Returns (offer_or_none, counted_as_raw)."""
    if not isinstance(item, dict):
        return None, False
    status = str(item.get("status") or "").strip().upper()
    if status and status != "IN_SALE":
        return None, False

    title = str(item.get("name") or "").strip()
    if not title:
        return None, False

    checkout_price, regular_price, cond_txt = _extract_promo_and_prices(item, is_mcc=is_mcc)
    if checkout_price is None or checkout_price <= 0:
        return None, False

    brand_obj = item.get("brand")
    if isinstance(brand_obj, dict):
        brand = str(brand_obj.get("name") or "").strip()
    elif isinstance(brand_obj, str):
        brand = brand_obj.strip()
    else:
        brand = ""
    if not brand:
        brand = title.split()[0] if title else ""

    category_text = _extract_category_text(item)
    keep, reason = snack_filter.evaluate(
        title,
        brand,
        category_text,
        require_snack_keyword=require_snack_keyword,
    )
    if not keep:
        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
        return None, True

    pretty = str(item.get("prettyName") or "").lstrip("/")
    full_url = f"{url_base.rstrip('/')}/{pretty}" if pretty else fallback_url
    gram_val, unit_kind = parse_weight(title)

    disc_rate = item.get("discountRate") or 0
    try:
        has_disc_rate = float(disc_rate) > 0
    except (TypeError, ValueError):
        has_disc_rate = False
    has_promo = bool((regular_price is not None and regular_price > checkout_price) or cond_txt or has_disc_rate)

    offer = finalize_offer(
        market=market,
        source=source,
        product_name=title,
        brand=brand,
        checkout_price=checkout_price,
        regular_price=regular_price,
        gram_or_ml=gram_val,
        unit_kind=unit_kind,
        condition_text=cond_txt,
        date_text="",
        url=full_url,
        today=ref_today,
        is_snack_baseline=(not has_promo),
        extreme_only=(reason == "ok_extreme_only"),
    )
    return offer, True


def _fetch_migros_json(
    http_client: PoliteHttpClient,
    url: str,
    *,
    in_ci: bool = False,
) -> dict[str, Any]:
    if in_ci:
        try:
            text = http_client.get_text(url, timeout=8.0, max_retries=0)
        except TypeError:
            text = http_client.get_text(url)
    else:
        text = http_client.get_text(url)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"Beklenmeyen JSON yanıtı: {url}")
    if data.get("successful") is False:
        raise RuntimeError(f"Migros REST başarısız yanıt: {url}")
    return data


def _extract_search_page(data: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    d = data.get("data")
    if not isinstance(d, dict):
        return [], 0, 0
    si = d.get("searchInfo")
    if not isinstance(si, dict):
        return [], 0, 0
    items = si.get("storeProductInfos")
    if not isinstance(items, list):
        items = []
    try:
        page_count = int(si.get("pageCount") or 0)
    except (TypeError, ValueError):
        page_count = 0
    try:
        hit_count = int(si.get("hitCount") or 0)
    except (TypeError, ValueError):
        hit_count = 0
    return items, page_count, hit_count


def _run_migros_store(
    *,
    cfg: dict[str, Any],
    snack_filter: SnackFilter,
    market: str,
    source: str,
    url_base: str,
    feeds: list[tuple[str, str, int, bool, bool]],
    today: Optional[date] = None,
    http_client: Optional[PoliteHttpClient] = None,
) -> MarketRunResult:
    t0 = time.monotonic()
    ref_today = today or datetime.now().date()
    offers_by_key: dict[tuple[str, str], Offer] = {}
    filtered_counts: dict[str, int] = {}
    raw_count = 0
    pages_fetched = 0
    blocked_note = ""
    error_notes: list[str] = []
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    owns_client = http_client is None
    client = http_client if http_client is not None else PoliteHttpClient(cfg)

    try:
        for _label, url_tpl, max_pages, req_snack, is_mcc in feeds:
            if blocked_note:
                break
            for page_num in range(1, max_pages + 1):
                url = url_tpl.format(page=page_num)
                try:
                    payload = _fetch_migros_json(client, url, in_ci=in_ci)
                except BlockedError as exc:
                    blocked_note = str(exc)
                    break
                except Exception as exc:
                    error_notes.append(f"{type(exc).__name__}: {exc}")
                    break

                pages_fetched += 1
                items, page_count, _hit_count = _extract_search_page(payload)
                if not items:
                    break

                for item in items:
                    offer, is_raw = _parse_migros_product(
                        item,
                        market=market,
                        source=source,
                        url_base=url_base,
                        fallback_url=url,
                        snack_filter=snack_filter,
                        ref_today=ref_today,
                        filtered_counts=filtered_counts,
                        require_snack_keyword=req_snack,
                        is_mcc=is_mcc,
                    )
                    if is_raw:
                        raw_count += 1
                    if offer is None:
                        continue
                    dk = (offer.normalized_key, offer.condition_type.value)
                    prev = offers_by_key.get(dk)
                    if prev is None or offer.effective_unit_price < prev.effective_unit_price:
                        offers_by_key[dk] = offer

                if page_count > 0 and page_num >= page_count:
                    break

        offers = list(offers_by_key.values())
        if blocked_note and not offers:
            status = "BLOCKED"
            note = blocked_note
        elif blocked_note:
            status = "PARTIAL"
            note = f"{blocked_note} ({pages_fetched} sayfa, {len(offers)} ürün)"
        elif error_notes and not offers:
            status = "ERROR"
            note = error_notes[0]
        else:
            status = "OK"
            note = f"{len(feeds)} REST görünümü ({pages_fetched} sayfa) tarandı"
            if error_notes:
                note += f" (uyarı: {len(error_notes)} sayfa hatası)"

        return MarketRunResult(
            market=market,
            source=source,
            status=status,
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=note,
        )
    except Exception as exc:
        offers = list(offers_by_key.values())
        return MarketRunResult(
            market=market,
            source=source,
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )
    finally:
        if owns_client:
            client.close()


def run_migros(
    cfg: dict[str, Any],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    http_client: Optional[PoliteHttpClient] = None,
) -> MarketRunResult:
    """Scan Migros Sanal Market snack & ice cream deals via official public REST JSON API."""
    return _run_migros_store(
        cfg=cfg,
        snack_filter=snack_filter,
        market="Migros",
        source="migros.com.tr",
        url_base=MIGROS_SANAL_BASE,
        feeds=MIGROS_SANAL_FEEDS,
        today=today,
        http_client=http_client,
    )


def run_migros_hemen(
    cfg: dict[str, Any],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    http_client: Optional[PoliteHttpClient] = None,
) -> MarketRunResult:
    """Scan Migros Hemen snack & ice cream deals via official public REST JSON API."""
    return _run_migros_store(
        cfg=cfg,
        snack_filter=snack_filter,
        market="Migros Hemen",
        source="migros.com.tr/hemen",
        url_base=MIGROS_HEMEN_BASE,
        feeds=MIGROS_HEMEN_FEEDS,
        today=today,
        http_client=http_client,
    )


def search_migros_for_queries(
    queries: list[str],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    include_hemen: bool = True,
    include_sanal: bool = True,
    max_items_per_query: int = 12,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Run targeted REST product searches across Migros Sanal Market and Migros Hemen."""
    ref_today = today or datetime.now().date()
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    targets: list[dict[str, Any]] = []
    if include_sanal:
        targets.append(
            {
                "market": "Migros",
                "source": "migros.com.tr (arama)",
                "url_base": MIGROS_SANAL_BASE,
                "search_url": MIGROS_SANAL_SEARCH_URL,
                "active": True,
                "failures": 0,
            }
        )
    if include_hemen:
        targets.append(
            {
                "market": "Migros Hemen",
                "source": "migros.com.tr/hemen (arama)",
                "url_base": MIGROS_HEMEN_BASE,
                "search_url": MIGROS_HEMEN_SEARCH_URL,
                "active": True,
                "failures": 0,
            }
        )

    if not targets:
        return [], []

    dedup: dict[tuple[str, str, str], Offer] = {}
    checked: list[tuple[str, int]] = []
    seen_queries: set[str] = set()
    filtered_counts: dict[str, int] = {}

    for raw_q in queries:
        q = raw_q.strip()
        if not q or q in seen_queries:
            continue
        if not any(t["active"] for t in targets):
            break
        seen_queries.add(q)

        q_found = 0
        q_any_ok = False
        encoded_q = quote(q, safe="")

        for target in targets:
            if not target["active"]:
                continue
            search_url = f"{target['search_url']}?q={encoded_q}"
            try:
                payload = _fetch_migros_json(http_client, search_url, in_ci=in_ci)
                target["failures"] = 0
                q_any_ok = True
            except BlockedError:
                target["active"] = False
                continue
            except Exception:
                target["failures"] += 1
                if target["failures"] >= 2:
                    target["active"] = False
                continue

            items, _page_count, _hit_count = _extract_search_page(payload)
            for item in items[:max_items_per_query]:
                offer, _ = _parse_migros_product(
                    item,
                    market=target["market"],
                    source=target["source"],
                    url_base=target["url_base"],
                    fallback_url=search_url,
                    snack_filter=snack_filter,
                    ref_today=ref_today,
                    filtered_counts=filtered_counts,
                    require_snack_keyword=False,
                    is_mcc=False,
                )
                if offer is None:
                    continue
                q_found += 1
                dk = (offer.market, offer.normalized_key, offer.condition_type.value)
                prev = dedup.get(dk)
                if prev is None or offer.effective_unit_price < prev.effective_unit_price:
                    dedup[dk] = offer

        if q_any_ok:
            checked.append((q, q_found))

    return list(dedup.values()), checked


def _dedup_snapshot_offers(offers: list[Offer]) -> list[Offer]:
    dedup: dict[tuple[str, str, str, str], Offer] = {}
    for o in offers:
        k = (o.market, o.normalized_key, o.status.value, o.condition_type.value)
        prev = dedup.get(k)
        if prev is None or o.effective_unit_price < prev.effective_unit_price:
            dedup[k] = o
    return list(dedup.values())


def _serialize_market_section(res: Optional[MarketRunResult]) -> Optional[dict[str, Any]]:
    if res is None:
        return None
    deduped = _dedup_snapshot_offers(list(res.offers))
    return {
        "market": res.market,
        "source": res.source,
        "status": res.status,
        "raw_count": int(res.raw_count),
        "note": res.note,
        "offers": [serialize_offer_snapshot(o) for o in deduped],
    }


def save_migros_snapshot(
    path: Path,
    sanal_res: Optional[MarketRunResult],
    hemen_res: Optional[MarketRunResult],
    extra_offers: Optional[list[Offer]] = None,
    verified_queries: Optional[list[tuple[str, int]]] = None,
) -> dict[str, Any]:
    """Save Migros Sanal Market + Migros Hemen + verified search offers to a TR snapshot JSON."""
    dedup_extra = _dedup_snapshot_offers(list(extra_offers or []))
    payload: dict[str, Any] = {
        "version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sanal": _serialize_market_section(sanal_res),
        "hemen": _serialize_market_section(hemen_res),
        "extra_offers": [serialize_offer_snapshot(o) for o in dedup_extra],
        "verified_queries": [[str(q), int(cnt)] for q, cnt in (verified_queries or [])],
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def load_migros_snapshot(
    path: Path,
    max_age_hours: float = DEFAULT_MIGROS_SNAPSHOT_MAX_AGE_HOURS,
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Load a fresh Migros + Migros Hemen TR snapshot JSON. Returns None if missing, corrupt, stale, or empty."""
    path = Path(path)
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
    if age_hours < -2.0 or age_hours > float(max_age_hours):
        return None

    ref_today = today or datetime.now().date()

    def _deserialize_section(
        sec: Any,
        default_market: str,
        snapshot_source: str,
    ) -> Optional[MarketRunResult]:
        if not isinstance(sec, dict):
            return None
        offers: list[Offer] = []
        for raw_item in sec.get("offers") or []:
            o = deserialize_offer_snapshot(raw_item, ref_today=ref_today)
            if o is not None:
                offers.append(o)
        if not offers:
            return None
        orig_note = str(sec.get("note") or "").strip()
        note = f"TR cihaz snapshot ({age_hours:.1f}s önce)" + (f" — {orig_note}" if orig_note else "")
        return MarketRunResult(
            market=str(sec.get("market") or default_market),
            source=snapshot_source,
            status="OK",
            offers=offers,
            raw_count=max(len(offers), int(sec.get("raw_count") or 0)),
            kept_count=len(offers),
            duration_sec=0.0,
            note=note,
        )

    sanal_res = _deserialize_section(data.get("sanal"), "Migros", "migros.com.tr (TR snapshot)")
    hemen_res = _deserialize_section(data.get("hemen"), "Migros Hemen", "migros.com.tr/hemen (TR snapshot)")

    extra_offers: list[Offer] = []
    for raw_item in data.get("extra_offers") or []:
        o = deserialize_offer_snapshot(raw_item, ref_today=ref_today)
        if o is not None:
            extra_offers.append(o)

    verified_queries: list[tuple[str, int]] = []
    for x in data.get("verified_queries") or []:
        if isinstance(x, (list, tuple)) and len(x) == 2:
            verified_queries.append((str(x[0]), int(x[1])))

    if sanal_res is None and hemen_res is None and not extra_offers:
        return None

    return {
        "generated_at_utc": gen_raw,
        "age_hours": age_hours,
        "sanal": sanal_res,
        "hemen": hemen_res,
        "extra_offers": extra_offers,
        "verified_queries": verified_queries,
    }
