#!/usr/bin/env python3
"""A4: zero uncommitted .partial snapshot debris (finally cleanup + stale prune)."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import snapshot  # noqa: E402


def test_prune_partial_removes_only_stale_partials() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        stale = root / "alpha" / "node-a" / "OLD.partial"
        fresh = root / "alpha" / "node-a" / "NEW.partial"
        committed = root / "alpha" / "node-a" / "20260101T000000Z"
        for p in (stale, fresh, committed):
            p.mkdir(parents=True)
            (p / "vol.tar.zst").write_bytes(b"")
        now = time.time()
        old = now - 1000
        os.utime(stale, (old, old))
        os.utime(stale / "vol.tar.zst", (old, old))
        os.utime(committed, (old, old))
        # max_age_sec = 2 * 300
        removed = snapshot.prune_partial(root, 600, now=now)
        assert removed == [stale], removed
        assert not stale.exists()
        assert fresh.exists()
        assert committed.exists()


def test_snapshot_push_cleans_partial_on_archive_failure() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = {"carriers": ["node-a", "node-b"], "placement": "single-writer"}
        cfg = {"sync": {"successor_window_k": 1}, "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2}}
        with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol-data"]), \
             mock.patch.object(snapshot, "_tar_volume", side_effect=OSError("disk vanished")), \
             mock.patch.object(snapshot, "load_root_env"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            try:
                snapshot.snapshot_push("alpha")
            except OSError:
                pass  # exception propagates, but finally must still remove .partial
        partials = list((root / "snaps").rglob("*.partial"))
        assert partials == [], partials


def test_snapshot_push_cleans_partial_on_sqlite_failure() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mps = {name: root / name for name in ("vol_cache", "vol_data", "vol_logs")}
        for mp in mps.values():
            mp.mkdir(parents=True)
        (mps["vol_data"] / "app.db").write_bytes(b"sqlite-data")
        mounts = [
            {"Type": "volume", "Name": "vol_data", "Destination": "/data"},
            {"Type": "volume", "Name": "vol_cache", "Destination": "/cache"},
            {"Type": "volume", "Name": "vol_logs", "Destination": "/logs"},
        ]
        container = "svc-container"

        def fake_run(cmd: list[str], **_kw):
            if cmd[:2] == ["docker", "inspect"]:
                return __import__("subprocess").CompletedProcess(cmd, 0, json.dumps(mounts), "")
            if cmd[:3] == ["docker", "volume", "inspect"]:
                mp = mps.get(cmd[-1])
                return __import__("subprocess").CompletedProcess(cmd, 0 if mp else 1, str(mp or ""), "")
            if cmd[:3] == ["docker", "exec"] and cmd[2] == "test":
                return __import__("subprocess").CompletedProcess(cmd, 1, "", "")
            return __import__("subprocess").CompletedProcess(cmd, 1, "", "")

        st = {
            "carriers": ["node-a", "node-b"],
            "placement": "single-writer",
            "health": {"container": container},
            "backup_spec": {
                "method": "sqlite-volume",
                "sqlite_db": "app.db",
                "sqlite_live_path": "/data/app.db",
            },
        }
        cfg = {
            "sync": {"successor_window_k": 1},
            "snapshot": {
                "interval_sec": 300,
                "root": str(root / "snaps"),
                "keep": 2,
                "sqlite_timeout_sec": 300,
            },
        }
        with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False), \
             mock.patch.object(snapshot.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol_cache", "vol_data", "vol_logs"]), \
             mock.patch.object(snapshot, "write_sqlite_archive", side_effect=RuntimeError("archive failed")), \
             mock.patch.object(snapshot, "load_root_env"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = snapshot.snapshot_push("alpha")
        assert rc == 1
        assert list((root / "snaps").rglob("*.partial")) == []


class _FixedClock:
    @staticmethod
    def now(tz=None):
        return datetime(2026, 12, 28, 3, 12, 6, tzinfo=UTC)


def test_new_snapshot_id_unique_per_invocation_and_sortable() -> None:
    with mock.patch.object(snapshot, "datetime", _FixedClock):
        ids = [snapshot.new_snapshot_id() for _ in range(64)]
    assert len(set(ids)) == 64
    assert all(re.fullmatch(r"20261228T031206Z-[0-9a-f]{8}", sid) for sid in ids)


def test_concurrent_snapshot_push_uses_distinct_partials_and_no_cross_delete() -> None:
    """Two overlapping invocations in the same second never share a .partial path."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = {"carriers": ["node-a", "node-b"], "placement": "single-writer"}
        cfg = {
            "sync": {"successor_window_k": 1},
            "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2},
        }
        barrier = threading.Barrier(2, timeout=10)
        partials: list[Path] = []
        lock = threading.Lock()
        calls = {"n": 0}

        def fake_tar(v, archive):
            path = Path(archive)
            with lock:
                calls["n"] += 1
                index = calls["n"]
                partials.append(path.parent)
            path.write_bytes(b"archive-content")
            barrier.wait()
            if index == 1:
                raise OSError("simulated concurrent failure")
            return True

        with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False), \
             mock.patch.object(snapshot, "datetime", _FixedClock), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol-data"]), \
             mock.patch.object(snapshot, "_tar_volume", side_effect=fake_tar), \
             mock.patch.object(snapshot, "_upload_file", return_value=(200, {"ok": True})), \
             mock.patch.object(snapshot, "load_root_env"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            results: list[int | None] = [None, None]

            def run(index):
                try:
                    results[index] = snapshot.snapshot_push("alpha")
                except OSError:
                    results[index] = -1

            threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)
            assert not any(t.is_alive() for t in threads)

        assert len(partials) == 2 and partials[0] != partials[1], partials
        assert not list((root / "snaps").rglob("*.partial"))
        committed = [p for p in (root / "snaps" / "alpha" / "node-a").iterdir() if p.is_dir()]
        assert len(committed) == 1, committed
        assert (committed[0] / "vol-data.tar.zst").read_bytes() == b"archive-content"
        assert committed[0].name == partials[1].name[: -len(".partial")]
        assert sorted(results) == [-1, 0], results


def main() -> int:
    tests = [
        test_prune_partial_removes_only_stale_partials,
        test_snapshot_push_cleans_partial_on_archive_failure,
        test_snapshot_push_cleans_partial_on_sqlite_failure,
        test_new_snapshot_id_unique_per_invocation_and_sortable,
        test_concurrent_snapshot_push_uses_distinct_partials_and_no_cross_delete,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
