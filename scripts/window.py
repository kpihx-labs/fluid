#!/usr/bin/env python3
"""Successor window (K) helpers — pure logic, no I/O."""

from __future__ import annotations

from typing import Any


def successor_window_k(cfg: dict[str, Any] | None = None) -> int:
    sync = (cfg or {}).get("sync") or {}
    try:
        k = int(sync.get("successor_window_k", 1))
    except (TypeError, ValueError):
        k = 1
    return max(1, k)


def successors_of(carriers: list[str], identity: str, k: int) -> list[str]:
    """Next up-to-K peers after identity in carriers order."""
    try:
        i = carriers.index(identity)
    except ValueError:
        return []
    return carriers[i + 1 : i + 1 + max(1, k)]


def index_of(carriers: list[str], name: str) -> int | None:
    try:
        return carriers.index(name)
    except ValueError:
        return None


def in_successor_window(
    carriers: list[str], holder: str, candidate: str, k: int
) -> bool:
    """True if candidate is among the K peers immediately after holder."""
    hi = index_of(carriers, holder)
    ci = index_of(carriers, candidate)
    if hi is None or ci is None:
        return False
    return hi < ci <= hi + max(1, k)


def closer_successors(carriers: list[str], holder: str, candidate: str) -> list[str]:
    """Peers strictly between holder and candidate (closer in the window)."""
    hi = index_of(carriers, holder)
    ci = index_of(carriers, candidate)
    if hi is None or ci is None or ci <= hi:
        return []
    return carriers[hi + 1 : ci]


def decide_relay(
    *,
    carriers: list[str],
    identity: str,
    holder: str | None,
    k: int,
    holder_alive: bool,
    alive_between: dict[str, bool],
) -> dict[str, Any]:
    """Decide whether identity should take over.

    alive_between: map peer -> whether that closer successor is alive/holding.
    """
    if not holder:
        return {"action": "noop", "reason": "no_holder"}
    if holder == identity:
        return {"action": "noop", "reason": "am_holder"}
    if holder_alive:
        return {"action": "wait", "holder": holder, "reason": "holder_alive"}
    if not in_successor_window(carriers, holder, identity, k):
        return {"action": "noop", "reason": "outside_window", "k": k}

    for peer in closer_successors(carriers, holder, identity):
        if alive_between.get(peer):
            return {
                "action": "wait",
                "holder": peer,
                "reason": "closer_successor_alive",
            }

    return {
        "action": "take",
        "from": holder,
        "window": successors_of(carriers, holder, k),
        "k": k,
    }


def replication_of(stack: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize replication block (default snapshot / 5 min).

    Modes:
      snapshot   — periodic rsync to K successors (default if absent)
      native     — service-owned HA (streaming, raft, …)
      continuous — Syncthing sendonly→receiveonly on data_path to K successors
    """
    r = (stack or {}).get("replication") or {}
    mode = str(r.get("mode") or "snapshot")
    if mode not in ("native", "snapshot", "continuous"):
        mode = "snapshot"
    if mode == "continuous":
        try:
            interval = int(r.get("interval_sec") or r.get("interval") or 30)
        except (TypeError, ValueError):
            interval = 30
        return {
            "mode": "continuous",
            "interval_sec": max(10, interval),
            "data_path": r.get("data_path") or r.get("path") or "",
            "data_volume": r.get("data_volume") or "",
            "keep": int(r.get("keep") or 0) or None,
        }
    try:
        interval = int(r.get("interval_sec") or r.get("interval") or 300)
    except (TypeError, ValueError):
        interval = 300
    keep = int(r.get("keep") or 3)
    return {"mode": mode, "interval_sec": max(60, interval), "keep": max(1, keep)}
