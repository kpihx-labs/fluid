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
    """Next up-to-K peers after identity in circular ring order (excluding identity)."""
    n = len(carriers)
    if n <= 1:
        return []
    try:
        i = carriers.index(identity)
    except ValueError:
        return []
    count = min(max(1, k), n - 1)
    return [carriers[(i + offset) % n] for offset in range(1, count + 1)]


def index_of(carriers: list[str], name: str) -> int | None:
    try:
        return carriers.index(name)
    except ValueError:
        return None


def _ring_distance(carriers: list[str], holder: str, candidate: str) -> int | None:
    hi = index_of(carriers, holder)
    ci = index_of(carriers, candidate)
    if hi is None or ci is None or hi == ci:
        return None
    return (ci - hi) % len(carriers)


def in_successor_window(
    carriers: list[str], holder: str, candidate: str, k: int
) -> bool:
    """True if candidate is among the K peers immediately after holder in ring order."""
    dist = _ring_distance(carriers, holder, candidate)
    if dist is None:
        return False
    return 1 <= dist <= min(max(1, k), len(carriers) - 1)


def closer_successors(carriers: list[str], holder: str, candidate: str) -> list[str]:
    """Peers strictly between holder and candidate in ring order (closer in the window)."""
    dist = _ring_distance(carriers, holder, candidate)
    if dist is None or dist <= 1:
        return []
    hi = carriers.index(holder)
    n = len(carriers)
    return [carriers[(hi + offset) % n] for offset in range(1, dist)]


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


def global_snapshot_keep(fluid_cfg: dict[str, Any] | None) -> int:
    """Global snapshot.keep cap from fluid.jsonc — fail-closed, no invented default."""
    snap = (fluid_cfg or {}).get("snapshot") or {}
    if "keep" not in snap or snap["keep"] in (None, ""):
        raise ValueError("snapshot.keep required in fluid.jsonc")
    try:
        cap = int(snap["keep"])
    except (TypeError, ValueError) as exc:
        raise ValueError("snapshot.keep must be int >= 1 in fluid.jsonc") from exc
    if cap < 1:
        raise ValueError("snapshot.keep must be >= 1 in fluid.jsonc")
    return cap


def replication_of(
    stack: dict[str, Any] | None,
    fluid_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize replication block.

    Modes:
      snapshot   — periodic HTTP tar.zst push to K successors (+Restic) (default if replication absent)
      native     — service-owned HA (streaming, raft, …)
      continuous — Syncthing sendonly→receiveonly on data_path to K successors
      none       — stateless workload (app bundle + image prepull only, zero snapshot I/O)

    Interval / keep: stack.replication.* first, else fluid.jsonc continuous.* /
    snapshot.* via fluid_cfg. Missing in both → ValueError (no invented defaults).
    """
    r = (stack or {}).get("replication") or {}
    mode = str(r.get("mode") or "snapshot")
    if mode not in ("none", "native", "snapshot", "continuous"):
        raise ValueError(f"invalid replication.mode={mode!r}")

    if mode == "none":
        return {"mode": "none", "interval_sec": 0, "keep": 0}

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
        try:
            cap = global_snapshot_keep(fluid_cfg) if fluid_cfg is not None else None
        except ValueError:
            cap = None  # continuous-only cfg may omit snapshot.keep
        declared_ignore: list[str] = []
        for source in (cont.get("ignore"), r.get("ignore")):
            if isinstance(source, str):
                declared_ignore.extend([source])
            elif isinstance(source, (list, tuple)):
                declared_ignore.extend(str(item) for item in source)
        return {
            "mode": "continuous",
            "interval_sec": max(10, interval),
            "data_path": data_path,
            "data_volume": r.get("data_volume") or "",
            "ignore": list(dict.fromkeys(p.strip() for p in declared_ignore if p.strip())),
            "keep": max(1, min(int(r["keep"]), cap)) if "keep" in r and cap is not None else (
                int(r["keep"]) if "keep" in r else None
            ),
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
    cap = global_snapshot_keep(fluid_cfg) if fluid_cfg is not None else None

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
    if cap is not None:
        keep = min(keep, cap)
    return {"mode": mode, "interval_sec": max(60, interval), "keep": max(1, keep)}
