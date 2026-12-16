from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any, Optional

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import finalize_offer, parse_price, parse_weight
from .base import BlockedError, PoliteHttpClient, block_heavy_resources, detect_bot_block

CHAIN_CANONICAL = {
    "bim": "BİM",
    "bım": "BİM",
    "a101": "A101",
    "sok": "ŞOK",
    "şok": "ŞOK",
    "migros": "Migros",
    "tarim kredi": "Tarım Kredi Koop",
    "tarım kredi": "Tarım Kredi Koop",
    "koop": "Tarım Kredi Koop",
}


def _canon_market(name: str) -> str:
    low = name.strip().lower().replace("_", " ").replace("-", " ")
    for k, v in CHAIN_CANONICAL.items():
        if k in low:
            return v
    return name.strip() or "MarketFiyatı"


def run_marketfiyati(
    cfg: dict[str, Any],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
) -> MarketRunResult:
    """
    Uses standard headless Chromium (no stealth) to read Çankırı Merkez
    discounted snacks from marketfiyati.org.tr.
    """
    t0 = time.monotonic()
    ref_today = today or datetime.now().date()
    offers: list[Offer] = []
    filtered_counts: dict[str, int] = {}
    raw_count = 0
    captured_api_items: list[dict[str, Any]] = []
    api_errors = 0

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        return MarketRunResult("marketfiyati (Çankırı)", "marketfiyati.org.tr", "ERROR", note=str(exc))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(locale="tr-TR", viewport={"width": 1280, "height": 900})
            page = context.new_page()
            block_heavy_resources(page)
            page.set_default_timeout(15000)

            def on_response(resp: Any) -> None:
                nonlocal api_errors
                if "api.marketfiyati.org.tr" not in resp.url:
                    return
                if resp.status >= 400:
                    api_errors += 1
                    return
                if "application/json" in (resp.headers.get("content-type") or "").lower():
                    try:
                        payload = resp.json()
                        content = payload.get("content") if isinstance(payload, dict) else None
                        if isinstance(content, list):
                            captured_api_items.extend(content)
                    except Exception:
                        pass

            page.on("response", on_response)

            page.goto("https://marketfiyati.org.tr/kategori/atistirmalik-ve-tatli?offer_discount=true", wait_until="domcontentloaded")
            page.wait_for_timeout(1200)

            html_check = page.content()
            if detect_bot_block(html_check):
                browser.close()
                return MarketRunResult(
                    "marketfiyati (Çankırı)",
                    "marketfiyati.org.tr",
                    "BLOCKED",
                    duration_sec=time.monotonic() - t0,
                    note="Bot doğrulaması tespit edildi",
                )

            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(500)

            # 2. Also grab top Çankırı snack baseline prices for cross-market matching
            page.goto("https://marketfiyati.org.tr/kategori/atistirmalik-ve-tatli", wait_until="domcontentloaded")
            page.wait_for_timeout(1200)
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(500)

            # Prefer structured API payloads; fallback to DOM card parsing
            seen_keys: set[tuple[str, str]] = set()
            for item in captured_api_items:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                brand = str(item.get("brand") or "").strip()
                if not title:
                    continue
                depots = item.get("productDepotInfoList") or []
                for dep in depots:
                    if not isinstance(dep, dict):
                        continue
                    market_raw = str(dep.get("marketAdi") or "")
                    market = _canon_market(market_raw)
                    if "çankırı" in cfg.get("location", {}).get("city", "").lower() and market.lower() in ("carrefoursa", "carrefour", "hakmar"):
                        continue
                    curr_p = parse_price(dep.get("price"))
                    if not curr_p:
                        continue
                    old_p = parse_price(dep.get("oldPrice") or dep.get("regularPrice"))
                    raw_count += 1
                    keep, reason = snack_filter.evaluate(title, brand, require_snack_keyword=False)
                    if not keep:
                        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                        continue
                    gram_val, unit_kind = parse_weight(title)
                    cond_txt = "İndirimli" if (old_p and old_p > curr_p) else ""
                    item_id = str(item.get("id") or "")
                    url = f"https://marketfiyati.org.tr/detay/{item_id}" if item_id else "https://marketfiyati.org.tr/kategori/atistirmalik-ve-tatli?offer_discount=true"
                    offer = finalize_offer(
                        market=market,
                        source="marketfiyati.org.tr (Çankırı)",
                        product_name=title,
                        brand=brand,
                        checkout_price=curr_p,
                        regular_price=old_p,
                        gram_or_ml=gram_val,
                        unit_kind=unit_kind,
                        condition_text=cond_txt,
                        date_text="",
                        url=url,
                        today=ref_today,
                        is_snack_baseline=(old_p is None),
                    )
                    dk = (offer.market, offer.normalized_key)
                    if dk not in seen_keys:
                        seen_keys.add(dk)
                        offers.append(offer)

            # DOM fallback if API response capture got nothing
            if raw_count == 0:
                cards = page.locator("a[href*='/detay/']").all()
                for c in cards[:80]:
                    txt = c.inner_text()
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    if len(lines) < 2:
                        continue
                    title = lines[0]
                    prices = [parse_price(ln) for ln in lines if "₺" in ln or "tl" in ln.lower()]
                    prices = [pr for pr in prices if pr is not None]
                    if not prices:
                        continue
                    curr_p = min(prices)
                    old_p = max(prices) if len(prices) > 1 and max(prices) > curr_p else None
                    market = "MarketFiyatı"
                    for ln in lines:
                        cm = _canon_market(ln)
                        if cm != ln.strip():
                            market = cm
                            break
                    raw_count += 1
                    keep, reason = snack_filter.evaluate(title, "", require_snack_keyword=False)
                    if not keep:
                        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                        continue
                    href = c.get_attribute("href") or ""
                    url = f"https://marketfiyati.org.tr{href}" if href.startswith("/") else href
                    offer = finalize_offer(
                        market=market,
                        source="marketfiyati.org.tr (Çankırı)",
                        product_name=title,
                        brand=title.split()[0] if title else "",
                        checkout_price=curr_p,
                        regular_price=old_p,
                        condition_text="",
                        date_text="",
                        url=url,
                        today=ref_today,
                        is_snack_baseline=(old_p is None),
                    )
                    dk = (offer.market, offer.normalized_key)
                    if dk not in seen_keys:
                        seen_keys.add(dk)
                        offers.append(offer)

            browser.close()

        status = "PARTIAL" if (api_errors > 0 and len(offers) > 0) else ("ERROR" if len(offers) == 0 and api_errors > 0 else "OK")
        loc_note = "Çankırı zincir filtresi aktif (CarrefourSA/Hakmar hariç)"
        return MarketRunResult(
            market="marketfiyati (Çankırı)",
            source="marketfiyati.org.tr",
            status=status,
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{loc_note}; {len(offers)} ürün ({api_errors} API hatası)",
        )
    except Exception as exc:
        return MarketRunResult(
            market="marketfiyati (Çankırı)",
            source="marketfiyati.org.tr",
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )


def search_marketfiyati_for_queries(
    queries: list[str],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    cfg: dict[str, Any],
    today: Optional[date] = None,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Query api.marketfiyati.org.tr/api/v2/search directly for worth-listing deals."""
    ref_today = today or datetime.now().date()
    is_cankiri = "çankırı" in cfg.get("location", {}).get("city", "").lower()
    best_by_key: dict[tuple[str, str], Offer] = {}
    checked: list[tuple[str, int]] = []
    seen_queries: set[str] = set()
    url_search = "https://api.marketfiyati.org.tr/api/v2/search"
    headers = {"Origin": "https://marketfiyati.org.tr", "Referer": "https://marketfiyati.org.tr/"}

    for raw_q in queries:
        q = raw_q.strip()
        if not q or q in seen_queries:
            continue
        seen_queries.add(q)
        try:
            payload = http_client.post_json(
                url_search,
                {"keywords": q, "pages": 0, "size": 16},
                headers=headers,
            )
        except BlockedError:
            break
        except Exception:
            continue

        content = payload.get("content") if isinstance(payload, dict) else None
        q_keys: set[tuple[str, str]] = set()
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                brand = str(item.get("brand") or "").strip()
                if not title:
                    continue
                keep, reason = snack_filter.evaluate(title, brand, require_snack_keyword=False)
                if not keep:
                    continue
                gram_val, unit_kind = parse_weight(title)
                item_id = str(item.get("id") or "")
                detail_url = f"https://marketfiyati.org.tr/detay/{item_id}" if item_id else url_search
                for dep in item.get("productDepotInfoList") or []:
                    if not isinstance(dep, dict):
                        continue
                    market = _canon_market(str(dep.get("marketAdi") or ""))
                    if is_cankiri and market.lower() in ("carrefoursa", "carrefour", "hakmar"):
                        continue
                    curr_p = parse_price(dep.get("price"))
                    if not curr_p:
                        continue
                    old_p = parse_price(dep.get("oldPrice") or dep.get("regularPrice"))
                    offer = finalize_offer(
                        market=market,
                        source="marketfiyati.org.tr (arama)",
                        product_name=title,
                        brand=brand,
                        checkout_price=curr_p,
                        regular_price=old_p,
                        gram_or_ml=gram_val,
                        unit_kind=unit_kind,
                        condition_text="İndirimli" if (old_p and old_p > curr_p) else "",
                        date_text="",
                        url=detail_url,
                        today=ref_today,
                        is_snack_baseline=(old_p is None),
                        extreme_only=(reason == "ok_extreme_only"),
                    )
                    dk = (offer.market, offer.normalized_key)
                    prev = best_by_key.get(dk)
                    if prev is None or offer.effective_unit_price < prev.effective_unit_price:
                        best_by_key[dk] = offer
                    q_keys.add(dk)
        checked.append((q, len(q_keys)))

    return list(best_by_key.values()), checked
