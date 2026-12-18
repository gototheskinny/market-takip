from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from ..filters import SnackFilter
from ..models import Offer
from ..normalizer import ascii_fold, finalize_offer, parse_price, parse_weight
from .base import BlockedError, PoliteHttpClient

WHOLESALE_PACK_RE = re.compile(
    r"(?:(?:\b|\d)x\s*(\d+)(?!\s*(?:g|gr|kg|ml|lt|l)\b)|(\d+)\s*['’]?(?:lü|lu|li|lı|adet|kutu))\b"
)


def _is_wholesale_box(title_fold: str, query_fold: str) -> bool:
    if "wafer master" in query_fold:
        return False
    for m in WHOLESALE_PACK_RE.finditer(title_fold):
        n_str = m.group(1) or m.group(2)
        if n_str and int(n_str) >= 12:
            return True
    return False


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
            if _is_wholesale_box(t_fold, q_fold):
                continue

            raw_price = pt.get_text(" ", strip=True)
            clean_p = re.sub(r"\s*([.,])\s*", r"\1", raw_price)
            curr_p = parse_price(clean_p)
            if not curr_p:
                continue

            brand = title.split()[0] if title else ""
            keep, _ = snack_filter.evaluate(title, brand, require_snack_keyword=False)
            if not keep:
                continue

            a = li.select_one("a[href]")
            href = (a.get("href") or "").strip() if a else ""
            full_url = f"https://www.akakce.com{href}" if href.startswith("/") else (href or search_url)
            gram_val, unit_kind = parse_weight(title)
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
            if offer.normalized_key not in seen_keys:
                seen_keys.add(offer.normalized_key)
                q_offers.append(offer)

        offers.extend(q_offers)
        checked.append((q, len(q_offers)))

    return offers, checked
