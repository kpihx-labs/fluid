"""Enforce strict agnosticity across all tracked files (author metadata exempt)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
META_EXEMPT = {"pyproject.toml", "LICENSE", ".gitmodules"}
# Fragments keep the forbidden patterns out of this file's own history.
_FORBIDDEN_FRAGMENTS = (
    "kpi" + "hx",
    "tail" + "2527bd",
    "100." + "117.171.4",
    "100." + "82.95.70",
    "100." + "125.54.1",
    "kapo" + "ivha",
    "@hot" + "mail",
    "/home/" + "kpi" + "hx",
    "B1:92:" + "3B:D6",
)
FORBIDDEN = re.compile(
    "|".join(re.escape(fragment) for fragment in _FORBIDDEN_FRAGMENTS),
    re.IGNORECASE,
)


def test_no_personal_or_prod_literals_in_tracked_files() -> None:
    out = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True)
    violations: list[str] = []
    for rel in out.splitlines():
        if not rel or rel in META_EXEMPT or rel.startswith("fluid-board"):
            continue
        p = ROOT / rel
        if not p.is_file():
            continue
        try:
            body = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if rel == "tests/test_agnosticity.py":
            continue
        if FORBIDDEN.search(body):
            violations.append(rel)
    assert not violations, f"Non-agnostic literals found in tracked files: {violations}"
