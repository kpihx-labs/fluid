#!/usr/bin/env python3
"""Fluid CI — validate / render / list CI contracts for stacks.

Reads stacks.jsonc ``ci`` blocks + assets/ci-templates/*.yml.
Does not touch app repos (Stockline / Sapient) — skill-side only.
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, ensure_import_path  # noqa: E402

ensure_import_path()

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

STACKS_FILE = ROOT / "assets" / "stacks.jsonc"
INFRAS_FILE = ROOT / "assets" / "infras.json"
TEMPLATES_DIR = ROOT / "assets" / "ci-templates"


def load_jsonc(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(f"FAIL: missing config {path}")
    text = re.sub(r"(?m)^[ \t]*//.*\n?", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def expand_home(path: str) -> str:
    return path.replace("$HOME", str(Path.home())).replace("${HOME}", str(Path.home()))


def stacks_with_ci(stacks: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name, st in (stacks.get("stacks") or {}).items():
        ci = st.get("ci")
        if isinstance(ci, dict) and ci:
            out[name] = st
    return out


def resolve_template(ci: dict) -> Path:
    rel = str(ci.get("template") or "").strip()
    if not rel:
        raise SystemExit("FAIL: ci.template required")
    # Allow "ci-templates/…" or "assets/ci-templates/…"
    if rel.startswith("assets/"):
        path = ROOT / rel
    else:
        path = ROOT / "assets" / rel
    return path


def validate_stack(name: str, st: dict, infra_keys: set[str]) -> list[str]:
    """Return list of error strings (empty = OK)."""
    errs: list[str] = []
    ci = st.get("ci")
    if not isinstance(ci, dict):
        return [f"{name}: missing ci object"]

    fluid_stack = str(ci.get("fluid_stack") or "").strip()
    if not fluid_stack:
        errs.append(f"{name}: ci.fluid_stack required")
    elif fluid_stack != name:
        errs.append(
            f"{name}: ci.fluid_stack={fluid_stack!r} must equal stack key {name!r}"
        )

    default_infra = str(ci.get("default_infra") or "").strip()
    if not default_infra:
        errs.append(f"{name}: ci.default_infra required")
    elif default_infra not in infra_keys:
        errs.append(
            f"{name}: ci.default_infra={default_infra!r} not in infras.json"
        )
    else:
        carriers = [str(c) for c in (st.get("carriers") or [])]
        if default_infra not in carriers:
            errs.append(
                f"{name}: ci.default_infra={default_infra!r} not in carriers {carriers}"
            )

    try:
        tmpl = resolve_template(ci)
    except SystemExit as e:
        errs.append(str(e))
        tmpl = None
    if tmpl is not None:
        if not tmpl.is_file():
            errs.append(f"{name}: ci template missing: {tmpl}")
        else:
            body = tmpl.read_text(encoding="utf-8")
            if "CI_RUNNER_TAG" not in body:
                errs.append(f"{name}: template must reference CI_RUNNER_TAG")
            if not re.search(r"(?m)^fluid:\s*$", body):
                errs.append(f"{name}: template must include job 'fluid'")
            # No hard-coded banned shared pool — tags must use variable
            if re.search(r"(?m)^\s*tags:\s*\n\s*-\s+[a-z0-9-]+\s*$", body):
                # Allow only if it's clearly a variable line nearby; hard fail on literal-only
                if "$CI_RUNNER_TAG" not in body and "${CI_RUNNER_TAG}" not in body:
                    errs.append(f"{name}: template tags must use $CI_RUNNER_TAG")

    compose_dir = str(st.get("compose_dir") or "").strip()
    compose_file = str(st.get("compose_file") or "compose.yaml").strip()
    project = str(st.get("project_name") or "").strip()
    if not compose_dir:
        errs.append(f"{name}: compose_dir required for CI deploy path")
    if not project:
        errs.append(f"{name}: project_name required for CI compose project")
    if compose_dir:
        expanded = Path(expand_home(compose_dir))
        # Under skill tree, $HOME/.agents/... may resolve; also accept relative assets/
        skill_compose = None
        if "assets/compose/" in compose_dir.replace("\\", "/"):
            tail = compose_dir.split("assets/compose/", 1)[-1]
            skill_compose = ROOT / "assets" / "compose" / tail
        check_paths = [p for p in (expanded, skill_compose) if p is not None]
        found = False
        for base in check_paths:
            if (base / compose_file).is_file():
                found = True
                break
        if not found:
            errs.append(
                f"{name}: deploy compose not found "
                f"(compose_dir={compose_dir!r} file={compose_file!r})"
            )

    # Optional ci.compose_project should match project_name when set
    ci_proj = str(ci.get("compose_project") or "").strip()
    if ci_proj and project and ci_proj != project:
        errs.append(
            f"{name}: ci.compose_project={ci_proj!r} != project_name={project!r}"
        )

    return errs


def cmd_list() -> int:
    stacks = load_jsonc(STACKS_FILE)
    infra = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    keys = set((infra.get("infras") or {}).keys())
    rows = []
    for name, st in stacks_with_ci(stacks).items():
        ci = st["ci"]
        errs = validate_stack(name, st, keys)
        rows.append(
            {
                "stack": name,
                "fluid_stack": ci.get("fluid_stack"),
                "default_infra": ci.get("default_infra"),
                "template": ci.get("template"),
                "compose_project": ci.get("compose_project") or st.get("project_name"),
                "ok": not errs,
                "errors": errs,
            }
        )
    print(json.dumps({"ci_stacks": rows}, indent=2))
    return 0 if all(r["ok"] for r in rows) and rows else (0 if rows else 1)


def cmd_validate(stack: str | None) -> int:
    stacks = load_jsonc(STACKS_FILE)
    infra = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    keys = set((infra.get("infras") or {}).keys())
    targets: dict[str, dict]
    if stack:
        st = (stacks.get("stacks") or {}).get(stack)
        if not st:
            raise SystemExit(f"FAIL: unknown stack {stack!r}")
        targets = {stack: st}
    else:
        targets = stacks_with_ci(stacks)
        if not targets:
            raise SystemExit("FAIL: no stacks with ci{} in stacks.jsonc")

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


def cmd_render(stack: str, infra: str | None) -> int:
    stacks = load_jsonc(STACKS_FILE)
    st = (stacks.get("stacks") or {}).get(stack)
    if not st:
        raise SystemExit(f"FAIL: unknown stack {stack!r}")
    ci = st.get("ci")
    if not isinstance(ci, dict):
        raise SystemExit(f"FAIL: stack {stack!r} has no ci block")
    tag = (infra or str(ci.get("default_infra") or "")).strip()
    if not tag:
        raise SystemExit("FAIL: need --infra or ci.default_infra")
    tmpl = resolve_template(ci)
    project = str(ci.get("compose_project") or st.get("project_name") or "")
    fluid_stack = str(ci.get("fluid_stack") or stack)
    snippet = f"""# Include in app repo .gitlab-ci.yml (do not copy the whole template):
include:
  - project: 'kpihx-labs/skills/fluid'
    file: '/assets/ci-templates/docker-compose.yml'

variables:
  CI_RUNNER_TAG: "{tag}"
  FLUID_STACK: "{fluid_stack}"
  COMPOSE_PROJECT: "{project}"
  COMPOSE_FILE: "{st.get('compose_file') or 'compose.yaml'}"
  # COMPOSE_DIR: set in the job workspace to the app/Fluid compose path
"""
    print(snippet)
    print(f"# template path: {tmpl}", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="ci_tool.py")
    ap.add_argument(
        "action",
        nargs="?",
        default="validate",
        choices=["validate", "list", "render"],
    )
    ap.add_argument("stack", nargs="?", default=None)
    ap.add_argument("--infra", default=None, help="Override tag for render")
    args = ap.parse_args()

    if args.action == "list":
        return cmd_list()
    if args.action == "render":
        if not args.stack:
            raise SystemExit("usage: ci_tool.py render <stack> [--infra KEY]")
        return cmd_render(args.stack, args.infra)
    # validate [stack]
    return cmd_validate(args.stack)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: ci_tool unhandled: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
