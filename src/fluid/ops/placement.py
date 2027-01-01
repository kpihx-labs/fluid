"""Fluid P2P control plane operations (replaces legacy scripts/core/lib.sh)."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fluid.core import logging as fluidlog
from fluid.core.compose import (
    api_port,
    check_all,
    check_stack,
    compose_down,
    compose_is_up,
    compose_up,
    current_infra,
    require_carrier,
    running_compose_projects,
    stack_meta,
    stack_order,
    tailscale_ready,
)
from fluid.core.paths import (
    ROOT,
    expand_path,
    load_all_stacks,
    load_fluid_config,
    load_infras,
    load_root_env,
)
from fluid.ops.edge_resilience import (
    should_ensure_local_edge,
    sync_traefik_acme_from_peer,
    write_traefik_mesh_fallback,
)
from fluid.ops.zombie_guard import should_stop_local_compose


def _api_candidates() -> list[str]:
    override = os.environ.get("FLUID_API_URL", "").strip().rstrip("/")
    if override:
        return [override]
    port = api_port()
    try:
        infra = current_infra()
        infras = load_infras().get("infras") or {}
        meta = infras.get(infra) or {}
        if meta.get("peer", True) is False:
            urls: list[str] = []
            for _name, pmeta in infras.items():
                if not isinstance(pmeta, dict) or pmeta.get("peer", True) is False:
                    continue
                for ip in pmeta.get("tailscale_ips") or []:
                    u = f"http://{ip}:{port}"
                    if u not in urls:
                        urls.append(u)
                mdns = (pmeta.get("magicdns") or "").strip().rstrip(".")
                if mdns:
                    u = f"http://{mdns}:{port}"
                    if u not in urls:
                        urls.append(u)
            if urls:
                return urls
    except Exception:
        pass
    return [f"http://127.0.0.1:{port}"]


_LAST_API_BASE: str = ""


def _api_request(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 5.0) -> tuple[int, Any]:
    global _LAST_API_BASE
    load_root_env()
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
    if token and method != "GET":
        headers["X-Fluid-Token"] = token
    last_err: Any = {"error": "no fluid API candidates"}
    for base in _api_candidates():
        url = f"{base}{path}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                _LAST_API_BASE = base
                body = resp.read().decode("utf-8")
                try:
                    return resp.status, json.loads(body)
                except Exception:
                    return resp.status, body
        except urllib.error.HTTPError as exc:
            _LAST_API_BASE = base
            body = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(body)
            except Exception:
                return exc.code, body
        except Exception as exc:
            last_err = {"error": str(exc), "url": base}
    return 0, last_err


def _ensure_api() -> bool:
    code, _ = _api_request("GET", "/health", timeout=2.0)
    if code == 200:
        return True
    print("FAIL: local Fluid API unreachable on 127.0.0.1:" + str(api_port()), file=sys.stderr)
    return False


def _run_p2p(args: list[str], capture: bool = False) -> subprocess.CompletedProcess[str]:
    load_root_env()
    return subprocess.run(
        [sys.executable, "-m", "fluid.ops.p2p", *args],
        capture_output=capture,
        text=True,
        check=False,
    )


def _hitl_confirm(prompt: str) -> bool:
    if os.environ.get("FLUID_HITL_YES") == "1":
        return True
    if not sys.stdin.isatty():
        return False
    ans = input(f"CONFIRM ({prompt}) [y/N]: ").strip().lower()
    return ans in ("y", "yes")


def cmd_status_overview() -> int:
    infra = current_infra()
    code, health = _api_request("GET", "/health", timeout=2.0)
    api_target = _LAST_API_BASE or _api_candidates()[0]
    print(f"infra: {infra}")
    print(f"api:   {'UP' if code == 200 else 'DOWN'} ({api_target})")
    if isinstance(health, dict) and code == 200:
        print(f"auto:  {health.get('auto_enabled')} | gen={health.get('reload_generation')} | k={health.get('successor_window_k')}")
    return 0 if code == 200 else 1


def cmd_peers() -> int:
    code, data = _api_request("GET", "/peers")
    print(json.dumps(data, indent=2))
    return 0 if code == 200 else 1


def cmd_leases() -> int:
    code, data = _api_request("GET", "/leases")
    print(json.dumps(data, indent=2))
    return 0 if code == 200 else 1


def cmd_where(stack: str) -> int:
    infra = current_infra()
    r = _run_p2p(["where", "--service", stack, "--identity", infra])
    return r.returncode


def cmd_auto(action: str = "status") -> int:
    if action == "status":
        code, data = _api_request("GET", "/sync")
        print(json.dumps(data, indent=2))
        return 0 if code == 200 else 1
    if action in ("on", "off"):
        code, data = _api_request("POST", "/sync", {"auto_enabled": action == "on"})
        print(json.dumps(data, indent=2))
        return 0 if code == 200 else 1
    print("usage: fluid auto [on|off|status]", file=sys.stderr)
    return 2


def cmd_reload() -> int:
    code, data = _api_request("POST", "/reload", {})
    print(json.dumps(data, indent=2))
    return 0 if code == 200 else 1


def cmd_deploy(target: str = "") -> int:
    payload: dict[str, Any] = {}
    if target:
        payload["stack"] = target
    code, data = _api_request("POST", "/deploy", payload, timeout=30.0)
    print(json.dumps(data, indent=2))
    return 0 if code == 200 else 1


def _acquire_transactional(stack: str, infra: str) -> int:
    args = ["hold", "--service", stack, "--identity", infra, "--status", "starting"]
    r_hold = _run_p2p(args)
    if r_hold.returncode != 0:
        return r_hold.returncode

    if compose_up(stack) != 0:
        compose_down(stack)
        _run_p2p(["release", "--service", stack, "--identity", infra])
        return 1

    check_stack(stack, wait_sec=10.0)
    r_run = _run_p2p(["hold", "--service", stack, "--identity", infra, "--status", "running"])
    if r_run.returncode != 0:
        compose_down(stack)
        _run_p2p(["release", "--service", stack, "--identity", infra])
        return r_run.returncode
    return 0


def cmd_place(
    stack: str,
    *,
    soft: bool = False,
    force: bool = False,
    yes: bool = False,
    from_peer: str = "",
    skip_remote_release: bool = False,
) -> int:
    if soft and force:
        print("place: --soft and --force are mutually exclusive", file=sys.stderr)
        return 2
    if yes:
        os.environ["FLUID_HITL_YES"] = "1"

    infra = current_infra()
    fluidlog.step("place stack=%s infra=%s soft=%s force=%s", stack, infra, soft, force)
    try:
        require_carrier(stack, infra)
    except (KeyError, PermissionError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1

    st = stack_meta(stack)
    placement = str(st.get("placement") or "single-writer")

    if stack == "fluid":
        rc = compose_up("fluid")
        if rc != 0:
            return rc
        check_stack("fluid", wait_sec=12.0)
        rc_setup = cmd_setup("install")
        if rc_setup != 0:
            return rc_setup
        cmd_continuous("apply")
        fluidlog.notice("place ok stack=fluid infra=%s", infra)
        return 0

    if placement == "replicated":
        if stack == "traefik":
            write_traefik_mesh_fallback(identity=infra)
            sync_traefik_acme_from_peer(identity=infra)
        rc = compose_up(stack)
        if rc != 0:
            return rc
        check_stack(stack, wait_sec=10.0)
        try:
            from fluid.replication.bundle import is_external_bundle_stack, push_bundle

            if is_external_bundle_stack(stack, st):
                push_bundle(stack, identity=infra)
        except Exception as exc:  # noqa: BLE001 — never fail place on standby push
            fluidlog.warning("place bundle push skipped stack=%s err=%s", stack, exc)
        fluidlog.notice("place ok stack=%s infra=%s placement=replicated", stack, infra)
        return 0

    if not _ensure_api():
        return 1

    # Cross-project prerequisite (postgres lives in its own Compose project):
    # nextcloud-notify-push requires the `postgres` network alias/Database TLS.
    # Fail closed here rather than emitting an invalid Compose depends_on.
    if stack == "nextcloud" and not compose_is_up("postgres", running_compose_projects()):
        print(
            "FAIL: place nextcloud aborted — prerequisite postgres not running locally (fail-closed)",
            file=sys.stderr,
        )
        return 1

    holder = from_peer
    if not holder:
        w = _run_p2p(["where", "--service", stack, "--identity", infra, "--holder-only"], capture=True)
        holder = (w.stdout or "").strip()
    if holder == "none":
        holder = ""

    if soft:
        p = _run_p2p(["pull-upstream", "--service", stack, "--identity", infra], capture=True)
        if p.stdout.strip():
            print(f"p2p: {p.stdout.strip()}")
        if p.returncode == 10:
            print("skip: upstream holder alive (place --soft)")
            return 10
        if p.returncode != 0:
            print(f"p2p pull failed (rc={p.returncode}) — refuse (fail-closed)", file=sys.stderr)
            return 1
        holder = ""

    if holder and holder != infra and not skip_remote_release:
        print(f"place: remote step-down on {holder} for {stack}")
        sd = _run_p2p(["remote-release", "--service", stack, "--peer", holder, "--identity", infra])
        if sd.returncode != 0:
            if not _hitl_confirm(f"stack={stack} remote_holder={holder} step-down failed; force fencing take?"):
                print(f"FAIL: place aborted — remote holder {holder} unclean", file=sys.stderr)
                return 1
            force = True
            os.environ["FLUID_FORCE_UNSAFE"] = "1"
    elif force:
        p = _run_p2p(["pull-upstream", "--service", stack, "--identity", infra], capture=True)
        if p.returncode == 10:
            if not _hitl_confirm(f"stack={stack} pull-upstream conflict; force fencing take?"):
                return 1
            os.environ["FLUID_FORCE_UNSAFE"] = "1"

    print(f"place {stack} on {infra} (fencing hold max_epoch+1, placement={placement})")
    if (holder and holder != infra) or force:
        os.environ["FLUID_FORCE_UNSAFE"] = "1"

    # Auto-restore latest valid snapshot when adopting a snapshot-replicated stack from another peer
    cfg = load_fluid_config()
    rep_mode = str((st.get("replication") or {}).get("mode") or "snapshot")
    restore_peer = from_peer or (holder if holder and holder != infra else "")
    if rep_mode == "snapshot" and restore_peer and not compose_is_up(stack):
        from fluid.replication.restore import restore_snapshot_for_stack

        res = restore_snapshot_for_stack(stack, restore_peer, cfg=cfg)
        if res.get("restored"):
            print(
                f"restored {stack} snapshot {res.get('snapshot_id')} from {restore_peer} "
                f"({len(res.get('volumes') or [])} vol(s))"
            )
        elif res.get("reason") == "extract_failed":
            print(
                f"FAIL: snapshot restore failed for {stack} (vol={res.get('failed_volume')}) — aborting place",
                file=sys.stderr,
            )
            return 1

    rc = _acquire_transactional(stack, infra)
    if rc != 0:
        print(f"FAIL: place acquire failed (rc={rc})", file=sys.stderr)
        return rc

    if rep_mode == "continuous":
        cmd_continuous("apply")

    ma = _run_p2p(["mesh-align", "--service", stack, "--identity", infra, "--expect", infra, "--scope", "local"])
    if ma.returncode != 0:
        print("FAIL: mesh not aligned after place — rolling back local", file=sys.stderr)
        compose_down(stack)
        _run_p2p(["release", "--service", stack, "--identity", infra])
        return 1

    if stack == "nextcloud":
        write_traefik_mesh_fallback(identity=infra, nextcloud_local=True)

    try:
        from fluid.replication.bundle import is_external_bundle_stack, push_bundle

        if is_external_bundle_stack(stack, st):
            push_bundle(stack, identity=infra, cfg=cfg)
    except Exception as exc:  # noqa: BLE001 — never fail place on standby push
        fluidlog.warning("place bundle push skipped stack=%s err=%s", stack, exc)

    print(f"placed {stack} → {infra} (clean)")
    fluidlog.notice("place done stack=%s infra=%s placement=%s", stack, infra, placement)
    return 0


def cmd_place_all(*, soft: bool = False, force: bool = False, yes: bool = False) -> int:
    infra = current_infra()
    rc = 0
    for stack in stack_order():
        st = stack_meta(stack)
        carriers = list(st.get("carriers") or [])
        if carriers and infra not in carriers:
            continue
        r = cmd_place(stack, soft=soft, force=force, yes=yes)
        if r not in (0, 10):
            rc = 1
    return rc


def cmd_hold_only(stack: str) -> int:
    infra = current_infra()
    if not _ensure_api():
        return 1
    r = _run_p2p(["hold", "--service", stack, "--identity", infra, "--status", "running"])
    return r.returncode


def cmd_adopt(stack: str) -> int:
    if not compose_is_up(stack):
        print(f"FAIL: adopt requires {stack} compose already running locally", file=sys.stderr)
        return 1
    return cmd_hold_only(stack)


def cmd_release(stack: str) -> int:
    infra = current_infra()
    fluidlog.step("release stack=%s infra=%s", stack, infra)
    st = stack_meta(stack)
    rc = compose_down(stack)
    if str(st.get("placement") or "single-writer") != "replicated" and _ensure_api():
        _run_p2p(["release", "--service", stack, "--identity", infra])
    if stack == "nextcloud":
        write_traefik_mesh_fallback(identity=infra, nextcloud_local=False)
    print(f"released {stack} from {infra}")
    return rc


def cmd_release_all() -> int:
    rc = 0
    for stack in reversed(stack_order()):
        if stack == "fluid":
            continue
        if compose_is_up(stack):
            if cmd_release(stack) != 0:
                rc = 1
    return rc


def prune_external_stacks() -> list[str]:
    """Prune staged app dirs of external stacks removed from this carrier after grace."""
    ext_env = os.environ.get("FLUID_EXTERNAL_STACKS")
    ext_path = Path(ext_env) if ext_env else Path.home() / ".config" / "fluid" / "external-stacks.jsonc"
    pdir = ext_path.parent / "external-prune"
    if not pdir.is_dir():
        return []
    active = set((load_all_stacks().get("stacks") or {}).keys())
    now = time.time()
    pruned: list[str] = []
    for marker in sorted(pdir.glob("*.json")):
        try:
            rec = json.loads(marker.read_text(encoding="utf-8"))
            name = str(rec.get("stack") or marker.stem)
            if name in active or float(rec.get("remove_after") or 0) > now:
                continue
            app_dir = Path(
                os.environ.get(
                    "FLUID_APPS_ROOT", Path.home() / ".config" / "fluid" / "apps"
                )
            ) / name
            if app_dir.is_dir():
                shutil.rmtree(app_dir)
            marker.unlink()
            pruned.append(name)
        except (OSError, ValueError):
            continue
    if pruned:
        fluidlog.notice("watch pruned removed external app dirs=%s", ",".join(pruned))
    return pruned


# Anti-cascade guard: refuse mass zombie stops when local leases claim a healthy
# local hold (API/identity mismatch would otherwise compose-down every stack).
WATCH_ZOMBIE_MAX_STOPS = 3


def local_running_fresh_leases(payload: Any) -> dict[str, dict[str, Any]]:
    """Normalize local held leases from /leases as source=local, fresh=True by default."""
    if not isinstance(payload, dict):
        return {}
    held = payload.get("held")
    if not isinstance(held, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, rec in held.items():
        if not isinstance(rec, dict):
            continue
        norm = dict(rec)
        norm.setdefault("source", "local")
        norm.setdefault("fresh", True)
        out[str(name)] = norm
    return out


def should_abort_zombie_sweep(
    *,
    stopped: int,
    max_stops: int = WATCH_ZOMBIE_MAX_STOPS,
    local_leases: dict[str, dict[str, Any]],
) -> bool:
    """True when the next compose_down would exceed max_stops despite local running fresh leases."""
    if stopped < max_stops:
        return False
    return bool(local_leases) and all(
        lease.get("source") == "local"
        and lease.get("status") == "running"
        and lease.get("fresh") is True
        for lease in local_leases.values()
    )


WATCH_TIMER_REARM_MAX = 16
WATCH_SERVICE_RESET_MAX = 16
FLUID_TIMER_RE = re.compile(r"^fluid-[A-Za-z0-9_.@-]+\.timer$")
FLUID_TIMER_TEMPLATE_RE = re.compile(r"^fluid-[^@]+@\.timer$")
FLUID_SERVICE_RE = re.compile(r"^fluid-[A-Za-z0-9_.@-]+\.service$")
FLUID_SERVICE_TEMPLATE_RE = re.compile(r"^fluid-[^@]+@\.service$")


def _systemctl_user(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *args], check=False, capture_output=True, text=True
    )


def discover_fluid_timers(
    unit_dir: Path | None = None,
    systemctl: Any = None,
) -> list[str]:
    """Discover installed fluid-*.timer units (on-disk + systemd), never hardcoded names."""
    sysctl = systemctl or _systemctl_user
    names: set[str] = set()
    base = unit_dir or (Path.home() / ".config" / "systemd" / "user")
    if base.is_dir():
        for path in base.glob("fluid-*.timer"):
            if FLUID_TIMER_RE.fullmatch(path.name) and not FLUID_TIMER_TEMPLATE_RE.fullmatch(path.name):
                names.add(path.name)
    try:
        out = sysctl("list-unit-files", "fluid-*.timer", "--no-legend").stdout or ""
        for line in out.splitlines():
            for token in line.split():
                if FLUID_TIMER_RE.fullmatch(token) and not FLUID_TIMER_TEMPLATE_RE.fullmatch(token):
                    names.add(token)
    except Exception as exc:  # noqa: BLE001 — discovery is best-effort
        fluidlog.warning("watch timer discovery failed: %s", exc)
    return sorted(names)


def timer_show_fields(timer: str, systemctl: Any) -> dict[str, str]:
    out = systemctl(
        "show",
        timer,
        "-p", "ActiveState",
        "-p", "SubState",
        "-p", "NextElapseUSecRealtime",
        "-p", "NextElapseUSecMonotonic",
        "-p", "Unit",
    ).stdout or ""
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def is_elapsed_without_next(fields: dict[str, str]) -> bool:
    from fluid.ops.setup import timer_has_next

    return fields.get("SubState") == "elapsed" and not timer_has_next(fields)


def rearm_elapsed_timers(
    *,
    unit_dir: Path | None = None,
    systemctl: Any = None,
    max_units: int = WATCH_TIMER_REARM_MAX,
) -> list[str]:
    """Generic self-heal for installed fluid-*.timer units stuck `active (elapsed)`.

    A monotonic oneshot timer can end up elapsed with no next elapse after a
    user-manager restart or a failed oneshot. Bounded, idempotent, skips
    disabled/masked units, and never raises into watch's core duties.
    """
    sysctl = systemctl or _systemctl_user
    rearmed: list[str] = []
    for timer in discover_fluid_timers(unit_dir, sysctl)[:max_units]:
        try:
            enabled = sysctl("is-enabled", timer)
            state = (enabled.stdout or "").strip()
            if enabled.returncode != 0 or state in ("disabled", "masked", "masked-runtime"):
                continue
            fields = timer_show_fields(timer, sysctl)
            if not is_elapsed_without_next(fields):
                continue
            service = fields.get("Unit") or timer[: -len(".timer")] + ".service"
            sysctl("reset-failed", timer, service)
            r = sysctl("restart", timer)
            if r.returncode != 0 or is_elapsed_without_next(timer_show_fields(timer, sysctl)):
                fluidlog.warning(
                    "watch rearm elapsed timer failed timer=%s rc=%s", timer, r.returncode
                )
                continue
            fluidlog.notice("watch rearm elapsed timer=%s", timer)
            rearmed.append(timer)
        except Exception as exc:  # noqa: BLE001 — never block watch
            fluidlog.warning("watch rearm elapsed timer error timer=%s: %s", timer, exc)
    return rearmed


def discover_fluid_services(
    unit_dir: Path | None = None,
    systemctl: Any = None,
) -> list[str]:
    """Discover installed fluid-*.service units (on-disk + systemd), never hardcoded names."""
    sysctl = systemctl or _systemctl_user
    names: set[str] = set()
    base = unit_dir or (Path.home() / ".config" / "systemd" / "user")
    if base.is_dir():
        for path in base.glob("fluid-*.service"):
            if FLUID_SERVICE_RE.fullmatch(path.name) and not FLUID_SERVICE_TEMPLATE_RE.fullmatch(path.name):
                names.add(path.name)
    try:
        out = sysctl("list-units", "fluid-*.service", "--all", "--no-legend").stdout or ""
        for line in out.splitlines():
            for token in line.split():
                if FLUID_SERVICE_RE.fullmatch(token) and not FLUID_SERVICE_TEMPLATE_RE.fullmatch(token):
                    names.add(token)
    except Exception as exc:  # noqa: BLE001 — discovery is best-effort
        fluidlog.warning("watch service discovery failed: %s", exc)
    return sorted(names)


def service_show_fields(service: str, systemctl: Any) -> dict[str, str]:
    out = systemctl(
        "show",
        service,
        "-p", "Result",
        "-p", "ActiveState",
        "-p", "SubState",
        "-p", "NRestarts",
        "-p", "TriggeredBy",
    ).stdout or ""
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


FAILED_SERVICE_RESULTS = frozenset({"start-limit-hit", "exit-code", "signal", "timeout"})


def is_start_limit_hit(fields: dict[str, str]) -> bool:
    return fields.get("ActiveState") == "failed" and fields.get("Result") == "start-limit-hit"


def is_failed_service_reset_eligible(fields: dict[str, str]) -> bool:
    """True for a failed fluid service wedged by a start-limit or repeated restarts.

    Covers `Result=start-limit-hit` as well as `Result=exit-code` (or another
    failure) combined with `NRestarts>0` or a timer owner (`TriggeredBy`):
    systemd leaves such a unit `failed` and its timer will not activate a new
    run until `reset-failed` clears the failure state.
    """
    if fields.get("ActiveState") != "failed":
        return False
    substate = fields.get("SubState", "")
    if substate and substate != "failed":
        return False
    result = fields.get("Result", "")
    if result not in FAILED_SERVICE_RESULTS:
        return False
    if result == "start-limit-hit":
        return True
    if fields.get("TriggeredBy", "").strip():
        return True
    try:
        restarts = int(fields.get("NRestarts") or "0")
    except ValueError:
        return False
    return restarts > 0


def reset_failed_services(
    *,
    unit_dir: Path | None = None,
    systemctl: Any = None,
    max_units: int = WATCH_SERVICE_RESET_MAX,
) -> list[str]:
    """Clear failed state on wedged fluid-*.service units (bounded, generic, non-blocking).

    Clearing the failed state lets the next timer activation run again instead of
    staying wedged until a manual `systemctl --user reset-failed`.
    """
    sysctl = systemctl or _systemctl_user
    reset: list[str] = []
    for service in discover_fluid_services(unit_dir, sysctl)[:max_units]:
        try:
            if not is_failed_service_reset_eligible(service_show_fields(service, sysctl)):
                continue
            r = sysctl("reset-failed", service)
            if r.returncode != 0:
                fluidlog.warning(
                    "watch reset failed service=%s failed rc=%s", service, r.returncode
                )
                continue
            fluidlog.notice("watch reset failed service=%s", service)
            reset.append(service)
        except Exception as exc:  # noqa: BLE001 — never block watch
            fluidlog.warning("watch reset failed error service=%s: %s", service, exc)
    return reset


def reset_start_limit_hit_services(
    *,
    unit_dir: Path | None = None,
    systemctl: Any = None,
    max_units: int = WATCH_SERVICE_RESET_MAX,
) -> list[str]:
    """Backward-compatible name for `reset_failed_services`."""
    return reset_failed_services(unit_dir=unit_dir, systemctl=systemctl, max_units=max_units)


def cmd_watch() -> int:
    # 0. Self-heal wedged fluid-*.service units and installed fluid-*.timer units
    # silently stuck in `elapsed` (reset first so the timer rearm sees clean state).
    try:
        reset = reset_failed_services()
        if reset:
            fluidlog.notice("watch reset failed services=%s", ",".join(reset))
    except Exception as exc:  # noqa: BLE001 — fail-closed, watch duties continue
        fluidlog.warning("watch failed service self-heal skipped: %s", exc)
    try:
        rearmed = rearm_elapsed_timers()
        if rearmed:
            fluidlog.notice("watch rearmed elapsed timers=%s", ",".join(rearmed))
    except Exception as exc:  # noqa: BLE001 — fail-closed, watch duties continue
        fluidlog.warning("watch elapsed timer self-heal skipped: %s", exc)

    infra = current_infra()
    cfg = load_fluid_config()
    stacks = load_all_stacks().get("stacks") or {}
    code, health = _api_request("GET", "/health", timeout=2.0)
    if code != 200 or not isinstance(health, dict):
        return 0

    # 0. Prune staged app dirs for external stacks removed after grace.
    prune_external_stacks()

    # 0a. Prune stale .partial snapshot debris (age from snapshot.interval_sec).
    try:
        from fluid.replication.snapshot import prune_partial

        snap_cfg = cfg.get("snapshot") or {}
        snap_root_raw = os.environ.get("FLUID_SNAPSHOT_ROOT") or snap_cfg.get("root")
        interval = snap_cfg.get("interval_sec")
        if snap_root_raw and interval:
            removed = prune_partial(expand_path(str(snap_root_raw)), 2 * int(interval))
            if removed:
                fluidlog.notice("watch pruned stale partial snapshots=%s", len(removed))
    except Exception as exc:  # noqa: BLE001 — never block watch
        fluidlog.warning("watch partial snapshot prune skipped: %s", exc)

    # 0b. Reconcile fluid-snapshot@* timers with the effective manifest (prune stale + enable missing).
    try:
        from fluid.ops.setup import reconcile_snapshot_units, snapshot_stacks

        pruned, added = reconcile_snapshot_units(snapshot_stacks(load_all_stacks()))
        if pruned:
            fluidlog.notice("watch pruned stale snapshot timers stacks=%s", ",".join(pruned))
        if added:
            fluidlog.notice("watch auto-enabled snapshot timers stacks=%s", ",".join(added))
    except SystemExit as exc:
        fluidlog.warning("watch snapshot reconcile skipped: %s", exc)

    # 1. Sweep zombie single-writer compose stacks (single `docker ps` for all stacks)
    running_projects = running_compose_projects()
    _, leases_payload = _api_request("GET", "/leases", timeout=2.0)
    local_leases = local_running_fresh_leases(leases_payload)
    max_stops = int(
        (cfg.get("sync") or {}).get("watch_zombie_max_stops", WATCH_ZOMBIE_MAX_STOPS)
    )
    stopped_stacks: list[str] = []
    aborted = False
    for name, st in stacks.items():
        if name == "fluid":
            continue
        placement = str(st.get("placement") or "single-writer")
        is_up = compose_is_up(name, running_projects)
        if placement == "single-writer" and is_up:
            code, lease = _api_request("GET", f"/status/{name}", timeout=2.0)
            if code != 200 or not isinstance(lease, dict) or "error" in lease:
                fluidlog.warning(
                    "watch zombie skip stack=%s infra=%s code=%s (API lookup failed)",
                    name,
                    infra,
                    code,
                )
                continue
            if should_stop_local_compose(
                placement=placement,
                identity=infra,
                lease=lease if isinstance(lease, dict) else None,
                compose_up=True,
                auto_adopt=bool((cfg.get("sync") or {}).get("auto_adopt", True))
                and st.get("auto_adopt", True),
            ):
                if should_abort_zombie_sweep(
                    stopped=len(stopped_stacks),
                    max_stops=max_stops,
                    local_leases=local_leases,
                ):
                    aborted = True
                    fluidlog.warning(
                        "watch zombie abort stack=%s infra=%s stopped=%d limit=%d",
                        name,
                        infra,
                        len(stopped_stacks),
                        max_stops,
                    )
                    try:
                        from fluid.core import notify as fluid_notify

                        fluid_notify.send_event(
                            title="Zombie guard aborted: mass stop",
                            body=(
                                f"Aborted zombie sweep on {infra} after {len(stopped_stacks)} "
                                f"stops (limit {max_stops}) at {name}: local leases are "
                                "source=local, status=running, fresh=True "
                                f"({', '.join(sorted(local_leases))}). "
                                f"Stopped stacks: {', '.join(stopped_stacks) or 'none'}."
                            ),
                            severity="error",
                            infra=infra,
                            op="watch.zombie_abort",
                        )
                    except Exception:
                        pass
                    break
                fluidlog.warning("watch zombie stop stack=%s infra=%s", name, infra)
                compose_down(name)
                stopped_stacks.append(name)
    if not aborted:
        try:
            from fluid.core import notify as fluid_notify

            for name in stopped_stacks:
                fluid_notify.send_event(
                    title=f"Zombie guard stopped {name}",
                    body=f"Stack {name} was stopped on {infra} because another holder owns the lease.",
                    severity="warn",
                    infra=infra,
                    op="watch.zombie_stop",
                )
        except Exception:
            pass

    # 2. Ensure local replicated stacks (infra mesh + any declared replicated stack)
    if infra in list((stacks.get("traefik") or {}).get("carriers") or []):
        write_traefik_mesh_fallback(identity=infra)
    for name, st in stacks.items():
        if name == "fluid":
            continue
        placement = str(st.get("placement") or "single-writer")
        carriers = list(st.get("carriers") or [])
        if placement != "replicated" or infra not in carriers:
            continue
        if compose_is_up(name, running_projects):
            continue
        cdir_raw = str(st.get("compose_dir") or "").replace("$FLUID_ROOT", str(ROOT))
        cfile = str(st.get("compose_file") or "compose.yaml")
        if cdir_raw and not (expand_path(cdir_raw) / cfile).is_file():
            continue
        if name in ("traefik", "adguard") and tailscale_ready() != 0:
            fluidlog.debug("watch skip %s start until tailscale is ready infra=%s", name, infra)
            continue
        fluidlog.notice("watch ensure replicated stack=%s infra=%s", name, infra)
        compose_up(name)

    # 2b. Reconcile missing/updated external app bundles from online peers (SHA-256)
    try:
        from fluid.replication.bundle import reconcile_bundles_from_peers

        reconcile_bundles_from_peers(identity=infra, cfg=cfg, stacks=stacks)
    except Exception as exc:  # noqa: BLE001 — never block watch
        fluidlog.warning("watch bundle reconcile skipped: %s", exc)

    if not health.get("auto_enabled"):
        return 0

    # 3. Auto-adopt orphaned single-writer stacks in K-window (2-wave, cache-aware, non-blocking)
    auto_adopt = bool((cfg.get("sync") or {}).get("auto_adopt", True))
    if not auto_adopt:
        return 0
    ordered_names = [n for n in stack_order() if n in stacks]
    for n in stacks:
        if n not in ordered_names:
            ordered_names.append(n)

    candidates: list[tuple[str, str]] = []
    for name in ordered_names:
        st = stacks[name]
        if name == "fluid" or str(st.get("placement") or "single-writer") != "single-writer":
            continue
        if not st.get("auto_adopt", True):
            continue
        carriers = list(st.get("carriers") or [])
        if infra not in carriers:
            continue
        cdir_raw = str(st.get("compose_dir") or "").replace("$FLUID_ROOT", str(ROOT))
        cfile = str(st.get("compose_file") or "compose.yaml")
        if cdir_raw and not (expand_path(cdir_raw) / cfile).is_file():
            fluidlog.debug(
                "watch skip auto-adopt stack=%s infra=%s reason=missing_compose_file",
                name,
                infra,
            )
            continue
        with _IN_FLIGHT_LOCK:
            if name in _IN_FLIGHT_ADOPTIONS:
                continue
        r = _run_p2p(["watch-successor", "--service", name, "--identity", infra], capture=True)
        if r.returncode != 0:
            fluidlog.warning(
                "watch successor probe failed stack=%s infra=%s rc=%s err=%s",
                name,
                infra,
                r.returncode,
                (r.stderr or "").strip()[:200],
            )
            continue
        should_take = False
        take_from = ""
        for line in reversed((r.stdout or "").splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                dec = json.loads(line)
                if isinstance(dec, dict) and "action" in dec:
                    should_take = dec.get("action") == "take"
                    take_from = str(dec.get("from") or "")
                    break
            except ValueError:
                if line == "take":
                    should_take = True
                    break
        if should_take:
            candidates.append((name, take_from))

    if candidates:
        # Wave 1: foundational data tiers (postgres, mongo) first so dependent stacks succeed
        wave1 = [(n, fp) for n, fp in candidates if n in _FOUNDATION_STACKS]
        wave2 = [(n, fp) for n, fp in candidates if n not in _FOUNDATION_STACKS]

        if len(wave1) == 1:
            n, fp = wave1[0]
            with _IN_FLIGHT_LOCK:
                _IN_FLIGHT_ADOPTIONS.add(n)
            _adopt_one_stack(n, infra, fp)
        elif len(wave1) > 1:
            for n, _ in wave1:
                with _IN_FLIGHT_LOCK:
                    _IN_FLIGHT_ADOPTIONS.add(n)
            with ThreadPoolExecutor(max_workers=min(2, len(wave1))) as pool:
                list(pool.map(lambda item: _adopt_one_stack(item[0], infra, item[1]), wave1))

        if wave2:
            cached = _local_docker_images()
            # Shortest-Job-First: cached-image stacks first, slow-pull stacks in non-blocking bg threads
            fast_wave2 = [(n, fp) for n, fp in wave2 if _missing_compose_images(stacks[n], cached) == 0]
            slow_wave2 = [(n, fp) for n, fp in wave2 if _missing_compose_images(stacks[n], cached) > 0]

            # Dispatch slow-pull stacks asynchronously so they NEVER block cached stacks
            for n, fp in slow_wave2:
                with _IN_FLIGHT_LOCK:
                    _IN_FLIGHT_ADOPTIONS.add(n)
                t = threading.Thread(
                    target=_adopt_one_stack,
                    args=(n, infra, fp),
                    name=f"fluid-adopt-{n}",
                    daemon=True,
                )
                t.start()

            if len(fast_wave2) == 1:
                n, fp = fast_wave2[0]
                with _IN_FLIGHT_LOCK:
                    _IN_FLIGHT_ADOPTIONS.add(n)
                _adopt_one_stack(n, infra, fp)
            elif len(fast_wave2) > 1:
                for n, _ in fast_wave2:
                    with _IN_FLIGHT_LOCK:
                        _IN_FLIGHT_ADOPTIONS.add(n)
                with ThreadPoolExecutor(max_workers=min(3, len(fast_wave2))) as pool:
                    list(pool.map(lambda item: _adopt_one_stack(item[0], infra, item[1]), fast_wave2))

    # 4. Safe automatic failback to higher-priority carrier once stable
    if str((cfg.get("sync") or {}).get("failback_mode") or "manual") == "auto":
        try:
            _reconcile_failback(infra=infra, cfg=cfg, stacks=stacks, manual=False)
        except Exception as exc:  # noqa: BLE001 — never crash watch loop
            fluidlog.warning("watch failback check failed: %s", exc)
    return 0


def _failback_state_path(cfg: dict[str, Any]) -> Path:
    state_dir = os.environ.get("FLUID_STATE_DIR") or os.environ.get("FLUID_RUN_DIR")
    if state_dir:
        return Path(state_dir) / "failback_seen.json"
    snap_raw = os.environ.get("FLUID_SNAPSHOT_ROOT") or (cfg.get("snapshot") or {}).get("root")
    if snap_raw:
        return expand_path(str(snap_raw)).parent / "state" / "failback_seen.json"
    return Path.home() / ".local" / "share" / "fluid" / "state" / "failback_seen.json"


def _load_failback_seen(path: Path) -> dict[str, float]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_failback_seen(path: Path, seen: dict[str, float]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(seen, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def _trigger_remote_place(
    infras: dict[str, Any],
    cfg: dict[str, Any],
    peer: str,
    stack: str,
    *,
    from_peer: str,
    timeout: float = 90.0,
) -> bool:
    """Ask higher-priority carrier to immediately adopt `stack` (restoring from `from_peer`)."""
    from fluid.core.peer_url import peer_base_candidates

    load_root_env()
    token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
    port = int((cfg.get("api") or {}).get("listen_port") or 7676)
    bases = peer_base_candidates(infras, peer, port)
    payload = json.dumps(
        {"stack": stack, "force": True, "yes": True, "from_peer": from_peer, "sync": True}
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Fluid-Token"] = token
    for base in bases:
        req = urllib.request.Request(
            f"{base}/api/v1/ops/place", data=payload, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status in (200, 202):
                    return True
        except Exception as exc:
            fluidlog.debug("failback remote place %s on %s via %s failed: %s", stack, peer, base, exc)
            continue
    return False


def _reconcile_failback(
    *,
    infra: str,
    cfg: dict[str, Any],
    stacks: dict[str, Any],
    target_stack: str = "",
    manual: bool = False,
    now: float | None = None,
) -> int:
    """Return locally held single-writer stacks to a healthier higher-priority carrier."""
    from fluid.ops.p2p import try_get_peer
    from fluid.ops.tailscale import is_peer_online, tailscale_status
    from fluid.replication.snapshot import snapshot_push

    infras = load_infras()
    ts_data = tailscale_status()
    stable_sec = 0.0 if manual else float((cfg.get("sync") or {}).get("failback_stable_sec", 180))
    state_path = _failback_state_path(cfg)
    seen = _load_failback_seen(state_path)
    now_ts = time.time() if now is None else float(now)

    _, leases_payload = _api_request("GET", "/leases", timeout=2.0)
    held = (leases_payload or {}).get("held") if isinstance(leases_payload, dict) else {}
    if not isinstance(held, dict) or not held:
        return 0

    ordered_names = [n for n in stack_order() if n in stacks]
    for n in stacks:
        if n not in ordered_names:
            ordered_names.append(n)
    # Failback in reverse dependency order (e.g. nextcloud before postgres) so dependent apps stop cleanly first
    ordered_names = list(reversed(ordered_names))

    rc_total = 0
    seen_dirty = False
    deferred_handoffs: list[tuple[str, str]] = []
    for name in ordered_names:
        if target_stack and name != target_stack:
            continue
        if name not in held:
            continue
        st = stacks[name]
        if str(st.get("placement") or "single-writer") != "single-writer":
            continue
        carriers = list(st.get("carriers") or [])
        if infra not in carriers:
            continue
        my_idx = carriers.index(infra)
        if my_idx == 0:
            continue  # Already on highest-priority carrier

        higher_peer = ""
        for cand in carriers[:my_idx]:
            if ts_data is not None and not is_peer_online(cand, infras, status_data=ts_data):
                continue
            rem, _ = try_get_peer(infras, cfg, cand, ["/health"], timeout=2.0)
            if rem and rem.get("status") in ("ok", "healthy", None):
                higher_peer = cand
                break

        key = f"{name}:{higher_peer}" if higher_peer else ""
        if not higher_peer:
            for k_old in [k for k in seen if k.startswith(f"{name}:")]:
                seen.pop(k_old, None)
                seen_dirty = True
            continue

        if key not in seen:
            seen[key] = now_ts
            seen_dirty = True
            if not manual and stable_sec > 0:
                fluidlog.notice(
                    "failback primary returned stack=%s target=%s waiting=%ss",
                    name,
                    higher_peer,
                    int(stable_sec),
                )
                continue

        reqs = [str(r).strip() for r in (st.get("requires") or []) if str(r).strip()]
        if reqs and not target_stack and any(r in held for r in reqs):
            # Generic dependency order: let declared prerequisite stacks failback to primary first.
            continue

        elapsed = now_ts - seen[key]
        if not manual and elapsed < stable_sec:
            continue

        rep_mode = str((st.get("replication") or {}).get("mode") or "snapshot")
        try:
            if rep_mode == "snapshot":
                fluidlog.notice("failback final snapshot stack=%s target=%s", name, higher_peer)
                snap_rc = snapshot_push(name, force=True)
                if snap_rc != 0:
                    fluidlog.warning(
                        "failback aborted stack=%s target=%s reason=final_snapshot_failed rc=%s",
                        name,
                        higher_peer,
                        snap_rc,
                    )
                    rc_total = 1
                    continue
            elif rep_mode == "continuous":
                cmd_continuous("apply")

            fluidlog.notice("failback releasing stack=%s from=%s to=%s", name, infra, higher_peer)
            rel_rc = cmd_release(name)
            seen.pop(key, None)
            seen_dirty = True
            if rel_rc != 0:
                rc_total = 1
            # Active handoff to primary (defer nextcloud until postgres is placed on primary)
            if name == "nextcloud" and "postgres" in held:
                deferred_handoffs.append((name, higher_peer))
            else:
                ok_remote = _trigger_remote_place(
                    infras, cfg, higher_peer, name, from_peer=infra
                )
                fluidlog.notice(
                    "failback handoff stack=%s target=%s ok=%s", name, higher_peer, ok_remote
                )
            try:
                from fluid.core import notify as fluid_notify

                fluid_notify.send_event(
                    title=f"Failback: {name} → {higher_peer}",
                    body=f"Final sync complete; handed off {name} from {infra} to primary {higher_peer}.",
                    severity="ok",
                    infra=infra,
                    op="failback",
                )
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001 — isolate per-stack failback error
            fluidlog.warning("failback error stack=%s target=%s err=%s", name, higher_peer, exc)
            rc_total = 1
            continue

    for name, higher_peer in deferred_handoffs:
        ok_remote = _trigger_remote_place(infras, cfg, higher_peer, name, from_peer=infra)
        fluidlog.notice("failback deferred handoff stack=%s target=%s ok=%s", name, higher_peer, ok_remote)

    if seen_dirty:
        _save_failback_seen(state_path, seen)
    return rc_total


def cmd_failback(stack: str = "") -> int:
    """Manually trigger immediate failback of held stack(s) to a healthier higher-priority carrier."""
    infra = current_infra()
    cfg = load_fluid_config()
    stacks = load_all_stacks().get("stacks") or {}
    return _reconcile_failback(infra=infra, cfg=cfg, stacks=stacks, target_stack=stack, manual=True)


_IN_FLIGHT_LOCK = threading.Lock()
_IN_FLIGHT_ADOPTIONS: set[str] = set()
_FOUNDATION_STACKS = frozenset({"postgres", "mongo"})
_ADOPT_IMAGE_LINE_RE = re.compile(r"^\s*image\s*:\s*['\"]?([^'\"\s#]+)['\"]?")


def _local_docker_images() -> set[str]:
    """Return cached local Docker image refs (repo:tag) in one fast call."""
    try:
        r = subprocess.run(
            ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if r.returncode != 0:
            return set()
        return {ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()}
    except (OSError, subprocess.TimeoutExpired):
        return set()


def _missing_compose_images(st: dict[str, Any], cached_images: set[str]) -> int:
    """Count images referenced by a stack's compose file that are not cached locally."""
    if not cached_images:
        return 0
    cdir = str(st.get("compose_dir") or "").replace("$FLUID_ROOT", str(ROOT))
    cfile = str(st.get("compose_file") or "compose.yaml")
    if not cdir:
        return 0
    p = expand_path(cdir) / cfile
    if not p.is_file():
        return 0
    missing = 0
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = _ADOPT_IMAGE_LINE_RE.match(line)
            if not m:
                continue
            ref = m.group(1)
            if "${" in ref:
                continue
            norm = ref if ":" in ref.rsplit("/", 1)[-1] else f"{ref}:latest"
            if ref not in cached_images and norm not in cached_images:
                missing += 1
    except OSError:
        return 0
    return missing


def _adopt_one_stack(name: str, infra: str, take_from: str) -> None:
    try:
        fluidlog.notice("watch auto-adopt stack=%s infra=%s from=%s", name, infra, take_from or "unknown")
        cmd_place(name, force=True, yes=True, from_peer=take_from, skip_remote_release=True)
    except Exception as exc:  # noqa: BLE001 — isolate per-stack adoption failure
        fluidlog.warning("watch auto-adopt error stack=%s infra=%s err=%s", name, infra, exc)
    finally:
        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT_ADOPTIONS.discard(name)


def cmd_prepull(target: str = "") -> int:
    """Pre-pull Docker images for standby stacks (where infra is carrier, not yet running)."""
    infra = current_infra()
    stacks = load_all_stacks().get("stacks") or {}
    running = running_compose_projects()
    rc = 0
    for name in stack_order():
        if target and name != target:
            continue
        st = stacks.get(name) or {}
        carriers = list(st.get("carriers") or [])
        if infra not in carriers or name == "fluid":
            continue
        if compose_is_up(name, running):
            continue
        cdir_raw = str(st.get("compose_dir") or "").replace("$FLUID_ROOT", str(ROOT))
        cfile = str(st.get("compose_file") or "compose.yaml")
        if not cdir_raw:
            continue
        cdir = expand_path(cdir_raw)
        if not (cdir / cfile).is_file():
            continue
        fluidlog.step("prepull stack=%s infra=%s", name, infra)
        r = subprocess.run(
            ["docker", "compose", "-f", cfile, "pull", "--ignore-pull-failures", "--quiet"],
            cwd=str(cdir),
            check=False,
        )
        if r.returncode != 0:
            rc = 1
    return rc


WATCH_DAEMON_FALLBACK_SEC = 15.0


def _watch_daemon_interval() -> float:
    """Read sync.watch_sec from config; fall back safely on transient config errors."""
    try:
        from fluid.ops.setup import require

        cfg = load_fluid_config()
        interval = int(require(cfg, "sync.watch_sec"))
        if interval >= 1:
            return float(interval)
        raise ValueError(f"sync.watch_sec must be >= 1 (got {interval})")
    except (SystemExit, Exception) as exc:  # noqa: BLE001 — never kill the daemon on config errors
        fluidlog.warning(
            "watch daemon interval fallback to %ss: %s", WATCH_DAEMON_FALLBACK_SEC, exc
        )
        return WATCH_DAEMON_FALLBACK_SEC


def cmd_watch_daemon() -> int:
    """Resident watch loop: scan immediately, then every sync.watch_sec seconds.

    SIGTERM/SIGINT set a threading.Event (idempotent, no re-entrancy) so the
    interruptible wait exits promptly, or after the current scan finishes.
    """
    stop = threading.Event()

    def _request_stop(_signum: int, _frame: Any) -> None:
        stop.set()

    previous: dict[int, Any] = {}
    fluidlog.notice("watch daemon start")
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                previous[sig] = signal.signal(sig, _request_stop)
            except (ValueError, OSError) as exc:
                fluidlog.warning("watch daemon signal install failed sig=%s: %s", sig, exc)
        while not stop.is_set():
            try:
                cmd_watch()
            except (SystemExit, Exception) as exc:  # noqa: BLE001 — stay resident
                fluidlog.warning("watch daemon scan failed: %s", exc)
            if stop.is_set():
                break
            if stop.wait(_watch_daemon_interval()):
                break
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        fluidlog.notice("watch daemon stop")
    return 0


def cmd_setup(action: str = "install", extra: list[str] | None = None) -> int:
    load_root_env()
    args = [sys.executable, "-m", "fluid.ops.setup", action, *(extra or [])]
    return subprocess.run(args, check=False).returncode


def cmd_ci(action: str = "validate", extra: list[str] | None = None) -> int:
    args = [sys.executable, "-m", "fluid.ops.ci_tool", action, *(extra or [])]
    return subprocess.run(args, check=False).returncode


def cmd_continuous(action: str = "status", extra: list[str] | None = None) -> int:
    rest = list(extra or [])
    if action in ("apply", "status", "render") and "--identity" not in rest:
        rest = ["--identity", current_infra(), *rest]
    args = [sys.executable, "-m", "fluid.replication.continuous", action, *rest]
    return subprocess.run(args, check=False).returncode


def cmd_backup(target: str = "all", extra: list[str] | None = None) -> int:
    load_root_env()
    args = [sys.executable, "-m", "fluid.backup.backup", target, *(extra or [])]
    return subprocess.run(args, check=False).returncode


def cmd_check(stack: str) -> int:
    return check_stack(stack)


def cmd_check_all() -> int:
    return check_all()


def find_orphan_fluid_volumes(
    stacks: dict[str, Any] | None = None,
    volumes: list[str] | None = None,
) -> list[str]:
    """Return local `fluid-*_*` Docker volumes whose stack/project is no longer declared."""
    st_map = stacks if stacks is not None else (load_all_stacks().get("stacks") or {})
    known_prefixes: set[str] = {"fluid-fluid_"}
    for name, st in st_map.items():
        known_prefixes.add(f"fluid-{name}_")
        if isinstance(st, dict):
            proj = str(st.get("project_name") or "").strip()
            if proj:
                known_prefixes.add(f"{proj}_")

    if volumes is None:
        r = subprocess.run(
            ["docker", "volume", "ls", "--format", "{{.Name}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if r.returncode != 0:
            return []
        vol_list = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    else:
        vol_list = list(volumes)

    orphans: list[str] = []
    for vol in sorted(vol_list):
        if not vol.startswith("fluid-") or "_" not in vol:
            continue
        if any(vol.startswith(pref) for pref in known_prefixes):
            continue
        orphans.append(vol)
    return orphans


def cmd_prune_volumes(*, dry_run: bool = False) -> int:
    """Safely remove unmounted `fluid-*_*` Docker volumes belonging to removed stacks."""
    orphans = find_orphan_fluid_volumes()
    removed: list[str] = []
    would_remove: list[str] = []
    skipped_in_use: list[str] = []
    failed: dict[str, str] = {}

    for vol in orphans:
        chk = subprocess.run(
            ["docker", "ps", "-a", "--filter", f"volume={vol}", "-q"],
            capture_output=True,
            text=True,
            check=False,
        )
        if (chk.stdout or "").strip():
            skipped_in_use.append(vol)
            continue
        if dry_run:
            would_remove.append(vol)
            continue
        rm = subprocess.run(
            ["docker", "volume", "rm", vol],
            capture_output=True,
            text=True,
            check=False,
        )
        if rm.returncode == 0:
            removed.append(vol)
            fluidlog.notice("pruned orphan volume=%s", vol)
        else:
            failed[vol] = (rm.stderr or rm.stdout or f"rc={rm.returncode}").strip()[:200]

    print(
        json.dumps(
            {
                "ok": not failed,
                "dry_run": dry_run,
                "removed": removed,
                "would_remove": would_remove,
                "skipped_in_use": skipped_in_use,
                "failed": failed,
            },
            indent=2,
        )
    )
    return 0 if not failed else 1
