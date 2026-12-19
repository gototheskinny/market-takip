from __future__ import annotations

import argparse
import base64
import getpass
import os
import re
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx
import truststore

SKIP_DIR_NAMES = {
    ".venv",
    "__pycache__",
    ".git",
    "reports",
    "recon",
    "output",
    ".gradle",
    "build",
}

SKIP_REL_PREFIXES = (
    "android-app/.gradle/",
    "android-app/build/",
    "android-app/app/build/",
)

SKIP_EXTENSIONS = {".pyc", ".pyo", ".db", ".db-journal", ".db-wal", ".db-shm", ".zip", ".apk", ".log"}
SKIP_EXACT_NAMES = {".env", "local.properties", "worker.env", "u2.apk"}

BINARY_CHECK_SKIP_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".mp4"}

PRIVACY_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Tailscale anahtarı", re.compile(r"tskey" + r"-[0-9A-Za-z_-]+")),
    ("Google/Gemini API anahtarı", re.compile(r"AIza" + r"[0-9A-Za-z_-]{30,}")),
    ("GitHub classic token", re.compile(r"ghp" + r"_[0-9A-Za-z]+")),
    ("GitHub fine-grained token", re.compile(r"github_pat" + r"_[0-9A-Za-z_]{20,}")),
    ("Yerel Windows kullanıcı yolu (/)", re.compile(r"C:/" + r"Users/", re.IGNORECASE)),
    ("Yerel Windows kullanıcı yolu (\\)", re.compile(r"C:\\" + r"Users\\", re.IGNORECASE)),
    ("Kişisel adres bilgisi (bina no)", re.compile(r"Bina" + r" No:", re.IGNORECASE)),
    ("Kişisel adres bilgisi (daire no)", re.compile(r"Daire" + r" No:", re.IGNORECASE)),
)


def check_privacy_and_secrets(files: list[tuple[str, bytes]]) -> list[str]:
    """Scan collected repository files for secrets, local Windows paths, and raw address PII."""
    violations: list[str] = []
    for rel_path, raw in files:
        if Path(rel_path).suffix.lower() in BINARY_CHECK_SKIP_EXTS:
            continue
        text = raw.decode("utf-8", errors="ignore")
        for line_no, line in enumerate(text.splitlines(), 1):
            for label, pat in PRIVACY_SECRET_PATTERNS:
                if pat.search(line):
                    violations.append(f"{rel_path}:{line_no}: {label}")
    return violations


def collect_project_files(root: Path) -> list[tuple[str, bytes]]:
    """Collect clean repository files, skipping venvs, DBs, secrets, and build artifacts."""
    root = root.resolve()
    items: list[tuple[str, bytes]] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        parts = rel.split("/")
        if any(part in SKIP_DIR_NAMES for part in parts):
            continue
        if any(rel.startswith(pref) for pref in SKIP_REL_PREFIXES):
            continue
        if p.name in SKIP_EXACT_NAMES or p.suffix.lower() in SKIP_EXTENSIONS:
            continue
        if rel.startswith("data/") and (".db" in p.name or p.suffix.lower() == ".sqlite"):
            continue
        items.append((rel, p.read_bytes()))
    return items


def _gh_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def deploy(repo_name: str, token: str, root: Path, private: bool = False) -> int:
    files = collect_project_files(root)
    violations = check_privacy_and_secrets(files)
    if violations:
        print("HATA: Gizlilik / gizli anahtar kontrolü başarısız! Yükleme durduruldu:")
        for v in violations:
            print(f"  - {v}")
        return 1

    ssl_ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    headers = _gh_headers(token)

    with httpx.Client(timeout=30.0, verify=ssl_ctx, headers=headers, follow_redirects=True) as client:
        u_resp = client.get("https://api.github.com/user")
        if u_resp.status_code != 200:
            print(f"HATA: GitHub kimlik doğrulaması başarısız (HTTP {u_resp.status_code}). Tokenı kontrol edin.")
            return 1
        owner = u_resp.json()["login"]
        print(f"[1/6] GitHub kullanıcısı doğrulandı: {owner}")

        # Ensure repository exists
        repo_url = f"https://api.github.com/repos/{owner}/{repo_name}"
        r_resp = client.get(repo_url)
        if r_resp.status_code == 404:
            print(f"[2/6] Yeni repo oluşturuluyor: {owner}/{repo_name}")
            cr = client.post(
                "https://api.github.com/user/repos",
                json={"name": repo_name, "private": private, "auto_init": True},
            )
            if cr.status_code >= 300:
                print(f"HATA: Repo oluşturulamadı (HTTP {cr.status_code}): {cr.text[:250]}")
                return 1
            default_branch = cr.json().get("default_branch", "main")
        elif r_resp.status_code == 200:
            default_branch = r_resp.json().get("default_branch", "main")
            print(f"[2/6] Mevcut repo kullanılıyor: {owner}/{repo_name} ({default_branch})")
        else:
            print(f"HATA: Repo sorgulanamadı (HTTP {r_resp.status_code}).")
            return 1

        # Get current branch head (if any)
        ref_resp = client.get(f"{repo_url}/git/ref/heads/{default_branch}")
        parent_sha = ref_resp.json()["object"]["sha"] if ref_resp.status_code == 200 else None

        preserve_remote_snapshot: dict[str, str] | None = None
        if parent_sha:
            snap_resp = client.get(f"{repo_url}/contents/data/yunus_snapshot.json?ref={default_branch}")
            if snap_resp.status_code == 200:
                try:
                    snap_json = snap_resp.json()
                    remote_sha = str(snap_json.get("sha") or "")
                    remote_raw = base64.b64decode((snap_json.get("content") or "").encode("ascii"))
                    import json as _json
                    from datetime import datetime as _dt

                    remote_meta = _json.loads(remote_raw.decode("utf-8"))
                    remote_ts = _dt.fromisoformat(str(remote_meta.get("generated_at_utc") or "").replace("Z", "+00:00"))
                    local_match = [b for p, b in files if p == "data/yunus_snapshot.json"]
                    keep_remote = not local_match
                    if local_match:
                        local_meta = _json.loads(local_match[0].decode("utf-8"))
                        local_ts = _dt.fromisoformat(str(local_meta.get("generated_at_utc") or "").replace("Z", "+00:00"))
                        keep_remote = remote_ts > local_ts
                    if keep_remote and remote_sha:
                        files = [(p, b) for p, b in files if p != "data/yunus_snapshot.json"]
                        preserve_remote_snapshot = {
                            "path": "data/yunus_snapshot.json",
                            "mode": "100644",
                            "type": "blob",
                            "sha": remote_sha,
                        }
                        print("[3/6] Uzak repodaki daha güncel data/yunus_snapshot.json korunuyor.")
                except Exception:
                    pass

        print(f"[3/6] {len(files)} dosya yükleniyor...")

        def _upload_blob(item: tuple[str, bytes]) -> dict[str, str]:
            rel_path, raw = item
            b64 = base64.b64encode(raw).decode("ascii")
            resp = client.post(
                f"{repo_url}/git/blobs",
                json={"content": b64, "encoding": "base64"},
            )
            if resp.status_code >= 300:
                raise RuntimeError(f"Blob yükleme hatası ({rel_path}): HTTP {resp.status_code}")
            return {
                "path": rel_path,
                "mode": "100644",
                "type": "blob",
                "sha": resp.json()["sha"],
            }

        tree_entries: list[dict[str, str]] = []
        if preserve_remote_snapshot is not None:
            tree_entries.append(preserve_remote_snapshot)
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_upload_blob, it) for it in files]
            for fut in as_completed(futs):
                tree_entries.append(fut.result())

        tree_resp = client.post(f"{repo_url}/git/trees", json={"tree": tree_entries})
        if tree_resp.status_code >= 300:
            print(f"HATA: Git tree oluşturulamadı (HTTP {tree_resp.status_code}): {tree_resp.text[:250]}")
            return 1
        tree_sha = tree_resp.json()["sha"]

        commit_payload: dict[str, Any] = {
            "message": "chore: deploy market-takip PWA + Android APK + GitHub Actions",
            "tree": tree_sha,
        }
        if parent_sha:
            commit_payload["parents"] = [parent_sha]
        cmt_resp = client.post(f"{repo_url}/git/commits", json=commit_payload)
        if cmt_resp.status_code >= 300:
            print(f"HATA: Commit oluşturulamadı (HTTP {cmt_resp.status_code}): {cmt_resp.text[:250]}")
            return 1
        commit_sha = cmt_resp.json()["sha"]

        if parent_sha:
            upd = client.patch(
                f"{repo_url}/git/refs/heads/{default_branch}",
                json={"sha": commit_sha, "force": False},
            )
        else:
            upd = client.post(
                f"{repo_url}/git/refs",
                json={"ref": f"refs/heads/{default_branch}", "sha": commit_sha},
            )
        if upd.status_code >= 300:
            print(f"HATA: Dal güncellenemedi (HTTP {upd.status_code}): {upd.text[:250]}")
            return 1
        print(f"[4/6] Commit yayınlandı: {commit_sha[:8]}")

        # Enable GitHub Pages from /docs
        pages_resp = client.post(
            f"{repo_url}/pages",
            json={"source": {"branch": default_branch, "path": "/docs"}},
        )
        if pages_resp.status_code in (201, 204):
            print("[5/6] GitHub Pages açıldı (/docs).")
        elif pages_resp.status_code == 409:
            print("[5/6] GitHub Pages zaten aktif.")
        else:
            print(f"[5/6] Uyarı: Pages açılamadı (HTTP {pages_resp.status_code}). Repo Settings -> Pages -> /docs seçebilirsiniz.")

        # Trigger build-apk.yml & scan.yml
        print("[6/6] İş akışları tetikleniyor (APK derleme & ilk tarama)...")
        for wf in ("build-apk.yml", "scan.yml"):
            wresp = client.post(
                f"{repo_url}/actions/workflows/{wf}/dispatches",
                json={"ref": default_branch},
            )
            if wresp.status_code == 204:
                print(f"  - {wf} başlatıldı")
            else:
                print(f"  - {wf} başlatılamadı (HTTP {wresp.status_code} — token'da 'workflow' yetkisi gerekir; GitHub Actions sekmesinden elle başlatabilirsiniz)")

    print("\n=== HAZIR LİNKLER ===")
    print(f"Web / PWA URL  : https://{owner}.github.io/{repo_name}/")
    print(f"Android APK    : https://github.com/{owner}/{repo_name}/releases/latest/download/MarketTakip.apk")
    print(f"Secrets Ayarı  : https://github.com/{owner}/{repo_name}/settings/secrets/actions")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Git.exe olmadan MarketTakip'i GitHub'a yükle")
    parser.add_argument("--repo", default="market-takip", help="GitHub repo adı (varsayılan: market-takip)")
    parser.add_argument("--private", action="store_true", help="Repoyu gizli oluştur (Pages ücretsiz planda public gerekir)")
    parser.add_argument("--dry-run", action="store_true", help="GitHub'a bağlanmadan yüklenecek dosya listesini ve gizlilik kontrolünü çalıştır")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    if args.dry_run:
        files = collect_project_files(root)
        print(f"[dry-run] {len(files)} dosya bulundu:")
        for rel_path, raw in files:
            print(f"  - {rel_path} ({len(raw)} B)")
        violations = check_privacy_and_secrets(files)
        if violations:
            print(f"\n[dry-run] HATA: {len(violations)} gizlilik/gizli anahtar ihlali bulundu:")
            for v in violations:
                print(f"  - {v}")
            return 1
        print("\n[dry-run] OK: Gizlilik ve gizli anahtar kontrolü temiz.")
        return 0

    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        token = getpass.getpass("GitHub Personal Access Token (repo + workflow): ").strip()
    if not token:
        print("HATA: Token boş olamaz.")
        return 1

    return deploy(args.repo, token, root, private=args.private)


if __name__ == "__main__":
    raise SystemExit(main())
