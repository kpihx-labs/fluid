#!/usr/bin/env python3
"""Syncthing daemon identity alignment with declared continuous data_path owners."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops import syncthing  # noqa: E402


CFG = {
    "continuous": {
        "resync_interval_sec": 30,
        "config_dir": "",
        "status_dir": "",
        "data_root": "",
        "listen_addr": "tcp://0.0.0.0:22000",
        "gui_addr": "127.0.0.1:8384",
    }
}


def test_start_docker_syncthing_derives_puid_from_data_path_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        home, root = Path(td) / "syncthing", Path(td) / "data"
        data = root / "alpha"
        data.mkdir(parents=True)
        home.mkdir()
        cfg = json.loads(json.dumps(CFG))
        cfg["continuous"]["config_dir"] = str(home)
        cfg["continuous"]["data_root"] = str(root)
        owner = types.SimpleNamespace(st_uid=33, st_gid=33, st_mode=0o40775)
        calls: list[dict] = []

        def fake_run(cmd: list[str], **kw):
            calls.append({"cmd": cmd, "env": kw.get("env") or {}})
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(
            syncthing, "desired_daemon_identity", return_value=(33, 33, [data])
        ), mock.patch.object(Path, "stat", return_value=owner), mock.patch.object(
            syncthing.os, "walk", return_value=[]
        ), mock.patch.object(syncthing.subprocess, "run", side_effect=fake_run):
            assert syncthing.start_docker_syncthing(home, root=root, gui="127.0.0.1:8384", cfg=cfg) is True
        compose = [c for c in calls if "compose" in c["cmd"]]
        assert len(compose) == 1
        env = compose[0]["env"]
        assert env["PUID"] == "33"
        assert env["PGID"] == "1000"
        assert env["UMASK"] == "0002"
        assert not any("docker" in c["cmd"] and "run" in c["cmd"] for c in calls)


def test_ensure_realigns_existing_daemon_with_wrong_uid() -> None:
    with tempfile.TemporaryDirectory() as td:
        home, root = Path(td) / "syncthing", Path(td) / "data"
        data = root / "alpha"
        data.mkdir(parents=True)
        home.mkdir()
        cfg = json.loads(json.dumps(CFG))
        cfg["continuous"]["config_dir"] = str(home)
        cfg["continuous"]["data_root"] = str(root)
        owner = types.SimpleNamespace(st_uid=33, st_gid=33, st_mode=0o40775)
        from fluid.replication import continuous

        stacks = {
            "stacks": {
                "alpha": {
                    "carriers": ["node-a", "node-b"],
                    "replication": {"mode": "continuous", "data_path": str(data)},
                }
            }
        }
        with mock.patch.object(syncthing, "load_jsonc", return_value=cfg), mock.patch.object(
            syncthing, "load_all_stacks", return_value=stacks
        ), mock.patch.object(continuous.os, "stat", return_value=owner), mock.patch.object(
            continuous, "syncthing_daemon_uid", return_value=1000
        ), mock.patch.object(syncthing, "ensure_data_paths_writable") as check_paths, mock.patch.object(
            syncthing, "start_docker_syncthing", return_value=True
        ) as start, mock.patch.object(
            syncthing, "wait_gui", return_value=True
        ), mock.patch.object(
            continuous, "ensure_apikey"
        ), mock.patch.object(
            continuous, "ensure_folder_markers"
        ), mock.patch.object(
            continuous, "config_apikey", return_value="test-key"
        ):
            assert syncthing.ensure() == 0
            assert check_paths.call_count == 1
            assert start.call_count == 1


def test_helper_ownership_repair_uses_numeric_ids_and_root_only_chmod() -> None:
    with tempfile.TemporaryDirectory() as td:
        home = Path(td) / "syncthing"
        home.mkdir()
        st = types.SimpleNamespace(st_uid=1000, st_gid=1000, st_mode=0o40700)
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        st_dir = types.SimpleNamespace(st_uid=33, st_gid=1000, st_mode=0o40770)
        st_file = types.SimpleNamespace(st_uid=33, st_gid=1000, st_mode=0o100660)
        with mock.patch.object(
            syncthing.os, "lstat", side_effect=[st, st_dir, st_file]
        ), mock.patch.object(
            syncthing.os, "walk", return_value=[(str(home), ["config"], ["config.xml"])]
        ), mock.patch.object(syncthing.subprocess, "run", side_effect=fake_run):
            syncthing.ensure_syncthing_home_access(home, 33, 1000)
        assert len(calls) == 1
        assert calls[0][calls[0].index("--user") + 1] == "0:0"
        script = calls[0][-1]
        assert "chown -R 33:1000 /data" in script
        assert "chmod 2770" in script and "chmod 660" in script

    with tempfile.TemporaryDirectory() as td:
        data = Path(td) / "data"
        data.mkdir()
        st = types.SimpleNamespace(st_uid=33, st_gid=33, st_mode=0o40550)
        st_ok = types.SimpleNamespace(st_uid=33, st_gid=33, st_mode=0o40750)
        calls = []
        with mock.patch.object(Path, "stat", side_effect=[st, st_ok]), mock.patch.object(
            syncthing.subprocess, "run", side_effect=fake_run
        ):
            syncthing.ensure_data_paths_writable([data], 33)
        assert len(calls) == 1
        assert calls[0][-1] == "chmod u+rwx /data"


def main() -> int:
    tests = [
        test_start_docker_syncthing_derives_puid_from_data_path_owner,
        test_ensure_realigns_existing_daemon_with_wrong_uid,
        test_helper_ownership_repair_uses_numeric_ids_and_root_only_chmod,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
