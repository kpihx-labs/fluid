#!/usr/bin/env python3
"""Zombie compose guard — pure decision logic (no Docker I/O).

Guarantee: a single-writer stack must not keep compose running on a node that is
not the active local holder (source=local, status running|starting, holder=self).

Used by fluid.sh watch (fluid_sweep_zombies) and unit tests.
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, SCRIPTS, ensure_import_path  # noqa: E402

ensure_import_path()


from typing import Any


def should_stop_local_compose(
    *,
    placement: str,
    identity: str,
    lease: dict[str, Any] | None,
    compose_up: bool,
) -> bool:
    """Return True if this node must compose-down the stack (zombie / waste).

    - replicated: never auto-stop (multi-node OK)
    - compose not up: nothing to stop
    - active local holder (us): keep running
    - otherwise: stop (other holder, signal-only, absent, expired, wrong holder)
    """
    if (placement or "single-writer") == "replicated":
        return False
    if not compose_up:
        return False
    if not lease:
        return True
    source = lease.get("source")
    holder = lease.get("holder")
    status = lease.get("status")
    if (
        source == "local"
        and holder == identity
        and status in ("running", "starting")
    ):
        return False
    return True


def scenario_a_loses_b_takes_a_returns() -> dict[str, Any]:
    """Simulate: A held → B takes → A still has compose up with stale/absent lease.

    Returns decision for node A after B became holder.
    """
    identity_a = "node-a"
    # After fencing / partition heal: A has no local hold (lease dropped or signal of B)
    lease_on_a = {
        "service": "postgres",
        "holder": "node-b",
        "status": "running",
        "source": "signal",
        "fresh": True,
        "epoch": 5,
    }
    stop = should_stop_local_compose(
        placement="single-writer",
        identity=identity_a,
        lease=lease_on_a,
        compose_up=True,
    )
    return {
        "identity": identity_a,
        "compose_up_before": True,
        "must_stop": stop,
        "compose_up_after_guarantee": False if stop else True,
        "lease": lease_on_a,
    }


def decide_cli(identity: str, placement: str, lease_json: str) -> int:
    """CLI for lib.sh: print 1/0 whether compose must stop. Exit 0 always."""
    import json

    try:
        lease: dict[str, Any] | None = json.loads(lease_json or "{}")
    except json.JSONDecodeError:
        lease = None
    if not lease or lease.get("error"):
        lease = None
    stop = should_stop_local_compose(
        placement=placement,
        identity=identity,
        lease=lease,
        compose_up=True,
    )
    print("1" if stop else "0")
    return 0


if __name__ == "__main__":
    import sys

    if len(sys.argv) >= 2 and sys.argv[1] == "decide":
        # zombie_guard.py decide <identity> <placement> <lease_json>
        raise SystemExit(
            decide_cli(
                sys.argv[2] if len(sys.argv) > 2 else "",
                sys.argv[3] if len(sys.argv) > 3 else "single-writer",
                sys.argv[4] if len(sys.argv) > 4 else "{}",
            )
        )
    raise SystemExit("usage: zombie_guard.py decide <identity> <placement> <lease_json>")
