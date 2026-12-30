#!/usr/bin/env python3
"""Unit tests for the 4-invariant decentralized Fluid resilience architecture:
  1. Anti-split-brain Tailscale presence witness + failover_grace_sec
  2. Circular ring replication & bidirectional failover (window.py)
  3. Atomic snapshot auto-restore (empty dir skip, idempotency, root fallback)
  4. Safe automatic failback stability timer & abort on failed final snapshot
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops import placement, tailscale, window  # noqa: E402
from fluid.replication import restore  # noqa: E402

INFRAS = {
    "infras": {
        "node-a": {"tailscale_ips": ["100.64.0.1"], "magicdns": "node-a.ts.net"},
        "node-b": {"tailscale_ips": ["100.64.0.2"], "magicdns": "node-b.ts.net"},
    }
}


def test_tailscale_witness_blocks_when_self_isolated() -> None:
    res = tailscale.check_failover_witness(
        holder="node-a",
        infras=INFRAS,
        grace_sec=90,
        status_data={"BackendState": "Running", "Self": {"Online": False}, "Peer": {}},
    )
    assert res["allow"] is False and res["reason"] == "self_isolated"


def test_tailscale_witness_respects_grace_window() -> None:
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    recent = (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = (now - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ")

    st_recent = {
        "BackendState": "Running",
        "Self": {"Online": True},
        "Peer": {"p1": {"TailscaleIPs": ["100.64.0.1"], "Online": False, "LastSeen": recent}},
    }
    r1 = tailscale.check_failover_witness(
        holder="node-a", infras=INFRAS, grace_sec=90, status_data=st_recent, now=now
    )
    assert r1["allow"] is False and r1["reason"] == "within_grace"

    st_old = {
        "BackendState": "Running",
        "Self": {"Online": True},
        "Peer": {"p1": {"TailscaleIPs": ["100.64.0.1"], "Online": False, "LastSeen": old}},
    }
    r2 = tailscale.check_failover_witness(
        holder="node-a", infras=INFRAS, grace_sec=90, status_data=st_old, now=now
    )
    assert r2["allow"] is True and r2["reason"] == "peer_offline_past_grace"


def test_tailscale_witness_allows_http_check_when_peer_online() -> None:
    st_on = {
        "BackendState": "Running",
        "Self": {"Online": True},
        "Peer": {"p1": {"TailscaleIPs": ["100.64.0.1"], "Online": True}},
    }
    res = tailscale.check_failover_witness(
        holder="node-a", infras=INFRAS, grace_sec=90, status_data=st_on
    )
    assert res["allow"] is True and res["reason"] == "peer_online_http_check"


def test_circular_ring_replication_and_failover() -> None:
    carriers = ["node-a", "node-b"]
    # Forward A -> B
    assert window.successors_of(carriers, "node-a", 1) == ["node-b"]
    assert window.in_successor_window(carriers, "node-a", "node-b", 1) is True
    # Reverse B -> A (circular ring!)
    assert window.successors_of(carriers, "node-b", 1) == ["node-a"]
    assert window.in_successor_window(carriers, "node-b", "node-a", 1) is True
    dec = window.decide_relay(
        carriers=carriers,
        identity="node-a",
        holder="node-b",
        k=1,
        holder_alive=False,
        alive_between={},
    )
    assert dec["action"] == "take" and dec["from"] == "node-b"


def test_restore_skips_empty_dir_and_is_idempotent() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "snapshots"
        peer_dir = root / "postgres" / "node-a"
        # Newer empty dir (interrupted upload during outage)
        (peer_dir / "20261230T092700Z-empty").mkdir(parents=True)
        # Older valid committed snapshot
        valid = peer_dir / "20261230T092004Z-valid"
        valid.mkdir(parents=True)
        (valid / "manifest.json").write_text(
            json.dumps({"snapshot_id": valid.name}), encoding="utf-8"
        )
        (valid / "fluid-postgres_pg_data.tar.zst").write_bytes(b"fake-zst")

        cfg = {"snapshot": {"root": str(root)}}
        with mock.patch.object(restore, "_extract_archive_to_volume", return_value=True) as ext:
            r1 = restore.restore_snapshot_for_stack("postgres", "node-a", cfg=cfg)
            assert r1["restored"] is True
            assert r1["snapshot_id"] == valid.name
            assert r1["volumes"] == ["fluid-postgres_pg_data"]
            ext.assert_called_once()

            # Second call is idempotent (already_applied)
            r2 = restore.restore_snapshot_for_stack("postgres", "node-a", cfg=cfg)
            assert r2["restored"] is False and r2["reason"] == "already_applied"
            ext.assert_called_once()


def test_failback_waits_for_stability_and_aborts_on_snapshot_failure() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = {
            "sync": {"failback_mode": "auto", "failback_stable_sec": 180},
            "snapshot": {"root": str(Path(tmp) / "snapshots")},
        }
        stacks = {
            "postgres": {
                "placement": "single-writer",
                "carriers": ["node-a", "node-b"],
                "replication": {"mode": "snapshot", "interval_sec": 300, "keep": 2},
            }
        }
        with (
            mock.patch.object(placement, "load_infras", return_value=INFRAS),
            mock.patch.object(placement, "stack_order", return_value=["postgres"]),
            mock.patch.object(
                placement, "_api_request", return_value=(200, {"held": {"postgres": {"holder": "node-b"}}})
            ),
            mock.patch("fluid.ops.tailscale.tailscale_status", return_value={
                "BackendState": "Running",
                "Self": {"Online": True},
                "Peer": {"p1": {"TailscaleIPs": ["100.64.0.1"], "Online": True}},
            }),
            mock.patch("fluid.ops.p2p.try_get_peer", return_value=({"status": "ok"}, "http://100.64.0.1:7676")),
            mock.patch("fluid.replication.snapshot.snapshot_push", return_value=1) as snap_fail,
            mock.patch.object(placement, "cmd_release", return_value=0) as rel,
        ):
            # t=1000: first seen -> records timestamp, does NOT failback yet
            assert placement._reconcile_failback(infra="node-b", cfg=cfg, stacks=stacks, now=1000.0) == 0
            snap_fail.assert_not_called()
            rel.assert_not_called()

            # t=1100 (< 180s): still waiting
            assert placement._reconcile_failback(infra="node-b", cfg=cfg, stacks=stacks, now=1100.0) == 0
            snap_fail.assert_not_called()

            # t=1200 (>= 180s): attempts final snapshot; fails -> aborts release safely!
            assert placement._reconcile_failback(infra="node-b", cfg=cfg, stacks=stacks, now=1200.0) == 1
            snap_fail.assert_called_once_with("postgres", force=True)
            rel.assert_not_called()

        # Now snapshot succeeds -> releases cleanly
        with (
            mock.patch.object(placement, "load_infras", return_value=INFRAS),
            mock.patch.object(placement, "stack_order", return_value=["postgres"]),
            mock.patch.object(
                placement, "_api_request", return_value=(200, {"held": {"postgres": {"holder": "node-b"}}})
            ),
            mock.patch("fluid.ops.tailscale.tailscale_status", return_value={
                "BackendState": "Running",
                "Self": {"Online": True},
                "Peer": {"p1": {"TailscaleIPs": ["100.64.0.1"], "Online": True}},
            }),
            mock.patch("fluid.ops.p2p.try_get_peer", return_value=({"status": "ok"}, "http://100.64.0.1:7676")),
            mock.patch("fluid.replication.snapshot.snapshot_push", return_value=0) as snap_ok,
            mock.patch.object(placement, "cmd_release", return_value=0) as rel_ok,
            mock.patch.object(placement, "_trigger_remote_place", return_value=True) as handoff_ok,
            mock.patch("fluid.core.notify.send_event"),
        ):
            assert placement._reconcile_failback(infra="node-b", cfg=cfg, stacks=stacks, now=1250.0) == 0
            snap_ok.assert_called_once_with("postgres", force=True)
            rel_ok.assert_called_once_with("postgres")
            handoff_ok.assert_called_once()


def test_snapshot_defers_cleanly_when_peer_offline() -> None:
    from fluid.replication import snapshot

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        mp = root / "vol"
        mp.mkdir()
        (mp / "a.txt").write_text("hello", encoding="utf-8")

        def fake_tar(vol: str, dest: Path, **_kw):
            dest.write_bytes(b"zst-data")
            return True

        notify = mock.Mock()
        upload = mock.Mock()
        ts_offline = {
            "BackendState": "Running",
            "Self": {"Online": True},
            "Peer": {"p1": {"TailscaleIPs": ["100.64.0.2"], "Online": False}},
        }
        with (
            mock.patch.object(snapshot, "load_root_env"),
            mock.patch.object(snapshot, "stack_meta", return_value={
                "placement": "single-writer",
                "carriers": ["node-a", "node-b"],
                "replication": {"mode": "snapshot", "interval_sec": 300, "keep": 2},
            }),
            mock.patch.object(snapshot, "load_fluid_config", return_value={
                "snapshot": {"root": str(root / "snaps"), "interval_sec": 300, "keep": 2},
                "sync": {"successor_window_k": 1},
            }),
            mock.patch.object(snapshot, "load_infras", return_value=INFRAS),
            mock.patch.object(snapshot, "current_infra", return_value="node-a"),
            mock.patch.object(snapshot, "compose_is_up", return_value=True),
            mock.patch.object(snapshot, "api_token", return_value="tok-test"),
            mock.patch.object(snapshot, "_discover_volumes", return_value=["vol-a"]),
            mock.patch.object(snapshot, "_volume_mountpoint", return_value=mp),
            mock.patch.object(snapshot, "_tar_volume", side_effect=fake_tar),
            mock.patch.object(snapshot, "_upload_file", upload),
            mock.patch.object(snapshot, "_notify", notify),
            mock.patch("fluid.ops.tailscale.tailscale_status", return_value=ts_offline),
        ):
            rc = snapshot.snapshot_push("alpha")
        assert rc == 0
        upload.assert_not_called()
        notify.assert_not_called()
        assert not (root / "snaps" / "alpha" / "node-a" / snapshot._FINGERPRINT_FILE).exists()


def test_find_orphan_fluid_volumes_preserves_declared_and_non_fluid() -> None:
    stacks = {
        "postgres": {"project_name": "fluid-postgres"},
        "fluid-board": {"project_name": "fluid-board"},
    }
    volumes = [
        "fluid-postgres_pg_data",
        "fluid-board_fluid_board_data",
        "fluid-fluid_fluid_state",
        "fluid-db_mongo_data",
        "fluid-db_pg_data",
        "unrelated_user_vol",
    ]
    orphans = placement.find_orphan_fluid_volumes(stacks=stacks, volumes=volumes)
    assert orphans == ["fluid-db_mongo_data", "fluid-db_pg_data"]
