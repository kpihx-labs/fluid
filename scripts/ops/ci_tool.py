#!/usr/bin/env python3
"""Fluid CI — validate / render / list CI contracts for external stacks.

Reads assets/external-stacks.jsonc + assets/ci-templates/docker-compose.yml.
Same per-stack schema as stacks.jsonc (no ci{} block, no order).
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, ensure_import_path, external_stacks_path, load_jsonc  # noqa: E402

ensure_import_path()

import argparse
import json
import re
from pathlib import Path
from typing import Any

EXTERNAL_STACKS_FILE = external_stacks_path()
INFRAS_FILE = ROOT / "assets" / "infras.json"
TEMPLATE_FILE = ROOT / "assets" / "ci-templates" / "docker-compose.yml"


def external_stacks() -> dict[str, dict]:
    if not EXTERNAL_STACKS_FILE.is_file():
        return {}
    data = load_jsonc(EXTERNAL_STACKS_FILE)
    return dict(data.get("stacks") or {})


def validate_stack(name: str, st: dict, infra_keys: set[str]) -> list[str]:
    errs: list[str] = []
    if "ci" in st:
        errs.append(f"{name}: ci block is forbidden — provenance is external-stacks.jsonc")
    carriers = [str(c) for c in (st.get("carriers") or [])]
    if not carriers:
        errs.append(f"{name}: carriers required")
    else:
        for c in carriers:
            if c not in infra_keys:
                errs.append(f"{name}: carrier {c!r} not in infras.json")
    if not str(st.get("compose_dir") or "").strip():
        errs.append(f"{name}: compose_dir required")
    if not str(st.get("project_name") or "").strip():
        errs.append(f"{name}: project_name required")
    if not TEMPLATE_FILE.is_file():
        errs.append(f"{name}: missing CI template {TEMPLATE_FILE}")
    else:
        body = TEMPLATE_FILE.read_text(encoding="utf-8")
        if "CI_RUNNER_TAG" not in body:
            errs.append(f"{name}: template must reference CI_RUNNER_TAG")
        if not re.search(r"(?m)^fluid:\s*$", body):
            errs.append(f"{name}: template must include job 'fluid'")
    return errs


def cmd_list() -> int:
    stacks = external_stacks()
    infra = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    keys = set((infra.get("infras") or {}).keys())
    rows = []
    for name, st in stacks.items():
        errs = validate_stack(name, st, keys)
        carriers = st.get("carriers") or []
        rows.append(
            {
                "stack": name,
                "carriers": carriers,
                "default_infra": carriers[0] if carriers else None,
                "compose_dir": st.get("compose_dir"),
                "compose_project": st.get("project_name"),
                "ok": not errs,
                "errors": errs,
            }
        )
    print(json.dumps({"external_stacks": rows}, indent=2))
    return 0 if all(r["ok"] for r in rows) else 1


def cmd_validate(stack: str | None) -> int:
    stacks = external_stacks()
    infra = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    keys = set((infra.get("infras") or {}).keys())
    if stack:
        st = stacks.get(stack)
        if not st:
            raise SystemExit(f"FAIL: unknown external stack {stack!r}")
        targets = {stack: st}
    else:
        targets = stacks
        if not targets:
            if not TEMPLATE_FILE.is_file():
                raise SystemExit(f"FAIL: missing CI template {TEMPLATE_FILE}")
            print(json.dumps({"results": [], "note": "no external stacks registered yet"}, indent=2))
            print("OK: CI contract valid (0 external stacks registered)", file=sys.stderr)
            return 0

    all_errs: list[str] = []
    results: list[dict[str, Any]] = []
    for name, st in targets.items():
        errs = validate_stack(name, st, keys)
        results.append({"stack": name, "ok": not errs, "errors": errs})
        all_errs.extend(errs)

    print(json.dumps({"results": results}, indent=2))
    if all_errs:
        for e in all_errs:
            print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print("OK: CI contract valid", file=sys.stderr)
    return 0


def cmd_render(stack: str) -> int:
    stacks = external_stacks()
    st = stacks.get(stack)
    if not st:
        raise SystemExit(f"FAIL: unknown external stack {stack!r}")
    carriers = st.get("carriers") or ["node-a"]
    proj = st.get("project_name") or f"fluid-{stack}"
    cfile = st.get("compose_file") or "docker-compose.yml"
    print(
        f"""include:
  - project: 'kpihx-labs/skills/fluid'
    file: '/assets/ci-templates/docker-compose.yml'

variables:
  CI_RUNNER_TAG: "{carriers[0]}"
  FLUID_CARRIERS: "{','.join(carriers)}"
  FLUID_STACK: "{stack}"
  COMPOSE_PROJECT: "{proj}"
  COMPOSE_FILE: "{cfile}"
"""
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ci_tool.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_val = sub.add_parser("validate")
    p_val.add_argument("stack", nargs="?", default=None)
    p_ren = sub.add_parser("render")
    p_ren.add_argument("stack")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        return cmd_list()
    if args.cmd == "validate":
        return cmd_validate(args.stack)
    if args.cmd == "render":
        return cmd_render(args.stack)
    return 2


if __name__ == "__main__":
    sys.exit(main())
