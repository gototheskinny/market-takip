from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any, Optional

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import finalize_offer, parse_price, parse_weight
from .base import block_heavy_resources, detect_bot_block

SOK_URLS = [
    "https://www.sokmarket.com.tr/atistirmaliklar-c-20376?isDiscounted=true",
    "https://www.sokmarket.com.tr/atistirmaliklar-c-20376",
]

SOK_COND_RE = re.compile(
    r"(1 Alana 1 Bedava|2 Öde 1['’]?i İade|50 TL Üzeri|Kasa Arkası|Haftanın Fırsatları|Win)",
    re.I,
)


def run_sok(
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
        return MarketRunResult("ŞOK", "sokmarket.com.tr", "ERROR", note=str(exc))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(locale="tr-TR", viewport={"width": 1280, "height": 900})
            page = context.new_page()
            block_heavy_resources(page)
            page.set_default_timeout(15000)

            for url in SOK_URLS:
                resp = page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                if resp and resp.status in (403, 429):
                    blocked_note = f"HTTP {resp.status} ({url})"
                    break
                if detect_bot_block(page.content()):
                    blocked_note = f"Bot engeli ({url})"
                    break

                for _ in range(2):
                    page.mouse.wheel(0, 1400)
                    page.wait_for_timeout(800)

                cards = page.locator("a[href*='-p-']").all()
                for c in cards[:60]:
                    txt = c.inner_text()
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    if len(lines) < 2:
                        continue
                    cond_parts = [m.group(1) for ln in lines if (m := SOK_COND_RE.search(ln))]
                    prices = [parse_price(ln) for ln in lines if "TL" in ln or "₺" in ln]
                    prices = [pr for pr in prices if pr is not None]
                    if not prices:
                        continue
                    curr_p = min(prices)
                    old_p = max(prices) if len(prices) >= 2 and max(prices) > curr_p else None
                    is_baseline = (not old_p and not cond_parts)
                    title_candidates = [
                        ln for ln in lines
                        if "TL" not in ln and "₺" not in ln and not ln.startswith("%")
                        and not SOK_COND_RE.search(ln) and len(ln) > 5
                    ]
                    if not title_candidates:
                        continue
                    title = title_candidates[0]
                    raw_count += 1
                    brand = title.split()[0]
                    keep, reason = snack_filter.evaluate(title, brand, require_snack_keyword=False)
                    if not keep:
                        filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                        continue
                    gram_val, unit_kind = parse_weight(title)
                    href = c.get_attribute("href") or ""
                    full_url = f"https://www.sokmarket.com.tr{href}" if href.startswith("/") else (href or url)
                    offer = finalize_offer(
                        market="ŞOK",
                        source="sokmarket.com.tr",
                        product_name=title,
                        brand=brand,
                        checkout_price=curr_p,
                        regular_price=old_p,
                        gram_or_ml=gram_val,
                        unit_kind=unit_kind,
                        condition_text=" · ".join(dict.fromkeys(cond_parts)),
                        date_text="",
                        url=full_url,
                        today=ref_today,
                        is_snack_baseline=is_baseline,
                    )
                    dk = (offer.normalized_key, offer.condition_type.value)
                    if dk not in seen_keys:
                        seen_keys.add(dk)
                        offers.append(offer)

            browser.close()

        status = "BLOCKED" if (blocked_note and not offers) else ("PARTIAL" if blocked_note else "OK")
        return MarketRunResult(
            market="ŞOK",
            source="sokmarket.com.tr",
            status=status,
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=blocked_note or "Cepte ŞOK indirim taraması tamamlandı",
        )
    except Exception as exc:
        return MarketRunResult(
            market="ŞOK",
            source="sokmarket.com.tr",
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )
