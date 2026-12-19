"""UI hierarchy parsers for the Getir Android app (products, coupons, banners, delivery)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from a101_demo.ui import parse_bounds  # type: ignore[import-not-found]

_NUM_PAT = r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,3}(?:\.\d{3})*,\d{1,2}|\d+(?:[.,]\d{1,2})?"
_PRICE_RE = re.compile(rf"({_NUM_PAT})\s*(?:TL|₺)?", re.IGNORECASE)
_RESULTS_HEADER_RE = re.compile(r'Arama\s+Sonucu\s+["""\'](.+?)["""\']\s*\((\d+)\)', re.IGNORECASE)
_BADGE_BUY_TL_RE = re.compile(rf"({_NUM_PAT})\s*TL['’]?ye\s*al", re.IGNORECASE)
_AL_ODE_RE = re.compile(r"(\d+)\s*al\s*(\d+)\s*(?:öde|ode)", re.IGNORECASE)
_AL_PCT_AZ_RE = re.compile(r"(\d+)\s*al\s*(?:%\s*(\d+)|(\d+)\s*%)\s*(?:az\s*(?:öde|ode)|indirim)", re.IGNORECASE)
_SECOND_PCT_RE = re.compile(r"2\.\s*(?:si|ürün|urun)?\s*(?:%\s*(\d+)|(\d+)\s*%)", re.IGNORECASE)
_BUNDLE_PRICE_RE = re.compile(
    rf"(?:(\d+)\s*(?:'?l[ıiuü]|adet)|x\s*(\d+))\s*({_NUM_PAT})\s*(?:TL|₺)",
    re.IGNORECASE,
)
_MIN_BASKET_RE = re.compile(
    rf"(?:minimum\s*sepet[:\s]*|sepet\s*alt\s*limiti[:\s]*)({_NUM_PAT})\s*(?:TL|₺)",
    re.IGNORECASE,
)
_THRESHOLD_DISCOUNT_RE = re.compile(
    rf"({_NUM_PAT})\s*(?:TL|₺)\s*(?:ve\s*)?(?:üzeri|uzeri).*?({_NUM_PAT})\s*(?:TL|₺)\s*(?:indirim|hediye)",
    re.IGNORECASE,
)
_TL_DISCOUNT_RE = re.compile(
    rf"({_NUM_PAT})\s*(?:TL|₺)\s*(?:indirim|hediye)",
    re.IGNORECASE,
)
_PCT_RE = re.compile(r"%\s*(\d+)|(\d+)\s*%")
_UNIT_PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d{3})*,\d{1,2}|\d+(?:[.,]\d{1,2})?)\s*(?:TL|₺)\s*/\s*adet", re.IGNORECASE)

_OUT_OF_STOCK_PHRASES = (
    "tükendi",
    "tukendi",
    "stokta yok",
    "bu ürün şu an yok",
    "gelince haber ver",
    "mevcut değil",
    "mevcut degil",
)

_FREE_DELIVERY_PHRASES = (
    "getirmesi ücretsiz",
    "getirmesi ucretsiz",
    "getirme ücreti yok",
    "getirme ucreti yok",
    "getirmesi yok",
    "ücretsiz teslimat",
    "ucretsiz teslimat",
)

_UI_COUNT_CHIP_RE = re.compile(r"^\s*.+\(\d+\)\s*$")
_TUMU_COUNT_CHIP_RE = re.compile(r"^\s*t[üu]m[üu]\s*\(\d+\)\s*$", re.IGNORECASE)
_DYNAMIC_PROMO_RE = re.compile(
    r"(?:indirim|hediye|f[ıi]rsat|kampanya|kupon|kazan|[üu]cretsiz|getirmesi\s*yok|getirme\s*[üu]creti\s*yok|"
    r"\d+\s*al\s*\d+\s*[öo]de|2\.?\s*'?s?i\s*%|%\s*\d+|\d+\s*%|"
    rf"{_NUM_PAT}\s*(?:tl|₺)|varan)",
    re.IGNORECASE,
)


def _is_non_campaign_dynamic_card(text: str, parsed: dict[str, Any]) -> bool:
    """Return True for UI filter count chips (e.g. 'Tümü (135)') and non-promo home tiles."""
    s = " ".join(text.split()).strip()
    if not s:
        return True
    if _TUMU_COUNT_CHIP_RE.match(s):
        return True
    if parsed.get("kind") == "OTHER" and not parsed.get("free_delivery"):
        if _UI_COUNT_CHIP_RE.match(s):
            return True
        if not _DYNAMIC_PROMO_RE.search(s):
            return True
    return False


def parse_price_tr(text: str | None) -> float | None:
    if not text:
        return None
    m = _PRICE_RE.search(text.strip())
    if not m:
        return None
    raw = m.group(1)
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    elif "." in raw:
        parts = raw.split(".")
        if len(parts) == 2 and len(parts[1]) == 3:
            raw = raw.replace(".", "")
    try:
        val = float(raw)
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def parse_multi_buy(text: str | None, item_price: float | None = None) -> dict[str, Any] | None:
    """Parse multi-buy conditions ('2 al 1 öde', '2 al 20% az öde', '2. %50 indirim', '6'lı 120 TL')."""
    if not text:
        return None
    s = " ".join(text.split())

    m_al = _AL_ODE_RE.search(s)
    if m_al:
        buy_n = int(m_al.group(1))
        pay_n = int(m_al.group(2))
        if buy_n > pay_n > 0:
            eff = round(item_price * pay_n / buy_n, 2) if item_price else None
            total = round(item_price * pay_n, 2) if item_price else None
            return {
                "qty": buy_n,
                "pay_qty": pay_n,
                "discount_pct": None,
                "total_price": total,
                "unit_price": eff,
                "text": m_al.group(0),
            }

    m_az = _AL_PCT_AZ_RE.search(s)
    if m_az:
        buy_n = int(m_az.group(1))
        pct = int(m_az.group(2) or m_az.group(3))
        if buy_n >= 2 and 0 < pct < 100:
            eff = round(item_price * (1.0 - pct / 100.0), 2) if item_price else None
            total = round(eff * buy_n, 2) if eff is not None else None
            return {
                "qty": buy_n,
                "pay_qty": None,
                "discount_pct": pct,
                "total_price": total,
                "unit_price": eff,
                "text": m_az.group(0),
            }

    m_sec = _SECOND_PCT_RE.search(s)
    if m_sec:
        pct = int(m_sec.group(1) or m_sec.group(2))
        if 0 < pct <= 100:
            eff = round(item_price * (1.0 - pct / 200.0), 2) if item_price else None
            total = round(eff * 2, 2) if eff is not None else None
            return {
                "qty": 2,
                "pay_qty": None,
                "discount_pct": pct,
                "total_price": total,
                "unit_price": eff,
                "text": s,
            }

    m_bnd = _BUNDLE_PRICE_RE.search(s)
    if m_bnd:
        qty = int(m_bnd.group(1) or m_bnd.group(2))
        total_p = parse_price_tr(m_bnd.group(3))
        if qty >= 2 and total_p and total_p > 0:
            return {
                "qty": qty,
                "pay_qty": None,
                "discount_pct": None,
                "total_price": total_p,
                "unit_price": round(total_p / qty, 2),
                "text": m_bnd.group(0),
            }

    return None


def parse_campaign_text(
    title: str,
    subtitle: str = "",
    value_text: str = "",
    condition: str = "",
    source: str = "coupon",
) -> dict[str, Any]:
    """Normalize a coupon/banner/dynamic card into a structured campaign dict."""
    combined = " | ".join(part for part in (title, subtitle, value_text, condition) if part).strip()
    low = combined.replace("İ", "i").replace("I", "ı").lower()

    free_delivery = any(p in low for p in _FREE_DELIVERY_PHRASES)

    min_basket: float | None = None
    m_min = _MIN_BASKET_RE.search(combined)
    if m_min:
        min_basket = parse_price_tr(m_min.group(1))

    discount_tl: float | None = None
    discount_pct: int | None = None

    m_thresh = _THRESHOLD_DISCOUNT_RE.search(combined)
    if m_thresh:
        if min_basket is None:
            min_basket = parse_price_tr(m_thresh.group(1))
        discount_tl = parse_price_tr(m_thresh.group(2))

    if discount_pct is None:
        m_pct = _PCT_RE.search(value_text or title)
        if m_pct:
            discount_pct = int(m_pct.group(1) or m_pct.group(2))

    if discount_tl is None:
        m_tl = _TL_DISCOUNT_RE.search(combined)
        if m_tl:
            discount_tl = parse_price_tr(m_tl.group(1))
        elif value_text and "%" not in value_text:
            discount_tl = parse_price_tr(value_text)

    if not condition:
        m_card = re.search(r"([A-ZÇĞİÖŞÜa-zçğıöşü]+\s+kart(?:la|a)?(?:\s+ödemene)?)", combined, re.IGNORECASE)
        if m_card:
            condition = m_card.group(1).strip()

    if discount_tl or discount_pct or min_basket:
        kind = "BASKET_DISCOUNT"
    elif free_delivery:
        kind = "FREE_DELIVERY"
    else:
        kind = "OTHER"

    return {
        "title": title.strip(),
        "kind": kind,
        "free_delivery": free_delivery,
        "min_basket": min_basket,
        "discount_tl": discount_tl,
        "discount_pct": discount_pct,
        "condition": condition.strip(),
        "valid_text": "",
        "raw_text": combined,
        "source": source,
    }


def parse_delivery_info(root: ET.Element, selectors: dict[str, Any]) -> dict[str, str]:
    addr_title = ""
    addr_text = ""
    eta_title = ""
    eta_sub = ""

    t_id = selectors.get("address_title_id", "com.getir:id/layoutaddress_destinationTitleTextView")
    a_id = selectors.get("address_text_id", "com.getir:id/layoutaddress_destinationAddressTextView")
    et_id = selectors.get("eta_title_id", "com.getir:id/titleTextView")
    es_id = selectors.get("eta_subtitle_id", "com.getir:id/subTitleTextView")

    top_texts: list[tuple[int, str]] = []
    for node in root.iter("node"):
        if node.attrib.get("package") == "com.android.systemui":
            continue
        rid = node.attrib.get("resource-id", "")
        txt = (node.attrib.get("text") or "").strip()
        if not txt:
            continue
        b = parse_bounds(node.attrib.get("bounds", ""))
        if b and b[3] <= 500:
            top_texts.append((b[0], txt))
        if rid == t_id and not addr_title:
            addr_title = txt
        elif rid == a_id and not addr_text:
            addr_text = txt
        elif rid == et_id and not eta_title:
            eta_title = txt
        elif rid == es_id and not eta_sub:
            eta_sub = txt

    # ComposeView fallback when Getir renders address/ETA without resource-ids
    if not addr_text:
        for i, (_, txt) in enumerate(top_texts):
            low = txt.casefold()
            if (
                len(txt) >= 22
                and ("," in txt or any(k in low for k in ("türkiye", "merkez", "mahalle", "bulvar", "cadde", "sokak")))
            ):
                addr_text = txt
                if i > 0 and len(top_texts[i - 1][1]) <= 16 and top_texts[i - 1][1].endswith(","):
                    addr_title = top_texts[i - 1][1]
                break

    if not eta_sub:
        for i, (_, txt) in enumerate(top_texts):
            if txt == "TVS":
                eta_title = "TVS"
                parts: list[str] = []
                for _, nxt in top_texts[i + 1 : i + 3]:
                    if any(k in nxt.lower() for k in ("dk", "yoğun", "yogun")) or re.fullmatch(r"\d+(?:[-–]\d+)?\+?", nxt):
                        parts.append(nxt)
                eta_sub = " ".join(parts).strip()
                break

    full_address = f"{addr_title} {addr_text}".strip()
    delivery_eta = f"{eta_title}: {eta_sub}".strip(": ").strip() if eta_sub else eta_title
    return {
        "address": full_address,
        "delivery_eta": delivery_eta,
    }


def parse_results_header(root: ET.Element, selectors: dict[str, Any]) -> tuple[str | None, str | None, int | None]:
    hdr_id = selectors.get("results_header_id", "com.getir:id/rowsectiontitle_textView")
    for node in root.iter("node"):
        if node.attrib.get("resource-id") == hdr_id:
            txt = (node.attrib.get("text") or "").strip()
            if txt:
                m = _RESULTS_HEADER_RE.search(txt)
                if m:
                    return txt, m.group(1), int(m.group(2))
                return txt, None, None
    return None, None, None


def _parse_search_grid_products(root: ET.Element, selectors: dict[str, Any]) -> list[dict[str, Any]]:
    card_id = selectors.get("product_card_id", "com.getir:id/gridproduct_rootConstraintLayout")
    name_id = selectors.get("product_name_id", "com.getir:id/gridproduct_nameTextView")
    price_id = selectors.get("product_price_id", "com.getir:id/gridproduct_priceTextView")
    old_id = selectors.get("product_old_price_id", "com.getir:id/gridproduct_oldPriceTextView")
    unit_price_id = selectors.get("product_unit_price_id", "com.getir:id/gridproduct_unitPriceTextView")
    info_id = selectors.get("product_info_id", "com.getir:id/gridproduct_infoTextView")
    badge_id = selectors.get("product_badge_id", "com.getir:id/gridproduct_discount_badge_info")
    add_id = selectors.get("product_add_id", "com.getir:id/gaproductbutton_increaseButton")

    items: list[dict[str, Any]] = []
    for card in root.iter("node"):
        if card.attrib.get("resource-id") != card_id:
            continue
        if parse_bounds(card.attrib.get("bounds", "")) is None:
            continue

        name = ""
        price: float | None = None
        old_price: float | None = None
        unit_text = ""
        unit_price_text = ""
        badge = ""
        has_add_btn = False
        add_enabled = False
        raw_texts: list[str] = []

        desc = (card.attrib.get("content-desc") or "").strip()
        if desc:
            raw_texts.append(desc.replace("\n", " | "))

        for sub in card.iter("node"):
            rid = sub.attrib.get("resource-id", "")
            t = (sub.attrib.get("text") or "").strip()
            cd = (sub.attrib.get("content-desc") or "").strip()
            if t:
                raw_texts.append(t)
            if rid == name_id and t:
                name = t
            elif rid == price_id and t:
                price = parse_price_tr(t)
            elif rid == old_id and t:
                old_price = parse_price_tr(t)
            elif rid == unit_price_id and t:
                unit_price_text = t
            elif rid == info_id and t:
                unit_text = t
            elif rid == badge_id and t:
                badge = t
            elif rid == add_id or cd == "Sepete Ekle":
                has_add_btn = True
                if sub.attrib.get("enabled", "true") != "false":
                    add_enabled = True

        # Fallback to content-desc lines if TextViews were not rendered yet
        if (not name or price is None) and desc:
            lines = [ln.strip() for ln in desc.splitlines() if ln.strip()]
            if lines and not name:
                name = lines[0]
            if len(lines) >= 2 and price is None:
                price = parse_price_tr(lines[1])
            if len(lines) >= 3 and not unit_text:
                unit_text = lines[2]

        if not name or price is None:
            continue

        joined_low = " ".join(raw_texts).replace("İ", "i").replace("I", "ı").lower()
        oos_text = any(p in joined_low for p in _OUT_OF_STOCK_PHRASES)
        in_stock = (not oos_text) and has_add_btn and add_enabled

        # Check badge for conditional price like "74,99 TL'ye al"
        if badge:
            m_buy_tl = _BADGE_BUY_TL_RE.search(badge)
            if m_buy_tl:
                bp = parse_price_tr(m_buy_tl.group(1))
                if bp and bp < price:
                    if old_price is None or price > old_price:
                        old_price = price
                    price = bp

        if old_price is not None and old_price <= price:
            old_price = None

        multi_buy = parse_multi_buy(f"{badge} {name}".strip(), item_price=price)
        unit_price_val = parse_price_tr(unit_price_text) if unit_price_text else None
        full_name = f"{name} {unit_text}".strip() if unit_text and unit_text.lower() not in name.lower() else name

        items.append(
            {
                "name": full_name,
                "base_name": name,
                "unit_text": unit_text,
                "price": price,
                "old_price": old_price,
                "unit_price": unit_price_val,
                "unit_price_text": unit_price_text,
                "in_stock": in_stock,
                "badge": badge,
                "multi_buy": multi_buy,
                "badges": [badge] if badge else [],
                "raw_texts": raw_texts,
                "source": "search",
            }
        )

    return items


def _parse_compose_campaign_products(root: ET.Element, selectors: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse Compose product cards shown in Kampanyalar -> İndirimler."""
    b_id = selectors.get("compose_badge_id", "product_card_discount_badge_label")
    p_id = selectors.get("compose_price_id", "product_card_price_label")
    old_id = selectors.get("compose_struck_price_id", "product_card_struck_price_label")
    n_id = selectors.get("compose_name_id", "product_card_name_label")
    d_id = selectors.get("compose_desc_id", "product_card_short_description_label")

    # Compose cards sit inside a parent View container that holds the labels + 'Sepete Ekle'
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, float, str]] = set()

    for node in root.iter("node"):
        child_rids = {c.attrib.get("resource-id", "") for c in node}
        if n_id not in child_rids or p_id not in child_rids:
            continue
        name = ""
        price: float | None = None
        old_price: float | None = None
        unit_text = ""
        badge = ""
        has_add = False
        raw_texts: list[str] = []

        for c in node.iter("node"):
            rid = c.attrib.get("resource-id", "")
            t = (c.attrib.get("text") or "").strip()
            cd = (c.attrib.get("content-desc") or "").strip()
            if t:
                raw_texts.append(t)
            if rid == n_id and t:
                name = t
            elif rid == p_id and t:
                price = parse_price_tr(t)
            elif rid == old_id and t:
                old_price = parse_price_tr(t)
            elif rid == d_id and t:
                unit_text = t
            elif rid == b_id and t:
                badge = t
            elif cd == "Sepete Ekle":
                has_add = True

        if not name or price is None:
            continue
        if old_price is not None and old_price <= price:
            old_price = None
        full_name = f"{name} {unit_text}".strip() if unit_text and unit_text.lower() not in name.lower() else name
        key = (full_name.casefold(), price, badge)
        if key in seen:
            continue
        seen.add(key)

        joined_low = " ".join(raw_texts).replace("İ", "i").replace("I", "ı").lower()
        in_stock = has_add and not any(p in joined_low for p in _OUT_OF_STOCK_PHRASES)
        multi_buy = parse_multi_buy(badge, item_price=price)

        items.append(
            {
                "name": full_name,
                "base_name": name,
                "unit_text": unit_text,
                "price": price,
                "old_price": old_price,
                "unit_price": multi_buy["unit_price"] if multi_buy else None,
                "unit_price_text": "",
                "in_stock": in_stock,
                "badge": badge,
                "multi_buy": multi_buy,
                "badges": [badge] if badge else [],
                "raw_texts": raw_texts,
                "source": "campaign",
            }
        )

    return items


def parse_products(root: ET.Element, selectors: dict[str, Any]) -> list[dict[str, Any]]:
    grid = _parse_search_grid_products(root, selectors)
    if grid:
        return grid
    return _parse_compose_campaign_products(root, selectors)


def parse_coupons(root: ET.Element) -> list[dict[str, Any]]:
    """Parse coupon cards from Kampanyalar -> Kuponlar screen."""
    # Each coupon card is a clickable ViewGroup/View containing a title, optional 'Minimum sepet: ...',
    # a right-hand value ('%50' or '250 TL'), and 'Koşullar'.
    coupons: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    for node in root.iter("node"):
        texts = [
            (c.attrib.get("text") or "").strip()
            for c in node
            if c.attrib.get("class") == "android.widget.TextView" and (c.attrib.get("text") or "").strip()
        ]
        if "Koşullar" not in texts:
            continue
        # Ensure this is the card itself, not a giant parent containing multiple cards
        if texts.count("Koşullar") > 1:
            continue

        title = ""
        min_text = ""
        val_text = ""
        for t in texts:
            if t == "Koşullar":
                continue
            if "minimum sepet" in t.casefold():
                min_text = t
            elif re.fullmatch(r"(?:%\s*\d+|\d+(?:[.,]\d+)?\s*TL)", t, re.IGNORECASE):
                val_text = t
            elif not title:
                title = t

        if not title or title in seen_titles:
            continue
        seen_titles.add(title)
        coupons.append(parse_campaign_text(title, subtitle=min_text, value_text=val_text, source="coupon"))

    return coupons


def parse_dynamic_cards(root: ET.Element, selectors: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse dynamic quick-action campaign cards on Home below the banner carousel."""
    tid = selectors.get("dynamic_card_text_id", "com.getir:id/dynamicCardItem_TextView")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in root.iter("node"):
        if node.attrib.get("resource-id") != tid:
            continue
        txt = (node.attrib.get("text") or "").strip()
        if not txt or txt in seen:
            continue
        seen.add(txt)
        parsed = parse_campaign_text(txt, source="dynamic_card")
        if _is_non_campaign_dynamic_card(txt, parsed):
            continue
        out.append(parsed)

    if not out:
        # Compose fallback: texts positioned between banner (~850px) and 'Kategoriler' header
        kat_y = 9999
        candidates: list[tuple[int, str]] = []
        for node in root.iter("node"):
            if node.attrib.get("package") == "com.android.systemui":
                continue
            txt = (node.attrib.get("text") or "").strip()
            if not txt:
                continue
            b = parse_bounds(node.attrib.get("bounds", ""))
            if not b:
                continue
            if txt == "Kategoriler":
                kat_y = min(kat_y, b[1])
                continue
            if 850 <= b[1] and b[3] <= 1350 and len(txt) <= 45:
                candidates.append((b[1], txt))
        for y1, txt in candidates:
            if y1 < kat_y and txt not in seen:
                seen.add(txt)
                parsed = parse_campaign_text(txt, source="dynamic_card")
                if _is_non_campaign_dynamic_card(txt, parsed):
                    continue
                out.append(parsed)
    return out
