#!/usr/bin/env python3
"""Retention tests: max 2 copies of each backup on every destination + its trash.

Covers local mounts with colocated .Trash-* dirs, remote mounts with trashed
copies (mocked rclone), and keep=2 config invariants. No global trash purge is
used anywhere: deletion is always direct and scoped to one backup prefix.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.backup import backup as bmod  # noqa: E402


def _write(path: Path, size: int, mtime: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))


def test_local_live_and_colocated_trash_union() -> None:
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        dest = Path(td) / "mount" / "backups"
        trash = dest / ".Trash-1000"
        files_dir = trash / "files"
        info_dir = trash / "info"

        # Live copies: 3 valid + 1 tiny legacy archive (20 bytes).
        _write(dest / "svc_20260101_000000.tar.gz", 200, base + 1)
        _write(dest / "svc_20260102_000000.tar.gz", 200, base + 2)
        _write(dest / "svc_20260103_000000.tar.gz", 200, base + 3)
        _write(dest / "svc_20251230_000000.tar.gz", 20, base)
        # Colocated trash copies of the same backup prefix (older + newer).
        _write(files_dir / "svc_20251231_000000.tar.gz", 200, base + 0.5)
        _write(files_dir / "svc_20260102_000000.tar.gz", 200, base + 2)
        _write(info_dir / "svc_20251231_000000.tar.gz.trashinfo", 40, base + 0.5)
        _write(info_dir / "svc_20260102_000000.tar.gz.trashinfo", 40, base + 2)
        # Unrelated files in trash and live dir must be preserved.
        _write(files_dir / "notes.pdf", 300, base + 10)
        _write(dest / "other_20260101_000000.tar.gz", 300, base + 10)

        kept = bmod.rotate_keep(dest, "svc", 2)
        assert sorted(p.name for p in kept) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ], [p.name for p in kept]

        assert sorted(p.name for p in dest.glob("svc_*")) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ]
        # Both trash copies of svc are gone (oldest across live+trash union),
        # including their .trashinfo sidecars.
        assert sorted(p.name for p in files_dir.iterdir()) == ["notes.pdf"]
        assert list(info_dir.iterdir()) == []
        assert (dest / "other_20260101_000000.tar.gz").is_file()


def test_local_nested_rclone_trash_and_configured_backup_dir() -> None:
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        dest = Path(td) / "backups"
        extra = Path(td) / "backup-dir"
        _write(dest / "svc_20260101_000000.tar.gz", 200, base + 1)
        _write(dest / "svc_20260102_000000.tar.gz", 200, base + 2)
        _write(dest / "svc_20260103_000000.tar.gz", 200, base + 3)
        _write(dest / "sub" / ".rclone-trash" / "svc_20251231_000000.tar.gz", 200, base)
        _write(extra / "svc_20251201_000000.tar.gz", 200, base)
        _write(extra / "unrelated.txt", 100, base)

        bmod.rotate_keep(dest, "svc", 2, trash_dirs=[extra])
        assert sorted(p.name for p in dest.glob("svc_*")) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ]
        assert not (dest / "sub" / ".rclone-trash" / "svc_20251231_000000.tar.gz").exists()
        assert sorted(p.name for p in extra.iterdir()) == ["unrelated.txt"]


def test_keep_validation_and_enforce_keep_primitive() -> None:
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        dest = Path(td)
        for bad in (0, -1):
            try:
                bmod.rotate_keep(dest, "svc", bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"rotate_keep accepted keep={bad}")
        try:
            bmod.enforce_keep([], 0, lambda it: None)
        except ValueError:
            pass
        else:
            raise AssertionError("enforce_keep accepted keep=0")


class FakeRclone:
    """Deterministic in-memory rclone double for retention tests."""

    def __init__(self, live: list[str], trashed: list[str], meta: dict | None = None) -> None:
        self.live = list(live)
        self.trashed = list(trashed)
        self.meta = meta or {}
        self.calls: list[list[str]] = []
        self.deleted: list[str] = []

    def __call__(self, args: list[str], conf: str, *, capture: bool = True):
        self.calls.append(list(args))
        cmd = args[0]
        if cmd == "lsf":
            if "--drive-trashed-only" in args:
                out = "\n".join(self.trashed)
            else:
                out = "\n".join(self.live)
            return subprocess.CompletedProcess(args, 0, out + ("\n" if out else ""), "")
        if cmd == "lsjson":
            return subprocess.CompletedProcess(
                args, 0, json.dumps(self.meta.get(args[1], [])), ""
            )
        if cmd in ("copy", "delete"):
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd == "deletefile":
            self.deleted.append(args[1])
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", f"unexpected rclone {cmd}")


def _iso_mtime(day: int) -> str:
    return f"2026-01-{day:02d}T00:00:00Z"


def test_remote_live_and_trashed_union_capped_at_two() -> None:
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        conf = Path(td) / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        archive = Path(td) / "svc_20260104_000000.tar.gz"
        archive.write_bytes(b"x" * 200)

        remote_root = "remote-a:"
        prefix = "Backups/Stacks/Core/svc"
        dest = "remote-a:Backups/Stacks/Core/svc/"
        trashed = [
            f"{prefix}/svc_20251230_000000.tar.gz",
            f"{prefix}/svc_20251231_000000.tar.gz",
        ]
        live = [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
            "svc_20260104_000000.tar.gz",
        ]
        meta = {
            dest: [
                {"Path": n, "Size": 200, "ModTime": _iso_mtime(int(n[10:12]))}
                for n in live
            ],
            remote_root: [
                {"Path": p, "Size": 200, "ModTime": "2025-12-30T00:00:00Z"}
                for p in trashed
            ],
        }
        fake = FakeRclone(live, trashed, meta)
        original = bmod._rclone
        bmod._rclone = fake
        try:
            bcfg = {
                "keep": 2,
                "rclone": {
                    "enabled": True,
                    "config": str(conf),
                    "remote": "remote-a:Backups/Stacks/Core",
                },
            }
            bmod.maybe_rclone(archive, bcfg, "svc")
        finally:
            bmod._rclone = original

        assert sorted(fake.deleted) == sorted(
            [
                f"{dest}svc_20260102_000000.tar.gz",
                f"{remote_root}{trashed[0]}",
                f"{remote_root}{trashed[1]}",
            ]
        ), fake.deleted
        assert all(call[0] != "cleanup" for call in fake.calls), "global trash purge forbidden"
        deletefile_calls = [c for c in fake.calls if c[0] == "deletefile"]
        assert len(deletefile_calls) == 3
        assert all("--drive-use-trash=false" in c for c in deletefile_calls)
        trashed_deletes = [c for c in deletefile_calls if "--drive-trashed-only" in c]
        assert sorted(c[1] for c in trashed_deletes) == sorted(
            f"{remote_root}{p}" for p in trashed
        ), trashed_deletes
        pre_purges = [c for c in fake.calls if c[0] == "delete"]
        assert pre_purges, "pre-upload trash purge missing"
        assert all(
            "--drive-trashed-only" in c
            and "--drive-use-trash=false" in c
            and "--include" in c
            and f"{prefix}/**" in c
            for c in pre_purges
        ), pre_purges


def test_remote_drops_tiny_preexisting_archive() -> None:
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        conf = Path(td) / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        archive = Path(td) / "svc_20260104_000000.tar.gz"
        archive.write_bytes(b"x" * 200)
        dest = "remote-a:Backups/Stacks/Core/svc/"
        live = [
            "svc_20251230_000000.tar.gz",  # 20 bytes: corrupt old dump
            "svc_20260103_000000.tar.gz",
            "svc_20260104_000000.tar.gz",
        ]
        meta = {
            dest: [
                {"Path": n, "Size": 20 if "1230" in n else 200, "ModTime": _iso_mtime(3)}
                for n in live
            ]
        }
        fake = FakeRclone(live, [], meta)
        original = bmod._rclone
        bmod._rclone = fake
        try:
            bcfg = {
                "keep": 2,
                "rclone": {
                    "enabled": True,
                    "config": str(conf),
                    "remote": "remote-a:Backups/Stacks/Core",
                },
            }
            bmod.maybe_rclone(archive, bcfg, "svc")
        finally:
            bmod._rclone = original
        assert fake.deleted == [f"{dest}svc_20251230_000000.tar.gz"], fake.deleted


def test_integrity_gate_blocks_remote_and_local_rotation() -> None:
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        dest = Path(td) / "backups"
        dest.mkdir()
        _write(dest / "svc_20260101_000000.tar.gz", 200, time.time() - 86400)
        cfg = {
            "backup": {
                "enabled": True,
                "interval_sec": 86400,
                "keep": 2,
                "dir": str(dest),
                "rclone": {"enabled": False},
            }
        }
        stacks = {
            "order": ["svc"],
            "stacks": {
                "svc": {
                    "placement": "single-writer",
                    "backup": True,
                    "backup_spec": {"method": "test-tiny"},
                }
            },
        }

        def fake_method(name, st, spec, d, stamp, bcfg):
            archive = d / f"{name}_{stamp}.tar.gz"
            archive.write_bytes(b"x" * 20)
            return archive

        calls: list[str] = []
        saved = (
            bmod.load_all_stacks,
            bmod.load_jsonc,
            bmod.METHODS,
            bmod.maybe_rclone,
            bmod.rotate_keep,
        )
        bmod.load_all_stacks = lambda: stacks
        bmod.load_jsonc = lambda path: cfg
        bmod.METHODS = {**saved[2], "test-tiny": fake_method}
        bmod.maybe_rclone = lambda *a, **k: calls.append("rclone")
        bmod.rotate_keep = lambda *a, **k: calls.append("rotation")
        try:
            with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}):
                rc = bmod.run_backup("svc")
        finally:
            (
                bmod.load_all_stacks,
                bmod.load_jsonc,
                bmod.METHODS,
                bmod.maybe_rclone,
                bmod.rotate_keep,
            ) = saved
        assert rc == 1
        assert calls == [], calls
        assert sorted(p.name for p in dest.glob("svc_*")) == ["svc_20260101_000000.tar.gz"]


def test_config_keep_is_two_everywhere() -> None:
    cfg = bmod.load_jsonc(ROOT / "assets" / "fluid.jsonc")
    assert cfg["backup"]["keep"] == 2
    assert cfg["snapshot"]["keep"] == 2
    # Frequencies unchanged.
    assert cfg["sync"]["watch_sec"] == 15
    assert cfg["snapshot"]["interval_sec"] == 300
    assert cfg["continuous"]["resync_interval_sec"] == 3600
    assert cfg["backup"]["interval_sec"] == 86400

    stacks_text = (ROOT / "assets" / "stacks.jsonc").read_text(encoding="utf-8")
    assert '"keep": 3' not in stacks_text
    stacks = bmod.load_jsonc(ROOT / "assets" / "stacks.jsonc")
    repl_keeps = [
        st["replication"]["keep"]
        for st in stacks["stacks"].values()
        if "keep" in (st.get("replication") or {})
    ]
    assert repl_keeps and set(repl_keeps) == {2}, repl_keeps

    ci = (ROOT / "assets" / "ci-templates" / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"keep": 2' in ci
    assert '"keep": 3' not in ci


def main() -> int:
    tests = [
        test_local_live_and_colocated_trash_union,
        test_local_nested_rclone_trash_and_configured_backup_dir,
        test_keep_validation_and_enforce_keep_primitive,
        test_remote_live_and_trashed_union_capped_at_two,
        test_remote_drops_tiny_preexisting_archive,
        test_integrity_gate_blocks_remote_and_local_rotation,
        test_config_keep_is_two_everywhere,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
