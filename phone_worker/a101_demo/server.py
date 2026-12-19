"""On-device authenticated HTTP worker exposing A101 app search over Tailscale/LAN."""

from __future__ import annotations

import hmac
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import DEFAULT_SELECTORS_PATH
from .flow import A101Session
from .local_driver import LocalU2Driver


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def build_server(
    host: str,
    port: int,
    token: str,
    driver: Any,
    selectors: dict[str, Any],
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer exposing authenticated GET /health and POST /search."""
    search_lock = threading.Lock()

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            sys.stdout.write(f"[{ts}] {self.address_string()} - {format % args}\n")
            sys.stdout.flush()

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            auth = self.headers.get("Authorization", "")
            prefix = "Bearer "
            if not auth.startswith(prefix):
                return False
            presented = auth[len(prefix) :].strip()
            return hmac.compare_digest(presented.encode("utf-8"), token.encode("utf-8"))

        def do_GET(self) -> None:
            if not self._authorized():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if self.path.split("?")[0] != "/health":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "busy": search_lock.locked(),
                    "screen_on": bool(driver.is_screen_on()),
                    "u2_alive": bool(driver.is_u2_alive()),
                },
            )

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if self.path.split("?")[0] != "/search":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                return

            try:
                raw = self.rfile.read(length)
                req_data = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return

            if not isinstance(req_data, dict):
                self._send_json(400, {"ok": False, "error": "payload_must_be_object"})
                return

            queries = req_data.get("queries")
            if (
                not isinstance(queries, list)
                or not queries
                or len(queries) > 50
                or not all(isinstance(q, str) and q.strip() for q in queries)
            ):
                self._send_json(400, {"ok": False, "error": "queries must be a non-empty list of 1..50 strings"})
                return

            max_items = int(req_data.get("max_items", 12))
            max_scrolls = int(req_data.get("max_scrolls", 1))
            clean_queries = [q.strip() for q in queries]

            t0 = time.monotonic()
            results: dict[str, list[dict[str, Any]]] = {}
            errors: dict[str, str] = {}

            with search_lock:
                driver.begin_dark_session()
                try:
                    consecutive_failures = 0
                    with A101Session(driver, selectors, close_on_exit=True) as session:
                        for q in clean_queries:
                            try:
                                out = session.search(
                                    query=q,
                                    max_items=max_items,
                                    max_scrolls=max_scrolls,
                                    take_screenshots=False,
                                )
                                results[q] = list(out.get("items") or [])
                                consecutive_failures = 0
                            except Exception as exc:
                                errors[q] = f"{type(exc).__name__}: {exc}"
                                consecutive_failures += 1
                                if consecutive_failures >= 3:
                                    break
                finally:
                    driver.end_dark_session()

            self._send_json(
                200,
                {
                    "ok": True,
                    "driver": getattr(driver, "driver_name", "local-u2"),
                    "elapsed_sec": round(time.monotonic() - t0, 2),
                    "results": results,
                    "errors": errors,
                },
            )

    return ThreadingHTTPServer((host, port), _Handler)


def main() -> int:
    try:
        from unified_server import main as unified_main  # type: ignore[import-not-found]
    except Exception:
        unified_main = None
    if unified_main is not None:
        return int(unified_main())

    token = (os.environ.get("A101_SERVER_TOKEN") or "").strip()
    if not token:
        print("ERROR: A101_SERVER_TOKEN is required and must be non-empty.", file=sys.stderr)
        return 1

    host = os.environ.get("A101_SERVER_HOST", "0.0.0.0")
    port = int(os.environ.get("A101_SERVER_PORT", "8765"))
    dim_backlight = _env_bool("A101_DIM_BACKLIGHT", default=True)
    selectors_path = Path(os.environ.get("A101_SELECTORS_PATH", str(DEFAULT_SELECTORS_PATH)))
    selectors = json.loads(selectors_path.read_text(encoding="utf-8"))

    driver = LocalU2Driver(dim_backlight=dim_backlight)
    srv = build_server(host=host, port=port, token=token, driver=driver, selectors=selectors)
    print(f"[a101-server] Listening on http://{host}:{port} (dim_backlight={dim_backlight})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
