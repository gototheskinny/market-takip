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


def _scale_weight(val: float, unit: str) -> tuple[float, str]:
    if unit == "kg":
        return round(val * 1000, 2), "g"
    if unit in ("lt", "l"):
        return round(val * 1000, 2), "ml"
    if unit == "ml":
        return round(val, 2), "ml"
    return round(val, 2), "g"


_PACK_MUL_BEFORE_WEIGHT_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,3})\s*[x×\*]\s*\d+(?:[.,]\d+)?\s*(?:kg|gr|g|ml|lt|l)\b"
)
_PACK_MUL_AFTER_WEIGHT_RE = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:kg|gr|g|ml|lt|l)\s*[\(\[\-–/,\s]*[x×\*]\s*(\d{1,3})\b"
)
_PACK_STANDALONE_X_AFTER_RE = re.compile(
    r"(?<![a-z0-9])[x×]\s*(\d{1,3})\b(?!\s*(?:kg|gr|g|ml|lt|l|cm|mm|m)\b)"
)
_PACK_SUFFIX_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,3})\s*(?:['’`]?\s*(?:li|lu)|(?:adet|paket|pkt|urun))\b"
)
_PACK_STANDALONE_X_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(\d{1,2})\s*[x×](?=(?:\s+(?!(?:kg|gr|g|ml|lt|l|cm|mm|m)\b))|[\)\]\-,]|$)"
)


def extract_pack_count(text: str | None) -> int:
    """
    Extract integer multi-pack count (>= 2) from a product title, or 1 if single/unknown.

    Handles patterns such as '2 x 62 g', '62 g x 2', 'x 2', 'x2', '2 x', '3 x',
    \"2'li\", \"3'lü\", \"4'lü\", '2 Adet', '3 Paket', '4 Ürün', while ignoring
    false positives like '7Days', '3D', '100 g', 'Max 2', or '1 Adet'.
    """
    if not text:
        return 1
    s = ascii_fold(text)

    for pat in (
        _PACK_MUL_BEFORE_WEIGHT_RE,
        _PACK_MUL_AFTER_WEIGHT_RE,
        _PACK_STANDALONE_X_AFTER_RE,
        _PACK_SUFFIX_RE,
        _PACK_STANDALONE_X_BEFORE_RE,
    ):
        for m in pat.finditer(s):
            n = int(m.group(1))
            if 2 <= n <= 120:
                return n
    return 1


# Canonical independent brand families for combo-bundle detection.
# Parent + sub-brand lines share a family so single-SKU titles like
# "Algida Magnum Double Karadut & Böğürtlen" or "Şölen Biscolata Ice & Fire"
# are NEVER misclassified as multi-brand combos.
_COMBO_BRAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (fam, re.compile(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])"))
    for fam, tok in (
        ("doritos", "doritos"),
        ("lays", "lays"),
        ("ruffles", "ruffles"),
        ("cheetos", "cheetos"),
        ("cerezza", "cerezza"),
        ("patos", "patos"),
        ("cipso", "cipso"),
        ("cerezos", "cerezos"),
        ("pringles", "pringles"),
        ("master_potato", "master potato"),
        ("lorenz", "lorenz"),
        ("pukka", "pukka"),
        ("patito", "patito"),
        ("funchos", "funchos"),
        ("haribo", "haribo"),
        ("sour_patch", "sour patch"),
        ("bebeto", "bebeto"),
        ("polo", "polo"),
        ("olips", "olips"),
        ("tofita", "tofita"),
        ("eti", "eti"),
        ("eti", "browni"),
        ("eti", "karam"),
        ("eti", "canga"),
        ("eti", "popkek"),
        ("eti", "hosbes"),
        ("eti", "tutku"),
        ("eti", "nero"),
        ("eti", "cin"),
        ("eti", "burcak"),
        ("eti", "topkek"),
        ("eti", "paykek"),
        ("solen", "solen"),
        ("solen", "biscolata"),
        ("solen", "ozmo"),
        ("solen", "nutymax"),
        ("solen", "luppo"),
        ("solen", "papita"),
        ("ulker", "ulker"),
        ("ulker", "albeni"),
        ("ulker", "dido"),
        ("ulker", "halley"),
        ("ulker", "biskrem"),
        ("ulker", "cokonat"),
        ("ulker", "laviva"),
        ("torku", "torku"),
        ("torku", "banada"),
        ("kahve_dunyasi", "kahve dunyasi"),
        ("kahve_dunyasi", "gofrik"),
        ("kahve_dunyasi", "bonte"),
        ("kahve_dunyasi", "tambol"),
        ("algida", "algida"),
        ("algida", "magnum"),
        ("algida", "cornetto"),
        ("algida", "nogger"),
        ("algida", "viennetta"),
        ("algida", "frigola"),
        ("ferrero", "ferrero"),
        ("ferrero", "rocher"),
        ("ferrero", "raffaello"),
        ("kinder", "kinder"),
        ("nutella", "nutella"),
        ("sarelle", "sarelle"),
        ("tadelle", "tadelle"),
        ("snickers", "snickers"),
        ("twix", "twix"),
        ("mars", "mars"),
        ("bounty", "bounty"),
        ("milka", "milka"),
        ("toblerone", "toblerone"),
        ("toffifee", "toffifee"),
        ("merci", "merci"),
        ("schogetten", "schogetten"),
        ("patiswiss", "patiswiss"),
        ("elit", "elit"),
        ("7days", "7days"),
        ("la_lorraine", "la lorraine"),
        ("uno", "uno"),
        ("coca_cola", "coca cola"),
        ("coca_cola", "cocacola"),
        ("coca_cola", "kola"),
        ("pepsi", "pepsi"),
        ("fanta", "fanta"),
        ("sprite", "sprite"),
        ("fruko", "fruko"),
        ("yedigun", "yedigun"),
        ("lipton", "lipton"),
        ("fusetea", "fusetea"),
        ("fusetea", "fuse tea"),
        ("schweppes", "schweppes"),
        ("ayran", "ayran"),
    )
)

_COMBO_PRODUCT_TYPE_RE = re.compile(
    r"\b(cips|cipsi|cikolata|gofret|kek|biskuvi|kraker|jelibon|sekerleme|dondurma|kruvasan|berliner|simit|icecek|gazoz)\b"
)
_COMBO_MULTI_PACK_WORDS_RE = re.compile(
    r"\b(?:paketi|karma|avantaj|multi|ikili|ikilisi|uclu|uclusu|set)\b"
)
_SINGLE_SKU_AMP_FLAVORS: tuple[tuple[str, str], ...] = (
    ("orijinal", "eksi krema"),
    ("original", "eksi krema"),
    ("sogan", "eksi krema"),
    ("eksi krema", "sogan"),
    ("eksi kr", "sog"),
    ("karadut", "bogurtlen"),
    ("yogurt", "mevsim"),
    ("yogurt", "yesil"),
    ("findik", "kakao"),
    ("sutlu", "kakaolu"),
    ("sutlu", "vanilya"),
    ("cookies", "cream"),
    ("friends", "party"),
    ("pick", "mix"),
    ("ice", "fire"),
    ("pink", "white"),
    ("tuz", "sirke"),
    ("acili", "baharat"),
    ("biftek", "sogan"),
    ("chili", "lime"),
    ("mentol", "okaliptus"),
    ("balli", "cilek"),
    ("mandalina", "ahududu"),
    ("peynir", "fistik"),
    ("ceviz", "cikolata"),
)


def _extract_brand_families(clean_text: str) -> set[str]:
    fams: set[str] = set()
    for fam, pat in _COMBO_BRAND_PATTERNS:
        if fam not in fams and pat.search(clean_text):
            fams.add(fam)
    return fams


def _is_known_single_flavor_amp(seg_left: str, seg_right: str) -> bool:
    for a, b in _SINGLE_SKU_AMP_FLAVORS:
        if (a in seg_left and b in seg_right) or (b in seg_left and a in seg_right):
            return True
    return False


def is_combo_bundle(text: str | None) -> bool:
    """
    Return True for mixed multi-product combo/gift bundles, e.g.:
    - 'Doritos Taco 114 G + Jalapeno Dip Sos 50 G'
    - 'Lays Klasik & Ruffles Ketçap 2 Adet'
    - 'Doritos & Çerezza & Ruffles Paketi 4 Adet'
    - 'Kinder Joy & Kinder Pingui 4 Adet'
    - 'X + Y Paketi'

    Preserves single-SKU flavor names with '&' or attached '+' such as
    'Orijinal & Ekşi Krema', 'Karadut & Böğürtlen', 'Fındık & Kakao',
    'Cookies & Cream', 'Friends & Party', 'Protein+ Bar'.
    """
    if not text:
        return False
    s = ascii_fold(text)
    s_clean = re.sub(r"['’`]", "", s)

    # 1. Spaced '+' joining two items, or '+' followed by dip/sos
    if re.search(r"[a-z0-9]\s+\+\s+[a-z0-9]", s_clean):
        return True
    if re.search(r"\+\s*[^\n]*?\b(?:dip|sos)\b", s_clean):
        return True

    # 2. '&' joining distinct brands, repeated brand sub-lines, distinct product types, or dip
    if "&" in s_clean:
        segs = [seg.strip() for seg in s_clean.split("&") if seg.strip()]
        if len(segs) >= 2:
            if any(re.search(r"\bdip\b", seg) for seg in segs):
                return True

            seg_fams = [_extract_brand_families(seg) for seg in segs]
            all_fams: set[str] = set().union(*seg_fams)
            segs_with_brand = sum(1 for f in seg_fams if f)
            if len(all_fams) >= 2 and segs_with_brand >= 2:
                return True
            # Same brand explicitly repeated across '&' segments (e.g. "Kinder Joy & Kinder Pingui 4 Adet")
            for fam in all_fams:
                if sum(1 for f in seg_fams if fam in f) >= 2:
                    return True

            seg_types = [
                {"cips" if t == "cipsi" else t for t in _COMBO_PRODUCT_TYPE_RE.findall(seg)}
                for seg in segs
            ]
            all_types: set[str] = set().union(*seg_types)
            segs_with_type = sum(1 for t in seg_types if t)
            if len(all_types) >= 2 and segs_with_type >= 2:
                return True

            # Weightless multi-pack with '&' joining distinct flavors (e.g. "Lay's Klasik & Baharatlı Cips 2 Adet")
            if parse_weight(text)[0] is None and extract_pack_count(text) >= 2:
                if not any(
                    _is_known_single_flavor_amp(segs[i], segs[i + 1])
                    for i in range(len(segs) - 1)
                ):
                    return True

    # 3. Multi-brand advantage/variety packs without '&' or '+' (e.g. "Lay's Ruffles Doritos 2'li Avantaj Paketi 176 G")
    # Exclude slash-separated OR-choice listings like "Twix/Snickers Bar 3x50 G" and "Tekli Paket".
    if "/" not in s_clean and "tekli paket" not in s_clean:
        all_fams_whole = _extract_brand_families(s_clean)
        if len(all_fams_whole) >= 2 and (
            _COMBO_MULTI_PACK_WORDS_RE.search(s_clean)
            or (extract_pack_count(text) >= 2 and ("paket" in s_clean or "super" in s_clean or len(all_fams_whole) >= 3))
        ):
            return True

    return False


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
        return _scale_weight(count * each, unit)

    # 1b. Weight before multiplier: e.g. "38 g x3" or "38 gr x 3" or "35gx48"
    m_mul2 = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\s*[x×\*]\s*(\d+)\b", s)
    if m_mul2:
        each = float(m_mul2.group(1).replace(",", "."))
        unit = m_mul2.group(2)
        count = int(m_mul2.group(3))
        if count >= 2:
            return _scale_weight(count * each, unit)

    # 1b-ext. Non-adjacent or parenthesized trailing multiplier: e.g. "Ürün 50 g ... x 2", "Ürün 70 g (x2)"
    m_trail_x = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b([^+]*?)(?<![a-z0-9çğıöşü])[x×\*]\s*(\d{1,3})\b(?!\s*(?:kg|gr|g|ml|lt|l|cm|mm|m)\b)",
        s,
    )
    if m_trail_x:
        mid = m_trail_x.group(3)
        count = int(m_trail_x.group(4))
        if (
            2 <= count <= 120
            and not re.search(r"\d+(?:[.,]\d+)?\s*(?:kg|gr|g|ml|lt|l)\b", mid)
        ):
            each = float(m_trail_x.group(1).replace(",", "."))
            unit = m_trail_x.group(2)
            return _scale_weight(count * each, unit)

    # 1c. Weight before pack count: e.g. "50 gr 3'lü" or "345 ml 6'lı"
    m_mul3 = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\s+(\d+)\s*['’]?(?:lü|lu|li|lı|adet)\b", s)
    if m_mul3:
        each = float(m_mul3.group(1).replace(",", "."))
        unit = m_mul3.group(2)
        count = int(m_mul3.group(3))
        if count >= 2:
            return _scale_weight(count * each, unit)

    # 1d. Weight followed by separator + pack/adet/li count: e.g. "400 G - 4 Adet", "34 G (3 Adet)", "70 gr (2'li)"
    m_mul4 = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b\s*[-–/(,\s]+\s*(\d+)\s*(?:['’`]?\s*(?:lü|lu|li|lı)|adet|paket|pkt|ürün|urun)\b",
        s,
    )
    if m_mul4:
        each = float(m_mul4.group(1).replace(",", "."))
        unit = m_mul4.group(2)
        count = int(m_mul4.group(3))
        prefix = s[: m_mul4.start()]
        if 2 <= count <= 120 and extract_pack_count(prefix) == 1:
            return _scale_weight(count * each, unit)

    # 1d-ext. Non-adjacent trailing pack count after weight: e.g. "Ürün 70 gr Klasik (2'li)", "Ürün 50 g Sade 2 Adet"
    m_trail_pack = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b([^+]*?)(?<![a-z0-9çğıöşü])(\d{1,3})\s*(?:['’`]?\s*(?:lü|lu|li|lı)|adet|paket|pkt|ürün|urun)\b",
        s,
    )
    if m_trail_pack:
        mid = m_trail_pack.group(3)
        count = int(m_trail_pack.group(4))
        prefix = s[: m_trail_pack.start()]
        if (
            2 <= count <= 120
            and extract_pack_count(prefix) == 1
            and not re.search(r"\d+(?:[.,]\d+)?\s*(?:kg|gr|g|ml|lt|l)\b", mid)
        ):
            each = float(m_trail_pack.group(1).replace(",", "."))
            unit = m_trail_pack.group(2)
            return _scale_weight(count * each, unit)

    # 1e. Leading pack count: e.g. "4 Adet La Bottega Della Torta ... 400 G"
    m_lead = re.match(r"^\s*(\d+)\s*adet\b.*?(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|lt|l)\b", s)
    if m_lead:
        count = int(m_lead.group(1))
        each = float(m_lead.group(2).replace(",", "."))
        unit = m_lead.group(3)
        if count >= 2 and (unit in ("kg", "lt", "l") or each >= 30):
            return _scale_weight(count * each, unit)

    # 2. Multipack with total stated: "4'lü Paket 144 G", "8'li 240 G", "3'lü Paket 42 G" (total 3x14g),
    #    vs per-bar when val <= 35 g ("4'lü 20 G" -> 80 g).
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
        return _scale_weight(val, unit)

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

    if re.search(r"2\.\s*['’]?(?:si|urun)?\s*(?:%\s*50|50\s*%)", s) or "ikincisi %50" in s:
        return ConditionType.MULTI_BUY, _round2(checkout_price * 0.75), 2

    m_second_pct = re.search(r"2\.\s*['’]?(?:si|urun)?\s*(?:%\s*(\d+)|(\d+)\s*%)", s)
    if m_second_pct:
        pct = int(m_second_pct.group(1) or m_second_pct.group(2))
        if 0 < pct <= 100:
            eff = checkout_price * (1.0 - pct / 200.0)
            return ConditionType.MULTI_BUY, _round2(eff), 2

    # "2 al 20% az ode" / "2 al %20 az ode"
    m_al_pct = re.search(r"(\d+)\s*al\s*(?:%\s*(\d+)|(\d+)\s*%)\s*(?:az\s*ode|indirim)", s)
    if m_al_pct:
        buy_n = int(m_al_pct.group(1))
        pct = int(m_al_pct.group(2) or m_al_pct.group(3))
        if buy_n >= 2 and 0 < pct < 100:
            eff = checkout_price * (1.0 - pct / 100.0)
            return ConditionType.MULTI_BUY, _round2(eff), buy_n

    # Bundle total: e.g. "6'li 120 TL" / "6 adet 120 TL" / "x6 120 TL"
    m_bundle = re.search(r"(?:(\d+)\s*(?:'?l[iu]|adet)|x\s*(\d+))\s*(\d+(?:[.,]\d+)?)\s*tl", s)
    if m_bundle:
        qty = int(m_bundle.group(1) or m_bundle.group(2))
        tot_str = m_bundle.group(3).replace(",", ".")
        try:
            tot_val = float(tot_str)
        except ValueError:
            tot_val = 0.0
        if qty >= 2 and tot_val > 0:
            return ConditionType.MULTI_BUY, _round2(tot_val / qty), qty

    # "Sepette %75" (discount applied directly in cart without basket threshold)
    m_sepette_pct = re.search(r"sepette\s*(?:%\s*(\d+)|(\d+)\s*%)", s)
    if m_sepette_pct:
        pct = int(m_sepette_pct.group(1) or m_sepette_pct.group(2))
        if 0 < pct < 100:
            eff = checkout_price * (1.0 - pct / 100.0)
            return ConditionType.CASH_SINGLE, _round2(eff), 1

    # "Sepette 74,99 TL" (promo badge price applied without basket threshold)
    m_sepette_tl = re.search(r"sepette\s*(\d+(?:[.,]\d+)?)\s*tl", s)
    if m_sepette_tl:
        val_str = m_sepette_tl.group(1).replace(",", ".")
        try:
            val = float(val_str)
        except ValueError:
            val = 0.0
        if val > 0:
            return ConditionType.CASH_SINGLE, _round2(val), 1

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


_PUBLIC_ADDR_FORBIDDEN_RE = re.compile(
    r"\b(?:"
    r"bulvar\w*|blv\.?|cadde\w*|cad\.?|sokak\w*|sokag\w*|sok\.?|sk\.?|"
    r"mahalle\w*|mah\.?|mh\.?|apt\.?|apartman\w*|site\w*|blok\w*|bina\w*|"
    r"kat|daire\w*|kapi\w*|no|ataturk|kume|yolu|pasaj\w*|han"
    r")\b",
    flags=re.IGNORECASE,
)
_PUBLIC_ADDR_LABELS = {
    "ev",
    "is",
    "isyeri",
    "ofis",
    "okul",
    "adres",
    "turkiye",
    "turkey",
    "tr",
    "kendi",
    "diger",
}
_PUBLIC_ADDR_COUNTRY = {"turkiye", "turkey", "tr"}
_PUBLIC_ADDR_LEAD_LABEL_RE = re.compile(
    r"^(?:ev|is|isyeri|ofis|okul|adres)\s*[:\-]\s*",
    flags=re.IGNORECASE,
)


def _has_forbidden_address_token(text: str) -> bool:
    folded = ascii_fold(text)
    if re.search(r"\bno\s*:", folded) or re.search(r"\d+\s*/\s*\d+", folded):
        return True
    if _PUBLIC_ADDR_FORBIDDEN_RE.search(folded):
        return True
    return False


def _is_personal_or_street_segment(seg: str) -> bool:
    folded = ascii_fold(seg).strip(" .:-")
    if not folded:
        return True
    if folded in _PUBLIC_ADDR_LABELS:
        return True
    if re.search(r"\d", folded):
        return True
    if _has_forbidden_address_token(seg):
        return True
    return False


def sanitize_public_address(raw_address: str, fallback: str = "Çankırı Merkez") -> str:
    """Strip personal street/building/floor/apartment info, keeping only public district/city."""
    if raw_address is None:
        return ""
    cleaned = re.sub(r"\s+", " ", str(raw_address)).strip()
    if not cleaned:
        return ""

    cleaned = _PUBLIC_ADDR_LEAD_LABEL_RE.sub("", cleaned).strip(" ,;-")
    if not cleaned:
        return fallback

    raw_parts = [p.strip(" ,;-") for p in re.split(r"[,;\n|]+", cleaned) if p.strip(" ,;-")]
    if not raw_parts:
        return fallback

    # Drop trailing country segments (including e.g. "Türkiye  No: 12/4").
    parts = list(raw_parts)
    while parts:
        pf = ascii_fold(parts[-1])
        pf_stripped = re.sub(r"\bno\s*:.*$", "", pf).strip(" ,;:-")
        if pf in _PUBLIC_ADDR_COUNTRY or pf_stripped in _PUBLIC_ADDR_COUNTRY:
            parts.pop()
        else:
            break

    if not parts:
        return fallback

    # Only keep segments AFTER the last personal/label/street/building segment
    # so leading neighborhood names (e.g. "Ev, Örnek Mah., Örnek Bulvarı, ...") are dropped too.
    last_personal_idx = -1
    for idx, seg in enumerate(parts):
        if _is_personal_or_street_segment(seg):
            last_personal_idx = idx

    tail = [
        seg
        for seg in parts[last_personal_idx + 1 :]
        if seg and ascii_fold(seg).strip(" .:-") not in _PUBLIC_ADDR_LABELS
    ]

    # Prefer canonical "Çankırı Merkez" if present cleanly anywhere in tail.
    for seg in tail:
        if ascii_fold(seg).strip(" .:-") == "cankiri merkez":
            return "Çankırı Merkez"

    folded_tail = [ascii_fold(seg).strip(" .:-") for seg in tail]
    if len(folded_tail) >= 2 and folded_tail[-2:] == ["merkez", "cankiri"]:
        return "Çankırı Merkez"

    if len(tail) >= 2:
        candidate = f"{tail[-2]}, {tail[-1]}"
    elif len(tail) == 1:
        candidate = tail[0]
    else:
        return fallback

    if not candidate or _has_forbidden_address_token(candidate) or re.search(r"\d", candidate):
        return fallback
    if ascii_fold(candidate).strip(" .:-") in _PUBLIC_ADDR_LABELS:
        return fallback
    return candidate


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
