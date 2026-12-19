"""End-to-end ADB/UiAutomator2 search and campaign scan flow for the Getir Android app."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import struct
import time
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from a101_demo.adb import AdbError, fold_ascii_for_input  # type: ignore[import-not-found]
from a101_demo.ui import center, find_first, parse_bounds, wait_for  # type: ignore[import-not-found]

from . import PROJECT_ROOT
from .parser import (
    parse_campaign_text,
    parse_coupons,
    parse_delivery_info,
    parse_dynamic_cards,
    parse_products,
    parse_results_header,
)


SERVICE_LABELS: dict[str, str] = {
    "getir": "Getir",
    "getirbuyuk": "GetirBüyük",
}


class GetirServiceUnavailableError(RuntimeError):
    """Raised when a Getir sub-service (e.g. GetirBüyük) is not available at the current address."""

    def __init__(self, service: str, reason: str) -> None:
        self.service = normalize_service(service)
        self.reason = reason.strip() or f"{SERVICE_LABELS.get(self.service, self.service)} bu bölgede kullanılamıyor"
        super().__init__(self.reason)


def normalize_service(service: str | None) -> str:
    raw = (service or "getir").strip().lower().replace("ü", "u").replace(" ", "").replace("-", "").replace("_", "")
    if raw in ("getirbuyuk", "buyuk", "gb"):
        return "getirbuyuk"
    return "getir"


def resolve_service_selectors(selectors: dict[str, Any], service: str = "getir") -> dict[str, Any]:
    """Merge per-service selector overrides onto base selectors without mutating the input dict."""
    svc = normalize_service(service)
    merged = dict(selectors)
    svc_map = selectors.get("services")
    if isinstance(svc_map, dict) and isinstance(svc_map.get(svc), dict):
        for k, v in svc_map[svc].items():
            if k != "label":
                merged[k] = v
    elif svc == "getirbuyuk":
        merged["landing_service_descs"] = ["getirbüyük", "getirbuyuk", "getir büyük", "getir buyuk"]
    return merged


def _detect_unavailable_reason(root: ET.Element, selectors: dict[str, Any]) -> str | None:
    phrases = [
        p.replace("İ", "i").replace("I", "ı").casefold()
        for p in selectors.get(
            "unavailable_phrases",
            [
                "hizmet vermiyoruz",
                "hizmet vermiyor",
                "hizmet dışındasınız",
                "henüz bölgenizde",
                "bu adreste hizmet",
                "şu an hizmet veremiyoruz",
                "bölgenizde değil",
                "kullanılamıyor",
                "bu hizmet şu an",
                "adresinizde hizmet",
            ],
        )
    ]
    for node in root.iter("node"):
        if node.attrib.get("package") == "com.android.systemui":
            continue
        for attr in ("text", "content-desc"):
            txt = (node.attrib.get(attr) or "").strip()
            if not txt:
                continue
            low = txt.replace("İ", "i").replace("I", "ı").casefold()
            if any(p in low for p in phrases):
                return txt
    return None


def _find_service_card(root: ET.Element, descs: list[str]) -> ET.Element | None:
    d_norms = [d.replace("İ", "i").replace("I", "ı").casefold().strip() for d in descs if d.strip()]
    for target in d_norms:
        for node in root.iter("node"):
            cd = (node.attrib.get("content-desc") or "").replace("İ", "i").replace("I", "ı").casefold().strip()
            txt = (node.attrib.get("text") or "").replace("İ", "i").replace("I", "ı").casefold().strip()
            if cd == target or txt == target:
                if center(node) is not None:
                    return node
    return None


def normalize_name(name: str) -> str:
    s = name.replace("İ", "i").replace("I", "ı").casefold()
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s+", " ", s).strip()


def slugify(text: str) -> str:
    folded = fold_ascii_for_input(text).replace("%s", "_")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", folded).strip("_").lower()
    return slug or "query"


def _find_exact_id(root: ET.Element, resource_id: str) -> ET.Element | None:
    for node in root.iter("node"):
        if node.attrib.get("resource-id", "") == resource_id:
            return node
    return None


def _has_any_id(root: ET.Element, ids: list[str]) -> bool:
    id_set = set(ids)
    for node in root.iter("node"):
        if node.attrib.get("resource-id", "") in id_set:
            return True
    return False


def _has_any_desc(root: ET.Element, descs: list[str]) -> bool:
    d_set = {d.casefold() for d in descs}
    for node in root.iter("node"):
        cd = node.attrib.get("content-desc", "").strip().casefold()
        if cd in d_set:
            return True
    return False


def _is_keyboard_visible(root: ET.Element) -> bool:
    return any("inputmethod" in (n.attrib.get("package") or "") for n in root.iter("node"))


def _dismiss_getir_popups(driver: Any, selectors: dict[str, Any], max_rounds: int = 5, interval: float = 0.4) -> int:
    dismiss_ids = list(selectors.get("popup_dismiss_ids", []))
    dismiss_texts = {t.casefold() for t in selectors.get("popup_dismiss_texts", [])}
    dismiss_descs = {d.casefold() for d in selectors.get("popup_dismiss_descs", [])}
    tooltip_id = selectors.get("tooltip_id", "com.getir:id/tooltipTextView")
    tapped = 0

    for _ in range(max_rounds):
        root = driver.dump()
        target_pt: tuple[int, int] | None = None

        # Tooltip overlay: tap Back or top toolbar safe area (never center, which may open AddressActivity)
        if find_first(root, resource_id=tooltip_id) is not None:
            w, _ = driver.wm_size()
            driver.tap(w // 2, 160)
            tapped += 1
            time.sleep(interval)
            continue

        # 1. Exact resource-id match
        for rid in dismiss_ids:
            node = find_first(root, resource_id=rid)
            if node is not None:
                pt = center(node)
                if pt is not None:
                    target_pt = pt
                    break

        # 2. Text / content-desc match
        if target_pt is None:
            for node in root.iter("node"):
                t = node.attrib.get("text", "").strip().casefold()
                cd = node.attrib.get("content-desc", "").strip().casefold()
                if (t and t in dismiss_texts) or (cd and cd in dismiss_descs):
                    pt = center(node)
                    if pt is not None:
                        target_pt = pt
                        break

        if target_pt is None:
            break
        driver.tap(*target_pt)
        tapped += 1
        time.sleep(interval)

    return tapped


_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _crop_raw_rgba_to_png(
    width: int,
    height: int,
    bpp: int,
    pixels: bytes,
    box: tuple[int, int, int, int],
) -> tuple[bytes, str]:
    """Slice a raw RGB/RGBA framebuffer directly into a cropped PNG and SHA-256 pixel hash."""
    if bpp not in (3, 4):
        raise ValueError(f"Unsupported bpp: {bpp}")
    expected_len = width * height * bpp
    if width <= 0 or height <= 0 or len(pixels) < expected_len:
        raise ValueError(f"Invalid raw framebuffer ({width}x{height}x{bpp}, got {len(pixels)} bytes)")

    x1 = max(0, min(width, int(box[0])))
    y1 = max(0, min(height, int(box[1])))
    x2 = max(0, min(width, int(box[2])))
    y2 = max(0, min(height, int(box[3])))
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f"Empty crop box {(x1, y1, x2, y2)} for {width}x{height}")

    stride = width * bpp
    slice_start = x1 * bpp
    slice_end = x2 * bpp
    cropped_rows = [
        pixels[y * stride + slice_start : y * stride + slice_end]
        for y in range(y1, y2)
    ]

    new_w = x2 - x1
    new_h = y2 - y1
    color_type = 6 if bpp == 4 else 2
    ihdr = struct.pack(">IIBBBBB", new_w, new_h, 8, color_type, 0, 0, 0)
    idat_raw = b"".join(b"\x00" + r for r in cropped_rows)
    out_bytes = (
        _PNG_SIG
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(idat_raw, level=3))
        + _png_chunk(b"IEND", b"")
    )
    pixel_hash = hashlib.sha256(b"".join(cropped_rows)).hexdigest()[:16]
    return out_bytes, pixel_hash


def _crop_png_stdlib(png_bytes: bytes, box: tuple[int, int, int, int]) -> tuple[bytes, str]:
    """Pure-stdlib PNG cropper for 8-bit non-interlaced RGB/RGBA PNGs (filter types 0..4)."""
    if not png_bytes.startswith(_PNG_SIG):
        raise ValueError("Not a PNG image")
    pos = 8
    length_total = len(png_bytes)
    width = height = bit_depth = color_type = interlace = 0
    saw_ihdr = False
    idat_parts: list[bytes] = []
    while pos + 8 <= length_total:
        chunk_len = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        chunk_type = png_bytes[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + chunk_len
        if chunk_end + 4 > length_total:
            raise ValueError("Truncated PNG chunk")
        chunk_data = png_bytes[chunk_start:chunk_end]
        pos = chunk_end + 4
        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk_data)
            saw_ihdr = True
        elif chunk_type == b"IDAT":
            idat_parts.append(chunk_data)
        elif chunk_type == b"IEND":
            break
    if not saw_ihdr:
        raise ValueError("Missing IHDR chunk")
    if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
        raise ValueError(f"Unsupported PNG format (bit_depth={bit_depth}, color_type={color_type}, interlace={interlace})")

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat_parts))
    expected_len = height * (1 + stride)
    if len(raw) < expected_len:
        raise ValueError(f"Decompressed PNG data too short ({len(raw)} < {expected_len})")

    x1 = max(0, min(width, int(box[0])))
    y1 = max(0, min(height, int(box[1])))
    x2 = max(0, min(width, int(box[2])))
    y2 = max(0, min(height, int(box[3])))
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f"Empty crop box {(x1, y1, x2, y2)} for {width}x{height}")

    prev = bytearray(stride)
    cropped_rows: list[bytes] = []
    offset = 0
    slice_start = x1 * bpp
    slice_end = x2 * bpp
    for y in range(height):
        if y >= y2:
            break
        filt = raw[offset]
        row = bytearray(raw[offset + 1 : offset + 1 + stride])
        offset += 1 + stride
        if filt == 0:
            pass
        elif filt == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                row[i] = (row[i] + ((a + b) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth_predictor(a, b, c)) & 0xFF
        else:
            raise ValueError(f"Unsupported PNG filter type: {filt}")
        if y1 <= y < y2:
            cropped_rows.append(bytes(row[slice_start:slice_end]))
        prev = row

    new_w = x2 - x1
    new_h = y2 - y1
    ihdr = struct.pack(">IIBBBBB", new_w, new_h, 8, color_type, 0, 0, 0)
    idat_raw = b"".join(b"\x00" + r for r in cropped_rows)
    out_bytes = (
        _PNG_SIG
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(idat_raw, level=3))
        + _png_chunk(b"IEND", b"")
    )
    pixel_hash = hashlib.sha256(b"".join(cropped_rows)).hexdigest()[:16]
    return out_bytes, pixel_hash


def _crop_banner_bytes(png_bytes: bytes, box: tuple[int, int, int, int]) -> tuple[bytes, str]:
    """Crop banner box from PNG bytes and return (cropped_png_bytes, sha256_prefix)."""
    try:
        from PIL import Image  # type: ignore[import-not-found]

        img = Image.open(io.BytesIO(png_bytes))
        crop = img.crop(box)
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        out_bytes = buf.getvalue()
        h = hashlib.sha256(crop.tobytes()).hexdigest()[:16]
        return out_bytes, h
    except Exception:
        try:
            return _crop_png_stdlib(png_bytes, box)
        except Exception:
            h = hashlib.sha256(png_bytes).hexdigest()[:16]
            return png_bytes, h


class GetirSession:
    """Reusable session keeping the Getir Android app open across searches & campaign scans."""

    def __init__(
        self,
        driver: Any,
        selectors: dict[str, Any],
        close_on_exit: bool = True,
        service: str = "getir",
    ) -> None:
        self.driver = driver
        self.service = normalize_service(service)
        self.service_label = SERVICE_LABELS.get(self.service, self.service)
        self.selectors = resolve_service_selectors(selectors, self.service)
        self.close_on_exit = close_on_exit
        self._is_open = False
        self._last_header: str | None = None
        self._last_first_name: str | None = None
        self._last_query: str | None = None
        self.address: str = ""
        self.delivery_eta: str = ""
        self.unavailable_reason: str = ""

        is_u2 = "u2" in str(getattr(driver, "driver_name", "adb")).lower()
        self._poll_interval = 0.15 if is_u2 else 0.5
        self._popup_interval = 0.35 if is_u2 else 0.8
        self._type_settle = 0.25 if is_u2 else 0.7
        self._swipe_ms = 260 if is_u2 else 420
        self._swipe_settle = 0.25 if is_u2 else 0.7
        self._results_timeout = 5.5 if is_u2 else 8.0

    def __enter__(self) -> GetirSession:
        self.ensure_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.close_on_exit:
            self.close()

    def _is_market_main(self, root: ET.Element) -> bool:
        nav_ids = [
            self.selectors.get("nav_home_id", "com.getir:id/ga_navbutton_first"),
            self.selectors.get("nav_search_id", "com.getir:id/ga_navbutton_second"),
            self.selectors.get("nav_campaigns_id", "com.getir:id/ga_navbutton_last"),
        ]
        return _has_any_id(root, nav_ids)

    def ensure_open(self, force: bool = False) -> None:
        if self._is_open and not force:
            return
        pkg = self.selectors.get("package", "com.getir")
        landing_descs = self.selectors.get("landing_service_descs", ["getirmarket", "getir"])
        popup_ids = list(self.selectors.get("popup_dismiss_ids", []))
        nav_search_id = self.selectors.get("nav_search_id", "com.getir:id/ga_navbutton_second")

        self._last_header = None
        self._last_first_name = None
        self._last_query = None
        self.unavailable_reason = ""

        if hasattr(self.driver, "ensure_awake"):
            try:
                self.driver.ensure_awake(timeout=5.0)
            except Exception:
                pass
        else:
            u2_dev = getattr(self.driver, "_d", None)
            if u2_dev is not None:
                try:
                    u2_dev.screen_on()
                    u2_dev.unlock()
                except Exception:
                    pass

        self.driver.force_stop(pkg)
        time.sleep(0.4)
        self.driver.launch(pkg)

        picker_option_id = str(
            self.selectors.get("picker_option_id")
            or ("com.getir:id/getir_more" if self.service == "getirbuyuk" else "com.getir:id/getir")
        )
        picker_triggers = list(self.selectors.get("landing_picker_trigger_descs", ["getirmarket", "getir"]))

        boot_root = wait_for(
            self.driver,
            lambda r: self._is_market_main(r)
            or _has_any_id(r, [*popup_ids, "com.getir:id/landing_root", "com.getir:id/logoBrands", picker_option_id])
            or _has_any_desc(r, [*landing_descs, *picker_triggers]),
            timeout=30.0,
            interval=self._poll_interval,
        )
        if boot_root is None:
            raise AdbError(f"{self.service_label} did not reach a known screen after launch")

        saw_landing = False
        tapped_service = False
        tapped_picker_trigger = False
        for _ in range(6):
            _dismiss_getir_popups(self.driver, self.selectors, max_rounds=4, interval=self._popup_interval)
            cur = self.driver.dump()
            unavail = _detect_unavailable_reason(cur, self.selectors)
            if unavail:
                self.unavailable_reason = unavail
                raise GetirServiceUnavailableError(self.service, unavail)
            if self._is_market_main(cur):
                break

            # 1. ONLY if the Getir / GetirBüyük bottom sheet picker is open, tap the exact option
            sheet_id = self.selectors.get("picker_sheet_id", "com.getir:id/design_bottom_sheet")
            sheet_open = _find_exact_id(cur, sheet_id) is not None
            if sheet_open:
                opt_node = _find_exact_id(cur, picker_option_id)
                if opt_node is not None and center(opt_node) is not None:
                    if opt_node.attrib.get("enabled", "true") == "false":
                        reason = f"{self.service_label} seçeneği devre dışı"
                        self.unavailable_reason = reason
                        raise GetirServiceUnavailableError(self.service, reason)
                    self.driver.tap(*center(opt_node))  # type: ignore[misc]
                    tapped_service = True
                    time.sleep(2.2)
                    continue
                reason = f"{self.service_label} bu adreste seçilebilir değil"
                self.unavailable_reason = reason
                raise GetirServiceUnavailableError(self.service, reason)

            if _has_any_id(cur, ["com.getir:id/landing_root", "com.getir:id/logoBrands"]) or _find_service_card(cur, picker_triggers) is not None:
                saw_landing = True

            # 2. Direct service card on LandingActivity (e.g. legacy layouts without bottom sheet)
            card = _find_service_card(cur, landing_descs)
            if card is not None and center(card) is not None:
                if card.attrib.get("enabled", "true") == "false":
                    reason = f"{self.service_label} kartı devre dışı"
                    self.unavailable_reason = reason
                    raise GetirServiceUnavailableError(self.service, reason)
                self.driver.tap(*center(card))  # type: ignore[misc]
                tapped_picker_trigger = True
                time.sleep(1.5)
                continue

            # 3. For GetirBüyük, tap 'getirmarket' on LandingActivity to open the getir / getirbüyük picker sheet
            if self.service == "getirbuyuk" and not tapped_picker_trigger:
                trig = _find_service_card(cur, picker_triggers)
                if trig is not None and center(trig) is not None:
                    self.driver.tap(*center(trig))  # type: ignore[misc]
                    tapped_picker_trigger = True
                    time.sleep(1.5)
                    continue

            if saw_landing and not tapped_service and tapped_picker_trigger:
                time.sleep(0.8)
                cur2 = self.driver.dump()
                if (
                    _find_exact_id(cur2, sheet_id) is not None
                    and _find_exact_id(cur2, picker_option_id) is None
                    and _find_service_card(cur2, landing_descs) is None
                ):
                    reason = f"{self.service_label} seçeneği bottom sheet içinde bulunamadı"
                    self.unavailable_reason = reason
                    raise GetirServiceUnavailableError(self.service, reason)
                continue
            time.sleep(0.8)

        main_root = wait_for(
            self.driver,
            lambda r: find_first(r, resource_id=nav_search_id) is not None or bool(_detect_unavailable_reason(r, self.selectors)),
            timeout=12.0,
            interval=self._poll_interval,
        )
        if main_root is not None:
            unavail = _detect_unavailable_reason(main_root, self.selectors)
            if unavail:
                self.unavailable_reason = unavail
                raise GetirServiceUnavailableError(self.service, unavail)
        if main_root is None or find_first(main_root, resource_id=nav_search_id) is None:
            raise AdbError(f"{self.service_label} main navigation bar not found")

        _dismiss_getir_popups(self.driver, self.selectors, max_rounds=3, interval=self._popup_interval)
        addr_id = self.selectors.get("address_text_id", "com.getir:id/layoutaddress_destinationAddressTextView")
        pager_id = self.selectors.get("banner_pager_id", "com.getir:id/home_GAViewPager")
        wait_for(
            self.driver,
            lambda r: find_first(r, resource_id=addr_id) is not None or find_first(r, resource_id=pager_id) is not None,
            timeout=5.0,
            interval=self._poll_interval,
        )
        cur = self.driver.dump()
        info = parse_delivery_info(cur, self.selectors)
        self.address = info.get("address", "")
        self.delivery_eta = info.get("delivery_eta", "")
        self._is_open = True

    def close(self) -> None:
        if not self._is_open:
            return
        try:
            self.driver.force_stop(self.selectors.get("package", "com.getir"))
        except Exception:
            pass
        self._is_open = False
        self._last_header = None
        self._last_first_name = None
        self._last_query = None

    def _capture_png_bytes(self) -> bytes:
        tmp = PROJECT_ROOT / "output" / "_tmp_frame.png"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        self.driver.screenshot(tmp)
        return tmp.read_bytes()

    def _go_tab(self, nav_id: str) -> ET.Element:
        self.ensure_open()
        _dismiss_getir_popups(self.driver, self.selectors, max_rounds=2, interval=self._popup_interval)
        cur = self.driver.dump()
        if _is_keyboard_visible(cur):
            self.driver.keyevent(4)
            time.sleep(0.5)
            cur = self.driver.dump()
        tab = find_first(cur, resource_id=nav_id)
        if tab is None or center(tab) is None:
            self.driver.keyevent(4)
            time.sleep(0.6)
            cur = self.driver.dump()
            tab = find_first(cur, resource_id=nav_id)
        if tab is not None and center(tab) is not None:
            self.driver.tap(*center(tab))  # type: ignore[misc]
            time.sleep(0.8)
            _dismiss_getir_popups(self.driver, self.selectors, max_rounds=3, interval=self._popup_interval)
            return self.driver.dump()
        raise AdbError(f"Navigation tab {nav_id!r} not found")

    def _refresh_delivery_info(self, root: ET.Element) -> None:
        info = parse_delivery_info(root, self.selectors)
        if info.get("address"):
            self.address = info["address"]
        if info.get("delivery_eta"):
            self.delivery_eta = info["delivery_eta"]

    def _open_search(self) -> tuple[ET.Element, ET.Element]:
        edit_id = self.selectors.get("search_edit_id", "com.getir:id/search_searchEditText")
        nav_search_id = self.selectors.get("nav_search_id", "com.getir:id/ga_navbutton_second")

        cur = self.driver.dump()
        ed = find_first(cur, resource_id=edit_id)
        if ed is not None and center(ed) is not None:
            return cur, ed

        cur = self._go_tab(nav_search_id)
        ed_root = wait_for(
            self.driver,
            lambda r: find_first(r, resource_id=edit_id) is not None,
            timeout=6.0,
            interval=self._poll_interval,
        )
        if ed_root is None:
            self.ensure_open(force=True)
            cur = self._go_tab(nav_search_id)
            ed_root = wait_for(
                self.driver,
                lambda r: find_first(r, resource_id=edit_id) is not None,
                timeout=6.0,
                interval=self._poll_interval,
            )
        if ed_root is None:
            raise AdbError("Getir search EditText did not appear")
        ed = find_first(ed_root, resource_id=edit_id)
        if ed is None or center(ed) is None:
            raise AdbError("Getir search EditText has no tappable bounds")
        return ed_root, ed

    def _type_and_submit_search(self, query: str) -> ET.Element | None:
        edit_id = self.selectors.get("search_edit_id", "com.getir:id/search_searchEditText")
        placeholders = {t.casefold() for t in self.selectors.get("search_placeholder_texts", ["Ürün Ara"])}
        clear_id = self.selectors.get("search_clear_id", "com.getir:id/search_clearSearchTextImageView")
        pred_id = self.selectors.get("search_prediction_id", "com.getir:id/market_prediction_tv")
        ime_id = self.selectors.get("ime_action_id", "com.google.android.inputmethod.latin:id/key_pos_ime_action")

        ed_root, ed = self._open_search()
        cur_txt = (ed.attrib.get("text") or "").strip()
        # CRITICAL: never tap clear_id when empty/placeholder because it is the microphone button!
        clear_pt: tuple[int, int] | None = None
        if cur_txt and cur_txt.casefold() not in placeholders:
            clr = find_first(ed_root, resource_id=clear_id)
            if clr is not None:
                clear_pt = center(clr)

        edit_bounds = parse_bounds(ed.attrib.get("bounds", ""))
        self.driver.clear_and_type(query, edit_bounds=edit_bounds, clear_pt=clear_pt)
        time.sleep(self._type_settle)

        # Submit via keyboard IME action if visible, else Enter, then click first prediction if still showing
        post_type = self.driver.dump()
        ime_node = find_first(post_type, resource_id=ime_id)
        if ime_node is not None and center(ime_node) is not None:
            self.driver.tap(*center(ime_node))  # type: ignore[misc]
        else:
            self.driver.press_enter()
        time.sleep(0.35)

        after_ime = self.driver.dump()
        if self._results_ready(after_ime, query):
            return after_ime
        pred = find_first(after_ime, resource_id=pred_id)
        if pred is not None and center(pred) is not None:
            self.driver.tap(*center(pred))  # type: ignore[misc]
        return None

    def _results_ready(self, root: ET.Element, query: str) -> bool:
        hdr, hdr_q, _ = parse_results_header(root, self.selectors)
        q_fold = fold_ascii_for_input(query).replace("%s", " ").strip().casefold()
        if hdr:
            if hdr != self._last_header:
                return True
            if hdr_q and q_fold and hdr_q.strip().casefold() == q_fold:
                return True
        if self._last_header is None:
            prods = parse_products(root, self.selectors)
            if prods and prods[0]["name"] != self._last_first_name:
                return True
        return False

    def _run_search_once(
        self,
        query: str,
        max_items: int,
        max_scrolls: int,
        shots_dir: Path | None,
        take_screenshots: bool,
    ) -> dict[str, Any]:
        self.ensure_open()
        width, height = self.driver.wm_size()
        run_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        slug = slugify(query)
        if take_screenshots:
            if shots_dir is None:
                shots_dir = PROJECT_ROOT / "output" / "shots"
            shots_dir.mkdir(parents=True, exist_ok=True)

        ready_root = self._type_and_submit_search(query)

        if ready_root is not None:
            results_root: ET.Element | None = ready_root
        else:
            results_root = wait_for(
                self.driver,
                lambda r: self._results_ready(r, query),
                timeout=self._results_timeout,
                interval=self._poll_interval,
            )
        if results_root is None:
            # Getir shows blank list with no header when a query has 0 matches
            self._last_header = None
            self._last_first_name = None
            self._last_query = query
            return {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "service": self.service,
                "query": query,
                "banner": None,
                "address": self.address,
                "delivery_eta": self.delivery_eta,
                "items": [],
                "screenshots": [],
            }

        screenshots: list[str] = []
        collected: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        banner: str | None = None
        expected_total: int | None = None
        stagnant_scrolls = 0
        current_root = results_root

        for scroll_idx in range(max_scrolls + 1):
            if scroll_idx > 0:
                current_root = self.driver.dump()

            if banner is None:
                banner, _, expected_total = parse_results_header(current_root, self.selectors)

            if take_screenshots and shots_dir is not None:
                shot_file = shots_dir / f"{run_ts}_{slug}_p{scroll_idx:02d}.png"
                self.driver.screenshot(shot_file)
                screenshots.append(str(shot_file))

            frame_products = parse_products(current_root, self.selectors)
            added = 0
            for item in frame_products:
                key = f"{normalize_name(item['name'])}__{item['price']}"
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                collected.append(item)
                added += 1
                if len(collected) >= max_items:
                    break

            if expected_total is not None and (expected_total == 0 or len(collected) >= expected_total):
                break
            if len(collected) >= max_items or scroll_idx >= max_scrolls:
                break

            if added == 0:
                stagnant_scrolls += 1
                if stagnant_scrolls >= 2:
                    break
            else:
                stagnant_scrolls = 0

            x_mid = width // 2
            self.driver.swipe(x_mid, int(height * 0.78), x_mid, int(height * 0.25), ms=self._swipe_ms)
            time.sleep(self._swipe_settle)

        self._last_header = banner
        self._last_first_name = collected[0]["name"] if collected else None
        self._last_query = query

        return {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "service": self.service,
            "query": query,
            "banner": banner,
            "address": self.address,
            "delivery_eta": self.delivery_eta,
            "items": collected,
            "screenshots": screenshots,
        }

    def search(
        self,
        query: str,
        max_items: int = 12,
        max_scrolls: int = 1,
        shots_dir: Path | None = None,
        take_screenshots: bool = False,
    ) -> dict[str, Any]:
        """Search `query` inside the open Getir session, retrying once on cold relaunch if needed."""
        try:
            return self._run_search_once(query, max_items, max_scrolls, shots_dir, take_screenshots)
        except GetirServiceUnavailableError:
            raise
        except AdbError:
            self.ensure_open(force=True)
            return self._run_search_once(query, max_items, max_scrolls, shots_dir, take_screenshots)

    def scan_campaigns(
        self,
        max_banners: int = 12,
        include_banner_taps: bool = True,
        include_campaign_products: bool = True,
        banners_dir: Path | None = None,
        include_png_b64: bool = False,
    ) -> dict[str, Any]:
        """Scan Home banners, dynamic cards, and Kampanyalar tab (coupons + snack discounts)."""
        self.ensure_open()
        nav_home_id = self.selectors.get("nav_home_id", "com.getir:id/ga_navbutton_first")
        nav_campaigns_id = self.selectors.get("nav_campaigns_id", "com.getir:id/ga_navbutton_last")
        pager_id = self.selectors.get("banner_pager_id", "com.getir:id/home_GAViewPager")
        compose_banner_id = self.selectors.get("compose_banner_id", "dashboard_banner_view")
        banner_img_id = self.selectors.get("banner_image_id", "com.getir:id/roundedBanner_imageView")
        toolbar_id = self.selectors.get("toolbar_title_id", "com.getir:id/ga_toolbar_titleTextView")

        home_root = self._go_tab(nav_home_id)
        addr_id = self.selectors.get("address_text_id", "com.getir:id/layoutaddress_destinationAddressTextView")
        wait_for(
            self.driver,
            lambda r: (
                (find_first(r, resource_id=pager_id) is not None and find_first(r, resource_id=addr_id) is not None)
                or find_first(r, resource_id=compose_banner_id) is not None
            ),
            timeout=6.0,
            interval=self._poll_interval,
        )
        home_root = self.driver.dump()
        self._refresh_delivery_info(home_root)
        if not self.address:
            time.sleep(1.0)
            home_root = self.driver.dump()
            self._refresh_delivery_info(home_root)

        campaigns: list[dict[str, Any]] = []
        seen_titles: set[str] = set()

        for dc in parse_dynamic_cards(home_root, self.selectors):
            t_key = normalize_name(dc["title"])
            if t_key and t_key not in seen_titles:
                seen_titles.add(t_key)
                campaigns.append(dc)

        # 1. Horizontal swipe through top banner carousel
        banners: list[dict[str, Any]] = []
        seen_hashes: set[str] = set()
        width, height = self.driver.wm_size()

        pager_node = find_first(home_root, resource_id=pager_id) or find_first(home_root, resource_id=compose_banner_id)
        pager_bounds = parse_bounds(pager_node.attrib.get("bounds", "")) if pager_node is not None else None
        if pager_bounds is None:
            pager_bounds = (0, int(height * 0.15), width, int(height * 0.40))

        # Find center banner image bounds for tight crop
        crop_box = (int(width * 0.05), pager_bounds[1] + 20, int(width * 0.95), pager_bounds[3] - 20)
        for n in home_root.iter("node"):
            if n.attrib.get("resource-id") == banner_img_id:
                b = parse_bounds(n.attrib.get("bounds", ""))
                if b and (b[2] - b[0]) > int(width * 0.5):
                    crop_box = b
                    break

        if banners_dir is not None:
            banners_dir.mkdir(parents=True, exist_ok=True)

        swipe_y = (crop_box[1] + crop_box[3]) // 2
        dup_streak = 0
        for idx in range(max_banners):
            cropped_bytes = b""
            img_hash = ""
            if hasattr(self.driver, "capture_raw_rgba"):
                try:
                    raw_frame = self.driver.capture_raw_rgba()
                    if raw_frame is not None:
                        rw, rh, rbpp, rpx = raw_frame
                        cropped_bytes, img_hash = _crop_raw_rgba_to_png(rw, rh, rbpp, rpx, crop_box)
                except Exception:
                    img_hash = ""
            if not img_hash:
                png_bytes = self._capture_png_bytes()
                cropped_bytes, img_hash = _crop_banner_bytes(png_bytes, crop_box)
            if img_hash in seen_hashes:
                dup_streak += 1
                if dup_streak >= 2 or idx >= 2:
                    break
            else:
                dup_streak = 0
                seen_hashes.add(img_hash)

                shot_path = ""
                if banners_dir is not None:
                    p = banners_dir / f"banner_{idx:02d}_{img_hash}.png"
                    p.write_bytes(cropped_bytes)
                    shot_path = str(p)

                dest_title = ""
                dest_texts: list[str] = []
                if include_banner_taps:
                    cx = (crop_box[0] + crop_box[2]) // 2
                    self.driver.tap(cx, swipe_y)
                    time.sleep(1.6)
                    _dismiss_getir_popups(self.driver, self.selectors, max_rounds=2, interval=self._popup_interval)
                    opened_root = self.driver.dump()
                    t_node = find_first(opened_root, resource_id=toolbar_id)
                    if t_node is not None:
                        dest_title = (t_node.attrib.get("text") or "").strip()
                    # Check if we actually left the home banner screen
                    if dest_title or (
                        find_first(opened_root, resource_id=pager_id) is None
                        and find_first(opened_root, resource_id=compose_banner_id) is None
                    ):
                        for n in opened_root.iter("node"):
                            if n.attrib.get("package") != self.selectors.get("package", "com.getir"):
                                continue
                            rid = n.attrib.get("resource-id", "")
                            if rid in (toolbar_id,):
                                continue
                            txt = (n.attrib.get("text") or "").strip()
                            if txt and len(txt) > 3 and txt not in dest_texts:
                                dest_texts.append(txt)
                            if len(dest_texts) >= 6:
                                break
                        # Navigate back to Home
                        self.driver.keyevent(4)
                        time.sleep(1.0)
                        after_back = self.driver.dump()
                        if (
                            find_first(after_back, resource_id=pager_id) is None
                            and find_first(after_back, resource_id=compose_banner_id) is None
                        ):
                            self._go_tab(nav_home_id)

                banner_entry: dict[str, Any] = {
                    "index": idx,
                    "hash": img_hash,
                    "title": dest_title or "Görsel banner (metin yok)",
                    "texts": dest_texts,
                    "screenshot": shot_path,
                }
                if include_png_b64:
                    banner_entry["png_b64"] = base64.b64encode(cropped_bytes).decode("ascii")
                banners.append(banner_entry)
                if dest_title and normalize_name(dest_title) not in seen_titles:
                    seen_titles.add(normalize_name(dest_title))
                    campaigns.append(
                        parse_campaign_text(
                            dest_title,
                            subtitle=" | ".join(dest_texts[:3]),
                            source="banner",
                        )
                    )

            self.driver.swipe(int(width * 0.85), swipe_y, int(width * 0.14), swipe_y, ms=self._swipe_ms)
            time.sleep(0.35)

        # 2. Kampanyalar tab: coupons + İndirimler -> Atıştırmalık
        self._go_tab(nav_campaigns_id)
        time.sleep(1.0)
        _dismiss_getir_popups(self.driver, self.selectors, max_rounds=3, interval=self._popup_interval)

        # Scroll down to Kuponlar and expand 'Daha Fazla Göster'
        self.driver.swipe(width // 2, int(height * 0.75), width // 2, int(height * 0.30), ms=self._swipe_ms)
        time.sleep(0.7)
        c_root = self.driver.dump()
        more_btn = find_first(c_root, text="Daha Fazla Göster")
        if more_btn is not None and center(more_btn) is not None:
            self.driver.tap(*center(more_btn))  # type: ignore[misc]
            time.sleep(0.8)
            c_root = self.driver.dump()

        for c in parse_coupons(c_root):
            t_key = normalize_name(c["title"])
            if t_key and t_key not in seen_titles:
                seen_titles.add(t_key)
                campaigns.append(c)

        # Scroll once more to collect remaining coupons & reveal İndirimler section
        self.driver.swipe(width // 2, int(height * 0.78), width // 2, int(height * 0.24), ms=self._swipe_ms)
        time.sleep(0.7)
        c_root2 = self.driver.dump()
        for c in parse_coupons(c_root2):
            t_key = normalize_name(c["title"])
            if t_key and t_key not in seen_titles:
                seen_titles.add(t_key)
                campaigns.append(c)

        campaign_items: list[dict[str, Any]] = []
        if include_campaign_products:
            snack_chip = find_first(c_root2, text="Atıştırmalık")
            if snack_chip is not None and center(snack_chip) is not None:
                self.driver.tap(*center(snack_chip))  # type: ignore[misc]
                time.sleep(1.0)
                c_root2 = self.driver.dump()
            seen_items: set[str] = set()
            for frame_root in (c_root2,):
                for item in parse_products(frame_root, self.selectors):
                    k = f"{normalize_name(item['name'])}__{item['price']}"
                    if k not in seen_items:
                        seen_items.add(k)
                        campaign_items.append(item)
            self.driver.swipe(width // 2, int(height * 0.72), width // 2, int(height * 0.35), ms=self._swipe_ms)
            time.sleep(0.6)
            for item in parse_products(self.driver.dump(), self.selectors):
                k = f"{normalize_name(item['name'])}__{item['price']}"
                if k not in seen_items:
                    seen_items.add(k)
                    campaign_items.append(item)

        for c in campaigns:
            c.setdefault("service", self.service)

        return {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "service": self.service,
            "address": self.address,
            "delivery_eta": self.delivery_eta,
            "campaigns": campaigns,
            "banners": banners,
            "campaign_items": campaign_items,
        }


def search(
    driver: Any,
    query: str,
    selectors: dict[str, Any],
    max_items: int = 12,
    max_scrolls: int = 1,
    shots_dir: Path | None = None,
    take_screenshots: bool = False,
    service: str = "getir",
) -> dict[str, Any]:
    with GetirSession(driver, selectors, close_on_exit=True, service=service) as session:
        return session.search(
            query=query,
            max_items=max_items,
            max_scrolls=max_scrolls,
            shots_dir=shots_dir,
            take_screenshots=take_screenshots,
        )
