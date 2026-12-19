"""CLI entrypoint for the A101 Android ADB automation tech demo."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from . import DEFAULT_ADB_PATH, DEFAULT_SELECTORS_PATH, PROJECT_ROOT
from .adb import Adb
from .flow import A101Session, search, slugify
from .u2_driver import create_driver


def _load_selectors(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_results(query: str, result: dict, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = slugify(query)
    json_path = output_dir / f"{ts_tag}_{slug}.json"
    csv_path = output_dir / f"{ts_tag}_{slug}.csv"

    rows = [
        {
            "ts": result["ts"],
            "query": query,
            "name": item["name"],
            "price": item["price"],
            "old_price": item["old_price"],
            "source": "a101_app",
        }
        for item in result["items"]
    ]

    payload = {
        "ts": result["ts"],
        "query": query,
        "banner": result.get("banner"),
        "count": len(rows),
        "source": "a101_app",
        "video": result.get("video"),
        "screenshots": result.get("screenshots", []),
        "items": rows,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["ts", "query", "name", "price", "old_price", "source"])
        writer.writeheader()
        writer.writerows(rows)

    return json_path, csv_path


def _print_table(query: str, result: dict) -> None:
    items = result["items"]
    print(f"\nSorgu: {query!r} | Bulunan: {len(items)} urun" + (f" ({result['banner']})" if result.get("banner") else ""))
    print("-" * 92)
    print(f"{'#':>3}  {'Urun Adi':<60}  {'Fiyat':>10}  {'Eski':>10}")
    print("-" * 92)
    for idx, item in enumerate(items, 1):
        name = item["name"]
        if len(name) > 59:
            name = name[:56] + "..."
        price_str = f"{item['price']:.2f} TL"
        old_str = f"{item['old_price']:.2f} TL" if item["old_price"] else "-"
        print(f"{idx:>3}  {name:<60}  {price_str:>10}  {old_str:>10}")
    print("-" * 92)


def _cmd_dump(adb: Adb, args: argparse.Namespace) -> int:
    recon_dir = PROJECT_ROOT / "recon"
    recon_dir.mkdir(parents=True, exist_ok=True)
    tag = args.name or datetime.now().strftime("%Y%m%d_%H%M%S")
    png_path = recon_dir / f"{tag}.png"
    xml_path = recon_dir / f"{tag}.xml"
    adb.screenshot(png_path)
    xml_path.write_bytes(adb.dump_xml_bytes())
    print(f"Saved PNG: {png_path}")
    print(f"Saved XML: {xml_path}")
    return 0


def _cmd_search(adb: Adb, selectors: dict, args: argparse.Namespace) -> int:
    output_dir = PROJECT_ROOT / "output"
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    video_path = output_dir / f"{ts_tag}_{slugify(args.query)}.mp4" if args.record else None

    result = search(
        adb=adb,
        query=args.query,
        selectors=selectors,
        max_items=args.max,
        max_scrolls=args.scrolls,
        shots_dir=output_dir / "shots",
        record=args.record,
        video_path=video_path,
    )
    json_path, csv_path = _save_results(args.query, result, output_dir)
    _print_table(args.query, result)
    print(f"JSON: {json_path}")
    print(f"CSV:  {csv_path}")
    if result.get("video"):
        print(f"MP4:  {result['video']}")
    return 0


def _cmd_batch(adb: Adb, selectors: dict, args: argparse.Namespace) -> int:
    queries_file = Path(args.file)
    queries = [
        line.strip()
        for line in queries_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not queries:
        print("No queries found in file.", file=sys.stderr)
        return 1

    output_dir = PROJECT_ROOT / "output"
    driver = create_driver(backend="auto", adb_path=adb.adb_path, serial=adb.serial)
    with A101Session(driver, selectors, close_on_exit=True) as session:
        for q in queries:
            result = session.search(
                query=q,
                max_items=args.max,
                max_scrolls=args.scrolls,
                shots_dir=output_dir / "shots",
            )
            json_path, csv_path = _save_results(q, result, output_dir)
            _print_table(q, result)
            print(f"JSON: {json_path} | CSV: {csv_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="a101_demo", description="A101 Android App ADB Automation Demo")
    p.add_argument("--adb", default=str(DEFAULT_ADB_PATH), help="Path to adb.exe")
    p.add_argument("--serial", default=None, help="Target ADB device serial")
    p.add_argument("--selectors", default=str(DEFAULT_SELECTORS_PATH), help="Path to selectors.json")

    sub = p.add_subparsers(dest="command", required=True)

    p_dump = sub.add_parser("dump", help="Dump current phone screenshot + XML into recon/")
    p_dump.add_argument("--name", default=None, help="Filename prefix for recon files")

    p_search = sub.add_parser("search", help="Search a single query inside the A101 app")
    p_search.add_argument("query", help="Product search query")
    p_search.add_argument("--max", type=int, default=40, help="Max products to collect")
    p_search.add_argument("--scrolls", type=int, default=8, help="Max scroll swipes")
    p_search.add_argument("--record", action="store_true", help="Record screen video (.mp4)")

    p_batch = sub.add_parser("batch", help="Run multiple queries from a text file")
    p_batch.add_argument("file", help="Path to queries.txt (one query per line)")
    p_batch.add_argument("--max", type=int, default=40, help="Max products per query")
    p_batch.add_argument("--scrolls", type=int, default=8, help="Max scroll swipes per query")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    adb = Adb(adb_path=args.adb, serial=args.serial)

    if args.command == "dump":
        return _cmd_dump(adb, args)

    selectors = _load_selectors(Path(args.selectors))
    if args.command == "search":
        return _cmd_search(adb, selectors, args)
    if args.command == "batch":
        return _cmd_batch(adb, selectors, args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
