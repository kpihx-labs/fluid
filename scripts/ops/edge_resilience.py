#!/usr/bin/env python3
"""Public-edge resilience helpers — pure logic (no Docker / Cloudflare I/O).

Doctrine (stacks.jsonc):
  - traefik + cloudflared are placement=replicated on Docker carriers
  - Cloudflare Tunnel ingress (live SOT) = https://traefik:443 noTLSVerify on Docker proxy
  - Multi-connector cloudflared only helps if each connector has a local Traefik

Used by fluid.sh watch (ensure local edge) and unit tests.
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ensure_import_path  # noqa: E402

ensure_import_path()

from typing import Any

# Stacks that form the public edge (must stay up on every Docker carrier).
EDGE_STACKS = ("traefik", "cloudflared")


def should_ensure_local_edge(
    *,
    stack: str,
    placement: str,
    is_carrier: bool,
    compose_up: bool,
) -> bool:
    """True when watch must compose-up this edge stack locally (no HITL)."""
    if stack not in EDGE_STACKS:
        return False
    if (placement or "") != "replicated":
        return False
    if not is_carrier:
        return False
    return not compose_up


def public_path_alive(*, replica_traefik_up: dict[str, bool]) -> bool:
    """True if at least one carrier still has Traefik up (tunnel can land somewhere)."""
    return any(bool(v) for v in replica_traefik_up.values())


def scenario_traefik_holder_falls_successor_keeps_edge() -> dict[str, Any]:
    """Simulate: pve Traefik dies; ubuntu Traefik stays up; zombie must not stop ubuntu.

    Models Cloudflare multi-connector failover: traffic can move to ubuntu's
    cloudflared→https://traefik:443 path while pve is down.
    """
    carriers = ["node-a", "node-b"]
    # After crash: only ubuntu still runs Traefik
    traefik_up = {
        "node-a": False,
        "node-b": True,
    }
    from zombie_guard import should_stop_local_compose

    # Replicated Traefik on ubuntu must never be swept as zombie
    stop_ubuntu = should_stop_local_compose(
        placement="replicated",
        identity="node-b",
        lease=None,
        compose_up=True,
    )
    # pve is down — ensure would restart Traefik there when host recovers
    ensure_pve = should_ensure_local_edge(
        stack="traefik",
        placement="replicated",
        is_carrier=True,
        compose_up=False,
    )
    ensure_ubuntu = should_ensure_local_edge(
        stack="traefik",
        placement="replicated",
        is_carrier=True,
        compose_up=True,
    )
    alive = public_path_alive(replica_traefik_up=traefik_up)
    return {
        "carriers": carriers,
        "traefik_up": traefik_up,
        "zombie_stops_ubuntu": stop_ubuntu,
        "ensure_pve": ensure_pve,
        "ensure_ubuntu": ensure_ubuntu,
        "public_path_alive": alive,
        "ok": (not stop_ubuntu) and ensure_pve and (not ensure_ubuntu) and alive,
    }


if __name__ == "__main__":
    raise SystemExit("edge_resilience.py is a library — see test/test_edge_resilience.py")
