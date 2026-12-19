"""CLI entrypoint for Getir Android app automation."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from a101_demo.u2_driver import create_driver  # type: ignore[import-not-found]

from . import DEFAULT_ADB_PATH, DEFAULT_SELECTORS_PATH, PROJECT_ROOT
from .flow import GetirServiceUnavailableError, GetirSession, normalize_service, search, slugify


def _load_selectors(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_results(query: str, result: dict, output_dir: Path, service: str = "getir") -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = slugify(query)
    svc = normalize_service(service)
    src_tag = f"{svc}_app"
    prefix = "" if svc == "getir" else f"{svc}_"
    json_path = output_dir / f"{ts_tag}_{prefix}{slug}.json"
    csv_path = output_dir / f"{ts_tag}_{prefix}{slug}.csv"

    rows = [
        {
            "ts": result["ts"],
            "query": query,
            "name": item["name"],
            "price": item["price"],
            "old_price": item.get("old_price"),
            "in_stock": item.get("in_stock", True),
            "badge": item.get("badge", ""),
            "source": src_tag,
        }
        for item in result["items"]
    ]
    payload = {
        "ts": result["ts"],
        "service": svc,
        "query": query,
        "address": result.get("address", ""),
        "delivery_eta": result.get("delivery_eta", ""),
        "banner": result.get("banner"),
        "count": len(rows),
        "source": src_tag,
        "items": result["items"],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["ts", "query", "name", "price", "old_price", "in_stock", "badge", "source"],
        )
        writer.writeheader()
        writer.writerows(rows)

    return json_path, csv_path


def _cmd_search(driver: object, selectors: dict, args: argparse.Namespace) -> int:
    output_dir = PROJECT_ROOT / "output"
    svc = normalize_service(args.service)
    try:
        result = search(
            driver=driver,
            query=args.query,
            selectors=selectors,
            max_items=args.max,
            max_scrolls=args.scrolls,
            shots_dir=output_dir / "shots",
            take_screenshots=args.shots,
            service=svc,
        )
    except GetirServiceUnavailableError as exc:
        print(f"\n[{svc}] Kullanılamıyor: {exc.reason}")
        return 0
    json_path, csv_path = _save_results(args.query, result, output_dir, service=svc)
    items = result["items"]
    print(f"\nServis: {svc} | Adres: {result.get('address') or '-'} | ETA: {result.get('delivery_eta') or '-'}")
    print(f"Sorgu: {args.query!r} | Bulunan: {len(items)} ürün ({result.get('banner') or '-'})")
    print("-" * 100)
    for idx, it in enumerate(items, 1):
        stock_s = "Stokta" if it.get("in_stock", True) else "STOK YOK"
        old_s = f" (eski {it['old_price']:.2f})" if it.get("old_price") else ""
        badge_s = f" [{it['badge']}]" if it.get("badge") else ""
        print(f"{idx:>2}. {it['name']:<48} {it['price']:>7.2f} TL{old_s} | {stock_s}{badge_s}")
    print(f"\nJSON: {json_path}\nCSV:  {csv_path}")
    return 0


def _cmd_campaigns(driver: object, selectors: dict, args: argparse.Namespace) -> int:
    output_dir = PROJECT_ROOT / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    svc = normalize_service(args.service)
    try:
        with GetirSession(driver, selectors, close_on_exit=True, service=svc) as session:
            res = session.scan_campaigns(
                max_banners=args.max_banners,
                include_banner_taps=not args.no_banner_taps,
                include_campaign_products=True,
                banners_dir=(output_dir / "banners") if args.save_banners else None,
            )
    except GetirServiceUnavailableError as exc:
        print(f"\n[{svc}] Kullanılamıyor: {exc.reason}")
        return 0
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    prefix = "" if svc == "getir" else f"{svc}_"
    json_path = output_dir / f"{ts_tag}_{prefix}campaigns.json"
    json_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nServis: {svc} | Adres: {res.get('address') or '-'} | ETA: {res.get('delivery_eta') or '-'}")
    print(f"Kampanyalar ({len(res['campaigns'])}), Banner ({len(res['banners'])}), Kampanya Ürünü ({len(res['campaign_items'])})")
    for c in res["campaigns"]:
        print(f"  - [{c['kind']}] {c['title']} (min={c.get('min_basket')}, tl={c.get('discount_tl')}, pct={c.get('discount_pct')}, free={c.get('free_delivery')})")
    print(f"JSON: {json_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="getir_demo", description="Getir Android app automation")
    parser.add_argument("--adb", default=str(DEFAULT_ADB_PATH))
    parser.add_argument("--serial", default=None)
    parser.add_argument("--backend", choices=["auto", "u2", "adb"], default="auto")
    parser.add_argument("--selectors", default=str(DEFAULT_SELECTORS_PATH))
    parser.add_argument("--service", choices=["getir", "getirbuyuk"], default="getir")

    sub = parser.add_subparsers(dest="cmd", required=True)
    p_search = sub.add_parser("search", help="Search products in Getir")
    p_search.add_argument("query")
    p_search.add_argument("--max", type=int, default=12)
    p_search.add_argument("--scrolls", type=int, default=1)
    p_search.add_argument("--shots", action="store_true")

    p_camp = sub.add_parser("campaigns", help="Scan banners, coupons and snack campaigns")
    p_camp.add_argument("--max-banners", type=int, default=12)
    p_camp.add_argument("--no-banner-taps", action="store_true")
    p_camp.add_argument("--save-banners", action="store_true")

    args = parser.parse_args(argv)
    selectors = _load_selectors(Path(args.selectors))
    driver = create_driver(backend=args.backend, adb_path=args.adb, serial=args.serial)

    if args.cmd == "search":
        return _cmd_search(driver, selectors, args)
    if args.cmd == "campaigns":
        return _cmd_campaigns(driver, selectors, args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
