"""Unified Fluid operations registry — single source of truth for CLI and /api/v1.

Every Fluid operation is declared once here with its schema, safety classification,
execution kind (sync vs async job), CLI mapping, and handler. Both `fluid` CLI and
`/api/v1/ops/{name}` dispatch through this registry, and `tests/test_parity.py`
enforces 100% parity between CLI groups, registry operations, and API endpoints.
"""

from __future__ import annotations

import contextlib
import io
import os
from dataclasses import dataclass, field
from typing import Any, Callable

from fluid.core import notify as fluid_notify
from fluid.core.compose import tailscale_ready
from fluid.ops import placement
from fluid.replication.bundle import cmd_bundle_sync
from fluid.replication.snapshot import snapshot_push

OpHandler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class OperationSpec:
    name: str
    group: str
    summary: str
    cli_usage: str
    mutating: bool = False
    danger: str = "safe"  # safe | confirm | destructive
    kind: str = "sync"  # sync | job
    targets_infra: bool = True
    params: dict[str, Any] = field(default_factory=dict)
    handler: OpHandler | None = None

    def to_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "group": self.group,
            "summary": self.summary,
            "cli_usage": self.cli_usage,
            "mutating": self.mutating,
            "danger": self.danger,
            "kind": self.kind,
            "targets_infra": self.targets_infra,
            "params": self.params,
        }


def _capture_rc(fn: Callable[[], int], *, hitl_yes: bool = False) -> dict[str, Any]:
    """Run a CLI-style handler capturing stdout/stderr and exit code."""
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    prev_yes = os.environ.get("FLUID_HITL_YES")
    if hitl_yes:
        os.environ["FLUID_HITL_YES"] = "1"
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = int(fn())
    finally:
        if hitl_yes:
            if prev_yes is None:
                os.environ.pop("FLUID_HITL_YES", None)
            else:
                os.environ["FLUID_HITL_YES"] = prev_yes
    return {
        "ok": rc == 0,
        "rc": rc,
        "stdout": out_buf.getvalue(),
        "stderr": err_buf.getvalue(),
    }


def _op_ready(_params: dict[str, Any]) -> dict[str, Any]:
    return _capture_rc(tailscale_ready)


def _op_status(params: dict[str, Any]) -> dict[str, Any]:
    sub = str(params.get("sub") or "overview").strip()
    if sub in ("", "overview"):
        return _capture_rc(placement.cmd_status_overview)
    if sub == "peers":
        return _capture_rc(placement.cmd_peers)
    if sub == "leases":
        return _capture_rc(placement.cmd_leases)
    if sub == "auto":
        return _capture_rc(lambda: placement.cmd_auto("status"))
    if sub == "all":
        return _capture_rc(placement.cmd_check_all)
    return _capture_rc(lambda: placement.cmd_check(sub))


def _op_where(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    return _capture_rc(lambda: placement.cmd_where(stack))


def _op_place(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    soft = bool(params.get("soft", False))
    force = bool(params.get("force", False))
    yes = bool(params.get("yes", True))
    from_peer = str(params.get("from_peer") or "").strip()
    return _capture_rc(
        lambda: placement.cmd_place(
            stack, soft=soft, force=force, yes=yes, from_peer=from_peer
        ),
        hitl_yes=yes,
    )


def _op_place_all(params: dict[str, Any]) -> dict[str, Any]:
    soft = bool(params.get("soft", False))
    force = bool(params.get("force", False))
    yes = bool(params.get("yes", True))
    return _capture_rc(
        lambda: placement.cmd_place_all(soft=soft, force=force, yes=yes),
        hitl_yes=yes,
    )


def _op_place_adopt(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    return _capture_rc(lambda: placement.cmd_adopt(stack), hitl_yes=True)


def _op_place_hold(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    return _capture_rc(lambda: placement.cmd_hold_only(stack), hitl_yes=True)


def _op_release(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    return _capture_rc(lambda: placement.cmd_release(stack), hitl_yes=True)


def _op_release_all(_params: dict[str, Any]) -> dict[str, Any]:
    return _capture_rc(placement.cmd_release_all, hitl_yes=True)


def _op_move(params: dict[str, Any]) -> dict[str, Any]:
    """Move a stack from its current holder to the target infra (supports dry_run)."""
    stack = str(params.get("stack") or "").strip()
    from_peer = str(params.get("from_peer") or "").strip()
    dry_run = bool(params.get("dry_run", False))
    force = bool(params.get("force", True))
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    if dry_run:
        return {
            "ok": True,
            "rc": 0,
            "dry_run": True,
            "plan": [
                f"1. Verify replication / snapshot state for stack '{stack}'",
                f"2. Request step-down on previous holder ({from_peer or 'auto-detected'})",
                f"3. Acquire lease (epoch++) and run `docker compose up -d` for '{stack}' on target infra",
                f"4. Verify stack health and notify mesh peers",
            ],
        }
    return _capture_rc(
        lambda: placement.cmd_place(
            stack, soft=False, force=force, yes=True, from_peer=from_peer
        ),
        hitl_yes=True,
    )


def _op_watch(_params: dict[str, Any]) -> dict[str, Any]:
    return _capture_rc(placement.cmd_watch)


def _op_auto(params: dict[str, Any]) -> dict[str, Any]:
    action = str(params.get("action") or "status").strip()
    if action not in ("on", "off", "status"):
        return {"ok": False, "rc": 2, "error": "action must be on|off|status"}
    return _capture_rc(lambda: placement.cmd_auto(action))


def _op_deploy(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    return _capture_rc(lambda: placement.cmd_deploy(stack), hitl_yes=True)


def _op_setup(params: dict[str, Any]) -> dict[str, Any]:
    action = str(params.get("action") or "status").strip()
    if action not in ("install", "status"):
        return {"ok": False, "rc": 2, "error": "action must be install|status"}
    extra = list(params.get("args") or [])
    return _capture_rc(lambda: placement.cmd_setup(action, extra), hitl_yes=True)


def _op_ci(params: dict[str, Any]) -> dict[str, Any]:
    action = str(params.get("action") or "validate").strip()
    if action not in ("validate", "list", "render"):
        return {"ok": False, "rc": 2, "error": "action must be validate|list|render"}
    extra = list(params.get("args") or [])
    return _capture_rc(lambda: placement.cmd_ci(action, extra))


def _op_reload(_params: dict[str, Any]) -> dict[str, Any]:
    return _capture_rc(placement.cmd_reload)


def _op_snapshot(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    if not stack:
        return {"ok": False, "rc": 2, "error": "stack is required"}
    dry_run = bool(params.get("dry_run", False))
    force = bool(params.get("force", False))
    return _capture_rc(lambda: snapshot_push(stack, dry_run=dry_run, force=force))


def _op_continuous(params: dict[str, Any]) -> dict[str, Any]:
    action = str(params.get("action") or "status").strip()
    extra = list(params.get("args") or [])
    return _capture_rc(lambda: placement.cmd_continuous(action, extra))


def _op_backup(params: dict[str, Any]) -> dict[str, Any]:
    target = str(params.get("target") or "all").strip()
    extra = list(params.get("args") or [])
    return _capture_rc(lambda: placement.cmd_backup(target, extra))


def _op_failback(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    return _capture_rc(lambda: placement.cmd_failback(stack), hitl_yes=True)


def _op_bundle_sync(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    force = bool(params.get("force", False))
    return _capture_rc(lambda: cmd_bundle_sync(stack, force=force))


def _op_prepull(params: dict[str, Any]) -> dict[str, Any]:
    stack = str(params.get("stack") or "").strip()
    return _capture_rc(lambda: placement.cmd_prepull(stack))


def _op_prune_volumes(params: dict[str, Any]) -> dict[str, Any]:
    dry_run = bool(params.get("dry_run", False))
    return _capture_rc(lambda: placement.cmd_prune_volumes(dry_run=dry_run))


def _op_notify_test(params: dict[str, Any]) -> dict[str, Any]:
    title = str(params.get("title") or "Fluid Notification Test").strip()
    body = str(params.get("body") or "Test message from Fluid control plane.").strip()
    severity = str(params.get("severity") or "info").strip()
    infra = str(params.get("infra") or "").strip()
    res = fluid_notify.send_event(
        title=title,
        body=body,
        severity=severity,
        infra=infra,
        op="notify.test",
    )
    return {"rc": 0 if res.get("ok") else 1, **res}


OPERATIONS: dict[str, OperationSpec] = {
    op.name: op
    for op in (
        OperationSpec(
            name="ready",
            group="status",
            summary="Check Tailscale connectivity",
            cli_usage="fluid status ready",
            mutating=False,
            danger="safe",
            kind="sync",
            handler=_op_ready,
        ),
        OperationSpec(
            name="status",
            group="status",
            summary="Inspect local API, peers, leases, or stack status",
            cli_usage="fluid status [overview|peers|leases|all|<stack>]",
            mutating=False,
            danger="safe",
            kind="sync",
            params={"sub": {"type": "string", "default": "overview"}},
            handler=_op_status,
        ),
        OperationSpec(
            name="where",
            group="status",
            summary="Show active lease holder for a stack",
            cli_usage="fluid status where <stack>",
            mutating=False,
            danger="safe",
            kind="sync",
            params={"stack": {"type": "string", "required": True}},
            handler=_op_where,
        ),
        OperationSpec(
            name="place",
            group="place",
            summary="Place a stack on the target infra (with optional soft/force/from_peer)",
            cli_usage="fluid place <stack> [--soft|--force] [--from <peer>] [--yes]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={
                "stack": {"type": "string", "required": True},
                "soft": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
                "yes": {"type": "boolean", "default": True},
                "from_peer": {"type": "string", "default": ""},
            },
            handler=_op_place,
        ),
        OperationSpec(
            name="place.all",
            group="place",
            summary="Place all eligible stacks on the target infra",
            cli_usage="fluid place all [--soft|--force] [--yes]",
            mutating=True,
            danger="destructive",
            kind="job",
            params={
                "soft": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
                "yes": {"type": "boolean", "default": True},
            },
            handler=_op_place_all,
        ),
        OperationSpec(
            name="place.adopt",
            group="place",
            summary="Adopt an already-running local compose stack",
            cli_usage="fluid place adopt <stack>",
            mutating=True,
            danger="confirm",
            kind="job",
            params={"stack": {"type": "string", "required": True}},
            handler=_op_place_adopt,
        ),
        OperationSpec(
            name="place.hold",
            group="place",
            summary="Acquire lease without running docker compose",
            cli_usage="fluid place hold <stack>",
            mutating=True,
            danger="confirm",
            kind="sync",
            params={"stack": {"type": "string", "required": True}},
            handler=_op_place_hold,
        ),
        OperationSpec(
            name="release",
            group="place",
            summary="Stop a stack locally and release its lease",
            cli_usage="fluid place release <stack>",
            mutating=True,
            danger="destructive",
            kind="job",
            params={"stack": {"type": "string", "required": True}},
            handler=_op_release,
        ),
        OperationSpec(
            name="release.all",
            group="place",
            summary="Stop all local stacks and release all leases",
            cli_usage="fluid place release all",
            mutating=True,
            danger="destructive",
            kind="job",
            handler=_op_release_all,
        ),
        OperationSpec(
            name="place.failback",
            group="place",
            summary="Sync and return held stack(s) to a higher-priority primary carrier",
            cli_usage="fluid place failback [stack]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={"stack": {"type": "string", "default": ""}},
            handler=_op_failback,
        ),
        OperationSpec(
            name="move",
            group="place",
            summary="Move a stack from another infra to this infra (supports dry_run)",
            cli_usage="fluid place <stack> --force --from <peer> --yes",
            mutating=True,
            danger="destructive",
            kind="job",
            params={
                "stack": {"type": "string", "required": True},
                "from_peer": {"type": "string", "default": ""},
                "dry_run": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": True},
            },
            handler=_op_move,
        ),
        OperationSpec(
            name="watch",
            group="watch",
            summary="Run one-shot zombie sweep + edge ensure + auto-adopt scan",
            cli_usage="fluid watch",
            mutating=True,
            danger="safe",
            kind="job",
            handler=_op_watch,
        ),
        OperationSpec(
            name="auto",
            group="config",
            summary="Toggle or inspect auto-failover (on|off|status)",
            cli_usage="fluid config auto [on|off|status]",
            mutating=True,
            danger="confirm",
            kind="sync",
            params={"action": {"type": "string", "enum": ["on", "off", "status"], "default": "status"}},
            handler=_op_auto,
        ),
        OperationSpec(
            name="deploy",
            group="deploy",
            summary="Trigger remote/local deploy via Fluid API",
            cli_usage="fluid deploy [stack]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={"stack": {"type": "string", "default": ""}},
            handler=_op_deploy,
        ),
        OperationSpec(
            name="setup",
            group="setup",
            summary="Install or inspect systemd --user timers and Syncthing",
            cli_usage="fluid setup [install|status]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={
                "action": {"type": "string", "enum": ["install", "status"], "default": "status"},
                "args": {"type": "array", "default": []},
            },
            handler=_op_setup,
        ),
        OperationSpec(
            name="ci",
            group="config",
            summary="Validate, list, or render external CI contracts",
            cli_usage="fluid config ci [validate|list|render]",
            mutating=False,
            danger="safe",
            kind="sync",
            params={
                "action": {"type": "string", "enum": ["validate", "list", "render"], "default": "validate"},
                "args": {"type": "array", "default": []},
            },
            handler=_op_ci,
        ),
        OperationSpec(
            name="reload",
            group="config",
            summary="Trigger mesh configuration reload",
            cli_usage="fluid config reload",
            mutating=True,
            danger="safe",
            kind="sync",
            handler=_op_reload,
        ),
        OperationSpec(
            name="snapshot",
            group="sync",
            summary="Snapshot volumes and stream to K successors over HTTP (+Restic)",
            cli_usage="fluid sync snapshot <stack> [--dry-run] [--force|-f]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={
                "stack": {"type": "string", "required": True},
                "dry_run": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
            },
            handler=_op_snapshot,
        ),
        OperationSpec(
            name="continuous",
            group="sync",
            summary="Manage Syncthing continuous replication (status|apply|list|render)",
            cli_usage="fluid sync continuous [status|apply|list|render]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={
                "action": {"type": "string", "enum": ["status", "apply", "list", "render"], "default": "status"},
                "args": {"type": "array", "default": []},
            },
            handler=_op_continuous,
        ),
        OperationSpec(
            name="sync.bundle",
            group="sync",
            summary="Push/pull external app bundles to/from K successors (SHA-256)",
            cli_usage="fluid sync bundle [stack] [--force|-f]",
            mutating=True,
            danger="safe",
            kind="job",
            params={
                "stack": {"type": "string", "default": ""},
                "force": {"type": "boolean", "default": False},
            },
            handler=_op_bundle_sync,
        ),
        OperationSpec(
            name="sync.prepull",
            group="sync",
            summary="Pre-pull Docker images for standby stacks on this carrier",
            cli_usage="fluid sync prepull [stack]",
            mutating=True,
            danger="safe",
            kind="job",
            params={"stack": {"type": "string", "default": ""}},
            handler=_op_prepull,
        ),
        OperationSpec(
            name="sync.prune_volumes",
            group="sync",
            summary="Remove unmounted fluid-* Docker volumes belonging to deleted stacks",
            cli_usage="fluid sync prune-volumes [--dry-run|-n]",
            mutating=True,
            danger="confirm",
            kind="sync",
            params={"dry_run": {"type": "boolean", "default": False}},
            handler=_op_prune_volumes,
        ),
        OperationSpec(
            name="backup",
            group="backup",
            summary="Run GPG-encrypted backup(s) for a stack or all stacks",
            cli_usage="fluid backup [stack|all]",
            mutating=True,
            danger="confirm",
            kind="job",
            params={
                "target": {"type": "string", "default": "all"},
                "args": {"type": "array", "default": []},
            },
            handler=_op_backup,
        ),
        OperationSpec(
            name="notify.test",
            group="config",
            summary="Send a test notification via the centralized Telegram notifier",
            cli_usage="fluid config notify test [message]",
            mutating=True,
            danger="safe",
            kind="sync",
            params={
                "title": {"type": "string", "default": "Fluid Notification Test"},
                "body": {"type": "string", "default": "Test message from Fluid control plane."},
                "severity": {"type": "string", "enum": ["info", "ok", "warn", "error"], "default": "info"},
            },
            handler=_op_notify_test,
        ),
    )
}

CLI_GROUPS: tuple[str, ...] = (
    "status",
    "place",
    "sync",
    "backup",
    "watch",
    "config",
    "setup",
    "deploy",
)


def list_operations() -> list[dict[str, Any]]:
    return [spec.to_schema() for spec in OPERATIONS.values()]


def get_operation(name: str) -> OperationSpec | None:
    return OPERATIONS.get(name)


def run_operation(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = OPERATIONS.get(name)
    if spec is None or spec.handler is None:
        return {"ok": False, "rc": 2, "error": f"unknown operation: {name}"}
    return spec.handler(dict(params or {}))
