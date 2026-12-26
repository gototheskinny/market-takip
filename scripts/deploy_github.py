from __future__ import annotations

import argparse
import base64
import ctypes
import getpass
import json
import os
import re
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx
import truststore

DEFAULT_TOKEN_FILE = Path.home() / ".market-takip-github.dpapi"
CRYPTPROTECT_UI_FORBIDDEN = 0x01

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


def _format_token_path(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(Path.home().resolve()).as_posix()
        return f"~/{rel}"
    except Exception:
        return path.name


def _dpapi_protect(data: bytes, description: str = "market-takip GitHub token") -> bytes:
    if os.name != "nt":
        raise RuntimeError(
            "Windows DPAPI yalnızca Windows üzerinde desteklenir; "
            "GITHUB_TOKEN ortam değişkenini veya .env dosyasını kullanın."
        )
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(data, len(data))
    in_blob = _DATA_BLOB(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        description,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(encrypted: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI yalnızca Windows üzerinde desteklenir.")
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(encrypted, len(encrypted))
    in_blob = _DATA_BLOB(len(encrypted), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def save_dpapi_token(token: str, path: Path = DEFAULT_TOKEN_FILE) -> Path:
    """Encrypt and persist a GitHub token outside the repo using Windows DPAPI."""
    cleaned = token.strip()
    if not cleaned:
        raise ValueError("Token boş olamaz.")
    encrypted = _dpapi_protect(cleaned.encode("utf-8"))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_bytes(encrypted)
    os.replace(tmp_path, path)
    return path


def load_dpapi_token(path: Path = DEFAULT_TOKEN_FILE) -> str:
    """Load and decrypt a DPAPI-protected GitHub token. Returns '' if missing/unsupported."""
    if os.name != "nt":
        return ""
    path = Path(path)
    if not path.is_file():
        return ""
    raw = path.read_bytes()
    if not raw:
        return ""
    try:
        return _dpapi_unprotect(raw).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        print(
            f"[auth] Uyarı: Şifreli DPAPI token okunamadı ({_format_token_path(path)}).",
            file=sys.stderr,
        )
        return ""


def load_dotenv_token(root: Path, key: str = "GITHUB_TOKEN") -> str:
    """Read a token value for `key` from `root / '.env'`, supporting optional quotes."""
    env_path = Path(root) / ".env"
    if not env_path.is_file():
        return ""
    try:
        text = env_path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, val = line.split("=", 1)
        if k.strip() != key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        return val.strip()
    return ""


def resolve_github_token(root: Path, token_path: Path = DEFAULT_TOKEN_FILE) -> tuple[str, str]:
    """Resolve GitHub token with precedence: env > .env > dpapi."""
    env_token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if env_token:
        return env_token, "env"
    dotenv_token = load_dotenv_token(root, "GITHUB_TOKEN")
    if dotenv_token:
        return dotenv_token, ".env"
    dpapi_token = load_dpapi_token(token_path)
    if dpapi_token:
        return dpapi_token, "dpapi"
    return "", ""


def _tr_lower_key(s: str) -> str:
    return s.replace("I", "ı").replace("İ", "i").lower()


def _parse_blocklist_json(raw: bytes | None) -> tuple[int, list[str], list[str]]:
    if not raw:
        return 1, [], []
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        return 1, [], []
    ver = int(obj.get("version") or 1)

    def _clean(items: Any) -> list[str]:
        if not isinstance(items, list):
            return []
        out: list[str] = []
        seen: set[str] = set()
        for it in items:
            if not isinstance(it, str):
                continue
            s = it.strip()
            if not s:
                continue
            k = _tr_lower_key(s)
            if k not in seen:
                seen.add(k)
                out.append(s)
        return out

    return ver, _clean(obj.get("blocked_brands")), _clean(obj.get("blocked_keywords"))


def merge_user_blocklist_bytes(local_raw: bytes | None, remote_raw: bytes) -> tuple[bytes | None, str, int, int]:
    """
    Preserve remote user_blocklist.json entries (blocked from phone via PWA) during PC deploys.
    Returns (merged_bytes_or_none, action, brand_count, keyword_count) where action is:
      - 'keep_remote': remote has entries missing locally and local adds nothing new
      - 'merged': remote and local both contribute distinct entries -> upload merged JSON
      - 'keep_local': remote has no entries missing from local -> upload local as-is
    """
    r_ver, r_brands, r_keywords = _parse_blocklist_json(remote_raw)
    l_ver, l_brands, l_keywords = _parse_blocklist_json(local_raw)

    l_brand_keys = {_tr_lower_key(x) for x in l_brands}
    l_kw_keys = {_tr_lower_key(x) for x in l_keywords}
    r_brand_keys = {_tr_lower_key(x) for x in r_brands}
    r_kw_keys = {_tr_lower_key(x) for x in r_keywords}

    remote_has_extra = bool((r_brand_keys - l_brand_keys) or (r_kw_keys - l_kw_keys))
    if not remote_has_extra:
        return None, "keep_local", len(l_brands), len(l_keywords)

    local_has_extra = bool((l_brand_keys - r_brand_keys) or (l_kw_keys - r_kw_keys))
    if not local_has_extra:
        return None, "keep_remote", len(r_brands), len(r_keywords)

    merged_brands = list(r_brands) + [x for x in l_brands if _tr_lower_key(x) not in r_brand_keys]
    merged_keywords = list(r_keywords) + [x for x in l_keywords if _tr_lower_key(x) not in r_kw_keys]
    payload = {
        "version": max(r_ver, l_ver, 1),
        "blocked_brands": merged_brands,
        "blocked_keywords": merged_keywords,
    }
    merged_bytes = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return merged_bytes, "merged", len(merged_brands), len(merged_keywords)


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

        preserved_remote_snapshots: list[dict[str, str]] = []
        preserve_remote_blocklist: dict[str, str] | None = None
        if parent_sha:
            for snap_rel in ("data/yunus_snapshot.json", "data/migros_snapshot.json"):
                snap_resp = client.get(f"{repo_url}/contents/{snap_rel}?ref={default_branch}")
                if snap_resp.status_code == 200:
                    try:
                        snap_json = snap_resp.json()
                        remote_sha = str(snap_json.get("sha") or "")
                        remote_raw = base64.b64decode((snap_json.get("content") or "").encode("ascii"))
                        from datetime import datetime as _dt

                        remote_meta = json.loads(remote_raw.decode("utf-8"))
                        remote_ts = _dt.fromisoformat(str(remote_meta.get("generated_at_utc") or "").replace("Z", "+00:00"))
                        local_match = [b for p, b in files if p == snap_rel]
                        keep_remote = not local_match
                        if local_match:
                            local_meta = json.loads(local_match[0].decode("utf-8"))
                            local_ts = _dt.fromisoformat(str(local_meta.get("generated_at_utc") or "").replace("Z", "+00:00"))
                            keep_remote = remote_ts > local_ts
                        if keep_remote and remote_sha:
                            files = [(p, b) for p, b in files if p != snap_rel]
                            preserved_remote_snapshots.append(
                                {
                                    "path": snap_rel,
                                    "mode": "100644",
                                    "type": "blob",
                                    "sha": remote_sha,
                                }
                            )
                            print(f"[3/6] Uzak repodaki daha güncel {snap_rel} korunuyor.")
                    except Exception:
                        pass

            bl_resp = client.get(f"{repo_url}/contents/data/user_blocklist.json?ref={default_branch}")
            if bl_resp.status_code == 200:
                try:
                    bl_json = bl_resp.json()
                    remote_bl_sha = str(bl_json.get("sha") or "")
                    remote_bl_raw = base64.b64decode((bl_json.get("content") or "").encode("ascii"))
                    local_bl_match = [b for p, b in files if p == "data/user_blocklist.json"]
                    local_bl_raw = local_bl_match[0] if local_bl_match else None
                    merged_bytes, bl_action, b_cnt, k_cnt = merge_user_blocklist_bytes(local_bl_raw, remote_bl_raw)
                    if bl_action == "keep_remote" and remote_bl_sha:
                        files = [(p, b) for p, b in files if p != "data/user_blocklist.json"]
                        preserve_remote_blocklist = {
                            "path": "data/user_blocklist.json",
                            "mode": "100644",
                            "type": "blob",
                            "sha": remote_bl_sha,
                        }
                        print(f"[3/6] Uzak repodaki data/user_blocklist.json korunuyor ({b_cnt} marka, {k_cnt} kelime).")
                    elif bl_action == "merged" and merged_bytes is not None:
                        files = [(p, b) for p, b in files if p != "data/user_blocklist.json"]
                        files.append(("data/user_blocklist.json", merged_bytes))
                        print(f"[3/6] Uzak ve yerel data/user_blocklist.json birleştirildi ({b_cnt} marka, {k_cnt} kelime).")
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
        tree_entries.extend(preserved_remote_snapshots)
        if preserve_remote_blocklist is not None:
            tree_entries.append(preserve_remote_blocklist)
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


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Git.exe olmadan MarketTakip'i GitHub'a yükle")
    parser.add_argument("--repo", default="market-takip", help="GitHub repo adı (varsayılan: market-takip)")
    parser.add_argument("--private", action="store_true", help="Repoyu gizli oluştur (Pages ücretsiz planda public gerekir)")
    parser.add_argument("--dry-run", action="store_true", help="GitHub'a bağlanmadan yüklenecek dosya listesini ve gizlilik kontrolünü çalıştır")
    parser.add_argument("--save-token", action="store_true", help="GitHub tokenı Windows DPAPI ile şifreleyerek repo dışına kaydet")
    parser.add_argument("--clear-token", action="store_true", help="Kayıtlı şifreli DPAPI GitHub token dosyasını sil")
    args = parser.parse_args(argv)

    token_path = DEFAULT_TOKEN_FILE
    if args.save_token:
        token = (os.environ.get("GITHUB_TOKEN") or "").strip()
        if not token:
            token = getpass.getpass("GitHub Personal Access Token (repo + workflow): ").strip()
        if not token:
            print("HATA: Token boş olamaz.")
            return 1
        try:
            saved = save_dpapi_token(token, token_path)
        except RuntimeError as exc:
            print(f"HATA: {exc}")
            return 1
        print(f"[auth] Token Windows DPAPI ile şifrelenerek kaydedildi ({_format_token_path(saved)}).")
        return 0

    if args.clear_token:
        if token_path.exists():
            token_path.unlink()
            print(f"[auth] Kayıtlı şifreli DPAPI token silindi ({_format_token_path(token_path)}).")
        else:
            print(f"[auth] Silinecek DPAPI token kaydı bulunamadı ({_format_token_path(token_path)}).")
        return 0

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

    token, source = resolve_github_token(root, token_path)
    if token:
        if source == "env":
            print("[auth] Token ortam değişkeninden okundu (GITHUB_TOKEN).")
        elif source == ".env":
            print("[auth] Token .env dosyasından okundu.")
        elif source == "dpapi":
            print(f"[auth] Token şifreli DPAPI kaydından okundu ({_format_token_path(token_path)}).")
    else:
        token = getpass.getpass("GitHub Personal Access Token (repo + workflow): ").strip()
    if not token:
        print("HATA: Token boş olamaz.")
        return 1

    return deploy(args.repo, token, root, private=args.private)


if __name__ == "__main__":
    raise SystemExit(main())
