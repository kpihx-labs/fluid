"""Fluid project root, config, and manifest loading helpers (single source of truth)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_JSONC_COMMENT = re.compile(r"(?m)^[ \t]*//.*\n?")


def find_root() -> Path:
    """Locate the Fluid project root (containing assets/stacks.jsonc)."""
    for var in ("FLUID_ROOT", "FLUID_SKILL_DIR"):
        env_root = os.environ.get(var)
        if env_root:
            p = Path(env_root).expanduser().resolve()
            if (p / "assets" / "stacks.jsonc").is_file():
                return p

    # Editable / in-repo execution: src/fluid/core/paths.py → parents[3] = repo root
    cand = Path(__file__).resolve().parents[3]
    if (cand / "assets" / "stacks.jsonc").is_file():
        return cand

    # CWD or ancestor
    cwd = Path.cwd().resolve()
    for p in (cwd, *cwd.parents):
        if (p / "assets" / "stacks.jsonc").is_file():
            return p

    # Standard installed / container locations
    home = Path.home()
    for p in (Path("/fluid"), home / "Labs" / "KpihX-Labs" / "fluid", home / "fluid"):
        if (p / "assets" / "stacks.jsonc").is_file():
            return p

    return cand


ROOT = find_root()
os.environ.setdefault("FLUID_ROOT", str(ROOT))
SRC = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
CONFIG_DIR = Path(os.environ.get("FLUID_CONFIG_DIR", Path.home() / ".config" / "fluid"))
ENV_FILE = Path(os.environ.get("FLUID_ENV_FILE", CONFIG_DIR / ".env"))
ENV_EXAMPLE = ROOT / ".env.example"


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


def load_fluid_config(config_path: Path | None = None) -> dict[str, Any]:
    p = config_path or Path(os.environ.get("FLUID_CONFIG", ROOT / "assets" / "fluid.jsonc"))
    return load_jsonc(p) if p.is_file() else {}


def load_infras(infra_path: Path | None = None) -> dict[str, Any]:
    p = infra_path or Path(os.environ.get("FLUID_INFRA", ROOT / "assets" / "infras.json"))
    return load_jsonc(p) if p.is_file() else {"infras": {}}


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


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without executing shell code."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k] = v
    return out


def load_root_env(override: bool = False) -> dict[str, str]:
    """Load ROOT/.env into os.environ (without clobbering existing vars unless override=True)."""
    vals = parse_env_file(ENV_FILE)
    for k, v in vals.items():
        if override or k not in os.environ or not os.environ[k]:
            os.environ[k] = v
    return vals


def expand_path(raw: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(raw)))
