from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import load_config
from .connectors.a101 import run_a101
from .connectors.a101_app import (
    A101_APP_QUERY_LABEL,
    _app_cfg,
    search_a101_app_for_queries,
)
from .connectors.getir_app import (
    GETIR_APP_QUERY_LABEL,
    _app_cfg as _getir_cfg,
    _get_gemini_api_key,
    configured_getir_services,
    fetch_getir_campaigns,
    filter_getir_campaigns,
    getir_service_meta,
    search_getir_app_bundle,
)
from .connectors.akakce import is_valid_akakce_offer, search_akakce_for_queries
from .connectors.base import PoliteHttpClient
from .connectors.bim import run_bim
from .connectors.indirimcipanda import run_indirimcipanda
from .connectors.marketfiyati import run_marketfiyati, search_marketfiyati_for_queries
from .connectors.migros import (
    load_migros_snapshot,
    run_migros,
    run_migros_hemen,
    save_migros_snapshot,
    search_migros_for_queries,
)
from .connectors.sok import run_sok
from .connectors.yunus import (
    build_yunus_query,
    load_yunus_snapshot,
    run_yunus,
    save_yunus_snapshot,
    search_yunus_for_queries,
)
from .db import MarketDB
from .filters import SnackFilter
from .matcher import evaluate_offers
from .models import MarketRunResult
from .normalizer import ascii_fold, sanitize_public_address
from .notifier import send_extreme_notifications
from .reporter import generate_markdown_report
from .vision import PosterVisionExtractor
from .web_exporter import export_web_data


def _build_priority_deals(evaluated: dict[str, list[Any]]) -> list[Any]:
    return (
        list(evaluated.get("ending_today", []))
        + list(evaluated.get("extreme", []))
        + list(evaluated.get("normal", []))
        + list(evaluated.get("upcoming", []))
        + list(evaluated.get("karsilastirilamadi", []))
    )


def _call_akakce_search(
    queries: list[str],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    today: Any,
    history_out: list[dict[str, Any]],
) -> tuple[list[Any], list[tuple[str, int]]]:
    try:
        return search_akakce_for_queries(
            queries,
            http_client,
            snack_filter,
            today=today,
            history_out=history_out,
        )
    except TypeError:
        return search_akakce_for_queries(queries, http_client, snack_filter, today=today)


def _save_akakce_history(db: MarketDB, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    save_fn = getattr(db, "save_external_price_history", None)
    if callable(save_fn):
        return int(save_fn(rows) or 0)
    return 0


def _merge_extra_offers(
    all_offers: list[Any],
    extra_offers: list[Any],
    db: MarketDB,
    cfg: dict[str, Any],
    today: Any,
    evaluated: dict[str, list[Any]],
) -> tuple[list[Any], dict[str, list[Any]], bool]:
    if not extra_offers:
        return all_offers, evaluated, False
    db.upsert_offers(extra_offers, obs_date=today)
    by_id = {
        (o.market, o.normalized_key, o.status.value, o.condition_type.value): o
        for o in all_offers
    }
    changed = False
    for eo in extra_offers:
        eid = (eo.market, eo.normalized_key, eo.status.value, eo.condition_type.value)
        prev = by_id.get(eid)
        if prev is None or eo.effective_unit_price < prev.effective_unit_price:
            by_id[eid] = eo
            changed = True
    if changed:
        all_offers = list(by_id.values())
        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)
    return all_offers, evaluated, changed


def _sanitize_campaigns(campaigns: list[Any], public_loc: str) -> list[Any]:
    for c in campaigns:
        c.address = sanitize_public_address(str(getattr(c, "address", "") or ""), fallback=public_loc)
    return campaigns


def _sanitize_getir_stats_dict(stats: dict[str, Any], public_loc: str) -> dict[str, Any]:
    out = dict(stats)
    if "address" in out:
        out["address"] = sanitize_public_address(str(out.get("address") or ""), fallback=public_loc)
    raw_svcs = out.get("services")
    if isinstance(raw_svcs, dict):
        clean_svcs: dict[str, Any] = {}
        for k, v in raw_svcs.items():
            if isinstance(v, dict):
                sv_copy = dict(v)
                if "address" in sv_copy:
                    sv_copy["address"] = sanitize_public_address(str(sv_copy.get("address") or ""), fallback=public_loc)
                clean_svcs[k] = sv_copy
            else:
                clean_svcs[k] = v
        out["services"] = clean_svcs
    return out


def _synthesize_a101_app_stats(all_offers: list[Any]) -> dict[str, Any] | None:
    app_count = sum(1 for o in all_offers if o.market == "A101" and "(Android)" in (o.source or ""))
    if not app_count:
        return None
    return {
        "status": "CACHED",
        "queries_requested": 0,
        "queries_done": 0,
        "offers_found": app_count,
        "duration_sec": 0.0,
        "note": f"Önbellekte {app_count} A101 uygulama ürünü",
    }


def _synthesize_getir_app_stats(
    all_offers: list[Any],
    getir_campaigns: list[Any],
    gt_services: list[str],
    public_loc: str,
) -> dict[str, Any] | None:
    services_out: dict[str, dict[str, Any]] = {}
    for svc in gt_services:
        meta = getir_service_meta(svc)
        market_name = meta["market"]
        svc_camps = [c for c in getir_campaigns if (getattr(c, "service", "getir") or "getir") == svc]
        svc_offers = sum(1 for o in all_offers if o.market == market_name)
        if not svc_camps and not svc_offers:
            continue
        raw_addr = next((c.address for c in svc_camps if getattr(c, "address", "")), "")
        eta = next((c.delivery_eta for c in svc_camps if getattr(c, "delivery_eta", "")), "")
        addr = sanitize_public_address(raw_addr, fallback=public_loc) if raw_addr else public_loc
        services_out[svc] = {
            "service": svc,
            "market": market_name,
            "status": "CACHED",
            "queries_requested": 0,
            "queries_done": 0,
            "offers_found": svc_offers,
            "duration_sec": 0.0,
            "address": addr,
            "delivery_eta": eta,
            "campaigns_count": len(svc_camps),
            "unavailable_reason": "",
            "note": f"Önbellekte {svc_offers} ürün, {len(svc_camps)} kampanya",
        }
    if not services_out:
        return None
    primary = services_out.get("getir") or next(iter(services_out.values()))
    return {
        "status": "CACHED",
        "queries_requested": 0,
        "queries_done": 0,
        "offers_found": sum(s["offers_found"] for s in services_out.values()),
        "duration_sec": 0.0,
        "address": str(primary.get("address") or ""),
        "delivery_eta": str(primary.get("delivery_eta") or ""),
        "campaigns_count": sum(s["campaigns_count"] for s in services_out.values()),
        "note": " | ".join(f"{s['market']}: {s['note']}" for s in services_out.values() if s.get("note")),
        "services": services_out,
    }


def _enrich_cached_a101_stats(
    saved: dict[str, Any] | None,
    all_offers: list[Any],
    cache_note: str,
) -> dict[str, Any]:
    if saved:
        out = dict(saved)
        out["status"] = "CACHED"
        prev_note = str(saved.get("note") or "").strip()
        out["note"] = f"{cache_note} ({prev_note})" if prev_note else cache_note
        return out
    synth = _synthesize_a101_app_stats(all_offers)
    if synth:
        prev_note = str(synth.get("note") or "").strip()
        synth["note"] = f"{cache_note} ({prev_note})" if prev_note else cache_note
        return synth
    return {
        "status": "CACHED",
        "queries_requested": 0,
        "queries_done": 0,
        "offers_found": 0,
        "duration_sec": 0.0,
        "note": cache_note,
    }


def _enrich_cached_getir_stats(
    saved: dict[str, Any] | None,
    all_offers: list[Any],
    getir_campaigns: list[Any],
    gt_services: list[str],
    public_loc: str,
    cache_note: str,
) -> dict[str, Any]:
    base = (
        _sanitize_getir_stats_dict(saved, public_loc)
        if saved
        else _synthesize_getir_app_stats(all_offers, getir_campaigns, gt_services, public_loc)
    )
    if base:
        out = dict(base)
        out["status"] = "CACHED"
        svcs = out.get("services")
        if isinstance(svcs, dict):
            updated_svcs: dict[str, Any] = {}
            for sk, sv in svcs.items():
                if isinstance(sv, dict):
                    sv_copy = dict(sv)
                    if sv_copy.get("status") == "OK":
                        sv_copy["status"] = "CACHED"
                    updated_svcs[sk] = sv_copy
                else:
                    updated_svcs[sk] = sv
            out["services"] = updated_svcs
        prev_note = str(base.get("note") or "").strip()
        out["note"] = f"{cache_note} ({prev_note})" if prev_note else cache_note
        return out
    return {
        "status": "CACHED",
        "queries_requested": 0,
        "queries_done": 0,
        "offers_found": 0,
        "duration_sec": 0.0,
        "address": "",
        "delivery_eta": "",
        "campaigns_count": 0,
        "note": cache_note,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Çankırı Merkez Atıştırmalık Fırsat Takipçisi")
    parser.add_argument("--markets", default="all", help="all veya virgülle ayrılmış: bim,indirimcipanda,yunus,migros,migros_hemen,marketfiyati,sok,a101")
    parser.add_argument("--no-browser", action="store_true", help="Sadece hızlı HTTP kaynaklarını çalıştır (Playwright'ı atla)")
    parser.add_argument("--no-vision", action="store_true", help="Gemini Vision afiş okumasını atla")
    parser.add_argument("--report-only", action="store_true", help="Veri çekmeden mevcut SQLite verisinden rapor üret")
    parser.add_argument("--force-brochures", action="store_true", help="Broşür HTML önbelleğini yoksayıp yeniden çek")
    parser.add_argument("--no-yunus-verify", action="store_true", help="Öne çıkan ürünler için Yunus hedefli aramasını atla")
    parser.add_argument("--no-verify", action="store_true", help="Öne çıkan ürünler için 3'lü dış fiyat doğrulamasını atla")
    parser.add_argument("--no-a101-app", action="store_true", help="Öne çıkan fırsatlar için Android A101 uygulaması doğrulamasını atla")
    parser.add_argument("--a101-only", action="store_true", help="Yalnızca Android A101 uygulaması doğrulamasını çalıştır ve veriyi güncelle")
    parser.add_argument("--no-getir-app", action="store_true", help="Öne çıkan fırsatlar için Android Getir uygulaması doğrulamasını atla")
    parser.add_argument("--getir-only", action="store_true", help="Yalnızca Android Getir uygulaması doğrulamasını çalıştır ve veriyi güncelle")
    parser.add_argument("--notify", action="store_true", help="Yeni Extreme fırsatlar için push/Telegram bildirimi gönder")
    parser.add_argument("--max-posters", type=int, default=None, help="Tek çalıştırmada okunacak maksimum yeni afiş sayısı")
    parser.add_argument("--config", default=None, help="config.yaml dosya yolu")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.max_posters is not None:
        cfg.setdefault("gemini", {})["max_posters_per_run"] = args.max_posters

    root = Path(cfg["_project_root"])
    db = MarketDB(root / "data" / "market_takip.db")
    snack_filter = SnackFilter(cfg)
    http_client = PoliteHttpClient(cfg)
    today = datetime.now().date()
    t_total = time.monotonic()

    run_results: list[MarketRunResult] = []
    vision_stats: dict[str, Any] = {"cache_hits": 0, "api_calls": 0, "skipped_no_key": 0, "errors": 0}
    a101_app_stats: dict[str, Any] = {
        "status": "SKIPPED",
        "queries_requested": 0,
        "queries_done": 0,
        "offers_found": 0,
        "duration_sec": 0.0,
        "note": "",
    }
    getir_app_stats: dict[str, Any] = {
        "status": "SKIPPED",
        "queries_requested": 0,
        "queries_done": 0,
        "offers_found": 0,
        "duration_sec": 0.0,
        "address": "",
        "delivery_eta": "",
        "campaigns_count": 0,
        "note": "",
    }
    getir_campaigns: list[Any] = _sanitize_campaigns(
        filter_getir_campaigns(db.load_getir_campaigns(max_age_hours=24), snack_filter),
        f"{cfg.get('location', {}).get('city', 'Çankırı')} {cfg.get('location', {}).get('district', 'Merkez')}".strip() or "Çankırı Merkez",
    )
    public_loc = (
        f"{cfg.get('location', {}).get('city', 'Çankırı')} {cfg.get('location', {}).get('district', 'Merkez')}".strip()
        or "Çankırı Merkez"
    )
    getir_services_stats: dict[str, dict[str, Any]] = {}
    yunus_ok = True
    yunus_snapshot_path = root / "data" / "yunus_snapshot.json"
    yunus_live_res: MarketRunResult | None = None
    yn_extra_offers: list[Any] = []
    yn_checked: list[tuple[str, int]] = []
    migros_snapshot_path = root / "data" / "migros_snapshot.json"
    migros_sanal_ok = False
    migros_hemen_ok = False
    migros_sanal_live_res: MarketRunResult | None = None
    migros_hemen_live_res: MarketRunResult | None = None
    migros_extra_offers: list[Any] = []
    migros_checked: list[tuple[str, int]] = []
    migros_snap_cache: dict[str, Any] | None = None
    migros_snap_loaded = False
    precomputed_blocks: list[tuple[int, list[MarketRunResult]]] = []
    run_all = False

    try:
        db.clear_stale_offers(today)

        if not args.report_only and not args.a101_only and not args.getir_only:
            selected = {m.strip().lower() for m in args.markets.split(",")}
            run_all = "all" in selected

            brochure_hours = int(cfg.get("cache", {}).get("brochure_cache_hours", 20))
            cached_brochures = {} if args.force_brochures else db.load_cached_brochures(max_age_hours=brochure_hours)

            tasks: list[tuple[int, str, str, Callable[[], Any]]] = []
            if run_all or "bim" in selected:
                tasks.append((1, "bim", "BİM (bim.com.tr)", lambda: run_bim(cfg, http_client, snack_filter, today=today)))
            if run_all or "indirimcipanda" in selected or "tarimkredi" in selected:
                only_slugs = (
                    {"tarim-kredi-kooperatif"}
                    if ("tarimkredi" in selected and not run_all and "indirimcipanda" not in selected)
                    else None
                )
                tasks.append(
                    (
                        2,
                        "indirimcipanda",
                        "Tarım Kredi & Gelecek Broşürler (indirimcipanda.com)",
                        lambda os_slugs=only_slugs: run_indirimcipanda(
                            cfg,
                            http_client,
                            snack_filter,
                            today=today,
                            only_slugs=os_slugs,
                            cached_brochures=cached_brochures,
                        ),
                    )
                )
            if run_all or "yunus" in selected:
                snap_loaded = (
                    load_yunus_snapshot(yunus_snapshot_path, max_age_hours=30, today=today)
                    if os.environ.get("GITHUB_ACTIONS") == "true"
                    else None
                )
                if snap_loaded is not None:
                    snap_res, snap_qs = snap_loaded
                    yunus_ok = False
                    db.upsert_offers(snap_res.offers, obs_date=today)
                    db.log_market_run(snap_res)
                    if snap_qs:
                        db.save_searched_queries("Yunus Online", snap_qs)
                    precomputed_blocks.append((3, [snap_res]))
                    print(f"  [Tamamlandı] Yunus Online ({snap_res.note})", flush=True)
                else:
                    tasks.append((3, "yunus", "Yunus Online (yunusonline.com)", lambda: run_yunus(cfg, http_client, snack_filter, today=today)))

            if run_all or "migros" in selected:
                tasks.append(
                    (
                        5,
                        "migros",
                        "Migros (migros.com.tr)",
                        lambda: run_migros(cfg, snack_filter, today=today, http_client=http_client),
                    )
                )
            if run_all or "migros_hemen" in selected or "migros-hemen" in selected or "hemen" in selected:
                tasks.append(
                    (
                        6,
                        "migros_hemen",
                        "Migros Hemen (migros.com.tr/hemen)",
                        lambda: run_migros_hemen(cfg, snack_filter, today=today, http_client=http_client),
                    )
                )

            if not args.no_browser:
                if run_all or "marketfiyati" in selected:
                    tasks.append((4, "marketfiyati", "Market Fiyatı (Çankırı Merkez)", lambda: run_marketfiyati(cfg, snack_filter, today=today)))
                if run_all or "sok" in selected:
                    tasks.append((7, "sok", "ŞOK (sokmarket.com.tr)", lambda: run_sok(cfg, snack_filter, today=today)))
                if "a101" in selected:
                    tasks.append((8, "a101", "A101 (a101.com.tr)", lambda: run_a101(cfg, snack_filter, today=today)))

            ordered_blocks: list[tuple[int, list[MarketRunResult]]] = list(precomputed_blocks)
            if tasks:
                print(
                    "Paralel tarama başlatılıyor: " + ", ".join(label for _, _, label, _ in tasks),
                    flush=True,
                )
                with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as pool:
                    fut_map = {
                        pool.submit(fn): (order, key, label)
                        for order, key, label, fn in tasks
                    }
                    for fut in as_completed(fut_map):
                        order, key, label = fut_map[fut]
                        out = fut.result()
                        if key == "indirimcipanda":
                            panda_results: list[MarketRunResult] = out
                            all_posters: list[dict[str, Any]] = []
                            for res in panda_results:
                                db.save_brochures(res.scanned_brochures)
                                db.upsert_offers(res.offers, obs_date=today)
                                all_posters.extend(res.pending_posters)

                            if all_posters:
                                extractor = PosterVisionExtractor(cfg, db, snack_filter, http_client)
                                vision_stats = extractor.process_pending(
                                    all_posters,
                                    today=today,
                                    enable_vision=(not args.no_vision),
                                )
                                if vision_stats["offers"]:
                                    db.upsert_offers(vision_stats["offers"], obs_date=today)
                                if vision_stats.get("last_error"):
                                    print(f"  [Vision uyarısı] {vision_stats['last_error']}", flush=True)

                            per_market_vision = vision_stats.get("per_market", {})
                            for res in panda_results:
                                pm = per_market_vision.get(res.market)
                                if pm:
                                    res.kept_count += pm["offers_kept"]
                                    res.raw_count += pm["offers_kept"]
                                    res.note += (
                                        f", Vision: {pm['offers_kept']} ürün "
                                        f"({pm['posters_read']} yeni / {pm['posters_cached']} önbellek afiş)"
                                    )
                                db.log_market_run(res)
                            ordered_blocks.append((order, panda_results))
                            print(f"  [Tamamlandı] {label}", flush=True)
                        else:
                            res = out
                            if key == "yunus":
                                yunus_ok = res.status == "OK"
                                if res.status == "OK" and res.offers:
                                    yunus_live_res = res
                            elif key in ("migros", "migros_hemen"):
                                is_hemen = key == "migros_hemen"
                                if res.status == "OK" and res.offers:
                                    if is_hemen:
                                        migros_hemen_ok = True
                                        migros_hemen_live_res = res
                                    else:
                                        migros_sanal_ok = True
                                        migros_sanal_live_res = res
                                else:
                                    if not migros_snap_loaded:
                                        migros_snap_cache = load_migros_snapshot(
                                            migros_snapshot_path,
                                            max_age_hours=36.0,
                                            today=today,
                                        )
                                        migros_snap_loaded = True
                                    if migros_snap_cache is not None:
                                        snap_sec = migros_snap_cache.get("hemen" if is_hemen else "sanal")
                                        if snap_sec is not None and snap_sec.offers:
                                            res = snap_sec
                                            target_mkt = "Migros Hemen" if is_hemen else "Migros"
                                            snap_extra = [
                                                o
                                                for o in (migros_snap_cache.get("extra_offers") or [])
                                                if o.market == target_mkt
                                            ]
                                            if snap_extra:
                                                db.upsert_offers(snap_extra, obs_date=today)
                                            snap_vqs = migros_snap_cache.get("verified_queries") or []
                                            if snap_vqs:
                                                db.save_searched_queries("Migros", snap_vqs)
                            db.upsert_offers(res.offers, obs_date=today)
                            db.log_market_run(res)
                            ordered_blocks.append((order, [res]))
                            print(f"  [Tamamlandı] {label} ({res.duration_sec:.1f}s)", flush=True)

            if ordered_blocks:
                for _, block in sorted(ordered_blocks, key=lambda x: x[0]):
                    run_results.extend(block)

        if (args.report_only or args.a101_only or args.getir_only) and not run_results:
            run_results = db.load_latest_market_runs()
        elif not args.report_only and not run_all:
            run_results = db.load_latest_market_runs()

        raw_loaded = db.load_all_offers(max_age_hours=36)
        all_offers = []
        pruned_keys: list[tuple[str, str, str, str]] = []
        refilter_counts: dict[str, int] = {}
        for o in raw_loaded:
            if o.market == "Akakçe (Web)" and not is_valid_akakce_offer(o, snack_filter):
                pruned_keys.append((o.market, o.normalized_key, o.status.value, o.condition_type.value))
                refilter_counts["invalid_akakce"] = refilter_counts.get("invalid_akakce", 0) + 1
                continue
            req_snack = o.market in ("Getir", "GetirBüyük") and "(Kampanya)" in (o.source or "")
            keep, reason = snack_filter.evaluate(o.product_name, o.brand, require_snack_keyword=req_snack)
            if not keep:
                pruned_keys.append((o.market, o.normalized_key, o.status.value, o.condition_type.value))
                refilter_counts[reason] = refilter_counts.get(reason, 0) + 1
                continue
            o.extreme_only = reason == "ok_extreme_only"
            all_offers.append(o)
        if pruned_keys:
            db.delete_offers_by_keys(pruned_keys)

        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)
        gt_services = configured_getir_services(cfg)

        # Three-stage verification:
        # Stage 1 (Web parallel) -> re-evaluate -> Stage 2 (Phone sequential: A101 -> Getir -> GetirBüyük) -> Stage 3 (Post-phone web parallel)
        if not args.report_only and (not args.no_verify or args.a101_only or args.getir_only):
            seen_mf: set[str] = set()
            seen_ak: set[str] = set()
            seen_yn: set[str] = set()
            seen_mg: set[str] = set()

            # --- Stage 1: Web verification in parallel ---
            if not args.no_verify and not args.a101_only and not args.getir_only:
                seen_mf = db.load_searched_queries("marketfiyati.org.tr", max_age_hours=24)
                seen_ak = db.load_searched_queries("Akakçe (Web)", max_age_hours=24)
                seen_yn = db.load_searched_queries("Yunus Online", max_age_hours=24)
                seen_mg = db.load_searched_queries("Migros", max_age_hours=24)

                stage1_deals = _build_priority_deals(evaluated)
                mf_queries: list[str] = []
                ak_queries: list[str] = []
                yn_queries: list[str] = []
                mg_queries: list[str] = []
                for e in stage1_deals:
                    q = build_yunus_query(e.offer.brand, e.offer.product_name)
                    if not q:
                        continue
                    if q not in seen_mf and q not in mf_queries and len(mf_queries) < 40:
                        mf_queries.append(q)
                    if q not in seen_ak and q not in ak_queries and len(ak_queries) < 40:
                        ak_queries.append(q)
                    if (
                        not args.no_yunus_verify
                        and yunus_ok
                        and e.offer.market != "Yunus Online"
                        and q not in seen_yn
                        and q not in yn_queries
                        and len(yn_queries) < 30
                    ):
                        yn_queries.append(q)
                    if (
                        (migros_sanal_ok or migros_hemen_ok)
                        and e.offer.market not in ("Migros", "Migros Hemen")
                        and q not in seen_mg
                        and q not in mg_queries
                        and len(mg_queries) < 30
                    ):
                        mg_queries.append(q)

                web_verify_jobs: list[tuple[str, str, Callable[[], tuple[list[Any], list[tuple[str, int]]]]]] = []
                ak_history: list[dict[str, Any]] = []
                if mf_queries:
                    web_verify_jobs.append(
                        (
                            "marketfiyati.org.tr",
                            f"Market Fiyatı ({len(mf_queries)})",
                            lambda qs=mf_queries: search_marketfiyati_for_queries(qs, http_client, snack_filter, cfg, today=today),
                        )
                    )
                if ak_queries:
                    web_verify_jobs.append(
                        (
                            "Akakçe (Web)",
                            f"Akakçe ({len(ak_queries)})",
                            lambda qs=ak_queries, h_out=ak_history: _call_akakce_search(
                                qs, http_client, snack_filter, today=today, history_out=h_out
                            ),
                        )
                    )
                if yn_queries:
                    web_verify_jobs.append(
                        (
                            "Yunus Online",
                            f"Yunus ({len(yn_queries)})",
                            lambda qs=yn_queries: search_yunus_for_queries(qs, http_client, snack_filter, today=today),
                        )
                    )
                if mg_queries:
                    web_verify_jobs.append(
                        (
                            "Migros",
                            f"Migros+Hemen ({len(mg_queries)})",
                            lambda qs=mg_queries: search_migros_for_queries(
                                qs,
                                http_client,
                                snack_filter,
                                today=today,
                                include_hemen=migros_hemen_ok,
                                include_sanal=migros_sanal_ok,
                            ),
                        )
                    )

                if web_verify_jobs:
                    print(
                        "  [Aşama 1 · Web doğrulama] " + " + ".join(lbl for _, lbl, _ in web_verify_jobs) + " çalıştırılıyor...",
                        flush=True,
                    )
                    stage1_offers: list[Any] = []
                    with ThreadPoolExecutor(max_workers=len(web_verify_jobs)) as vpool:
                        vfuts = {vpool.submit(fn): mkey for mkey, _, fn in web_verify_jobs}
                        for vfut in as_completed(vfuts):
                            mkey = vfuts[vfut]
                            v_offers, checked = vfut.result()
                            db.save_searched_queries(mkey, checked)
                            checked_qs = {q for q, _ in checked}
                            if mkey == "marketfiyati.org.tr":
                                seen_mf.update(checked_qs)
                            elif mkey == "Akakçe (Web)":
                                seen_ak.update(checked_qs)
                            elif mkey == "Yunus Online":
                                seen_yn.update(checked_qs)
                                if v_offers:
                                    yn_extra_offers.extend(v_offers)
                                if checked:
                                    yn_checked.extend(checked)
                            elif mkey == "Migros":
                                seen_mg.update(checked_qs)
                                if v_offers:
                                    migros_extra_offers.extend(v_offers)
                                if checked:
                                    migros_checked.extend(checked)
                            if v_offers:
                                stage1_offers.extend(v_offers)

                    hist_saved = _save_akakce_history(db, ak_history)
                    all_offers, evaluated, changed = _merge_extra_offers(
                        all_offers, stage1_offers, db, cfg, today, evaluated
                    )
                    if hist_saved > 0 and not changed:
                        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)

            # --- Stage 2: Phone apps LAST (sequential: A101 -> Getir -> GetirBüyük) ---
            a1cfg = _app_cfg(cfg)
            gtcfg = _getir_cfg(cfg)
            seen_a1 = set() if args.a101_only else db.load_searched_queries(
                A101_APP_QUERY_LABEL,
                max_age_hours=int(a1cfg["cache_hours"]),
            )
            seen_gt_by_svc: dict[str, set[str]] = {
                svc: (
                    set()
                    if args.getir_only
                    else db.load_searched_queries(
                        getir_service_meta(svc)["query_label"],
                        max_age_hours=int(gtcfg["cache_hours"]),
                    )
                )
                for svc in gt_services
            }

            run_a1 = bool(not args.getir_only and a1cfg.get("enabled", True) and (args.a101_only or not args.no_a101_app))
            run_gt = bool(not args.a101_only and gtcfg.get("enabled", True) and (args.getir_only or not args.no_getir_app))

            stage2_deals = _build_priority_deals(evaluated)
            a1_queries: list[str] = []
            a1_queries_raw: list[str] = []
            a1_max_queries = int(a1cfg.get("max_queries", 30))
            gt_queries_by_svc: dict[str, list[str]] = {svc: [] for svc in gt_services}
            gt_queries_raw: list[str] = []
            gt_max_queries = int(gtcfg.get("max_queries", 30))

            for e in stage2_deals:
                q = build_yunus_query(e.offer.brand, e.offer.product_name)
                if not q:
                    continue
                if run_a1:
                    if q not in a1_queries_raw:
                        a1_queries_raw.append(q)
                    if q not in seen_a1 and q not in a1_queries and len(a1_queries) < a1_max_queries:
                        a1_queries.append(q)
                if run_gt:
                    if q not in gt_queries_raw:
                        gt_queries_raw.append(q)
                    for svc in gt_services:
                        svc_qs = gt_queries_by_svc[svc]
                        if q not in seen_gt_by_svc[svc] and q not in svc_qs and len(svc_qs) < gt_max_queries:
                            svc_qs.append(q)

            if run_a1 and not a1_queries:
                if a1_queries_raw:
                    a101_app_stats = _enrich_cached_a101_stats(
                        db.load_app_stats("a101_app", max_age_hours=36),
                        all_offers,
                        f"{len(a1_queries_raw)} sorgu önbellekte",
                    )
                else:
                    a101_app_stats["status"] = "SKIPPED"
                    a101_app_stats["note"] = "Sorgulanacak fırsat yok"
            elif not run_a1:
                if args.getir_only:
                    saved_a1 = db.load_app_stats("a101_app", max_age_hours=36)
                    if saved_a1:
                        a101_app_stats = dict(saved_a1)
                    else:
                        a101_app_stats = _synthesize_a101_app_stats(all_offers) or a101_app_stats
                else:
                    a101_app_stats["status"] = "SKIPPED"
                    a101_app_stats["note"] = (
                        "Ayarlarda devre dışı" if not a1cfg.get("enabled", True) else "--no-a101-app ile atlandı"
                    )

            active_gt_services = [svc for svc in gt_services if gt_queries_by_svc.get(svc) or args.getir_only]
            if run_gt and not active_gt_services:
                if gt_queries_raw:
                    getir_app_stats = _enrich_cached_getir_stats(
                        db.load_app_stats("getir_app", max_age_hours=36),
                        all_offers,
                        getir_campaigns,
                        gt_services,
                        public_loc,
                        f"{len(gt_queries_raw)} sorgu önbellekte",
                    )
                    if isinstance(getir_app_stats.get("services"), dict):
                        getir_services_stats = dict(getir_app_stats["services"])
                else:
                    getir_app_stats["status"] = "SKIPPED"
                    getir_app_stats["note"] = "Sorgulanacak fırsat yok"
            elif not run_gt:
                if args.a101_only:
                    saved_gt = db.load_app_stats("getir_app", max_age_hours=36)
                    if saved_gt:
                        getir_app_stats = _sanitize_getir_stats_dict(saved_gt, public_loc)
                    else:
                        synth_gt = _synthesize_getir_app_stats(all_offers, getir_campaigns, gt_services, public_loc)
                        if synth_gt:
                            getir_app_stats = synth_gt
                    if isinstance(getir_app_stats.get("services"), dict):
                        getir_services_stats = dict(getir_app_stats["services"])
                else:
                    getir_app_stats["status"] = "SKIPPED"
                    getir_app_stats["note"] = (
                        "Ayarlarda devre dışı" if not gtcfg.get("enabled", True) else "--no-getir-app ile atlandı"
                    )

            if (run_a1 and a1_queries) or (run_gt and active_gt_services):
                phone_parts: list[str] = []
                if run_a1 and a1_queries:
                    phone_parts.append(f"A101 ({len(a1_queries)})")
                if run_gt and active_gt_services:
                    for svc in active_gt_services:
                        phone_parts.append(f"{getir_service_meta(svc)['market']} ({len(gt_queries_by_svc.get(svc, []))})")
                print(
                    "  [Aşama 2 · Telefon doğrulama] " + " → ".join(phone_parts) + " çalıştırılıyor...",
                    flush=True,
                )

                stage2_offers: list[Any] = []
                phone_checked_by_label: dict[str, list[tuple[str, int]]] = {}
                phone_campaigns_by_svc: dict[str, list[Any]] = {}
                phone_banners_by_svc: dict[str, list[dict[str, Any]]] = {}
                phone_banner_meta_by_svc: dict[str, dict[str, str]] = {}

                if run_a1 and a1_queries:
                    t0 = time.monotonic()
                    offers_out, checked_out = search_a101_app_for_queries(a1_queries, snack_filter, cfg, today=today)
                    dt = round(time.monotonic() - t0, 1)
                    a101_app_stats["queries_requested"] = len(a1_queries)
                    a101_app_stats["queries_done"] = len(checked_out)
                    a101_app_stats["offers_found"] = len(offers_out)
                    a101_app_stats["duration_sec"] = dt
                    if checked_out:
                        a101_app_stats["status"] = "OK"
                        a101_app_stats["note"] = f"{len(checked_out)}/{len(a1_queries)} sorgu, {len(offers_out)} ürün"
                    else:
                        a101_app_stats["status"] = "ERROR"
                        a101_app_stats["note"] = "Telefon erişilemedi veya sonuç yok"
                    phone_checked_by_label[A101_APP_QUERY_LABEL] = checked_out
                    stage2_offers.extend(offers_out)
                    if a101_app_stats["status"] in ("OK", "ERROR"):
                        db.save_app_stats("a101_app", a101_app_stats)

                if run_gt and active_gt_services:
                    saved_gt_prev = db.load_app_stats("getir_app", max_age_hours=36)
                    prev_svcs = (
                        _sanitize_getir_stats_dict(saved_gt_prev, public_loc).get("services", {})
                        if saved_gt_prev and isinstance(saved_gt_prev.get("services"), dict)
                        else {}
                    )
                    tap_b = args.no_vision or (not _get_gemini_api_key())
                    for svc in gt_services:
                        if svc not in active_gt_services:
                            if svc in prev_svcs and isinstance(prev_svcs[svc], dict):
                                cached_sv = dict(prev_svcs[svc])
                                if cached_sv.get("status") == "OK":
                                    cached_sv["status"] = "CACHED"
                                getir_services_stats[svc] = cached_sv
                            continue
                        meta = getir_service_meta(svc)
                        svc_queries = gt_queries_by_svc.get(svc, [])
                        want_campaigns = bool(gtcfg.get("scan_campaigns", True))
                        fresh_svc_camps: list[Any] = []
                        if want_campaigns and not args.getir_only and svc_queries:
                            camp_cache_hours = int(gtcfg.get("cache_hours", 6))
                            fresh_svc_camps = db.load_getir_campaigns(max_age_hours=camp_cache_hours, service=svc)
                            if fresh_svc_camps:
                                want_campaigns = False
                        t0 = time.monotonic()
                        if svc_queries:
                            bundle = search_getir_app_bundle(
                                svc_queries,
                                snack_filter,
                                cfg,
                                today=today,
                                include_campaigns=want_campaigns,
                                db=None,
                                enable_vision=False,
                                tap_banners=tap_b,
                                service=svc,
                            )
                        else:
                            c_data = fetch_getir_campaigns(
                                cfg,
                                db=None,
                                enable_vision=False,
                                tap_banners=tap_b,
                                service=svc,
                                snack_filter=snack_filter,
                            )
                            bundle = {
                                "service": svc,
                                "offers": [],
                                "checked": [],
                                "oos_items": [],
                                "campaigns": c_data.get("campaigns", []),
                                "campaign_offers": [],
                                "banners": c_data.get("banners", []),
                                "address": c_data.get("address", ""),
                                "delivery_eta": c_data.get("delivery_eta", ""),
                                "unavailable_reason": c_data.get("unavailable_reason", ""),
                            }
                        dt = round(time.monotonic() - t0, 1)
                        g_offers = list(bundle.get("offers") or []) + list(bundle.get("campaign_offers") or [])
                        g_checked = list(bundle.get("checked") or [])
                        g_camps = _sanitize_campaigns(
                            filter_getir_campaigns(list(bundle.get("campaigns") or []), snack_filter),
                            public_loc,
                        )
                        g_oos = list(bundle.get("oos_items") or [])
                        unavail = str(bundle.get("unavailable_reason") or "").strip()
                        clean_addr = sanitize_public_address(str(bundle.get("address") or ""), fallback=public_loc)

                        svc_stat: dict[str, Any] = {
                            "service": svc,
                            "market": meta["market"],
                            "status": "SKIPPED",
                            "queries_requested": len(svc_queries),
                            "queries_done": len(g_checked),
                            "offers_found": len(g_offers),
                            "duration_sec": dt,
                            "address": clean_addr,
                            "delivery_eta": str(bundle.get("delivery_eta") or ""),
                            "campaigns_count": (
                                len(filter_getir_campaigns(fresh_svc_camps, snack_filter))
                                if (not want_campaigns and fresh_svc_camps)
                                else len(g_camps)
                            ),
                            "unavailable_reason": unavail,
                            "note": "",
                        }
                        if unavail:
                            svc_stat["status"] = "UNAVAILABLE"
                            svc_stat["note"] = f"Bölgede kullanılamıyor: {unavail}"
                        elif g_checked or g_camps:
                            svc_stat["status"] = "OK"
                            oos_txt = f", {len(g_oos)} stok yok" if g_oos else ""
                            svc_stat["note"] = (
                                f"{len(g_checked)}/{len(svc_queries)} sorgu, {len(g_offers)} ürün{oos_txt}, "
                                f"{len(g_camps)} kampanya"
                            )
                        else:
                            svc_stat["status"] = "ERROR"
                            svc_stat["note"] = "Telefon erişilemedi veya sonuç yok"
                        getir_services_stats[svc] = svc_stat

                        if g_checked:
                            phone_checked_by_label[meta["query_label"]] = g_checked
                        if g_camps:
                            phone_campaigns_by_svc[svc] = g_camps
                        if bundle.get("banners"):
                            phone_banners_by_svc[svc] = list(bundle["banners"])
                        phone_banner_meta_by_svc[svc] = {
                            "address": clean_addr,
                            "delivery_eta": str(bundle.get("delivery_eta") or ""),
                        }
                        stage2_offers.extend(g_offers)

                    # Roll up aggregate stats into getir_app_stats (backwards-compatible)
                    active_statuses = [getir_services_stats[svc]["status"] for svc in active_gt_services if svc in getir_services_stats]
                    if "OK" in active_statuses:
                        agg_status = "OK"
                    elif "UNAVAILABLE" in active_statuses and "ERROR" not in active_statuses:
                        agg_status = "UNAVAILABLE"
                    else:
                        agg_status = "ERROR"
                    primary = getir_services_stats.get("getir") or next(iter(getir_services_stats.values()), {})
                    getir_app_stats.update(
                        {
                            "status": agg_status,
                            "queries_requested": sum(s["queries_requested"] for s in getir_services_stats.values()),
                            "queries_done": sum(s["queries_done"] for s in getir_services_stats.values()),
                            "offers_found": sum(s["offers_found"] for s in getir_services_stats.values()),
                            "duration_sec": round(sum(s["duration_sec"] for s in getir_services_stats.values()), 1),
                            "address": sanitize_public_address(str(primary.get("address") or ""), fallback=public_loc),
                            "delivery_eta": str(primary.get("delivery_eta") or ""),
                            "campaigns_count": sum(s["campaigns_count"] for s in getir_services_stats.values()),
                            "note": " | ".join(
                                f"{s['market']}: {s['note']}" for s in getir_services_stats.values() if s.get("note")
                            ),
                            "services": getir_services_stats,
                        }
                    )

                for lbl, chk in phone_checked_by_label.items():
                    db.save_searched_queries(lbl, chk)
                if not args.no_vision and phone_banners_by_svc:
                    from .connectors.getir_app import enrich_banners_with_vision

                    for svc, banners in phone_banners_by_svc.items():
                        bmeta = phone_banner_meta_by_svc.get(svc, {"address": "", "delivery_eta": ""})
                        vis_camps = enrich_banners_with_vision(
                            banners,
                            cfg,
                            db=db,
                            address=bmeta["address"],
                            delivery_eta=bmeta["delivery_eta"],
                            service=svc,
                            snack_filter=snack_filter,
                        )
                        svc_camps = list(phone_campaigns_by_svc.get(svc) or [])
                        seen_ct = {ascii_fold(c.title) for c in svc_camps}
                        for vc in vis_camps:
                            if ascii_fold(vc.title) not in seen_ct:
                                seen_ct.add(ascii_fold(vc.title))
                                svc_camps.append(vc)
                        if svc_camps:
                            phone_campaigns_by_svc[svc] = _sanitize_campaigns(
                                filter_getir_campaigns(svc_camps, snack_filter),
                                public_loc,
                            )
                        if svc in getir_services_stats:
                            getir_services_stats[svc]["campaigns_count"] = len(phone_campaigns_by_svc.get(svc) or [])
                saved_any = False
                for svc, svc_camps in phone_campaigns_by_svc.items():
                    clean_camps = _sanitize_campaigns(
                        filter_getir_campaigns(svc_camps, snack_filter),
                        public_loc,
                    )
                    db.save_getir_campaigns(clean_camps, service=svc)
                    saved_any = True
                if saved_any:
                    getir_campaigns = _sanitize_campaigns(
                        filter_getir_campaigns(db.load_getir_campaigns(max_age_hours=24), snack_filter),
                        public_loc,
                    )
                    getir_app_stats["campaigns_count"] = len(getir_campaigns)
                    if getir_services_stats:
                        getir_app_stats["services"] = getir_services_stats
                if run_gt and active_gt_services and getir_app_stats["status"] in ("OK", "UNAVAILABLE", "ERROR"):
                    getir_app_stats = _sanitize_getir_stats_dict(getir_app_stats, public_loc)
                    db.save_app_stats("getir_app", getir_app_stats)

                all_offers, evaluated, _ = _merge_extra_offers(
                    all_offers, stage2_offers, db, cfg, today, evaluated
                )

            # --- Stage 3: Post-phone web verification (Market Fiyatı + Akakçe + Yunus + Migros/Hemen) ---
            if not args.no_verify and not args.a101_only and not args.getir_only:
                stage3_deals = _build_priority_deals(evaluated)
                mf3_queries: list[str] = []
                ak3_queries: list[str] = []
                yn3_queries: list[str] = []
                mg3_queries: list[str] = []
                for e in stage3_deals:
                    q = build_yunus_query(e.offer.brand, e.offer.product_name)
                    if not q:
                        continue
                    if q not in seen_mf and q not in mf3_queries and len(mf3_queries) < 30:
                        mf3_queries.append(q)
                    if q not in seen_ak and q not in ak3_queries and len(ak3_queries) < 30:
                        ak3_queries.append(q)
                    if (
                        not args.no_yunus_verify
                        and e.offer.market != "Yunus Online"
                        and q not in seen_yn
                        and q not in yn3_queries
                        and len(yn3_queries) < 25
                    ):
                        yn3_queries.append(q)
                    if (
                        (migros_sanal_ok or migros_hemen_ok)
                        and e.offer.market not in ("Migros", "Migros Hemen")
                        and q not in seen_mg
                        and q not in mg3_queries
                        and len(mg3_queries) < 25
                    ):
                        mg3_queries.append(q)

                stage3_jobs: list[tuple[str, str, Callable[[], tuple[list[Any], list[tuple[str, int]]]]]] = []
                ak3_history: list[dict[str, Any]] = []
                if mf3_queries:
                    stage3_jobs.append(
                        (
                            "marketfiyati.org.tr",
                            f"Market Fiyatı ({len(mf3_queries)})",
                            lambda qs=mf3_queries: search_marketfiyati_for_queries(qs, http_client, snack_filter, cfg, today=today),
                        )
                    )
                if ak3_queries:
                    stage3_jobs.append(
                        (
                            "Akakçe (Web)",
                            f"Akakçe ({len(ak3_queries)})",
                            lambda qs=ak3_queries, h_out=ak3_history: _call_akakce_search(
                                qs, http_client, snack_filter, today=today, history_out=h_out
                            ),
                        )
                    )
                if yn3_queries:
                    stage3_jobs.append(
                        (
                            "Yunus Online",
                            f"Yunus ({len(yn3_queries)})",
                            lambda qs=yn3_queries: search_yunus_for_queries(qs, http_client, snack_filter, today=today),
                        )
                    )
                if mg3_queries:
                    stage3_jobs.append(
                        (
                            "Migros",
                            f"Migros+Hemen ({len(mg3_queries)})",
                            lambda qs=mg3_queries: search_migros_for_queries(
                                qs,
                                http_client,
                                snack_filter,
                                today=today,
                                include_hemen=migros_hemen_ok,
                                include_sanal=migros_sanal_ok,
                            ),
                        )
                    )

                if stage3_jobs:
                    print(
                        "  [Aşama 3 · Telefon-sonrası web doğrulama] "
                        + " + ".join(lbl for _, lbl, _ in stage3_jobs)
                        + " çalıştırılıyor...",
                        flush=True,
                    )
                    stage3_offers: list[Any] = []
                    with ThreadPoolExecutor(max_workers=len(stage3_jobs)) as vpool:
                        vfuts = {vpool.submit(fn): mkey for mkey, _, fn in stage3_jobs}
                        for vfut in as_completed(vfuts):
                            mkey = vfuts[vfut]
                            v_offers, checked = vfut.result()
                            db.save_searched_queries(mkey, checked)
                            checked_qs = {q for q, _ in checked}
                            if mkey == "marketfiyati.org.tr":
                                seen_mf.update(checked_qs)
                            elif mkey == "Akakçe (Web)":
                                seen_ak.update(checked_qs)
                            elif mkey == "Yunus Online":
                                seen_yn.update(checked_qs)
                                if v_offers:
                                    yn_extra_offers.extend(v_offers)
                                if checked:
                                    yn_checked.extend(checked)
                            elif mkey == "Migros":
                                seen_mg.update(checked_qs)
                                if v_offers:
                                    migros_extra_offers.extend(v_offers)
                                if checked:
                                    migros_checked.extend(checked)
                            if v_offers:
                                stage3_offers.extend(v_offers)

                    hist3_saved = _save_akakce_history(db, ak3_history)
                    all_offers, evaluated, changed3 = _merge_extra_offers(
                        all_offers, stage3_offers, db, cfg, today, evaluated
                    )
                    if hist3_saved > 0 and not changed3:
                        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)
        elif args.report_only:
            saved_a1 = db.load_app_stats("a101_app", max_age_hours=36)
            if saved_a1:
                a101_app_stats = dict(saved_a1)
            else:
                synth_a1 = _synthesize_a101_app_stats(all_offers)
                if synth_a1:
                    a101_app_stats = synth_a1

            saved_gt = db.load_app_stats("getir_app", max_age_hours=36)
            if saved_gt:
                getir_app_stats = _sanitize_getir_stats_dict(saved_gt, public_loc)
            else:
                synth_gt = _synthesize_getir_app_stats(all_offers, getir_campaigns, gt_services, public_loc)
                if synth_gt:
                    getir_app_stats = synth_gt
            if isinstance(getir_app_stats.get("services"), dict):
                getir_services_stats = dict(getir_app_stats["services"])

        if yunus_live_res is not None and os.environ.get("GITHUB_ACTIONS") != "true":
            save_yunus_snapshot(
                yunus_snapshot_path,
                yunus_live_res,
                extra_offers=yn_extra_offers,
                verified_queries=yn_checked,
            )

        if (
            (migros_sanal_live_res is not None or migros_hemen_live_res is not None)
            and os.environ.get("GITHUB_ACTIONS") != "true"
        ):
            save_sanal = migros_sanal_live_res
            save_hemen = migros_hemen_live_res
            if save_sanal is None or save_hemen is None:
                prev_snap = load_migros_snapshot(migros_snapshot_path, max_age_hours=36.0, today=today)
                if prev_snap is not None:
                    if save_sanal is None:
                        save_sanal = prev_snap.get("sanal")
                    if save_hemen is None:
                        save_hemen = prev_snap.get("hemen")
            save_migros_snapshot(
                migros_snapshot_path,
                save_sanal,
                save_hemen,
                extra_offers=migros_extra_offers,
                verified_queries=migros_checked,
            )

        report_path = root / "reports" / f"rapor_{today.isoformat()}.md"
        generate_markdown_report(
            run_results,
            evaluated,
            vision_stats,
            cfg,
            report_path,
            extra_filtered=refilter_counts,
            getir_campaigns=getir_campaigns,
            getir_app_stats=getir_app_stats,
        )
        web_json_path = root / "docs" / "data.json"
        export_web_data(
            run_results,
            evaluated,
            vision_stats,
            cfg,
            web_json_path,
            extra_filtered=refilter_counts,
            a101_app_stats=a101_app_stats,
            getir_app_stats=getir_app_stats,
            getir_campaigns=getir_campaigns,
        )

        if args.notify or os.environ.get("GITHUB_ACTIONS") == "true":
            notif = send_extreme_notifications(evaluated, db, http_client)
            if notif.get("sent"):
                print(f"Bildirim: {notif['sent']} yeni Sana Özel / Gelecek Extreme fırsat gönderildi")

        total_sec = time.monotonic() - t_total
        print("\n=== ÖZET ===")
        print(f"Toplam süre: {total_sec:.1f} sn | Veritabanı aktif ürün: {len(all_offers)}")
        print(
            f"Extreme: {len(evaluated['extreme'])} | Normal: {len(evaluated['normal'])} | "
            f"Gelecek Aktüel: {len(evaluated['upcoming'])} | Zayıf: {len(evaluated['zayif'])} | "
            f"Bugün Biten: {len(evaluated['ending_today'])}"
        )
        print(f"Rapor kaydedildi: {report_path}")
        return 0
    finally:
        http_client.close()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
