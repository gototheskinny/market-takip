"""End-to-end ADB/UiAutomator2 search flow and reusable session for the A101 Android app."""

from __future__ import annotations

import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import PROJECT_ROOT
from .adb import AdbError, fold_ascii_for_input
from .parser import parse_products
from .ui import center, dismiss_popups, find_first, parse_bounds, wait_for

_BANNER_COUNT_RE = re.compile(r"(\d+)\s+sonuç\s+listelendi", re.IGNORECASE)


def normalize_name(name: str) -> str:
    """Normalize a product name for deduplication across scroll frames."""
    s = name.replace("İ", "i").replace("I", "ı").casefold()
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s+", " ", s).strip()


def slugify(text: str) -> str:
    """Make a filesystem-safe ASCII slug from a query string."""
    folded = fold_ascii_for_input(text).replace("%s", "_")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", folded).strip("_").lower()
    return slug or "query"


def _ensure_awake(driver: Any, only_if_asleep: bool = False) -> None:
    """Wake the device (and dismiss non-secure keyguard) if the driver supports it."""
    wake_fn = getattr(driver, "ensure_awake", None)
    if not callable(wake_fn):
        return
    if only_if_asleep:
        is_on_fn = getattr(driver, "is_screen_on", None)
        if callable(is_on_fn):
            try:
                if bool(is_on_fn()):
                    return
            except Exception:
                pass
        else:
            return
    wake_fn()


def _describe_screen(driver: Any) -> str:
    """Return a short diagnostic summary (screen state, package, sample texts) on launch failure."""
    parts: list[str] = []
    is_on_fn = getattr(driver, "is_screen_on", None)
    if callable(is_on_fn):
        try:
            parts.append(f"screen_on={bool(is_on_fn())}")
        except Exception:
            pass
    try:
        root = driver.dump()
        pkgs = {
            n.attrib.get("package", "")
            for n in root.iter("node")
            if n.attrib.get("package")
        }
        if pkgs:
            parts.append(f"pkgs={sorted(pkgs)[:3]}")
        texts = [
            n.attrib.get("text", "").strip()
            for n in root.iter("node")
            if n.attrib.get("text", "").strip()
        ]
        if texts:
            parts.append(f"texts={texts[:5]!r}")
    except Exception as exc:
        parts.append(f"dump_err={type(exc).__name__}")
    return ", ".join(parts)


def _has_any_text(root: ET.Element, needles: list[str]) -> bool:
    for node in root.iter("node"):
        t = node.attrib.get("text", "")
        if not t:
            continue
        for n in needles:
            if n in t:
                return True
    return False


_EMPTY_PHRASES = ("bulunmuyor", "bulunamadı", "bulamadık", "sonuç yok")


def _is_empty_banner(banner: str | None) -> bool:
    if not banner:
        return False
    b_cf = banner.casefold()
    return any(k in b_cf for k in _EMPTY_PHRASES)


def _extract_result_banner(root: ET.Element) -> str | None:
    for node in root.iter("node"):
        t = node.attrib.get("text", "").strip()
        if not t:
            continue
        t_cf = t.casefold()
        if "sonuç listelendi" in t_cf or _is_empty_banner(t):
            return t
    return None


def _header_matches_query(root: ET.Element, query: str) -> bool:
    q_cf = query.strip().casefold()
    if not q_cf:
        return False
    for node in root.iter("node"):
        if node.attrib.get("class") == "android.widget.EditText":
            continue
        b = parse_bounds(node.attrib.get("bounds", ""))
        if b is None or b[3] > 320:
            continue
        if node.attrib.get("text", "").strip().casefold() == q_cf:
            return True
    return False


def _parse_banner_count(banner: str | None) -> int | None:
    if not banner:
        return None
    m = _BANNER_COUNT_RE.search(banner)
    return int(m.group(1)) if m else None


def _find_clear_point(root: ET.Element, selectors: dict) -> tuple[int, int] | None:
    for desc in selectors.get("search_clear_descs", ["Temizle"]):
        node = find_first(root, desc=desc)
        if node is not None:
            pt = center(node)
            if pt is not None:
                return pt
    return None


def _find_results_search_tap(
    root: ET.Element,
    selectors: dict,
    width: int,
    height: int,
    last_query: str | None,
) -> tuple[int, int] | None:
    """Locate a safe tap point inside the results-screen top search bar (left of Barkod tara)."""
    pkg = selectors.get("package", "com.a101kapida.android")
    barcode_desc = selectors.get("barcode_desc", "Barkod tara")
    max_y = int(height * 0.16)

    barcode_node = find_first(root, desc=barcode_desc)
    barcode_b = parse_bounds(barcode_node.attrib.get("bounds", "")) if barcode_node is not None else None
    safe_max_x = barcode_b[0] - 20 if barcode_b else int(width * 0.65)

    # Prefer the TextView showing the previous query inside the top bar
    if last_query:
        for node in root.iter("node"):
            if node.attrib.get("package") and node.attrib.get("package") != pkg:
                continue
            b = parse_bounds(node.attrib.get("bounds", ""))
            if b is None or b[3] > max_y or b[0] < int(width * 0.16) or b[2] > safe_max_x:
                continue
            if node.attrib.get("text", "").strip().casefold() == last_query.strip().casefold():
                return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2

    # Fallback: clickable search pill in the header when Barkod tara is present
    if barcode_b is not None:
        for node in root.iter("node"):
            if node.attrib.get("clickable") != "true":
                continue
            b = parse_bounds(node.attrib.get("bounds", ""))
            if b is None or b[3] > max_y:
                continue
            if b[0] >= int(width * 0.14) and b[2] >= barcode_b[0] and b[0] < safe_max_x:
                return (b[0] + min(b[2], safe_max_x)) // 2, (b[1] + b[3]) // 2

    return None


def _is_results_ready(
    root: ET.Element,
    selectors: dict,
    query: str,
    last_banner: str | None,
    last_first_name: str | None,
) -> bool:
    edit_class = selectors.get("search_edit_class", "android.widget.EditText")
    if find_first(root, class_name=edit_class) is not None:
        return False

    banner = _extract_result_banner(root)
    if banner:
        if _is_empty_banner(banner):
            return banner != last_banner or _header_matches_query(root, query)
        b_cf = banner.casefold()
        q_fold = fold_ascii_for_input(query).replace("%s", " ").strip().casefold()
        q_first = q_fold.split()[0] if q_fold.split() else ""
        if banner != last_banner:
            return True
        if q_fold and (q_fold in b_cf or (q_first and q_first in b_cf)):
            return True

    if last_banner is None:
        products = parse_products(root, selectors)
        if products and products[0]["name"] != last_first_name:
            return True

    return False


class A101Session:
    """Reusable session that keeps the A101 app open across multiple searches."""

    def __init__(self, driver: Any, selectors: dict, close_on_exit: bool = True) -> None:
        self.driver = driver
        self.selectors = selectors
        self.close_on_exit = close_on_exit
        self._is_open = False
        self._last_banner: str | None = None
        self._last_first_name: str | None = None
        self._last_query: str | None = None

        is_u2 = "u2" in str(getattr(driver, "driver_name", "adb")).lower()
        self._poll_interval = 0.12 if is_u2 else 0.5
        self._popup_interval = 0.2 if is_u2 else 0.7
        self._type_settle = 0.05 if is_u2 else 0.3
        self._swipe_ms = 200 if is_u2 else 380
        self._swipe_settle = 0.22 if is_u2 else 0.6
        self._results_timeout = 7.0 if is_u2 else 10.0

    def __enter__(self) -> A101Session:
        self.ensure_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.close_on_exit:
            self.close()

    def ensure_open(self, force: bool = False) -> None:
        if self._is_open and not force:
            _ensure_awake(self.driver, only_if_asleep=True)
            return
        pkg = self.selectors["package"]
        home_texts = self.selectors.get("home_search_texts", ["A101 İçerisinde Ara"])
        popup_texts = self.selectors.get("popup_dismiss_texts", [])

        self._last_banner = None
        self._last_first_name = None
        self._last_query = None

        _ensure_awake(self.driver)
        self.driver.force_stop(pkg)
        time.sleep(0.3)
        self.driver.launch(pkg)

        boot_root = wait_for(
            self.driver,
            lambda r: _has_any_text(r, popup_texts) or _has_any_text(r, home_texts),
            timeout=14.0,
            interval=self._poll_interval,
        )
        if boot_root is None:
            diag = _describe_screen(self.driver)
            suffix = f" ({diag})" if diag else ""
            raise AdbError(f"App did not reach home screen or known dialog after launch{suffix}")

        _ensure_awake(self.driver, only_if_asleep=True)
        dismiss_popups(self.driver, self.selectors, max_rounds=5, interval=self._popup_interval)

        home_root = wait_for(
            self.driver,
            lambda r: _has_any_text(r, home_texts),
            timeout=10.0,
            interval=self._poll_interval,
        )
        if home_root is None:
            diag = _describe_screen(self.driver)
            suffix = f" ({diag})" if diag else ""
            raise AdbError(f"Home search bar not found after dismissing popups{suffix}")
        self._is_open = True

    def close(self) -> None:
        if not self._is_open:
            return
        try:
            self.driver.force_stop(self.selectors["package"])
        except Exception:
            pass
        self._is_open = False
        self._last_banner = None
        self._last_first_name = None
        self._last_query = None

    def _open_search_edit(self, width: int, height: int) -> tuple[ET.Element, ET.Element]:
        home_texts = self.selectors.get("home_search_texts", ["A101 İçerisinde Ara"])
        edit_class = self.selectors.get("search_edit_class", "android.widget.EditText")

        cur = self.driver.dump()
        edit_node = find_first(cur, class_name=edit_class)
        if edit_node is not None and center(edit_node) is not None:
            return cur, edit_node

        # Home screen search bar
        for txt in home_texts:
            trigger = find_first(cur, text=txt)
            if trigger is not None and center(trigger) is not None:
                self.driver.tap(*center(trigger))  # type: ignore[misc]
                break
        else:
            # Results screen top search bar
            res_tap = _find_results_search_tap(cur, self.selectors, width, height, self._last_query)
            if res_tap is not None:
                self.driver.tap(*res_tap)
            else:
                dismiss_popups(self.driver, self.selectors, max_rounds=3, interval=self._popup_interval)
                cur = self.driver.dump()
                edit_node = find_first(cur, class_name=edit_class)
                if edit_node is not None and center(edit_node) is not None:
                    return cur, edit_node
                for txt in home_texts:
                    trigger = find_first(cur, text=txt)
                    if trigger is not None and center(trigger) is not None:
                        self.driver.tap(*center(trigger))  # type: ignore[misc]
                        break
                else:
                    self.ensure_open(force=True)
                    cur = self.driver.dump()
                    for txt in home_texts:
                        trigger = find_first(cur, text=txt)
                        if trigger is not None and center(trigger) is not None:
                            self.driver.tap(*center(trigger))  # type: ignore[misc]
                            break

        edit_root = wait_for(
            self.driver,
            lambda r: find_first(r, class_name=edit_class) is not None,
            timeout=8.0,
            interval=self._poll_interval,
        )
        if edit_root is None:
            raise AdbError("Search EditText did not appear")
        edit_node = find_first(edit_root, class_name=edit_class)
        if edit_node is None or center(edit_node) is None:
            raise AdbError("Search EditText has no tappable bounds")
        return edit_root, edit_node

    def _run_search_once(
        self,
        query: str,
        max_items: int,
        max_scrolls: int,
        shots_dir: Path | None,
        take_screenshots: bool,
    ) -> dict:
        self.ensure_open()
        width, height = self.driver.wm_size()

        run_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        slug = slugify(query)
        if take_screenshots:
            if shots_dir is None:
                shots_dir = PROJECT_ROOT / "output" / "shots"
            shots_dir.mkdir(parents=True, exist_ok=True)

        edit_root, edit_node = self._open_search_edit(width, height)
        edit_bounds = parse_bounds(edit_node.attrib.get("bounds", ""))
        clear_pt = _find_clear_point(edit_root, self.selectors)

        self.driver.clear_and_type(query, edit_bounds=edit_bounds, clear_pt=clear_pt)
        time.sleep(self._type_settle)
        self.driver.press_enter()

        results_root = wait_for(
            self.driver,
            lambda r: _is_results_ready(r, self.selectors, query, self._last_banner, self._last_first_name),
            timeout=self._results_timeout,
            interval=self._poll_interval,
        )
        if results_root is None:
            fallback_root = self.driver.dump()
            no_res_banner = _extract_result_banner(fallback_root)
            if _is_empty_banner(no_res_banner):
                self._last_banner = no_res_banner
                self._last_first_name = None
                self._last_query = query
                return {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "query": query,
                    "banner": no_res_banner,
                    "items": [],
                    "screenshots": [],
                    "video": None,
                }
            raise AdbError(f"Search results did not load for query: {query!r}")

        screenshots: list[str] = []
        collected: list[dict] = []
        seen_names: set[str] = set()
        banner: str | None = None
        stagnant_scrolls = 0
        current_root = results_root

        for scroll_idx in range(max_scrolls + 1):
            if scroll_idx > 0:
                current_root = self.driver.dump()

            if banner is None:
                banner = _extract_result_banner(current_root)

            if take_screenshots and shots_dir is not None:
                shot_file = shots_dir / f"{run_ts}_{slug}_p{scroll_idx:02d}.png"
                self.driver.screenshot(shot_file)
                screenshots.append(str(shot_file))

            if _is_empty_banner(banner):
                break

            frame_products = parse_products(current_root, self.selectors)
            added_this_frame = 0
            for item in frame_products:
                norm = normalize_name(item["name"])
                if not norm or norm in seen_names:
                    continue
                seen_names.add(norm)
                collected.append(item)
                added_this_frame += 1
                if len(collected) >= max_items:
                    break

            expected_total = _parse_banner_count(banner)
            if expected_total is not None and (expected_total == 0 or len(collected) >= expected_total):
                break
            if len(collected) >= max_items or scroll_idx >= max_scrolls:
                break

            if added_this_frame == 0:
                stagnant_scrolls += 1
                if stagnant_scrolls >= 2:
                    break
            else:
                stagnant_scrolls = 0

            x_mid = width // 2
            y_start = int(height * 0.75)
            y_end = int(height * 0.27)
            self.driver.swipe(x_mid, y_start, x_mid, y_end, ms=self._swipe_ms)
            time.sleep(self._swipe_settle)

        self._last_banner = banner
        self._last_first_name = collected[0]["name"] if collected else None
        self._last_query = query

        return {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "query": query,
            "banner": banner,
            "items": collected,
            "screenshots": screenshots,
            "video": None,
        }

    def search(
        self,
        query: str,
        max_items: int = 40,
        max_scrolls: int = 8,
        shots_dir: Path | None = None,
        take_screenshots: bool = True,
    ) -> dict:
        """Search `query` inside the open A101 session, retrying once on a cold relaunch if needed."""
        try:
            return self._run_search_once(query, max_items, max_scrolls, shots_dir, take_screenshots)
        except AdbError:
            self.ensure_open(force=True)
            return self._run_search_once(query, max_items, max_scrolls, shots_dir, take_screenshots)


def search(
    adb: Any,
    query: str,
    selectors: dict,
    max_items: int = 40,
    max_scrolls: int = 8,
    shots_dir: Path | None = None,
    record: bool = False,
    video_path: Path | None = None,
    take_screenshots: bool = True,
) -> dict:
    """Launch A101, search `query`, scroll results, and return scraped items & media paths."""
    run_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    slug = slugify(query)
    rec_proc = None
    saved_video: Path | None = None

    try:
        if record:
            rec_proc = adb.start_screenrecord()
            time.sleep(0.5)

        with A101Session(adb, selectors, close_on_exit=True) as session:
            result = session.search(
                query=query,
                max_items=max_items,
                max_scrolls=max_scrolls,
                shots_dir=shots_dir,
                take_screenshots=take_screenshots,
            )
    finally:
        if record and rec_proc is not None:
            target_video = video_path or (PROJECT_ROOT / "output" / f"{run_ts}_{slug}.mp4")
            saved_video = adb.stop_screenrecord(rec_proc, target_video)

    result["video"] = str(saved_video) if saved_video else None
    return result
