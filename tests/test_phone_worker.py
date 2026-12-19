from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
PHONE_WORKER_DIR = ROOT / "phone_worker"
if str(PHONE_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(PHONE_WORKER_DIR))

from market_takip.config import load_config
from market_takip.connectors import getir_app
from market_takip.filters import SnackFilter

import unified_server  # type: ignore[import-not-found]
from a101_demo.local_driver import LocalU2Driver  # type: ignore[import-not-found]
from getir_demo.flow import GetirServiceUnavailableError, _crop_png_stdlib, _png_chunk  # type: ignore[import-not-found]


def _make_png(width: int, height: int, color_type: int, filter_types: list[int]) -> bytes:
    """Build a valid 8-bit RGB/RGBA PNG using specific per-row filter types (0..4)."""
    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    raw_rows: list[bytes] = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            if color_type == 2:
                row.extend([(x * 37 + y * 13) & 0xFF, (x * 11 + y * 53) & 0xFF, (x * 7 + y * 29 + 90) & 0xFF])
            else:
                row.extend(
                    [
                        (x * 37 + y * 13) & 0xFF,
                        (x * 11 + y * 53) & 0xFF,
                        (x * 7 + y * 29 + 90) & 0xFF,
                        255,
                    ]
                )
        raw_rows.append(bytes(row))

    def _paeth(a: int, b: int, c: int) -> int:
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        if pa <= pb and pa <= pc:
            return a
        return b if pb <= pc else c

    filtered = bytearray()
    prev = bytes(stride)
    for y, row in enumerate(raw_rows):
        ft = filter_types[y % len(filter_types)]
        filtered.append(ft)
        if ft == 0:
            filtered.extend(row)
        elif ft == 1:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                filtered.append((row[i] - a) & 0xFF)
        elif ft == 2:
            for i in range(stride):
                filtered.append((row[i] - prev[i]) & 0xFF)
        elif ft == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                filtered.append((row[i] - ((a + prev[i]) >> 1)) & 0xFF)
        elif ft == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                filtered.append((row[i] - _paeth(a, b, c)) & 0xFF)
        prev = row

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(filtered)))
        + _png_chunk(b"IEND", b"")
    )


def _decode_unfiltered_pixels(png_bytes: bytes) -> tuple[int, int, int, bytes]:
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    w = h = ct = 0
    idat = bytearray()
    while pos < len(png_bytes):
        ln = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data = png_bytes[pos + 8 : pos + 8 + ln]
        pos += 12 + ln
        if ctype == b"IHDR":
            w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", data)
            assert bd == 8 and il == 0
        elif ctype == b"IDAT":
            idat.extend(data)
        elif ctype == b"IEND":
            break
    raw = zlib.decompress(bytes(idat))
    bpp = 3 if ct == 2 else 4
    stride = w * bpp
    out = bytearray()
    for y in range(h):
        off = y * (1 + stride)
        assert raw[off] == 0
        out.extend(raw[off + 1 : off + 1 + stride])
    return w, h, ct, bytes(out)


class _FakeDriver:
    driver_name = "local-u2"

    def __init__(self) -> None:
        self.events: list[str] = []
        self.screen_on = False

    def is_screen_on(self) -> bool:
        return self.screen_on

    def is_u2_alive(self) -> bool:
        return True

    def begin_dark_session(self) -> None:
        self.events.append("begin_dark")
        self.screen_on = True

    def end_dark_session(self) -> None:
        self.events.append("end_dark")
        self.screen_on = False


class _FakeA101Session:
    def __init__(self, driver, selectors, close_on_exit=True) -> None:
        self.driver = driver

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def search(self, query: str, max_items: int = 12, max_scrolls: int = 1, take_screenshots: bool = False):
        return {"items": [{"name": f"Haribo Test {query} 130 G", "price": 59.5, "old_price": None, "raw_texts": []}]}


class _FakeGetirSession:
    unavailable_reason_map: dict[str, str] = {}

    def __init__(self, driver, selectors, close_on_exit=True, service: str = "getir") -> None:
        self.service = service
        self.address = "Çankırı Merkez"
        self.delivery_eta = "30-45 dk" if service == "getirbuyuk" else "15-20 dk"

    def __enter__(self):
        if self.service in self.unavailable_reason_map:
            raise GetirServiceUnavailableError(self.service, self.unavailable_reason_map[self.service])
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def scan_campaigns(
        self,
        max_banners: int = 12,
        include_banner_taps: bool = False,
        include_campaign_products: bool = True,
        include_png_b64: bool = False,
    ):
        png_b64 = base64.b64encode(_make_png(4, 4, 2, [0])).decode("ascii")
        b_item = {"index": 0, "hash": "abc123def4567890", "title": "Görsel banner", "texts": [], "screenshot": ""}
        if include_png_b64:
            b_item["png_b64"] = png_b64
        return {
            "address": self.address,
            "delivery_eta": self.delivery_eta,
            "campaigns": [{"title": "300 TL indirim!", "kind": "BASKET_DISCOUNT", "discount_tl": 300.0, "source": "dynamic_card"}],
            "banners": [b_item],
            "campaign_items": [],
        }

    def search(self, query: str, max_items: int = 12, max_scrolls: int = 1, take_screenshots: bool = False):
        return {
            "items": [
                {
                    "name": f"Eti Hoşbeş Gofret 142 g",
                    "price": 49.99,
                    "old_price": None,
                    "in_stock": True,
                    "condition_text": "",
                    "raw_texts": ["Sepete Ekle"],
                }
            ]
        }


class TestPhoneWorker(unittest.TestCase):
    def test_crop_png_stdlib_rgb_and_rgba_all_filters(self) -> None:
        for color_type in (2, 6):
            bpp = 3 if color_type == 2 else 4
            src = _make_png(8, 10, color_type, [0, 1, 2, 3, 4])
            cropped, h = _crop_png_stdlib(src, (2, 3, 6, 8))
            w, hh, ct, px = _decode_unfiltered_pixels(cropped)
            self.assertEqual((w, hh, ct), (4, 5, color_type))
            expected = bytearray()
            for y in range(3, 8):
                for x in range(2, 6):
                    if color_type == 2:
                        expected.extend([(x * 37 + y * 13) & 0xFF, (x * 11 + y * 53) & 0xFF, (x * 7 + y * 29 + 90) & 0xFF])
                    else:
                        expected.extend(
                            [(x * 37 + y * 13) & 0xFF, (x * 11 + y * 53) & 0xFF, (x * 7 + y * 29 + 90) & 0xFF, 255]
                        )
            self.assertEqual(px, bytes(expected))
            self.assertEqual(h, hashlib.sha256(bytes(expected)).hexdigest()[:16])
            self.assertEqual(len(px), 4 * 5 * bpp)

    def test_local_u2_driver_dark_session_timeout_and_sleep_restore(self) -> None:
        drv = LocalU2Driver(dim_backlight=True, backlight_path="/nonexistent/backlight")
        cmds: list[str] = []
        state = {"awake": False, "keyguard": False}

        def fake_sh(cmd: str, timeout: float = 15.0):
            cmds.append(cmd)
            out = ""
            if "dumpsys power" in cmd:
                out = "Display Power: state=ON\nmWakefulness=Awake" if state["awake"] else "Display Power: state=OFF\nmWakefulness=Asleep"
            elif "dumpsys window" in cmd:
                out = "isKeyguardShowing=true" if state["keyguard"] else "isKeyguardShowing=false"
            elif "screen_brightness_mode" in cmd and "get" in cmd:
                out = "1\n"
            elif "screen_brightness" in cmd and "get" in cmd:
                out = "320\n"
            elif "screen_off_timeout" in cmd and "get" in cmd:
                out = "30000\n"
            elif "input keyevent 224" in cmd:
                state["awake"] = True
            elif "input keyevent 223" in cmd:
                state["awake"] = False
            return subprocess.CompletedProcess(args=["sh"], returncode=0, stdout=out, stderr="")

        with mock.patch.object(drv, "_sh", side_effect=fake_sh):
            drv.begin_dark_session()
            self.assertIn("settings put system screen_off_timeout 600000", cmds)
            self.assertTrue(state["awake"])
            # Simulate system sleep during session; ensure_awake brings it back
            state["awake"] = False
            self.assertTrue(drv.ensure_awake(timeout=2.0))
            self.assertTrue(state["awake"])
            drv.end_dark_session()
            self.assertIn("settings put system screen_off_timeout 30000", cmds)
            self.assertIn("settings put system screen_brightness 320", cmds)
            self.assertIn("settings put system screen_brightness_mode 1", cmds)
            self.assertFalse(state["awake"])

    def test_unified_server_endpoints_and_remote_banner_vision_flow(self) -> None:
        drv = _FakeDriver()
        token = "test-worker-token-123"
        srv = unified_server.build_unified_server(
            host="127.0.0.1",
            port=0,
            token=token,
            driver=drv,
            a101_selectors={},
            getir_selectors={},
        )
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        def _req(path: str, method: str = "GET", body: dict | None = None, auth: bool = True):
            headers = {"Content-Type": "application/json"}
            if auth:
                headers["Authorization"] = f"Bearer {token}"
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
            with urllib.request.urlopen(r, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        try:
            with mock.patch.object(unified_server, "A101Session", _FakeA101Session), mock.patch.object(
                unified_server, "GetirSession", _FakeGetirSession
            ):
                # 401 without token
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _req("/health", auth=False)
                self.assertEqual(ctx.exception.code, 401)

                # /health
                code, health = _req("/health")
                self.assertEqual(code, 200)
                self.assertTrue(health["unified"])
                self.assertEqual(health["apps"], ["a101", "getir", "getirbuyuk"])
                self.assertFalse(health["screen_on"])

                # A101 POST /search
                code, a_res = _req("/search", method="POST", body={"queries": ["haribo"]})
                self.assertEqual(code, 200)
                self.assertTrue(a_res["ok"])
                self.assertIn("haribo", a_res["results"])
                self.assertFalse(drv.screen_on)

                # Getir remote via A101_REMOTE_URL/TOKEN fallback (zero extra secrets!)
                cfg = load_config()
                sf = SnackFilter(cfg)
                with mock.patch.dict(
                    os.environ,
                    {
                        "A101_REMOTE_URL": base,
                        "A101_REMOTE_TOKEN": token,
                        "GETIR_REMOTE_URL": "",
                        "GETIR_REMOTE_TOKEN": "",
                    },
                    clear=False,
                ):
                    r_url, r_tok, _, is_ded = getir_app._resolve_remote_info(cfg)
                    self.assertEqual((r_url, r_tok, is_ded), (base, token, False))

                    with mock.patch.object(getir_app, "enrich_banners_with_vision", return_value=[]) as mock_vis:
                        gb = getir_app.search_getir_app_bundle(
                            ["gofret"],
                            sf,
                            cfg,
                            include_campaigns=True,
                            enable_vision=True,
                            service="getirbuyuk",
                        )
                    self.assertEqual(len(gb["offers"]), 1)
                    self.assertEqual(gb["offers"][0].market, "GetirBüyük")
                    self.assertEqual(len(gb["campaigns"]), 1)
                    self.assertEqual(len(gb["banners"]), 1)
                    self.assertTrue(gb["banners"][0].get("png_b64"))
                    mock_vis.assert_called_once()
                    self.assertFalse(drv.screen_on)

                # Unavailable service handled gracefully
                _FakeGetirSession.unavailable_reason_map = {"getirbuyuk": "Bölgede yok"}
                try:
                    code, un_res = _req(
                        "/getir/search",
                        method="POST",
                        body={"service": "getirbuyuk", "queries": ["gofret"], "include_campaigns": True},
                    )
                    self.assertEqual(code, 200)
                    self.assertTrue(un_res["unavailable"])
                finally:
                    _FakeGetirSession.unavailable_reason_map = {}

                # Dark session pairing balanced
                self.assertEqual(drv.events.count("begin_dark"), drv.events.count("end_dark"))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
