from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any, Optional

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import finalize_offer, parse_price, parse_weight
from .base import block_heavy_resources, detect_bot_block

MIGROS_URLS = [
    ("Money İndirimleri (Atıştırmalık)", "https://www.migros.com.tr/atistirmalik-c-113fb?indirim=MCC&sirala=indirim-yuzdesine-gore"),
    ("Çoklu İndirimler (Atıştırmalık)", "https://www.migros.com.tr/atistirmalik-c-113fb?indirim=CROSS_DISCOUNT&sirala=indirim-yuzdesine-gore"),
    ("Tüm İndirimler (Atıştırmalık)", "https://www.migros.com.tr/tum-indirimli-urunler-dt-0?kategoriler=70651&sirala=cok-satanlar"),
]

COND_PATTERN = re.compile(
    r"(Money ile|2 Öde 1['’]?i Money İade|\d+\s*AL\s*\d+\s*ÖDE|2\.si\s*%\s*\d+|\d+\s*TL\s*Sepette)",
    re.I,
)


def _parse_migros_card_text(lines: list[str]) -> tuple[str, Optional[float], Optional[float], str]:
    title = ""
    prices: list[float] = []
    cond_parts: list[str] = []

    for ln in lines:
        if any(skip in ln for skip in ("TL/Kg", "TL/Adet", "Çok Satan", "Kategorisinde", "Migros Uygulamasında")):
            continue
        m_cond = COND_PATTERN.search(ln)
        if m_cond:
            cond_parts.append(m_cond.group(1))
        if "TL" in ln and "Sepette" not in ln and "TL/Kg" not in ln:
            p = parse_price(ln)
            if p:
                prices.append(p)
        elif "Sepette" in ln:
            p = parse_price(ln.split("Sepette")[-1])
            if p:
                prices.append(p)
        elif not title and len(ln) > 6 and not ln.startswith("%") and "TL" not in ln:
            title = ln

    if not title or not prices:
        return "", None, None, ""
    curr_p = min(prices)
    old_p = max(prices) if len(prices) >= 2 and max(prices) > curr_p else None
    cond_txt = " · ".join(dict.fromkeys(cond_parts))
    return title, curr_p, old_p, cond_txt


def run_migros(
    cfg: dict[str, Any],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
) -> MarketRunResult:
    t0 = time.monotonic()
    ref_today = today or datetime.now().date()
    offers: list[Offer] = []
    filtered_counts: dict[str, int] = {}
    raw_count = 0
    seen_keys: set[tuple[str, str]] = set()
    blocked_note = ""

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        return MarketRunResult("Migros", "migros.com.tr", "ERROR", note=str(exc))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(locale="tr-TR", viewport={"width": 1280, "height": 900})
            page = context.new_page()
            block_heavy_resources(page)
            page.set_default_timeout(15000)

            for _label, url in MIGROS_URLS:
                resp = page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                if resp and resp.status in (403, 429):
                    blocked_note = f"HTTP {resp.status} ({url})"
                    break
                html = page.content()
                if detect_bot_block(html):
                    blocked_note = f"Cloudflare/bot engeli ({url})"
                    break

                # Scroll once to load first ~30 cards politely
                page.mouse.wheel(0, 1400)
                page.wait_for_timeout(900)

                cards = page.locator("fe-product-card").all()
                for c in cards[:45]:
                    txt = c.inner_text()
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    title, curr_p, old_p, cond_txt = _parse_migros_card_text(lines)
                    if not title or not curr_p:
                        continue
                    raw_count += 1
                    brand = title.split()[0] if title else ""
                    keep, reason = snack_filter.evaluate(title, brand, require_snack_keyword=False)
                    if not keep:
                        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                        continue
                    gram_val, unit_kind = parse_weight(title)
                    href = ""
                    try:
                        a = c.locator("a[href]").first
                        if a.count() > 0:
                            href = a.get_attribute("href") or ""
                    except Exception:
                        pass
                    full_url = f"https://www.migros.com.tr{href}" if href.startswith("/") else (href or url)
                    offer = finalize_offer(
                        market="Migros",
                        source="migros.com.tr",
                        product_name=title,
                        brand=brand,
                        checkout_price=curr_p,
                        regular_price=old_p,
                        gram_or_ml=gram_val,
                        unit_kind=unit_kind,
                        condition_text=cond_txt,
                        date_text="",
                        url=full_url,
                        today=ref_today,
                    )
                    dk = (offer.normalized_key, offer.condition_type.value)
                    if dk not in seen_keys:
                        seen_keys.add(dk)
                        offers.append(offer)

            browser.close()

        status = "BLOCKED" if (blocked_note and not offers) else ("PARTIAL" if blocked_note else "OK")
        return MarketRunResult(
            market="Migros",
            source="migros.com.tr",
            status=status,
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=blocked_note or f"{len(MIGROS_URLS)} indirim görünümü tarandı",
        )
    except Exception as exc:
        return MarketRunResult(
            market="Migros",
            source="migros.com.tr",
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )
