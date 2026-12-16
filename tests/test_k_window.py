#!/usr/bin/env python3
"""Simulate K=2 failover: kill holder + successor #1 → #2 takes; #3 waits."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "core"))
from paths import ensure_import_path  # noqa: E402

ensure_import_path()

from window import decide_relay, successors_of  # noqa: E402


def run_scenario() -> list[dict]:
    carriers = ["node-a", "node-b", "kpihx-s25"]
    k = 2
    holder = "node-a"
    window = successors_of(carriers, holder, k)
    assert window == ["node-b", "kpihx-s25"], window

    results = []

    # Case A: holder alive — both wait
    for identity in window:
        d = decide_relay(
            carriers=carriers,
            identity=identity,
            holder=holder,
            k=k,
            holder_alive=True,
            alive_between={},
        )
        results.append({"case": "holder_alive", "identity": identity, **d})
        assert d["action"] == "wait", d

    # Case B: holder dead, #1 (ubuntu) alive — #1 takes, #2 waits for closer
    d1 = decide_relay(
        carriers=carriers,
        identity="node-b",
        holder=holder,
        k=k,
        holder_alive=False,
        alive_between={},
    )
    results.append({"case": "holder_dead_s1", "identity": "node-b", **d1})
    assert d1["action"] == "take", d1

    d2 = decide_relay(
        carriers=carriers,
        identity="kpihx-s25",
        holder=holder,
        k=k,
        holder_alive=False,
        alive_between={"node-b": True},
    )
    results.append({"case": "holder_dead_s1_alive", "identity": "kpihx-s25", **d2})
    assert d2["action"] == "wait" and d2["reason"] == "closer_successor_alive", d2

    # Case C: holder dead AND #1 dead — #2 takes relay (K=2 window)
    d3 = decide_relay(
        carriers=carriers,
        identity="kpihx-s25",
        holder=holder,
        k=k,
        holder_alive=False,
        alive_between={"node-b": False},
    )
    results.append({"case": "holder_and_s1_dead", "identity": "kpihx-s25", **d3})
    assert d3["action"] == "take", d3
    assert d3["from"] == holder

    # Case D: K=1 — s25 outside window even if ubuntu dead
    d4 = decide_relay(
        carriers=carriers,
        identity="kpihx-s25",
        holder=holder,
        k=1,
        holder_alive=False,
        alive_between={"node-b": False},
    )
    results.append({"case": "k1_s25_outside", "identity": "kpihx-s25", **d4})
    assert d4["action"] == "noop" and d4["reason"] == "outside_window", d4

    # Case E: after ubuntu takes (new holder), s25 is in ubuntu's K=2 window
    d5 = decide_relay(
        carriers=carriers,
        identity="kpihx-s25",
        holder="node-b",
        k=2,
        holder_alive=False,
        alive_between={},
    )
    results.append({"case": "new_holder_ubuntu_dead", "identity": "kpihx-s25", **d5})
    assert d5["action"] == "take", d5

    return results


def main() -> int:
    results = run_scenario()
    print(
        json.dumps(
            {"ok": True, "scenario": "K=2 kill holder+#1", "results": results}, indent=2
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as e:
        print(json.dumps({"ok": False, "error": str(e)}), file=sys.stderr)
        raise SystemExit(1)
