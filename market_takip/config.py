from __future__ import annotations

from pathlib import Path
from typing import Any
import yaml


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else DEFAULT_PROJECT_ROOT / "config.yaml"
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    data["_project_root"] = str(path.resolve().parent)
    return data
