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
from .connectors.akakce import search_akakce_for_queries
from .connectors.base import PoliteHttpClient
from .connectors.bim import run_bim
from .connectors.indirimcipanda import run_indirimcipanda
from .connectors.marketfiyati import run_marketfiyati, search_marketfiyati_for_queries
from .connectors.migros import run_migros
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
from .notifier import send_extreme_notifications
from .reporter import generate_markdown_report
from .vision import PosterVisionExtractor
from .web_exporter import export_web_data


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Çankırı Merkez Atıştırmalık Fırsat Takipçisi")
    parser.add_argument("--markets", default="all", help="all veya virgülle ayrılmış: bim,indirimcipanda,yunus,marketfiyati,migros,sok,a101")
    parser.add_argument("--no-browser", action="store_true", help="Sadece hızlı HTTP kaynaklarını çalıştır (Playwright'ı atla)")
    parser.add_argument("--no-vision", action="store_true", help="Gemini Vision afiş okumasını atla")
    parser.add_argument("--report-only", action="store_true", help="Veri çekmeden mevcut SQLite verisinden rapor üret")
    parser.add_argument("--force-brochures", action="store_true", help="Broşür HTML önbelleğini yoksayıp yeniden çek")
    parser.add_argument("--no-yunus-verify", action="store_true", help="Öne çıkan ürünler için Yunus hedefli aramasını atla")
    parser.add_argument("--no-verify", action="store_true", help="Öne çıkan ürünler için 3'lü dış fiyat doğrulamasını atla")
    parser.add_argument("--no-a101-app", action="store_true", help="Öne çıkan fırsatlar için Android A101 uygulaması doğrulamasını atla")
    parser.add_argument("--a101-only", action="store_true", help="Yalnızca Android A101 uygulaması doğrulamasını çalıştır ve veriyi güncelle")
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
    yunus_ok = True
    yunus_snapshot_path = root / "data" / "yunus_snapshot.json"
    yunus_live_res: MarketRunResult | None = None
    yn_extra_offers: list[Any] = []
    yn_checked: list[tuple[str, int]] = []
    precomputed_blocks: list[tuple[int, list[MarketRunResult]]] = []

    try:
        db.clear_stale_offers(today)

        if not args.report_only and not args.a101_only:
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

            if not args.no_browser:
                if run_all or "marketfiyati" in selected:
                    tasks.append((4, "marketfiyati", "Market Fiyatı (Çankırı Merkez)", lambda: run_marketfiyati(cfg, snack_filter, today=today)))
                if run_all or "migros" in selected:
                    tasks.append((5, "migros", "Migros (migros.com.tr)", lambda: run_migros(cfg, snack_filter, today=today)))
                if run_all or "sok" in selected:
                    tasks.append((6, "sok", "ŞOK (sokmarket.com.tr)", lambda: run_sok(cfg, snack_filter, today=today)))
                if "a101" in selected:
                    tasks.append((7, "a101", "A101 (a101.com.tr)", lambda: run_a101(cfg, snack_filter, today=today)))

            ordered_blocks: list[tuple[int, list[MarketRunResult]]] = list(precomputed_blocks)
            if tasks:
                print(
                    "Paralel tarama başlatılıyor: " + ", ".join(label for _, _, label, _ in tasks),
                    flush=True,
                )
                with ThreadPoolExecutor(max_workers=min(7, len(tasks))) as pool:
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
                            db.upsert_offers(res.offers, obs_date=today)
                            db.log_market_run(res)
                            ordered_blocks.append((order, [res]))
                            print(f"  [Tamamlandı] {label} ({res.duration_sec:.1f}s)", flush=True)

            if ordered_blocks:
                for _, block in sorted(ordered_blocks, key=lambda x: x[0]):
                    run_results.extend(block)

        if (args.report_only or args.a101_only) and not run_results:
            run_results = db.load_latest_market_runs()
        elif not args.report_only and not run_all:
            run_results = db.load_latest_market_runs()

        raw_loaded = db.load_all_offers(max_age_hours=36)
        all_offers = []
        pruned_keys: list[tuple[str, str, str, str]] = []
        refilter_counts: dict[str, int] = {}
        for o in raw_loaded:
            keep, reason = snack_filter.evaluate(o.product_name, o.brand, require_snack_keyword=False)
            if not keep:
                pruned_keys.append((o.market, o.normalized_key, o.status.value, o.condition_type.value))
                refilter_counts[reason] = refilter_counts.get(reason, 0) + 1
                continue
            o.extreme_only = reason == "ok_extreme_only"
            all_offers.append(o)
        if pruned_keys:
            db.delete_offers_by_keys(pruned_keys)

        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)

        # Parallel verification (Market Fiyatı + Akakçe + Yunus + Android A101 App) for ALL worth-listing deals
        if not args.report_only and (not args.no_verify or args.a101_only):
            a1cfg = _app_cfg(cfg)
            seen_mf = db.load_searched_queries("marketfiyati.org.tr", max_age_hours=24)
            seen_ak = db.load_searched_queries("Akakçe (Web)", max_age_hours=24)
            seen_yn = db.load_searched_queries("Yunus Online", max_age_hours=24)
            seen_a1 = set() if args.a101_only else db.load_searched_queries(
                A101_APP_QUERY_LABEL,
                max_age_hours=int(a1cfg["cache_hours"]),
            )

            worth_deals = list(evaluated["extreme"]) + list(evaluated["normal"]) + list(evaluated["upcoming"])
            mf_queries: list[str] = []
            ak_queries: list[str] = []
            yn_queries: list[str] = []
            a1_queries: list[str] = []
            a1_queries_raw: list[str] = []
            a1_max_queries = int(a1cfg.get("max_queries", 30))

            for e in worth_deals:
                q = build_yunus_query(e.offer.brand, e.offer.product_name)
                if not q:
                    continue
                if not args.a101_only:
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
                if a1cfg.get("enabled", True) and (args.a101_only or not args.no_a101_app):
                    if q not in a1_queries_raw:
                        a1_queries_raw.append(q)
                    if q not in seen_a1 and q not in a1_queries and len(a1_queries) < a1_max_queries:
                        a1_queries.append(q)

            verify_jobs: list[tuple[str, str, Callable[[], tuple[list[Any], list[tuple[str, int]]]]]] = []
            if mf_queries:
                verify_jobs.append(
                    (
                        "marketfiyati.org.tr",
                        f"Market Fiyatı ({len(mf_queries)})",
                        lambda qs=mf_queries: search_marketfiyati_for_queries(qs, http_client, snack_filter, cfg, today=today),
                    )
                )
            if ak_queries:
                verify_jobs.append(
                    (
                        "Akakçe (Web)",
                        f"Akakçe ({len(ak_queries)})",
                        lambda qs=ak_queries: search_akakce_for_queries(qs, http_client, snack_filter, today=today),
                    )
                )
            if yn_queries:
                verify_jobs.append(
                    (
                        "Yunus Online",
                        f"Yunus ({len(yn_queries)})",
                        lambda qs=yn_queries: search_yunus_for_queries(qs, http_client, snack_filter, today=today),
                    )
                )
            if a1cfg.get("enabled", True) and (args.a101_only or not args.no_a101_app):
                if a1_queries:
                    def _run_a101_job(qs: list[str] = a1_queries) -> tuple[list[Any], list[tuple[str, int]]]:
                        t0 = time.monotonic()
                        offers_out, checked_out = search_a101_app_for_queries(qs, snack_filter, cfg, today=today)
                        dt = round(time.monotonic() - t0, 1)
                        a101_app_stats["queries_requested"] = len(qs)
                        a101_app_stats["queries_done"] = len(checked_out)
                        a101_app_stats["offers_found"] = len(offers_out)
                        a101_app_stats["duration_sec"] = dt
                        if checked_out:
                            a101_app_stats["status"] = "OK"
                            a101_app_stats["note"] = f"{len(checked_out)}/{len(qs)} sorgu, {len(offers_out)} ürün"
                        else:
                            a101_app_stats["status"] = "ERROR"
                            a101_app_stats["note"] = "Telefon erişilemedi veya sonuç yok"
                        return offers_out, checked_out

                    verify_jobs.append(
                        (
                            A101_APP_QUERY_LABEL,
                            f"A101 Uygulama ({len(a1_queries)})",
                            _run_a101_job,
                        )
                    )
                elif a1_queries_raw:
                    a101_app_stats["status"] = "CACHED"
                    a101_app_stats["note"] = f"{len(a1_queries_raw)} sorgu önbellekte"
                else:
                    a101_app_stats["status"] = "SKIPPED"
                    a101_app_stats["note"] = "Sorgulanacak fırsat yok"
            elif not a1cfg.get("enabled", True):
                a101_app_stats["status"] = "SKIPPED"
                a101_app_stats["note"] = "Ayarlarda devre dışı"
            else:
                a101_app_stats["status"] = "SKIPPED"
                a101_app_stats["note"] = "--no-a101-app ile atlandı"

            if verify_jobs:
                print(
                    "  [Dış doğrulama] " + " + ".join(lbl for _, lbl, _ in verify_jobs) + " paralel sorgulanıyor...",
                    flush=True,
                )
                extra_all: list[Any] = []
                with ThreadPoolExecutor(max_workers=len(verify_jobs)) as vpool:
                    vfuts = {vpool.submit(fn): mkey for mkey, _, fn in verify_jobs}
                    for vfut in as_completed(vfuts):
                        mkey = vfuts[vfut]
                        v_offers, checked = vfut.result()
                        db.save_searched_queries(mkey, checked)
                        if mkey == "Yunus Online":
                            if v_offers:
                                yn_extra_offers.extend(v_offers)
                            if checked:
                                yn_checked.extend(checked)
                        if v_offers:
                            extra_all.extend(v_offers)

                if extra_all:
                    db.upsert_offers(extra_all, obs_date=today)
                    by_id = {
                        (o.market, o.normalized_key, o.status.value, o.condition_type.value): o
                        for o in all_offers
                    }
                    changed = False
                    for eo in extra_all:
                        eid = (eo.market, eo.normalized_key, eo.status.value, eo.condition_type.value)
                        prev = by_id.get(eid)
                        if prev is None or eo.effective_unit_price < prev.effective_unit_price:
                            by_id[eid] = eo
                            changed = True
                    if changed:
                        all_offers = list(by_id.values())
                        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)

        if yunus_live_res is not None and os.environ.get("GITHUB_ACTIONS") != "true":
            save_yunus_snapshot(
                yunus_snapshot_path,
                yunus_live_res,
                extra_offers=yn_extra_offers,
                verified_queries=yn_checked,
            )

        report_path = root / "reports" / f"rapor_{today.isoformat()}.md"
        generate_markdown_report(run_results, evaluated, vision_stats, cfg, report_path, extra_filtered=refilter_counts)
        web_json_path = root / "docs" / "data.json"
        export_web_data(
            run_results,
            evaluated,
            vision_stats,
            cfg,
            web_json_path,
            extra_filtered=refilter_counts,
            a101_app_stats=a101_app_stats,
        )

        if args.notify or os.environ.get("GITHUB_ACTIONS") == "true":
            notif = send_extreme_notifications(evaluated, db, http_client)
            if notif.get("sent"):
                print(f"Bildirim: {notif['sent']} yeni Extreme fırsat gönderildi")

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
