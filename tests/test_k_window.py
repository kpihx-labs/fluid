#!/usr/bin/env python3
"""K-window failover + circular ring order helpers (standalone + pytest)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops.window import (  # noqa: E402
    closer_successors,
    decide_relay,
    in_successor_window,
    successors_of,
)


def run_scenario() -> list[dict]:
    carriers = ["node-a", "node-b", "node-c"]
    k = 2
    holder = "node-a"
    window = successors_of(carriers, holder, k)
    assert window == ["node-b", "node-c"], window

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
        identity="node-c",
        holder=holder,
        k=k,
        holder_alive=False,
        alive_between={"node-b": True},
    )
    results.append({"case": "holder_dead_s1_alive", "identity": "node-c", **d2})
    assert d2["action"] == "wait" and d2["reason"] == "closer_successor_alive", d2

    # Case C: holder dead AND #1 dead — #2 takes relay (K=2 window)
    d3 = decide_relay(
        carriers=carriers,
        identity="node-c",
        holder=holder,
        k=k,
        holder_alive=False,
        alive_between={"node-b": False},
    )
    results.append({"case": "holder_and_s1_dead", "identity": "node-c", **d3})
    assert d3["action"] == "take", d3
    assert d3["from"] == holder

    # Case D: K=1 — android outside window even if ubuntu dead
    d4 = decide_relay(
        carriers=carriers,
        identity="node-c",
        holder=holder,
        k=1,
        holder_alive=False,
        alive_between={"node-b": False},
    )
    results.append({"case": "k1_android_outside", "identity": "node-c", **d4})
    assert d4["action"] == "noop" and d4["reason"] == "outside_window", d4

    # Case E: after ubuntu takes (new holder), android is in ubuntu's K=2 window
    d5 = decide_relay(
        carriers=carriers,
        identity="node-c",
        holder="node-b",
        k=2,
        holder_alive=False,
        alive_between={},
    )
    results.append({"case": "new_holder_ubuntu_dead", "identity": "node-c", **d5})
    assert d5["action"] == "take", d5

    return results


def run_circular_ring_cases() -> list[dict]:
    """Circular ring order: wrap-around, K cap, self-exclusion, graceful edge cases."""
    cases: list[dict] = []

    # 2-carrier ring: bidirectional replication / failover with K=1
    two = ["node-a", "node-b"]
    assert successors_of(two, "node-a", 1) == ["node-b"]
    assert successors_of(two, "node-b", 1) == ["node-a"]
    assert in_successor_window(two, "node-a", "node-b", 1) is True
    assert in_successor_window(two, "node-b", "node-a", 1) is True
    assert closer_successors(two, "node-b", "node-a") == []
    cases.append(
        {"case": "two_carrier_ring_order", "successors_a": successors_of(two, "node-a", 1),
         "successors_b": successors_of(two, "node-b", 1)}
    )
    for holder, identity in (("node-a", "node-b"), ("node-b", "node-a")):
        d = decide_relay(
            carriers=two,
            identity=identity,
            holder=holder,
            k=1,
            holder_alive=False,
            alive_between={},
        )
        assert d["action"] == "take" and d["from"] == holder, d
        assert d["window"] == [identity], d
        cases.append({"case": "two_carrier_failover", "holder": holder, **d})

    # 3-carrier wrap-around
    three = ["node-a", "node-b", "node-c"]
    assert successors_of(three, "node-c", 1) == ["node-a"]
    assert successors_of(three, "node-b", 1) == ["node-c"]
    assert in_successor_window(three, "node-c", "node-a", 1) is True
    assert in_successor_window(three, "node-c", "node-b", 1) is False
    assert in_successor_window(three, "node-c", "node-b", 2) is True
    cases.append(
        {"case": "three_carrier_wrap", "successors_c": successors_of(three, "node-c", 1)}
    )

    # K capped at n - 1
    assert successors_of(three, "node-b", 10) == ["node-c", "node-a"]
    assert successors_of(two, "node-a", 5) == ["node-b"]
    assert in_successor_window(three, "node-b", "node-a", 10) is True
    cases.append({"case": "k_capped", "successors_b": successors_of(three, "node-b", 10)})

    # holder == candidate always excluded, identity never in its own successors
    for carriers in (two, three):
        for name in carriers:
            assert name not in successors_of(carriers, name, 10)
            assert in_successor_window(carriers, name, name, 10) is False
            assert closer_successors(carriers, name, name) == []
    cases.append({"case": "self_excluded"})

    # closer_successors wraps around the ring
    four = ["node-a", "node-b", "node-c", "node-d"]
    assert closer_successors(four, "node-c", "node-a") == ["node-d"]
    assert closer_successors(four, "node-b", "node-a") == ["node-c", "node-d"]
    assert closer_successors(four, "node-d", "node-a") == []
    assert closer_successors(four, "node-c", "node-b") == ["node-d", "node-a"]
    cases.append(
        {"case": "closer_successors_wrap", "between_c_a": closer_successors(four, "node-c", "node-a")}
    )

    # decide_relay with wrap-around closer successor (c -> a -> b)
    d_wait = decide_relay(
        carriers=three,
        identity="node-b",
        holder="node-c",
        k=2,
        holder_alive=False,
        alive_between={"node-a": True},
    )
    assert d_wait["action"] == "wait" and d_wait["reason"] == "closer_successor_alive", d_wait
    d_take = decide_relay(
        carriers=three,
        identity="node-b",
        holder="node-c",
        k=2,
        holder_alive=False,
        alive_between={"node-a": False},
    )
    assert d_take["action"] == "take" and d_take["window"] == ["node-a", "node-b"], d_take
    cases.append({"case": "wrap_decide_relay", "wait": d_wait, "take": d_take})

    # n < 2 and unknown names
    for carriers in ([], ["node-a"]):
        assert successors_of(carriers, "node-a", 1) == []
        assert in_successor_window(carriers, "node-a", "node-a", 1) is False
    assert successors_of(three, "node-unknown", 1) == []
    assert in_successor_window(three, "node-unknown", "node-a", 1) is False
    assert in_successor_window(three, "node-a", "node-unknown", 1) is False
    assert closer_successors(three, "node-unknown", "node-a") == []
    assert closer_successors(three, "node-a", "node-unknown") == []
    cases.append({"case": "degenerate_and_unknown"})

    return cases


def test_circular_ring_cases() -> None:
    run_circular_ring_cases()


def main() -> int:
    results = run_scenario()
    circular = run_circular_ring_cases()
    print(
        json.dumps(
            {
                "ok": True,
                "scenario": "K=2 kill holder+#1",
                "results": results,
                "circular_cases": len(circular),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as e:
        print(json.dumps({"ok": False, "error": str(e)}), file=sys.stderr)
        raise SystemExit(1)
