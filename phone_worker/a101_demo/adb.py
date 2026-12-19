"""Minimal stdlib-only ADB wrapper for Android UI automation."""

from __future__ import annotations

import re
import subprocess
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

from . import DEFAULT_ADB_PATH

_TR_FOLD_MAP = str.maketrans({
    "ç": "c",
    "Ç": "C",
    "ğ": "g",
    "Ğ": "G",
    "ı": "i",
    "İ": "I",
    "ö": "o",
    "Ö": "O",
    "ş": "s",
    "Ş": "S",
    "ü": "u",
    "Ü": "U",
})

_SHELL_SPECIAL_CHARS = set(r"""\&|;<>()$`"'*?[]{}~""")


def fold_ascii_for_input(value: str) -> str:
    """Convert Turkish and accented characters into ASCII safe for `adb shell input text`."""
    mapped = value.translate(_TR_FOLD_MAP)
    normalized = unicodedata.normalize("NFKD", mapped)
    ascii_only = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    out: list[str] = []
    for ch in ascii_only:
        if ch == " ":
            out.append("%s")
        elif ch in _SHELL_SPECIAL_CHARS:
            out.append("\\" + ch)
        elif 32 <= ord(ch) < 127:
            out.append(ch)
    return "".join(out)


class AdbError(RuntimeError):
    """Raised when an ADB command fails."""


class Adb:
    """Thin wrapper around adb.exe using Python subprocess."""

    driver_name = "adb"

    def __init__(self, adb_path: str | Path = DEFAULT_ADB_PATH, serial: str | None = None) -> None:
        self.adb_path = str(adb_path)
        self.serial = serial
        self._wm_size: tuple[int, int] | None = None

    def _base_cmd(self) -> list[str]:
        cmd = [self.adb_path]
        if self.serial:
            cmd.extend(["-s", self.serial])
        return cmd

    def run(self, *args: str, check: bool = True, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
        cmd = [*self._base_cmd(), *args]
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if check and proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            out = proc.stdout.decode("utf-8", errors="replace").strip()
            raise AdbError(f"ADB command failed ({proc.returncode}): {' '.join(cmd)}\n{err or out}")
        return proc

    def shell(self, *args: str, check: bool = True, timeout: float = 30.0) -> str:
        proc = self.run("shell", *args, check=check, timeout=timeout)
        return proc.stdout.decode("utf-8", errors="replace").strip()

    def exec_out(self, *args: str, check: bool = True, timeout: float = 30.0) -> bytes:
        proc = self.run("exec-out", *args, check=check, timeout=timeout)
        return proc.stdout

    def tap(self, x: int, y: int) -> None:
        self.shell("input", "tap", str(int(x)), str(int(y)))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 400) -> None:
        self.shell("input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(ms)))

    def keyevent(self, code: int | str) -> None:
        self.shell("input", "keyevent", str(code))

    def text(self, s: str) -> None:
        encoded = fold_ascii_for_input(s)
        if not encoded:
            return
        self.shell("input", "text", encoded)

    def press_enter(self) -> None:
        self.keyevent(66)

    def clear_field(self) -> None:
        proc = self.run("shell", "input", "keycombination", "113", "29", check=False)
        if proc.returncode == 0:
            self.keyevent(67)
            return
        for _ in range(40):
            self.keyevent(67)

    def clear_and_type(
        self,
        text: str,
        edit_bounds: tuple[int, int, int, int] | None = None,
        clear_pt: tuple[int, int] | None = None,
    ) -> None:
        if clear_pt is not None:
            self.tap(*clear_pt)
            time.sleep(0.15)
        elif edit_bounds is not None:
            x1, y1, x2, y2 = edit_bounds
            self.tap((x1 + x2) // 2, (y1 + y2) // 2)
            time.sleep(0.15)
            self.clear_field()
        self.text(text)

    def screenshot(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = self.exec_out("screencap", "-p")
        if not data.startswith(b"\x89PNG"):
            raise AdbError("screencap did not return a valid PNG header")
        target.write_bytes(data)
        return target

    def dump_xml_bytes(self, retries: int = 3, delay: float = 1.2) -> bytes:
        last_err = ""
        for attempt in range(retries):
            proc = self.run("shell", "uiautomator", "dump", "/sdcard/ui.xml", check=False, timeout=20.0)
            combined = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
            if "UI hierchary dumped to" in combined or "UI hierarchy dumped to" in combined:
                xml_bytes = self.exec_out("cat", "/sdcard/ui.xml", check=False)
                if xml_bytes.strip().startswith(b"<?xml") or b"<hierarchy" in xml_bytes:
                    return xml_bytes
                last_err = "Empty or malformed /sdcard/ui.xml"
            else:
                last_err = combined.strip()
            if attempt < retries - 1:
                time.sleep(delay)
        raise AdbError(f"uiautomator dump failed after {retries} attempts: {last_err}")

    def dump(self, retries: int = 3, delay: float = 1.2) -> ET.Element:
        xml_bytes = self.dump_xml_bytes(retries=retries, delay=delay)
        return ET.fromstring(xml_bytes.decode("utf-8", errors="replace"))

    def launch(self, pkg: str) -> None:
        self.shell("monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1")

    def force_stop(self, pkg: str) -> None:
        self.shell("am", "force-stop", pkg)

    def wm_size(self) -> tuple[int, int]:
        if self._wm_size is not None:
            return self._wm_size
        out = self.shell("wm", "size", check=False)
        m = re.search(r"(\d+)\s*x\s*(\d+)", out)
        if m:
            self._wm_size = (int(m.group(1)), int(m.group(2)))
        else:
            self._wm_size = (1080, 2340)
        return self._wm_size

    def is_screen_on(self) -> bool:
        """Return True when the display is on and the device is awake."""
        out = self.shell("dumpsys", "power", check=False)
        return ("Display Power: state=ON" in out) and ("mWakefulness=Awake" in out)

    def _is_keyguard_showing(self) -> bool:
        out = self.shell("dumpsys", "window", check=False)
        return "isKeyguardShowing=true" in out

    def _is_non_secure_lock(self) -> bool:
        trust = self.shell("dumpsys", "trust", check=False)
        return ("deviceLocked=0" in trust) and ("strongAuthRequired=0x0" in trust)

    def ensure_awake(self, timeout: float = 5.0) -> bool:
        """Wake the screen and dismiss a non-secure lock screen; refuse to bypass secure locks."""
        if not self.is_screen_on():
            self.keyevent(224)
            wake_deadline = time.monotonic() + min(timeout, 3.0)
            while time.monotonic() < wake_deadline and not self.is_screen_on():
                time.sleep(0.2)
            if not self.is_screen_on():
                self.keyevent(26)
                fallback_deadline = time.monotonic() + max(1.0, timeout - 3.0)
                while time.monotonic() < fallback_deadline and not self.is_screen_on():
                    time.sleep(0.2)

        if self._is_keyguard_showing():
            if not self._is_non_secure_lock():
                raise AdbError("Device has a secure lock screen; refusing to bypass")
            self.shell("wm", "dismiss-keyguard", check=False)
            time.sleep(0.35)
            if self._is_keyguard_showing():
                w, h = self.wm_size()
                self.swipe(w // 2, int(h * 0.82), w // 2, int(h * 0.22), ms=250)
                time.sleep(0.35)

        return self.is_screen_on()

    def start_screenrecord(
        self,
        remote_path: str = "/sdcard/a101_demo.mp4",
        time_limit: int = 170,
    ) -> subprocess.Popen[bytes]:
        self.shell("rm", "-f", remote_path, check=False)
        cmd = [*self._base_cmd(), "shell", "screenrecord", "--time-limit", str(time_limit), remote_path]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def stop_screenrecord(
        self,
        proc: subprocess.Popen[bytes] | None,
        local_path: str | Path,
        remote_path: str = "/sdcard/a101_demo.mp4",
    ) -> Path | None:
        if proc is None:
            return None
        self.shell("pkill", "-2", "screenrecord", check=False)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()
        time.sleep(1.0)
        target = Path(local_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        pull = self.run("pull", remote_path, str(target), check=False, timeout=60.0)
        self.shell("rm", "-f", remote_path, check=False)
        if pull.returncode == 0 and target.exists() and target.stat().st_size > 0:
            return target
        return None
