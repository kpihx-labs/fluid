#!/usr/bin/env python3
"""A4: generic Python helper fallback for live SQLite archives without container python3."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import sqlite_archive  # noqa: E402


def _fake_docker(
    *,
    volume: str,
    volume_mp: Path,
    has_python: bool,
    helper_ok: bool = True,
    payload: bytes = b"sqlite-archive-bytes",
):
    calls: list[list[str]] = []

    def run(cmd: list[str], stdout=None, **_kw):
        calls.append(cmd)
        if cmd[:4] == ["docker", "exec", "app-container", "python3"]:
            if cmd[-1] == "":
                return subprocess.CompletedProcess(cmd, 0 if has_python else 127, "", "")
            if stdout is not None:
                stdout.write(payload)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["docker", "inspect"]:
            mounts = [
                {
                    "Type": "volume",
                    "Name": volume,
                    "Source": str(volume_mp),
                    "Destination": "/data",
                }
            ]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(mounts), "")
        if cmd[:3] == ["docker", "volume", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, str(volume_mp), "")
        if cmd[:2] == ["docker", "run"]:
            if helper_ok and stdout is not None:
                stdout.write(payload)
            return subprocess.CompletedProcess(cmd, 0 if helper_ok else 127, "", "" if helper_ok else "helper failed")
        raise AssertionError(f"unexpected command {cmd}")

    return run, calls


def test_python_missing_uses_generic_helper_with_volume_and_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        volume_mp = Path(td) / "volume"
        volume_mp.mkdir(parents=True)
        db = volume_mp / "app.db"
        db.write_bytes(b"live")
        st = os.stat(db)
        destination = Path(td) / "out.tar.gz"
        volume = "declared-volume"
        run, calls = _fake_docker(
            volume=volume, volume_mp=volume_mp, has_python=False
        )
        with mock.patch.object(sqlite_archive.subprocess, "run", side_effect=run):
            sqlite_archive.write_sqlite_archive(
                "app-container",
                "/data/app.db",
                destination,
                ["gzip", "-c"],
                volume=volume,
            )
        helper = [c for c in calls if c[:2] == ["docker", "run"]]
        assert len(helper) == 1, calls
        cmd = helper[0]
        assert cmd[cmd.index("--user") + 1] == f"{st.st_uid}:{st.st_gid}"
        assert cmd[cmd.index("-v") + 1] == f"{volume}:/data"
        assert sqlite_archive.DEFAULT_HELPER_IMAGE in cmd
        assert cmd[-2:] == [sqlite_archive.COPY_AND_TAR, "/data/app.db"]
        assert gzip.decompress(destination.read_bytes()) == b"sqlite-archive-bytes"


def test_python_capable_container_path_unchanged() -> None:
    with tempfile.TemporaryDirectory() as td:
        destination = Path(td) / "out.tar.gz"
        run, calls = _fake_docker(
            volume="declared-volume", volume_mp=Path(td), has_python=True
        )
        with mock.patch.object(sqlite_archive.subprocess, "run", side_effect=run):
            sqlite_archive.write_sqlite_archive(
                "app-container",
                "/data/app.db",
                destination,
                ["gzip", "-c"],
                volume="declared-volume",
            )
        assert not any(c[:2] == ["docker", "run"] for c in calls)
        archive_cmds = [
            c
            for c in calls
            if c[:4] == ["docker", "exec", "app-container", "python3"]
            and c[-1] == "/data/app.db"
        ]
        assert len(archive_cmds) == 1, calls
        assert archive_cmds[0][5] == sqlite_archive.COPY_AND_TAR
        assert gzip.decompress(destination.read_bytes()) == b"sqlite-archive-bytes"


def test_helper_unavailable_fails_closed_and_cleans_partial_destination() -> None:
    with tempfile.TemporaryDirectory() as td:
        destination = Path(td) / "out.tar.gz"

        def run(cmd: list[str], **_kw):
            if cmd[:4] == ["docker", "exec", "app-container", "python3"]:
                return subprocess.CompletedProcess(cmd, 127, "", "python3 not found")
            return subprocess.CompletedProcess(cmd, 1, "[]", "")

        with mock.patch.object(sqlite_archive.subprocess, "run", side_effect=run):
            try:
                sqlite_archive.write_sqlite_archive(
                    "app-container", "/data/app.db", destination, ["gzip", "-c"]
                )
            except RuntimeError as exc:
                assert "SQLite" in str(exc)
            else:
                raise AssertionError("expected fail-closed RuntimeError")
        assert not destination.exists()


def main() -> int:
    tests = [
        test_python_missing_uses_generic_helper_with_volume_and_owner,
        test_python_capable_container_path_unchanged,
        test_helper_unavailable_fails_closed_and_cleans_partial_destination,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
