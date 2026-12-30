#!/usr/bin/env python3
"""Tailscale presence witness for decentralized anti-split-brain failover (no quorum).

Verifies two facts using local `tailscale status --json`:
  1. Local node (`Self`) is genuinely connected to the tailnet (`Online=True`,
     `BackendState=Running`). If not, local node is isolated and MUST NOT adopt.
  2. If the current holder peer is `Online=False`, require `now - LastSeen >= grace_sec`
     so a short reboot never triggers spurious failover. If `Online=True`, allow the
     caller's HTTP liveness/orphan check to decide (covers crashed daemon on an online host).
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from typing import Any


def tailscale_status(timeout: float = 3.0) -> dict[str, Any] | None:
    """Return parsed `tailscale status --json`, or None on error/timeout."""
    try:
        r = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _parse_rfc3339(ts: str) -> datetime | None:
    raw = (ts or "").strip()
    if not raw or raw.startswith("0001-01-01"):
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _match_peer(
    holder: str, infras: dict[str, Any], peers: dict[str, Any]
) -> dict[str, Any] | None:
    meta = ((infras.get("infras") or {}).get(holder) or {})
    ips = set(str(ip).strip() for ip in (meta.get("tailscale_ips") or []) if ip)
    mdns = str(meta.get("magicdns") or "").strip().rstrip(".").lower()
    host_l = holder.strip().lower()

    for p in peers.values():
        if not isinstance(p, dict):
            continue
        peer_ips = set(str(ip).strip() for ip in (p.get("TailscaleIPs") or []) if ip)
        if ips and (ips & peer_ips):
            return p
        dns = str(p.get("DNSName") or "").strip().rstrip(".").lower()
        if mdns and dns == mdns:
            return p
        if dns.split(".")[0] == host_l:
            return p
        if str(p.get("HostName") or "").strip().lower() == host_l:
            return p
    return None


def check_failover_witness(
    *,
    holder: str,
    infras: dict[str, Any],
    grace_sec: float = 90.0,
    status_data: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Decide if local node is allowed to proceed with orphan takeover of `holder`."""
    data = status_data if status_data is not None else tailscale_status()
    if not data:
        return {"allow": False, "reason": "self_isolated", "detail": "tailscale_status_unavailable"}

    backend = str(data.get("BackendState") or "")
    self_node = data.get("Self") or {}
    if backend != "Running" or self_node.get("Online") is not True:
        return {
            "allow": False,
            "reason": "self_isolated",
            "backend": backend,
            "self_online": bool(self_node.get("Online")),
        }

    peers = data.get("Peer") or {}
    peer = _match_peer(holder, infras, peers)
    if peer is None:
        return {"allow": True, "reason": "peer_unknown_http_check"}

    if peer.get("Online") is True:
        return {"allow": True, "reason": "peer_online_http_check"}

    last_seen = _parse_rfc3339(str(peer.get("LastSeen") or ""))
    if last_seen is None:
        return {"allow": True, "reason": "peer_offline_no_last_seen"}

    ref_now = now or datetime.now(UTC)
    offline_sec = max(0.0, (ref_now - last_seen).total_seconds())
    if offline_sec < max(0.0, float(grace_sec)):
        return {
            "allow": False,
            "reason": "within_grace",
            "offline_sec": round(offline_sec, 1),
            "grace_sec": float(grace_sec),
        }

    return {
        "allow": True,
        "reason": "peer_offline_past_grace",
        "offline_sec": round(offline_sec, 1),
        "grace_sec": float(grace_sec),
    }


def is_peer_online(
    peer_name: str,
    infras: dict[str, Any],
    status_data: dict[str, Any] | None = None,
) -> bool:
    """True when local node is online and `peer_name` is reported Online=True by Tailscale."""
    data = status_data if status_data is not None else tailscale_status()
    if not data:
        return False
    if str(data.get("BackendState") or "") != "Running":
        return False
    if (data.get("Self") or {}).get("Online") is not True:
        return False
    peer = _match_peer(peer_name, infras, data.get("Peer") or {})
    return bool(peer and peer.get("Online") is True)


def is_peer_known_offline(
    peer_name: str,
    infras: dict[str, Any],
    status_data: dict[str, Any] | None = None,
) -> bool:
    """True ONLY when Tailscale is running, self is online, AND `peer_name` is matched with Online=False."""
    data = status_data if status_data is not None else tailscale_status()
    if not data:
        return False
    if str(data.get("BackendState") or "") != "Running":
        return False
    if (data.get("Self") or {}).get("Online") is not True:
        return False
    peer = _match_peer(peer_name, infras, data.get("Peer") or {})
    return bool(peer is not None and peer.get("Online") is False)
