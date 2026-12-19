from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

from .db import MarketDB
from .models import ConditionType, EvaluatedOffer, Offer, OfferStatus
from .normalizer import ascii_fold

AGGREGATOR_MARKETS: frozenset[str] = frozenset({"Akakçe (Web)"})
AGGREGATOR_OUTLIER_RATIO = 0.70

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
]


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


def _find_rivals(target: Offer, active_pool: list[Offer]) -> tuple[Optional[Offer], Optional[Offer]]:
    """Return (cheapest_overall_rival, cheapest_cash_single_rival)."""
    target_brand = ascii_fold(target.brand).strip()
    target_tokens = _core_tokens(target)
    retail_matches: list[tuple[float, float, str, Offer]] = []
    aggregator_matches: list[tuple[float, float, str, Offer]] = []

    for cand in active_pool:
        if cand.market == target.market:
            continue
        if cand.unit_kind != target.unit_kind:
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

        if target.tl_per_kg_or_l and cand.tl_per_kg_or_l:
            metric = cand.tl_per_kg_or_l
            ref_metric = target.tl_per_kg_or_l
            mode = "per_kg"
        elif target.gram_or_ml and cand.gram_or_ml and target.gram_or_ml == cand.gram_or_ml:
            metric = cand.effective_unit_price
            ref_metric = target.effective_unit_price
            mode = "unit"
        elif not target.gram_or_ml and not cand.gram_or_ml:
            metric = cand.effective_unit_price
            ref_metric = target.effective_unit_price
            mode = "unit"
        else:
            continue

        entry = (metric, ref_metric, mode, cand)
        if cand.market in AGGREGATOR_MARKETS:
            aggregator_matches.append(entry)
        else:
            retail_matches.append(entry)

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


def evaluate_offers(
    offers: list[Offer],
    cfg: dict[str, Any],
    db: Optional[MarketDB] = None,
    today: Optional[date] = None,
) -> dict[str, list[EvaluatedOffer]]:
    thresholds = cfg.get("thresholds", {})
    extreme_pct = float(thresholds.get("extreme_pct", 30.0))
    normal_pct = float(thresholds.get("normal_pct", 10.0))

    # Active pool excludes pure UPCOMING deals so upcoming items are judged against today's live market
    active_pool = [o for o in offers if o.status != OfferStatus.UPCOMING]

    evaluated_active: list[EvaluatedOffer] = []
    evaluated_upcoming: list[EvaluatedOffer] = []

    for o in offers:
        if o.market in AGGREGATOR_MARKETS:
            continue
        rival_overall, rival_cash = _find_rivals(o, active_pool)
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

        hist_avg = db.get_history_avg(o.market, o.normalized_key, exclude_date=today) if db else None

        diff_pct: Optional[float] = None
        notes: list[str] = []
        if rival is not None:
            if o.tl_per_kg_or_l and rival.tl_per_kg_or_l:
                diff_pct = round((o.tl_per_kg_or_l - rival.tl_per_kg_or_l) / rival.tl_per_kg_or_l * 100.0, 1)
            else:
                diff_pct = round((o.effective_unit_price - rival.effective_unit_price) / rival.effective_unit_price * 100.0, 1)

            if rival_overall is not None and rival_overall is not rival:
                notes.append(f"Ayrıca {rival_overall.market} puan/çoklu kampanyada ({rival_overall.effective_unit_price:.2f} TL)")

            # Cash-vs-Points tie-breaker
            if o.condition_type == ConditionType.POINTS_CASHBACK and rival.condition_type == ConditionType.CASH_SINGLE:
                if diff_pct >= -5.0:
                    notes.append(f"Rakipte tekli peşin neredeyse aynı/ucuz ({rival.market})")
            if o.condition_type == ConditionType.MULTI_BUY and rival.condition_type == ConditionType.CASH_SINGLE:
                if diff_pct >= -5.0:
                    notes.append(f"Rakipte tekli peşin çoklu alım olmadan {rival.effective_unit_price:.2f} TL")

        if hist_avg and o.tl_per_kg_or_l:
            hist_diff = round((o.tl_per_kg_or_l - hist_avg) / hist_avg * 100.0, 1)
            notes.append(f"Geçmiş ort. farkı: {hist_diff:+.1f}%")

        # Determine Tier
        if o.is_snack_baseline and diff_pct is None:
            continue  # Pure regular-price baseline item with no rival data

        if diff_pct is not None:
            if o.condition_type == ConditionType.POINTS_CASHBACK and rival and rival.condition_type == ConditionType.CASH_SINGLE and diff_pct >= -5.0:
                tier = "ZAYIF"
            elif diff_pct <= -extreme_pct:
                tier = "EXTREME"
            elif diff_pct <= -normal_pct:
                tier = "NORMAL"
            else:
                tier = "ZAYIF"
        else:
            # No rival found
            if o.discount_pct_own is not None and o.discount_pct_own >= extreme_pct:
                tier = "EXTREME"
                notes.append("Kendi İndirimi — Rakip Doğrulanamadı")
            elif o.discount_pct_own is not None and o.discount_pct_own >= normal_pct:
                tier = "NORMAL"
                notes.append("Kendi İndirimi — Rakip Doğrulanamadı")
            elif o.condition_type in (ConditionType.MULTI_BUY, ConditionType.POINTS_CASHBACK):
                tier = "EXTREME"
                notes.append("Çoklu/İade İndirimi — Rakip Doğrulanamadı")
            else:
                tier = "KARSILASTIRILAMADI"

        if o.extreme_only and tier != "EXTREME":
            continue
        if o.extreme_only and tier == "EXTREME":
            notes.append("Antep Fıstığı (Yalnızca Extreme+ kuralı)")

        ev = EvaluatedOffer(
            offer=o,
            tier=tier,
            cheapest_rival_market=rival.market if rival else None,
            cheapest_rival_product=rival.product_name if rival else None,
            cheapest_rival_unit_price=rival.effective_unit_price if rival else None,
            cheapest_rival_tl_per_kg=rival.tl_per_kg_or_l if rival else None,
            cheapest_rival_condition=rival.condition_type if rival else None,
            diff_pct=diff_pct,
            history_avg_tl_per_kg=hist_avg,
            note=" · ".join(notes),
        )

        if o.status == OfferStatus.UPCOMING:
            if tier in ("EXTREME", "NORMAL"):
                ev.upcoming_verdict = f"BEKLE ({tier})"
            elif tier == "ZAYIF":
                ev.upcoming_verdict = "BEKLEME (Bugün Daha Ucuz/Aynı)"
            else:
                ev.upcoming_verdict = "TAKİP ET"
            evaluated_upcoming.append(ev)
        else:
            # Skip non-discounted baselines from deal report unless they are genuinely cheaper than a rival
            if o.is_snack_baseline and tier not in ("EXTREME", "NORMAL"):
                continue
            evaluated_active.append(ev)

    sort_key = lambda x: (x.diff_pct if x.diff_pct is not None else -(x.offer.discount_pct_own or 0.0))
    return {
        "ending_today": sorted([e for e in evaluated_active if e.offer.status == OfferStatus.ENDING_TODAY and e.tier in ("EXTREME", "NORMAL")], key=sort_key),
        "extreme": sorted([e for e in evaluated_active if e.tier == "EXTREME"], key=sort_key),
        "normal": sorted([e for e in evaluated_active if e.tier == "NORMAL"], key=sort_key),
        "zayif": sorted([e for e in evaluated_active if e.tier == "ZAYIF"], key=lambda x: -(x.diff_pct or 0.0)),
        "karsilastirilamadi": [e for e in evaluated_active if e.tier == "KARSILASTIRILAMADI"],
        "upcoming": sorted(evaluated_upcoming, key=sort_key),
    }
