"""Deploy unified phone_worker (A101 + Getir + GetirBüyük) to a rooted Android phone via USB ADB.

Preserves existing /data/local/tmp/a101-worker/worker.env, u2.apk, and /data/adb/a101-tailscale/
(including the running tailscaled daemon and Tailscale identity). Never prints worker tokens.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKER_SRC = ROOT / "phone_worker"
REMOTE_DIR = "/data/local/tmp/a101-worker"
MODULE_DIR = "/data/adb/modules/a101-worker"


def _find_adb() -> str:
    env_adb = (os.environ.get("A101_ADB_PATH") or "").strip()
    if env_adb and Path(env_adb).exists():
        return env_adb
    which_adb = shutil.which("adb")
    if which_adb:
        return which_adb
    sibling = ROOT.parent / "a101-android-demo" / "tools" / "platform-tools" / "adb.exe"
    if sibling.exists():
        return str(sibling)
    return "adb"


def _adb_base(adb: str, serial: str | None) -> list[str]:
    cmd = [adb]
    if serial:
        cmd.extend(["-s", serial])
    return cmd


def _run(cmd: list[str], *, input_bytes: bytes | None = None, check: bool = True, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(cmd, input=input_bytes, capture_output=True, check=check, timeout=timeout)


def _auto_detect_serial(adb: str) -> str:
    proc = _run([adb, "devices"], check=True, timeout=10.0)
    ready: list[str] = []
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            ready.append(parts[0])
    if not ready:
        raise RuntimeError("No ready Android device found via ADB.")
    return ready[0]


def _su_script(adb: str, serial: str, script: str, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
    data = (script.replace("\r\n", "\n").rstrip("\n") + "\n").encode("utf-8")
    return _run(_adb_base(adb, serial) + ["shell", "su"], input_bytes=data, check=False, timeout=timeout)


def _write_lf_temp(src: Path, dst_dir: Path, name: str) -> Path:
    dst = dst_dir / name
    text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
    dst.write_bytes(text.encode("utf-8"))
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync unified A101 + Getir + GetirBüyük worker to rooted phone")
    parser.add_argument("--serial", default="", help="ADB device serial (default: env A101_ADB_SERIAL or auto-detect)")
    args = parser.parse_args(argv)

    adb = _find_adb()
    serial = (args.serial or os.environ.get("A101_ADB_SERIAL") or "").strip() or _auto_detect_serial(adb)
    print(f"[sync] ADB={adb} | serial={serial}", flush=True)

    if not WORKER_SRC.is_dir():
        print(f"ERROR: {WORKER_SRC} not found", file=sys.stderr)
        return 1

    base = _adb_base(adb, serial)

    # Ensure remote subdirectories exist (never touch worker.env, u2.apk, or tailscale state)
    res = _su_script(
        adb,
        serial,
        f"mkdir -p {REMOTE_DIR}/a101_demo {REMOTE_DIR}/getir_demo {REMOTE_DIR}/_staging && "
        f"chmod 777 {REMOTE_DIR} {REMOTE_DIR}/a101_demo {REMOTE_DIR}/getir_demo {REMOTE_DIR}/_staging",
    )
    if res.returncode != 0:
        print(f"ERROR: remote mkdir failed: {res.stderr.decode('utf-8', 'replace')}", file=sys.stderr)
        return 1

    # Push runtime files (explicit allowlist: no env/apk/cache/output/recon)
    push_pairs: list[tuple[Path, str]] = [
        (WORKER_SRC / "unified_server.py", f"{REMOTE_DIR}/unified_server.py"),
        (WORKER_SRC / "a101_selectors.json", f"{REMOTE_DIR}/a101_selectors.json"),
        (WORKER_SRC / "a101_selectors.json", f"{REMOTE_DIR}/selectors.json"),
        (WORKER_SRC / "getir_selectors.json", f"{REMOTE_DIR}/getir_selectors.json"),
    ]
    for pkg in ("a101_demo", "getir_demo"):
        for py in sorted((WORKER_SRC / pkg).glob("*.py")):
            push_pairs.append((py, f"{REMOTE_DIR}/{pkg}/{py.name}"))

    for local_file, remote_file in push_pairs:
        p = _run(base + ["push", str(local_file), remote_file], check=False, timeout=30.0)
        if p.returncode != 0:
            print(f"ERROR pushing {local_file.name}: {p.stderr.decode('utf-8', 'replace')}", file=sys.stderr)
            return 1
    print(f"[sync] Pushed {len(push_pairs)} runtime files to {REMOTE_DIR}/", flush=True)

    # Stage & install Magisk service.sh + module.prop with Unix LF line endings
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        svc_lf = _write_lf_temp(WORKER_SRC / "magisk" / "service.sh", tdir, "service.sh")
        prop_lf = _write_lf_temp(WORKER_SRC / "magisk" / "module.prop", tdir, "module.prop")
        _run(base + ["push", str(svc_lf), f"{REMOTE_DIR}/_staging/service.sh"], check=True)
        _run(base + ["push", str(prop_lf), f"{REMOTE_DIR}/_staging/module.prop"], check=True)

    install_cmd = (
        f"mkdir -p {MODULE_DIR} && "
        f"cp {REMOTE_DIR}/_staging/service.sh {MODULE_DIR}/service.sh && "
        f"cp {REMOTE_DIR}/_staging/module.prop {MODULE_DIR}/module.prop && "
        f"chmod 755 {MODULE_DIR}/service.sh && "
        f"chmod 644 {MODULE_DIR}/module.prop && "
        f"rm -rf {REMOTE_DIR}/_staging {REMOTE_DIR}/a101_demo/__pycache__ {REMOTE_DIR}/getir_demo/__pycache__ {REMOTE_DIR}/__pycache__ && "
        f"dumpsys deviceidle whitelist +com.termux >/dev/null 2>&1 || true; "
        f"dumpsys deviceidle whitelist +com.a101kapida.android >/dev/null 2>&1 || true; "
        f"dumpsys deviceidle whitelist +com.getir >/dev/null 2>&1 || true; "
        f"pkill -f 'a101_demo\\.server|unified_server' >/dev/null 2>&1 || true"
    )
    inst = _su_script(adb, serial, install_cmd, timeout=30.0)
    if inst.returncode != 0:
        print(f"ERROR installing Magisk files/restarting worker: {inst.stderr.decode('utf-8', 'replace')}", file=sys.stderr)
        return 1
    print("[sync] Updated Magisk module scripts and requested Python worker restart (tailscaled untouched).", flush=True)

    # Poll local /health inside the phone shell WITHOUT ever printing the token
    health_script = r"""
set -a
. /data/local/tmp/a101-worker/worker.env
set +a
LD_LIBRARY_PATH=/data/data/com.termux/files/usr/lib /data/data/com.termux/files/usr/bin/python - <<'PY'
import os, urllib.request
tok = os.environ.get("A101_SERVER_TOKEN") or os.environ.get("WORKER_SERVER_TOKEN") or ""
port = os.environ.get("A101_SERVER_PORT", "8765")
req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"Authorization": f"Bearer {tok}"})
with urllib.request.urlopen(req, timeout=3.0) as resp:
    print(resp.read().decode("utf-8"))
PY
"""
    deadline = time.monotonic() + 25.0
    last_err = ""
    while time.monotonic() < deadline:
        hc = _su_script(adb, serial, health_script, timeout=10.0)
        out = hc.stdout.decode("utf-8", errors="replace").strip()
        if hc.returncode == 0 and out.startswith("{"):
            try:
                data = json.loads(out)
                if data.get("ok") and data.get("unified"):
                    print(f"[sync] OK /health -> {out}", flush=True)
                    return 0
                last_err = out
            except Exception as exc:
                last_err = f"{exc}: {out}"
        else:
            last_err = (hc.stderr.decode("utf-8", errors="replace") or out).strip()
        time.sleep(1.0)

    print(f"ERROR: unified worker did not report healthy within 25s. Last: {last_err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
