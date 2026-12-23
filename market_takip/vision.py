from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any, Callable, Optional

from .db import MarketDB
from .filters import SnackFilter
from .models import Offer
from .normalizer import finalize_offer, parse_price, parse_weight

POSTER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "product_name": {"type": "string"},
                    "brand": {"type": "string"},
                    "gram_text": {"type": "string"},
                    "regular_price": {"type": ["number", "null"]},
                    "campaign_price": {"type": "number"},
                    "condition_text": {"type": "string"},
                },
                "required": ["product_name", "brand", "campaign_price"],
            },
        }
    },
    "required": ["items"],
}

POSTER_PROMPT = (
    "Bu Türk market broşürü görselinden YALNIZCA kaliteli atıştırmalıkları çıkar: "
    "çikolata, gofret, kek, cips, şekerleme, tekli/çubuk/külah/mini paket dondurma "
    "(Magnum, Cornetto, Alaska Frigo, Nogger vb.), Antep fıstığı, Milka Çikolata Rüyası, "
    "sade bol sütlü Tambol, Antep fıstıklı/fındıklı draje ve Kahve Dünyası Bonte. "
    "Ülker/Yıldız Holding, Torku, Nestlé (Damak/KitKat dahil), Daphne, Dr. Oetker, "
    "Milka (YALNIZCA 'Milka Çikolata Rüyası' hariç diğer tüm Milka çeşitleri), "
    "Nesfit, Kellogg's, Special K, meyveli/kahvaltılık/mısır gevreği, müsli, granola, yulaf ezmesi/gevreği, "
    "fit/diyet/form/şekersiz/şeker ilavesiz/light/proteinli/yüksek protein/glutensiz/kinoa/chia/karabuğday ürünleri, "
    "protein/meyve/kuruyemiş barları, kuru meyve/pestil, nohut/baklagil/protein cipsi, sakız, kurabiye, "
    "Eti tablet çikolata, büyük kap/kutu/kase/aile boyu dondurmalar "
    "(Carte d'Or, Algida Maraş Usulü/Keyif, Golf Maraşım/Royal, 450 ml ve üzeri kap dondurmalar), "
    "quark, meyveli yoğurt, puding, sütlü tatlılar (sütlaç/magnolia/profiterol/danette vb.), "
    "Marmarabirlik, zeytin/zeytin ezmesi, reçel/süt reçeli, helva, lokum, pişmaniye, Koska/Tamek/Penguen, "
    "Antep fıstığı dışındaki kuruyemiş/çekirdekler ve kahvaltılık/kiler/yağ/et/temizlik/elektronik/düz bisküvileri DAHİL ETME. "
    "Her ürün için tam ürün adını, markasını, gramajını, varsa eski fiyatını, "
    "kampanya fiyatını ve özel şartını ('10 TL ve üzeri', '1+1', 'Money ile' vb.) JSON olarak döndür."
)

BATCH_POSTER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "page_index": {"type": "integer"},
                    "items": POSTER_SCHEMA["properties"]["items"],
                },
                "required": ["page_index", "items"],
            },
        }
    },
    "required": ["pages"],
}

BATCH_POSTER_PROMPT = (
    "Aşağıda 0'dan başlayan indekslerle ('--- SAYFA 0 ---', '--- SAYFA 1 ---'...) birden fazla Türk market broşürü sayfası var. "
    "Her sayfa için YALNIZCA kaliteli atıştırmalıkları çıkar: "
    "çikolata, gofret, kek, cips, şekerleme, tekli/çubuk/külah/mini paket dondurma "
    "(Magnum, Cornetto, Alaska Frigo, Nogger vb.), Antep fıstığı, Milka Çikolata Rüyası, "
    "sade bol sütlü Tambol, Antep fıstıklı/fındıklı draje ve Kahve Dünyası Bonte. "
    "Ülker/Yıldız Holding, Torku, Nestlé (Damak/KitKat dahil), Daphne, Dr. Oetker, "
    "Milka (YALNIZCA 'Milka Çikolata Rüyası' hariç diğer tüm Milka çeşitleri), "
    "Nesfit, Kellogg's, Special K, meyveli/kahvaltılık/mısır gevreği, müsli, granola, yulaf ezmesi/gevreği, "
    "fit/diyet/form/şekersiz/şeker ilavesiz/light/proteinli/yüksek protein/glutensiz/kinoa/chia/karabuğday ürünleri, "
    "protein/meyve/kuruyemiş barları, kuru meyve/pestil, nohut/baklagil/protein cipsi, sakız, kurabiye, "
    "Eti tablet çikolata, büyük kap/kutu/kase/aile boyu dondurmalar "
    "(Carte d'Or, Algida Maraş Usulü/Keyif, Golf Maraşım/Royal, 450 ml ve üzeri kap dondurmalar), "
    "quark, meyveli yoğurt, puding, sütlü tatlılar (sütlaç/magnolia/profiterol/danette vb.), "
    "Marmarabirlik, zeytin/zeytin ezmesi, reçel/süt reçeli, helva, lokum, pişmaniye, Koska/Tamek/Penguen, "
    "Antep fıstığı dışındaki kuruyemiş/çekirdekler ve kahvaltılık/kiler/yağ/et/temizlik/elektronik/düz bisküvileri DAHİL ETME. "
    "Her ürünü mutlaka bulunduğu doğru page_index altına koy; uygun atıştırmalık olmayan sayfa için items=[] döndür. "
    "Her ürün için tam ürün adını, markasını, gramajını, varsa eski fiyatını, kampanya fiyatını ve özel şartını döndür."
)

RETRYABLE_MARKERS = (
    "503",
    "502",
    "504",
    "429",
    "error code: 500",
    "unavailable",
    "resource_exhausted",
    "rate limit",
    "timeout",
    "timed out",
    "readtimeout",
    "connecttimeout",
    "apitimeouterror",
    "apiconnectionerror",
    "connecterror",
    "readerror",
    "remoteprotocolerror",
    "internalservererror",
    "high demand",
    "overloaded",
)

MINIMAL_THINKING_MODELS = frozenset(
    {
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
    }
)


MARKET_VISION_PRIORITY = (
    "Tarım Kredi Koop",
    "Yunus Online",
    "ŞOK",
    "A101",
    "BİM",
    "Migros",
)


def _interleave_by_market(posters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    queues: dict[str, list[dict[str, Any]]] = {}
    for p in posters:
        queues.setdefault(p["market"], []).append(p)
    ordered_markets = [m for m in MARKET_VISION_PRIORITY if m in queues]
    for m in queues:
        if m not in ordered_markets:
            ordered_markets.append(m)
    out: list[dict[str, Any]] = []
    idx = 0
    while True:
        added = False
        for m in ordered_markets:
            q = queues[m]
            if idx < len(q):
                out.append(q[idx])
                added = True
        if not added:
            break
        idx += 1
    return out


def _read_windows_user_env(name: str) -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            val, _ = winreg.QueryValueEx(key, name)
            s = str(val).strip()
            return s if s else None
    except OSError:
        return None


def _guess_mime(poster_url: str, content_type: str | None) -> str:
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct in ("image/jpeg", "image/png", "image/webp"):
            return ct
    low = poster_url.lower()
    if ".webp" in low:
        return "image/webp"
    if ".png" in low:
        return "image/png"
    return "image/jpeg"


def _parse_batch_output(raw_text: str, batch_len: int) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {i: [] for i in range(batch_len)}
    data = json.loads(raw_text or '{"pages": []}')
    if isinstance(data, dict) and isinstance(data.get("pages"), list):
        for pg in data["pages"]:
            if not isinstance(pg, dict):
                continue
            idx = pg.get("page_index")
            if isinstance(idx, int) and 0 <= idx < batch_len and isinstance(pg.get("items"), list):
                out[idx] = pg["items"]
        return out
    if batch_len == 1 and isinstance(data, dict) and isinstance(data.get("items"), list):
        out[0] = data["items"]
        return out
    raise ValueError("Unexpected Vision JSON shape")


class PosterVisionExtractor:
    def __init__(
        self,
        cfg: dict[str, Any],
        db: MarketDB,
        snack_filter: SnackFilter,
        http_client: Any,
        client_factory: Optional[Callable[[str], Any]] = None,
    ):
        self.cfg = cfg
        self.db = db
        self.snack_filter = snack_filter
        self.http_client = http_client
        g_cfg = cfg.get("gemini", {})
        self.model: str = g_cfg.get("model", "gemini-3.1-flash-lite")
        self.fallback_model: str = g_cfg.get("fallback_model", "")
        raw_fallbacks = g_cfg.get("fallback_models") or ([self.fallback_model] if self.fallback_model else [])
        self.fallback_models: list[str] = list(
            dict.fromkeys(str(m) for m in raw_fallbacks if m and str(m) != self.model)
        )
        self.max_posters: int = int(g_cfg.get("max_posters_per_run", 50))
        self.batch_size: int = max(1, int(g_cfg.get("batch_size", 5)))
        self.max_workers: int = max(1, int(g_cfg.get("max_workers", 2)))
        self.timeout_ms: int = int(g_cfg.get("timeout_ms", 25000))
        self.retry_rounds: int = max(1, int(g_cfg.get("retry_rounds", 2)))
        self._client_factory = client_factory
        self._tls = threading.local()

    def _get_api_key(self) -> Optional[str]:
        return (
            os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or _read_windows_user_env("GEMINI_API_KEY")
            or _read_windows_user_env("GOOGLE_API_KEY")
        )

    def _create_client(self, api_key: str) -> Any:
        if self._client_factory:
            return self._client_factory(api_key)
        from google import genai

        return genai.Client(
            api_key=api_key,
            http_options={"timeout": self.timeout_ms, "retry_options": {"attempts": 1}},
        )

    def _get_thread_client(self, api_key: str) -> Any:
        client = getattr(self._tls, "client", None)
        if client is None:
            client = self._create_client(api_key)
            self._tls.client = client
        return client

    def process_pending(
        self,
        posters: list[dict[str, Any]],
        today: Optional[date] = None,
        enable_vision: bool = True,
    ) -> dict[str, Any]:
        """
        Process poster dicts: {market, source, poster_url, date_text, valid_from, valid_to, url}.
        Uses native multi-image batches and keeps all SQLite access on the main thread.
        """
        offers: list[Offer] = []
        filtered_counts: dict[str, int] = {}
        per_market: dict[str, dict[str, int]] = {}
        cache_hits = 0
        api_calls = 0
        skipped_no_key = 0
        errors = 0
        last_error = ""

        def _pm(market_name: str) -> dict[str, int]:
            return per_market.setdefault(
                market_name,
                {"offers_kept": 0, "posters_read": 0, "posters_cached": 0},
            )

        api_key = self._get_api_key() if enable_vision else None
        to_fetch: list[dict[str, Any]] = []

        # Phase 1: check SQLite URL cache strictly on main thread
        for p in _interleave_by_market(posters):
            poster_url = p["poster_url"]
            m_stats = _pm(p["market"])
            cached_items = self.db.get_cached_poster(poster_url)
            if cached_items is not None:
                cache_hits += 1
                m_stats["posters_cached"] += 1
                before_n = len(offers)
                self._items_to_offers(cached_items, p, offers, filtered_counts, today)
                m_stats["offers_kept"] += len(offers) - before_n
                continue

            if not enable_vision or not api_key:
                skipped_no_key += 1
                continue

            if len(to_fetch) < self.max_posters:
                to_fetch.append(p)

        models_to_try = [self.model, *self.fallback_models]

        def _mask_err(exc: Exception) -> str:
            msg = f"{type(exc).__name__}: {exc}"
            if api_key:
                msg = msg.replace(api_key, "***")
            return msg[:300]

        def _call_models(
            entries: list[tuple[dict[str, Any], str, str, str]],
            allow_split: bool = True,
        ) -> tuple[list[dict[str, Any]], int]:
            client = self._get_thread_client(api_key)  # type: ignore[arg-type]
            if len(entries) == 1:
                p0, _sha0, b64_0, mime0 = entries[0]
                req_input: list[dict[str, Any]] = [
                    {"type": "text", "text": POSTER_PROMPT},
                    {"type": "image", "data": b64_0, "mime_type": mime0},
                ]
                schema = POSTER_SCHEMA
                lbl = p0["poster_url"].split("/")[-1]
            else:
                req_input = [{"type": "text", "text": BATCH_POSTER_PROMPT}]
                for idx, (_p, _sha, b64, mime) in enumerate(entries):
                    req_input.append({"type": "text", "text": f"--- SAYFA {idx} ---"})
                    req_input.append({"type": "image", "data": b64, "mime_type": mime})
                schema = BATCH_POSTER_SCHEMA
                lbl = f"{len(entries)} afiş toplu"

            interaction = None
            used_model = self.model
            last_call_exc: Optional[Exception] = None
            timeout_sec = max(5.0, self.timeout_ms / 1000.0)
            rounds = self.retry_rounds if allow_split else 1
            resp_fmt = {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema,
            }
            for round_idx in range(rounds):
                for m_idx, m_name in enumerate(models_to_try):
                    try:
                        print(
                            f"  [Vision] Okunuyor ({m_name}, tur {round_idx + 1}/{rounds}): {lbl}",
                            flush=True,
                        )
                        create_kwargs: dict[str, Any] = {
                            "model": m_name,
                            "input": req_input,
                            "response_format": resp_fmt,
                            "store": False,
                            "timeout": timeout_sec,
                        }
                        if m_name in MINIMAL_THINKING_MODELS:
                            create_kwargs["generation_config"] = {"thinking_level": "minimal"}
                        interaction = client.interactions.create(**create_kwargs)
                        used_model = m_name
                        break
                    except Exception as call_exc:
                        last_call_exc = call_exc
                        err_s = f"{type(call_exc).__name__}: {call_exc}".lower()
                        if any(code in err_s for code in RETRYABLE_MARKERS):
                            if m_idx + 1 < len(models_to_try):
                                time.sleep(1.5 + random.uniform(0.0, 0.5))
                            continue
                        if allow_split and len(entries) > 1:
                            mid = len(entries) // 2
                            res_l, calls_l = _call_models(entries[:mid], allow_split=False)
                            res_r, calls_r = _call_models(entries[mid:], allow_split=False)
                            return res_l + res_r, calls_l + calls_r
                        return [{"ok": False, "poster": e[0], "error": _mask_err(call_exc)} for e in entries], 0
                if interaction is not None:
                    break
                if round_idx + 1 < rounds:
                    time.sleep(3.5 + random.uniform(0.0, 1.0))

            if interaction is None:
                if allow_split and len(entries) > 1:
                    mid = len(entries) // 2
                    res_l, calls_l = _call_models(entries[:mid], allow_split=False)
                    res_r, calls_r = _call_models(entries[mid:], allow_split=False)
                    return res_l + res_r, calls_l + calls_r
                return [
                    {"ok": False, "poster": e[0], "error": _mask_err(last_call_exc or RuntimeError("Vision failed"))}
                    for e in entries
                ], 0

            try:
                parsed = _parse_batch_output(interaction.output_text or "", len(entries))
            except Exception as parse_exc:
                if allow_split and len(entries) > 1:
                    mid = len(entries) // 2
                    res_l, calls_l = _call_models(entries[:mid], allow_split=False)
                    res_r, calls_r = _call_models(entries[mid:], allow_split=False)
                    return res_l + res_r, 1 + calls_l + calls_r
                return [{"ok": False, "poster": e[0], "error": _mask_err(parse_exc)} for e in entries], 1

            return [
                {
                    "ok": True,
                    "poster": entries[idx][0],
                    "sha256": entries[idx][1],
                    "items": parsed.get(idx, []),
                    "model": used_model,
                }
                for idx in range(len(entries))
            ], 1

        def _process_batch(batch: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
            downloaded: list[tuple[dict[str, Any], str, str, str]] = []
            dl_errors: list[dict[str, Any]] = []
            for p in batch:
                try:
                    img_bytes, content_type = self.http_client.get_bytes(p["poster_url"])
                    sha256 = hashlib.sha256(img_bytes).hexdigest()
                    mime_type = _guess_mime(p["poster_url"], content_type)
                    b64 = base64.b64encode(img_bytes).decode("utf-8")
                    downloaded.append((p, sha256, b64, mime_type))
                except Exception as exc:
                    dl_errors.append({"ok": False, "poster": p, "error": _mask_err(exc)})
            if not downloaded:
                return dl_errors, 0
            extracted, calls_made = _call_models(downloaded, allow_split=True)
            return dl_errors + extracted, calls_made

        def _commit_batch(batch_out: tuple[list[dict[str, Any]], int]) -> None:
            nonlocal api_calls, errors, last_error, cache_hits
            results, calls_made = batch_out
            api_calls += calls_made
            for res in results:
                p = res["poster"]
                m_stats = _pm(p["market"])
                if not res["ok"]:
                    errors += 1
                    last_error = res["error"]
                    continue

                sha256 = res["sha256"]
                cached_by_hash = self.db.get_cached_poster(p["poster_url"], sha256=sha256)
                if cached_by_hash is not None:
                    cache_hits += 1
                    m_stats["posters_cached"] += 1
                    before_n = len(offers)
                    self._items_to_offers(cached_by_hash, p, offers, filtered_counts, today)
                    m_stats["offers_kept"] += len(offers) - before_n
                    continue

                m_stats["posters_read"] += 1
                items = res["items"]
                self.db.save_poster(
                    poster_url=p["poster_url"],
                    sha256=sha256,
                    market=p["market"],
                    valid_from=p.get("valid_from"),
                    valid_to=p.get("valid_to"),
                    items=items,
                    model=res["model"],
                )
                before_n = len(offers)
                self._items_to_offers(items, p, offers, filtered_counts, today)
                m_stats["offers_kept"] += len(offers) - before_n

        # Phase 2: batched Vision extraction; commit to SQLite on main thread
        batches = [to_fetch[i : i + self.batch_size] for i in range(0, len(to_fetch), self.batch_size)]
        if len(batches) == 1 or self.max_workers == 1:
            for b in batches:
                _commit_batch(_process_batch(b))
        elif batches:
            worker_n = min(self.max_workers, len(batches))
            with ThreadPoolExecutor(max_workers=worker_n) as pool:
                futs = [pool.submit(_process_batch, b) for b in batches]
                for fut in as_completed(futs):
                    _commit_batch(fut.result())

        return {
            "offers": offers,
            "filtered_counts": filtered_counts,
            "per_market": per_market,
            "cache_hits": cache_hits,
            "api_calls": api_calls,
            "skipped_no_key": skipped_no_key,
            "errors": errors,
            "last_error": last_error,
        }

    def _items_to_offers(
        self,
        items: list[dict[str, Any]],
        meta: dict[str, Any],
        offers: list[Offer],
        filtered_counts: dict[str, int],
        today: Optional[date],
    ) -> None:
        for it in items:
            name = str(it.get("product_name", "")).strip()
            brand = str(it.get("brand", "")).strip()
            price = parse_price(it.get("campaign_price"))
            if not name or not price:
                continue
            keep, reason = self.snack_filter.evaluate(name, brand, require_snack_keyword=False)
            if not keep:
                filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
                continue
            gram_text = str(it.get("gram_text") or "")
            gram_val, unit_kind = parse_weight(f"{name} {gram_text}")
            reg = parse_price(it.get("regular_price"))
            cond = str(it.get("condition_text") or "").strip()
            offers.append(
                finalize_offer(
                    market=meta["market"],
                    source=meta.get("source", "gemini_vision"),
                    product_name=f"{brand} {name}".strip() if brand and brand.lower() not in name.lower() else name,
                    brand=brand,
                    checkout_price=price,
                    regular_price=reg,
                    gram_or_ml=gram_val,
                    unit_kind=unit_kind,
                    condition_text=cond,
                    date_text=meta.get("date_text", ""),
                    url=meta.get("url", ""),
                    poster_url=meta["poster_url"],
                    today=today,
                    extreme_only=(reason == "ok_extreme_only"),
                )
            )
