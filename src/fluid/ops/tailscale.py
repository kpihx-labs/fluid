#!/usr/bin/env python3
"""Tailscale presence witness for decentralized anti-split-brain failover (no quorum).

Verifies two facts using local ``tailscale status --json``:
  1. Local node (``Self``) is genuinely connected to the tailnet (``Online=True``,
     ``BackendState=Running``). If not, local node is isolated and MUST NOT adopt.
  2. If the current holder peer is ``Online=False``, require ``now - LastSeen >= grace_sec``
     so a short reboot never triggers spurious failover. If ``Online=True``, allow the
     caller's HTTP liveness/orphan check to decide (covers crashed daemon on an online host).
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from typing import Any


def tailscale_status(timeout: float = 3.0) -> dict | None:
    """Return parsed ``tailscale status --json``, or None on error/timeout."""
    try:
        res = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _infra_map(infras: dict) -> dict[str, dict]:
    """Accept both ``{"infras": {...}}`` and plain ``{name: meta}`` shapes."""
    if not isinstance(infras, dict):
        return {}
    inner = infras.get("infras")
    source = inner if isinstance(inner, dict) else infras
    return {k: v for k, v in source.items() if isinstance(v, dict)}


def _norm(value: Any) -> str:
    return str(value or "").strip().lower().rstrip(".")


def _self_isolated(data: dict | None) -> bool:
    if not isinstance(data, dict):
        return True
    self_node = data.get("Self") or {}
    if not isinstance(self_node, dict):
        return True
    return self_node.get("Online") is not True or data.get("BackendState") != "Running"


def _parse_rfc3339(ts: Any) -> datetime | None:
    raw = str(ts or "").strip()
    if not raw or raw.startswith("0001-01-01"):
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _match_peer(holder: str, infras: dict, peers: dict) -> dict | None:
    """Match a Tailscale peer by IP intersection, DNSName prefix, or HostName."""
    if not isinstance(peers, dict):
        return None
    meta = _infra_map(infras).get(holder) or {}
    ips = {str(ip).strip() for ip in (meta.get("tailscale_ips") or []) if ip}
    dns_exact = {_norm(meta.get("magicdns"))} - {""}
    names = {_norm(holder), _norm(meta.get("hostname"))} - {""}

    for peer in peers.values():
        if not isinstance(peer, dict):
            continue
        peer_ips = {str(ip).strip() for ip in (peer.get("TailscaleIPs") or []) if ip}
        if ips and (ips & peer_ips):
            return peer
        dns = _norm(peer.get("DNSName"))
        if dns and (dns in dns_exact or any(dns == n or dns.startswith(n + ".") for n in names)):
            return peer
        if _norm(peer.get("HostName")) in names:
            return peer
    return None


def check_failover_witness(
    holder: str,
    infras: dict,
    grace_sec: float,
    status_data: dict | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    """Decide whether the local node may proceed with orphan takeover of ``holder``."""
    data = status_data if status_data is not None else tailscale_status()
    if _self_isolated(data):
        return {"allow": False, "reason": "self_isolated"}

    peer = _match_peer(holder, infras, (data or {}).get("Peer") or {})
    if peer is None:
        return {"allow": False, "reason": "peer_unknown"}

    if peer.get("Online") is True:
        return {"allow": True, "reason": "peer_online_http_check"}

    last_seen = _parse_rfc3339(peer.get("LastSeen"))
    if last_seen is None:
        return {"allow": False, "reason": "last_seen_unknown"}

    ref_now = now or datetime.now(UTC)
    offline_sec = max(0.0, (ref_now - last_seen).total_seconds())
    rounded = round(offline_sec, 3)
    if offline_sec < float(grace_sec):
        return {"allow": False, "reason": "within_grace", "offline_sec": rounded}
    return {"allow": True, "reason": "peer_offline_past_grace", "offline_sec": rounded}


def peer_online(status_data: dict | None, infras: dict, peer: str) -> bool:
    """True when local node is online and named ``peer`` is reported Online=True."""
    data = status_data if status_data is not None else tailscale_status()
    if _self_isolated(data):
        return False
    matched = _match_peer(peer, infras, (data or {}).get("Peer") or {})
    return bool(matched and matched.get("Online") is True)


def is_peer_online(
    peer_name: str,
    infras: dict[str, Any],
    status_data: dict[str, Any] | None = None,
) -> bool:
    """Compatibility wrapper for callers using the legacy argument order."""
    return peer_online(status_data, infras, peer_name)


def is_peer_known_offline(
    peer_name: str,
    infras: dict[str, Any],
    status_data: dict[str, Any] | None = None,
) -> bool:
    """True ONLY when Tailscale is running, self is online, AND peer is Online=False."""
    data = status_data if status_data is not None else tailscale_status()
    if _self_isolated(data):
        return False
    matched = _match_peer(peer_name, infras, (data or {}).get("Peer") or {})
    return bool(matched is not None and matched.get("Online") is False)
