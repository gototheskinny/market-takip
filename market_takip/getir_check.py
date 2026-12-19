from __future__ import annotations

import argparse
import dataclasses
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import load_config
from .connectors.getir_app import (
    GETIR_APP_MARKET,
    GETIR_APP_SOURCE,
    GETIR_SERVICE,
    _app_cfg,
    configured_getir_services,
    filter_getir_campaigns,
    getir_service_meta,
    normalize_getir_service,
    search_getir_app_bundle,
)
from .connectors.yunus import build_yunus_query
from .db import MarketDB
from .filters import SnackFilter
from .matcher import _find_rivals, evaluate_offers
from .models import GetirCampaign, Offer, OfferStatus
from .normalizer import finalize_offer, parse_weight


def _oos_items_to_probe_offers(
    oos_items: list[dict[str, Any]],
    today: Any,
    service: str = GETIR_SERVICE,
) -> list[Offer]:
    meta = getir_service_meta(service)
    out: list[Offer] = []
    for it in oos_items:
        name = str(it.get("name") or "").strip()
        price = float(it.get("price") or 0.0)
        if not name or price <= 0:
            continue
        brand = name.split()[0] if name.split() else ""
        gram_val, unit_kind = parse_weight(name)
        out.append(
            finalize_offer(
                market=meta["market"],
                source=meta["source"],
                product_name=name,
                brand=brand,
                checkout_price=price,
                gram_or_ml=gram_val,
                unit_kind=unit_kind,
                today=today,
            )
        )
    return out


def compare_deal_to_getir(
    deal: Offer,
    app_offers: list[Offer],
    oos_offers: list[Offer] | None = None,
) -> dict[str, Any]:
    """Compare a single deal Offer against offers (and OOS items) retrieved from the Android Getir app."""
    rival, _ = _find_rivals(dataclasses.replace(deal, market="__deal__"), app_offers)
    if rival is None:
        if oos_offers:
            oos_match, _ = _find_rivals(dataclasses.replace(deal, market="__deal__"), oos_offers)
            if oos_match is not None:
                return {
                    "rival_name": oos_match.product_name,
                    "rival_price": oos_match.effective_unit_price,
                    "rival_tl_per_kg": oos_match.tl_per_kg_or_l,
                    "min_qty": oos_match.min_qty,
                    "diff_pct": None,
                    "verdict": "⛔ Stokta yok",
                }
        return {
            "rival_name": None,
            "rival_price": None,
            "rival_tl_per_kg": None,
            "min_qty": 1,
            "diff_pct": None,
            "verdict": "❌ Getir'de bu konumda yok",
        }

    if deal.tl_per_kg_or_l and rival.tl_per_kg_or_l:
        diff_pct = round((deal.tl_per_kg_or_l - rival.tl_per_kg_or_l) / rival.tl_per_kg_or_l * 100.0, 1)
    else:
        diff_pct = round(
            (deal.effective_unit_price - rival.effective_unit_price) / rival.effective_unit_price * 100.0, 1
        )

    if diff_pct <= -10.0:
        verdict = f"✅ Getir'de mevcut ve stokta (fırsat %{abs(diff_pct):.1f} daha ucuz)"
    elif diff_pct >= 10.0:
        verdict = f"⬇️ Getir daha ucuz (%{diff_pct:.1f})"
    else:
        verdict = "✅ Getir'de mevcut ve stokta"

    if rival.min_qty > 1:
        verdict += f" · Çoklu alım ({rival.min_qty} ad.)"
    if deal.status == OfferStatus.UPCOMING:
        verdict += " (gelecek kampanya)"

    return {
        "rival_name": rival.product_name,
        "rival_price": rival.effective_unit_price,
        "rival_tl_per_kg": rival.tl_per_kg_or_l,
        "min_qty": rival.min_qty,
        "diff_pct": diff_pct,
        "verdict": verdict,
    }


def _fmt_tl_kg(val: float | None) -> str:
    return f"{val:.1f}" if val else "-"


def _esc_md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _format_campaign_line(c: GetirCampaign) -> str:
    parts = [f"**{c.title}**"]
    meta: list[str] = []
    if c.min_basket:
        meta.append(f"Min. sepet: {c.min_basket:.0f} TL")
    if c.discount_tl:
        meta.append(f"İndirim: {c.discount_tl:.0f} TL")
    if c.discount_pct:
        meta.append(f"İndirim: %{c.discount_pct}")
    if c.free_delivery:
        meta.append("Getirme ücreti yok")
    if c.condition:
        meta.append(c.condition)
    if meta:
        parts.append(" (" + " · ".join(meta) + ")")
    return "- " + "".join(parts)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Öne çıkan fırsatları Android Getir / GetirBüyük uygulamasından doğrula")
    parser.add_argument("--max", type=int, default=None, help="Sorgulanacak maksimum fırsat sayısı")
    parser.add_argument("--service", choices=["all", "getir", "getirbuyuk"], default="all", help="Taranacak servis")
    parser.add_argument("--no-campaigns", action="store_true", help="Ana sayfa banner ve kupon taramasını atla")
    parser.add_argument("--no-vision", action="store_true", help="Banner görselleri için Gemini Vision okumasını atla")
    parser.add_argument("--no-write-db", action="store_true", help="Veritabanına yazmadan salt-okunur smoke kontrol çalıştır")
    parser.add_argument("--config", default=None, help="config.yaml dosya yolu")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.max is not None:
        cfg.setdefault("getir_app", {})["max_queries"] = args.max
    if args.no_campaigns:
        cfg.setdefault("getir_app", {})["scan_campaigns"] = False

    services = configured_getir_services(cfg) if args.service == "all" else [normalize_getir_service(args.service)]

    root = Path(cfg["_project_root"])
    db = MarketDB(root / "data" / "market_takip.db")
    snack_filter = SnackFilter(cfg)
    today = datetime.now().date()
    t0 = time.monotonic()

    try:
        all_offers = db.load_all_offers()
        evaluated = evaluate_offers(all_offers, cfg, db=db, today=today)
        target_deals = list(evaluated["extreme"]) + list(evaluated["normal"]) + list(evaluated["upcoming"])

        gcfg = _app_cfg(cfg)
        max_q = int(gcfg.get("max_queries", 30))
        queries: list[str] = []
        seen_q: set[str] = set()
        for e in target_deals:
            q = build_yunus_query(e.offer.brand, e.offer.product_name)
            if q and q not in seen_q:
                seen_q.add(q)
                queries.append(q)
                if len(queries) >= max_q:
                    break

        all_app_offers: list[Offer] = []
        all_oos_offers: list[Offer] = []
        all_campaigns: list[GetirCampaign] = []
        svc_summaries: list[dict[str, Any]] = []

        for svc in services:
            meta = getir_service_meta(svc)
            print(
                f"[{meta['query_label']}] {len(target_deals)} fırsat için {len(queries)} benzersiz sorgu hazırlanıyor...",
                flush=True,
            )
            bundle = search_getir_app_bundle(
                queries,
                snack_filter,
                cfg,
                today=today,
                include_campaigns=not args.no_campaigns,
                db=None if args.no_write_db else db,
                enable_vision=not args.no_vision,
                service=svc,
            )
            app_offers: list[Offer] = list(bundle["offers"])
            checked: list[tuple[str, int]] = list(bundle["checked"])
            oos_offers = _oos_items_to_probe_offers(list(bundle["oos_items"]), today=today, service=svc)
            campaigns: list[GetirCampaign] = filter_getir_campaigns(list(bundle["campaigns"]), snack_filter)
            campaign_offers: list[Offer] = list(bundle["campaign_offers"])
            address = str(bundle.get("address") or "")
            delivery_eta = str(bundle.get("delivery_eta") or "")
            unavail = str(bundle.get("unavailable_reason") or "")

            svc_offers = app_offers + campaign_offers
            if not args.no_write_db:
                if svc_offers:
                    db.upsert_offers(svc_offers, obs_date=today)
                if checked:
                    db.save_searched_queries(meta["query_label"], checked)
                if campaigns:
                    db.save_getir_campaigns(campaigns, service=svc)

            all_app_offers.extend(svc_offers)
            all_oos_offers.extend(oos_offers)
            all_campaigns.extend(campaigns)
            svc_summaries.append(
                {
                    "service": svc,
                    "market": meta["market"],
                    "address": address,
                    "delivery_eta": delivery_eta,
                    "checked": len(checked),
                    "offers": len(app_offers),
                    "oos": len(oos_offers),
                    "campaigns": len(campaigns),
                    "campaign_offers": len(campaign_offers),
                    "unavailable_reason": unavail,
                }
            )

        report_path = root / "reports" / f"getir_kontrol_{today.isoformat()}.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)

        lines = [
            f"# Getir & GetirBüyük Uygulama Stok & Fiyat Kontrolü ({today.isoformat()})",
            "",
            f"- **Toplam süre:** {time.monotonic() - t0:.1f} sn",
            f"- **Sorgu sayısı:** {len(queries)}",
            "",
            "## Servis Özeti",
            "",
            "| Servis | Adres | Teslimat | Sorgu | Ürün | Stok Yok | Kampanya | Durum |",
            "|---|---|---|---:|---:|---:|---:|---|",
        ]
        for s in svc_summaries:
            st = f"Kullanılamıyor ({s['unavailable_reason']})" if s["unavailable_reason"] else "OK"
            lines.append(
                f"| {s['market']} | {_esc_md(s['address'] or '-')} | {_esc_md(s['delivery_eta'] or '-')} | "
                f"{s['checked']}/{len(queries)} | {s['offers']} | {s['oos']} | {s['campaigns']} | {st} |"
            )

        lines.extend(["", "## Aktif Getir & GetirBüyük Sepet & Teslimat Kampanyaları", ""])
        if all_campaigns:
            for svc in services:
                meta = getir_service_meta(svc)
                s_camps = [c for c in all_campaigns if normalize_getir_service(c.service) == svc]
                if not s_camps:
                    continue
                lines.append(f"### {meta['market']}")
                lines.append("")
                for c in s_camps:
                    lines.append(_format_campaign_line(c))
                lines.append("")
        else:
            lines.append("- Kampanya bulunamadı veya tarama atlandı.")

        lines.extend([
            "",
            "## Fırsat Karşılaştırması",
            "",
            "| Tier | Market | Fırsat Ürün | Fırsat TL/kg | En İyi Getir | Ürün | Birim Fiyat | TL/kg | Durum |",
            "|---|---|---|---:|---|---|---:|---:|---|",
        ])
        for ev in target_deals:
            o = ev.offer
            cmp = compare_deal_to_getir(o, all_app_offers, oos_offers=all_oos_offers)
            g_name = _esc_md(cmp["rival_name"]) if cmp["rival_name"] else "-"
            g_price = f"{cmp['rival_price']:.2f} TL" if cmp["rival_price"] is not None else "-"
            g_kg = _fmt_tl_kg(cmp["rival_tl_per_kg"])
            g_mkt = "-"
            if cmp["rival_name"]:
                match_offer = next((x for x in all_app_offers if x.product_name == cmp["rival_name"]), None)
                g_mkt = match_offer.market if match_offer else GETIR_APP_MARKET
            lines.append(
                f"| {ev.tier} | {_esc_md(o.market)} | {_esc_md(o.product_name)} ({o.effective_unit_price:.2f} TL) | "
                f"{_fmt_tl_kg(o.tl_per_kg_or_l)} | {g_mkt} | {g_name} | {g_price} | {g_kg} | {cmp['verdict']} |"
            )

        if not args.no_write_db:
            report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(f"[Getir Kontrol] Rapor kaydedildi: {report_path}", flush=True)
        else:
            print("\n".join(lines[:35]), flush=True)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
