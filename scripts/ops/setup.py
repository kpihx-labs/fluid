#!/usr/bin/env python3
"""Fluid setup — sole installer for systemd --user timers + Syncthing + runner register.

Source of truth: assets/fluid.jsonc + stacks.jsonc + infras.json (+ .env loaded by callers).
Missing required keys → fail closed (no invented defaults).

Idempotent. Soft-skip when systemctl --user is unavailable (e.g. inside container).
GitLab runner: scripts/ops/runner-register.py (tag = infras.json identity).
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, SCRIPTS, ensure_import_path  # noqa: E402

ensure_import_path()


import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SYSTEMD_SRC = ROOT / "assets" / "systemd"
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
ENV_FILE = ROOT / "assets" / ".env"

try:
    import fluid_logging as fluidlog
except ImportError:  # pragma: no cover
    fluidlog = None  # type: ignore


def _log(level: str, msg: str) -> None:
    if fluidlog is None:
        print(msg, file=sys.stderr if level in ("error", "warning") else sys.stdout)
        return
    getattr(fluidlog, level, fluidlog.info)(msg)


def load_jsonc(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(f"FAIL: missing config {path}")
    text = re.sub(r"(?m)^[ \t]*//.*\n", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def require(obj: dict, dotted: str) -> Any:
    """Return nested key or exit with clear message (no invented defaults)."""
    cur: Any = obj
    parts = dotted.split(".")
    for i, part in enumerate(parts):
        if not isinstance(cur, dict) or part not in cur:
            path = ".".join(parts[: i + 1])
            raise SystemExit(
                f"FAIL: missing required key '{path}' in assets/fluid.jsonc "
                f"(setup refuses to invent defaults)"
            )
        cur = cur[part]
    if cur is None or cur == "":
        raise SystemExit(f"FAIL: assets/fluid.jsonc key '{dotted}' is empty")
    return cur


def systemctl_user(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def user_systemd_ok() -> bool:
    if shutil.which("systemctl") is None:
        return False
    return systemctl_user("show-environment").returncode == 0


def write_unit(name: str, body: str) -> Path:
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    path = UNIT_DIR / name
    path.write_text(body, encoding="utf-8")
    return path


def copy_service(name: str) -> Path:
    src = SYSTEMD_SRC / name
    if not src.is_file():
        raise SystemExit(f"FAIL: missing unit template {src}")
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    dst = UNIT_DIR / name
    shutil.copy2(src, dst)
    return dst


def timer_body(
    *,
    description: str,
    on_boot: str,
    on_active: str,
    accuracy: str,
    unit: str,
) -> str:
    return f"""[Unit]
Description={description}

[Timer]
OnBootSec={on_boot}
OnUnitActiveSec={on_active}
AccuracySec={accuracy}
Persistent=true
Unit={unit}

[Install]
WantedBy=timers.target
"""


def snapshot_stacks(stacks: dict) -> list[str]:
    out: list[str] = []
    order = stacks.get("order")
    if not isinstance(order, list) or not order:
        raise SystemExit("FAIL: stacks.jsonc missing non-empty 'order'")
    for name in order:
        st = (stacks.get("stacks") or {}).get(name) or {}
        placement = st.get("placement")
        if placement is None:
            raise SystemExit(f"FAIL: stacks.jsonc stacks.{name}.placement required")
        if placement == "replicated":
            continue
        rep = st.get("replication")
        if rep is None:
            # Absent replication ⇒ snapshot mode (documented contract in AGENTS)
            mode = "snapshot"
        else:
            mode = str(rep.get("mode") or "")
            if not mode:
                raise SystemExit(
                    f"FAIL: stacks.jsonc stacks.{name}.replication.mode required when replication set"
                )
        if mode == "snapshot":
            out.append(name)
    return out


def continuous_needed(stacks: dict) -> bool:
    for name, st in (stacks.get("stacks") or {}).items():
        rep = st.get("replication") or {}
        if str(rep.get("mode") or "") == "continuous":
            if not rep.get("data_path"):
                raise SystemExit(
                    f"FAIL: stacks.jsonc stacks.{name}.replication.data_path required for continuous"
                )
            return True
    return False


def build_plan(cfg: dict, stacks: dict, infra: dict) -> dict[str, Any]:
    if not (infra.get("infras") or {}):
        raise SystemExit("FAIL: infras.json has no infras entries")

    watch_sec = int(require(cfg, "sync.watch_sec"))
    cont_sec = int(require(cfg, "continuous.resync_interval_sec"))
    snap_sec = int(require(cfg, "snapshot.interval_sec"))
    bak_sec = int(require(cfg, "backup.interval_sec"))
    require(cfg, "snapshot.root")
    require(cfg, "snapshot.keep")
    require(cfg, "continuous.config_dir")
    require(cfg, "continuous.status_dir")
    require(cfg, "continuous.data_root")
    require(cfg, "continuous.gui_addr")
    require(cfg, "continuous.listen_addr")
    require(cfg, "backup.dir")
    require(cfg, "backup.enabled")
    require(cfg, "backup.keep")

    # Timer boot/accuracy — required under setup.* (no hardcoding in scripts)
    watch_boot = str(require(cfg, "setup.watch_on_boot"))
    watch_acc = str(require(cfg, "setup.watch_accuracy"))
    cont_boot = str(require(cfg, "setup.continuous_on_boot"))
    cont_acc = str(require(cfg, "setup.continuous_accuracy"))
    snap_boot = str(require(cfg, "setup.snapshot_on_boot"))
    snap_acc = str(require(cfg, "setup.snapshot_accuracy"))
    bak_boot = str(require(cfg, "setup.backup_on_boot"))
    bak_acc = str(require(cfg, "setup.backup_accuracy"))

    if watch_sec < 1:
        raise SystemExit("FAIL: sync.watch_sec must be >= 1")
    if cont_sec < 10:
        raise SystemExit("FAIL: continuous.resync_interval_sec must be >= 10")
    if snap_sec < 60:
        raise SystemExit("FAIL: snapshot.interval_sec must be >= 60")
    if bak_sec < 60:
        raise SystemExit("FAIL: backup.interval_sec must be >= 60")

    snaps = snapshot_stacks(stacks)
    need_st = continuous_needed(stacks)

    return {
        "watch_sec": watch_sec,
        "continuous_sec": cont_sec,
        "snapshot_sec": snap_sec,
        "backup_sec": bak_sec,
        "watch_on_boot": watch_boot,
        "watch_accuracy": watch_acc,
        "continuous_on_boot": cont_boot,
        "continuous_accuracy": cont_acc,
        "snapshot_on_boot": snap_boot,
        "snapshot_accuracy": snap_acc,
        "backup_on_boot": bak_boot,
        "backup_accuracy": bak_acc,
        "snapshot_stacks": snaps,
        "syncthing": need_st,
        "env_file": str(ENV_FILE),
        "env_present": ENV_FILE.is_file(),
    }


def run_runner_register(*, dry_run: bool, skip: bool) -> str:
    """Sole path for GitLab runner registration during setup."""
    if skip:
        return "SKIP runner register (--skip-runner)"
    argv = [
        sys.executable,
        str(ROOT / "scripts" / "ops" / "runner-register.py"),
        "register",
    ]
    if dry_run:
        argv.append("--dry-run")
    r = subprocess.run(argv, check=False, capture_output=True, text=True)
    tail = ((r.stdout or "") + (r.stderr or "")).strip().replace("\n", " ")[:240]
    return f"runner-register rc={r.returncode} {tail}"


def apply_plan(
    cfg: dict,
    plan: dict[str, Any],
    *,
    dry_run: bool,
    skip_syncthing: bool,
    skip_backup: bool,
    skip_runner: bool,
) -> list[str]:
    actions: list[str] = []

    def act(msg: str) -> None:
        actions.append(msg)
        print(f"{'DRY ' if dry_run else ''}→ {msg}")

    if not user_systemd_ok():
        act("SKIP systemctl --user unavailable (ok inside container)")
        if plan["syncthing"] and not skip_syncthing and not dry_run:
            # Still try Syncthing via docker without user systemd
            r = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "ops" / "ensure-syncthing.py")],
                check=False,
                capture_output=True,
                text=True,
            )
            act(f"ensure-syncthing rc={r.returncode} {(r.stdout or '').strip()[:160]}")
        act(run_runner_register(dry_run=dry_run, skip=skip_runner))
        return actions

    # --- watch ---
    act(
        f"install fluid-watch.timer OnUnitActiveSec={plan['watch_sec']}s "
        f"OnBootSec={plan['watch_on_boot']}"
    )
    if not dry_run:
        copy_service("fluid-watch.service")
        write_unit(
            "fluid-watch.timer",
            timer_body(
                description=f"Timer: Fluid orphan watch every {plan['watch_sec']}s (sync.watch_sec)",
                on_boot=plan["watch_on_boot"],
                on_active=f"{plan['watch_sec']}s",
                accuracy=plan["watch_accuracy"],
                unit="fluid-watch.service",
            ),
        )

    # --- continuous ---
    act(
        f"install fluid-continuous.timer OnUnitActiveSec={plan['continuous_sec']}s "
        f"OnBootSec={plan['continuous_on_boot']}"
    )
    if not dry_run:
        copy_service("fluid-continuous.service")
        write_unit(
            "fluid-continuous.timer",
            timer_body(
                description=(
                    f"Timer: Fluid continuous Syncthing reconcile every {plan['continuous_sec']}s"
                ),
                on_boot=plan["continuous_on_boot"],
                on_active=f"{plan['continuous_sec']}s",
                accuracy=plan["continuous_accuracy"],
                unit="fluid-continuous.service",
            ),
        )

    # --- snapshot@ ---
    act(
        f"install fluid-snapshot@.timer OnUnitActiveSec={plan['snapshot_sec']}s "
        f"stacks={plan['snapshot_stacks']}"
    )
    if not dry_run:
        copy_service("fluid-snapshot@.service")
        write_unit(
            "fluid-snapshot@.timer",
            timer_body(
                description=(
                    f"Timer: Fluid snapshot push for stack %i ({plan['snapshot_sec']}s)"
                ),
                on_boot=plan["snapshot_on_boot"],
                on_active=f"{plan['snapshot_sec']}s",
                accuracy=plan["snapshot_accuracy"],
                unit="fluid-snapshot@%i.service",
            ),
        )

    # --- backup ---
    if skip_backup:
        act("SKIP fluid-backup.timer (--skip-backup)")
    else:
        act(
            f"install fluid-backup.timer OnUnitActiveSec={plan['backup_sec']}s "
            f"OnBootSec={plan['backup_on_boot']}"
        )
        if not dry_run:
            copy_service("fluid-backup.service")
            # Rewrite ExecStart path to this skill root (template may use %h)
            svc = (SYSTEMD_SRC / "fluid-backup.service").read_text(encoding="utf-8")
            svc = svc.replace(
                "%h/.agents/skills/fluid/scripts/cli/fluid.sh",
                f"{ROOT}/scripts/cli/fluid.sh",
            )
            # If template already absolute-ish, still force Environment
            if "ExecStart=" in svc:
                lines = []
                for line in svc.splitlines():
                    if line.startswith("ExecStart="):
                        lines.append(f"ExecStart={ROOT}/scripts/cli/fluid.sh backup all")
                    elif line.startswith("Environment=FLUID_ROOT="):
                        lines.append(f"Environment=FLUID_ROOT={ROOT}")
                    else:
                        lines.append(line)
                svc = "\n".join(lines) + "\n"
            write_unit("fluid-backup.service", svc)
            write_unit(
                "fluid-backup.timer",
                timer_body(
                    description=(
                        f"Timer: Fluid backup every {plan['backup_sec']}s "
                        f"(backup.interval_sec)"
                    ),
                    on_boot=plan["backup_on_boot"],
                    on_active=f"{plan['backup_sec']}s",
                    accuracy=plan["backup_accuracy"],
                    unit="fluid-backup.service",
                ),
            )

    if dry_run:
        act("DRY-RUN: no daemon-reload / enable / syncthing")
        act(run_runner_register(dry_run=True, skip=skip_runner))
        return actions

    systemctl_user("daemon-reload")
    for unit in ("fluid-watch.timer", "fluid-continuous.timer"):
        r = systemctl_user("enable", "--now", unit)
        act(f"enable --now {unit} rc={r.returncode}")
    for name in plan["snapshot_stacks"]:
        unit = f"fluid-snapshot@{name}.timer"
        r = systemctl_user("enable", "--now", unit)
        act(f"enable --now {unit} rc={r.returncode}")
    if not skip_backup:
        r = systemctl_user("enable", "--now", "fluid-backup.timer")
        act(f"enable --now fluid-backup.timer rc={r.returncode}")

    # Syncthing once
    if skip_syncthing:
        act("SKIP syncthing (--skip-syncthing)")
    elif not plan["syncthing"]:
        act("SKIP syncthing (no continuous stacks in stacks.jsonc)")
    else:
        r = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "ops" / "ensure-syncthing.py")],
            check=False,
            capture_output=True,
            text=True,
        )
        act(
            f"ensure-syncthing once rc={r.returncode} "
            f"{(r.stdout or r.stderr or '').strip()[:200]}"
        )
        if r.returncode != 0:
            raise SystemExit(
                "FAIL: setup syncthing failed — continuous stacks need a running daemon"
            )

    # GitLab runner register (tag = infras.json identity) — soft-skip if no token / no binary
    act(run_runner_register(dry_run=False, skip=skip_runner))

    return actions


def cmd_status() -> int:
    rows = []
    for pattern in (
        "fluid-watch.timer",
        "fluid-continuous.timer",
        "fluid-backup.timer",
    ):
        en = systemctl_user("is-enabled", pattern).stdout.strip()
        ac = systemctl_user("is-active", pattern).stdout.strip()
        rows.append({"unit": pattern, "enabled": en, "active": ac})
    # snapshot instances
    r = systemctl_user("list-timers", "--all", "fluid-snapshot@*")
    print(json.dumps({"timers": rows, "snapshot_list": (r.stdout or "")[:800]}, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="setup.py")
    ap.add_argument(
        "action",
        nargs="?",
        default="install",
        choices=["install", "status", "runner"],
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-syncthing", action="store_true")
    ap.add_argument("--skip-backup", action="store_true")
    ap.add_argument("--skip-runner", action="store_true")
    args = ap.parse_args()

    if fluidlog:
        fluidlog.session_start("setup.py", sys.argv[1:])

    if args.action == "status":
        rc = cmd_status()
        if fluidlog:
            fluidlog.session_end(rc)
        return rc

    if args.action == "runner":
        # Sub-action: only GitLab runner register (same code path as install)
        msg = run_runner_register(dry_run=args.dry_run, skip=False)
        print(json.dumps({"ok": True, "actions": [msg]}, indent=2))
        if fluidlog:
            fluidlog.session_end(0 if "rc=1" not in msg else 1)
        return 1 if "rc=1" in msg and not args.dry_run else 0

    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    stacks = load_jsonc(ROOT / "assets" / "stacks.jsonc")
    infra = load_jsonc(ROOT / "assets" / "infras.json")
    if not ENV_FILE.is_file():
        raise SystemExit(
            f"FAIL: missing {ENV_FILE} — copy assets/.env.example before setup"
        )

    plan = build_plan(cfg, stacks, infra)
    print(json.dumps({"plan": plan, "dry_run": args.dry_run}, indent=2))
    actions = apply_plan(
        cfg,
        plan,
        dry_run=args.dry_run,
        skip_syncthing=args.skip_syncthing,
        skip_backup=args.skip_backup,
        skip_runner=args.skip_runner,
    )
    print(json.dumps({"ok": True, "actions": actions}, indent=2))
    if fluidlog:
        fluidlog.notice("setup done dry_run=%s n_actions=%s", args.dry_run, len(actions))
        fluidlog.session_end(0)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: setup unhandled: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
