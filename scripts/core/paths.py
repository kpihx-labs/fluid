"""Fluid project root + scripts package path helpers."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# scripts/core/paths.py → parents[0]=core, [1]=scripts, [2]=project root
SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"

_JSONC_COMMENT = re.compile(r"(?m)^[ \t]*//.*\n?")

_PKG_DIRS = (
    SCRIPTS / "core",
    SCRIPTS / "ops",
    SCRIPTS / "replication",
    SCRIPTS / "backup",
    SCRIPTS / "api",
    SCRIPTS / "validate",
)


def ensure_import_path() -> None:
    """Prepend scripts package dirs so sibling imports work."""
    for p in _PKG_DIRS:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def load_jsonc(path: Path) -> dict[str, Any]:
    text = _JSONC_COMMENT.sub("", path.read_text(encoding="utf-8"))
    return json.loads(text)


def external_stacks_path() -> Path:
    return Path(
        os.environ.get(
            "FLUID_EXTERNAL_STACKS",
            Path.home() / ".config" / "fluid" / "external-stacks.jsonc",
        )
    )


def load_all_stacks(
    stacks_path: Path | None = None,
    external_path: Path | None = None,
) -> dict[str, Any]:
    """Load internal stacks.jsonc and merge ~/.config/fluid/external-stacks.jsonc."""
    sp = stacks_path or Path(os.environ.get("FLUID_STACKS", ROOT / "assets" / "stacks.jsonc"))
    ep = external_path or external_stacks_path()
    data = load_jsonc(sp) if sp.is_file() else {"version": 1, "order": [], "stacks": {}}
    merged_stacks = dict(data.get("stacks") or {})
    if ep.is_file():
        ext = load_jsonc(ep)
        for k, v in (ext.get("stacks") or {}).items():
            merged_stacks[k] = v
    data["stacks"] = merged_stacks
    return data
