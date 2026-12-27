from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

from .db import MarketDB
from .models import ConditionType, EvaluatedOffer, Offer, OfferStatus
from .normalizer import ascii_fold, extract_pack_count, is_combo_bundle

AGGREGATOR_MARKETS: frozenset[str] = frozenset({"Akakçe (Web)"})
AGGREGATOR_OUTLIER_RATIO = 0.70
BIM_ANTIQUE_OUTLIER_RATIO = 0.65
UPCOMING_REASONABLE_MAX_DIFF_PCT = 15.0

# Limited/seasonal/specialty items that must NEVER pass as permanent everyday BİM shelf staples
BIM_NON_MAINSTREAM_PHRASES: tuple[str, ...] = (
    " truf ",
    " chamallows ",
    " piknik ",
    " damla ",
    " flipperz ",
    " master potato ",
    " kent boringer ",
    " schogetten ",
    " sour patch ",
    " sourpatch ",
    " miami ",
    " roulette ",
    " phantasia ",
    " labeby ",
    " long chips ",
    " funchos ",
    " pukka ",
    " friends ",
)

_BIM_ETI_CORE_LINES: tuple[str, ...] = (
    " browni ",
    " karam ",
    " canga ",
    " popkek ",
    " tutku ",
    " nero ",
    " cin ",
    " hosbes ",
    " burcak ",
    " benimo ",
    " gong ",
    " maximus ",
    " topkek ",
    " wanted ",
    " alaska frigo ",
)
_BIM_DORITOS_CORE: tuple[str, ...] = (" taco ", " nacho ")
_BIM_LAYS_CORE: tuple[str, ...] = (
    " klasik ",
    " classic ",
    " original ",
    " orijinal ",
    " baharatli ",
    " mevsim yesillikli ",
    " mevsim yesillikleri ",
    " firindan ",
)
_BIM_RUFFLES_CORE: tuple[str, ...] = (
    " klasik ",
    " classic ",
    " original ",
    " originals ",
    " orijinal ",
    " ketcap ",
    " ketcapli ",
)
_BIM_CHIP_BRANDS: tuple[str, ...] = (" cheetos ", " patos ", " cerezza ", " cipso ")
_BIM_HARIBO_CORE: tuple[str, ...] = (" altin ayicik ", " goldbears ", " starmix ", " happy cola ")
_BIM_GLOBAL_BARS: tuple[str, ...] = (" snickers ", " twix ", " bounty ", " toblerone ")
_BIM_MAGNUM_CORE: tuple[str, ...] = (
    " classic ",
    " klasik ",
    " badem ",
    " almond ",
    " beyaz ",
    " white ",
    " double ",
)
_BIM_SPREADS: tuple[str, ...] = (" nutella ", " sarelle ")
_BIM_KAHVE_DUNYASI_CORE: tuple[str, ...] = (" gofrik ", " bonte ", " tambol ")

# Supermarket private-label brands that should not be promoted to "⭐ Sana Özel"
STORE_OWN_BRANDS: frozenset[str] = frozenset(
    {"migros", "bim", "a101", "sok", "tarim", "tarim kredi", "tarim kredi koop", "yunus"}
)

# Generic / lower-interest lines kept in standard tabs but excluded from "⭐ Sana Özel"
FEATURED_EXCLUDE_PHRASES: tuple[str, ...] = (
    " polo ",
    " sert seker ",
    " naneli seker ",
    " cizmeci ",
    " wafer master ",
    " cipso ",
    " bebeto ",
    " aypop ",
    " sayley ",
    " serel ",
    " patito ",
    " cerezos ",
    " cerezza ",
    " master potato ",
    " patos ",
    " 7days ",
)

# Tier-3 premium / specialty / novelty treats
PREMIUM_SNACK_PHRASES: tuple[str, ...] = (
    " witor ",
    " witors ",
    " patiswiss ",
    " elit ",
    " maitre truffout ",
    " la bottega ",
    " ferrero ",
    " raffaello ",
    " nutella ",
    " toblerone ",
    " schogetten ",
    " merci ",
    " toffifee ",
    " werther ",
    " werthers ",
    " kinder ",
    " cikolata ruyasi ",
    " osmanoglu damak tadi ",
)

# Tier-2 standout favorite snack brands / lines for "⭐ Sana Özel"
FAVORITE_SNACK_PHRASES: tuple[str, ...] = (
    " haribo ",
    " snickers ",
    " twix ",
    " mars ",
    " bounty ",
    " tadelle ",
    " solen ",
    " nutymax ",
    " luppo ",
    " biscolata ",
    " browni ",
    " karam gurme ",
    " canga ",
    " fistik isi ",
    " popkek ",
    " bonte ",
    " tambol ",
    " gofrik ",
    " kasik cikolata ",
    " cikobon ",
    " lorenz ",
    " pringles ",
    " lays ",
    " ruffles ",
    " doritos ",
    " magnum ",
    " cornetto ",
    " alaska frigo ",
    " nogger ",
    " sarelle ",
)

# Tier-1 secondary interesting snacks (highlighted in Upcoming as "İLGİ ÇEKİCİ · TAKİP ET")
INTERESTING_SNACK_PHRASES: tuple[str, ...] = (
    " kahve dunyasi ",
    " sour patch ",
    " sourpatch ",
    " jelibon ",
    " ozmo ",
    " artmac ",
    " sambella ",
    " paykek ",
    " eti cin ",
    " eti nero ",
    " eti hosbes ",
    " eti topkek ",
    " eti tutku ",
    " eti benimo ",
    " frigola ",
)

NOISE_TOKENS = {
    "cikolata",
    "cikolatali",
    "gofret",
    "cips",
    "biskuvi",
    "kek",
    "kuruyemis",
    "seker",
    "yumusak",
    "sutlu",
    "bitter",
    "beyaz",
    "kare",
    "classic",
    "bol",
    "mini",
    "tuzlu",
    "kavrulmus",
    "zarli",
    "findikli",
    "fistikli",
    "fistigi",
    "fistik",
    "cekirdek",
    "cekirdegi",
    "kurusu",
    "ezmesi",
    "bar",
    "bari",
    "antep",
    "aromali",
    "cesitleri",
    "paket",
    "paketi",
}

DISTINCTIVE_LINE_TOKENS = {
    "snickers",
    "twix",
    "nutymax",
    "toffifee",
    "raffaello",
    "nutella",
    "mars",
    "bounty",
    "canga",
    "luppo",
    "bonte",
    "patos",
    "patito",
    "cerezos",
    "cerezza",
    "pringles",
    "merci",
    "toblerone",
    "funchos",
    "schogetten",
}

# Tokens that represent only a brand name or generic flavor/size adjective (cannot alone prove same SKU)
BRAND_AND_FLAVOR_TOKENS = {
    "eti",
    "kahve",
    "dunyasi",
    "tarim",
    "kredi",
    "koop",
    "master",
    "potato",
    "cizmeci",
    "time",
    "by",
    "izzet",
    "ferrero",
    "haribo",
    "werther",
    "werthers",
    "kent",
    "doritos",
    "lay",
    "lays",
    "ruffles",
    "magnum",
    "algida",
    "solen",
    "ozmo",
    "kinder",
    "chocolitaly",
    "zayka",
    "mey",
    "store",
    "sarelle",
    "7days",
    "days",
    "milka",
    "bebeto",
    "lorenz",
    "patiswiss",
    "maitre",
    "truffout",
    "polo",
    "tadelle",
    "cipso",
    "adios",
    "aypop",
    "patito",
    "sayley",
    "serel",
    "osmanoglu",
    "damak",
    "tadi",
    "artmac",
    "storck",
    "witor",
    "witors",
    "ulker",
    "torku",
    "nestle",
    "zuber",
    "portakalli",
    "kakaolu",
    "visneli",
    "cilekli",
    "muzlu",
    "limonlu",
    "karamelli",
    "vanilyali",
    "naneli",
    "acili",
    "baharatli",
    "peynirli",
    "ketcapli",
    "ketcap",
    "soganli",
    "sogan",
    "eksi",
    "deniz",
    "tuz",
    "sade",
    "soslu",
    "kremali",
    "kremasi",
    "dolgulu",
    "kapli",
    "patates",
    "misir",
    "dev",
    "super",
    "parti",
    "ekonomik",
    "avantaj",
    "boy",
    "kutu",
    "set",
    "karma",
    "karisik",
    "cesnili",
    "tadinda",
    "al",
    "ve",
    "de",
    "di",
    "en",
    "ile",
    "ozel",
    "lokmalik",
    "kapsul",
    "figurlu",
}

SUBLINE_GROUPS: list[tuple[set[str], dict[str, str]]] = [
    # Eti sub-lines
    (
        {
            "popkek",
            "cin",
            "browni",
            "luppo",
            "hosbes",
            "canga",
            "karam",
            "paykek",
            "nero",
            "topkek",
            "tutku",
            "benimo",
            "puf",
            "burcak",
            "petito",
            "wanted",
            "alaska",
        },
        {},
    ),
    # Kahve Dünyası sub-lines
    (
        {"tambol", "gofrik", "bonte", "lavi", "kasik", "cikobon", "popcorn", "patlamis", "salep", "kapsul"},
        {"popcorn": "patlamis"},
    ),
    # Doritos sub-lines
    (
        {"taco", "nacho", "turca", "hot", "flamin", "extreme", "storm", "risk"},
        {},
    ),
    # Lay's sub-lines
    (
        {"klasik", "baharatli", "yogurt", "mevsim", "truf", "firindan", "sirke", "hasat", "tarcinli"},
        {"classic": "klasik", "original": "klasik", "orijinal": "klasik"},
    ),
    # Magnum sub-lines
    (
        {"classic", "double", "badem", "beyaz", "cookie", "karamel", "karadut"},
        {"cls": "classic", "klasik": "classic", "almond": "badem", "white": "beyaz", "caramel": "karamel"},
    ),
    # Tadelle sub-lines
    (
        {"gofret", "king", "maxinut", "mini", "kup"},
        {},
    ),
    # Haribo sub-lines
    (
        {"chamallows", "friends", "goldbears", "altin", "starmix", "anaconda", "worms", "kola", "lakritz", "minis"},
        {},
    ),
    # Ozmo sub-lines
    (
        {"fun", "egg", "eggs", "cornet", "popsy", "ogopogo", "farm", "dino", "hoppo"},
        {"eggs": "egg"},
    ),
    # Bakery / pastry sub-lines (prevent simit vs kruvasan vs berliner vs borek leaks)
    (
        {"simit", "kruvasan", "berliner", "borek", "pogaca", "acma", "donut", "ekler", "muffin", "waffle"},
        {"croissant": "kruvasan", "boregi": "borek"},
    ),
]


def _is_bim_ultra_mainstream(offer: Offer) -> bool:
    """Return True ONLY for permanent everyday BİM shelf staples (rejecting seasonal/specialty/aktüel items)."""
    hay = _norm_interest_text(offer)
    if any(p in hay for p in BIM_NON_MAINSTREAM_PHRASES):
        return False
    if " eti " in hay and any(p in hay for p in _BIM_ETI_CORE_LINES):
        return True
    if " doritos " in hay and any(p in hay for p in _BIM_DORITOS_CORE):
        return True
    if (" lays " in hay or " lay s " in hay) and any(p in hay for p in _BIM_LAYS_CORE):
        return True
    if " ruffles " in hay and any(p in hay for p in _BIM_RUFFLES_CORE):
        return True
    if any(p in hay for p in _BIM_CHIP_BRANDS):
        return True
    if " haribo " in hay and any(p in hay for p in _BIM_HARIBO_CORE):
        return True
    if " tadelle " in hay:
        return True
    if any(p in hay for p in _BIM_GLOBAL_BARS):
        return True
    if " magnum " in hay and any(p in hay for p in _BIM_MAGNUM_CORE):
        return True
    if " cornetto " in hay:
        return True
    if any(p in hay for p in _BIM_SPREADS):
        return True
    if " kahve dunyasi " in hay and any(p in hay for p in _BIM_KAHVE_DUNYASI_CORE):
        return True
    return False


def _is_aktuel_offer(offer: Offer) -> bool:
    return offer.source == "bim.com.tr" or offer.source.startswith("indirimcipanda.com")


def _is_past_launch_aktuel(offer: Offer, ref_today: date) -> bool:
    return _is_aktuel_offer(offer) and offer.valid_from is not None and offer.valid_from < ref_today


def _is_expired_hot_aktuel(
    offer: Offer,
    ref_today: date,
    diff_pct: Optional[float] = None,
    tier: Optional[str] = None,
) -> bool:
    """Return True if offer is a hot aktüel deal whose launch day has already passed (likely sold out)."""
    if not _is_past_launch_aktuel(offer, ref_today):
        return False
    if offer.market == "BİM":
        return True
    if diff_pct is not None and diff_pct <= -20.0:
        return True
    if offer.discount_pct_own is not None and offer.discount_pct_own >= 20.0:
        return True
    eff_disc = _effective_promo_discount_pct(offer)
    if eff_disc is not None and eff_disc >= 20.0:
        return True
    if tier == "EXTREME":
        return True
    return False


def _fmt_pack_weight(val: float, unit: str) -> str:
    if abs(val - round(val)) < 0.05:
        return f"{int(round(val))}{unit}"
    return f"{val:.1f}{unit}"


def _build_rival_pack_info(target: Offer, rival: Optional[Offer]) -> tuple[int, str, Optional[float]]:
    """Return (pack_count, pack_label, equiv_price_for_target) for a matched rival."""
    if rival is None:
        return 1, "", None

    t_pack = max(1, extract_pack_count(target.product_name))
    c_pack = max(1, extract_pack_count(rival.product_name))

    if (
        target.gram_or_ml
        and rival.gram_or_ml
        and target.gram_or_ml > 0
        and rival.gram_or_ml > 0
        and rival.tl_per_kg_or_l
    ):
        ratio = max(target.gram_or_ml, rival.gram_or_ml) / min(target.gram_or_ml, rival.gram_or_ml)
        diff_weight = abs(rival.gram_or_ml - target.gram_or_ml) > 1e-6
        pack_label = ""
        if c_pack >= 2:
            per_piece = rival.gram_or_ml / c_pack
            pack_label = f"{c_pack}x{_fmt_pack_weight(per_piece, rival.unit_kind)}"
        elif ratio >= 1.5:
            pack_label = _fmt_pack_weight(rival.gram_or_ml, rival.unit_kind)
        equiv_price = round(rival.tl_per_kg_or_l * target.gram_or_ml / 1000.0, 2) if diff_weight else None
        return c_pack, pack_label, equiv_price

    if not target.gram_or_ml and not rival.gram_or_ml:
        pack_label = f"{c_pack}'li" if c_pack >= 2 else ""
        equiv_price = (
            round(rival.effective_unit_price / c_pack * t_pack, 2)
            if (c_pack >= 2 and c_pack != t_pack)
            else None
        )
        return c_pack, pack_label, equiv_price

    pack_label = f"{c_pack}'li" if c_pack >= 2 else ""
    return c_pack, pack_label, None


def _raw_tokens(offer: Offer) -> set[str]:
    text = ascii_fold(f"{offer.brand} {offer.product_name}")
    return {t for t in re.findall(r"[a-z0-9]+", text) if len(t) > 1}


def _has_product_conflict(target: Offer, cand: Offer) -> bool:
    """Reject cross-form or cross-subline false matches (e.g., Popkek vs Cin, Tube vs Parti, Gofret vs Bar)."""
    t_toks = _raw_tokens(target)
    c_toks = _raw_tokens(cand)

    # 1. Asymmetric form guards (present in one, absent in the other)
    asymmetric_groups = (
        {"tube", "tup"},
        {"firindan"},
        {"patlamis", "popcorn"},
        {"salep"},
        {"dondurma"},
        {"truf", "truffle"},
        {"simit"},
        {"kruvasan", "croissant"},
        {"berliner"},
        {"borek", "boregi"},
        {"pogaca"},
        {"acma"},
        {"surup", "surubu", "syrup"},
        {"tatlandirici", "stevia"},
    )
    for grp in asymmetric_groups:
        if bool(t_toks & grp) != bool(c_toks & grp):
            return True

    # Spreadable creams/pastes vs solid bars/chocolates
    spread_toks = {"surulebilir", "krema", "ezme"}
    t_has_hazelnut_cream = "findik" in t_toks and "kremasi" in t_toks
    c_has_hazelnut_cream = "findik" in c_toks and "kremasi" in c_toks
    if not (t_has_hazelnut_cream and c_has_hazelnut_cream):
        if bool(t_toks & spread_toks) != bool(c_toks & spread_toks):
            return True

    # Soft vs hard candy conflict
    soft_toks = {"yumusak", "soft"}
    hard_toks = {"sert"}
    if (bool(t_toks & soft_toks) and bool(c_toks & hard_toks)) or (
        bool(t_toks & hard_toks) and bool(c_toks & soft_toks)
    ):
        return True

    # Wafer vs solid chocolate bar (exception: both Karam Gurme)
    wafer_toks = {"gofret", "wafer"}
    both_karam_gurme = ("karam" in t_toks and "gurme" in t_toks) and ("karam" in c_toks and "gurme" in c_toks)
    if not both_karam_gurme and bool(t_toks & wafer_toks) != bool(c_toks & wafer_toks):
        return True

    # 2. Disjoint sub-line groups
    for grp, aliases in SUBLINE_GROUPS:
        t_sub = {aliases.get(tok, tok) for tok in t_toks if aliases.get(tok, tok) in grp}
        c_sub = {aliases.get(tok, tok) for tok in c_toks if aliases.get(tok, tok) in grp}
        if t_sub and c_sub and not (t_sub & c_sub):
            return True

    return False


def _core_tokens(offer: Offer) -> set[str]:
    text = ascii_fold(f"{offer.brand} {offer.product_name}")
    text = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:x\s*\d+(?:[.,]\d+)?\s*)?(?:kg|gr|g|ml|lt|l|li|lu)\b", " ", text)
    toks = {t for t in re.findall(r"[a-z0-9]+", text) if len(t) > 1 and t not in NOISE_TOKENS}
    return toks


def _find_rivals(
    target: Offer,
    active_pool: list[Offer],
    today: Optional[date] = None,
    bim_corroborated_keys: Optional[set[str]] = None,
) -> tuple[Optional[Offer], Optional[Offer]]:
    """Return (cheapest_overall_rival, cheapest_cash_single_rival)."""
    ref_today = today or datetime.now().date()
    if bim_corroborated_keys is None:
        bim_corroborated_keys = {
            o.normalized_key
            for o in active_pool
            if o.market == "BİM"
            and o.source == "bim.com.tr"
            and o.normalized_key
            and not _is_expired_hot_aktuel(o, ref_today)
        }

    target_brand = ascii_fold(target.brand).strip()
    target_tokens = _core_tokens(target)
    target_is_combo = is_combo_bundle(target.product_name)
    t_pack = max(1, extract_pack_count(target.product_name))
    retail_matches: list[tuple[float, float, str, Offer]] = []
    aggregator_matches: list[tuple[float, float, str, Offer]] = []

    for cand in active_pool:
        if cand.market == target.market:
            continue
        if cand.unit_kind != target.unit_kind:
            continue

        # BİM rival restriction: permanent ultra-mainstream shelf staples only, never expired aktüel
        if cand.market == "BİM":
            if not _is_bim_ultra_mainstream(cand):
                continue
            if _is_expired_hot_aktuel(cand, ref_today):
                continue
        elif _is_expired_hot_aktuel(cand, ref_today):
            continue

        # Never match a combo bundle against a single SKU
        cand_is_combo = is_combo_bundle(cand.product_name)
        if target_is_combo != cand_is_combo:
            continue

        matched = cand.normalized_key == target.normalized_key
        if not matched:
            cand_tokens = _core_tokens(cand)
            common = target_tokens & cand_tokens
            has_line_token = any(t not in BRAND_AND_FLAVOR_TOKENS for t in common)
            brand_ok = (not target_brand) or (target_brand in ascii_fold(f"{cand.brand} {cand.product_name}"))
            if brand_ok and (
                (
                    len(common) >= 2
                    and has_line_token
                    and (len(common) / max(1, min(len(target_tokens), len(cand_tokens)))) >= 0.6
                )
                or (
                    len(common) == 1
                    and min(len(target_tokens), len(cand_tokens)) == 1
                    and next(iter(common)) in DISTINCTIVE_LINE_TOKENS
                )
            ):
                matched = True

        if not matched:
            continue

        if _has_product_conflict(target, cand):
            continue

        if target.gram_or_ml and cand.gram_or_ml:
            min_w = min(target.gram_or_ml, cand.gram_or_ml)
            max_w = max(target.gram_or_ml, cand.gram_or_ml)
            if min_w > 0 and (max_w / min_w) > 4.0:
                continue

        c_pack = max(1, extract_pack_count(cand.product_name))
        if (target_is_combo or cand_is_combo) and t_pack != c_pack:
            continue

        if target.tl_per_kg_or_l and cand.tl_per_kg_or_l:
            metric = cand.tl_per_kg_or_l
            ref_metric = target.tl_per_kg_or_l
            mode = "per_kg"
        elif target.gram_or_ml and cand.gram_or_ml and target.gram_or_ml == cand.gram_or_ml:
            metric = cand.effective_unit_price
            ref_metric = target.effective_unit_price
            mode = "unit"
        elif not target.gram_or_ml and not cand.gram_or_ml:
            metric = cand.effective_unit_price / c_pack
            ref_metric = target.effective_unit_price / t_pack
            mode = "unit"
        else:
            continue

        # Also block past-launch-day aktüel items whose brochure price is a hot discount (>=20% below target)
        if _is_past_launch_aktuel(cand, ref_today) and ref_metric > 0 and metric <= 0.80 * ref_metric:
            continue

        entry = (metric, ref_metric, mode, cand)
        if cand.market in AGGREGATOR_MARKETS:
            aggregator_matches.append(entry)
        else:
            retail_matches.append(entry)

    # Guard against antique/stale uncorroborated BİM marketfiyati.org.tr ghost low outliers.
    if retail_matches:
        bim_mf_uncorr: list[tuple[float, float, str, Offer]] = []
        other_retail: list[tuple[float, float, str, Offer]] = []
        for entry in retail_matches:
            _, _, _, cand = entry
            if (
                cand.market == "BİM"
                and cand.source.startswith("marketfiyati.org.tr")
                and (not cand.normalized_key or cand.normalized_key not in bim_corroborated_keys)
            ):
                bim_mf_uncorr.append(entry)
            else:
                other_retail.append(entry)

        if bim_mf_uncorr:
            filtered_bim_mf: list[tuple[float, float, str, Offer]] = []
            for metric, ref_metric, mode, cand in bim_mf_uncorr:
                same_mode_non_bim = [
                    (m, c) for m, _, r_mode, c in other_retail if r_mode == mode and c.market != "BİM"
                ]
                cash_by_market: dict[str, float] = {}
                all_by_market: dict[str, float] = {}
                for rm, rc in same_mode_non_bim:
                    prev_all = all_by_market.get(rc.market)
                    if prev_all is None or rm < prev_all:
                        all_by_market[rc.market] = rm
                    if rc.condition_type == ConditionType.CASH_SINGLE:
                        prev_cash = cash_by_market.get(rc.market)
                        if prev_cash is None or rm < prev_cash:
                            cash_by_market[rc.market] = rm
                peer_by_market = cash_by_market or all_by_market
                if len(peer_by_market) >= 2:
                    baseline = min(peer_by_market.values())
                elif len(peer_by_market) == 1:
                    if (
                        target.market != "BİM"
                        and (target.discount_pct_own or 0.0) < 20.0
                        and target.condition_type == ConditionType.CASH_SINGLE
                    ):
                        baseline = min(*peer_by_market.values(), ref_metric)
                    else:
                        baseline = next(iter(peer_by_market.values()))
                else:
                    baseline = ref_metric
                if metric >= BIM_ANTIQUE_OUTLIER_RATIO * baseline:
                    filtered_bim_mf.append((metric, ref_metric, mode, cand))
            retail_matches = other_retail + filtered_bim_mf

    # Guard against noisy web-aggregator low outliers (e.g. a 1-unit price sitting on a 3-pack page).
    if aggregator_matches and retail_matches:
        filtered_agg: list[tuple[float, float, str, Offer]] = []
        for metric, ref_metric, mode, cand in aggregator_matches:
            same_mode_retail = [(m, c) for m, _, r_mode, c in retail_matches if r_mode == mode]
            if not same_mode_retail:
                filtered_agg.append((metric, ref_metric, mode, cand))
                continue
            cash_by_market: dict[str, float] = {}
            all_by_market: dict[str, float] = {}
            for rm, rc in same_mode_retail:
                prev_all = all_by_market.get(rc.market)
                if prev_all is None or rm < prev_all:
                    all_by_market[rc.market] = rm
                if rc.condition_type == ConditionType.CASH_SINGLE:
                    prev_cash = cash_by_market.get(rc.market)
                    if prev_cash is None or rm < prev_cash:
                        cash_by_market[rc.market] = rm
            peer_by_market = cash_by_market or all_by_market
            if len(peer_by_market) >= 2:
                baseline = min(peer_by_market.values())
            else:
                # Single external retail peer may be a high-markup convenience app (e.g. Getir),
                # so include target's own price to preserve legitimate low Akakçe benchmarks.
                baseline = min(*peer_by_market.values(), ref_metric)
            if metric >= AGGREGATOR_OUTLIER_RATIO * baseline:
                filtered_agg.append((metric, ref_metric, mode, cand))
        aggregator_matches = filtered_agg

    best_overall: Optional[Offer] = None
    best_overall_metric: Optional[float] = None
    best_cash: Optional[Offer] = None
    best_cash_metric: Optional[float] = None

    for metric, _, _, cand in retail_matches + aggregator_matches:
        if best_overall_metric is None or metric < best_overall_metric:
            best_overall_metric = metric
            best_overall = cand
        if cand.condition_type == ConditionType.CASH_SINGLE:
            if best_cash_metric is None or metric < best_cash_metric:
                best_cash_metric = metric
                best_cash = cand

    return best_overall, best_cash


def _norm_interest_text(offer: Offer) -> str:
    folded = ascii_fold(f"{offer.brand} {offer.product_name}")
    folded = re.sub(r"['’`]", "", folded)
    folded = re.sub(r"[^a-z0-9]+", " ", folded).strip()
    return f" {folded} "


def _effective_promo_discount_pct(offer: Offer) -> Optional[float]:
    """Compute effective own discount % from regular_price or MULTI_BUY/POINTS_CASHBACK reduction."""
    if offer.discount_pct_own is not None:
        return offer.discount_pct_own
    if offer.condition_type in (ConditionType.MULTI_BUY, ConditionType.POINTS_CASHBACK):
        if offer.checkout_price > 0 and offer.effective_unit_price < offer.checkout_price:
            return round((offer.checkout_price - offer.effective_unit_price) / offer.checkout_price * 100.0, 1)
    return None


def _classify_snack_interest(offer: Offer) -> tuple[int, str]:
    """Classify snack appeal for '⭐ Sana Özel' curation and Upcoming highlighting."""
    if offer.extreme_only:
        return 3, "⭐ Antep Fıstığı"

    hay = _norm_interest_text(offer)
    brand_folded = re.sub(r"[^a-z0-9]+", " ", ascii_fold(offer.brand)).strip()
    name_folded = re.sub(r"[^a-z0-9]+", " ", ascii_fold(offer.product_name)).strip()

    # Exclude supermarket store-own private labels (e.g. "Migros ...", "Tarım Kredi ...")
    if brand_folded in STORE_OWN_BRANDS and (
        name_folded.startswith(brand_folded) or name_folded.startswith("tarim kredi")
    ):
        return 0, ""

    if any(p in hay for p in FEATURED_EXCLUDE_PHRASES):
        return 0, ""

    if any(p in hay for p in PREMIUM_SNACK_PHRASES):
        return 3, "⭐ Özel Lezzet"

    if any(p in hay for p in FAVORITE_SNACK_PHRASES):
        return 2, "⭐ Sana Özel"

    if any(p in hay for p in INTERESTING_SNACK_PHRASES):
        return 1, "⭐ İlgi Çekici"

    return 0, ""


def _is_self_ecosystem_rival(offer: Offer, rival_market: Optional[str]) -> bool:
    if not rival_market:
        return False
    return {offer.market, rival_market} == {"Getir", "GetirBüyük"}


def _is_featured_candidate(ev: EvaluatedOffer, interest_score: int, extreme_pct: float) -> bool:
    o = ev.offer
    if o.status == OfferStatus.UPCOMING:
        return False
    if ev.tier != "EXTREME":
        return False
    if o.condition_type == ConditionType.POINTS_CASHBACK:
        return False
    if interest_score < 2:
        return False
    if _is_self_ecosystem_rival(o, ev.cheapest_rival_market) and (o.discount_pct_own or 0.0) < extreme_pct:
        return False
    if ev.diff_pct is not None:
        return ev.diff_pct <= -extreme_pct
    eff_disc = _effective_promo_discount_pct(o)
    return eff_disc is not None and eff_disc >= extreme_pct


def evaluate_offers(
    offers: list[Offer],
    cfg: dict[str, Any],
    db: Optional[MarketDB] = None,
    today: Optional[date] = None,
) -> dict[str, list[EvaluatedOffer]]:
    thresholds = cfg.get("thresholds", {})
    extreme_pct = float(thresholds.get("extreme_pct", 30.0))
    normal_pct = float(thresholds.get("normal_pct", 10.0))
    ref_today = today or datetime.now().date()

    # Live bim.com.tr keys (not upcoming, not expired past-launch-day aktüel) corroborate BİM marketfiyati offers
    bim_corroborated_keys = {
        o.normalized_key
        for o in offers
        if o.market == "BİM"
        and o.source == "bim.com.tr"
        and o.status != OfferStatus.UPCOMING
        and o.normalized_key
        and not _is_expired_hot_aktuel(o, ref_today)
    }

    # Active pool excludes UPCOMING deals and expired past-launch-day hot aktüel deals
    active_pool = [
        o for o in offers if o.status != OfferStatus.UPCOMING and not _is_expired_hot_aktuel(o, ref_today)
    ]

    evaluated_active: list[EvaluatedOffer] = []
    featured_scored: list[tuple[int, EvaluatedOffer]] = []
    upcoming_scored: list[tuple[int, EvaluatedOffer]] = []

    for o in offers:
        if o.market in AGGREGATOR_MARKETS:
            continue
        rival_overall, rival_cash = _find_rivals(
            o,
            active_pool,
            today=ref_today,
            bim_corroborated_keys=bim_corroborated_keys,
        )
        # If target is CASH_SINGLE and only a conditional POINTS_CASHBACK/MULTI_BUY rival beats/matches it,
        # benchmark against cheapest CASH_SINGLE rival so real cash deals aren't masked by points promos.
        if (
            o.condition_type == ConditionType.CASH_SINGLE
            and rival_overall is not None
            and rival_overall.condition_type in (ConditionType.POINTS_CASHBACK, ConditionType.MULTI_BUY)
            and rival_cash is not None
        ):
            rival = rival_cash
        else:
            rival = rival_overall

        hist_stats = (
            db.get_history_stats(o.market, o.normalized_key, exclude_date=today, days=180)
            if (db is not None and hasattr(db, "get_history_stats"))
            else None
        )
        if (
            db is not None
            and hasattr(db, "get_history_stats")
            and rival is not None
            and rival.normalized_key
            and rival.normalized_key != o.normalized_key
            and (
                hist_stats is None
                or (
                    int(hist_stats.get("days_count") or 0) < 5
                    and "Akakçe" not in str(hist_stats.get("source_label") or "")
                )
            )
        ):
            weights_ok = (
                (o.gram_or_ml is None and rival.gram_or_ml is None)
                or (
                    o.gram_or_ml is not None
                    and rival.gram_or_ml is not None
                    and min(o.gram_or_ml, rival.gram_or_ml) > 0
                    and (max(o.gram_or_ml, rival.gram_or_ml) / min(o.gram_or_ml, rival.gram_or_ml)) <= 1.5
                )
            )
            if weights_ok:
                rival_stats = db.get_history_stats(o.market, rival.normalized_key, exclude_date=today, days=180)
                if rival_stats is not None:
                    if hist_stats is None or (
                        "Akakçe" in str(rival_stats.get("source_label") or "")
                        and int(rival_stats.get("days_count") or 0) > int(hist_stats.get("days_count") or 0)
                    ):
                        hist_stats = rival_stats

        hist_avg: Optional[float] = None
        hist_min: Optional[float] = None
        hist_diff_pct: Optional[float] = None
        is_historic_low = False
        hist_source = ""
        hist_days_count = 0
        hist_span_days = 0

        if hist_stats is not None:
            hist_avg = hist_stats.get("avg_tl_per_kg")
            hist_min = hist_stats.get("min_tl_per_kg")
            hist_days_count = int(hist_stats.get("days_count") or 0)
            hist_span_days = int(hist_stats.get("span_days") or 0)
            hist_source = str(hist_stats.get("source_label") or "")
        elif db is not None:
            hist_avg = db.get_history_avg(o.market, o.normalized_key, exclude_date=today)
            if hist_avg is not None:
                hist_source = "DB Geçmişi"
                hist_days_count = 1

        diff_pct: Optional[float] = None
        notes: list[str] = []
        if rival is not None:
            if o.tl_per_kg_or_l and rival.tl_per_kg_or_l:
                diff_pct = round((o.tl_per_kg_or_l - rival.tl_per_kg_or_l) / rival.tl_per_kg_or_l * 100.0, 1)
            elif o.gram_or_ml and rival.gram_or_ml and o.gram_or_ml == rival.gram_or_ml:
                diff_pct = round((o.effective_unit_price - rival.effective_unit_price) / rival.effective_unit_price * 100.0, 1)
            else:
                t_pack = max(1, extract_pack_count(o.product_name))
                c_pack = max(1, extract_pack_count(rival.product_name))
                o_unit = o.effective_unit_price / t_pack
                r_unit = rival.effective_unit_price / c_pack
                diff_pct = round((o_unit - r_unit) / r_unit * 100.0, 1)

            if rival_overall is not None and rival_overall is not rival:
                notes.append(f"Ayrıca {rival_overall.market} puan/çoklu kampanyada ({rival_overall.effective_unit_price:.2f} TL)")

            # Cash-vs-Points tie-breaker
            if o.condition_type == ConditionType.POINTS_CASHBACK and rival.condition_type == ConditionType.CASH_SINGLE:
                if diff_pct >= -5.0:
                    notes.append(f"Rakipte tekli peşin neredeyse aynı/ucuz ({rival.market})")
            if o.condition_type == ConditionType.MULTI_BUY and rival.condition_type == ConditionType.CASH_SINGLE:
                if diff_pct >= -5.0:
                    notes.append(f"Rakipte tekli peşin çoklu alım olmadan {rival.effective_unit_price:.2f} TL")

        if hist_avg and hist_avg > 0 and o.tl_per_kg_or_l:
            hist_diff_pct = round((o.tl_per_kg_or_l - hist_avg) / hist_avg * 100.0, 1)
            if hist_days_count >= 2:
                if hist_diff_pct <= -25.0:
                    is_historic_low = True
                elif (
                    hist_span_days >= 14
                    and hist_min is not None
                    and o.tl_per_kg_or_l <= hist_min * 1.02
                    and hist_diff_pct <= -15.0
                ):
                    is_historic_low = True
            if abs(hist_diff_pct) >= 1.0:
                notes.append(f"Geçmiş ort. farkı: {hist_diff_pct:+.1f}%")
        elif (
            hist_stats is not None
            and o.tl_per_kg_or_l is None
            and hist_stats.get("avg_unit_price")
            and float(hist_stats["avg_unit_price"]) > 0
        ):
            unit_avg = float(hist_stats["avg_unit_price"])
            hist_diff_pct = round((o.effective_unit_price - unit_avg) / unit_avg * 100.0, 1)
            if abs(hist_diff_pct) >= 1.0:
                notes.append(f"Geçmiş ort. farkı: {hist_diff_pct:+.1f}%")

        # Determine Tier (strict >= 30% rule for active EXTREME deals; 10-29.9% -> YETERSIZ)
        if o.is_snack_baseline and diff_pct is None:
            continue  # Pure regular-price baseline item with no rival data

        eff_disc = _effective_promo_discount_pct(o)
        if diff_pct is not None:
            if (
                o.condition_type == ConditionType.POINTS_CASHBACK
                and rival
                and rival.condition_type == ConditionType.CASH_SINGLE
                and diff_pct >= -5.0
            ):
                tier = "ZAYIF"
            elif diff_pct <= -extreme_pct:
                tier = "EXTREME"
            elif diff_pct <= -normal_pct:
                tier = "YETERSIZ"
            else:
                tier = "ZAYIF"
        else:
            # No rival found
            if eff_disc is not None and eff_disc >= extreme_pct:
                tier = "EXTREME"
                if o.discount_pct_own is not None and o.discount_pct_own >= extreme_pct:
                    notes.append("Kendi İndirimi — Rakip Doğrulanamadı")
                else:
                    notes.append(f"Çoklu/İade İndirimi (-%{eff_disc:.0f}) — Rakip Doğrulanamadı")
            elif eff_disc is not None and eff_disc >= normal_pct:
                tier = "YETERSIZ"
                if o.discount_pct_own is not None and o.discount_pct_own >= normal_pct:
                    notes.append("Kendi İndirimi (<%30) — Rakip Doğrulanamadı")
                else:
                    notes.append(f"Çoklu/İade İndirimi (-%{eff_disc:.0f}, <%30) — Rakip Doğrulanamadı")
            else:
                tier = "KARSILASTIRILAMADI"

        # Suspicious/antique BİM marketfiyati.org.tr target guard
        demoted_to_other = False
        if (
            o.status != OfferStatus.UPCOMING
            and o.market == "BİM"
            and o.source.startswith("marketfiyati.org.tr")
        ):
            corroborated = bool(o.normalized_key and o.normalized_key in bim_corroborated_keys)
            if not corroborated and (
                not _is_bim_ultra_mainstream(o) or (diff_pct is not None and diff_pct <= -35.0)
            ):
                if not o.is_snack_baseline or tier in ("EXTREME", "YETERSIZ"):
                    tier = "OTHER"
                    demoted_to_other = True
                    notes.append("BİM marketfiyati fiyatı eski/stoksuz olabilir — mağaza stoğu doğrulanmalı")

        # Hot Aktüel launch-day sell-out guard (past valid_from < today)
        if o.status != OfferStatus.UPCOMING and _is_expired_hot_aktuel(
            o, ref_today, diff_pct=diff_pct, tier=tier
        ):
            tier = "OTHER"
            demoted_to_other = True
            notes.append(
                f"Aktüel satış günü geçti ({o.valid_from.strftime('%d.%m')}) — iyi indirimler genelde ilk gün tükenir"
            )

        if o.extreme_only and tier != "EXTREME":
            continue
        if o.extreme_only and tier == "EXTREME":
            notes.append("Antep Fıstığı (Yalnızca Extreme+ kuralı)")

        interest_score, interest_tag = _classify_snack_interest(o)
        rival_pack_count, rival_pack_label, rival_equiv_price = _build_rival_pack_info(o, rival)

        ev = EvaluatedOffer(
            offer=o,
            tier=tier,
            cheapest_rival_market=rival.market if rival else None,
            cheapest_rival_product=rival.product_name if rival else None,
            cheapest_rival_unit_price=rival.effective_unit_price if rival else None,
            cheapest_rival_tl_per_kg=rival.tl_per_kg_or_l if rival else None,
            cheapest_rival_condition=rival.condition_type if rival else None,
            cheapest_rival_pack_count=rival_pack_count,
            cheapest_rival_pack_label=rival_pack_label,
            cheapest_rival_equiv_price=rival_equiv_price,
            diff_pct=diff_pct,
            history_avg_tl_per_kg=hist_avg,
            history_min_tl_per_kg=hist_min,
            history_diff_pct=hist_diff_pct,
            is_historic_low=is_historic_low,
            history_source=hist_source,
            note=" · ".join(notes),
        )

        if o.status == OfferStatus.UPCOMING:
            if diff_pct is not None:
                if (
                    o.condition_type == ConditionType.POINTS_CASHBACK
                    and rival
                    and rival.condition_type == ConditionType.CASH_SINGLE
                    and diff_pct >= -5.0
                ):
                    ev.upcoming_verdict = "FAHİŞ / BEKLEME"
                elif diff_pct <= -extreme_pct:
                    ev.upcoming_verdict = "BEKLE (EXTREME)"
                elif diff_pct <= -normal_pct:
                    ev.upcoming_verdict = "BEKLE (İNDİRİMLİ)"
                elif diff_pct <= UPCOMING_REASONABLE_MAX_DIFF_PCT:
                    ev.upcoming_verdict = "MAKUL · TAKİP ET"
                else:
                    ev.upcoming_verdict = "FAHİŞ / BEKLEME"
            else:
                if tier == "EXTREME":
                    ev.upcoming_verdict = "BEKLE (EXTREME)"
                elif tier == "YETERSIZ":
                    ev.upcoming_verdict = "BEKLE (İNDİRİMLİ)"
                elif interest_score >= 1:
                    ev.upcoming_verdict = "İLGİ ÇEKİCİ · TAKİP ET"
                else:
                    ev.upcoming_verdict = "TAKİP ET"

            if interest_score >= 1 and ev.upcoming_verdict != "FAHİŞ / BEKLEME":
                ev.interest_tag = interest_tag
            upcoming_scored.append((interest_score, ev))
        else:
            # Skip non-discounted baselines from deal report unless they are genuinely cheaper than a rival
            if o.is_snack_baseline and tier not in ("EXTREME", "YETERSIZ") and not demoted_to_other:
                continue
            if _is_featured_candidate(ev, interest_score, extreme_pct):
                ev.is_featured = True
                ev.interest_tag = interest_tag
                featured_scored.append((interest_score, ev))
            evaluated_active.append(ev)

    def sort_key(ev: EvaluatedOffer) -> float:
        if ev.diff_pct is not None:
            return ev.diff_pct
        return -(_effective_promo_discount_pct(ev.offer) or 0.0)

    def featured_sort_key(item: tuple[int, EvaluatedOffer]) -> tuple[float, float]:
        score, ev = item
        eff_mag = abs(ev.diff_pct) if ev.diff_pct is not None else (_effective_promo_discount_pct(ev.offer) or 0.0)
        verified_bonus = 5.0 if ev.diff_pct is not None else 0.0
        return (-(eff_mag + verified_bonus + score * 2.0), ev.offer.effective_unit_price)

    verdict_rank = {
        "BEKLE (EXTREME)": 0,
        "BEKLE (İNDİRİMLİ)": 1,
        "İLGİ ÇEKİCİ · TAKİP ET": 2,
        "MAKUL · TAKİP ET": 3,
        "TAKİP ET": 4,
        "FAHİŞ / BEKLEME": 5,
    }

    def upcoming_sort_key(item: tuple[int, EvaluatedOffer]) -> tuple[int, float, int]:
        score, ev = item
        rank = verdict_rank.get(ev.upcoming_verdict, 4)
        metric = ev.diff_pct if ev.diff_pct is not None else -(_effective_promo_discount_pct(ev.offer) or 0.0)
        return (rank, metric, -score)

    return {
        "featured": [ev for _, ev in sorted(featured_scored, key=featured_sort_key)],
        "ending_today": sorted(
            [e for e in evaluated_active if e.offer.status == OfferStatus.ENDING_TODAY and e.tier == "EXTREME"],
            key=sort_key,
        ),
        "extreme": sorted([e for e in evaluated_active if e.tier == "EXTREME"], key=sort_key),
        "yetersiz": sorted([e for e in evaluated_active if e.tier == "YETERSIZ"], key=sort_key),
        "normal": [],
        "zayif": sorted([e for e in evaluated_active if e.tier == "ZAYIF"], key=lambda x: -(x.diff_pct or 0.0)),
        "karsilastirilamadi": [e for e in evaluated_active if e.tier in ("KARSILASTIRILAMADI", "OTHER")],
        "upcoming": [ev for _, ev in sorted(upcoming_scored, key=upcoming_sort_key)],
    }
