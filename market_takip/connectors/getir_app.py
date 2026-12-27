from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional

from ..db import MarketDB
from ..filters import SnackFilter
from ..models import ConditionType, GetirCampaign, Offer
from ..normalizer import ascii_fold, extract_pack_count, finalize_offer, parse_condition, parse_weight, tr_lower
from ..vision import MINIMAL_THINKING_MODELS, _read_windows_user_env

GETIR_SERVICE = "getir"
GETIRBUYUK_SERVICE = "getirbuyuk"
GETIR_SERVICE_META: dict[str, dict[str, str]] = {
    GETIR_SERVICE: {
        "market": "Getir",
        "source": "Getir Uygulama (Android)",
        "query_label": "Getir Uygulama",
        "url_scheme": "getir-app",
    },
    GETIRBUYUK_SERVICE: {
        "market": "GetirBüyük",
        "source": "GetirBüyük Uygulama (Android)",
        "query_label": "GetirBüyük Uygulama",
        "url_scheme": "getirbuyuk-app",
    },
}

GETIR_APP_MARKET = GETIR_SERVICE_META[GETIR_SERVICE]["market"]
GETIR_APP_SOURCE = GETIR_SERVICE_META[GETIR_SERVICE]["source"]
GETIR_APP_QUERY_LABEL = GETIR_SERVICE_META[GETIR_SERVICE]["query_label"]


def normalize_getir_service(service: str | None) -> str:
    raw = (service or GETIR_SERVICE).strip().lower().replace("ü", "u").replace(" ", "").replace("-", "").replace("_", "")
    if raw in ("getirbuyuk", "buyuk", "gb"):
        return GETIRBUYUK_SERVICE
    return GETIR_SERVICE


def getir_service_meta(service: str = GETIR_SERVICE) -> dict[str, str]:
    return GETIR_SERVICE_META[normalize_getir_service(service)]


def configured_getir_services(cfg: dict[str, Any]) -> list[str]:
    gcfg = _app_cfg(cfg)
    raw = gcfg.get("services")
    if isinstance(raw, list) and raw:
        out: list[str] = []
        for s in raw:
            svc = normalize_getir_service(str(s))
            if svc not in out:
                out.append(svc)
        return out or [GETIR_SERVICE, GETIRBUYUK_SERVICE]
    return [GETIR_SERVICE, GETIRBUYUK_SERVICE]


_UI_COUNT_CHIP_RE = re.compile(r"^\s*.+\(\d+\)\s*$")
_TUMU_COUNT_CHIP_RE = re.compile(r"^\s*tumu\s*\(\d+\)\s*$", re.IGNORECASE)
_CAMPAIGN_PROMO_RE = re.compile(
    r"(?:indirim|hediye|firsat|kampanya|kupon|kazan|ucretsiz|getirmesi\s*yok|getirme\s*ucreti\s*yok|"
    r"\d+\s*al\s*\d+\s*ode|\d+\s*al\s*(?:%\s*\d+|\d+\s*%)|2\.?\s*'?s?i\s*(?:%\s*\d+|\d+\s*%)|"
    r"sepette|varan|%\s*\d+|\d+\s*%|\d+(?:[.,]\d+)?\s*(?:tl|₺))",
    re.IGNORECASE,
)
_NON_SNACK_CAMPAIGN_TERMS: tuple[str, ...] = (
    # Pet food / care
    "whiskas", "pedigree", "dreamies", "felix", "pro plan", "kedi", "kopek", "mama", "evcil",
    # Personal care / hygiene / cleaning
    "kisisel bakim", "sampuan", "sac kremi", "dus jeli", "deodorant", "dis macunu", "dis fircasi",
    "sabun", "deterjan", "yumusatici", "camasir suyu", "bulasik", "temizlik", "tuvalet kagidi",
    "kagit havlu", "bebek bezi", "islak mendil", "ped ", "kozmetik", "cilt bakim",
    # Baby food / formula
    "devam sut", "bebek mamasi", "gerber", "sma", "aptamil", "biberon", "bebelac",
    # Dairy / breakfast staples / margarine / oils / pantry
    "sutas", "eker", "icim", "pinar", "yogurt", "ayran", "kefir", "peynir", "tereyag",
    "margarin", "terem", "aycicek yag", "zeytinyag", "makarna", "pirinc", "bulgur", "bakliyat",
    "yayla", "pestisit",
    # Beverages / tea / coffee (non-snack)
    "coca-cola", "coca cola", "cocacola", "pepsi", "fanta", "sprite", "icecek", "gazoz",
    "kola", "meyve suyu", "maden suyu", "soda", "salgam", "teakina", "cay", "kahve", "nescafe",
    "enerji icecegi", "red bull", "suyu",
    # Oat / granola / excluded bars
    "lifalif", "yulaf", "granola", "musli", "protein bar", "meyve bar",
)


def _word_in_text(hay_asc: str, term_asc: str) -> bool:
    t = ascii_fold(term_asc).strip()
    if not t:
        return False
    # Allow prefix matching for Turkish inflected stems like "devam sut" / "icecek" / "cay"
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?:l[ae]r[a-z]*)?(?![a-z0-9])", hay_asc))


def _contains_excluded_brand_or_term(text_asc: str, text_tr: str, snack_filter: SnackFilter | None) -> bool:
    if snack_filter is None:
        return False
    for group in (
        snack_filter.boycott_brands,
        snack_filter.excluded_brands,
        snack_filter.excluded_category_items,
        snack_filter.excluded_junk,
    ):
        for pat in group:
            p_asc = ascii_fold(pat).strip()
            p_tr = tr_lower(pat).strip()
            if not p_asc or len(p_asc) < 3:
                continue
            for hay, p in ((text_tr, p_tr), (text_asc, p_asc)):
                if re.search(rf"(?<![a-z0-9çğıöşü]){re.escape(p)}(?![a-z0-9çğıöşü])", hay):
                    return True
    return False


def is_relevant_getir_campaign(
    campaign: GetirCampaign,
    snack_filter: SnackFilter | None = None,
) -> bool:
    """Return True only for real basket/delivery/coupon promos or allowed snack promotions."""
    title = (campaign.title or "").strip()
    if not title:
        return False
    title_asc = ascii_fold(title)
    if _TUMU_COUNT_CHIP_RE.match(title_asc):
        return False

    combined = " ".join(p for p in (title, campaign.condition or "", campaign.raw_text or "") if p).strip()
    comb_tr = tr_lower(combined)
    comb_asc = ascii_fold(combined)
    has_numeric_promo = bool(
        campaign.free_delivery
        or campaign.min_basket is not None
        or campaign.discount_tl is not None
        or campaign.discount_pct is not None
    )
    has_promo_signal = has_numeric_promo or bool(_CAMPAIGN_PROMO_RE.search(comb_asc))

    # Drop UI count chips (e.g. 'Tümü (135)', 'Atıştırmalık (12)') when not carrying a real promo
    if not has_numeric_promo and campaign.kind == "OTHER" and _UI_COUNT_CHIP_RE.match(title_asc):
        return False

    # User coupons / general basket & delivery promos are relevant unless targeting excluded brands/categories
    is_coupon = (campaign.source or "").lower() == "coupon"
    is_general_basket = bool(
        campaign.free_delivery
        or (campaign.min_basket is not None and not any(_word_in_text(comb_asc, t) for t in _NON_SNACK_CAMPAIGN_TERMS))
    )

    # Check non-snack categories/brands and boycott/excluded brands
    if any(_word_in_text(comb_asc, t) for t in _NON_SNACK_CAMPAIGN_TERMS):
        return False
    if _contains_excluded_brand_or_term(comb_asc, comb_tr, snack_filter):
        return False

    if is_coupon or is_general_basket:
        return True

    # Dynamic cards and banners must carry an explicit promo signal (drop brand/feature tiles & ad-only banners)
    if not has_promo_signal:
        return False

    return True


def filter_getir_campaigns(
    campaigns: list[GetirCampaign],
    snack_filter: SnackFilter | None = None,
) -> list[GetirCampaign]:
    """Filter a list of GetirCampaign objects, keeping only relevant promos and deduplicating per service."""
    out: list[GetirCampaign] = []
    seen: set[tuple[str, str]] = set()
    for c in campaigns:
        if not is_relevant_getir_campaign(c, snack_filter):
            continue
        key = (normalize_getir_service(c.service), ascii_fold(c.title))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out

def _sanitize_address(raw_address: str, fallback: str = "Çankırı Merkez") -> str:
    raw = (raw_address or "").strip()
    if not raw:
        return ""
    try:
        from ..normalizer import sanitize_public_address  # type: ignore[attr-defined]

        return sanitize_public_address(raw, fallback=fallback)
    except ImportError:
        folded = ascii_fold(raw)
        if "cankiri" in folded and "merkez" in folded:
            return fallback
        if "cankiri" in folded:
            return "Çankırı"
        return fallback


_DEFAULT_APP_CFG: dict[str, Any] = {
    "enabled": True,
    "backend": "auto",
    "demo_path": "phone_worker",
    "a101_demo_path": "phone_worker",
    "serial": "",
    "max_queries": 40,
    "max_items_per_query": 12,
    "max_scrolls": 1,
    "max_per_query": 6,
    "cache_hours": 6,
    "scan_campaigns": True,
    "max_banners": 12,
    "services": [GETIR_SERVICE, GETIRBUYUK_SERVICE],
    "remote_url": "",
    "remote_token": "",
    "remote_timeout_sec": 480,
}


def _app_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    merged = dict(_DEFAULT_APP_CFG)
    raw = cfg.get("getir_app") or {}
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def _resolve_remote_info(cfg: dict[str, Any]) -> tuple[str, str, int, bool]:
    """Return (url, token, timeout_sec, is_dedicated_getir_url), falling back to A101 unified worker."""
    gcfg = _app_cfg(cfg)
    a1cfg = cfg.get("a101_app") if isinstance(cfg.get("a101_app"), dict) else {}
    dedicated_url = (os.environ.get("GETIR_REMOTE_URL") or str(gcfg.get("remote_url") or "")).strip()
    dedicated_tok = (os.environ.get("GETIR_REMOTE_TOKEN") or str(gcfg.get("remote_token") or "")).strip()
    if dedicated_url:
        token = dedicated_tok or (os.environ.get("A101_REMOTE_TOKEN") or str(a1cfg.get("remote_token") or "")).strip()
        return dedicated_url, token, int(gcfg.get("remote_timeout_sec", 480)), True
    shared_url = (os.environ.get("A101_REMOTE_URL") or str(a1cfg.get("remote_url") or "")).strip()
    shared_tok = dedicated_tok or (os.environ.get("A101_REMOTE_TOKEN") or str(a1cfg.get("remote_token") or "")).strip()
    return shared_url, shared_tok, int(gcfg.get("remote_timeout_sec", 480)), False


def _resolve_remote(cfg: dict[str, Any]) -> tuple[str, str, int]:
    url, token, timeout_sec, _ = _resolve_remote_info(cfg)
    return url, token, timeout_sec


def _parse_ready_devices(devices_stdout: str) -> list[str]:
    ready: list[str] = []
    for line in devices_stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            ready.append(parts[0])
    return ready


def _resolve_relative_path(raw: str, cfg: dict[str, Any]) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        base = Path(str(cfg.get("_project_root") or "."))
        path = (base / path).resolve()
    return path


def _ensure_demo_paths(gcfg: dict[str, Any], cfg: dict[str, Any] | None = None) -> tuple[Path | None, Path | None]:
    active_cfg = cfg or {}
    demo_raw = (os.environ.get("GETIR_DEMO_PATH") or str(gcfg.get("demo_path") or "phone_worker")).strip()
    a101_raw = (os.environ.get("A101_DEMO_PATH") or str(gcfg.get("a101_demo_path") or "phone_worker")).strip()
    demo_dir = _resolve_relative_path(demo_raw, active_cfg)
    a101_dir = _resolve_relative_path(a101_raw, active_cfg)
    for p in (a101_dir, demo_dir):
        if p.exists() and str(p) not in sys.path:
            sys.path.insert(0, str(p))
    return (demo_dir if demo_dir.exists() else None), (a101_dir if a101_dir.exists() else None)


def make_app_searcher(cfg: dict[str, Any], service: str = GETIR_SERVICE) -> Optional[Any]:
    """Build a reusable session callable backed by the Android Getir/GetirBüyük app via u2/ADB."""
    svc = normalize_getir_service(service)
    meta = getir_service_meta(svc)
    label = meta["query_label"]
    gcfg = _app_cfg(cfg)
    if not gcfg.get("enabled", True):
        print(f"[{label}] Ayarlarda devre dışı (enabled: false).", flush=True)
        return None
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"[{label}] CI ortamında (GITHUB_ACTIONS) atlandı.", flush=True)
        return None

    demo_dir, _ = _ensure_demo_paths(gcfg, cfg)
    if demo_dir is None:
        print(f"[{label}] Demo klasörü bulunamadı: {gcfg['demo_path']}", flush=True)
        return None

    try:
        from a101_demo import DEFAULT_ADB_PATH  # type: ignore[import-not-found]
        from a101_demo.adb import Adb  # type: ignore[import-not-found]
        from a101_demo.u2_driver import create_driver  # type: ignore[import-not-found]
        from getir_demo.flow import GetirSession  # type: ignore[import-not-found]
    except Exception as exc:
        print(f"[{label}] Demo modülü içe aktarılamadı: {exc}", flush=True)
        return None

    selectors_path = demo_dir / "getir_selectors.json"
    if not selectors_path.exists():
        selectors_path = demo_dir / "selectors.json"
    if not selectors_path.exists():
        print(f"[{label}] selectors.json bulunamadı: {selectors_path}", flush=True)
        return None
    selectors = json.loads(selectors_path.read_text(encoding="utf-8"))

    serial = (os.environ.get("GETIR_ADB_SERIAL") or str(gcfg.get("serial") or "")).strip() or None
    adb_probe = Adb(adb_path=DEFAULT_ADB_PATH, serial=None)
    try:
        proc = adb_probe.run("devices", check=False, timeout=10.0)
        devices_out = proc.stdout.decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"[{label}] ADB çalıştırılamadı: {exc}", flush=True)
        return None

    ready = _parse_ready_devices(devices_out)
    if not ready:
        print(f"[{label}] Hazır Android cihaz bulunamadı; {meta['market']} doğrulaması atlandı.", flush=True)
        return None
    if serial and serial not in ready:
        print(f"[{label}] İstenen cihaz ({serial}) hazır değil (bulunan: {', '.join(ready)}).", flush=True)
        return None

    target_serial = serial or ready[0]
    backend = str(gcfg.get("backend", "auto"))
    try:
        driver = create_driver(backend=backend, adb_path=DEFAULT_ADB_PATH, serial=target_serial)
    except Exception as exc:
        print(f"[{label}] Sürücü başlatılamadı ({backend}): {exc}", flush=True)
        return None

    try:
        session = GetirSession(driver=driver, selectors=selectors, close_on_exit=True, service=svc)
    except TypeError:
        session = GetirSession(driver=driver, selectors=selectors, close_on_exit=True)
    print(f"[{label}] Sürücü: {driver.driver_name} (servis={svc})", flush=True)
    max_items = int(gcfg.get("max_items_per_query", 12))
    max_scrolls = int(gcfg.get("max_scrolls", 1))
    max_banners = int(gcfg.get("max_banners", 12))
    banners_subdir = "banners" if svc == GETIR_SERVICE else f"banners_{svc}"

    class _SessionSearcher:
        service = svc

        def __call__(self, q: str) -> list[dict[str, Any]]:
            res = session.search(
                query=q,
                max_items=max_items,
                max_scrolls=max_scrolls,
                take_screenshots=False,
            )
            return list(res.get("items") or [])

        def scan_campaigns(self, include_banner_taps: bool = False) -> dict[str, Any]:
            return session.scan_campaigns(
                max_banners=max_banners,
                include_banner_taps=include_banner_taps,
                include_campaign_products=True,
                banners_dir=demo_dir / "output" / banners_subdir,
            )

        @property
        def address(self) -> str:
            return _sanitize_address(session.address)

        @property
        def delivery_eta(self) -> str:
            return session.delivery_eta

        @property
        def unavailable_reason(self) -> str:
            return str(getattr(session, "unavailable_reason", "") or "")

        def close(self) -> None:
            session.close()

    return _SessionSearcher()


_RAW_PACK_NOISE_RE = re.compile(
    r"(?:tl|₺|%|/\s*adet|al\s+\d|ode|indirim|sepette|tukendi|stokta)",
    re.IGNORECASE,
)


def _compose_getir_product_name(item: dict[str, Any]) -> str:
    """Ensure Getir `unit_text` (e.g. '2 x 62 g', 'x 2', '2 Adet') is preserved on product_name."""
    name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip()
    if not name:
        return ""

    unit_text = re.sub(r"\s+", " ", str(item.get("unit_text") or "")).strip()
    if unit_text and ascii_fold(unit_text) not in ascii_fold(name):
        name = f"{name} {unit_text}".strip()

    # Fallback: rescue weight/pack token from raw_texts when Android TextView missed unit_text
    if parse_weight(name)[0] is None and extract_pack_count(name) == 1:
        raw_texts = item.get("raw_texts")
        if isinstance(raw_texts, list):
            name_fold = ascii_fold(name)
            for entry in raw_texts:
                for part in re.split(r"[|\n]+", str(entry or "")):
                    seg = re.sub(r"\s+", " ", part).strip()
                    if not seg or len(seg) > 30:
                        continue
                    seg_fold = ascii_fold(seg)
                    if seg_fold in name_fold or _RAW_PACK_NOISE_RE.search(seg_fold):
                        continue
                    if parse_weight(seg)[0] is not None or extract_pack_count(seg) >= 2:
                        name = f"{name} {seg}".strip()
                        return name
    return name


def _build_condition_text(item: dict[str, Any]) -> str:
    badge = str(item.get("badge") or "").strip()
    mb = item.get("multi_buy")
    mb_text = str(mb["text"]).strip() if isinstance(mb, dict) and mb.get("text") else ""
    if badge:
        m_buy = re.search(r"(\d{1,3}(?:\.\d{3})*,\d{1,2}|\d+(?:[.,]\d{1,2})?)\s*TL['’]?ye\s*al", badge, re.IGNORECASE)
        if m_buy:
            return f"Sepette {m_buy.group(1)} TL"
        if mb_text:
            ct_b, eff_b, _ = parse_condition(badge, 100.0)
            if ct_b == ConditionType.CASH_SINGLE and eff_b == 100.0:
                return mb_text
        return badge
    if mb_text:
        return mb_text
    return ""


def getir_items_to_offers_with_stock(
    query: str,
    items: list[dict[str, Any]],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    max_per_query: int = 6,
    service: str = GETIR_SERVICE,
) -> tuple[list[Offer], list[dict[str, Any]]]:
    """Convert raw Getir/GetirBüyük app items into `(in_stock_offers, out_of_stock_items)`."""
    meta = getir_service_meta(service)
    market_name = meta["market"]
    source_base = meta["source"]
    url_scheme = meta["url_scheme"]
    ref_today = today or datetime.now().date()
    tokens = re.findall(r"[a-z0-9]+", ascii_fold(query)) if query else []
    anchor = next((t for t in tokens if len(t) >= 3), tokens[0] if tokens else "")

    offers: list[Offer] = []
    oos_items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, int, str]] = set()

    for item in items:
        name = _compose_getir_product_name(item)
        price = item.get("price")
        if not name or not price or float(price) <= 0:
            continue

        name_fold = re.sub(r"['’`]", "", ascii_fold(name))
        if anchor and anchor not in name_fold:
            continue

        brand = name.split()[0] if name.split() else ""
        is_camp = str(item.get("source") or "search") != "search" or not query
        keep, _ = snack_filter.evaluate(name, brand, require_snack_keyword=is_camp)
        if not keep:
            continue

        if item.get("in_stock") is False:
            oos_items.append(item)
            continue

        if len(offers) >= max_per_query:
            continue

        condition_text = _build_condition_text(item)
        old_raw = item.get("old_price")
        old_price = float(old_raw) if old_raw is not None and float(old_raw) > float(price) else None

        gram_val, unit_kind = parse_weight(name)
        src = source_base if item.get("source", "search") == "search" else f"{source_base} (Kampanya)"
        offer = finalize_offer(
            market=market_name,
            source=src,
            product_name=name,
            brand=brand,
            checkout_price=float(price),
            regular_price=old_price,
            gram_or_ml=gram_val,
            unit_kind=unit_kind,
            condition_text=condition_text,
            date_text="",
            url=f"{url_scheme}://search?q=" + urllib.parse.quote(query or "campaigns"),
            today=ref_today,
            is_snack_baseline=(old_price is None and not condition_text),
        )
        dedup_key = (offer.normalized_key, extract_pack_count(offer.product_name), offer.condition_type.value)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        offers.append(offer)

    return offers, oos_items


def getir_items_to_offers(
    query: str,
    items: list[dict[str, Any]],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    max_per_query: int = 6,
    service: str = GETIR_SERVICE,
) -> list[Offer]:
    """Filter raw Android Getir/GetirBüyük app items into in-stock `Offer` objects."""
    offers, _ = getir_items_to_offers_with_stock(
        query=query,
        items=items,
        snack_filter=snack_filter,
        today=today,
        max_per_query=max_per_query,
        service=service,
    )
    return offers


def _get_gemini_api_key() -> Optional[str]:
    return (
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or _read_windows_user_env("GEMINI_API_KEY")
        or _read_windows_user_env("GOOGLE_API_KEY")
    )


_BANNER_VISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "banners": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "banner_index": {"type": "integer"},
                    "relevant": {"type": "boolean"},
                    "title": {"type": "string"},
                    "kind": {"type": "string"},
                    "free_delivery": {"type": "boolean"},
                    "min_basket": {"type": ["number", "null"]},
                    "discount_tl": {"type": ["number", "null"]},
                    "discount_pct": {"type": ["integer", "null"]},
                    "condition": {"type": "string"},
                },
                "required": ["banner_index", "title", "kind", "free_delivery"],
            },
        }
    },
    "required": ["banners"],
}


def enrich_banners_with_vision(
    banners: list[dict[str, Any]],
    cfg: dict[str, Any],
    db: Optional[MarketDB] = None,
    address: str = "",
    delivery_eta: str = "",
    service: str = GETIR_SERVICE,
    snack_filter: Optional[SnackFilter] = None,
) -> list[GetirCampaign]:
    """Read text-less Getir/GetirBüyük home banner images via Gemini Vision with SHA-256 SQLite caching."""
    if not banners:
        return []
    svc = normalize_getir_service(service)
    meta = getir_service_meta(svc)
    active_filter = snack_filter or SnackFilter(cfg)

    g_cfg = cfg.get("gemini", {})
    model = str(g_cfg.get("model", "gemini-3.1-flash-lite"))
    timeout_ms = int(g_cfg.get("timeout_ms", 25000))
    cached_raw: list[dict[str, Any]] = []
    uncached: list[dict[str, Any]] = []

    for b in banners:
        img_hash = str(b.get("hash") or "").strip()
        if not img_hash:
            continue
        cache_url = f"getir-banner://{img_hash}"
        if db is not None:
            hit = db.get_cached_poster(cache_url, sha256=img_hash)
            if hit is not None:
                cached_raw.extend(hit)
                continue
        shot = str(b.get("screenshot") or "").strip()
        b64_raw = str(b.get("png_b64") or "").strip()
        if b64_raw or (shot and Path(shot).exists()):
            uncached.append(b)

    if uncached:
        api_key = _get_gemini_api_key()
        if api_key:
            try:
                from google import genai  # type: ignore[import-not-found]

                client = genai.Client(
                    api_key=api_key,
                    http_options={"timeout": timeout_ms, "retry_options": {"attempts": 1}},
                )
                prompt = (
                    f"Aşağıdaki {meta['market']} ana sayfa banner görsellerini incele. "
                    "YALNIZCA şu iki tür gerçek kampanya için relevant=true döndür: "
                    "(1) Genel sepet indirimi, kupon veya ücretsiz teslimat/getirme ücreti yok kampanyaları; "
                    "(2) İzin verilen atıştırmalık ürün indirimleri (cips, çikolata, gofret, kek, şekerleme, dondurma — "
                    "Ülker/Yıldız/Bizim boykot, Torku, Nestlé, Daphne ve Eti Lifalif/yulaf/granola bar hariç). "
                    "Evcil hayvan maması (Whiskas/Pedigree/Dreamies), bebek devam sütü/mama (SMA/Gerber), "
                    "kişisel bakım/temizlik, süt/kahvaltılık/yağ (Sütaş/Eker/Bizim/Terem), çay/kahve/içecek (Coca-Cola/Teakina) "
                    "ve somut indirim içermeyen salt reklam/marka banner'ları için relevant=false döndür. "
                    "Her banner_index (0..N-1) için relevant, kısa başlık (title), "
                    "kind (BASKET_DISCOUNT, FREE_DELIVERY, PRODUCT veya OTHER), "
                    "free_delivery, min_basket, discount_tl, discount_pct ve varsa condition JSON döndür."
                )
                req_input: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
                for idx, b in enumerate(uncached):
                    b64 = str(b.get("png_b64") or "").strip()
                    if not b64:
                        b64 = base64.b64encode(Path(b["screenshot"]).read_bytes()).decode("utf-8")
                    req_input.append({"type": "text", "text": f"--- BANNER {idx} ---"})
                    req_input.append({"type": "image", "data": b64, "mime_type": "image/png"})

                create_kwargs: dict[str, Any] = {
                    "model": model,
                    "input": req_input,
                    "response_format": {
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": _BANNER_VISION_SCHEMA,
                    },
                    "store": False,
                    "timeout": max(5.0, timeout_ms / 1000.0),
                }
                if model in MINIMAL_THINKING_MODELS:
                    create_kwargs["generation_config"] = {"thinking_level": "minimal"}

                interaction = client.interactions.create(**create_kwargs)
                parsed = json.loads(interaction.output_text or '{"banners": []}')
                by_idx: dict[int, list[dict[str, Any]]] = {i: [] for i in range(len(uncached))}
                for item in parsed.get("banners") or []:
                    b_idx = item.get("banner_index")
                    if item.get("relevant") is False:
                        continue
                    if isinstance(b_idx, int) and 0 <= b_idx < len(uncached) and str(item.get("title") or "").strip():
                        cond_s = str(item.get("condition") or "").strip()
                        if cond_s.lower() in ("null", "none"):
                            cond_s = ""
                        by_idx[b_idx].append(
                            {
                                "title": str(item["title"]).strip(),
                                "kind": str(item.get("kind") or "OTHER"),
                                "free_delivery": bool(item.get("free_delivery", False)),
                                "min_basket": item.get("min_basket"),
                                "discount_tl": item.get("discount_tl"),
                                "discount_pct": item.get("discount_pct"),
                                "condition": cond_s,
                                "source": "banner_vision",
                                "service": svc,
                            }
                        )
                for idx, b in enumerate(uncached):
                    img_hash = str(b["hash"])
                    entries = by_idx.get(idx, [])
                    if db is not None:
                        db.save_poster(f"getir-banner://{img_hash}", img_hash, meta["market"], None, None, entries, model)
                    cached_raw.extend(entries)
            except Exception as exc:
                print(f"[{meta['query_label']}] Banner Vision okunamadı ({exc}); metin tabanlı devam ediliyor.", flush=True)

    return campaigns_payload_to_models(
        cached_raw,
        address=address,
        delivery_eta=delivery_eta,
        service=svc,
        snack_filter=active_filter,
    )


def campaigns_payload_to_models(
    raw_campaigns: list[dict[str, Any]],
    address: str = "",
    delivery_eta: str = "",
    service: str = GETIR_SERVICE,
    snack_filter: Optional[SnackFilter] = None,
) -> list[GetirCampaign]:
    default_svc = normalize_getir_service(service)
    public_address = _sanitize_address(address)
    out: list[GetirCampaign] = []
    seen: set[tuple[str, str]] = set()
    for c in raw_campaigns:
        if c.get("relevant") is False:
            continue
        title = str(c.get("title") or "").strip()
        if not title:
            continue
        svc = normalize_getir_service(str(c.get("service") or default_svc))
        key = (svc, ascii_fold(title))
        if key in seen:
            continue
        model = GetirCampaign(
            title=title,
            kind=str(c.get("kind") or "OTHER"),
            free_delivery=bool(c.get("free_delivery", False)),
            min_basket=float(c["min_basket"]) if c.get("min_basket") is not None else None,
            discount_tl=float(c["discount_tl"]) if c.get("discount_tl") is not None else None,
            discount_pct=int(c["discount_pct"]) if c.get("discount_pct") is not None else None,
            condition=str(c.get("condition") or ""),
            valid_text=str(c.get("valid_text") or ""),
            raw_text=str(c.get("raw_text") or title),
            address=public_address,
            delivery_eta=delivery_eta,
            source=str(c.get("source") or ""),
            service=svc,
        )
        if not is_relevant_getir_campaign(model, snack_filter):
            continue
        seen.add(key)
        out.append(model)
    return out


def _post_remote_json(
    primary_url: str,
    fallback_url: str | None,
    payload: bytes,
    headers: dict[str, str],
    timeout_sec: int,
) -> dict[str, Any]:
    req = urllib.request.Request(primary_url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and fallback_url:
            fb_req = urllib.request.Request(fallback_url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(fb_req, timeout=timeout_sec) as resp:
                return json.loads(resp.read().decode("utf-8"))
        raise


def search_getir_remote(
    queries: list[str],
    snack_filter: SnackFilter,
    cfg: dict[str, Any],
    today: Optional[date],
    remote_url: str,
    remote_token: str,
    timeout_sec: int = 480,
    include_campaigns: bool = True,
    service: str = GETIR_SERVICE,
    allow_legacy_fallback: bool = False,
) -> dict[str, Any]:
    """Query an on-device unified or legacy Getir/GetirBüyük HTTP worker over Tailscale or LAN."""
    svc = normalize_getir_service(service)
    meta = getir_service_meta(svc)
    label = meta["query_label"]
    empty: dict[str, Any] = {
        "service": svc,
        "offers": [],
        "checked": [],
        "oos_items": [],
        "campaigns": [],
        "campaign_offers": [],
        "banners": [],
        "address": "",
        "delivery_eta": "",
        "unavailable_reason": "",
    }
    if not queries and not include_campaigns:
        return empty
    gcfg = _app_cfg(cfg)
    ref_today = today or datetime.now().date()
    max_items = int(gcfg.get("max_items_per_query", 12))
    max_scrolls = int(gcfg.get("max_scrolls", 1))
    max_per_query = int(gcfg.get("max_per_query", 6))
    max_banners = int(gcfg.get("max_banners", 12))

    base_url = remote_url.rstrip("/")
    endpoint = f"{base_url}/getir/search"
    legacy_endpoint = f"{base_url}/search" if allow_legacy_fallback else None
    print(f"[{label}] Uzak telefon sorgulanıyor ({len(queries)} sorgu): {endpoint}", flush=True)

    payload = json.dumps(
        {
            "service": svc,
            "queries": queries,
            "max_items": max_items,
            "max_scrolls": max_scrolls,
            "include_campaigns": include_campaigns and bool(gcfg.get("scan_campaigns", True)),
            "max_banners": max_banners,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if remote_token:
        headers["Authorization"] = f"Bearer {remote_token}"

    try:
        data = _post_remote_json(endpoint, legacy_endpoint, payload, headers, timeout_sec)
    except Exception as exc:
        print(f"[{label}] Uzak telefon erişilemedi ({exc}); doğrulama atlandı.", flush=True)
        return empty

    if data.get("unavailable"):
        reason = str(data.get("unavailable_reason") or f"{meta['market']} bu bölgede kullanılamıyor")
        print(f"[{label}] Bölgede kullanılamıyor: {reason}", flush=True)
        empty["unavailable_reason"] = reason
        return empty

    results = data.get("results") or {}
    errors = data.get("errors") or {}
    address = _sanitize_address(str(data.get("address") or ""))
    delivery_eta = str(data.get("delivery_eta") or "")
    banners_raw = list(data.get("banners") or [])

    found_offers: list[Offer] = []
    oos_all: list[dict[str, Any]] = []
    checked: list[tuple[str, int]] = []

    for q in queries:
        if q in errors:
            print(f"[{label}] Uzak sorgu hatası ('{q}'): {errors[q]}", flush=True)
            continue
        if q not in results:
            continue
        raw_items = results.get(q) or []
        q_offers, q_oos = getir_items_to_offers_with_stock(
            query=q,
            items=raw_items,
            snack_filter=snack_filter,
            today=ref_today,
            max_per_query=max_per_query,
            service=svc,
        )
        found_offers.extend(q_offers)
        oos_all.extend(q_oos)
        checked.append((q, len(q_offers)))

    campaigns = campaigns_payload_to_models(
        list(data.get("campaigns") or []),
        address=address,
        delivery_eta=delivery_eta,
        service=svc,
        snack_filter=snack_filter,
    )
    camp_offers, _ = getir_items_to_offers_with_stock(
        query="",
        items=list(data.get("campaign_items") or []),
        snack_filter=snack_filter,
        today=ref_today,
        max_per_query=20,
        service=svc,
    )

    elapsed = data.get("elapsed_sec")
    print(
        f"[{label}] Uzak telefon tamamlandı: {len(checked)}/{len(queries)} sorgu, "
        f"{len(found_offers)} ürün, {len(campaigns)} kampanya, {len(banners_raw)} banner ({elapsed}s).",
        flush=True,
    )
    return {
        "service": svc,
        "offers": found_offers,
        "checked": checked,
        "oos_items": oos_all,
        "campaigns": campaigns,
        "campaign_offers": camp_offers,
        "banners": banners_raw,
        "address": address,
        "delivery_eta": delivery_eta,
        "unavailable_reason": "",
    }


def _is_unavailable_exc(exc: Exception) -> str | None:
    if type(exc).__name__ == "GetirServiceUnavailableError":
        return str(getattr(exc, "reason", None) or exc)
    return None


def search_getir_app_bundle(
    queries: list[str],
    snack_filter: SnackFilter,
    cfg: dict[str, Any],
    today: Optional[date] = None,
    searcher: Optional[Callable[[str], list[dict[str, Any]]]] = None,
    include_campaigns: bool = True,
    db: Optional[MarketDB] = None,
    enable_vision: bool = True,
    tap_banners: Optional[bool] = None,
    service: str = GETIR_SERVICE,
) -> dict[str, Any]:
    """Run targeted searches + optional campaign scan in the Getir or GetirBüyük Android app."""
    svc = normalize_getir_service(service)
    meta = getir_service_meta(svc)
    label = meta["query_label"]
    gcfg = _app_cfg(cfg)
    ref_today = today or datetime.now().date()
    max_queries = int(gcfg.get("max_queries", 40))
    max_per_query = int(gcfg.get("max_per_query", 6))

    deduped: list[str] = []
    seen_q: set[str] = set()
    for raw_q in queries:
        q = raw_q.strip()
        if not q or q in seen_q:
            continue
        seen_q.add(q)
        deduped.append(q)
        if len(deduped) >= max_queries:
            break

    empty: dict[str, Any] = {
        "service": svc,
        "offers": [],
        "checked": [],
        "oos_items": [],
        "campaigns": [],
        "campaign_offers": [],
        "banners": [],
        "address": "",
        "delivery_eta": "",
        "unavailable_reason": "",
    }
    if not deduped and not include_campaigns:
        return empty

    remote_url, remote_token, remote_timeout, is_dedicated = _resolve_remote_info(cfg)
    if searcher is None and remote_url and gcfg.get("enabled", True) and (deduped or include_campaigns):
        res = search_getir_remote(
            queries=deduped,
            snack_filter=snack_filter,
            cfg=cfg,
            today=ref_today,
            remote_url=remote_url,
            remote_token=remote_token,
            timeout_sec=remote_timeout,
            include_campaigns=include_campaigns,
            service=svc,
            allow_legacy_fallback=is_dedicated,
        )
        if enable_vision and res.get("banners"):
            vis_camps = enrich_banners_with_vision(
                list(res["banners"]),
                cfg,
                db=db,
                address=str(res.get("address") or ""),
                delivery_eta=str(res.get("delivery_eta") or ""),
                service=svc,
                snack_filter=snack_filter,
            )
            seen_ct = {ascii_fold(c.title) for c in res["campaigns"]}
            for vc in vis_camps:
                if ascii_fold(vc.title) not in seen_ct:
                    seen_ct.add(ascii_fold(vc.title))
                    res["campaigns"].append(vc)
        return res

    active_searcher = searcher or make_app_searcher(cfg, service=svc)
    if active_searcher is None:
        return empty

    found_offers: list[Offer] = []
    oos_all: list[dict[str, Any]] = []
    checked: list[tuple[str, int]] = []
    campaigns: list[GetirCampaign] = []
    campaign_offers: list[Offer] = []
    banners_raw: list[dict[str, Any]] = []
    address = ""
    delivery_eta = ""
    unavailable_reason = ""
    consecutive_failures = 0
    owns_session = searcher is None

    try:
        # Run campaign scan BEFORE search loop (app launches on Home, avoiding extra tab switches & keyboard state)
        if include_campaigns and gcfg.get("scan_campaigns", True) and hasattr(active_searcher, "scan_campaigns"):
            try:
                use_taps = (not (enable_vision and bool(_get_gemini_api_key()))) if tap_banners is None else tap_banners
                try:
                    c_res = active_searcher.scan_campaigns(include_banner_taps=use_taps)  # type: ignore[attr-defined]
                except TypeError:
                    c_res = active_searcher.scan_campaigns()  # type: ignore[attr-defined]
                address = _sanitize_address(str(c_res.get("address") or getattr(active_searcher, "address", "") or ""))
                delivery_eta = str(c_res.get("delivery_eta") or getattr(active_searcher, "delivery_eta", "") or "")
                banners_raw = list(c_res.get("banners") or [])
                campaigns = campaigns_payload_to_models(
                    list(c_res.get("campaigns") or []),
                    address=address,
                    delivery_eta=delivery_eta,
                    service=svc,
                    snack_filter=snack_filter,
                )
                if enable_vision and c_res.get("banners"):
                    vis_camps = enrich_banners_with_vision(
                        list(c_res["banners"]),
                        cfg,
                        db=db,
                        address=address,
                        delivery_eta=delivery_eta,
                        service=svc,
                        snack_filter=snack_filter,
                    )
                    seen_ct = {ascii_fold(c.title) for c in campaigns}
                    for vc in vis_camps:
                        if ascii_fold(vc.title) not in seen_ct:
                            seen_ct.add(ascii_fold(vc.title))
                            campaigns.append(vc)
                campaign_offers, _ = getir_items_to_offers_with_stock(
                    query="",
                    items=list(c_res.get("campaign_items") or []),
                    snack_filter=snack_filter,
                    today=ref_today,
                    max_per_query=20,
                    service=svc,
                )
                print(
                    f"[{label}] Kampanya taraması: {len(campaigns)} kampanya, "
                    f"{len(campaign_offers)} atıştırmalık fırsat (adres={'OK' if address else 'yok'})",
                    flush=True,
                )
            except Exception as exc:
                unavail = _is_unavailable_exc(exc)
                if unavail is not None:
                    unavailable_reason = unavail
                    print(f"[{label}] Bölgede kullanılamıyor: {unavailable_reason}", flush=True)
                    return {
                        **empty,
                        "unavailable_reason": unavailable_reason,
                    }
                print(f"[{label}] Kampanya taraması hatası: {exc}", flush=True)

        for idx, q in enumerate(deduped, 1):
            t_q = time.monotonic()
            try:
                raw_items = active_searcher(q)
                consecutive_failures = 0
            except Exception as exc:
                unavail = _is_unavailable_exc(exc)
                if unavail is not None:
                    unavailable_reason = unavail
                    print(f"[{label}] Bölgede kullanılamıyor: {unavailable_reason}", flush=True)
                    break
                dt = time.monotonic() - t_q
                print(f"[{label}] ({idx}/{len(deduped)}) '{q}' Hata ({dt:.1f}s): {exc}", flush=True)
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    print(f"[{label}] Art arda 3 hata oluştu, kalan sorgular durduruluyor.", flush=True)
                    break
                continue

            q_offers, q_oos = getir_items_to_offers_with_stock(
                query=q,
                items=raw_items,
                snack_filter=snack_filter,
                today=ref_today,
                max_per_query=max_per_query,
                service=svc,
            )
            dt = time.monotonic() - t_q
            oos_note = f", {len(q_oos)} stok yok" if q_oos else ""
            print(
                f"[{label}] ({idx}/{len(deduped)}) '{q}' -> {len(q_offers)} ürün{oos_note} ({dt:.1f}s)",
                flush=True,
            )
            found_offers.extend(q_offers)
            oos_all.extend(q_oos)
            checked.append((q, len(q_offers)))

        if not address:
            address = _sanitize_address(str(getattr(active_searcher, "address", "") or ""))
        if not delivery_eta:
            delivery_eta = str(getattr(active_searcher, "delivery_eta", "") or "")
        if not unavailable_reason:
            unavailable_reason = str(getattr(active_searcher, "unavailable_reason", "") or "")
    finally:
        if owns_session and hasattr(active_searcher, "close"):
            try:
                active_searcher.close()  # type: ignore[attr-defined]
            except Exception:
                pass

    return {
        "service": svc,
        "offers": found_offers,
        "checked": checked,
        "oos_items": oos_all,
        "campaigns": campaigns,
        "campaign_offers": campaign_offers,
        "banners": banners_raw,
        "address": address,
        "delivery_eta": delivery_eta,
        "unavailable_reason": unavailable_reason,
    }


def search_getir_app_for_queries(
    queries: list[str],
    snack_filter: SnackFilter,
    cfg: dict[str, Any],
    today: Optional[date] = None,
    searcher: Optional[Callable[[str], list[dict[str, Any]]]] = None,
    service: str = GETIR_SERVICE,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Run targeted searches in the Android Getir/GetirBüyük app (remote HTTP or local u2/ADB)."""
    res = search_getir_app_bundle(
        queries=queries,
        snack_filter=snack_filter,
        cfg=cfg,
        today=today,
        searcher=searcher,
        include_campaigns=False,
        service=service,
    )
    return list(res["offers"]), list(res["checked"])


def fetch_getir_campaigns(
    cfg: dict[str, Any],
    db: Optional[MarketDB] = None,
    enable_vision: bool = True,
    tap_banners: Optional[bool] = None,
    service: str = GETIR_SERVICE,
    snack_filter: Optional[SnackFilter] = None,
) -> dict[str, Any]:
    """Fetch active Getir/GetirBüyük campaigns, banners and address info (remote or local)."""
    svc = normalize_getir_service(service)
    meta = getir_service_meta(svc)
    label = meta["query_label"]
    active_filter = snack_filter or SnackFilter(cfg)
    gcfg = _app_cfg(cfg)
    remote_url, remote_token, remote_timeout, is_dedicated = _resolve_remote_info(cfg)
    empty = {
        "service": svc,
        "address": "",
        "delivery_eta": "",
        "campaigns": [],
        "banners": [],
        "campaign_items": [],
        "unavailable_reason": "",
    }
    if remote_url and gcfg.get("enabled", True):
        base_url = remote_url.rstrip("/")
        endpoint = f"{base_url}/getir/campaigns"
        legacy_endpoint = f"{base_url}/campaigns" if is_dedicated else None
        headers = {"Content-Type": "application/json"}
        if remote_token:
            headers["Authorization"] = f"Bearer {remote_token}"
        body = json.dumps({"service": svc, "max_banners": int(gcfg.get("max_banners", 12))}).encode("utf-8")
        try:
            data = _post_remote_json(endpoint, legacy_endpoint, body, headers, remote_timeout)
            if data.get("unavailable"):
                empty["unavailable_reason"] = str(data.get("unavailable_reason") or f"{meta['market']} bu bölgede kullanılamıyor")
                return empty
            addr = _sanitize_address(str(data.get("address") or ""))
            eta = str(data.get("delivery_eta") or "")
            camps = campaigns_payload_to_models(
                list(data.get("campaigns") or []),
                address=addr,
                delivery_eta=eta,
                service=svc,
                snack_filter=active_filter,
            )
            banners_raw = list(data.get("banners") or [])
            if enable_vision and banners_raw:
                vis_camps = enrich_banners_with_vision(
                    banners_raw,
                    cfg,
                    db=db,
                    address=addr,
                    delivery_eta=eta,
                    service=svc,
                    snack_filter=active_filter,
                )
                seen_ct = {ascii_fold(c.title) for c in camps}
                for vc in vis_camps:
                    if ascii_fold(vc.title) not in seen_ct:
                        seen_ct.add(ascii_fold(vc.title))
                        camps.append(vc)
            return {
                "service": svc,
                "address": addr,
                "delivery_eta": eta,
                "campaigns": camps,
                "banners": banners_raw,
                "campaign_items": list(data.get("campaign_items") or []),
                "unavailable_reason": "",
            }
        except Exception as exc:
            print(f"[{label}] Uzak kampanya taraması başarısız ({exc}).", flush=True)
            return empty

    searcher = make_app_searcher(cfg, service=svc)
    if searcher is None:
        return empty
    try:
        use_taps = (not (enable_vision and bool(_get_gemini_api_key()))) if tap_banners is None else tap_banners
        try:
            data = searcher.scan_campaigns(include_banner_taps=use_taps)
        except TypeError:
            data = searcher.scan_campaigns()
        addr = _sanitize_address(str(data.get("address") or getattr(searcher, "address", "") or ""))
        eta = str(data.get("delivery_eta") or getattr(searcher, "delivery_eta", "") or "")
        camps = campaigns_payload_to_models(
            list(data.get("campaigns") or []),
            address=addr,
            delivery_eta=eta,
            service=svc,
            snack_filter=active_filter,
        )
        if enable_vision and data.get("banners"):
            vis_camps = enrich_banners_with_vision(
                list(data["banners"]),
                cfg,
                db=db,
                address=addr,
                delivery_eta=eta,
                service=svc,
                snack_filter=active_filter,
            )
            seen_ct = {ascii_fold(c.title) for c in camps}
            for vc in vis_camps:
                if ascii_fold(vc.title) not in seen_ct:
                    seen_ct.add(ascii_fold(vc.title))
                    camps.append(vc)
        return {
            "service": svc,
            "address": addr,
            "delivery_eta": eta,
            "campaigns": camps,
            "banners": list(data.get("banners") or []),
            "campaign_items": list(data.get("campaign_items") or []),
            "unavailable_reason": "",
        }
    except Exception as exc:
        unavail = _is_unavailable_exc(exc)
        if unavail is not None:
            print(f"[{label}] Bölgede kullanılamıyor: {unavail}", flush=True)
            empty["unavailable_reason"] = unavail
            return empty
        raise
    finally:
        if hasattr(searcher, "close"):
            searcher.close()
