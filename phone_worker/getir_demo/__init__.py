"""Getir & GetirBüyük Android app automation package (unified phone_worker copy)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_PREFERRED_SELECTORS = PROJECT_ROOT / "getir_selectors.json"
DEFAULT_SELECTORS_PATH = _PREFERRED_SELECTORS if _PREFERRED_SELECTORS.exists() else (PROJECT_ROOT / "selectors.json")

_WORKER_ROOT_STR = str(PROJECT_ROOT)
if _WORKER_ROOT_STR not in sys.path:
    sys.path.insert(0, _WORKER_ROOT_STR)

_A101_ENV = (os.environ.get("A101_DEMO_PATH") or "").strip()
if _A101_ENV and Path(_A101_ENV).exists() and _A101_ENV not in sys.path:
    sys.path.insert(0, _A101_ENV)

try:
    from a101_demo import DEFAULT_ADB_PATH  # type: ignore[import-not-found]
except Exception:
    DEFAULT_ADB_PATH = Path("adb")
