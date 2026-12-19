from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Optional

from bs4 import BeautifulSoup

from ..filters import SnackFilter
from ..models import MarketRunResult, Offer
from ..normalizer import finalize_offer, parse_price, parse_turkish_date_range, parse_weight
from .base import BlockedError, PoliteHttpClient

BIM_AKTUEL_URL = "https://www.bim.com.tr/Categories/100/aktuel-urunler.aspx"


def _extract_prices_from_card(card: Any) -> tuple[Optional[float], Optional[float]]:
    price_area = card.select_one(".priceArea")
    if not price_area:
        return None, None

    def _read_quantify_price(container: Any) -> Optional[float]:
        q_el = container.select_one(".quantify")
        if not q_el:
            return None
        q_txt = q_el.get_text(strip=True).rstrip(",")
        if q_txt.startswith("%"):
            return None
        n_el = container.select_one(".kusurArea .number")
        n_txt = n_el.get_text(strip=True) if n_el else "00"
        return parse_price(q_txt if "," in q_txt else f"{q_txt},{n_txt}")

    curr: Optional[float] = None
    old_p: Optional[float] = None

    # 1. Prefer the active price button (a.gButton / .gButton) so strikethrough old price is never mistaken for current
    gbtn = price_area.select_one("a.gButton, .gButton")
    if gbtn is not None:
        curr = _read_quantify_price(gbtn)

    # 2. Extract strikethrough old price explicitly when present
    strike = price_area.select_one(".strikethrough .quantify, .strikethrough")
    if strike is not None:
        s_txt = strike.get_text(" ", strip=True)
        old_candidate = parse_price(re.sub(r"\s*([.,])\s*", r"\1", s_txt))
        if old_candidate is not None:
            old_p = old_candidate

    # 3. Non-button fallback: first .quantify outside .strikethrough and .DiscountButton
    if curr is None:
        for q_el in price_area.select(".quantify"):
            if q_el.find_parent(class_="strikethrough") or q_el.find_parent(class_="DiscountButton"):
                continue
            classes = q_el.get("class") or []
            if "strikethrough" in classes or "DiscountButton" in classes:
                continue
            q_txt = q_el.get_text(strip=True).rstrip(",")
            if not q_txt or q_txt.startswith("%"):
                continue
            n_el = price_area.select_one(".kusurArea .number")
            n_txt = n_el.get_text(strip=True) if n_el else "00"
            curr = parse_price(q_txt if "," in q_txt else f"{q_txt},{n_txt}")
            if curr is not None:
                break

    # 4. Raw-text fallback if HTML structure changes
    raw_txt = price_area.get_text(" ", strip=True)
    cleaned = re.sub(r"%\s*\d+", "", raw_txt)
    all_nums = re.findall(r"\d{1,4}(?:\.\d{3})*,\s*\d{2}", cleaned)
    if curr is None and all_nums:
        parsed_vals = [v for v in (parse_price(n.replace(" ", "")) for n in all_nums) if v is not None]
        if parsed_vals:
            curr = min(parsed_vals) if len(parsed_vals) >= 2 else parsed_vals[-1]
            if len(parsed_vals) >= 2 and max(parsed_vals) > curr:
                old_p = max(parsed_vals)
    elif old_p is None and len(all_nums) >= 2 and curr is not None:
        first_val = parse_price(all_nums[0].replace(" ", ""))
        if first_val and first_val > curr:
            old_p = first_val

    if old_p is not None and curr is not None and old_p <= curr:
        old_p = None
    return curr, old_p


def run_bim(cfg: dict[str, Any], http_client: PoliteHttpClient, snack_filter: SnackFilter, today: Optional[date] = None) -> MarketRunResult:
    t0 = time.monotonic()
    ref_today = today or datetime.now().date()
    offers: list[Offer] = []
    filtered_counts: dict[str, int] = {}
    raw_count = 0

    try:
        home_html = http_client.get_text(BIM_AKTUEL_URL)
        soup = BeautifulSoup(home_html, "html.parser")

        date_tabs: dict[str, str] = {}
        for a in soup.select("a[href*='Bim_AktuelTarihKey=']"):
            href = a.get("href", "")
            m = re.search(r"Bim_AktuelTarihKey=(\d+)", href)
            label = a.get_text(" ", strip=True)
            if m and label:
                date_tabs[m.group(1)] = label

        # Filter to active or upcoming date tabs (keep Aktüel from today-2 days onward, or ranges ending >= today)
        selected_tabs: list[tuple[str, str]] = []
        for key, label in date_tabs.items():
            vf, vt, _ = parse_turkish_date_range(label, today=ref_today)
            if vt is not None:
                if vt < ref_today:
                    continue
            elif vf is not None:
                if vf < ref_today - timedelta(days=2):
                    continue
            selected_tabs.append((key, label))

        seen_keys: set[tuple[str, str]] = set()
        for key, label in selected_tabs:
            page_url = f"{BIM_AKTUEL_URL}?Bim_AktuelTarihKey={key}"
            html = http_client.get_text(page_url)
            psoup = BeautifulSoup(html, "html.parser")
            for card in psoup.select("div.product"):
                title_el = card.select_one("h2.title")
                if not title_el:
                    continue
                title = title_el.get_text(" ", strip=True)
                sub_el = card.select_one("h2.subTitle")
                brand = sub_el.get_text(" ", strip=True) if sub_el else ""
                gram_el = card.select_one(".gramajadet")
                gram_txt = gram_el.get_text(" ", strip=True).lstrip("•").strip() if gram_el else ""
                curr, old_p = _extract_prices_from_card(card)
                if not curr:
                    continue
                raw_count += 1

                full_name = f"{brand} {title} {gram_txt}".strip() if brand and brand.lower() not in title.lower() else f"{title} {gram_txt}".strip()
                keep, reason = snack_filter.evaluate(full_name, brand, require_snack_keyword=True)
                if not keep:
                    filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                    continue

                gram_val, unit_kind = parse_weight(f"{title} {gram_txt}")
                a_el = card.select_one(".imageArea a[href]")
                prod_url = f"https://www.bim.com.tr{a_el['href']}" if a_el else page_url
                offer = finalize_offer(
                    market="BİM",
                    source="bim.com.tr",
                    product_name=full_name,
                    brand=brand,
                    checkout_price=curr,
                    regular_price=old_p,
                    gram_or_ml=gram_val,
                    unit_kind=unit_kind,
                    condition_text="",
                    date_text=label,
                    url=prod_url,
                    today=ref_today,
                )
                dedup_id = (offer.normalized_key, offer.status.value)
                if dedup_id not in seen_keys:
                    seen_keys.add(dedup_id)
                    offers.append(offer)

        return MarketRunResult(
            market="BİM",
            source="bim.com.tr",
            status="OK",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{len(selected_tabs)} aktif/gelecek sekme tarandı",
        )
    except BlockedError as exc:
        return MarketRunResult(
            market="BİM",
            source="bim.com.tr",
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
            market="BİM",
            source="bim.com.tr",
            status="ERROR",
            offers=offers,
            raw_count=raw_count,
            kept_count=len(offers),
            filtered_counts=filtered_counts,
            duration_sec=time.monotonic() - t0,
            note=f"{type(exc).__name__}: {exc}",
        )
