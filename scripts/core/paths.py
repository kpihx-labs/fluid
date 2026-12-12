"""Fluid skill root + scripts package path helpers.

Every Python entry under ``scripts/<pkg>/`` should::

    from paths import ROOT, SCRIPTS, ensure_import_path
    ensure_import_path()

``ROOT`` = skill root (…/fluid). ``SCRIPTS`` = …/fluid/scripts.
"""

from __future__ import annotations

import sys
from pathlib import Path

# scripts/core/paths.py → parents[0]=core, [1]=scripts, [2]=skill root
SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent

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
