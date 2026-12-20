#!/usr/bin/env python3
"""Tests for zombie compose guarantee (ACID resource non-waste)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops.zombie_guard import (  # noqa: E402
    scenario_a_loses_b_takes_a_returns,
    should_stop_local_compose,
)


def test_keep_when_we_are_holder() -> None:
    assert not should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease={
            "holder": "node-b",
            "source": "local",
            "status": "running",
        },
        compose_up=True,
    )


def test_stop_when_compose_up_no_lease() -> None:
    assert should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease=None,
        compose_up=True,
    )


def test_stop_when_compose_up_absent_lease() -> None:
    assert should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease={"holder": None, "source": "none", "status": "absent"},
        compose_up=True,
    )


def test_stop_when_other_holder_signal() -> None:
    assert should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease={
            "holder": "node-a",
            "source": "signal",
            "status": "running",
            "fresh": True,
        },
        compose_up=True,
    )


def test_stop_when_local_lease_wrong_holder() -> None:
    assert should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease={
            "holder": "node-a",
            "source": "local",
            "status": "running",
        },
        compose_up=True,
    )


def test_replicated_never_auto_stop() -> None:
    assert not should_stop_local_compose(
        placement="replicated",
        identity="node-b",
        lease=None,
        compose_up=True,
    )


def test_compose_already_down() -> None:
    assert not should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease=None,
        compose_up=False,
    )


def test_scenario_a_loses_b_takes_a_returns() -> None:
    """Holder A loses lease, B takes, A still has containers → must stop on A."""
    r = scenario_a_loses_b_takes_a_returns()
    assert r["must_stop"] is True, r
    assert r["compose_up_after_guarantee"] is False, r
    # After guarantee applied, A must have zero containers for the stack
    assert r["compose_up_before"] is True
    print(json.dumps({"ok": True, "scenario": "A_loses_B_takes_A_returns", **r}, indent=2))


def test_keep_when_no_lease_and_auto_adopt_enabled() -> None:
    assert not should_stop_local_compose(
        placement="single-writer",
        identity="node-a",
        lease=None,
        compose_up=True,
        auto_adopt=True,
    )
    assert not should_stop_local_compose(
        placement="single-writer",
        identity="node-a",
        lease={"holder": None, "source": "none", "status": "absent"},
        compose_up=True,
        auto_adopt=True,
    )


def test_stop_when_other_holder_even_with_auto_adopt() -> None:
    assert should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease={"holder": "node-a", "source": "signal", "status": "running"},
        compose_up=True,
        auto_adopt=True,
    )


def main() -> int:
    tests = [
        test_keep_when_we_are_holder,
        test_stop_when_compose_up_no_lease,
        test_stop_when_compose_up_absent_lease,
        test_stop_when_other_holder_signal,
        test_stop_when_local_lease_wrong_holder,
        test_replicated_never_auto_stop,
        test_compose_already_down,
        test_scenario_a_loses_b_takes_a_returns,
        test_keep_when_no_lease_and_auto_adopt_enabled,
        test_stop_when_other_holder_even_with_auto_adopt,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
