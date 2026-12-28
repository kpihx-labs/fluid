#!/usr/bin/env python3
"""A3: SQLite snapshot resolves the DB-bearing volume among extra volumes."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import snapshot  # noqa: E402


def _fake_docker(mountpoints: dict[str, Path], mounts: list[dict[str, str]], container: str):
    def run(cmd: list[str], **_kw):
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(mounts), "")
        if cmd[:3] == ["docker", "volume", "inspect"]:
            vol = cmd[-1]
            mp = mountpoints.get(vol)
            return subprocess.CompletedProcess(cmd, 0 if mp else 1, str(mp or ""), "")
        if cmd[:3] == ["docker", "exec"] and cmd[1] == container and cmd[2] == "test":
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd[:2] == ["docker", "volume", "ls"]:
            return subprocess.CompletedProcess(cmd, 0, "\n".join(sorted(mountpoints)), "")
        return subprocess.CompletedProcess(cmd, 1, "", "")

    return run


def test_resolves_only_db_bearing_volume_among_three() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mps = {name: root / name for name in ("vol_cache", "vol_data", "vol_logs")}
        for mp in mps.values():
            mp.mkdir(parents=True)
        (mps["vol_data"] / "app.db").write_bytes(b"sqlite-data")
        (mps["vol_cache"] / "cache.bin").write_bytes(b"x")
        (mps["vol_logs"] / "app.db").write_bytes(b"not-a-db")  # decoy in another volume
        container = "svc-container"
        mounts = [
            {"Type": "volume", "Name": "vol_data", "Destination": "/data"},
            {"Type": "volume", "Name": "vol_cache", "Destination": "/cache"},
            {"Type": "volume", "Name": "vol_logs", "Destination": "/logs"},
        ]
        vols = ["vol_cache", "vol_data", "vol_logs"]
        with mock.patch.object(snapshot.subprocess, "run", side_effect=_fake_docker(mps, mounts, container)):
            resolved = snapshot._resolve_sqlite_volume(
                container=container,
                sqlite_live_path="/data/app.db",
                sqlite_db="app.db",
                vols=vols,
            )
            assert resolved == ("vol_data", "/data/app.db"), resolved
            # sqlite_db only (no sqlite_live_path) also resolves from mount destinations.
            by_db = snapshot._resolve_sqlite_volume(
                container=container,
                sqlite_live_path=None,
                sqlite_db="app.db",
                vols=vols,
            )
            assert by_db == ("vol_data", "/data/app.db"), by_db
            # Fail-closed when DB file genuinely absent.
            (mps["vol_data"] / "app.db").unlink()
            absent = snapshot._resolve_sqlite_volume(
                container=container,
                sqlite_live_path="/data/app.db",
                sqlite_db="app.db",
                vols=vols,
            )
            assert absent is None


def test_snapshot_push_dry_run_tolerates_extra_volumes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mps = {name: root / name for name in ("vol_cache", "vol_data", "vol_logs")}
        for mp in mps.values():
            mp.mkdir(parents=True)
        (mps["vol_data"] / "app.db").write_bytes(b"sqlite-data")
        container = "svc-container"
        mounts = [
            {"Type": "volume", "Name": "vol_data", "Destination": "/data"},
            {"Type": "volume", "Name": "vol_cache", "Destination": "/cache"},
            {"Type": "volume", "Name": "vol_logs", "Destination": "/logs"},
        ]
        st = {
            "carriers": ["node-a", "node-b"],
            "placement": "single-writer",
            "health": {"container": container},
            "backup_spec": {
                "method": "sqlite-volume",
                "volume_names": ["vol_data"],
                "sqlite_db": "app.db",
                "sqlite_live_path": "/data/app.db",
            },
        }
        cfg = {"sync": {"successor_window_k": 1}, "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2}}
        with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False), \
             mock.patch.object(snapshot.subprocess, "run", side_effect=_fake_docker(mps, mounts, container)), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol_cache", "vol_data", "vol_logs"]), \
             mock.patch.object(snapshot, "load_root_env"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = snapshot.snapshot_push("alpha", dry_run=True)
        assert rc == 0
        assert not list((root / "snaps").rglob("*.partial")), "dry-run left partial debris"


def test_snapshot_push_threads_configured_sqlite_timeout() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = {
            "carriers": ["node-a", "node-b"],
            "placement": "single-writer",
            "health": {"container": "svc-container"},
            "backup_spec": {
                "method": "sqlite-volume",
                "volume_names": ["vol_data"],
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
                "sqlite_timeout_sec": 420,
            },
        }
        with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol_data"]), \
             mock.patch.object(snapshot, "_resolve_sqlite_volume", return_value=("vol_data", "/data/app.db")), \
             mock.patch.object(snapshot, "_upload_file", return_value=(200, {"ok": True})), \
             mock.patch.object(snapshot, "write_sqlite_archive") as archive, \
             mock.patch.object(snapshot, "load_root_env"), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = snapshot.snapshot_push("alpha")
        assert rc == 0
        assert archive.call_count == 1
        assert archive.call_args.kwargs["sqlite_timeout_sec"] == 420


def main() -> int:
    tests = [
        test_resolves_only_db_bearing_volume_among_three,
        test_snapshot_push_dry_run_tolerates_extra_volumes,
        test_snapshot_push_threads_configured_sqlite_timeout,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
