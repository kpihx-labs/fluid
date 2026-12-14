"""Peer API base URL resolution for Fluid mesh probes.

Order of preference (per infra entry in ``assets/infras.json``):

1. ``magicdns`` (if set) — works when MagicDNS / accept-dns resolves the name
2. each ``tailscale_ips`` entry — works when LAN resolvers cannot resolve ``*.ts.net``

Callers that perform HTTP must walk ``peer_base_candidates`` (or use a probe
helper that does) so MagicDNS failure does not skip a reachable Tailscale IP.
A single ``peer_base`` remains the *preferred* URL for display / primary hint.

Mesh alignment scopes
---------------------
* ``local`` — used by ``fluid.sh place`` / release / hold-only: verify only this
  host's Fluid API (``127.0.0.1``). Unreachable remote carriers are irrelevant.
* ``mesh`` — used by failover / takeover tooling: probe stack carriers; dual-writer
  still fails; unreachable peers are **warnings only** (never roll back a place).
"""

from __future__ import annotations

from typing import Any


def peer_host_candidates(meta: dict[str, Any] | None) -> list[str]:
    """Ordered unique hosts for one infra: MagicDNS first, then Tailscale IPs."""
    meta = meta or {}
    hosts: list[str] = []
    seen: set[str] = set()

    def add(host: Any) -> None:
        if not isinstance(host, str):
            return
        h = host.strip()
        if not h or h in seen:
            return
        seen.add(h)
        hosts.append(h)

    add(meta.get("magicdns"))
    for ip in meta.get("tailscale_ips") or []:
        add(ip)
    return hosts


def peer_meta(infra: dict[str, Any], name: str) -> dict[str, Any]:
    return (infra.get("infras") or {}).get(name) or {}


def peer_base_candidates(
    infra: dict[str, Any], name: str, port: int
) -> list[str]:
    """All ``http://host:port`` candidates for ``name``, preference order."""
    hosts = peer_host_candidates(peer_meta(infra, name))
    return [f"http://{h}:{int(port)}" for h in hosts]


def peer_primary_base(infra: dict[str, Any], name: str, port: int) -> str | None:
    """Preferred single base (MagicDNS if set, else first Tailscale IP)."""
    bases = peer_base_candidates(infra, name, port)
    return bases[0] if bases else None


def evaluate_mesh_alignment(
    *,
    expect: str | None,
    locals_found: list[dict[str, Any]],
    unreachable: list[str] | None = None,
    scope: str = "local",
) -> dict[str, Any]:
    """Pure mesh-align decision from probe results (unit-testable).

    ``scope=local``: only local-holder expectations matter; ``unreachable`` is
    ignored for alignment (place must not depend on other infras).

    ``scope=mesh``: dual-writer / unexpected holder still fail; unreachable peers
    are reported as warnings and do **not** set ``unknown_dirty``.
    """
    unreachable = list(unreachable or [])
    dual = len(locals_found) > 1
    unexpected = False
    if expect == "none":
        unexpected = len(locals_found) > 0
    elif expect:
        unexpected = not (
            len(locals_found) == 1 and locals_found[0].get("holder") == expect
        )
    else:
        unexpected = dual

    # Unreachable never blocks alignment (place is local-only; mesh warns only).
    unknown_dirty = False
    aligned = (not dual) and (not unexpected)
    warnings: list[str] = []
    if scope == "mesh" and unreachable:
        warnings = [f"unreachable:{p}" for p in unreachable]
    return {
        "expect": expect,
        "scope": scope,
        "local_holders": locals_found,
        "unreachable": unreachable,
        "dual_writer": dual,
        "unexpected_holder": unexpected,
        "unknown_dirty": unknown_dirty,
        "aligned": aligned,
        "warnings": warnings,
    }
