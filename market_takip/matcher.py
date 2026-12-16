from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

from .db import MarketDB
from .models import ConditionType, EvaluatedOffer, Offer, OfferStatus
from .normalizer import ascii_fold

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
    "tadelle",
    "mars",
    "bounty",
    "canga",
    "luppo",
    "bonte",
    "cipso",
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


def _core_tokens(offer: Offer) -> set[str]:
    text = ascii_fold(f"{offer.brand} {offer.product_name}")
    text = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:x\s*\d+(?:[.,]\d+)?\s*)?(?:kg|gr|g|ml|lt|l|li|lu)\b", " ", text)
    toks = {t for t in re.findall(r"[a-z0-9]+", text) if len(t) > 1 and t not in NOISE_TOKENS}
    return toks


def _find_rivals(target: Offer, active_pool: list[Offer]) -> tuple[Optional[Offer], Optional[Offer]]:
    """Return (cheapest_overall_rival, cheapest_cash_single_rival)."""
    target_brand = ascii_fold(target.brand).strip()
    target_tokens = _core_tokens(target)
    best_overall: Optional[Offer] = None
    best_overall_metric: Optional[float] = None
    best_cash: Optional[Offer] = None
    best_cash_metric: Optional[float] = None

    for cand in active_pool:
        if cand.market == target.market:
            continue
        if cand.unit_kind != target.unit_kind:
            continue

        matched = cand.normalized_key == target.normalized_key
        if not matched:
            cand_tokens = _core_tokens(cand)
            common = target_tokens & cand_tokens
            brand_ok = (not target_brand) or (target_brand in ascii_fold(f"{cand.brand} {cand.product_name}"))
            if brand_ok and (
                (len(common) >= 2 and (len(common) / max(1, min(len(target_tokens), len(cand_tokens)))) >= 0.6)
                or (
                    len(common) == 1
                    and min(len(target_tokens), len(cand_tokens)) == 1
                    and next(iter(common)) in DISTINCTIVE_LINE_TOKENS
                )
            ):
                matched = True

        if not matched:
            continue

        if target.gram_or_ml and cand.gram_or_ml:
            min_w = min(target.gram_or_ml, cand.gram_or_ml)
            max_w = max(target.gram_or_ml, cand.gram_or_ml)
            if min_w > 0 and (max_w / min_w) > 8.0:
                continue

        if target.tl_per_kg_or_l and cand.tl_per_kg_or_l:
            metric = cand.tl_per_kg_or_l
        elif target.gram_or_ml and cand.gram_or_ml and target.gram_or_ml == cand.gram_or_ml:
            metric = cand.effective_unit_price
        elif not target.gram_or_ml and not cand.gram_or_ml:
            metric = cand.effective_unit_price
        else:
            continue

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
        if o.market == "Akakçe (Web)":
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
