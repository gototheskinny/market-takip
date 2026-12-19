"""XML UI hierarchy parser for A101 product cards and Turkish price strings."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from .ui import parse_bounds

# Matches prices like "8,50 TL", "1.234,50 TL", "₺ 45,90", "45,90₺", "45 TL"
_PRICE_RE = re.compile(
    r"(?:₺\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?))"
    r"|(?:(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:₺|TL\b))",
    re.IGNORECASE,
)

# Used to ignore UI status/tab/badge strings that are not product names
_NOISE_TEXTS = {
    "kapıda",
    "ekstra",
    "pati",
    "sepete ekle",
    "tükendi",
    "yeni",
    "indirim",
}


def parse_price(text: str) -> float | None:
    """Parse a standalone Turkish price string into a float, returning None if not a valid price."""
    if not text:
        return None
    cleaned = text.strip()
    m = _PRICE_RE.fullmatch(cleaned)
    if not m:
        return None
    num_str = m.group(1) or m.group(2)
    if not num_str:
        return None
    normalized = num_str.replace(".", "").replace(",", ".")
    try:
        val = float(normalized)
    except ValueError:
        return None
    return val if val > 0 else None


def _extract_prices_from_texts(texts: list[str]) -> list[float]:
    """Extract prices from text nodes, also handling split integer+decimal nodes like '45' + ',50 ₺'."""
    prices: list[float] = []
    skip_next = False
    for idx, t in enumerate(texts):
        if skip_next:
            skip_next = False
            continue
        p = parse_price(t)
        if p is not None:
            prices.append(p)
            continue
        if idx + 1 < len(texts) and re.fullmatch(r"\d{1,3}(?:\.\d{3})*", t.strip()):
            combined = t.strip() + texts[idx + 1].strip()
            p_comb = parse_price(combined)
            if p_comb is not None:
                prices.append(p_comb)
                skip_next = True
    return prices


def _pick_product_name(texts: list[str], descs: list[str]) -> str:
    """Pick the most likely product name from a card's texts and content-descs."""
    candidates: list[str] = []
    for t in texts:
        s = " ".join(t.split())
        if not s:
            continue
        if parse_price(s) is not None:
            continue
        if s.casefold() in _NOISE_TEXTS or "sepette" in s.casefold() or "alışverişlerinizde" in s.casefold():
            continue
        if re.fullmatch(r"[,.\d\s₺TL%+\-]+", s, re.IGNORECASE):
            continue
        candidates.append(s)

    if candidates:
        return max(candidates, key=len)

    for d in descs:
        s = " ".join(d.split())
        if s and s.casefold() not in _NOISE_TEXTS:
            return s
    return ""


def _parse_card(card: ET.Element) -> dict | None:
    texts = [n.attrib.get("text", "").strip() for n in card.iter("node") if n.attrib.get("text", "").strip()]
    descs = [n.attrib.get("content-desc", "").strip() for n in card.iter("node") if n.attrib.get("content-desc", "").strip()]
    if not texts:
        return None

    prices = _extract_prices_from_texts(texts)
    if not prices:
        return None

    name = _pick_product_name(texts, descs)
    if not name:
        return None

    current_price = min(prices)
    highest_price = max(prices)
    old_price = highest_price if len(prices) >= 2 and highest_price > current_price else None

    return {
        "name": name,
        "price": current_price,
        "old_price": old_price,
        "raw_texts": texts,
        "bounds": card.attrib.get("bounds", ""),
    }


def parse_products(root: ET.Element, selectors: dict | None = None) -> list[dict]:
    """Parse visible product cards from an A101 search results UI dump."""
    selectors = selectors or {}
    card_cfg = selectors.get("card_container", {})
    want_scrollable = card_cfg.get("scrollable_attr", "true")
    want_clickable = card_cfg.get("card_clickable", "true")

    cards: list[ET.Element] = []
    for node in root.iter("node"):
        if node.attrib.get("scrollable") == want_scrollable:
            for child in node:
                if child.attrib.get("clickable") == want_clickable:
                    cards.append(child)

    # Fallback if the scrollable container wasn't matched cleanly
    if not cards:
        for node in root.iter("node"):
            if node.attrib.get("clickable") == want_clickable and parse_bounds(node.attrib.get("bounds", "")):
                has_price = any(parse_price(n.attrib.get("text", "")) is not None for n in node.iter("node"))
                if has_price:
                    cards.append(node)

    products: list[dict] = []
    seen_in_frame: set[tuple[str, str]] = set()
    for card in cards:
        item = _parse_card(card)
        if item is None:
            continue
        key = (item["name"], item["bounds"])
        if key in seen_in_frame:
            continue
        seen_in_frame.add(key)
        products.append(item)
    return products
