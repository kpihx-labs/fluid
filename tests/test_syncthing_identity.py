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

        orig_path_stat = Path.stat

        def data_only_stat(self: Path, *args, **kwargs):
            # Scope the derived-owner stat strictly to the declared data_path:
            # compose.yaml is_file() and every other path must see real stats.
            return owner if self == data else orig_path_stat(self, *args, **kwargs)

        with mock.patch.object(
            syncthing, "desired_daemon_identity", return_value=(33, 33, [data])
        ), mock.patch.object(Path, "stat", autospec=True, side_effect=data_only_stat), mock.patch.object(
            syncthing.os, "walk", return_value=[]
        ), mock.patch.object(syncthing.subprocess, "run", side_effect=fake_run):
            assert syncthing.start_docker_syncthing(home, root=root, gui="127.0.0.1:8384", cfg=cfg) is True
        compose = [c for c in calls if "compose" in c["cmd"]]
        assert len(compose) == 1
        env = compose[0]["env"]
        assert env["PUID"] == "33"
        assert env["PGID"] == str(os.getgid())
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
        daemon_uid, host_gid = os.getuid() + 1, os.getgid()
        st = types.SimpleNamespace(st_uid=1000, st_gid=1000, st_mode=0o40700)
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        st_other = types.SimpleNamespace(st_uid=1000, st_gid=1000, st_mode=0o40700)
        st_fixed = types.SimpleNamespace(st_uid=daemon_uid, st_gid=host_gid, st_mode=0o42770)
        with mock.patch.object(
            syncthing.os, "lstat", side_effect=[st_other, st_fixed]
        ), mock.patch.object(
            syncthing.os,
            "walk",
            return_value=[
                (str(home), ["other", "config"], []),
                (str(home / "config"), [], ["config.xml"]),
            ],
        ), mock.patch.object(syncthing.subprocess, "run", side_effect=fake_run):
            syncthing.ensure_syncthing_home_access(home, daemon_uid, host_gid)
        assert len(calls) == 1
        assert calls[0][calls[0].index("--user") + 1] == "0:0"
        script = calls[0][-1]
        assert f"chown -R {daemon_uid}:{host_gid} /data" in script
        # Syncthing's 0700 config/ is pruned from mode enforcement (no tug-of-war).
        assert "-path /data/config -prune -o -type d -exec chmod 2770" in script
        assert "-path /data/config -prune -o -type f -exec chmod 660" in script

    with tempfile.TemporaryDirectory() as td:
        data = Path(td) / "data"
        data.mkdir()
        st = types.SimpleNamespace(st_uid=daemon_uid, st_gid=daemon_uid, st_mode=0o40550)
        st_ok = types.SimpleNamespace(st_uid=daemon_uid, st_gid=daemon_uid, st_mode=0o40750)
        calls = []
        with mock.patch.object(Path, "stat", side_effect=[st, st_ok]), mock.patch.object(
            syncthing.subprocess, "run", side_effect=fake_run
        ):
            syncthing.ensure_data_paths_writable([data], daemon_uid)
        assert len(calls) == 1
        assert calls[0][-1] == "chmod u+rwx /data"


def test_home_repair_respects_syncthing_0700_config_dir() -> None:
    """Daemon uid != host uid with config/ 0700 <daemon_uid>:<host_gid>: no mode fight."""
    with tempfile.TemporaryDirectory() as td:
        home = Path(td) / "syncthing"
        (home / "config").mkdir(parents=True)
        config_xml = home / "config" / "config.xml"
        config_xml.write_text(
            "<configuration><gui><apikey>keep-me</apikey></gui></configuration>",
            encoding="utf-8",
        )
        daemon_uid, host_gid = os.getuid() + 1, os.getgid()
        st_config_dir = types.SimpleNamespace(st_uid=daemon_uid, st_gid=host_gid, st_mode=0o40700)
        st_root = types.SimpleNamespace(st_uid=daemon_uid, st_gid=host_gid, st_mode=0o42770)
        before = (home / "config").stat().st_mode
        assert st_config_dir.st_uid != os.getuid()  # daemon uid differs from host uid
        with mock.patch.object(
            syncthing.os,
            "lstat",
            side_effect=AssertionError("0700 config/ must not be inspected for mode repair"),
        ), mock.patch.object(
            syncthing.os,
            "walk",
            return_value=[
                (str(home), ["config"], []),
                (str(home / "config"), [], ["config.xml"]),
            ],
        ), mock.patch.object(
            syncthing.subprocess,
            "run",
            side_effect=AssertionError("0700 config/ must not trigger a repair"),
        ):
            syncthing.ensure_syncthing_home_access(home, daemon_uid, host_gid)
        assert (home / "config").stat().st_mode == before  # 0700 reported by st_config_dir, untouched
        assert config_xml.read_text(encoding="utf-8") == (
            "<configuration><gui><apikey>keep-me</apikey></gui></configuration>"
        )
        # Idempotency of home alignment with no entries needing repair.
        with mock.patch.object(syncthing.os, "lstat", return_value=st_root), mock.patch.object(
            syncthing.os, "walk", return_value=[]
        ), mock.patch.object(
            syncthing.subprocess,
            "run",
            side_effect=AssertionError("no helper when home is aligned"),
        ):
            syncthing.ensure_syncthing_home_access(home, daemon_uid, host_gid)


def main() -> int:
    tests = [
        test_start_docker_syncthing_derives_puid_from_data_path_owner,
        test_ensure_realigns_existing_daemon_with_wrong_uid,
        test_helper_ownership_repair_uses_numeric_ids_and_root_only_chmod,
        test_home_repair_respects_syncthing_0700_config_dir,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
