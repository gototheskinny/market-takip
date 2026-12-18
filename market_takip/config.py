from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    yaml = None

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s or s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return json.loads(s)
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    try:
        if any(c in s for c in (".", "e", "E")) and not s.startswith(("+", "-")):
            return float(s)
        if "." in s and s.startswith(("+", "-")):
            return float(s)
        return int(s)
    except ValueError:
        return s


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    """Pure-Python subset parser for config.yaml when PyYAML is absent (e.g. Termux)."""
    entries: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        cleaned = _strip_yaml_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        entries.append((indent, cleaned.strip()))

    root: dict[str, Any] = {}
    stack: list[tuple[int, Any]] = [(-1, root)]

    for i, (indent, stripped) in enumerate(entries):
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1]

        if stripped.startswith("- "):
            if not isinstance(container, list):
                raise ValueError(f"Unexpected YAML list item outside list: {stripped}")
            val_part = stripped[2:].strip()
            container.append(_parse_yaml_scalar(val_part))
            continue

        if ":" not in stripped:
            raise ValueError(f"Invalid YAML line: {stripped}")
        key_part, val_part = stripped.split(":", 1)
        key = key_part.strip()
        if len(key) >= 2 and ((key[0] == '"' and key[-1] == '"') or (key[0] == "'" and key[-1] == "'")):
            key = key[1:-1]

        val_str = val_part.strip()
        if val_str == "":
            # Peek next entry to see whether child block is a list or map
            child: Any = {}
            if i + 1 < len(entries):
                next_indent, next_stripped = entries[i + 1]
                if next_indent > indent and next_stripped.startswith("- "):
                    child = []
            container[key] = child
            stack.append((indent, child))
        else:
            container[key] = _parse_yaml_scalar(val_str)

    return root


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else DEFAULT_PROJECT_ROOT / "config.yaml"
    text = path.read_text(encoding="utf-8")
    if yaml is not None:
        data = yaml.safe_load(text) or {}
    else:
        data = _parse_simple_yaml(text)
    data["_project_root"] = str(path.resolve().parent)
    return data
