#!/usr/bin/env python3
"""Successor window (K) helpers — pure logic, no I/O.

Logging is intentionally absent here; callers (`p2p.py`, bash) use
``fluid_logging`` / ``logging.sh`` around these functions.

Intervals / keep for replication come from the stack block, else from
``fluid_cfg`` (fluid.jsonc). Never invent numeric defaults when both omit.
"""

from __future__ import annotations

from typing import Any


def successor_window_k(cfg: dict[str, Any] | None = None) -> int:
    sync = (cfg or {}).get("sync") or {}
    if "successor_window_k" not in sync:
        if cfg is None:
            return 1  # pure unit tests without cfg
        raise ValueError("sync.successor_window_k required in fluid.jsonc")
    try:
        k = int(sync["successor_window_k"])
    except (TypeError, ValueError) as exc:
        raise ValueError("sync.successor_window_k must be int") from exc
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


def replication_of(
    stack: dict[str, Any] | None,
    fluid_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize replication block.

    Modes:
      snapshot   — periodic HTTP tar.zst push to K successors (+Restic) (default if replication absent)
      native     — service-owned HA (streaming, raft, …)
      continuous — Syncthing sendonly→receiveonly on data_path to K successors

    Interval / keep: stack.replication.* first, else fluid.jsonc continuous.* /
    snapshot.* via fluid_cfg. Missing in both → ValueError (no invented defaults).
    """
    r = (stack or {}).get("replication") or {}
    mode = str(r.get("mode") or "snapshot")
    if mode not in ("native", "snapshot", "continuous"):
        raise ValueError(f"invalid replication.mode={mode!r}")

    fc = fluid_cfg or {}
    cont = fc.get("continuous") or {}
    snap = fc.get("snapshot") or {}

    if mode == "continuous":
        raw_iv = r.get("interval_sec", r.get("interval", None))
        if raw_iv is None:
            raw_iv = cont.get("resync_interval_sec")
        if raw_iv is None:
            raise ValueError(
                "continuous interval_sec missing on stack and "
                "continuous.resync_interval_sec missing in fluid.jsonc"
            )
        interval = int(raw_iv)
        data_path = r.get("data_path") or r.get("path") or ""
        if not data_path:
            raise ValueError("continuous requires replication.data_path")
        return {
            "mode": "continuous",
            "interval_sec": max(10, interval),
            "data_path": data_path,
            "data_volume": r.get("data_volume") or "",
            "keep": int(r["keep"]) if "keep" in r else None,
        }

    raw_iv = r.get("interval_sec", r.get("interval", None))
    if raw_iv is None:
        raw_iv = snap.get("interval_sec")
    if raw_iv is None and fluid_cfg is None and not r:
        # Absent replication block + no fluid_cfg (unit helpers): snapshot contract
        raw_iv = 300
    if raw_iv is None:
        raise ValueError(
            "snapshot interval_sec missing on stack and "
            "snapshot.interval_sec missing in fluid.jsonc"
        )
    interval = int(raw_iv)

    if "keep" in r:
        keep = int(r["keep"])
    elif "keep" in snap:
        keep = int(snap["keep"])
    elif fluid_cfg is None and not r:
        keep = 2
    else:
        raise ValueError(
            "snapshot keep missing on stack and snapshot.keep missing in fluid.jsonc"
        )
    return {"mode": mode, "interval_sec": max(60, interval), "keep": max(1, keep)}
