#!/usr/bin/env python3
"""Tests for zombie compose guarantee (ACID resource non-waste)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.core import notify as fluid_notify  # noqa: E402
from fluid.ops import placement  # noqa: E402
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
        auto_adopt=False,
    )


def test_stop_when_compose_up_absent_lease() -> None:
    assert should_stop_local_compose(
        placement="single-writer",
        identity="node-b",
        lease={"holder": None, "source": "none", "status": "absent"},
        compose_up=True,
        auto_adopt=False,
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


def test_local_running_fresh_leases_normalization() -> None:
    payload = {
        "held": {
            "postgres": {"holder": "node-b", "status": "running"},
            "n8n": {"holder": "node-b", "status": "running", "fresh": True},
            "bad": "ignore",
        }
    }
    leases = placement.local_running_fresh_leases(payload)
    assert leases["postgres"]["source"] == "local"
    assert leases["postgres"]["fresh"] is True
    assert leases["n8n"]["source"] == "local"
    assert "bad" not in leases
    assert placement.local_running_fresh_leases(None) == {}
    assert placement.local_running_fresh_leases({"signals": {}}) == {}


def test_should_abort_zombie_sweep_guard() -> None:
    healthy = {
        "postgres": {"source": "local", "status": "running", "fresh": True},
        "n8n": {"source": "local", "status": "running", "fresh": True},
    }
    assert placement.WATCH_ZOMBIE_MAX_STOPS == 3
    assert not placement.should_abort_zombie_sweep(stopped=2, local_leases=healthy)
    assert placement.should_abort_zombie_sweep(stopped=3, local_leases=healthy)
    assert placement.should_abort_zombie_sweep(stopped=1, max_stops=1, local_leases=healthy)
    assert not placement.should_abort_zombie_sweep(stopped=3, local_leases={})
    assert not placement.should_abort_zombie_sweep(
        stopped=3,
        local_leases={"postgres": {"source": "signal", "status": "running", "fresh": True}},
    )
    assert not placement.should_abort_zombie_sweep(
        stopped=3,
        local_leases={"postgres": {"source": "local", "status": "starting", "fresh": True}},
    )
    assert not placement.should_abort_zombie_sweep(
        stopped=3,
        local_leases={"postgres": {"source": "local", "status": "running", "fresh": False}},
    )


def _watch_mocks(local_leases: dict):
    stacks = {
        "stacks": {
            name: {"placement": "single-writer"}
            for name in ("a", "b", "c", "d", "e")
        }
    }

    def api(method, path, payload=None, timeout=5.0):
        if path == "/health":
            return 200, {"auto_enabled": False}
        if path == "/leases":
            return 200, local_leases
        if path.startswith("/status/"):
            return 200, {
                "holder": "other-node",
                "source": "signal",
                "status": "running",
                "fresh": True,
            }
        return 404, {}

    return (
        stacks,
        api,
        mock.patch.object(placement, "current_infra", return_value="node-b"),
        mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"auto_adopt": False}}),
        mock.patch.object(placement, "load_all_stacks", return_value=stacks),
        mock.patch.object(placement, "prune_external_stacks", return_value=[]),
        mock.patch.object(placement, "running_compose_projects", return_value=set()),
        mock.patch.object(placement, "compose_is_up", return_value=True),
        mock.patch.object(placement, "compose_down", return_value=0),
        mock.patch.object(placement, "_api_request", side_effect=api),
    )


def test_cmd_watch_aborts_mass_stop_with_one_error_alert() -> None:
    local_leases = {
        "held": {
            name: {"holder": "node-b", "status": "running"}
            for name in ("a", "b", "c", "d", "e")
        }
    }
    (
        _stacks,
        _api,
        c_infra,
        c_cfg,
        c_stacks,
        c_prune,
        c_projects,
        c_is_up,
        c_down,
        c_api,
    ) = _watch_mocks(local_leases)
    with (
        mock.patch("fluid.ops.setup.prune_stale_snapshot_units", return_value=[]),
        mock.patch("fluid.ops.setup.snapshot_stacks", return_value=[]),
        c_infra,
        c_cfg,
        c_stacks,
        c_prune,
        c_projects,
        c_is_up,
        c_down as down,
        c_api,
        mock.patch.object(fluid_notify, "send_event") as send,
    ):
        assert placement.cmd_watch() == 0
    assert down.call_count == 3, down.call_args_list
    assert [c.args[0] for c in down.call_args_list] == ["a", "b", "c"]
    assert send.call_count == 1, send.call_args_list
    kwargs = send.call_args.kwargs
    assert kwargs["severity"] == "error"
    assert kwargs["op"] == "watch.zombie_abort"
    assert kwargs["title"] == "Zombie guard aborted: mass stop"
    assert kwargs["infra"] == "node-b"
    assert "after 3 stops" in kwargs["body"]


def test_cmd_watch_no_abort_when_local_leases_not_running_fresh() -> None:
    local_leases = {
        "held": {"a": {"holder": "node-b", "status": "starting"}}
    }
    (
        _stacks,
        _api,
        c_infra,
        c_cfg,
        c_stacks,
        c_prune,
        c_projects,
        c_is_up,
        c_down,
        c_api,
    ) = _watch_mocks(local_leases)
    with (
        mock.patch("fluid.ops.setup.prune_stale_snapshot_units", return_value=[]),
        mock.patch("fluid.ops.setup.snapshot_stacks", return_value=[]),
        c_infra,
        c_cfg,
        c_stacks,
        c_prune,
        c_projects,
        c_is_up,
        c_down as down,
        c_api,
        mock.patch.object(fluid_notify, "send_event") as send,
    ):
        assert placement.cmd_watch() == 0
    assert down.call_count == 5
    assert send.call_count == 5
    assert {c.kwargs["op"] for c in send.call_args_list} == {"watch.zombie_stop"}
    assert {c.kwargs["severity"] for c in send.call_args_list} == {"warn"}


def test_watch_keeps_manual_recovery_out_of_auto_adoption() -> None:
    carrier = "node-a"
    stacks = {"stacks": {
        "manual": {"placement": "single-writer", "carriers": [carrier], "auto_adopt": False},
        "automatic": {"placement": "single-writer", "carriers": [carrier]},
    }}

    def api(method, path, payload=None, timeout=5.0):
        return 200, {"auto_enabled": True} if path == "/health" else {}

    with (
        mock.patch.object(placement, "current_infra", return_value=carrier),
        mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"auto_adopt": True}}),
        mock.patch.object(placement, "load_all_stacks", return_value=stacks),
        mock.patch.object(placement, "prune_external_stacks", return_value=[]),
        mock.patch.object(placement, "running_compose_projects", return_value=set()),
        mock.patch.object(placement, "compose_is_up", return_value=True),
        mock.patch.object(placement, "_api_request", side_effect=api),
        mock.patch.object(placement, "compose_down", return_value=0) as down,
        mock.patch.object(placement, "cmd_place", return_value=0) as place,
        mock.patch.object(
            placement,
            "_run_p2p",
            return_value=mock.Mock(returncode=0, stdout='{"action": "take", "confirmed": true}\n', stderr=""),
        ) as run_p2p,
        mock.patch.object(fluid_notify, "send_event"),
        mock.patch("fluid.ops.setup.snapshot_stacks", return_value=[]),
        mock.patch("fluid.ops.setup.prune_stale_snapshot_units", return_value=[]),
    ):
        assert placement.cmd_watch() == 0
    down.assert_called_once_with("manual")
    run_p2p.assert_called_once_with(
        ["watch-successor", "--service", "automatic", "--identity", carrier],
        capture=True,
    )
    place.assert_called_once_with(
        "automatic", force=True, yes=True, from_peer="", skip_remote_release=True
    )


def test_watch_skips_zombie_stop_on_api_lookup_failure() -> None:
    carrier = "node-a"
    stacks = {"stacks": {
        "find": {"placement": "single-writer", "carriers": [carrier], "auto_adopt": False},
    }}

    def api(method, path, payload=None, timeout=5.0):
        if path == "/health":
            return 200, {"auto_enabled": True}
        if path == "/leases":
            return 200, {}
        return 0, {"error": "timed out"}

    with (
        mock.patch.object(placement, "current_infra", return_value=carrier),
        mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"auto_adopt": True}}),
        mock.patch.object(placement, "load_all_stacks", return_value=stacks),
        mock.patch.object(placement, "prune_external_stacks", return_value=[]),
        mock.patch.object(placement, "running_compose_projects", return_value=set()),
        mock.patch.object(placement, "compose_is_up", return_value=True),
        mock.patch.object(placement, "_api_request", side_effect=api),
        mock.patch.object(placement, "compose_down", return_value=0) as down,
        mock.patch.object(fluid_notify, "send_event"),
        mock.patch("fluid.ops.setup.snapshot_stacks", return_value=[]),
        mock.patch("fluid.ops.setup.prune_stale_snapshot_units", return_value=[]),
    ):
        assert placement.cmd_watch() == 0
    down.assert_not_called()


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
        test_local_running_fresh_leases_normalization,
        test_should_abort_zombie_sweep_guard,
        test_cmd_watch_aborts_mass_stop_with_one_error_alert,
        test_cmd_watch_no_abort_when_local_leases_not_running_fresh,
        test_watch_keeps_manual_recovery_out_of_auto_adoption,
        test_watch_skips_zombie_stop_on_api_lookup_failure,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
