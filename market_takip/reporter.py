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
    equiv = getattr(e, "cheapest_rival_equiv_price", None)
    pack_cnt = int(getattr(e, "cheapest_rival_pack_count", 1) or 1)
    pack_lbl = str(getattr(e, "cheapest_rival_pack_label", "") or "")
    if equiv is not None and (pack_cnt >= 2 or pack_lbl):
        lbl = pack_lbl or f"{pack_cnt}'li"
        kg_part = f" · {e.cheapest_rival_tl_per_kg:.1f} {unit_lbl}" if e.cheapest_rival_tl_per_kg else ""
        return f"{e.cheapest_rival_market}: {equiv:.2f} TL/eşdeğer ({lbl}: {e.cheapest_rival_unit_price:.2f} TL{kg_part})"
    kg_str = f" ({e.cheapest_rival_tl_per_kg:.1f} {unit_lbl})" if e.cheapest_rival_tl_per_kg else ""
    return f"{e.cheapest_rival_market}: {e.cheapest_rival_unit_price:.2f} TL{kg_str}"


def _fmt_diff(e: EvaluatedOffer) -> str:
    if e.diff_pct is not None:
        return f"**{e.diff_pct:+.1f}%**"
    if e.offer.discount_pct_own is not None:
        return f"-{e.offer.discount_pct_own:.1f}% *(kendi)*"
    if e.offer.checkout_price > 0 and e.offer.effective_unit_price < e.offer.checkout_price:
        eff_pct = (e.offer.checkout_price - e.offer.effective_unit_price) / e.offer.checkout_price * 100.0
        return f"-{eff_pct:.1f}% *(çoklu)*"
    return "—"


def _fmt_note(e: EvaluatedOffer) -> str:
    parts: list[str] = []
    if e.note:
        parts.append(e.note)
    if getattr(e, "is_historic_low", False) and "Tarihi Dip" not in (e.note or ""):
        parts.append("📉 Tarihi Dip")
    return " · ".join(parts)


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

    featured = evaluated.get("featured", [])
    ending_today = evaluated.get("ending_today", [])
    extreme = evaluated.get("extreme", [])
    yetersiz = evaluated.get("yetersiz") if "yetersiz" in evaluated else evaluated.get("normal", [])
    upcoming = evaluated.get("upcoming", [])
    other_active = evaluated.get("karsilastirilamadi", [])
    zayif = evaluated.get("zayif", [])

    lines: list[str] = [
        f"# {city} {district} — Atıştırmalık Fırsat Raporu ({now_str})",
        "",
        "**Kural:** Aktif fırsatlar için **≥%30 gerçek indirim** şartı uygulanır; %10–%29 arası **Yetersiz (<%30)** bölümünde, <%10 veya rakipten pahalı/tuzak ürünler **Tuzak / Zayıf** bölümünde ayrı listelenir. İlgi çekici gelecek aktüeller aşırı pahalı olmadıkça korunur.",
        "",
        f"## 1. ⭐ Sana Özel — Öne Çıkan Fırsatlar ({len(featured)})",
        "",
    ]
    if featured:
        lines.extend([
            "| Etiket | Ürün | Market | Fiyat | Şart & Tarih | En Ucuz Rakip | Fark |",
            "|---|---|---|---:|---|---|---:|",
        ])
        for e in featured[:30]:
            tag = getattr(e, "interest_tag", "") or "⭐ Sana Özel"
            if getattr(e, "is_historic_low", False):
                tag = f"{tag} · 📉 Tarihi Dip"
            lines.append(
                f"| {tag} | {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} · {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} |"
            )
    else:
        lines.append("Şu an öne çıkan Sana Özel fırsat tespit edilmedi.")

    # Ending Today
    lines.extend(["", f"## 2. Acil: Bugün Biten ≥%30 Fırsatlar ({len(ending_today)})", ""])
    if ending_today:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart | En Ucuz Rakip | Fark |",
            "|---|---|---:|---|---|---:|",
        ])
        for e in ending_today[:20]:
            cond_lbl = e.offer.condition_label_tr
            if getattr(e, "is_historic_low", False):
                cond_lbl = f"{cond_lbl} · 📉 Tarihi Dip"
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {cond_lbl} | {_fmt_rival(e)} | {_fmt_diff(e)} |"
            )
    else:
        lines.append("Bugün sona eren ≥%30 özel kampanya tespit edilmedi.")

    # Active Extreme
    lines.extend(["", f"## 3. Tüm Aktif Extreme Fırsatlar — ≥%30 ({len(extreme)})", ""])
    if extreme:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart & Tarih | En Ucuz Rakip | Fark | Not |",
            "|---|---|---:|---|---|---:|---|",
        ])
        for e in extreme[:40]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} · {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} | {_fmt_note(e)} |"
            )
    else:
        lines.append("Aktif Extreme (≥%30) fırsat bulunamadı.")

    # Upcoming
    lines.extend(["", f"## 4. Gelecek Aktüeller — Beklemeye Değer mi? ({len(upcoming)})", ""])
    if upcoming:
        lines.extend([
            "| Ürün | Market | Gelecek Fiyat | Tarih | Bugünkü En Ucuz | Fark | Karar |",
            "|---|---|---:|---|---|---:|---|",
        ])
        for e in upcoming[:40]:
            verdict_txt = f"**{e.upcoming_verdict}**"
            if getattr(e, "is_historic_low", False):
                verdict_txt = f"{verdict_txt} · 📉 Tarihi Dip"
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} | {verdict_txt} |"
            )
    else:
        lines.append("Gelecek tarihli atıştırmalık aktüeli bulunamadı (veya afişler Gemini Vision anahtarı bekliyor).")

    # Insufficient (<30%, 10%-29.9%)
    lines.extend(["", f"## 5. Yetersiz İndirimler — <%30 (%10–%29) ({len(yetersiz)})", ""])
    if yetersiz:
        lines.extend([
            "| Ürün | Market | Fiyat | Şart & Tarih | En Ucuz Rakip | Fark | Not |",
            "|---|---|---:|---|---|---:|---|",
        ])
        for e in yetersiz[:40]:
            lines.append(
                f"| {e.offer.product_name} | {e.offer.market} | {_fmt_price(e)} | {e.offer.condition_label_tr} · {_fmt_dates(e)} | {_fmt_rival(e)} | {_fmt_diff(e)} | {_fmt_note(e)} |"
            )
    else:
        lines.append("Yetersiz (<%30) aralıkta aktif ürün bulunamadı.")

    # Other active brochure/campaign offers without a matched rival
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
    lines.extend(["", f"## 7. Tuzak / Zayıf Fırsatlar — <%10 veya Rakipten Pahalı ({len(zayif)})", ""])
    if zayif:
        for e in zayif[:25]:
            note_txt = _fmt_note(e)
            lines.append(
                f"- **{e.offer.product_name}** ({e.offer.market}: {e.offer.effective_unit_price:.2f} TL) vs {_fmt_rival(e)} ({_fmt_diff(e)}) {f'— {note_txt}' if note_txt else ''}"
            )
    else:
        lines.append("Tuzak/zayıf ürün yok.")

    # Market Run Status
    lines.extend([
        "",
        "## 8. Market Çalışma Durumu (Ayrı Ayrı Kontrol)",
        "",
        "| Market / Kaynak | Durum | Ham | Kalan | Süre | Not |",
        "|---|---|---:|---:|---:|---|",
    ])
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
        "## 9. Filtre ve Vision (Afiş Okuma) Özeti",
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
