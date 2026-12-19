"""Unified on-device authenticated HTTP worker for A101, Getir, and GetirBüyük over Tailscale/LAN."""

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
from urllib.parse import parse_qs, urlparse

from a101_demo import DEFAULT_SELECTORS_PATH as A101_DEFAULT_SELECTORS_PATH
from a101_demo.flow import A101Session
from a101_demo.local_driver import LocalU2Driver
from getir_demo import DEFAULT_SELECTORS_PATH as GETIR_DEFAULT_SELECTORS_PATH
from getir_demo.flow import GetirServiceUnavailableError, GetirSession, normalize_service


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _load_selectors(env_var: str, default_path: Path, fallback_path: Path | None = None) -> dict[str, Any]:
    raw_env = (os.environ.get(env_var) or "").strip()
    candidates = [Path(raw_env)] if raw_env else []
    candidates.append(default_path)
    if fallback_path is not None:
        candidates.append(fallback_path)
    for p in candidates:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Selectors file not found for {env_var}: {[str(c) for c in candidates]}")


def build_unified_server(
    host: str,
    port: int,
    token: str,
    driver: Any,
    a101_selectors: dict[str, Any],
    getir_selectors: dict[str, Any],
) -> ThreadingHTTPServer:
    """Create a single ThreadingHTTPServer serving A101, Getir, and GetirBüyük with one device lock."""
    work_lock = threading.Lock()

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

        def _read_json_body(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                return None
            if length <= 0:
                return {}
            try:
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return None
            if not isinstance(data, dict):
                self._send_json(400, {"ok": False, "error": "payload_must_be_object"})
                return None
            return data

        def _run_a101_search(self, req_data: dict[str, Any]) -> None:
            queries = req_data.get("queries")
            if (
                not isinstance(queries, list)
                or not queries
                or len(queries) > 60
                or not all(isinstance(q, str) and q.strip() for q in queries)
            ):
                self._send_json(400, {"ok": False, "error": "queries must be a non-empty list of 1..60 strings"})
                return
            max_items = int(req_data.get("max_items", 12))
            max_scrolls = int(req_data.get("max_scrolls", 1))
            clean_queries = [q.strip() for q in queries]

            t0 = time.monotonic()
            results: dict[str, list[dict[str, Any]]] = {}
            errors: dict[str, str] = {}

            with work_lock:
                driver.begin_dark_session()
                try:
                    consecutive_failures = 0
                    with A101Session(driver, a101_selectors, close_on_exit=True) as session:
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
                    "app": "a101",
                    "driver": getattr(driver, "driver_name", "local-u2"),
                    "elapsed_sec": round(time.monotonic() - t0, 2),
                    "results": results,
                    "errors": errors,
                },
            )

        def _run_getir_campaigns(
            self,
            max_banners: int = 12,
            include_banner_taps: bool = False,
            service: str = "getir",
        ) -> dict[str, Any]:
            svc = normalize_service(service)
            t0 = time.monotonic()
            with work_lock:
                driver.begin_dark_session()
                try:
                    with GetirSession(driver, getir_selectors, close_on_exit=True, service=svc) as session:
                        out = session.scan_campaigns(
                            max_banners=max_banners,
                            include_banner_taps=include_banner_taps,
                            include_campaign_products=True,
                            include_png_b64=True,
                        )
                except GetirServiceUnavailableError as exc:
                    return {
                        "ok": False,
                        "unavailable": True,
                        "unavailable_reason": exc.reason,
                        "service": exc.service,
                        "address": "",
                        "delivery_eta": "",
                        "campaigns": [],
                        "banners": [],
                        "campaign_items": [],
                        "elapsed_sec": round(time.monotonic() - t0, 2),
                    }
                finally:
                    driver.end_dark_session()
            out["ok"] = True
            out["service"] = svc
            out["driver"] = getattr(driver, "driver_name", "local-u2")
            out["elapsed_sec"] = round(time.monotonic() - t0, 2)
            return out

        def _run_getir_search(self, req_data: dict[str, Any]) -> None:
            raw_queries = req_data.get("queries")
            include_campaigns = bool(req_data.get("include_campaigns", False))
            if raw_queries is None and include_campaigns:
                clean_queries: list[str] = []
            elif (
                isinstance(raw_queries, list)
                and len(raw_queries) <= 60
                and all(isinstance(q, str) and q.strip() for q in raw_queries)
                and (raw_queries or include_campaigns)
            ):
                clean_queries = [q.strip() for q in raw_queries]
            else:
                self._send_json(
                    400,
                    {"ok": False, "error": "queries must be 1..60 strings (or empty when include_campaigns=true)"},
                )
                return

            max_items = int(req_data.get("max_items", 12))
            max_scrolls = int(req_data.get("max_scrolls", 1))
            max_banners = int(req_data.get("max_banners", 12))
            include_banner_taps = bool(req_data.get("include_banner_taps", False))
            svc = normalize_service(str(req_data.get("service") or "getir"))

            t0 = time.monotonic()
            results: dict[str, list[dict[str, Any]]] = {}
            errors: dict[str, str] = {}
            address = ""
            delivery_eta = ""
            campaigns_out: dict[str, Any] | None = None

            with work_lock:
                driver.begin_dark_session()
                try:
                    consecutive_failures = 0
                    with GetirSession(driver, getir_selectors, close_on_exit=True, service=svc) as session:
                        address = session.address
                        delivery_eta = session.delivery_eta
                        if include_campaigns:
                            try:
                                campaigns_out = session.scan_campaigns(
                                    max_banners=max_banners,
                                    include_banner_taps=include_banner_taps,
                                    include_campaign_products=True,
                                    include_png_b64=True,
                                )
                            except GetirServiceUnavailableError:
                                raise
                            except Exception as exc:
                                errors["__campaigns__"] = f"{type(exc).__name__}: {exc}"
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
                            except GetirServiceUnavailableError:
                                raise
                            except Exception as exc:
                                errors[q] = f"{type(exc).__name__}: {exc}"
                                consecutive_failures += 1
                                if consecutive_failures >= 3:
                                    break
                        address = str((campaigns_out or {}).get("address") or session.address or address)
                        delivery_eta = str((campaigns_out or {}).get("delivery_eta") or session.delivery_eta or delivery_eta)
                except GetirServiceUnavailableError as exc:
                    self._send_json(
                        200,
                        {
                            "ok": False,
                            "unavailable": True,
                            "unavailable_reason": exc.reason,
                            "service": exc.service,
                            "driver": getattr(driver, "driver_name", "local-u2"),
                            "elapsed_sec": round(time.monotonic() - t0, 2),
                            "address": "",
                            "delivery_eta": "",
                            "results": {},
                            "errors": {},
                            "campaigns": [],
                            "banners": [],
                            "campaign_items": [],
                        },
                    )
                    return
                finally:
                    driver.end_dark_session()

            self._send_json(
                200,
                {
                    "ok": True,
                    "service": svc,
                    "driver": getattr(driver, "driver_name", "local-u2"),
                    "elapsed_sec": round(time.monotonic() - t0, 2),
                    "address": address,
                    "delivery_eta": delivery_eta,
                    "results": results,
                    "errors": errors,
                    "campaigns": list((campaigns_out or {}).get("campaigns") or []),
                    "banners": list((campaigns_out or {}).get("banners") or []),
                    "campaign_items": list((campaigns_out or {}).get("campaign_items") or []),
                },
            )

        def do_GET(self) -> None:
            if not self._authorized():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "unified": True,
                        "apps": ["a101", "getir", "getirbuyuk"],
                        "busy": work_lock.locked(),
                        "screen_on": bool(driver.is_screen_on()),
                        "u2_alive": bool(driver.is_u2_alive()),
                    },
                )
                return
            if path == "/getir/campaigns":
                try:
                    qs = parse_qs(parsed.query)
                    svc = normalize_service((qs.get("service") or ["getir"])[0])
                    max_banners = int((qs.get("max_banners") or ["12"])[0])
                    self._send_json(200, self._run_getir_campaigns(max_banners=max_banners, service=svc))
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            path = urlparse(self.path).path
            if path in ("/search", "/a101/search"):
                req_data = self._read_json_body()
                if req_data is None:
                    return
                try:
                    self._run_a101_search(req_data)
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return
            if path == "/getir/search":
                req_data = self._read_json_body()
                if req_data is None:
                    return
                try:
                    self._run_getir_search(req_data)
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return
            if path == "/getir/campaigns":
                req_data = self._read_json_body()
                if req_data is None:
                    return
                max_banners = int(req_data.get("max_banners", 12))
                include_banner_taps = bool(req_data.get("include_banner_taps", False))
                svc = normalize_service(str(req_data.get("service") or "getir"))
                try:
                    self._send_json(
                        200,
                        self._run_getir_campaigns(
                            max_banners=max_banners,
                            include_banner_taps=include_banner_taps,
                            service=svc,
                        ),
                    )
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

    return ThreadingHTTPServer((host, port), _Handler)


def main() -> int:
    token = (os.environ.get("A101_SERVER_TOKEN") or os.environ.get("WORKER_SERVER_TOKEN") or "").strip()
    if not token:
        print("ERROR: A101_SERVER_TOKEN (or WORKER_SERVER_TOKEN) is required.", file=sys.stderr)
        return 1

    host = os.environ.get("A101_SERVER_HOST", "0.0.0.0")
    port = int(os.environ.get("A101_SERVER_PORT", "8765"))
    dim_backlight = _env_bool("A101_DIM_BACKLIGHT", default=True)
    worker_root = Path(__file__).resolve().parent
    a101_selectors = _load_selectors(
        "A101_SELECTORS_PATH",
        A101_DEFAULT_SELECTORS_PATH,
        fallback_path=worker_root / "selectors.json",
    )
    getir_selectors = _load_selectors(
        "GETIR_SELECTORS_PATH",
        GETIR_DEFAULT_SELECTORS_PATH,
    )

    driver = LocalU2Driver(dim_backlight=dim_backlight)
    srv = build_unified_server(
        host=host,
        port=port,
        token=token,
        driver=driver,
        a101_selectors=a101_selectors,
        getir_selectors=getir_selectors,
    )
    print(
        f"[unified-worker] Listening on http://{host}:{port} "
        f"(apps=a101,getir,getirbuyuk, dim_backlight={dim_backlight})",
        flush=True,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
