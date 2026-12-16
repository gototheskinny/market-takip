from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from .models import ConditionType, Offer, OfferStatus


def _round2(val: float) -> float:
    return float(Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

TURKISH_MONTHS = {
    "ocak": 1,
    "şubat": 2,
    "subat": 2,
    "mart": 3,
    "nisan": 4,
    "mayıs": 5,
    "mayis": 5,
    "haziran": 6,
    "temmuz": 7,
    "ağustos": 8,
    "agustos": 8,
    "eylül": 9,
    "eylul": 9,
    "ekim": 10,
    "kasım": 11,
    "kasim": 11,
    "aralık": 12,
    "aralik": 12,
}


def tr_lower(text: str) -> str:
    """Turkish-aware lowercase conversion."""
    return text.replace("İ", "i").replace("I", "ı").lower()


def ascii_fold(text: str) -> str:
    """Fold Turkish diacritics for resilient matching."""
    s = tr_lower(text)
    return (
        s.replace("ç", "c")
        .replace("ğ", "g")
        .replace("ı", "i")
        .replace("ö", "o")
        .replace("ş", "s")
        .replace("ü", "u")
    )


def parse_price(text: str | float | int | None) -> Optional[float]:
    if text is None:
        return None
    if isinstance(text, (int, float)):
        val = float(text)
        return val if val > 0 else None
    s = str(text).strip()
    if not s:
        return None
    m = re.search(r"(\d{1,3}(?:\.\d{3})*,\d{1,2}|\d+(?:[.,]\d{1,2})?)", s)
    if not m:
        return None
    num = m.group(1)
    if "," in num and "." in num:
        # Turkish 1.499,90
        num = num.replace(".", "").replace(",", ".")
    elif "," in num:
        num = num.replace(",", ".")
    try:
        val = float(num)
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def parse_weight(text: str | None) -> tuple[Optional[float], str]:
    """Parse gram or ml weight from product titles like '3 x 55 G', '4'lü 144 g', '108x6 g', '1 Kg', '850 ml'."""
    if not text:
        return None, "g"
    s = tr_lower(text)

    # 1. Explicit total pack + per-piece: e.g., "108x6 g" or "3 x 55 g" or "4 x 36 gr"
    m_mul = re.search(r"(\d+)\s*[x×\*]\s*(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b", s)
    if m_mul:
        count = int(m_mul.group(1))
        each = float(m_mul.group(2).replace(",", "."))
        unit = m_mul.group(3)
        total = count * each
        if unit == "kg":
            return round(total * 1000, 2), "g"
        if unit in ("lt", "l"):
            return round(total * 1000, 2), "ml"
        if unit == "ml":
            return round(total, 2), "ml"
        return round(total, 2), "g"

    # 1b. Weight before multiplier: e.g. "38 g x3" or "38 gr x 3"
    m_mul2 = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\s*[x×\*]\s*(\d+)\b", s)
    if m_mul2:
        each = float(m_mul2.group(1).replace(",", "."))
        unit = m_mul2.group(2)
        count = int(m_mul2.group(3))
        total = count * each
        if unit == "kg":
            return round(total * 1000, 2), "g"
        if unit in ("lt", "l"):
            return round(total * 1000, 2), "ml"
        if unit == "ml":
            return round(total, 2), "ml"
        return round(total, 2), "g"

    # 1c. Weight before pack count: e.g. "50 gr 3'lü" or "345 ml 6'lı"
    m_mul3 = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\s+(\d+)\s*['’]?(?:lü|lu|li|lı|adet)\b", s)
    if m_mul3:
        each = float(m_mul3.group(1).replace(",", "."))
        unit = m_mul3.group(2)
        count = int(m_mul3.group(3))
        total = count * each
        if unit == "kg":
            return round(total * 1000, 2), "g"
        if unit in ("lt", "l"):
            return round(total * 1000, 2), "ml"
        if unit == "ml":
            return round(total, 2), "ml"
        return round(total, 2), "g"

    # 2. Multipack with total stated: "4'lü Paket 144 G", "8'li 184 g", "4'lü 20 G" (per-bar if <= 35 g)
    m_pack = re.search(r"(\d+)\s*['’]?(?:lü|lu|li|lı)\b.*?(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b", s)
    if m_pack:
        count = int(m_pack.group(1))
        val = float(m_pack.group(2).replace(",", "."))
        unit = m_pack.group(3)
        if unit in ("g", "gr") and count >= 2 and val <= 35:
            return round(count * val, 2), "g"

    m_tot = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b", s)
    if m_tot:
        val = float(m_tot.group(1).replace(",", "."))
        unit = m_tot.group(2)
        if unit == "kg":
            return round(val * 1000, 2), "g"
        if unit in ("lt", "l"):
            return round(val * 1000, 2), "ml"
        if unit == "ml":
            return round(val, 2), "ml"
        return round(val, 2), "g"

    # 3. Standalone "Kg" at end: e.g. "Mandalina Kurusu Kg"
    if re.search(r"\bkg\b", s):
        return 1000.0, "g"

    return None, "g"


def parse_condition(condition_text: str | None, checkout_price: float) -> tuple[ConditionType, float, int]:
    """
    Interpret special campaign conditions (A101, Migros, ŞOK) and return:
    (ConditionType, effective_unit_price, min_qty).
    """
    if not condition_text:
        return ConditionType.CASH_SINGLE, round(checkout_price, 2), 1

    raw = condition_text.strip()
    s = ascii_fold(raw)

    # 1. Points / cashback deals: "2 Ode 1'i Money Iade", "2 Ode 1'i Iade", "Win 2 Ode 1'i Iade"
    if ("iade" in s and ("money" in s or "win" in s or "2 ode" in s)) or "puan iade" in s:
        return ConditionType.POINTS_CASHBACK, _round2(checkout_price / 2.0), 2

    # 2. Multi-buy deals
    if "1 alana 1 bedava" in s or "1+1" in s or "2 al 1 ode" in s:
        return ConditionType.MULTI_BUY, _round2(checkout_price / 2.0), 2

    m_al_ode = re.search(r"(\d+)\s*al\s*(\d+)\s*ode", s)
    if m_al_ode:
        buy_n = int(m_al_ode.group(1))
        pay_n = int(m_al_ode.group(2))
        if buy_n > pay_n > 0:
            return ConditionType.MULTI_BUY, _round2(checkout_price * pay_n / buy_n), buy_n

    if re.search(r"2\.\s*(?:si|urun)?\s*%\s*50", s) or "ikincisi %50" in s:
        return ConditionType.MULTI_BUY, _round2(checkout_price * 0.75), 2

    m_second_pct = re.search(r"2\.\s*(?:si|urun)?\s*%\s*(\d+)", s)
    if m_second_pct:
        pct = int(m_second_pct.group(1))
        eff = checkout_price * (1.0 - pct / 200.0)
        return ConditionType.MULTI_BUY, _round2(eff), 2

    # 3. Basket threshold deals: "10 TL ve Uzeri", "50 TL Sepette", "Kasa Arkasi"
    if any(k in s for k in ("tl uzeri", "tl ve uzeri", "sepette", "kasa arkasi", "sepet sarti")):
        return ConditionType.BASKET_THRESHOLD, _round2(checkout_price), 1

    # 4. Loyalty card deals: "Money ile", "Money Kart", "CarrefourSA Kart"
    if any(k in s for k in ("money ile", "money kart", "hadi ile", "kart ile", "plus")):
        return ConditionType.CARD_REQUIRED, _round2(checkout_price), 1

    return ConditionType.CASH_SINGLE, _round2(checkout_price), 1


def parse_turkish_date_range(text: str | None, today: Optional[date] = None) -> tuple[Optional[date], Optional[date], OfferStatus]:
    """
    Parse Turkish brochure/campaign date expressions:
    - '15 Aralık Salı'
    - '10-16 Aralık 2026'
    - '29 Kasım-28 Aralık'
    - '12-13 Aralık'
    """
    ref_today = today or datetime.now().date()
    if not text:
        return None, None, OfferStatus.ACTIVE

    s = tr_lower(text)
    year_m = re.search(r"\b(202\d)\b", s)
    default_year = int(year_m.group(1)) if year_m else ref_today.year

    # Pattern A: "29 Kasım - 28 Aralık [2026]" or "16 Aralık 2026 - 5 Ocak 2027"
    m_two_months = re.search(
        r"(\d{1,2})\s+([a-zçğıöşü]+)(?:\s+(\d{4}))?\s*[-–]\s*(\d{1,2})\s+([a-zçğıöşü]+)(?:\s+(\d{4}))?",
        s,
    )
    if m_two_months:
        d1, m1_str, y1_str, d2, m2_str, y2_str = m_two_months.groups()
        m1 = TURKISH_MONTHS.get(m1_str)
        m2 = TURKISH_MONTHS.get(m2_str)
        if m1 and m2:
            y2 = int(y2_str) if y2_str else default_year
            y1 = int(y1_str) if y1_str else (y2 - 1 if m1 > m2 else y2)
            try:
                vf = date(y1, m1, int(d1))
                vt = date(y2, m2, int(d2))
                return vf, vt, _status_from_dates(vf, vt, ref_today)
            except ValueError:
                pass

    # Pattern B: "10 - 16 Aralık [2026]" or "04-31 Aralık"
    m_same_month = re.search(
        r"(\d{1,2})\s*[-–]\s*(\d{1,2})\s+([a-zçğıöşü]+)(?:\s+(\d{4}))?",
        s,
    )
    if m_same_month:
        d1, d2, m_str, y_str = m_same_month.groups()
        m_num = TURKISH_MONTHS.get(m_str)
        if m_num:
            y = int(y_str) if y_str else default_year
            try:
                vf = date(y, m_num, int(d1))
                vt = date(y, m_num, int(d2))
                return vf, vt, _status_from_dates(vf, vt, ref_today)
            except ValueError:
                pass

    # Pattern C: Single date "15 Aralık Salı" or "14 Aralık 2026"
    m_single = re.search(r"(\d{1,2})\s+([a-zçğıöşü]+)(?:\s+(\d{4}))?", s)
    if m_single:
        d1, m_str, y_str = m_single.groups()
        m_num = TURKISH_MONTHS.get(m_str)
        if m_num:
            y = int(y_str) if y_str else default_year
            try:
                d = date(y, m_num, int(d1))
                # If single Aktüel date in the future, it starts on d (upcoming)
                if d > ref_today:
                    return d, None, OfferStatus.UPCOMING
                return d, None, OfferStatus.ACTIVE
            except ValueError:
                pass

    return None, None, OfferStatus.ACTIVE


def _status_from_dates(vf: Optional[date], vt: Optional[date], today: date) -> OfferStatus:
    if vf and vf > today:
        return OfferStatus.UPCOMING
    if vt and vt == today:
        return OfferStatus.ENDING_TODAY
    return OfferStatus.ACTIVE


def build_normalized_key(brand: str, product_name: str, gram_or_ml: Optional[float]) -> str:
    """Canonical matching key for cross-market deduplication and matching."""
    combined = ascii_fold(f"{brand} {product_name}")
    # Strip weight tokens and generic noise
    combined = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:x\s*\d+(?:[.,]\d+)?\s*)?(?:kg|gr|g|ml|lt|l|li|lu)\b", " ", combined)
    combined = re.sub(r"\b(?:paket|paketi|cesitleri|aromali|mega|ekonomik|yeni|firsat|indirim)\b", " ", combined)
    tokens = [t for t in re.findall(r"[a-z0-9]+", combined) if len(t) > 1]
    dedup: list[str] = []
    for t in tokens:
        if t not in dedup:
            dedup.append(t)
    w_tag = f"{int(round(gram_or_ml))}" if gram_or_ml else "unk"
    return f"{'_'.join(dedup[:6])}__{w_tag}"


def finalize_offer(
    *,
    market: str,
    source: str,
    product_name: str,
    brand: str,
    checkout_price: float,
    regular_price: Optional[float] = None,
    gram_or_ml: Optional[float] = None,
    unit_kind: str = "g",
    condition_text: str = "",
    date_text: str = "",
    url: str = "",
    poster_url: str = "",
    today: Optional[date] = None,
    is_snack_baseline: bool = False,
    extreme_only: bool = False,
) -> Offer:
    if gram_or_ml is None:
        gram_or_ml, unit_kind = parse_weight(product_name)
    cond_type, eff_price, min_qty = parse_condition(condition_text, checkout_price)
    tl_per_kg = round((eff_price / gram_or_ml) * 1000.0, 2) if (gram_or_ml and gram_or_ml > 0) else None
    disc_own = None
    if regular_price and regular_price > eff_price:
        disc_own = round((regular_price - eff_price) / regular_price * 100.0, 1)
    vf, vt, status = parse_turkish_date_range(date_text, today=today)
    norm_key = build_normalized_key(brand, product_name, gram_or_ml)
    return Offer(
        market=market,
        source=source,
        product_name=product_name.strip(),
        brand=brand.strip(),
        gram_or_ml=gram_or_ml,
        unit_kind=unit_kind,
        regular_price=regular_price,
        checkout_price=round(checkout_price, 2),
        effective_unit_price=eff_price,
        tl_per_kg_or_l=tl_per_kg,
        discount_pct_own=disc_own,
        condition_type=cond_type,
        condition_text=condition_text.strip(),
        min_qty=min_qty,
        status=status,
        valid_from=vf,
        valid_to=vt,
        url=url,
        poster_url=poster_url,
        normalized_key=norm_key,
        is_snack_baseline=is_snack_baseline,
        extreme_only=extreme_only,
    )
