from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any, Optional

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import finalize_offer, parse_price, parse_weight
from .base import block_heavy_resources, detect_bot_block

A101_URLS = [
    ("10 TL ve Üzeri", "https://www.a101.com.tr/kapida/10tl-ve-uzeri-alisverislerinizde-indirimli-urunler"),
    ("Haftanın Yıldızları", "https://www.a101.com.tr/kapida/haftanin-yildizlari"),
]

A101_COND_RE = re.compile(r"(10 TL ve Üzeri|1 Alana 1 Bedava|2\.si %50|Aldın Aldın|Haftanın Yıldızları)", re.I)


def run_a101(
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
        return MarketRunResult("A101", "a101.com.tr", "ERROR", note=str(exc))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(locale="tr-TR", viewport={"width": 1280, "height": 900})
            page = context.new_page()
            block_heavy_resources(page)
            page.set_default_timeout(15000)

            for camp_label, url in A101_URLS:
                resp = page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(1200)
                if resp and resp.status in (403, 429):
                    blocked_note = f"HTTP {resp.status} WAF/engel ({url})"
                    break
                if detect_bot_block(page.content()):
                    blocked_note = f"Bot/WAF engeli ({url})"
                    break

                page.mouse.wheel(0, 1200)
                page.wait_for_timeout(700)

                cards = page.locator("article, [class*='product-card'], a[href*='/kapida/']").all()
                for c in cards[:50]:
                    txt = c.inner_text()
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    if len(lines) < 2:
                        continue
                    prices = [parse_price(ln) for ln in lines if "₺" in ln or "TL" in ln]
                    prices = [pr for pr in prices if pr is not None]
                    if not prices:
                        continue
                    curr_p = min(prices)
                    old_p = max(prices) if len(prices) >= 2 and max(prices) > curr_p else None
                    cond_parts = [m.group(1) for ln in lines if (m := A101_COND_RE.search(ln))]
                    if camp_label == "10 TL ve Üzeri" and "10 TL ve Üzeri" not in cond_parts:
                        cond_parts.append("10 TL ve Üzeri")
                    title_candidates = [
                        ln for ln in lines
                        if "₺" not in ln and "TL" not in ln and not ln.startswith("%")
                        and not A101_COND_RE.search(ln) and len(ln) > 5
                    ]
                    if not title_candidates:
                        continue
                    title = title_candidates[0]
                    raw_count += 1
                    brand = title.split()[0]
                    keep, reason = snack_filter.evaluate(title, brand, require_snack_keyword=True)
                    if not keep:
                        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                        continue
                    gram_val, unit_kind = parse_weight(title)
                    offer = finalize_offer(
                        market="A101",
                        source="a101.com.tr",
                        product_name=title,
                        brand=brand,
                        checkout_price=curr_p,
                        regular_price=old_p,
                        gram_or_ml=gram_val,
                        unit_kind=unit_kind,
                        condition_text=" · ".join(dict.fromkeys(cond_parts)),
                        date_text="",
                        url=url,
                        today=ref_today,
                    )
                    dk = (offer.normalized_key, offer.condition_type.value)
                    if dk not in seen_keys:
                        seen_keys.add(dk)
                        offers.append(offer)

            browser.close()

        status = "BLOCKED" if (blocked_note and not offers) else ("PARTIAL" if blocked_note else "OK")
        return MarketRunResult(
            market="A101",
            source="a101.com.tr",
            status=status,
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=blocked_note or "A101 Kapıda kampanya taraması tamamlandı",
        )
    except Exception as exc:
        return MarketRunResult(
            market="A101",
            source="a101.com.tr",
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )
