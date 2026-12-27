from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .filters import load_user_blocklist
from .models import EvaluatedOffer, GetirCampaign, MarketRunResult
from .normalizer import sanitize_public_address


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
        "cheapest_rival_pack_count": int(getattr(ev, "cheapest_rival_pack_count", 1) or 1),
        "cheapest_rival_pack_label": str(getattr(ev, "cheapest_rival_pack_label", "") or ""),
        "cheapest_rival_equiv_price": getattr(ev, "cheapest_rival_equiv_price", None),
        "diff_pct": ev.diff_pct,
        "history_avg_tl_per_kg": ev.history_avg_tl_per_kg,
        "history_min_tl_per_kg": getattr(ev, "history_min_tl_per_kg", None),
        "history_diff_pct": getattr(ev, "history_diff_pct", None),
        "is_historic_low": bool(getattr(ev, "is_historic_low", False)),
        "history_source": str(getattr(ev, "history_source", "") or ""),
        "note": ev.note,
        "upcoming_verdict": ev.upcoming_verdict,
        "tier": ev.tier,
        "is_featured": bool(getattr(ev, "is_featured", False)),
        "interest_tag": str(getattr(ev, "interest_tag", "") or ""),
    }


def _serialize_campaign(c: GetirCampaign, address_fallback: str = "Çankırı Merkez") -> dict[str, Any]:
    svc = getattr(c, "service", "getir") or "getir"
    return {
        "service": svc,
        "market": "GetirBüyük" if svc == "getirbuyuk" else "Getir",
        "title": c.title,
        "kind": c.kind,
        "free_delivery": c.free_delivery,
        "min_basket": c.min_basket,
        "discount_tl": c.discount_tl,
        "discount_pct": c.discount_pct,
        "condition": c.condition,
        "valid_text": c.valid_text,
        "address": sanitize_public_address(c.address, fallback=address_fallback),
        "delivery_eta": c.delivery_eta,
        "source": c.source,
    }


def _sanitize_getir_app_stats(stats: dict[str, Any], address_fallback: str) -> dict[str, Any]:
    out = dict(stats)
    if "address" in out:
        out["address"] = sanitize_public_address(str(out.get("address") or ""), fallback=address_fallback)
    raw_services = out.get("services")
    if isinstance(raw_services, dict):
        clean_services: dict[str, Any] = {}
        for svc_key, svc_val in raw_services.items():
            if isinstance(svc_val, dict):
                svc_copy = dict(svc_val)
                if "address" in svc_copy:
                    svc_copy["address"] = sanitize_public_address(
                        str(svc_copy.get("address") or ""),
                        fallback=address_fallback,
                    )
                clean_services[svc_key] = svc_copy
            else:
                clean_services[svc_key] = svc_val
        out["services"] = clean_services
    return out


def export_web_data(
    run_results: list[MarketRunResult],
    evaluated: dict[str, list[EvaluatedOffer]],
    vision_stats: dict[str, Any],
    cfg: dict[str, Any],
    output_path: Path,
    extra_filtered: dict[str, int] | None = None,
    a101_app_stats: dict[str, Any] | None = None,
    getir_app_stats: dict[str, Any] | None = None,
    getir_campaigns: list[GetirCampaign] | None = None,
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

    featured = evaluated.get("featured", [])
    ending_today = evaluated.get("ending_today", [])
    extreme = evaluated.get("extreme", [])
    yetersiz = evaluated.get("yetersiz", [])
    normal = evaluated.get("normal", [])
    upcoming = evaluated.get("upcoming", [])
    other = evaluated.get("karsilastirilamadi", [])[:50]
    zayif = evaluated.get("zayif", [])

    payload: dict[str, Any] = {
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_label": now.strftime("%d.%m.%Y %H:%M"),
        "location": f"{city} {district}",
        "counts": {
            "featured": len(featured),
            "ending_today": len(ending_today),
            "extreme": len(extreme),
            "yetersiz": len(yetersiz),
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
        "getir_app": _sanitize_getir_app_stats(
            getir_app_stats
            or {
                "status": "SKIPPED",
                "queries_requested": 0,
                "queries_done": 0,
                "offers_found": 0,
                "duration_sec": 0.0,
                "address": "",
                "delivery_eta": "",
                "campaigns_count": 0,
                "note": "",
            },
            address_fallback=f"{city} {district}",
        ),
        "getir_campaigns": [_serialize_campaign(c, address_fallback=f"{city} {district}") for c in (getir_campaigns or [])],
        "user_blocklist": load_user_blocklist(cfg.get("_project_root")),
        "filtered": dict(sorted(total_filtered.items())),
        "deals": {
            "featured": [_serialize_offer(ev, i) for i, ev in enumerate(featured)],
            "ending_today": [_serialize_offer(ev, i) for i, ev in enumerate(ending_today)],
            "extreme": [_serialize_offer(ev, i) for i, ev in enumerate(extreme)],
            "yetersiz": [_serialize_offer(ev, i) for i, ev in enumerate(yetersiz)],
            "normal": [_serialize_offer(ev, i) for i, ev in enumerate(normal)],
            "upcoming": [_serialize_offer(ev, i) for i, ev in enumerate(upcoming)],
            "other": [_serialize_offer(ev, i) for i, ev in enumerate(other)],
            "zayif": [_serialize_offer(ev, i) for i, ev in enumerate(zayif)],
        },
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload
