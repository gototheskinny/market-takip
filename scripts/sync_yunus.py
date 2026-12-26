from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from market_takip.config import load_config
from market_takip.connectors.base import PoliteHttpClient, _build_ssl_verify
from market_takip.connectors.migros import (
    run_migros,
    run_migros_hemen,
    save_migros_snapshot,
    search_migros_for_queries,
)
from market_takip.connectors.yunus import (
    build_yunus_query,
    run_yunus,
    save_yunus_snapshot,
    search_yunus_for_queries,
)
from market_takip.filters import SnackFilter

DEFAULT_REPO = "gototheskinny/market-takip"
DEFAULT_BRANCH = "main"
REMOTE_SNAPSHOT_PATH = "data/yunus_snapshot.json"
REMOTE_MIGROS_SNAPSHOT_PATH = "data/migros_snapshot.json"


def _gh_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def load_env_file(env_path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not env_path.exists():
        return out
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip()
            if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
                val = val[1:-1]
            if key:
                out[key] = val
    except OSError:
        return {}
    return out


def extract_queries_from_web_data(
    data: dict[str, Any],
    max_queries: int = 30,
    exclude_markets: set[str] | None = None,
) -> list[str]:
    deals = data.get("deals") if isinstance(data, dict) else None
    if not isinstance(deals, dict):
        return []
    combined: list[dict[str, Any]] = []
    for bucket in ("featured", "extreme", "normal", "upcoming"):
        items = deals.get(bucket) or []
        if isinstance(items, list):
            combined.extend(x for x in items if isinstance(x, dict))

    excluded = exclude_markets if exclude_markets is not None else {"Yunus Online"}
    queries: list[str] = []
    for item in combined:
        if str(item.get("market") or "").strip() in excluded:
            continue
        q = build_yunus_query(
            str(item.get("brand") or ""),
            str(item.get("product_name") or ""),
        )
        if q and q not in queries:
            queries.append(q)
            if len(queries) >= max_queries:
                break
    return queries


def _fetch_web_data(repo: str, branch: str, http_client: PoliteHttpClient, local_path: Path) -> dict[str, Any]:
    raw_url = f"https://raw.githubusercontent.com/{repo}/{branch}/docs/data.json?t={int(datetime.now().timestamp())}"
    try:
        txt = http_client.get_text(raw_url, timeout=12.0, max_retries=1)
        data = json.loads(txt)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    if local_path.exists():
        try:
            data = json.loads(local_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def push_snapshot_to_github(
    repo: str,
    branch: str,
    token: str,
    snapshot_bytes: bytes,
    remote_path: str = REMOTE_SNAPSHOT_PATH,
    trigger_scan: bool = False,
    http_client_override: Any = None,
    commit_message: Optional[str] = None,
) -> dict[str, Any]:
    contents_url = f"https://api.github.com/repos/{repo}/contents/{remote_path}"
    b64 = base64.b64encode(snapshot_bytes).decode("ascii")
    msg = commit_message or (
        "chore: sync Migros TR snapshot"
        if remote_path == REMOTE_MIGROS_SNAPSHOT_PATH
        else "chore: sync Yunus Online TR snapshot"
    )

    def _run_with_client(client: Any) -> dict[str, Any]:
        def _get_sha() -> Optional[str]:
            gr = client.get(f"{contents_url}?ref={branch}")
            if gr.status_code == 200:
                return gr.json().get("sha")
            if gr.status_code == 404:
                return None
            raise RuntimeError(f"GitHub GET içerik hatası (HTTP {gr.status_code})")

        def _put(sha_val: Optional[str]):
            body: dict[str, Any] = {
                "message": msg,
                "content": b64,
                "branch": branch,
            }
            if sha_val:
                body["sha"] = sha_val
            return client.put(contents_url, json=body)

        sha = _get_sha()
        resp = _put(sha)
        if resp.status_code == 409:
            sha = _get_sha()
            resp = _put(sha)
        if resp.status_code >= 300:
            raise RuntimeError(f"GitHub PUT snapshot hatası (HTTP {resp.status_code})")

        commit_sha = ""
        try:
            commit_sha = str(resp.json().get("commit", {}).get("sha") or "")
        except Exception:
            pass

        scan_triggered = False
        if trigger_scan:
            disp_url = f"https://api.github.com/repos/{repo}/actions/workflows/scan.yml/dispatches"
            wresp = client.post(disp_url, json={"ref": branch})
            scan_triggered = wresp.status_code == 204

        return {"commit_sha": commit_sha, "scan_triggered": scan_triggered}

    if http_client_override is not None:
        return _run_with_client(http_client_override)

    with httpx.Client(
        timeout=25.0,
        verify=_build_ssl_verify(),
        headers=_gh_headers(token),
        follow_redirects=True,
    ) as client:
        return _run_with_client(client)


def collect_migros_snapshot(
    cfg: dict[str, Any],
    http_client: PoliteHttpClient,
    snack_filter: SnackFilter,
    out_path: Path,
    *,
    queries: Optional[list[str]] = None,
    today: Any = None,
    no_verify: bool = False,
) -> Optional[dict[str, Any]]:
    """Collect Migros Sanal Market + Migros Hemen offers and write data/migros_snapshot.json.

    Never raises: any Migros error is logged and skipped so Yunus Online sync cannot fail.
    """
    try:
        sanal_res = None
        hemen_res = None
        try:
            sanal_res = run_migros(cfg, snack_filter, today=today, http_client=http_client)
            print(
                f"  -> Migros Sanal: {sanal_res.status} ({sanal_res.kept_count} ürün, {sanal_res.duration_sec:.1f} sn)",
                flush=True,
            )
        except Exception as exc:
            print(f"  -> Uyarı: Migros Sanal taraması hata verdi: {type(exc).__name__}: {exc}", flush=True)

        try:
            hemen_res = run_migros_hemen(cfg, snack_filter, today=today, http_client=http_client)
            print(
                f"  -> Migros Hemen: {hemen_res.status} ({hemen_res.kept_count} ürün, {hemen_res.duration_sec:.1f} sn)",
                flush=True,
            )
        except Exception as exc:
            print(f"  -> Uyarı: Migros Hemen taraması hata verdi: {type(exc).__name__}: {exc}", flush=True)

        extra_offers = []
        verified_queries: list[tuple[str, int]] = []
        if not no_verify and queries:
            try:
                extra_offers, verified_queries = search_migros_for_queries(
                    queries,
                    http_client,
                    snack_filter,
                    today=today,
                    include_hemen=True,
                )
                print(
                    f"  -> Migros hedefli arama: {len(verified_queries)} sorgu, {len(extra_offers)} eşleşen ürün",
                    flush=True,
                )
            except Exception as exc:
                print(f"  -> Uyarı: Migros hedefli arama hata verdi: {type(exc).__name__}: {exc}", flush=True)

        has_any = (
            bool(sanal_res and sanal_res.offers)
            or bool(hemen_res and hemen_res.offers)
            or bool(extra_offers)
        )
        if not has_any:
            print("  -> Uyarı: Migros / Migros Hemen için kayıt edilecek ürün bulunamadı; snapshot atlandı.", flush=True)
            return None

        payload = save_migros_snapshot(
            out_path,
            sanal_res,
            hemen_res,
            extra_offers=extra_offers,
            verified_queries=verified_queries,
        )
        sanal_n = len((payload.get("sanal") or {}).get("offers") or [])
        hemen_n = len((payload.get("hemen") or {}).get("offers") or [])
        extra_n = len(payload.get("extra_offers") or [])
        print(
            f"  -> Migros snapshot kaydedildi: {out_path} (Sanal={sanal_n}, Hemen={hemen_n}, Arama={extra_n})",
            flush=True,
        )
        return payload
    except Exception as exc:
        print(f"Uyarı: Migros TR snapshot adımı başarısız oldu (Yunus sync devam edecek): {type(exc).__name__}: {exc}", flush=True)
        return None


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    env_default = Path.home() / ".market_takip_env"

    parser = argparse.ArgumentParser(description="TR cihazından Yunus Online ve Migros verisini çekip GitHub reposuna eşitle")
    parser.add_argument("--repo", default=None, help="GitHub repo (kullanici/repo)")
    parser.add_argument("--branch", default=DEFAULT_BRANCH, help="Hedef dal (varsayılan: main)")
    push_grp = parser.add_mutually_exclusive_group()
    push_grp.add_argument("--push", action="store_true", help="GitHub reposuna yükle")
    push_grp.add_argument("--no-push", action="store_true", help="Yalnızca yerel JSON üret, yükleme yapma")
    parser.add_argument("--trigger-scan", action="store_true", help="Yükleme sonrası scan.yml iş akışını tetikle")
    parser.add_argument("--max-queries", type=int, default=30, help="Hedefli arama üst sınırı")
    parser.add_argument("--no-verify", action="store_true", help="Fırsat doğrulama aramalarını atla")
    parser.add_argument("--no-migros", action="store_true", help="Migros / Migros Hemen TR snapshot toplamayı atla")
    parser.add_argument("--output", default=None, help="Çıktı JSON yolu (varsayılan: data/yunus_snapshot.json)")
    parser.add_argument("--migros-output", default=None, help="Migros çıktı JSON yolu (varsayılan: data/migros_snapshot.json)")
    parser.add_argument("--env-file", default=str(env_default), help="Env dosyası yolu (varsayılan: ~/.market_takip_env)")
    args = parser.parse_args(argv)

    env_vals = load_env_file(Path(args.env_file))
    repo = (args.repo or os.environ.get("GITHUB_REPO") or env_vals.get("GITHUB_REPO") or DEFAULT_REPO).strip()
    token = (os.environ.get("GITHUB_TOKEN") or env_vals.get("GITHUB_TOKEN") or "").strip()

    if args.push and not token:
        print(
            "HATA: --push için GITHUB_TOKEN bulunamadı. Ortam değişkeni veya ~/.market_takip_env içine tanımlayın.",
            file=sys.stderr,
        )
        return 1

    cfg = load_config()
    root = Path(cfg["_project_root"])
    out_path = Path(args.output) if args.output else (root / "data" / "yunus_snapshot.json")
    migros_out_path = Path(args.migros_output) if args.migros_output else (root / "data" / "migros_snapshot.json")
    snack_filter = SnackFilter(cfg)
    http_client = PoliteHttpClient(cfg)
    today = datetime.now().date()

    try:
        print("[1/4] Yunus Online kategorileri ve kampanyaları taranıyor...", flush=True)
        res = run_yunus(cfg, http_client, snack_filter, today=today)
        if res.status != "OK" or not res.offers:
            print(f"HATA: Yunus Online taraması başarısız ({res.status}): {res.note}", file=sys.stderr)
            return 1
        print(f"  -> {res.kept_count} ürün ({res.duration_sec:.1f} sn)", flush=True)

        web_data: dict[str, Any] = {}
        extra_offers = []
        verified_queries: list[tuple[str, int]] = []
        if not args.no_verify:
            web_data = _fetch_web_data(repo, args.branch, http_client, root / "docs" / "data.json")
            queries = extract_queries_from_web_data(web_data, max_queries=max(1, args.max_queries))
            if queries:
                print(f"[2/4] {len(queries)} fırsat için Yunus hedefli arama yapılıyor...", flush=True)
                extra_offers, verified_queries = search_yunus_for_queries(
                    queries, http_client, snack_filter, today=today
                )
                print(f"  -> {len(verified_queries)} sorgu, {len(extra_offers)} eşleşen ürün", flush=True)
            else:
                print("[2/4] Doğrulanacak ek sorgu bulunamadı, atlandı.", flush=True)
        else:
            print("[2/4] Hedefli doğrulama (--no-verify) atlandı.", flush=True)

        payload = save_yunus_snapshot(
            out_path,
            res,
            extra_offers=extra_offers,
            verified_queries=verified_queries,
        )
        total_saved = len(payload.get("offers", []))
        print(f"[3/4] Yunus snapshot kaydedildi: {out_path} ({total_saved} tekil ürün)", flush=True)

        migros_payload: Optional[dict[str, Any]] = None
        if not args.no_migros:
            print("[4/4] Migros Sanal Market & Migros Hemen TR snapshot toplanıyor...", flush=True)
            migros_queries: list[str] = []
            if not args.no_verify and web_data:
                migros_queries = extract_queries_from_web_data(
                    web_data,
                    max_queries=max(1, args.max_queries),
                    exclude_markets={"Migros", "Migros Hemen"},
                )
            migros_payload = collect_migros_snapshot(
                cfg,
                http_client,
                snack_filter,
                migros_out_path,
                queries=migros_queries,
                today=today,
                no_verify=args.no_verify,
            )
        else:
            print("[4/4] Migros TR snapshot (--no-migros) atlandı.", flush=True)

        should_push = args.push or (not args.no_push and bool(token))
        if should_push:
            # Push Migros snapshot BEFORE Yunus snapshot so scan.yml (watching yunus_snapshot.json) triggers ONCE with both!
            if migros_payload is not None and migros_out_path.exists():
                try:
                    res_migros_push = push_snapshot_to_github(
                        repo=repo,
                        branch=args.branch,
                        token=token,
                        snapshot_bytes=migros_out_path.read_bytes(),
                        remote_path=REMOTE_MIGROS_SNAPSHOT_PATH,
                        trigger_scan=False,
                        commit_message="chore: sync Migros TR snapshot",
                    )
                    msha = res_migros_push.get("commit_sha", "")[:8]
                    print(f"GitHub Migros snapshot yüklendi: {repo} ({msha or 'OK'})", flush=True)
                except Exception as exc:
                    print(
                        f"Uyarı: Migros snapshot GitHub yüklemesi başarısız (Yunus yüklemesi devam edecek): {type(exc).__name__}: {exc}",
                        flush=True,
                    )

            res_push = push_snapshot_to_github(
                repo=repo,
                branch=args.branch,
                token=token,
                snapshot_bytes=out_path.read_bytes(),
                remote_path=REMOTE_SNAPSHOT_PATH,
                trigger_scan=args.trigger_scan,
                commit_message="chore: sync Yunus Online TR snapshot",
            )
            csha = res_push.get("commit_sha", "")[:8]
            scan_msg = " | scan.yml tetiklendi" if res_push.get("scan_triggered") else ""
            print(f"GitHub senkronizasyonu tamamlandı: {repo} ({csha or 'OK'}){scan_msg}", flush=True)
        elif not args.no_push:
            print("Bilgi: GITHUB_TOKEN tanımlı olmadığı için GitHub yüklemesi atlandı (--no-push davranışı).", flush=True)
        return 0
    finally:
        http_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
