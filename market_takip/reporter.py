from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from .models import EvaluatedOffer, GetirCampaign, MarketRunResult, OfferStatus
from .normalizer import sanitize_public_address


def _fmt_price(e: EvaluatedOffer) -> str:
    o = e.offer
    unit_lbl = "TL/kg" if o.unit_kind == "g" else "TL/L"
    kg_str = f" *({o.tl_per_kg_or_l:.1f} {unit_lbl})*" if o.tl_per_kg_or_l else ""
    if o.regular_price and o.regular_price > o.effective_unit_price:
        return f"{o.regular_price:.2f} → **{o.effective_unit_price:.2f} TL**{kg_str}"
    if o.checkout_price != o.effective_unit_price:
        return f"{o.checkout_price:.2f} → **{o.effective_unit_price:.2f} TL/ad.**{kg_str}"
    return f"**{o.effective_unit_price:.2f} TL**{kg_str}"


def _fmt_dates(e: EvaluatedOffer) -> str:
    o = e.offer
    if o.status == OfferStatus.ENDING_TODAY:
        return f"**BUGÜN SON** ({o.valid_to.strftime('%d.%m') if o.valid_to else ''})"
    if o.valid_from and o.valid_to:
        return f"{o.valid_from.strftime('%d.%m')}–{o.valid_to.strftime('%d.%m')}"
    if o.valid_from:
        return f"{o.valid_from.strftime('%d.%m')}+"
    return "Güncel"


def _fmt_rival(e: EvaluatedOffer) -> str:
    if not e.cheapest_rival_market:
        return "Rakip bulunamadı"
    unit_lbl = "TL/kg" if e.offer.unit_kind == "g" else "TL/L"
    kg_str = f" ({e.cheapest_rival_tl_per_kg:.1f} {unit_lbl})" if e.cheapest_rival_tl_per_kg else ""
    return f"{e.cheapest_rival_market}: {e.cheapest_rival_unit_price:.2f} TL{kg_str}"


def _fmt_diff(e: EvaluatedOffer) -> str:
    if e.diff_pct is not None:
        return f"**{e.diff_pct:+.1f}%**"
    if e.offer.discount_pct_own is not None:
        return f"-{e.offer.discount_pct_own:.1f}% *(kendi)*"
    return "—"


def generate_markdown_report(
    run_results: list[MarketRunResult],
    evaluated: dict[str, list[EvaluatedOffer]],
    vision_stats: dict[str, Any],
    cfg: dict[str, Any],
    output_path: Path,
    extra_filtered: dict[str, int] | None = None,
    getir_campaigns: list[GetirCampaign] | None = None,
    getir_app_stats: dict[str, Any] | None = None,
) -> str:
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    city = cfg.get("location", {}).get("city", "Çankırı")
    district = cfg.get("location", {}).get("district", "Merkez")

    lines: list[str] = [
        f"# {city} {district} — Atıştırmalık Fırsat Raporu ({now_str})",
        "",
        "**Filtreler:** Ülker/Yıldız boykot · Nestlé, Torku, Daphne hariç · Protein/meyve/kuruyemiş bar, kuru meyve/pestil, nohut/protein cipsi, sakız, kurabiye, Eti tablet çikolata, Antep fıstığı dışı kuruyemiş, sade dışı Tambol, Bonte/Antep/Fındık dışı draje, quark/meyveli yoğurt/puding/sütlü tatlı ve ucuz fason/düz bisküvi hariç. *(Antep fıstığı yalnızca Extreme+ indirimde gösterilir.)*",
        "",
        "## 1. Market Çalışma Durumu (Ayrı Ayrı Kontrol)",
        "",
        "| Market / Kaynak | Durum | Ham | Kalan | Süre | Not |",
        "|---|---|---:|---:|---:|---|",
    ]
    total_filtered: dict[str, int] = {}
    for r in run_results:
        lines.append(
            f"| {r.market} *({r.source})* | **{r.status}** | {r.raw_count} | {r.kept_count} | {r.duration_sec:.1f}s | {r.note} |"
        )
        for k, v in r.filtered_counts.items():
            total_filtered[k] = total_filtered.get(k, 0) + v
    if extra_filtered:
        for k, v in extra_filtered.items():
            total_filtered[k] = total_filtered.get(k, 0) + v

    # Ending Today
    lines.extend(["", f"## 2. Acil: Bugün Biten Fırsatlar ({len(evaluated['ending_today'])})", ""])
    if evaluated["ending_today"]:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart | En Ucuz Rakip | Fark |",
            "|---|---|---:|---|---|---:|",
        ])
        for e in evaluated["ending_today"][:20]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} | {_fmt_rival(e)} | {_fmt_diff(e)} |"
            )
    else:
        lines.append("Bugün sona eren özel kampanya tespit edilmedi.")

    # Active Extreme
    lines.extend(["", f"## 3. Aktif Extreme Fırsatlar — ≥%30 ({len(evaluated['extreme'])})", ""])
    if evaluated["extreme"]:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart & Tarih | En Ucuz Rakip | Fark | Not |",
            "|---|---|---:|---|---|---:|---|",
        ])
        for e in evaluated["extreme"][:40]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} · {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} | {e.note} |"
            )
    else:
        lines.append("Aktif Extreme fırsat bulunamadı.")

    # Active Normal
    lines.extend(["", f"## 4. Aktif Normal Fırsatlar — %10–%29 ({len(evaluated['normal'])})", ""])
    if evaluated["normal"]:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart & Tarih | En Ucuz Rakip | Fark | Not |",
            "|---|---|---:|---|---|---:|---|",
        ])
        for e in evaluated["normal"][:40]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} · {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} | {e.note} |"
            )
    else:
        lines.append("Aktif Normal fırsat bulunamadı.")

    # Upcoming
    lines.extend(["", f"## 5. Gelecek Aktüeller — Beklemeye Değer mi? ({len(evaluated['upcoming'])})", ""])
    if evaluated["upcoming"]:
        lines.extend([
            "| Ürün | Market | Gelecek Fiyat | Tarih | Bugünkü En Ucuz | Fark | Karar |",
            "|---|---|---:|---|---|---:|---|",
        ])
        for e in evaluated["upcoming"][:40]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} | **{e.upcoming_verdict}** |"
            )
    else:
        lines.append("Gelecek tarihli atıştırmalık aktüeli bulunamadı (veya afişler Gemini Vision anahtarı bekliyor).")

    # Other active brochure/campaign offers without a matched rival
    other_active = evaluated.get("karsilastirilamadi", [])
    lines.extend(["", f"## 6. Diğer Aktif Broşür / Kampanya Ürünleri — Rakip Eşleşmesi Yok ({len(other_active)})", ""])
    if other_active:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart & Tarih |",
            "|---|---|---:|---|",
        ])
        for e in other_active[:30]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} · {_fmt_dates(e)} |"
            )
    else:
        lines.append("Rakip eşleşmesi olmayan aktif kampanya ürünü yok.")

    # Weak / Traps
    lines.extend(["", f"## 7. Zayıf / Tuzak Fırsatlar ({len(evaluated['zayif'])})", ""])
    if evaluated["zayif"]:
        for e in evaluated["zayif"][:25]:
            lines.append(
                f"- **{e.offer.product_name}** ({e.offer.market}: {e.offer.effective_unit_price:.2f} TL) vs {_fmt_rival(e)} ({_fmt_diff(e)}) {f'— {e.note}' if e.note else ''}"
            )
    else:
        lines.append("Zayıf/tuzak ürün yok.")

    # Summary & Vision
    svc_stats_map = (getir_app_stats or {}).get("services") or {}
    if getir_campaigns or svc_stats_map:
        lines.extend(["", "## Getir & GetirBüyük Aktif Sepet & Teslimat Kampanyaları"])
        ordered_services = [("getir", "Getir"), ("getirbuyuk", "GetirBüyük")]
        for svc_key, svc_label in ordered_services:
            s_camps = [c for c in (getir_campaigns or []) if (getattr(c, "service", "getir") or "getir") == svc_key]
            s_stat = svc_stats_map.get(svc_key) or {}
            if not s_camps and not s_stat:
                continue
            lines.append(f"\n### {svc_label}")
            if s_stat.get("status") == "UNAVAILABLE":
                lines.append(f"- **Durum:** Bölgede kullanılamıyor ({s_stat.get('unavailable_reason') or s_stat.get('note') or '-'})")
                continue
            addr = sanitize_public_address(
                str(s_stat.get("address") or ((getir_app_stats or {}).get("address") if svc_key == "getir" else "")),
                fallback=f"{city} {district}",
            )
            eta = s_stat.get("delivery_eta") or ((getir_app_stats or {}).get("delivery_eta") if svc_key == "getir" else "")
            if addr:
                lines.append(f"- **Konum:** {addr} ({eta or '-'})")
            for c in s_camps:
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
                suffix = f" ({' · '.join(meta)})" if meta else ""
                lines.append(f"- **{c.title}**{suffix}")

    lines.extend([
        "",
        "## 8. Filtre ve Vision (Afiş Okuma) Özeti",
        f"- **Elenen ürün sayıları:** " + (", ".join(f"`{k}`: {v}" for k, v in sorted(total_filtered.items())) or "0"),
        f"- **Gemini Vision (`{cfg.get('gemini', {}).get('model', 'gemini-4-hydrogen')}`):** "
        f"Önbellekten={vision_stats.get('cache_hits', 0)}, "
        f"Yeni API çağrısı={vision_stats.get('api_calls', 0)}, "
        f"API anahtarı olmadığı için bekleyen afiş={vision_stats.get('skipped_no_key', 0)}, "
        f"Hata={vision_stats.get('errors', 0)}"
        + (f" ({vision_stats['last_error']})" if vision_stats.get("last_error") else ""),
        "",
        f"*Üretim zamanı: {now_str} · Veriler Çankırı Merkez odaklıdır; şube stokları ve bölgesel etiketler değişiklik gösterebilir.*",
    ])

    content = "\n".join(lines)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return content
