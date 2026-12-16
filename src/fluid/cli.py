"""Fluid CLI wrapper — exposes `fluid` binary via uv tool install."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from fluid import __version__


def _find_fluid_root() -> Path:
    env_root = os.environ.get("FLUID_ROOT")
    if env_root:
        p = Path(env_root).expanduser().resolve()
        if (p / "scripts" / "fluid.sh").is_file():
            return p
    # Editable / source checkout layout
    src_root = Path(__file__).resolve().parents[2]
    if (src_root / "scripts" / "fluid.sh").is_file():
        return src_root
    # Standard project checkout fallback
    for candidate in (
        Path.home() / "Labs" / "KpihX-Labs" / "fluid",
        Path.cwd(),
    ):
        if (candidate / "scripts" / "fluid.sh").is_file():
            return candidate
    raise SystemExit(
        "error: fluid repository not found — set FLUID_ROOT or clone fluid into ~/Labs/KpihX-Labs/fluid"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-v", "--version"):
        print(f"fluid {__version__}")
        return 0
    root = _find_fluid_root()
    script = root / "scripts" / "fluid.sh"
    env = os.environ.copy()
    env.setdefault("FLUID_ROOT", str(root))
    return subprocess.call(["bash", str(script), *args], env=env)


if __name__ == "__main__":
    raise SystemExit(main())
