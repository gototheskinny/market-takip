from __future__ import annotations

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

from ..filters import SnackFilter
from ..models import Offer
from ..normalizer import ascii_fold, finalize_offer, parse_weight

A101_APP_MARKET = "A101"
A101_APP_SOURCE = "A101 Uygulama (Android)"
A101_APP_QUERY_LABEL = "A101 Uygulama"

_DEFAULT_APP_CFG: dict[str, Any] = {
    "enabled": True,
    "backend": "auto",
    "demo_path": "phone_worker",
    "serial": "",
    "max_queries": 40,
    "max_items_per_query": 12,
    "max_scrolls": 1,
    "max_per_query": 6,
    "cache_hours": 12,
    "remote_url": "",
    "remote_token": "",
    "remote_timeout_sec": 480,
}


def _resolve_demo_path(cfg: dict[str, Any], acfg: dict[str, Any]) -> Path:
    raw = (os.environ.get("A101_DEMO_PATH") or str(acfg.get("demo_path") or "phone_worker")).strip()
    path = Path(raw)
    if not path.is_absolute():
        base = Path(str(cfg.get("_project_root") or "."))
        path = (base / path).resolve()
    return path


def _app_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    merged = dict(_DEFAULT_APP_CFG)
    raw = cfg.get("a101_app") or {}
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def _resolve_remote(cfg: dict[str, Any]) -> tuple[str, str, int]:
    acfg = _app_cfg(cfg)
    url = (os.environ.get("A101_REMOTE_URL") or str(acfg.get("remote_url") or "")).strip()
    token = (os.environ.get("A101_REMOTE_TOKEN") or str(acfg.get("remote_token") or "")).strip()
    timeout_sec = int(acfg.get("remote_timeout_sec", 300))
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


def make_app_searcher(cfg: dict[str, Any]) -> Optional[Callable[[str], list[dict[str, Any]]]]:
    """Build a callable `query -> list[dict]` backed by the Android A101 demo via ADB."""
    acfg = _app_cfg(cfg)
    if not acfg.get("enabled", True):
        print("[A101 Uygulama] Ayarlarda devre dışı (enabled: false).", flush=True)
        return None
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print("[A101 Uygulama] CI ortamında (GITHUB_ACTIONS) atlandı.", flush=True)
        return None

    demo_dir = _resolve_demo_path(cfg, acfg)
    if not demo_dir.exists():
        print(f"[A101 Uygulama] Demo klasörü bulunamadı: {demo_dir}", flush=True)
        return None

    demo_str = str(demo_dir)
    if demo_str not in sys.path:
        sys.path.insert(0, demo_str)

    try:
        from a101_demo import DEFAULT_ADB_PATH  # type: ignore[import-not-found]
        from a101_demo.adb import Adb  # type: ignore[import-not-found]
        from a101_demo.flow import A101Session  # type: ignore[import-not-found]
        from a101_demo.u2_driver import create_driver  # type: ignore[import-not-found]
    except Exception as exc:
        print(f"[A101 Uygulama] Demo modülü içe aktarılamadı: {exc}", flush=True)
        return None

    selectors_path = demo_dir / "a101_selectors.json"
    if not selectors_path.exists():
        selectors_path = demo_dir / "selectors.json"
    if not selectors_path.exists():
        print(f"[A101 Uygulama] selectors.json bulunamadı: {selectors_path}", flush=True)
        return None
    selectors = json.loads(selectors_path.read_text(encoding="utf-8"))

    serial = (os.environ.get("A101_ADB_SERIAL") or str(acfg.get("serial") or "")).strip() or None
    adb_probe = Adb(adb_path=DEFAULT_ADB_PATH, serial=None)
    try:
        proc = adb_probe.run("devices", check=False, timeout=10.0)
        devices_out = proc.stdout.decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"[A101 Uygulama] ADB çalıştırılamadı: {exc}", flush=True)
        return None

    ready = _parse_ready_devices(devices_out)
    if not ready:
        print("[A101 Uygulama] Hazır Android cihaz bulunamadı; telefon doğrulaması atlandı.", flush=True)
        return None
    if serial and serial not in ready:
        print(f"[A101 Uygulama] İstenen cihaz ({serial}) hazır değil (bulunan: {', '.join(ready)}).", flush=True)
        return None

    target_serial = serial or ready[0]
    backend = str(acfg.get("backend", "auto"))
    try:
        driver = create_driver(backend=backend, adb_path=DEFAULT_ADB_PATH, serial=target_serial)
    except Exception as exc:
        print(f"[A101 Uygulama] Sürücü başlatılamadı ({backend}): {exc}", flush=True)
        return None

    session = A101Session(driver=driver, selectors=selectors, close_on_exit=True)
    print(f"[A101 Uygulama] Sürücü: {driver.driver_name} (oturum yeniden kullanılacak)", flush=True)
    max_items = int(acfg.get("max_items_per_query", 12))
    max_scrolls = int(acfg.get("max_scrolls", 1))

    class _SessionSearcher:
        def __call__(self, q: str) -> list[dict[str, Any]]:
            res = session.search(
                query=q,
                max_items=max_items,
                max_scrolls=max_scrolls,
                take_screenshots=False,
            )
            return list(res.get("items") or [])

        def close(self) -> None:
            session.close()

    return _SessionSearcher()


def app_items_to_offers(
    query: str,
    items: list[dict[str, Any]],
    snack_filter: SnackFilter,
    today: Optional[date] = None,
    max_per_query: int = 6,
) -> list[Offer]:
    """Filter raw Android app search items for query relevance & snack rules, returning Offers."""
    ref_today = today or datetime.now().date()
    tokens = re.findall(r"[a-z0-9]+", ascii_fold(query))
    anchor = next((t for t in tokens if len(t) >= 3), tokens[0] if tokens else "")

    offers: list[Offer] = []
    seen_keys: set[str] = set()

    for item in items:
        if len(offers) >= max_per_query:
            break
        name = str(item.get("name") or "").strip()
        price = item.get("price")
        if not name or not price or float(price) <= 0:
            continue

        name_fold = ascii_fold(name)
        if anchor and anchor not in name_fold:
            continue

        brand = name.split()[0] if name.split() else ""
        keep, _ = snack_filter.evaluate(name, brand, require_snack_keyword=False)
        if not keep:
            continue

        raw_texts = [str(t) for t in (item.get("raw_texts") or [])]
        has_sepette = any("sepette" in t.casefold() for t in raw_texts)
        condition_text = "10 TL ve Üzeri" if has_sepette else ""

        old_raw = item.get("old_price")
        old_price = float(old_raw) if old_raw is not None and float(old_raw) > float(price) else None

        gram_val, unit_kind = parse_weight(name)
        offer = finalize_offer(
            market=A101_APP_MARKET,
            source=A101_APP_SOURCE,
            product_name=name,
            brand=brand,
            checkout_price=float(price),
            regular_price=old_price,
            gram_or_ml=gram_val,
            unit_kind=unit_kind,
            condition_text=condition_text,
            date_text="",
            url="a101-app://search?q=" + urllib.parse.quote(query),
            today=ref_today,
            is_snack_baseline=(old_price is None and not condition_text),
        )
        if offer.normalized_key in seen_keys:
            continue
        seen_keys.add(offer.normalized_key)
        offers.append(offer)

    return offers


def search_a101_remote(
    queries: list[str],
    snack_filter: SnackFilter,
    cfg: dict[str, Any],
    today: Optional[date],
    remote_url: str,
    remote_token: str,
    timeout_sec: int = 300,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Query an on-device A101 HTTP worker over Tailscale or LAN."""
    if not queries:
        return [], []
    acfg = _app_cfg(cfg)
    ref_today = today or datetime.now().date()
    max_items = int(acfg.get("max_items_per_query", 12))
    max_scrolls = int(acfg.get("max_scrolls", 1))
    max_per_query = int(acfg.get("max_per_query", 6))

    endpoint = f"{remote_url.rstrip('/')}/search"
    print(f"[A101 Uygulama] Uzak telefon sorgulanıyor ({len(queries)} sorgu): {remote_url}", flush=True)

    payload = json.dumps(
        {"queries": queries, "max_items": max_items, "max_scrolls": max_scrolls},
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if remote_token:
        headers["Authorization"] = f"Bearer {remote_token}"

    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[A101 Uygulama] Uzak telefon erişilemedi ({exc}); doğrulama atlandı.", flush=True)
        return [], []

    results = data.get("results") or {}
    errors = data.get("errors") or {}
    found_offers: list[Offer] = []
    checked: list[tuple[str, int]] = []

    for q in queries:
        if q in errors:
            print(f"[A101 Uygulama] Uzak sorgu hatası ('{q}'): {errors[q]}", flush=True)
            continue
        if q not in results:
            continue
        raw_items = results.get(q) or []
        q_offers = app_items_to_offers(
            query=q,
            items=raw_items,
            snack_filter=snack_filter,
            today=ref_today,
            max_per_query=max_per_query,
        )
        found_offers.extend(q_offers)
        checked.append((q, len(q_offers)))

    elapsed = data.get("elapsed_sec")
    print(
        f"[A101 Uygulama] Uzak telefon tamamlandı: {len(checked)}/{len(queries)} sorgu, "
        f"{len(found_offers)} ürün ({elapsed}s).",
        flush=True,
    )
    return found_offers, checked


def search_a101_app_for_queries(
    queries: list[str],
    snack_filter: SnackFilter,
    cfg: dict[str, Any],
    today: Optional[date] = None,
    searcher: Optional[Callable[[str], list[dict[str, Any]]]] = None,
) -> tuple[list[Offer], list[tuple[str, int]]]:
    """Run targeted searches in the Android A101 app (remote HTTP or local ADB)."""
    acfg = _app_cfg(cfg)
    ref_today = today or datetime.now().date()
    max_queries = int(acfg.get("max_queries", 40))
    max_per_query = int(acfg.get("max_per_query", 6))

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

    if not deduped:
        return [], []

    remote_url, remote_token, remote_timeout = _resolve_remote(cfg)
    if searcher is None and remote_url and acfg.get("enabled", True):
        return search_a101_remote(
            queries=deduped,
            snack_filter=snack_filter,
            cfg=cfg,
            today=ref_today,
            remote_url=remote_url,
            remote_token=remote_token,
            timeout_sec=remote_timeout,
        )

    active_searcher = searcher or make_app_searcher(cfg)
    if active_searcher is None:
        return [], []

    found_offers: list[Offer] = []
    checked: list[tuple[str, int]] = []
    consecutive_failures = 0
    owns_session = searcher is None

    try:
        for idx, q in enumerate(deduped, 1):
            t_q = time.monotonic()
            try:
                raw_items = active_searcher(q)
                consecutive_failures = 0
            except Exception as exc:
                dt = time.monotonic() - t_q
                print(f"[A101 Uygulama] ({idx}/{len(deduped)}) '{q}' Hata ({dt:.1f}s): {exc}", flush=True)
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    print("[A101 Uygulama] Art arda 3 hata oluştu, kalan sorgular durduruluyor.", flush=True)
                    break
                continue

            q_offers = app_items_to_offers(
                query=q,
                items=raw_items,
                snack_filter=snack_filter,
                today=ref_today,
                max_per_query=max_per_query,
            )
            dt = time.monotonic() - t_q
            print(
                f"[A101 Uygulama] ({idx}/{len(deduped)}) '{q}' -> {len(q_offers)} ürün ({dt:.1f}s)",
                flush=True,
            )
            found_offers.extend(q_offers)
            checked.append((q, len(q_offers)))
    finally:
        if owns_session and hasattr(active_searcher, "close"):
            try:
                active_searcher.close()  # type: ignore[attr-defined]
            except Exception:
                pass

    return found_offers, checked
