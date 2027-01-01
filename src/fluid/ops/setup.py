#!/usr/bin/env python3
"""Fluid setup — sole installer for systemd --user timers + Syncthing.

Source of truth: assets/fluid.jsonc + stacks.jsonc + infras.json (+ .env loaded by callers).
Missing required keys → fail closed (no invented defaults).

Idempotent. Soft-skip when systemctl --user is unavailable (e.g. inside container).
GitLab runner register is manual (UI Create group runner + gitlab-runner register) —
see references/deploy-on-infra.md §6. Not part of setup.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

from fluid.core import logging as fluidlog
from fluid.core.paths import ENV_FILE, ROOT, fluid_config_path, infras_path, load_all_stacks

SYSTEMD_SRC = ROOT / "assets" / "systemd"
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"

# Low-priority scheduling for background units (static templates + rendered units stay aligned).
LOW_PRIORITY_SETTINGS: dict[str, list[str]] = {
    "fluid-snapshot@.service": [
        "Nice=19",
        "IOSchedulingClass=idle",
        "CPUWeight=10",
        "IOWeight=10",
    ],
    "fluid-backup.service": [
        "Nice=19",
        "IOSchedulingClass=idle",
        "CPUWeight=10",
        "IOWeight=10",
    ],
    "fluid-watch.service": [
        "Nice=10",
        "CPUWeight=20",
        "IOWeight=20",
    ],
}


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


def _inject_section_settings(
    lines: list[str], section: str, settings: list[str]
) -> list[str]:
    """Add missing key=value lines into an existing unit section (additive, idempotent)."""
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{section}]"), None)
    if start is None:
        return [f"[{section}]", *settings, "", *lines]
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")),
        len(lines),
    )
    section_lines = lines[start + 1 : end]
    inject = [
        setting
        for setting in settings
        if not any(
            re.match(rf"^[ \t]*{re.escape(setting.split('=', 1)[0])}[ \t]*=", ln)
            for ln in section_lines
        )
    ]
    if not inject:
        return lines
    return [*lines[: start + 1], *inject, *lines[start + 1 :]]


def with_low_priority_settings(name: str, body: str) -> str:
    """Inject the low-priority directives for `name` into [Service], idempotently.

    Returns `body` unchanged when every directive is already present, so static
    templates that ship the settings stay byte-identical after rendering.
    """
    settings = LOW_PRIORITY_SETTINGS.get(name)
    if not settings:
        return body
    lines = body.splitlines()
    patched = _inject_section_settings(lines, "Service", settings)
    if patched == lines:
        return body
    out = "\n".join(patched)
    return out if out.endswith("\n") else out + "\n"


def _set_section_settings(
    lines: list[str], section: str, settings: list[str]
) -> list[str]:
    """Replace (or add) key=value lines in-place in a unit section, idempotently."""
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{section}]"), None)
    if start is None:
        return [f"[{section}]", *settings, "", *lines]
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")),
        len(lines),
    )
    by_key = {setting.split("=", 1)[0]: setting for setting in settings}
    seen: set[str] = set()
    section_lines: list[str] = []
    for ln in lines[start + 1 : end]:
        match = re.match(r"^[ \t]*([A-Za-z0-9_.-]+)[ \t]*=", ln)
        key = match.group(1) if match else None
        if key in by_key:
            if key not in seen:
                section_lines.append(by_key[key])
                seen.add(key)
            continue
        section_lines.append(ln)
    for key, setting in by_key.items():
        if key not in seen:
            section_lines.append(setting)
    return [*lines[: start + 1], *section_lines, *lines[end:]]


def derived_start_limit_burst(
    cfg: dict,
    trigger_interval_sec: int,
    *,
    window_sec: int | None = None,
) -> int:
    """Burst for a timer-driven oneshot derived from its firing rate, not a fixed magic number.

    Systemd counts every timer activation toward StartLimitBurst regardless of exit
    code. In one StartLimitIntervalSec window a healthy timer fires
    `ceil(window_sec / trigger_interval_sec)` times; adding the configured margin
    keeps healthy high-frequency runs below the limit while the configured floor
    (`setup.restart_burst`) still bounds genuine low-frequency restart storms.
    """
    interval = int(window_sec if window_sec is not None else require(cfg, "setup.restart_interval_sec"))
    if trigger_interval_sec <= 0 or interval <= 0:
        raise SystemExit("FAIL: start-limit derivation requires positive intervals")
    floor = int(require(cfg, "setup.restart_burst"))
    margin = int(require(cfg, "setup.restart_burst_margin"))
    return max(floor, math.ceil(interval / trigger_interval_sec) + margin)


def with_restart_policy(
    body: str,
    restart_sec: str = "5s",
    *,
    burst: int | None = None,
    interval_sec: int | None = None,
    trigger_interval_sec: int | None = None,
    cfg: dict | None = None,
) -> str:
    """Ensure a oneshot service can recover from transient failures without manual reset.

    A failed oneshot otherwise leaves its monotonic timer `active (elapsed)` with
    no next elapse once `OnBootSec` has passed. StartLimit* bounds permanent
    failures so they cannot loop every RestartSec forever, while healthy timer
    activations are accounted for via `derived_start_limit_burst`. Idempotent, additive.
    """
    config = cfg if cfg is not None else load_jsonc(fluid_config_path())
    limit_interval = int(
        interval_sec if interval_sec is not None else require(config, "setup.restart_interval_sec")
    )
    if burst is not None:
        limit_burst = int(burst)
    elif trigger_interval_sec is not None:
        limit_burst = derived_start_limit_burst(
            config, trigger_interval_sec, window_sec=limit_interval
        )
    else:
        limit_burst = int(require(config, "setup.restart_burst"))
    lines = body.splitlines()
    if not any(ln.strip() == "[Service]" for ln in lines):
        return body
    lines = _set_section_settings(
        lines,
        "Unit",
        [
            f"StartLimitBurst={limit_burst}",
            f"StartLimitIntervalSec={limit_interval}",
        ],
    )
    lines = _inject_section_settings(
        lines,
        "Service",
        ["Restart=on-failure", f"RestartSec={restart_sec}"],
    )
    out = "\n".join(lines)
    return out if out.endswith("\n") else out + "\n"


def copy_service(
    name: str,
    *,
    cfg: dict | None = None,
    trigger_interval_sec: int | None = None,
    root_env: bool = False,
) -> Path:
    src = SYSTEMD_SRC / name
    if not src.is_file():
        raise SystemExit(f"FAIL: missing unit template {src}")
    body = src.read_text(encoding="utf-8")
    if root_env:
        # Static templates keep portable defaults; the sole installer resolves
        # FLUID_ROOT from the actual checkout so daemons never use a stale path.
        body = "\n".join(
            f"Environment=FLUID_ROOT={ROOT}" if ln.startswith("Environment=FLUID_ROOT=") else ln
            for ln in body.splitlines()
        ) + "\n"
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    dst = UNIT_DIR / name
    dst.write_text(
        with_low_priority_settings(
            name,
            with_restart_policy(
                body,
                cfg=cfg,
                trigger_interval_sec=trigger_interval_sec,
            ),
        ),
        encoding="utf-8",
    )
    return dst


def timer_body(
    *,
    description: str,
    on_boot: str,
    on_active: str,
    accuracy: str,
    unit: str,
    randomized_delay: str = "",
    persistent: bool = False,
) -> str:
    # OnUnitInactiveSec (not OnUnitActiveSec) re-arms from the service's last
    # deactivation, so a user-manager restart never leaves the timer `elapsed`
    # with no next trigger when OnBootSec is already in the past.
    # Persistent= only applies to OnCalendar timers; on monotonic timers it is
    # silently ignored and masks the real re-arm contract.
    extra = f"RandomizedDelaySec={randomized_delay}\n" if randomized_delay else ""
    extra += "Persistent=true\n" if persistent else ""
    return f"""[Unit]
Description={description}

[Timer]
OnBootSec={on_boot}
OnUnitInactiveSec={on_active}
AccuracySec={accuracy}
{extra}Unit={unit}

[Install]
WantedBy=timers.target
"""


def snapshot_stacks(stacks: dict) -> list[str]:
    """Effective snapshot stack set: internal `order` + CI-registered external stacks."""
    out: list[str] = []
    order = stacks.get("order")
    if not isinstance(order, list) or not order:
        raise SystemExit("FAIL: stacks.jsonc missing non-empty 'order'")
    all_stacks = stacks.get("stacks") or {}
    names = list(order) + [n for n in all_stacks if n not in order]
    for name in names:
        st = all_stacks.get(name) or {}
        placement = st.get("placement")
        if placement is None and name in order:
            raise SystemExit(f"FAIL: stacks.jsonc stacks.{name}.placement required")
        if (placement or "single-writer") == "replicated":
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


SNAPSHOT_UNIT_RE = re.compile(
    r"^fluid-snapshot@(?P<instance>[^.\s/]+)\.(?P<suffix>timer|service)$"
)


def snapshot_instances(*outputs: str, suffix: str) -> set[str]:
    """Extract instance names from `systemctl ... fluid-snapshot@*` listings.

    Tokens are exact unit names. The uninstantiated template (`fluid-snapshot@.service`
    / `.timer`, empty instance) is deliberately not returned.
    """
    found: set[str] = set()
    for output in outputs:
        for line in (output or "").splitlines():
            for token in line.split():
                match = SNAPSHOT_UNIT_RE.fullmatch(token)
                if match and match.group("suffix") == suffix:
                    found.add(match.group("instance"))
    return found


def stale_snapshot_instances(
    wanted: Iterable[str],
    *,
    timer_outputs: Iterable[str] = (),
    service_outputs: Iterable[str] = (),
    unit_dir: Path = UNIT_DIR,
) -> tuple[list[str], list[str]]:
    """Return (stale timers, stale services) instance names, sorted.

    `wanted` comes from the effective stack manifest (stacks.jsonc merged with
    external-stacks.jsonc). Any fluid-snapshot@<stack> unit outside that set is
    debris from a removed/renamed stack (ACID: no leftovers).
    """
    wanted_set = set(wanted)
    timers = set().union(
        *(snapshot_instances(out, suffix="timer") for out in timer_outputs)
    ) if timer_outputs else set()
    services = set().union(
        *(snapshot_instances(out, suffix="service") for out in service_outputs)
    ) if service_outputs else set()
    # Catch on-disk instance unit files that systemd has not loaded (e.g. failed
    # leftovers from a previous setup). Templates never match: empty instance.
    if unit_dir.is_dir():
        for path in unit_dir.glob("fluid-snapshot@*"):
            match = SNAPSHOT_UNIT_RE.fullmatch(path.name)
            if match:
                (timers if match.group("suffix") == "timer" else services).add(
                    match.group("instance")
                )
    return sorted(timers - wanted_set), sorted(services - wanted_set)


def prune_stale_snapshot_units(
    wanted: Iterable[str], *, reset_failed: bool = False
) -> list[str]:
    """Disable and remove fluid-snapshot@* instances outside the effective manifest.

    Idempotent; called by `setup install` and by `watch` so removing a stack from
    stacks.jsonc / external-stacks.jsonc cleans its timer without a manual setup.
    """
    if not user_systemd_ok():
        return []
    listed_timers = systemctl_user(
        "list-unit-files", "fluid-snapshot@*.timer", "--no-legend"
    ).stdout
    active_timers = systemctl_user(
        "list-timers", "fluid-snapshot@*.timer", "--all", "--no-legend"
    ).stdout
    listed_services = systemctl_user(
        "list-unit-files", "fluid-snapshot@*.service", "--no-legend"
    ).stdout
    active_services = systemctl_user(
        "list-units", "fluid-snapshot@*.service", "--all", "--no-legend"
    ).stdout
    stale_timers, stale_services = stale_snapshot_instances(
        set(wanted),
        timer_outputs=(listed_timers, active_timers),
        service_outputs=(listed_services, active_services),
    )
    for name in stale_timers:
        unit = f"fluid-snapshot@{name}.timer"
        r = systemctl_user("disable", "--now", unit)
        _log("info", f"prune stale {unit} rc={r.returncode}")
    for name in stale_services:
        unit = f"fluid-snapshot@{name}.service"
        r = systemctl_user("stop", unit)
        _log("info", f"stop stale {unit} rc={r.returncode}")
        r = systemctl_user("disable", unit)
        _log("info", f"prune stale {unit} rc={r.returncode}")
    for name in sorted(set(stale_timers) | set(stale_services)):
        for suffix in ("timer", "service"):
            path = UNIT_DIR / f"fluid-snapshot@{name}.{suffix}"
            if path.is_file() and not path.is_symlink():
                path.unlink()
                _log("info", f"remove stale unit file {path.name}")
    if stale_timers or stale_services:
        systemctl_user("daemon-reload")
    if reset_failed:
        r = systemctl_user("reset-failed", "fluid-snapshot@*")
        _log("info", f"reset-failed fluid-snapshot@* rc={r.returncode}")
    return sorted(set(stale_timers) | set(stale_services))


def reconcile_snapshot_units(wanted: Iterable[str]) -> tuple[list[str], list[str]]:
    """Bidirectional reconciliation for fluid-snapshot@* timers: prune stale AND enable missing.

    Ensures stateful external stacks registered via CI/CD automatically receive their
    periodic snapshot timer without requiring a manual `fluid setup install`.
    """
    wanted_list = sorted(set(wanted))
    pruned = prune_stale_snapshot_units(wanted_list)
    if not user_systemd_ok():
        return pruned, []
    if not (UNIT_DIR / "fluid-snapshot@.timer").is_file() or not (UNIT_DIR / "fluid-snapshot@.service").is_file():
        return pruned, []

    listed = systemctl_user("list-unit-files", "fluid-snapshot@*.timer", "--no-legend").stdout
    active = systemctl_user("list-timers", "fluid-snapshot@*.timer", "--all", "--no-legend").stdout
    present = snapshot_instances(listed, active, suffix="timer")
    added: list[str] = []
    for name in wanted_list:
        if name in present:
            continue
        unit = f"fluid-snapshot@{name}.timer"
        r = systemctl_user("enable", "--now", unit)
        if r.returncode == 0:
            _log("info", f"auto-enabled {unit}")
            added.append(name)
        else:
            _log("warning", f"auto-enable {unit} failed rc={r.returncode}")
    return pruned, added


_SYSTEMD_TIMESPAN_PART = re.compile(
    r"(\d+(?:\.\d+)?)\s*"
    r"(?:us|µs|ms|s|sec|min|m|h|hr|d|day|days|w|week|weeks|month|months|y|year|years)",
    re.IGNORECASE,
)
_SYSTEMD_TIMESPAN = re.compile(
    r"^(?:\s*\d+(?:\.\d+)?\s*"
    r"(?:us|µs|ms|s|sec|min|m|h|hr|d|day|days|w|week|weeks|month|months|y|year|years)\s*)+$",
    re.IGNORECASE,
)
_SYSTEMD_REALTIME = re.compile(
    r"^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?\d{4}-\d{2}-\d{2}"
    r"(?:\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\s+[A-Za-z]{1,5})?)?$"
)
_NO_NEXT_ELAPSE = frozenset({"", "0", "infinity", "n/a", "na", "none", "null", "false", "-"})


def _finite_next_elapse(value: str | None, *, realtime: bool) -> bool:
    """True only for a finite positive systemd next-elapse value (never a sentinel).

    systemd renders `*_USecMonotonic` as a timespan (e.g. `15s` or `infinity`)
    and `*_USecRealtime` as a formatted timestamp (or `infinity`); older versions
    emit raw microsecond integers. All of `""`, `"0"`, `"infinity"`, `"n/a"` and
    non-numeric/negative values mean there is NO next elapse.
    """
    if value is None:
        return False
    text = str(value).strip()
    if text.lower() in _NO_NEXT_ELAPSE:
        return False
    if _SYSTEMD_TIMESPAN.fullmatch(text):
        parts = _SYSTEMD_TIMESPAN_PART.findall(text)
        return sum(float(p) for p in parts) > 0
    try:
        numeric = float(text)
    except ValueError:
        return bool(realtime and _SYSTEMD_REALTIME.fullmatch(text))
    return math.isfinite(numeric) and numeric > 0


def timer_has_next(fields: dict[str, str]) -> bool:
    """A timer's next elapse may be realtime OR monotonic (OnUnitInactiveSec)."""
    return _finite_next_elapse(
        fields.get("NextElapseUSecRealtime"), realtime=True
    ) or _finite_next_elapse(fields.get("NextElapseUSecMonotonic"), realtime=False)


def timer_needs_rearm(timer: str) -> bool:
    """True when a timer is `elapsed` with no next elapse (user-manager restart)."""
    if not user_systemd_ok():
        return False
    out = systemctl_user(
        "show", timer,
        "-p", "SubState",
        "-p", "NextElapseUSecRealtime",
        "-p", "NextElapseUSecMonotonic",
    ).stdout
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return fields.get("SubState") == "elapsed" and not timer_has_next(fields)


def rearm_elapsed_timer(timer: str, service: str) -> bool:
    """Re-arm an elapsed timer without a next trigger; idempotent."""
    if not timer_needs_rearm(timer):
        return False
    systemctl_user("reset-failed", timer, service)
    r = systemctl_user("restart", timer)
    if r.returncode != 0:
        _log("warning", f"rearm {timer} failed rc={r.returncode}")
        return False
    if timer_needs_rearm(timer):
        # Legacy OnUnitActiveSec unit: one safe oneshot run arms the chain.
        r = systemctl_user("start", service)
        _log("warning", f"rearm {timer} via {service} rc={r.returncode}")
        return r.returncode == 0
    _log("info", f"rearm {timer} ok")
    return True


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
    snap_delay = str(require(cfg, "setup.snapshot_random_delay"))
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
        "snapshot_random_delay": snap_delay,
        "backup_on_boot": bak_boot,
        "backup_accuracy": bak_acc,
        "snapshot_stacks": snaps,
        "syncthing": need_st,
        "env_file": str(ENV_FILE),
        "env_present": ENV_FILE.is_file(),
    }


def apply_plan(
    cfg: dict,
    plan: dict[str, Any],
    *,
    dry_run: bool,
    skip_syncthing: bool,
    skip_backup: bool,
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
                [sys.executable, "-m", "fluid.ops.syncthing"],
                check=False,
                capture_output=True,
                text=True,
            )
            act(f"ensure-syncthing rc={r.returncode} {(r.stdout or '').strip()[:160]}")
        return actions

    # --- watch (persistent low-priority daemon; no 15s oneshot timer) ---
    act("install fluid-watch.service (daemon, low priority)")
    if not dry_run:
        copy_service(
            "fluid-watch.service",
            cfg=cfg,
            trigger_interval_sec=plan["watch_sec"],
            root_env=True,
        )

    # --- continuous ---
    act(
        f"install fluid-continuous.timer OnUnitInactiveSec={plan['continuous_sec']}s "
        f"OnBootSec={plan['continuous_on_boot']}"
    )
    if not dry_run:
        copy_service("fluid-continuous.service", cfg=cfg, trigger_interval_sec=plan["continuous_sec"])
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
        f"install fluid-snapshot@.timer OnUnitInactiveSec={plan['snapshot_sec']}s "
        f"stacks={plan['snapshot_stacks']}"
    )
    if not dry_run:
        copy_service("fluid-snapshot@.service", cfg=cfg, trigger_interval_sec=plan["snapshot_sec"])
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
                randomized_delay=plan["snapshot_random_delay"],
            ),
        )

    # --- backup ---
    if skip_backup:
        act("SKIP fluid-backup.timer (--skip-backup)")
    else:
        act(
            f"install fluid-backup.timer OnUnitInactiveSec={plan['backup_sec']}s "
            f"OnBootSec={plan['backup_on_boot']}"
        )
        if not dry_run:
            fluid_bin = shutil.which("fluid") or "%h/.local/bin/fluid"
            svc = (SYSTEMD_SRC / "fluid-backup.service").read_text(encoding="utf-8")
            if "ExecStart=" in svc:
                lines = []
                for line in svc.splitlines():
                    if line.startswith("ExecStart="):
                        lines.append(f"ExecStart={fluid_bin} backup all")
                    elif line.startswith("Environment=FLUID_ROOT="):
                        lines.append(f"Environment=FLUID_ROOT={ROOT}")
                    else:
                        lines.append(line)
                svc = "\n".join(lines) + "\n"
            write_unit(
                "fluid-backup.service",
                with_low_priority_settings(
                    "fluid-backup.service",
                    with_restart_policy(svc, cfg=cfg, trigger_interval_sec=plan["backup_sec"]),
                ),
            )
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

    # --- prepull (standby image pre-warm) ---
    act("install fluid-prepull.timer OnUnitInactiveSec=86400s OnBootSec=15min")
    if not dry_run:
        copy_service("fluid-prepull.service", trigger_interval_sec=86400)
        write_unit(
            "fluid-prepull.timer",
            timer_body(
                description="Timer: Fluid daily standby image pre-pull",
                on_boot="15min",
                on_active="86400s",
                accuracy="5min",
                unit="fluid-prepull.service",
                randomized_delay="1800s",
            ),
        )

    if dry_run:
        act("DRY-RUN: no daemon-reload / enable / syncthing")
        return actions

    systemctl_user("daemon-reload")
    r = systemctl_user("disable", "--now", "fluid-watch.timer")
    act(f"disable --now fluid-watch.timer rc={r.returncode}")
    systemctl_user("reset-failed", "fluid-watch.timer", "fluid-watch.service")
    r = systemctl_user("enable", "--now", "fluid-watch.service")
    act(f"enable --now fluid-watch.service rc={r.returncode}")
    r = systemctl_user("restart", "fluid-watch.service")
    act(f"restart fluid-watch.service rc={r.returncode}")
    for unit in ("fluid-continuous.timer", "fluid-prepull.timer"):
        r = systemctl_user("enable", "--now", unit)
        act(f"enable --now {unit} rc={r.returncode}")
    for name in plan["snapshot_stacks"]:
        unit = f"fluid-snapshot@{name}.timer"
        r = systemctl_user("enable", "--now", unit)
        act(f"enable --now {unit} rc={r.returncode}")
    # Prune stale fluid-snapshot@<stack>.timer AND .service units (no debris).
    prune_stale_snapshot_units(plan["snapshot_stacks"], reset_failed=True)
    if not skip_backup:
        r = systemctl_user("enable", "--now", "fluid-backup.timer")
        act(f"enable --now fluid-backup.timer rc={r.returncode}")

    # Re-arm any timer still `elapsed` with no next trigger after a user-manager restart.
    rearm_pairs = [
        ("fluid-continuous.timer", "fluid-continuous.service"),
        *[
            (f"fluid-snapshot@{name}.timer", f"fluid-snapshot@{name}.service")
            for name in plan["snapshot_stacks"]
        ],
    ]
    if not skip_backup:
        rearm_pairs.append(("fluid-backup.timer", "fluid-backup.service"))
    for timer, service in rearm_pairs:
        if rearm_elapsed_timer(timer, service):
            act(f"rearm {timer}")

    # Syncthing once
    if skip_syncthing:
        act("SKIP syncthing (--skip-syncthing)")
    elif not plan["syncthing"]:
        act("SKIP syncthing (no continuous stacks in stacks.jsonc)")
    else:
        r = subprocess.run(
            [sys.executable, "-m", "fluid.ops.syncthing"],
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

    return actions


def cmd_status() -> int:
    rows = []
    for pattern in (
        "fluid-watch.service",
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
        choices=["install", "status"],
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-syncthing", action="store_true")
    ap.add_argument("--skip-backup", action="store_true")
    args = ap.parse_args()

    if fluidlog:
        fluidlog.session_start("setup.py", sys.argv[1:])

    if args.action == "status":
        rc = cmd_status()
        if fluidlog:
            fluidlog.session_end(rc)
        return rc

    # load_all_stacks imported at module level

    cfg = load_jsonc(fluid_config_path())
    stacks = load_all_stacks()
    infra = load_jsonc(infras_path())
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
