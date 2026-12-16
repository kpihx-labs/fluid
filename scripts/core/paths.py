"""Fluid skill root + scripts package path helpers.

Every Python entry under ``scripts/<pkg>/`` should::

    from paths import ROOT, SCRIPTS, ensure_import_path
    ensure_import_path()

``ROOT`` = skill root (…/fluid). ``SCRIPTS`` = …/fluid/scripts.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# scripts/core/paths.py → parents[0]=core, [1]=scripts, [2]=skill root
SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent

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
    """Prepend scripts package dirs so ``import window`` / ``fluid_logging`` work."""
    for p in _PKG_DIRS:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def load_jsonc(path: Path) -> dict[str, Any]:
    text = _JSONC_COMMENT.sub("", path.read_text(encoding="utf-8"))
    return json.loads(text)


def load_all_stacks(
    stacks_path: Path | None = None,
    external_path: Path | None = None,
) -> dict[str, Any]:
    """Load internal stacks.jsonc and merge external-stacks.jsonc (same schema, no order)."""
    sp = stacks_path or Path(os.environ.get("FLUID_STACKS", ROOT / "assets" / "stacks.jsonc"))
    ep = external_path or Path(
        os.environ.get("FLUID_EXTERNAL_STACKS", sp.parent / "external-stacks.jsonc")
    )
    data = load_jsonc(sp) if sp.is_file() else {"version": 1, "order": [], "stacks": {}}
    merged_stacks = dict(data.get("stacks") or {})
    if ep.is_file():
        ext = load_jsonc(ep)
        for k, v in (ext.get("stacks") or {}).items():
            merged_stacks[k] = v
    data["stacks"] = merged_stacks
    return data
