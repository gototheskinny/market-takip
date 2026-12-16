from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import EvaluatedOffer, MarketRunResult


def _serialize_offer(ev: EvaluatedOffer, idx: int) -> dict[str, Any]:
    o = ev.offer
    return {
        "id": f"{idx}:{o.market}:{o.normalized_key}:{o.condition_type.value}",
        "market": o.market,
        "source": o.source,
        "product_name": o.product_name,
        "brand": o.brand,
        "effective_unit_price": o.effective_unit_price,
        "checkout_price": o.checkout_price,
        "regular_price": o.regular_price,
        "gram_or_ml": o.gram_or_ml,
        "unit_kind": o.unit_kind,
        "tl_per_kg_or_l": o.tl_per_kg_or_l,
        "discount_pct_own": o.discount_pct_own,
        "condition_type": o.condition_type.value,
        "condition_label_tr": o.condition_label_tr,
        "condition_text": o.condition_text,
        "status": o.status.value,
        "valid_from": o.valid_from.isoformat() if o.valid_from else None,
        "valid_to": o.valid_to.isoformat() if o.valid_to else None,
        "url": o.url,
        "cheapest_rival_market": ev.cheapest_rival_market,
        "cheapest_rival_unit_price": ev.cheapest_rival_unit_price,
        "cheapest_rival_tl_per_kg": ev.cheapest_rival_tl_per_kg,
        "diff_pct": ev.diff_pct,
        "note": ev.note,
        "upcoming_verdict": ev.upcoming_verdict,
        "tier": ev.tier,
    }


def export_web_data(
    run_results: list[MarketRunResult],
    evaluated: dict[str, list[EvaluatedOffer]],
    vision_stats: dict[str, Any],
    cfg: dict[str, Any],
    output_path: Path,
    extra_filtered: dict[str, int] | None = None,
    a101_app_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export static secret-free JSON snapshot for the GitHub Pages PWA / Android WebView."""
    now = datetime.now()
    loc = cfg.get("location", {})
    city = loc.get("city", "Çankırı")
    district = loc.get("district", "Merkez")

    total_filtered: dict[str, int] = {}
    markets_out: list[dict[str, Any]] = []
    for r in run_results:
        markets_out.append(
            {
                "market": r.market,
                "source": r.source,
                "status": r.status,
                "raw_count": r.raw_count,
                "kept_count": r.kept_count,
                "duration_sec": round(r.duration_sec, 1),
                "note": r.note,
            }
        )
        for k, v in r.filtered_counts.items():
            total_filtered[k] = total_filtered.get(k, 0) + v
    if extra_filtered:
        for k, v in extra_filtered.items():
            total_filtered[k] = total_filtered.get(k, 0) + v

    ending_today = evaluated.get("ending_today", [])
    extreme = evaluated.get("extreme", [])
    normal = evaluated.get("normal", [])
    upcoming = evaluated.get("upcoming", [])
    other = evaluated.get("karsilastirilamadi", [])[:50]
    zayif = evaluated.get("zayif", [])

    payload: dict[str, Any] = {
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_label": now.strftime("%d.%m.%Y %H:%M"),
        "location": f"{city} {district}",
        "counts": {
            "ending_today": len(ending_today),
            "extreme": len(extreme),
            "normal": len(normal),
            "upcoming": len(upcoming),
            "other": len(other),
            "zayif": len(zayif),
        },
        "markets": markets_out,
        "vision": {
            "model": cfg.get("gemini", {}).get("model", "gemini-3.1-flash-lite"),
            "cache_hits": int(vision_stats.get("cache_hits", 0)),
            "api_calls": int(vision_stats.get("api_calls", 0)),
            "errors": int(vision_stats.get("errors", 0)),
            "last_error": str(vision_stats.get("last_error") or "")[:200],
        },
        "a101_app": dict(
            a101_app_stats
            or {
                "status": "SKIPPED",
                "queries_requested": 0,
                "queries_done": 0,
                "offers_found": 0,
                "duration_sec": 0.0,
                "note": "",
            }
        ),
        "filtered": dict(sorted(total_filtered.items())),
        "deals": {
            "ending_today": [_serialize_offer(ev, i) for i, ev in enumerate(ending_today)],
            "extreme": [_serialize_offer(ev, i) for i, ev in enumerate(extreme)],
            "normal": [_serialize_offer(ev, i) for i, ev in enumerate(normal)],
            "upcoming": [_serialize_offer(ev, i) for i, ev in enumerate(upcoming)],
            "other": [_serialize_offer(ev, i) for i, ev in enumerate(other)],
            "zayif": [_serialize_offer(ev, i) for i, ev in enumerate(zayif)],
        },
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload
