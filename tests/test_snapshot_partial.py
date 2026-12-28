#!/usr/bin/env python3
"""A4: zero uncommitted .partial snapshot debris (finally cleanup + stale prune)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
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
        with mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux"}}}), \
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
        cfg = {"sync": {"successor_window_k": 1}, "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2}}
        with mock.patch.object(snapshot.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol_cache", "vol_data", "vol_logs"]), \
             mock.patch.object(snapshot, "write_sqlite_archive", side_effect=RuntimeError("archive failed")), \
             mock.patch.object(snapshot, "load_root_env"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = snapshot.snapshot_push("alpha")
        assert rc == 1
        assert list((root / "snaps").rglob("*.partial")) == []


def main() -> int:
    tests = [
        test_prune_partial_removes_only_stale_partials,
        test_snapshot_push_cleans_partial_on_archive_failure,
        test_snapshot_push_cleans_partial_on_sqlite_failure,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
