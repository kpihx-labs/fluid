#!/usr/bin/env python3
"""Axe A: snapshot flock serialization, dirty-check fingerprint, low-priority I/O."""

from __future__ import annotations

import io
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import snapshot  # noqa: E402


def _which(name: str) -> str | None:
    return "/usr/bin/docker" if name == "docker" else ("/usr/bin/zstd" if name == "zstd" else None)


def _base_patches(root: Path, vols: list[str], *, tar=None, upload=None):
    st = {"carriers": ["node-a", "node-b"], "placement": "single-writer"}
    cfg = {
        "sync": {"successor_window_k": 1},
        "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2},
    }
    return (
        mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False),
        mock.patch.object(snapshot, "load_root_env"),
        mock.patch.object(snapshot, "load_fluid_config", return_value=cfg),
        mock.patch.object(snapshot, "stack_meta", return_value=st),
        mock.patch.object(snapshot, "current_infra", return_value="node-a"),
        mock.patch.object(snapshot, "compose_is_up", return_value=True),
        mock.patch.object(snapshot, "api_token", return_value="token"),
        mock.patch.object(
            snapshot,
            "load_infras",
            return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}},
        ),
        mock.patch.object(snapshot, "_discover_volumes", return_value=vols),
        mock.patch.object(snapshot.shutil, "which", side_effect=_which),
        mock.patch.object(
            snapshot,
            "_tar_volume",
            tar or (lambda vol, archive, **_kw: Path(archive).write_bytes(b"archive")),
        ),
        mock.patch.object(
            snapshot,
            "_upload_file",
            upload or (lambda *args, **kwargs: (200, {"ok": True})),
        ),
    )


def _run_push(root: Path, vols: list[str], *, tar=None, upload=None, **kwargs) -> int:
    patches = _base_patches(root, vols, tar=tar, upload=upload)
    with (
        patches[0],
        mock.patch.object(snapshot, "_notify"),
        redirect_stdout(io.StringIO()),
        redirect_stderr(io.StringIO()),
    ):
        stacked = ExitStack()
        for p in patches[1:]:
            stacked.enter_context(p)
        with stacked:
            return snapshot.snapshot_push("alpha", **kwargs)


def _child_lock_timing(lock_path: str, results_path: str) -> None:
    path = Path(lock_path)
    with snapshot._snapshot_lock(path):
        acquired = time.monotonic()
    Path(results_path).write_text(f"{acquired:.6f}")


def test_snapshot_lock_serializes_across_processes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        lock_path = root / "run" / "snapshot.lock"
        results = root / "child.txt"
        ctx = multiprocessing.get_context("fork")
        child = ctx.Process(target=_child_lock_timing, args=(str(lock_path), str(results)))
        with snapshot._snapshot_lock(lock_path):
            assert lock_path.is_file()
            child.start()
            time.sleep(0.35)
            assert not results.exists(), "child acquired flock while parent still held it"
        child.join(timeout=10)
        assert child.exitcode == 0
        assert results.exists()


def test_snapshot_lock_falls_back_when_run_dir_not_writable() -> None:
    if os.geteuid() == 0:
        return  # chmod cannot deny write to root
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as rt:
        lock_path = Path(td) / "run" / "snapshot.lock"
        lock_path.parent.mkdir()
        lock_path.parent.chmod(0o500)
        try:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": rt}):
                with snapshot._snapshot_lock(lock_path):
                    assert not lock_path.exists()
                    fallback = list(Path(rt).glob("fluid-lock-*/snapshot.lock"))
                    assert len(fallback) == 1, fallback
                    assert fallback[0].is_file()
        finally:
            lock_path.parent.chmod(0o700)


def test_snapshot_push_creates_shared_run_lock() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        assert _run_push(root, []) == 0
        assert (root / "run" / "snapshot.lock").is_file()


def test_volume_fingerprint_counts_bytes_and_mtime_and_rejects_unreadable() -> None:
    with tempfile.TemporaryDirectory() as td:
        mp = Path(td)
        (mp / "nested").mkdir()
        (mp / "a.bin").write_bytes(b"abcd")
        (mp / "nested" / "b.bin").write_bytes(b"efghij")
        count, total, max_mtime = snapshot._volume_fingerprint(mp)
        assert count == 2
        assert total == 10
        assert max_mtime > 0
        with mock.patch.object(snapshot.os, "access", return_value=False):
            assert snapshot._volume_fingerprint(mp) is None


def test_dirty_check_skips_unchanged_and_pushes_on_change_or_force() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mp = root / "volume"
        mp.mkdir()
        data = mp / "data.bin"
        data.write_bytes(b"v1")
        fp_path = root / "snaps" / "alpha" / "node-a" / snapshot._FINGERPRINT_FILE

        info = mock.Mock()
        with (
            mock.patch.object(snapshot, "_volume_mountpoint", return_value=mp),
            mock.patch.object(snapshot.fluidlog, "info", info),
        ):
            assert _run_push(root, ["vol-data"]) == 0
            assert fp_path.is_file()
            assert mock.call("snapshot ok stack=%s dests=%s", "alpha", "node-b") in info.call_args_list

            # Identical metadata with a valid committed local snapshot → skip.
            info.reset_mock()
            tar = mock.Mock(return_value=True)
            upload = mock.Mock(return_value=(200, {"ok": True}))
            with mock.patch.object(snapshot, "_volume_mountpoint", return_value=mp):
                assert _run_push(root, ["vol-data"], tar=tar, upload=upload) == 0
            tar.assert_not_called()
            upload.assert_not_called()
            assert mock.call("snapshot skip stack=%s reason=unchanged", "alpha") in info.call_args_list

            # --force bypasses the dirty-check.
            with mock.patch.object(snapshot, "_volume_mountpoint", return_value=mp):
                assert _run_push(root, ["vol-data"], tar=tar, upload=upload, force=True) == 0
            tar.assert_called_once()

            # A changed volume fingerprint triggers a fresh push.
            data.write_bytes(b"v2-changed-size")
            tar.reset_mock()
            with mock.patch.object(snapshot, "_volume_mountpoint", return_value=mp):
                assert _run_push(root, ["vol-data"], tar=tar, upload=upload) == 0
            tar.assert_called_once()


def test_dirty_check_requires_valid_local_snapshot() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mp = root / "volume"
        mp.mkdir()
        stack_dir = root / "snaps" / "alpha" / "node-a"
        old = stack_dir / "20200101T000000Z"
        old.mkdir(parents=True)
        (old / "vol-data.tar.zst").write_bytes(b"legacy")
        with mock.patch.object(snapshot, "_volume_mountpoint", return_value=mp):
            fp = snapshot._stack_fingerprint(["vol-data"])
            assert fp is not None
            snapshot._save_last_fingerprint(stack_dir, fp)
            assert not snapshot._has_valid_local_snapshot(stack_dir)
            tar = mock.Mock(return_value=True)
            assert _run_push(root, ["vol-data"], tar=tar) == 0
            tar.assert_called_once()


def test_uncomputable_fingerprint_never_blocks_or_fails_snapshot() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        info = mock.Mock()
        with (
            mock.patch.object(snapshot, "_stack_fingerprint", side_effect=RuntimeError("stat boom")),
            mock.patch.object(snapshot.fluidlog, "warning", mock.Mock()) as warn,
            mock.patch.object(snapshot.fluidlog, "info", info),
        ):
            assert _run_push(root, ["vol-data"]) == 0
            assert _run_push(root, ["vol-data"]) == 0
        assert not any("reason=unchanged" in str(c) for c in info.call_args_list)
        assert any("fingerprint skipped" in c.args[0] for c in warn.call_args_list)
        assert not (root / "snaps" / "alpha" / "node-a" / snapshot._FINGERPRINT_FILE).exists()

        # Unreadable volume: helper-container path must still push (no false skip).
        with (
            mock.patch.object(snapshot, "_volume_mountpoint", return_value=root / "unreadable"),
            mock.patch.object(snapshot.os, "access", return_value=False),
        ):
            assert snapshot._stack_fingerprint(["vol-data"]) is None


def test_zstd_uses_low_priority_single_thread_and_helper_is_throttled() -> None:
    assert snapshot._compress_cmd(Path("vol.tar.zst")) == ["zstd", "-1", "-T1", "-q", "-c"]

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dest = root / "vol.tar.zst"
        cmds: list[list[str]] = []
        real_popen = snapshot.subprocess.Popen

        class _FakeProc:
            returncode = 0
            stderr = io.BytesIO(b"")

            def __init__(self, _stdout=None):
                pass

            def wait(self) -> int:
                return 0

        def popen(cmd, *args, **kwargs):
            if cmd[:2] == ["docker", "run"]:
                cmds.append(list(cmd))
                return _FakeProc()
            return real_popen(cmd, *args, **kwargs)

        with (
            mock.patch.object(snapshot.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, str(root / "mp"), "")),
            mock.patch.object(snapshot.os, "access", return_value=False),
            mock.patch.object(snapshot.subprocess, "Popen", popen),
            mock.patch.object(snapshot, "_verify_archive", return_value=(True, "")),
        ):
            assert snapshot._tar_volume("vol-data", dest, stack="alpha") is True
        assert len(cmds) == 1
        assert "--cpus=0.5" in cmds[0]
        assert "--blkio-weight=100" in cmds[0]
        assert cmds[0].index("--cpus=0.5") < cmds[0].index(snapshot._DEFAULT_TAR_HELPER_IMAGE)


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
