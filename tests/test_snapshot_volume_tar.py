#!/usr/bin/env python3
"""Verified-archive tar handling for snapshot volumes (benign live-file warnings)."""

from __future__ import annotations

import io
import json
import os
import sys
import tarfile
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import snapshot  # noqa: E402


def _plain_tar() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        data = b"live-database-payload"
        info = tarfile.TarInfo("data/file.bin")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _FakeProc:
    def __init__(self, stdout, rc: int, err: bytes, payload: bytes | None = None):
        self.returncode = rc
        self.stderr = io.BytesIO(err)
        if stdout is not None and payload is not None:
            stdout.write(payload)

    def wait(self) -> int:
        return self.returncode


def _popen_proxy(real_popen, *, rc: int, err: bytes, payload: bytes | None):
    def popen(cmd, *args, **kwargs):
        is_tar = (cmd and cmd[0] == "tar" and "-cf" in cmd) or (cmd and cmd[:2] == ["docker", "run"])
        if is_tar:
            return _FakeProc(kwargs.get("stdout"), rc, err, payload)
        return real_popen(cmd, *args, **kwargs)

    return popen


def _docker_volume_inspect(mp: Path):
    import subprocess

    def run(cmd, *args, **kwargs):
        if cmd[:3] == ["docker", "volume", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, str(mp), "")
        return subprocess.CompletedProcess(cmd, 1, "", "unexpected command")

    return run


def test_tar_exit1_file_changed_with_valid_archive_is_benign_warning() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / "src"
        source.mkdir()
        (source / "file.bin").write_bytes(b"live")
        dest = root / "vol.tar.zst"
        warn, err = mock.Mock(), mock.Mock()
        with mock.patch.object(snapshot.fluidlog, "warning", warn), \
             mock.patch.object(snapshot.fluidlog, "error", err), \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=1,
                 err=b"tar: ./file.bin: file changed as we read it\n",
                 payload=_plain_tar(),
             )):
            ok = snapshot._tar_dir(source, dest, vol="vol-data", stack="alpha")
        assert ok is True
        assert dest.is_file() and dest.stat().st_size > 0
        assert err.call_count == 0
        assert warn.call_count == 1, warn.call_args_list
        msg = warn.call_args.args[0]
        assert "snapshot volume tar warning" in msg
        assert "archive verified OK" in msg
        assert "rc_tar=%s rc_comp=%s" in msg
        assert warn.call_args.args[1] == "alpha"
        assert warn.call_args.args[2] == "vol-data"


def test_tar_genuine_failure_logs_rc_stderr_and_removes_corrupt_archive() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / "src"
        source.mkdir()
        dest = root / "vol.tar.zst"
        warn, err = mock.Mock(), mock.Mock()
        with mock.patch.object(snapshot.fluidlog, "warning", warn), \
             mock.patch.object(snapshot.fluidlog, "error", err), \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=1,
                 err=b"tar: ./file.bin: Cannot open: No such file or directory\n",
                 payload=b"corrupt-stream",
             )):
            ok = snapshot._tar_dir(source, dest, vol="vol-data", stack="alpha")
        assert ok is False
        assert not dest.exists(), "corrupt archive left behind"
        assert warn.call_count == 0
        assert err.call_count == 1, err.call_args_list
        fmt, *args = err.call_args.args
        assert "snapshot volume tar failed" in fmt
        assert "vol-data" in args and "alpha" in args
        assert 1 in args and 0 in args  # rc_tar=1, rc_comp=0
        assert "Cannot open" in args[-1]


def test_benign_warning_with_unverifiable_archive_is_genuine_failure() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dest = root / "vol.tar.zst"
        with mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err, \
             mock.patch.object(snapshot.subprocess, "run", _docker_volume_inspect(root / "unreadable")), \
             mock.patch.object(snapshot.os, "access", return_value=False), \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=1,
                 err=b"tar: ./file.bin: file changed as we read it\n",
                 payload=b"not-a-tar-stream",
             )):
            ok = snapshot._tar_volume("vol-data", dest, stack="alpha")
        assert ok is False
        assert not dest.exists()
        assert err.call_count == 1, err.call_args_list


def test_mixed_benign_and_real_tar_errors_are_not_whitelisted() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / "src"
        source.mkdir()
        dest = root / "vol.tar.zst"
        with mock.patch.object(snapshot.fluidlog, "warning", mock.Mock()) as warn, \
             mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err, \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=1,
                 err=b"tar: ./a: file changed as we read it\ntar: ./b: Cannot stat: No such file or directory\n",
                 payload=_plain_tar(),
             )):
            ok = snapshot._tar_dir(source, dest, vol="vol-data", stack="alpha")
        assert ok is False
        assert not dest.exists()
        assert warn.call_count == 0
        assert err.call_count == 1
        assert "Cannot stat" in err.call_args.args[-1]


def test_helper_container_names_unique_for_identical_stem() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mp = root / "unreadable"
        names: list[list[str]] = []

        real_popen = snapshot.subprocess.Popen

        def popen(cmd, *args, **kwargs):
            if cmd[:2] == ["docker", "run"]:
                names.append(list(cmd))
                return _FakeProc(kwargs.get("stdout"), 0, b"", _plain_tar())
            return real_popen(cmd, *args, **kwargs)

        with mock.patch.dict(os.environ, {"FLUID_TAR_HELPER_IMAGE": "busybox:latest"}, clear=False), \
             mock.patch.object(snapshot.subprocess, "run", _docker_volume_inspect(mp)), \
             mock.patch.object(snapshot.os, "access", return_value=False), \
             mock.patch.object(snapshot.subprocess, "Popen", popen), \
             mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err:
            for sub in ("a", "b"):
                d = root / sub
                d.mkdir()
                assert snapshot._tar_volume("vol-data", d / "same.tar.zst") is True
        assert err.call_count == 0
        assert len(names) == 2
        assert names[0] != names[1]
        for cmd in names:
            name = cmd[cmd.index("--name") + 1]
            assert name.startswith("fluid-tar-snapshot-same.tar-"), name
            assert "--rm" in cmd
            assert cmd[cmd.index("--label") + 1] == "fluid.helper=true"
            assert cmd[cmd.index("--label") + 4] == "busybox:latest"


def test_tar_dir_host_branch_verifies_archive_and_fails_closed() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / "src"
        source.mkdir()
        (source / "file.bin").write_bytes(b"payload")
        good = root / "good.tar.zst"
        with mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err:
            assert snapshot._tar_dir(source, good) is True
            assert err.call_count == 0
        assert good.is_file() and good.stat().st_size > 0

        bad = root / "bad.tar.zst"
        with mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err, \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=2,
                 err=b"tar: unexpected EOF\n",
                 payload=None,
             )):
            assert snapshot._tar_dir(source, bad) is False
        assert not bad.exists()
        assert err.call_count == 1
        assert "unexpected EOF" in err.call_args.args[-1]


def test_snapshot_push_benign_warning_not_failure_and_real_failure_fails_closed() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = {"carriers": ["node-a", "node-b"], "placement": "single-writer"}
        cfg = {"sync": {"successor_window_k": 1}, "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2}}
        mp = root / "unreadable"
        base = dict(
            FLUID_NO_NOTIFY="1",
        )
        with mock.patch.dict(os.environ, base, clear=False), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol-data"]), \
             mock.patch.object(snapshot, "_upload_file", return_value=(200, {"ok": True})), \
             mock.patch.object(snapshot, "load_root_env"), \
             mock.patch.object(snapshot.subprocess, "run", _docker_volume_inspect(mp)), \
             mock.patch.object(snapshot.os, "access", return_value=False), \
             mock.patch.object(snapshot.fluidlog, "warning", mock.Mock()) as warn, \
             mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err, \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=1,
                 err=b"tar: ./file.bin: file changed as we read it\n",
                 payload=_plain_tar(),
             )):
            rc = snapshot.snapshot_push("alpha")
        assert rc == 0
        assert err.call_count == 0
        assert any("archive verified OK" in c.args[0] for c in warn.call_args_list)
        assert not any("skipped/failed" in c.args[0] for c in warn.call_args_list)
        assert not list((root / "snaps").rglob("*.partial"))

        with mock.patch.dict(os.environ, base, clear=False), \
             mock.patch.object(snapshot, "stack_meta", return_value=st), \
             mock.patch.object(snapshot, "current_infra", return_value="node-a"), \
             mock.patch.object(snapshot, "load_fluid_config", return_value=cfg), \
             mock.patch.object(snapshot, "compose_is_up", return_value=True), \
             mock.patch.object(snapshot, "api_token", return_value="token"), \
             mock.patch.object(snapshot, "load_infras", return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}}), \
             mock.patch.object(snapshot, "_discover_volumes", return_value=["vol-data"]), \
             mock.patch.object(snapshot, "load_root_env"), \
             mock.patch.object(snapshot.subprocess, "run", _docker_volume_inspect(mp)), \
             mock.patch.object(snapshot.os, "access", return_value=False), \
             mock.patch.object(snapshot.fluidlog, "warning", mock.Mock()) as warn, \
             mock.patch.object(snapshot.fluidlog, "error", mock.Mock()) as err, \
             mock.patch.object(snapshot.subprocess, "Popen", _popen_proxy(
                 snapshot.subprocess.Popen,
                 rc=2,
                 err=b"tar: cannot read: Input/output error\n",
                 payload=None,
             )):
            rc = snapshot.snapshot_push("alpha")
        assert rc == 1
        assert err.call_count == 1
        assert "Input/output error" in err.call_args.args[-1]
        assert not list((root / "snaps").rglob("*.partial"))
        assert all("skipped/failed" not in c.args[0] for c in warn.call_args_list)


def main() -> int:
    tests = [
        test_tar_exit1_file_changed_with_valid_archive_is_benign_warning,
        test_tar_genuine_failure_logs_rc_stderr_and_removes_corrupt_archive,
        test_benign_warning_with_unverifiable_archive_is_genuine_failure,
        test_mixed_benign_and_real_tar_errors_are_not_whitelisted,
        test_helper_container_names_unique_for_identical_stem,
        test_tar_dir_host_branch_verifies_archive_and_fails_closed,
        test_snapshot_push_benign_warning_not_failure_and_real_failure_fails_closed,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
