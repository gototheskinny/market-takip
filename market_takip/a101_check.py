from __future__ import annotations

import argparse
import dataclasses
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import load_config
from .connectors.a101_app import (
    A101_APP_QUERY_LABEL,
    _app_cfg,
    search_a101_app_for_queries,
)
from .connectors.yunus import build_yunus_query
from .db import MarketDB
from .filters import SnackFilter
from .matcher import _find_rivals, evaluate_offers
from .models import EvaluatedOffer, Offer, OfferStatus


def compare_deal_to_a101(deal: Offer, app_offers: list[Offer]) -> dict[str, Any]:
    """Compare a single deal Offer against offers retrieved from the Android A101 app."""
    rival, _ = _find_rivals(dataclasses.replace(deal, market="__deal__"), app_offers)
    if rival is None:
        return {
            "rival_name": None,
            "rival_price": None,
            "rival_tl_per_kg": None,
            "diff_pct": None,
            "verdict": "A101'de bulunamadı",
        }

    if deal.tl_per_kg_or_l and rival.tl_per_kg_or_l:
        diff_pct = round((deal.tl_per_kg_or_l - rival.tl_per_kg_or_l) / rival.tl_per_kg_or_l * 100.0, 1)
    else:
        diff_pct = round((deal.effective_unit_price - rival.effective_unit_price) / rival.effective_unit_price * 100.0, 1)

    if deal.market != "A101":
        if diff_pct <= -10.0:
            verdict = f"✅ Fırsat geçerli (A101'den %{abs(diff_pct):.1f} ucuz)"
        elif diff_pct >= 10.0:
            verdict = f"❌ A101 daha ucuz (%{diff_pct:.1f})"
        else:
            verdict = "≈ A101 ile benzer"
    else:
        if abs(diff_pct) <= 2.0:
            verdict = "✅ A101 uygulamasında doğrulandı"
        elif diff_pct > 2.0:
            verdict = "⬇️ Uygulamada daha ucuz"
        else:
            verdict = "⚠️ Uygulama fiyatı farklı (kampanya bitmiş/başlamamış olabilir)"

    if deal.status == OfferStatus.UPCOMING:
        verdict += " (gelecek kampanya)"

    return {
        "rival_name": rival.product_name,
        "rival_price": rival.effective_unit_price,
        "rival_tl_per_kg": rival.tl_per_kg_or_l,
        "diff_pct": diff_pct,
        "verdict": verdict,
    }


def _fmt_tl_kg(val: float | None) -> str:
    return f"{val:.1f}" if val else "-"


def _esc_md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Mevcut fırsatları telefondaki A101 Android uygulaması üzerinden tek tek kontrol eder."
    )
    parser.add_argument("--max", type=int, default=None, help="Telefonda aranacak maksimum benzersiz sorgu sayısı")
    parser.add_argument("--config", default=None, help="config.yaml dosya yolu")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.max is not None:
        cfg.setdefault("a101_app", {})["max_queries"] = args.max

    root = Path(cfg["_project_root"])
    db = MarketDB(root / "data" / "market_takip.db")
    snack_filter = SnackFilter(cfg)
    today = datetime.now().date()
    t0 = time.monotonic()

    try:
        raw_loaded = db.load_all_offers(max_age_hours=36)
        offers: list[Offer] = []
        for o in raw_loaded:
            keep, reason = snack_filter.evaluate(o.product_name, o.brand, require_snack_keyword=False)
            if not keep:
                continue
            o.extreme_only = reason == "ok_extreme_only"
            offers.append(o)

        evaluated_before = evaluate_offers(offers, cfg, db=db, today=today)
        worth: list[EvaluatedOffer] = (
            list(evaluated_before["extreme"])
            + list(evaluated_before["normal"])
            + list(evaluated_before["upcoming"])
        )

        if not worth:
            print("Veritabanında kontrol edilecek EXTREME/NORMAL/UPCOMING fırsat bulunamadı.")
            return 0

        cap = int(_app_cfg(cfg).get("max_queries", 30))
        queries: list[str] = []
        deal_queries: list[tuple[EvaluatedOffer, str]] = []
        for ev in worth:
            q = build_yunus_query(ev.offer.brand, ev.offer.product_name)
            if not q:
                continue
            if q not in queries:
                if len(queries) >= cap:
                    continue
                queries.append(q)
            deal_queries.append((ev, q))

        if not queries:
            print("Fırsatlardan geçerli arama sorgusu üretilemedi.")
            return 0

        print(
            f"{len(worth)} fırsat ({len(queries)} benzersiz sorgu) telefondaki A101 uygulamasında kontrol ediliyor...",
            flush=True,
        )
        app_offers, checked = search_a101_app_for_queries(queries, snack_filter, cfg, today=today)
        if not checked and not app_offers:
            print(
                "[Hata] Telefondaki A101 uygulamasına erişilemedi veya hiçbir sorgu tamamlanamadı.",
                file=sys.stderr,
            )
            return 1

        db.save_searched_queries(A101_APP_QUERY_LABEL, checked)
        if app_offers:
            db.upsert_offers(app_offers, obs_date=today)

        rows: list[dict[str, Any]] = []
        for ev, _q in deal_queries:
            cmp_res = compare_deal_to_a101(ev.offer, app_offers)
            rows.append(
                {
                    "tier": ev.tier if ev.offer.status != OfferStatus.UPCOMING else f"GELECEK ({ev.tier})",
                    "market": ev.offer.market,
                    "product": ev.offer.product_name,
                    "deal_price": ev.offer.effective_unit_price,
                    "deal_tl_kg": ev.offer.tl_per_kg_or_l,
                    **cmp_res,
                }
            )

        # Merge app_offers using the same rule as run.py and re-evaluate
        merged_map = {
            (o.market, o.normalized_key, o.status.value, o.condition_type.value): o
            for o in offers
        }
        for ao in app_offers:
            aid = (ao.market, ao.normalized_key, ao.status.value, ao.condition_type.value)
            prev = merged_map.get(aid)
            if prev is None or ao.effective_unit_price < prev.effective_unit_price:
                merged_map[aid] = ao
        evaluated_after = evaluate_offers(list(merged_map.values()), cfg, db=db, today=today)

        elapsed = time.monotonic() - t0
        report_path = root / "reports" / f"a101_kontrol_{today.isoformat()}.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)

        md_lines = [
            f"# A101 Android Uygulaması Fırsat Kontrolü ({today.isoformat()})",
            "",
            f"- **Çalışma zamanı:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"- **Süre:** {elapsed:.1f} sn",
            f"- **Kontrol edilen fırsat:** {len(rows)} ({len(checked)}/{len(queries)} sorgu tamamlandı, {len(app_offers)} A101 ürün teklifi alındı)",
            (
                "- **Seviye sayıları (Önce → Sonra):** "
                f"EXTREME {len(evaluated_before['extreme'])}→{len(evaluated_after['extreme'])} | "
                f"NORMAL {len(evaluated_before['normal'])}→{len(evaluated_after['normal'])} | "
                f"GELECEK {len(evaluated_before['upcoming'])}→{len(evaluated_after['upcoming'])}"
            ),
            "",
            "| Seviye | Market | Ürün | Fırsat Fiyatı | TL/kg | A101 Uygulama Ürünü | A101 Fiyatı | TL/kg | Fark % | Sonuç |",
            "|---|---|---|---:|---:|---|---:|---:|---:|---|",
        ]

        print("\n=== A101 UYGULAMA KONTROL SONUÇLARI ===")
        for r in rows:
            a1_name = r["rival_name"] or "-"
            a1_price = f"{r['rival_price']:.2f} TL" if r["rival_price"] is not None else "-"
            diff_str = f"{r['diff_pct']:+.1f}%" if r["diff_pct"] is not None else "-"
            print(
                f"[{r['tier']}] {r['market']} | {r['product']} ({r['deal_price']:.2f} TL) -> "
                f"{a1_name} ({a1_price}) | {r['verdict']}"
            )
            md_lines.append(
                f"| {_esc_md(r['tier'])} | {_esc_md(r['market'])} | {_esc_md(r['product'])} | "
                f"{r['deal_price']:.2f} TL | {_fmt_tl_kg(r['deal_tl_kg'])} | {_esc_md(a1_name)} | "
                f"{a1_price} | {_fmt_tl_kg(r['rival_tl_per_kg'])} | {diff_str} | {_esc_md(r['verdict'])} |"
            )

        report_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        print("\n=== SEVİYE KARŞILAŞTIRMASI (ÖNCE -> SONRA) ===")
        print(
            f"EXTREME:  {len(evaluated_before['extreme'])} -> {len(evaluated_after['extreme'])}\n"
            f"NORMAL:   {len(evaluated_before['normal'])} -> {len(evaluated_after['normal'])}\n"
            f"UPCOMING: {len(evaluated_before['upcoming'])} -> {len(evaluated_after['upcoming'])}"
        )
        print(f"Rapor kaydedildi: {report_path}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
