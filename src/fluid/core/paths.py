"""Fluid project root, config, and manifest loading helpers (single source of truth)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_JSONC_COMMENT = re.compile(r"(?m)^[ \t]*//.*\n?")


def _is_fluid_root(p: Path) -> bool:
    return (p / "assets" / "stacks.jsonc").is_file() or (
        p / "assets" / "stacks.jsonc.example"
    ).is_file()


def find_root() -> Path:
    """Locate the Fluid project root (containing assets/stacks.jsonc[.example])."""
    for var in ("FLUID_ROOT", "FLUID_SKILL_DIR"):
        env_root = os.environ.get(var)
        if env_root:
            p = Path(env_root).expanduser().resolve()
            if _is_fluid_root(p):
                return p

    # Editable / in-repo execution: src/fluid/core/paths.py -> parents[3] = repo root
    cand = Path(__file__).resolve().parents[3]
    if _is_fluid_root(cand):
        return cand

    # CWD or ancestor
    cwd = Path.cwd().resolve()
    for p in (cwd, *cwd.parents):
        if _is_fluid_root(p):
            return p

    # Standard installed / container locations
    home = Path.home()
    for p in (Path("/fluid"), home / "fluid"):
        if _is_fluid_root(p):
            return p

    return cand


ROOT = find_root()
os.environ.setdefault("FLUID_ROOT", str(ROOT))
SRC = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
CONFIG_DIR = Path(os.environ.get("FLUID_CONFIG_DIR", Path.home() / ".config" / "fluid"))
ENV_FILE = Path(os.environ.get("FLUID_ENV_FILE", CONFIG_DIR / ".env"))
ENV_EXAMPLE = ROOT / ".env.example"


def parse_jsonc_text(text: str) -> dict[str, Any]:
    """Parse JSONC text (full-line // comments); blank text is an empty manifest."""
    stripped = _JSONC_COMMENT.sub("", text).strip()
    return json.loads(stripped) if stripped else {}


def load_jsonc(path: Path) -> dict[str, Any]:
    try:
        return parse_jsonc_text(path.read_text(encoding="utf-8"))
    except PermissionError:
        print(f"fluid config unreadable (check ownership): {path}", file=sys.stderr)
        return {}


def write_external_stacks(path: Path, data: dict[str, Any]) -> bool:
    """Atomically write the external-stacks cache (mode 600). Returns True if changed."""
    canonical = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == canonical:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            st = path.parent.stat()
            cur = path.stat()
            if (st.st_uid, st.st_gid) != (cur.st_uid, cur.st_gid):
                os.chown(path, st.st_uid, st.st_gid)
                print(f"fluid config ownership fixed: {path}", file=sys.stderr)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(canonical)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o600)
    # Container runs as root but the bind mount belongs to the host user.
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        st = path.parent.stat()
        os.chown(tmp, st.st_uid, st.st_gid)
    tmp.replace(path)
    return True


def external_stacks_path() -> Path:
    return Path(
        os.environ.get(
            "FLUID_EXTERNAL_STACKS",
            Path.home() / ".config" / "fluid" / "external-stacks.jsonc",
        )
    )


def resolve_config_file(env_var: str, filename: str) -> Path:
    """Resolve a Fluid config file: env override -> ~/.config/fluid/ -> assets/ -> assets/*.example."""
    raw = os.environ.get(env_var)
    if raw:
        return Path(raw)
    user_cfg = CONFIG_DIR / filename
    if user_cfg.is_file():
        return user_cfg
    repo_cfg = ROOT / "assets" / filename
    if repo_cfg.is_file():
        return repo_cfg
    example_cfg = ROOT / "assets" / f"{filename}.example"
    if example_cfg.is_file():
        return example_cfg
    return user_cfg


def fluid_config_path() -> Path:
    return resolve_config_file("FLUID_CONFIG", "fluid.jsonc")


def infras_path() -> Path:
    return resolve_config_file("FLUID_INFRA", "infras.json")


def stacks_manifest_path() -> Path:
    return resolve_config_file("FLUID_STACKS", "stacks.jsonc")


def load_fluid_config(config_path: Path | None = None) -> dict[str, Any]:
    p = config_path or fluid_config_path()
    return load_jsonc(p) if p.is_file() else {}


def load_infras(infra_path: Path | None = None) -> dict[str, Any]:
    p = infra_path or infras_path()
    return load_jsonc(p) if p.is_file() else {"infras": {}}


def load_all_stacks(
    stacks_path: Path | None = None,
    external_path: Path | None = None,
) -> dict[str, Any]:
    """Load internal stacks.jsonc and merge ~/.config/fluid/external-stacks.jsonc."""
    sp = stacks_path or stacks_manifest_path()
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
    if Path("/config-ext").is_dir():
        for prefix in ("$HOME/.config/fluid", "${HOME}/.config/fluid", "~/.config/fluid"):
            if raw == prefix or raw.startswith(prefix + "/"):
                raw = "/config-ext" + raw[len(prefix) :]
                break
    return Path(os.path.expandvars(os.path.expanduser(raw)))
