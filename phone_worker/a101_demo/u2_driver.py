"""Persistent on-device UiAutomator2 driver with automatic ADB fallback."""

from __future__ import annotations

import os
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from . import DEFAULT_ADB_PATH
from .adb import Adb, AdbError


def connect_u2(serial: str | None = None, adb_path: str | Path = DEFAULT_ADB_PATH) -> Any:
    """Lazily import `uiautomator2` and connect to the target Android device."""
    os.environ.setdefault("ADBUTILS_ADB_PATH", str(adb_path))
    import uiautomator2 as u2  # type: ignore[import-not-found]

    return u2.connect(serial) if serial else u2.connect()


class U2Driver:
    """Fast persistent UiAutomator2 driver sharing the `Adb` interface."""

    def __init__(
        self,
        device: Any,
        adb: Adb,
        use_adb_input: bool = False,
    ) -> None:
        self._d = device
        self._adb = adb
        self.use_adb_input = use_adb_input
        self.driver_name = "u2+adb-input" if use_adb_input else "u2"
        self._wm_size: tuple[int, int] | None = None

    def _fallback_input(self, exc: Exception) -> None:
        if "SecurityException" in repr(exc) or "INJECT_EVENTS" in repr(exc):
            self.use_adb_input = True
            self.driver_name = "u2+adb-input"
            return
        raise exc

    def dump_xml_bytes(self, retries: int = 3, delay: float = 0.25) -> bytes:
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                xml_str = self._d.dump_hierarchy(compressed=False)
                if xml_str and "<hierarchy" in xml_str:
                    return xml_str.encode("utf-8")
            except Exception as exc:
                last_err = exc
            if attempt < retries - 1:
                time.sleep(delay)
        raise AdbError(f"u2 dump_hierarchy failed after {retries} attempts: {last_err}")

    def dump(self, retries: int = 3, delay: float = 0.25) -> ET.Element:
        xml_bytes = self.dump_xml_bytes(retries=retries, delay=delay)
        return ET.fromstring(xml_bytes.decode("utf-8", errors="replace"))

    def tap(self, x: int, y: int) -> None:
        if self.use_adb_input:
            self._adb.tap(x, y)
            return
        try:
            self._d.click(int(x), int(y))
        except Exception as exc:
            self._fallback_input(exc)
            self._adb.tap(x, y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        if self.use_adb_input:
            self._adb.swipe(x1, y1, x2, y2, ms=ms)
            return
        try:
            self._d.swipe(int(x1), int(y1), int(x2), int(y2), duration=max(0.1, ms / 1000.0))
        except Exception as exc:
            self._fallback_input(exc)
            self._adb.swipe(x1, y1, x2, y2, ms=ms)

    def keyevent(self, code: int | str) -> None:
        self._adb.keyevent(code)

    def press_enter(self) -> None:
        if self.use_adb_input:
            self._adb.press_enter()
            return
        try:
            self._d.press("enter")
        except Exception as exc:
            self._fallback_input(exc)
            self._adb.press_enter()

    def clear_and_type(
        self,
        text: str,
        edit_bounds: tuple[int, int, int, int] | None = None,
        clear_pt: tuple[int, int] | None = None,
    ) -> None:
        if not self.use_adb_input:
            try:
                ed = self._d(className="android.widget.EditText")
                if ed.exists:
                    ed.set_text(text)
                    return
            except Exception as exc:
                self._fallback_input(exc)
        self._adb.clear_and_type(text, edit_bounds=edit_bounds, clear_pt=clear_pt)

    def screenshot(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            img = self._d.screenshot()
            img.save(str(target))
            return target
        except Exception:
            return self._adb.screenshot(target)

    def launch(self, pkg: str) -> None:
        self._adb.launch(pkg)

    def force_stop(self, pkg: str) -> None:
        self._adb.force_stop(pkg)

    def wm_size(self) -> tuple[int, int]:
        if self._wm_size is not None:
            return self._wm_size
        try:
            w, h = self._d.window_size()
            if w > 0 and h > 0:
                self._wm_size = (int(w), int(h))
                return self._wm_size
        except Exception:
            pass
        self._wm_size = self._adb.wm_size()
        return self._wm_size

    def is_screen_on(self) -> bool:
        """Return True when the display is on and the device is awake."""
        try:
            info = self._d.info
            if isinstance(info, dict) and "screenOn" in info:
                return bool(info["screenOn"])
        except Exception:
            pass
        return self._adb.is_screen_on()

    def ensure_awake(self, timeout: float = 5.0) -> bool:
        """Wake the screen via uiautomator2 and dismiss any non-secure lock screen safely."""
        if not self.is_screen_on():
            try:
                self._d.screen_on()
                time.sleep(0.5)
            except Exception:
                pass
        return self._adb.ensure_awake(timeout=timeout)

    def start_screenrecord(
        self,
        remote_path: str = "/sdcard/a101_demo.mp4",
        time_limit: int = 170,
    ) -> subprocess.Popen[bytes]:
        return self._adb.start_screenrecord(remote_path=remote_path, time_limit=time_limit)

    def stop_screenrecord(
        self,
        proc: subprocess.Popen[bytes] | None,
        local_path: str | Path,
        remote_path: str = "/sdcard/a101_demo.mp4",
    ) -> Path | None:
        return self._adb.stop_screenrecord(proc, local_path=local_path, remote_path=remote_path)


def create_driver(
    backend: str = "auto",
    adb_path: str | Path = DEFAULT_ADB_PATH,
    serial: str | None = None,
) -> Adb | U2Driver:
    """Create a UI driver (`auto`, `u2`, or `adb`), falling back to `Adb` in `auto` mode."""
    adb = Adb(adb_path=adb_path, serial=serial)
    mode = (backend or "auto").strip().lower()
    if mode == "adb":
        return adb
    try:
        dev = connect_u2(serial=serial, adb_path=adb_path)
        _ = dev.info
        return U2Driver(device=dev, adb=adb)
    except Exception as exc:
        if mode == "u2":
            raise
        print(f"[a101_demo] uiautomator2 kullanılamadı ({exc}), adb moduna geçiliyor.", flush=True)
        return adb
