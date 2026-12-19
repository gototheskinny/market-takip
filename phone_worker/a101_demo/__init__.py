"""A101 Android app automation package (unified phone_worker copy)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_PREFERRED_SELECTORS = PROJECT_ROOT / "a101_selectors.json"
DEFAULT_SELECTORS_PATH = _PREFERRED_SELECTORS if _PREFERRED_SELECTORS.exists() else (PROJECT_ROOT / "selectors.json")


def _resolve_default_adb() -> Path | str:
    env_adb = (os.environ.get("A101_ADB_PATH") or "").strip()
    if env_adb:
        return Path(env_adb)
    which_adb = shutil.which("adb")
    if which_adb:
        return Path(which_adb)
    sibling = PROJECT_ROOT.parent.parent / "a101-android-demo" / "tools" / "platform-tools" / "adb.exe"
    if sibling.exists():
        return sibling
    return Path("adb")


DEFAULT_ADB_PATH = _resolve_default_adb()
