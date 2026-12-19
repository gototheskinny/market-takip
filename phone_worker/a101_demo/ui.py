"""UI hierarchy helpers for finding nodes, computing bounds, and dismissing popups."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import Callable, Pattern

from .adb import Adb

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def parse_bounds(bounds_str: str) -> tuple[int, int, int, int] | None:
    """Parse `[x1,y1][x2,y2]` into `(x1, y1, x2, y2)` or return None if invalid/zero."""
    if not bounds_str:
        return None
    m = _BOUNDS_RE.fullmatch(bounds_str.strip())
    if not m:
        return None
    coords = tuple(int(v) for v in m.groups())
    if coords[2] <= coords[0] or coords[3] <= coords[1]:
        return None
    return coords  # type: ignore[return-value]


def center(node: ET.Element) -> tuple[int, int] | None:
    """Return `(cx, cy)` for a UI node's bounds, or None if bounds are empty."""
    b = parse_bounds(node.attrib.get("bounds", ""))
    if b is None:
        return None
    x1, y1, x2, y2 = b
    return (x1 + x2) // 2, (y1 + y2) // 2


def _matches(value: str, matcher: str | Pattern[str] | None) -> bool:
    if matcher is None:
        return True
    if isinstance(matcher, re.Pattern):
        return matcher.search(value) is not None
    return matcher in value


def find(
    root: ET.Element,
    text: str | Pattern[str] | None = None,
    resource_id: str | Pattern[str] | None = None,
    desc: str | Pattern[str] | None = None,
    class_name: str | Pattern[str] | None = None,
    clickable: bool | None = None,
) -> list[ET.Element]:
    """Find all nodes matching the given attribute filters."""
    results: list[ET.Element] = []
    for node in root.iter("node"):
        a = node.attrib
        if not _matches(a.get("text", ""), text):
            continue
        if not _matches(a.get("resource-id", ""), resource_id):
            continue
        if not _matches(a.get("content-desc", ""), desc):
            continue
        if not _matches(a.get("class", ""), class_name):
            continue
        if clickable is not None:
            is_clk = a.get("clickable", "false") == "true"
            if is_clk != clickable:
                continue
        results.append(node)
    return results


def find_first(root: ET.Element, **kwargs: object) -> ET.Element | None:
    """Return the first node matching `find(...)` with non-empty bounds, or any match."""
    matches = find(root, **kwargs)  # type: ignore[arg-type]
    for node in matches:
        if center(node) is not None:
            return node
    return matches[0] if matches else None


def wait_for(
    adb: Adb,
    predicate: Callable[[ET.Element], bool],
    timeout: float = 12.0,
    interval: float = 0.8,
) -> ET.Element | None:
    """Poll UI dumps until `predicate(root)` returns True or `timeout` elapses."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            root = adb.dump()
            if predicate(root):
                return root
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def dismiss_popups(adb: Adb, selectors: dict, max_rounds: int = 5, interval: float = 0.6) -> int:
    """Dismiss known onboarding/permission/security popups up to `max_rounds` times."""
    dismiss_texts = [t.casefold() for t in selectors.get("popup_dismiss_texts", [])]
    dismiss_descs = [d.casefold() for d in selectors.get("popup_dismiss_descs", [])]
    tapped = 0

    for _ in range(max_rounds):
        root = adb.dump()
        target_node: ET.Element | None = None
        for node in root.iter("node"):
            text_val = node.attrib.get("text", "").strip().casefold()
            desc_val = node.attrib.get("content-desc", "").strip().casefold()
            if (text_val and text_val in dismiss_texts) or (desc_val and desc_val in dismiss_descs):
                if center(node) is not None:
                    target_node = node
                    break

        if target_node is None:
            break

        pt = center(target_node)
        if pt is None:
            break
        adb.tap(*pt)
        tapped += 1
        time.sleep(interval)

    return tapped
