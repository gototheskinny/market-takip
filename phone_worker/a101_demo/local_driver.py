"""On-device root/Termux UI driver speaking directly to local uiautomator2 JSON-RPC."""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .adb import AdbError, fold_ascii_for_input


_DEFAULT_BACKLIGHT_CANDIDATES = (
    "/sys/class/backlight/panel0-backlight/brightness",
    "/sys/class/leds/lcd-backlight/brightness",
)


def _detect_backlight_path() -> str:
    for cand in _DEFAULT_BACKLIGHT_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return _DEFAULT_BACKLIGHT_CANDIDATES[0]


class LocalU2Driver:
    """On-device driver running inside Termux/Magisk without a host PC or ADB binary."""

    driver_name = "local-u2"

    def __init__(
        self,
        port: int = 9008,
        apk_path: str = "/data/local/tmp/a101-worker/u2.apk",
        dim_backlight: bool = True,
        backlight_path: str | None = None,
    ) -> None:
        self.port = int(port)
        self.apk_path = apk_path
        self.dim_backlight = dim_backlight
        self.backlight_path = backlight_path or _detect_backlight_path()
        self._base_url = f"http://127.0.0.1:{self.port}"
        self._wm_size: tuple[int, int] | None = None
        self._u2_proc: subprocess.Popen[bytes] | None = None

        self._guard_stop: threading.Event | None = None
        self._guard_thread: threading.Thread | None = None
        self._was_awake: bool = True
        self._in_dark_session: bool = False
        self._orig_mode: str = "1"
        self._orig_brightness: str = "471"
        self._orig_backlight: str = "471"
        self._orig_screen_timeout: str | None = None

    def _clean_android_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("LD_LIBRARY_PATH", None)
        return env

    def _sh(self, cmd: str, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/system/bin/sh", "-c", cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self._clean_android_env(),
        )

    def is_u2_alive(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self._base_url}/ping", timeout=1.5) as resp:
                return resp.read().strip() == b"pong"
        except Exception:
            return False

    def ensure_u2_server(self) -> None:
        if self.is_u2_alive():
            return
        self._sh("pkill -f com.github.uiautomator2.Console >/dev/null 2>&1 || true", timeout=5.0)
        time.sleep(0.2)
        cmd = f"CLASSPATH='{self.apk_path}' app_process / com.github.uiautomator2.Console -p {self.port} >/data/local/tmp/a101-worker/u2.log 2>&1"
        self._u2_proc = subprocess.Popen(
            ["/system/bin/sh", "-c", cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=self._clean_android_env(),
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.is_u2_alive():
                return
            time.sleep(0.2)
        raise AdbError("Local u2 server failed to respond to /ping within 10s")

    def _rpc_once(self, method: str, params: Any, timeout: float) -> Any:
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode("utf-8")
        req = urllib.request.Request(
            f"{self._base_url}/jsonrpc/0",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and "error" in data:
            err = data["error"]
            msg = f"{err.get('code')} {err.get('message', '')}"
            raise AdbError(msg)
        if not isinstance(data, dict) or "result" not in data:
            raise AdbError(f"Malformed u2 RPC response: {data!r}")
        return data["result"]

    def _rpc(self, method: str, params: Any = None, timeout: float = 10.0) -> Any:
        self.ensure_u2_server()
        try:
            return self._rpc_once(method, params, timeout=timeout)
        except (urllib.error.URLError, TimeoutError, OSError, AdbError) as exc:
            msg = str(exc)
            transient = (
                isinstance(exc, (urllib.error.URLError, TimeoutError, OSError))
                or "UiAutomation not connected" in msg
                or "DeadObjectException" in msg
                or "DeadSystemRuntimeException" in msg
            )
            if not transient:
                raise
            self._sh("pkill -f com.github.uiautomator2.Console >/dev/null 2>&1 || true", timeout=5.0)
            self.ensure_u2_server()
            return self._rpc_once(method, params, timeout=timeout)

    def dump_xml_bytes(self, retries: int = 3, delay: float = 0.25) -> bytes:
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                xml_str = self._rpc("dumpWindowHierarchy", [False, 50], timeout=10.0)
                if isinstance(xml_str, str) and "<hierarchy" in xml_str and '<hierarchy rotation="0" />' not in xml_str:
                    return xml_str.encode("utf-8")
            except Exception as exc:
                last_err = exc
            if attempt < retries - 1:
                time.sleep(delay)
        raise AdbError(f"local-u2 dumpWindowHierarchy failed after {retries} attempts: {last_err}")

    def dump(self, retries: int = 3, delay: float = 0.25) -> ET.Element:
        xml_bytes = self.dump_xml_bytes(retries=retries, delay=delay)
        return ET.fromstring(xml_bytes.decode("utf-8", errors="replace"))

    def tap(self, x: int, y: int) -> None:
        try:
            self._rpc("click", [int(x), int(y)])
        except Exception:
            self._sh(f"input tap {int(x)} {int(y)}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        steps = max(2, int(ms / 5))
        try:
            self._rpc("swipe", [int(x1), int(y1), int(x2), int(y2), steps])
        except Exception:
            self._sh(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")

    def keyevent(self, code: int | str) -> None:
        self._sh(f"input keyevent {code}")

    def press_enter(self) -> None:
        try:
            self._rpc("pressKey", ["enter"])
        except Exception:
            self.keyevent(66)

    def clear_and_type(
        self,
        text: str,
        edit_bounds: tuple[int, int, int, int] | None = None,
        clear_pt: tuple[int, int] | None = None,
    ) -> None:
        selector = {
            "mask": 16,
            "childOrSibling": [],
            "childOrSiblingSelector": [],
            "className": "android.widget.EditText",
        }
        try:
            ok = self._rpc("setText", [selector, text], timeout=8.0)
            if ok is not False:
                return
        except Exception:
            pass
        if clear_pt is not None:
            self.tap(*clear_pt)
            time.sleep(0.15)
        elif edit_bounds is not None:
            x1, y1, x2, y2 = edit_bounds
            self.tap((x1 + x2) // 2, (y1 + y2) // 2)
            time.sleep(0.15)
            self._sh("input keycombination 113 29 && input keyevent 67")
        encoded = fold_ascii_for_input(text)
        if encoded:
            self._sh(f"input text {encoded}")

    def launch(self, pkg: str) -> None:
        self._sh(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1")

    def force_stop(self, pkg: str) -> None:
        self._sh(f"am force-stop {pkg}")

    def wm_size(self) -> tuple[int, int]:
        if self._wm_size is not None:
            return self._wm_size
        out = self._sh("wm size").stdout
        m = re.search(r"(\d+)\s*x\s*(\d+)", out)
        if m:
            self._wm_size = (int(m.group(1)), int(m.group(2)))
        else:
            self._wm_size = (1080, 2340)
        return self._wm_size

    def capture_raw_rgba(self) -> tuple[int, int, int, bytes] | None:
        """Capture uncompressed framebuffer via `screencap` (no `-p`) for fast zero-decode cropping."""
        try:
            proc = subprocess.run(
                ["/system/bin/sh", "-c", "screencap"],
                capture_output=True,
                timeout=10.0,
                env=self._clean_android_env(),
            )
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        raw = proc.stdout or b""
        if len(raw) < 12:
            return None
        w, h, fmt = struct.unpack("<III", raw[:12])
        if fmt in (1, 2):
            bpp = 4
        elif fmt == 3:
            bpp = 3
        else:
            return None
        expected = w * h * bpp
        hdr_len = len(raw) - expected
        if w > 0 and h > 0 and hdr_len in (12, 16):
            return (w, h, bpp, raw[hdr_len:])
        return None

    def screenshot(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["/system/bin/sh", "-c", "screencap -p"],
            capture_output=True,
            timeout=15.0,
            env=self._clean_android_env(),
        )
        if not proc.stdout.startswith(b"\x89PNG"):
            raise AdbError("screencap -p did not return PNG")
        target.write_bytes(proc.stdout)
        return target

    def is_screen_on(self) -> bool:
        out = self._sh("dumpsys power").stdout
        return ("Display Power: state=ON" in out) and ("mWakefulness=Awake" in out)

    def _is_keyguard_showing(self) -> bool:
        out = self._sh("dumpsys window").stdout
        return "isKeyguardShowing=true" in out

    def _is_non_secure_lock(self) -> bool:
        trust = self._sh("dumpsys trust").stdout
        return ("deviceLocked=0" in trust) and ("strongAuthRequired=0x0" in trust)

    def _write_backlight_zero(self) -> None:
        try:
            with open(self.backlight_path, "w", encoding="ascii") as f:
                f.write("0")
        except OSError:
            pass

    def _start_backlight_guard(self) -> None:
        self._stop_backlight_guard()
        if not os.path.exists(self.backlight_path):
            return
        self._write_backlight_zero()
        stop_ev = threading.Event()
        self._guard_stop = stop_ev

        def _loop() -> None:
            while not stop_ev.is_set():
                self._write_backlight_zero()
                stop_ev.wait(0.10)

        t = threading.Thread(target=_loop, name="backlight-guard", daemon=True)
        self._guard_thread = t
        t.start()

    def _stop_backlight_guard(self) -> None:
        if self._guard_stop is not None:
            self._guard_stop.set()
        if self._guard_thread is not None:
            self._guard_thread.join(timeout=1.5)
        self._guard_stop = None
        self._guard_thread = None

    def _wake_and_unlock(self, timeout: float = 5.0) -> None:
        if not self.is_screen_on():
            self._sh("input keyevent 224")
            deadline = time.monotonic() + min(3.0, timeout)
            while time.monotonic() < deadline and not self.is_screen_on():
                time.sleep(0.15)
            if not self.is_screen_on():
                self._sh("input keyevent 26")
                deadline2 = time.monotonic() + max(1.0, timeout - 3.0)
                while time.monotonic() < deadline2 and not self.is_screen_on():
                    time.sleep(0.15)

        if self._is_keyguard_showing():
            if not self._is_non_secure_lock():
                raise AdbError("Device has a secure lock screen; refusing to bypass")
            disabled = self._sh("cmd lock_settings get-disabled").stdout.strip().lower()
            if disabled != "true":
                self._sh("cmd lock_settings set-disabled true")
            self._sh("wm dismiss-keyguard")
            time.sleep(0.35)
            if self._is_keyguard_showing():
                w, h = self.wm_size()
                self._sh(f"input swipe {w // 2} {int(h * 0.82)} {w // 2} {int(h * 0.22)} 250")
                time.sleep(0.35)

    def ensure_awake(self, timeout: float = 5.0) -> bool:
        """Ensure device is logically awake and non-secure lock dismissed (keeping backlight 0 in dark mode)."""
        if self.is_screen_on() and not self._is_keyguard_showing():
            return True
        if self.dim_backlight and self._in_dark_session:
            self._write_backlight_zero()
            if self._guard_thread is None or not self._guard_thread.is_alive():
                self._start_backlight_guard()
        self._wake_and_unlock(timeout=timeout)
        return True

    def begin_dark_session(self) -> None:
        """Logically wake the device (non-secure swipe lock only) while keeping LCD backlight at 0."""
        self._was_awake = self.is_screen_on()

        mode_raw = self._sh("settings get system screen_brightness_mode").stdout.strip()
        bright_raw = self._sh("settings get system screen_brightness").stdout.strip()
        timeout_raw = self._sh("settings get system screen_off_timeout").stdout.strip()
        self._orig_mode = mode_raw if mode_raw in ("0", "1") else "1"
        try:
            b_val = int(bright_raw)
        except ValueError:
            b_val = 471
        self._orig_brightness = str(b_val if b_val > 0 else 471)
        if timeout_raw.isdigit() and int(timeout_raw) > 0:
            self._orig_screen_timeout = timeout_raw
        else:
            self._orig_screen_timeout = None

        orig_bl = 471
        if os.path.exists(self.backlight_path):
            try:
                raw_bl = int(Path(self.backlight_path).read_text(encoding="ascii").strip())
                orig_bl = raw_bl if raw_bl > 0 else int(self._orig_brightness)
            except Exception:
                orig_bl = int(self._orig_brightness)
        self._orig_backlight = str(orig_bl)

        self._sh("settings put system screen_off_timeout 600000")

        if self.dim_backlight:
            self._sh("settings put system screen_brightness_mode 0")
            self._sh("settings put system screen_brightness 0")
            self._start_backlight_guard()

        try:
            self._wake_and_unlock(timeout=5.5)
        except AdbError:
            self.end_dark_session()
            raise
        self._in_dark_session = True

    def end_dark_session(self) -> None:
        """Stop backlight guard, restore timeout & brightness, and return phone to sleep if originally asleep."""
        self._in_dark_session = False
        self._stop_backlight_guard()
        if self._orig_screen_timeout is not None:
            self._sh(f"settings put system screen_off_timeout {self._orig_screen_timeout}")
            self._orig_screen_timeout = None
        if not self._was_awake:
            self._sh("input keyevent 223")
            time.sleep(0.4)
            if self.is_screen_on():
                self._sh("input keyevent 223")
                time.sleep(0.3)
        else:
            if os.path.exists(self.backlight_path):
                try:
                    Path(self.backlight_path).write_text(self._orig_backlight, encoding="ascii")
                except OSError:
                    pass
        self._sh(f"settings put system screen_brightness {self._orig_brightness}")
        self._sh(f"settings put system screen_brightness_mode {self._orig_mode}")
