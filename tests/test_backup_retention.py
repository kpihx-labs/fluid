#!/usr/bin/env python3
"""Retention tests: max 2 copies of each backup on every destination + its trash.

Covers local mounts with colocated .Trash-* dirs, remote mounts with trashed
copies (mocked rclone), and keep=2 config invariants. No global trash purge is
used anywhere: deletion is always direct and scoped to one backup prefix.
"""

from __future__ import annotations

import io
import json
import os
from datetime import datetime, timezone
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
        if cmd in ("copy", "copyto", "delete"):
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
            bmod.enforce_destination_keep,
            bmod.converge_backup_destinations,
        )
        bmod.load_all_stacks = lambda: stacks
        bmod.load_jsonc = lambda path: cfg
        bmod.METHODS = {**saved[2], "test-tiny": fake_method}
        bmod.maybe_rclone = lambda *a, **k: calls.append("rclone")
        bmod.rotate_keep = lambda *a, **k: calls.append("rotation")
        bmod.enforce_destination_keep = lambda *a, **k: calls.append("rotation")
        bmod.converge_backup_destinations = lambda *a, **k: calls.append("rotation")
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
                bmod.enforce_destination_keep,
                bmod.converge_backup_destinations,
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


def _union_stacks(names: tuple[str, ...] = ("svc",)) -> dict:
    """Generic backupable stacks for global union retention tests."""
    return {
        "order": list(names),
        "stacks": {
            name: {
                "placement": "single-writer",
                "backup": True,
                "backup_spec": {"method": "test-noop", "rclone_subdir": name},
            }
            for name in names
        },
    }


def _union_bcfg(dest: Path, conf: Path, *, keep: int = 2, rclone_enabled: bool = True) -> dict:
    return {
        "enabled": True,
        "interval_sec": 86400,
        "keep": keep,
        "dir": str(dest),
        "rclone": {
            "enabled": rclone_enabled,
            "config": str(conf),
            "remote": "remote-a:Backups",
        },
    }


def _remote(subdir: str, name: str) -> str:
    return f"remote-a:Backups/{subdir}/{name}"


class _UnionRclone:
    """Deterministic rclone double holding live + trashed copies by subdir."""

    def __init__(
        self,
        live_by_subdir: dict[str, list[str]],
        trashed_by_subdir: dict[str, list[str]] | None = None,
        *,
        remote: str = "remote-a:Backups",
    ) -> None:
        self.remote = remote.rstrip("/")
        self.live = {k: list(v) for k, v in live_by_subdir.items()}
        self.trashed = {k: list(v) for k, v in (trashed_by_subdir or {}).items()}
        self.calls: list[list[str]] = []
        self.deleted: list[str] = []

    def remaining(self, prefix: str) -> list[str]:
        return [
            entry
            for bucket in (self.live, self.trashed)
            for entries in bucket.values()
            for entry in entries
            if Path(entry).name.startswith(f"{prefix}_")
        ]

    def _subdir_for(self, args: list[str]) -> str | None:
        for arg in args:
            target = str(arg).rstrip("/")
            for subdir in self.live:
                if target == f"{self.remote}/{subdir}" or target.endswith(f"/{subdir}"):
                    return subdir
        return None

    def _trashed_subdir_for(self, args: list[str]) -> str | None:
        if "--include" not in args:
            return None
        include = str(args[args.index("--include") + 1])
        for subdir in self.trashed:
            if include.endswith(f"/{subdir}/**") or include.endswith(f"{subdir}/**"):
                return subdir
        return None

    @staticmethod
    def _lsjson(entries: list[str], relative: bool) -> list[dict]:
        out = []
        for entry in entries:
            path = entry.split(":", 1)[1].lstrip("/") if relative else Path(entry).name
            mod = datetime.fromtimestamp(bmod._name_mtime(Path(entry).name), timezone.utc)
            out.append(
                {
                    "Path": path,
                    "Size": 200,
                    "ModTime": mod.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
        return out

    def __call__(self, args: list[str], conf: str, *, capture: bool = True):
        self.calls.append(list(args))
        cmd = args[0]
        if cmd == "lsf":
            if "--drive-trashed-only" in args:
                subdir = self._trashed_subdir_for(args)
                entries = [e.split(":", 1)[1].lstrip("/") for e in self.trashed.get(subdir, [])] if subdir else []
            else:
                subdir = self._subdir_for(args)
                entries = [Path(e).name for e in self.live.get(subdir, [])] if subdir else []
            return subprocess.CompletedProcess(args, 0, "\n".join(entries) + ("\n" if entries else ""), "")
        if cmd == "lsjson":
            if "--drive-trashed-only" in args:
                subdir = self._trashed_subdir_for(args)
                data = self._lsjson(self.trashed.get(subdir, []) if subdir else [], True)
            else:
                subdir = self._subdir_for(args)
                data = self._lsjson(self.live.get(subdir, []) if subdir else [], False)
            return subprocess.CompletedProcess(args, 0, json.dumps(data), "")
        if cmd == "copyto" and ":" not in str(args[2]):
            part = Path(args[2])
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"x" * 200)
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd in ("copy", "copyto", "delete"):
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd == "deletefile":
            target = args[1].rstrip("/")
            self.deleted.append(target)
            for bucket in (self.live, self.trashed):
                for subdir, entries in bucket.items():
                    bucket[subdir] = [e for e in entries if e.rstrip("/") != target]
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", f"unexpected rclone {cmd}")


def test_non_holder_caps_each_destination_without_new_backups() -> None:
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td)
        dest = root / "mount" / "backups"
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        general_trash = root / "Trash"
        _write(general_trash / "files" / "db_20261210_000000.sql.gz", 200, base)
        _write(general_trash / "info" / "db_20261210_000000.sql.gz.trashinfo", 40, base)

        tiny_db = [f"db_202612{day:02d}_000000.sql.gz" for day in range(11, 17)]
        for idx, name in enumerate(tiny_db):
            _write(dest / name, 20, base + idx)
        _write(dest / "app_20261220_182521.tar.gz", 204, base + 20)
        _write(dest / "proxy_20261220_182521.tar.gz.gpg", 300, base + 21)
        _write(dest / "notes.txt", 100, base + 30)
        _write(dest / "other_20261220_182521.tar.gz", 250, base + 30)

        live = {
            "db": [
                _remote("db", "db_20261219_000000.sql.gz"),
                _remote("db", "db_20261220_000000.sql.gz"),
                _remote("db", "db_20261221_000000.sql.gz"),
            ],
            "app": [
                _remote("app", "app_20261225_000000.tar.gz"),
                _remote("app", "app_20261226_000000.tar.gz"),
            ],
            "proxy": [
                _remote("proxy", "proxy_20261225_000000.tar.gz.gpg"),
                _remote("proxy", "proxy_20261226_000000.tar.gz.gpg"),
            ],
        }
        fake = _UnionRclone(live)
        stacks = _union_stacks(("db", "app", "proxy"))
        cfg = {"backup": _union_bcfg(dest, conf)}
        saved = (bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone)
        bmod.load_all_stacks = lambda: stacks
        bmod.load_jsonc = lambda path: cfg
        bmod._rclone = fake
        try:
            with mock.patch("fluid.core.compose.compose_is_up", return_value=False), mock.patch.dict(
                os.environ, {"FLUID_NO_NOTIFY": "1"}
            ):
                rc = bmod.run_backup("all")
        finally:
            bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone = saved

        assert rc == 0
        assert all(not (dest / name).exists() for name in tiny_db)
        for prefix in ("db", "app", "proxy"):
            local = [p.name for p in dest.glob(f"{prefix}_*")]
            remote = [Path(e).name for e in fake.remaining(prefix)]
            assert len(local) <= 2, (prefix, local)
            assert len(remote) <= 2, (prefix, remote)
        assert sorted(Path(e).name for e in fake.remaining("app")) == [
            "app_20261225_000000.tar.gz",
            "app_20261226_000000.tar.gz",
        ]
        assert sorted(Path(e).name for e in fake.remaining("proxy")) == [
            "proxy_20261225_000000.tar.gz.gpg",
            "proxy_20261226_000000.tar.gz.gpg",
        ]
        assert (dest / "notes.txt").is_file()
        assert (dest / "other_20261220_182521.tar.gz").is_file()
        assert (general_trash / "files" / "db_20261210_000000.sql.gz").is_file()
        assert (general_trash / "info" / "db_20261210_000000.sql.gz.trashinfo").is_file()
        assert fake.deleted == [_remote("db", "db_20261219_000000.sql.gz")]
        assert all(call[0] != "cleanup" for call in fake.calls)
        deletefile_calls = [c for c in fake.calls if c[0] == "deletefile"]
        assert deletefile_calls
        assert all("--drive-use-trash=false" in c for c in deletefile_calls)


def test_per_destination_three_to_two_by_timestamp() -> None:
    """No global-union budget: each destination independently keeps 2 newest."""
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td)
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        stacks = _union_stacks()
        saved = bmod._rclone
        try:
            # Local copy oldest → local pruned; two newer remote copies remain remote.
            dest = root / "local-oldest"
            _write(dest / "svc_20260101_000000.tar.gz", 200, base)
            fake = _UnionRclone(
                {"svc": [
                    _remote("svc", "svc_20260102_000000.tar.gz"),
                    _remote("svc", "svc_20260103_000000.tar.gz"),
                ]}
            )
            bmod._rclone = fake
            kept = bmod.enforce_destination_keep(
                _union_bcfg(dest, conf), dest, 2, stacks=stacks, prefixes=["svc"]
            )
            assert len(kept) == 3
            assert sorted(p.name for p in dest.glob("svc_*")) == ["svc_20260101_000000.tar.gz"]
            assert sorted(Path(e).name for e in fake.remaining("svc")) == [
                "svc_20260102_000000.tar.gz",
                "svc_20260103_000000.tar.gz",
            ]
            assert fake.deleted == []

            # Local copy newest → oldest remote copy pruned; each destination keeps its own 2.
            dest = root / "local-newest"
            fresh = dest / "svc_20260105_000000.tar.gz"
            _write(fresh, 200, base)
            _write(dest / "svc_20260104_000000.tar.gz", 200, base)
            fake = _UnionRclone(
                {"svc": [
                    _remote("svc", "svc_20260101_000000.tar.gz"),
                    _remote("svc", "svc_20260103_000000.tar.gz"),
                ]}
            )
            bmod._rclone = fake
            kept = bmod.enforce_destination_keep(
                _union_bcfg(dest, conf), dest, 2, stacks=stacks, prefixes=["svc"]
            )
            assert len(kept) == 4
            assert fresh.is_file()
            # No global-union budget: remote keeps its own 2 copies, untouched.
            assert fake.deleted == []
            assert sorted(Path(e).name for e in fake.remaining("svc")) == [
                "svc_20260101_000000.tar.gz",
                "svc_20260103_000000.tar.gz",
            ]
            assert sorted(p.name for p in dest.glob("svc_*")) == [
                "svc_20260104_000000.tar.gz",
                "svc_20260105_000000.tar.gz",
            ]
        finally:
            bmod._rclone = saved


def test_per_destination_preserves_unrelated_and_general_trash() -> None:
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td)
        dest = root / "backups"
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        for day in (1, 2, 3):
            _write(dest / f"svc_202601{day:02d}_000000.tar.gz", 200, base + day)
        _write(dest / "other_20260101_000000.tar.gz", 250, base + 10)

        colocated = dest / ".Trash-1000"
        _write(colocated / "files" / "svc_20251231_000000.tar.gz", 200, base)
        _write(colocated / "info" / "svc_20251231_000000.tar.gz.trashinfo", 40, base)
        _write(colocated / "files" / "notes.pdf", 300, base + 10)
        _write(colocated / "info" / "notes.pdf.trashinfo", 40, base + 10)

        general = root / "Trash"
        _write(general / "files" / "svc_20251230_000000.tar.gz", 200, base)
        _write(general / "info" / "svc_20251230_000000.tar.gz.trashinfo", 40, base)

        fake = _UnionRclone({})
        saved = bmod._rclone
        bmod._rclone = fake
        try:
            kept = bmod.enforce_destination_keep(
                _union_bcfg(dest, conf), dest, 2, stacks=_union_stacks(), prefixes=["svc"]
            )
        finally:
            bmod._rclone = saved

        assert len(kept) == 2
        assert sorted(p.name for p in dest.glob("svc_*")) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ]
        assert not (colocated / "files" / "svc_20251231_000000.tar.gz").exists()
        assert not (colocated / "info" / "svc_20251231_000000.tar.gz.trashinfo").exists()
        assert sorted(p.name for p in (colocated / "files").iterdir()) == ["notes.pdf"]
        assert (colocated / "info" / "notes.pdf.trashinfo").is_file()
        assert (dest / "other_20260101_000000.tar.gz").is_file()
        assert (general / "files" / "svc_20251230_000000.tar.gz").is_file()
        assert (general / "info" / "svc_20251230_000000.tar.gz.trashinfo").is_file()
        assert all(call[0] != "cleanup" for call in fake.calls)


def test_protected_name_never_deleted() -> None:
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td)
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        stacks = _union_stacks()
        fake = _UnionRclone({})
        saved = bmod._rclone
        bmod._rclone = fake
        try:
            fresh = "svc_20261228_000000.tar.gz"
            dest = root / "valid"
            _write(dest / fresh, 200, base + 28)
            _write(dest / "svc_20261226_000000.tar.gz", 200, base + 26)
            _write(dest / "svc_20261227_000000.tar.gz", 200, base + 27)
            bmod.enforce_destination_keep(
                _union_bcfg(dest, conf), dest, 2,
                protected_name=fresh, stacks=stacks, prefixes=["svc"],
            )
            assert (dest / fresh).is_file()
            assert (dest / "svc_20261227_000000.tar.gz").is_file()
            assert not (dest / "svc_20261226_000000.tar.gz").exists()

            tiny_fresh = "svc_20261228_000000.tar.gz"
            dest = root / "tiny"
            _write(dest / tiny_fresh, 20, base + 28)
            _write(dest / "svc_20261225_000000.tar.gz", 200, base + 25)
            _write(dest / "svc_20261226_000000.tar.gz", 200, base + 26)
            _write(dest / "svc_20261227_000000.tar.gz", 200, base + 27)
            bmod.enforce_destination_keep(
                _union_bcfg(dest, conf), dest, 2,
                protected_name=tiny_fresh, stacks=stacks, prefixes=["svc"],
            )
            assert (dest / tiny_fresh).is_file()
            assert (dest / "svc_20261227_000000.tar.gz").is_file()
            assert (dest / "svc_20261226_000000.tar.gz").is_file()
            assert not (dest / "svc_20261225_000000.tar.gz").exists()
        finally:
            bmod._rclone = saved


def test_remote_enumeration_failure_still_enforces_local() -> None:
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td)
        dest = root / "backups"
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        for day in (1, 2, 3):
            _write(dest / f"svc_202601{day:02d}_000000.tar.gz", 200, base + day)

        class FailingEnumRclone:
            def __init__(self) -> None:
                self.calls: list[list[str]] = []

            def __call__(self, args: list[str], conf: str, *, capture: bool = True):
                self.calls.append(list(args))
                if args[0] in ("lsf", "lsjson"):
                    return subprocess.CompletedProcess(args, 1, "", "simulated remote failure")
                return subprocess.CompletedProcess(args, 0, "", "")

        fake = FailingEnumRclone()
        saved = bmod._rclone
        bmod._rclone = fake
        try:
            kept = bmod.enforce_destination_keep(
                _union_bcfg(dest, conf), dest, 2, stacks=_union_stacks(), prefixes=["svc"]
            )
        finally:
            bmod._rclone = saved

        assert sorted(p.name for p in kept) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ]
        assert sorted(p.name for p in dest.glob("svc_*")) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ]
        assert any(c[0] in ("lsf", "lsjson") for c in fake.calls)


def test_remote_delete_idempotent_when_object_already_absent() -> None:
    """rc=4 absence errors mean the desired permanent absence already holds."""
    cases = (
        (
            "remote-a:Backups/Stacks/svc/svc_20251230_000000.tar.gz",
            False,
            "ERROR : failed to delete: object not found",
        ),
        (
            "remote-a:Trash/Backups/svc/svc_20251230_000000.tar.gz",
            True,
            "ERROR : failed to delete: doesn't exist",
        ),
    )
    for target, trashed, stderr in cases:
        calls: list[list[str]] = []

        def fake_rclone(args: list[str], conf: str, *, capture: bool = True):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 4, "", stderr)

        saved = bmod._rclone
        bmod._rclone = fake_rclone
        try:
            bmod._delete_retention_item(
                bmod.RetentionItem(Path(target).name, 0.0, 200, trashed, target), "rclone.conf"
            )
        finally:
            bmod._rclone = saved
        assert len(calls) == 1, calls
        assert calls[0][0] == "deletefile" and calls[0][1] == target
        assert "--drive-use-trash=false" in calls[0]
        assert ("--drive-trashed-only" in calls[0]) == trashed


def test_remote_delete_still_fails_closed_on_real_errors() -> None:
    """Only rc=4 absence messages are idempotent; every other rclone error propagates."""
    target = "remote-a:Backups/Stacks/svc/svc_20251230_000000.tar.gz"
    cases = (
        (4, "permission denied: insufficient access"),
        (1, "invalid_grant: token has been expired or revoked"),
        (1, "object not found"),
    )
    for rc, stderr in cases:
        def fake_rclone(args: list[str], conf: str, *, capture: bool = True):
            return subprocess.CompletedProcess(args, rc, "", stderr)

        saved = bmod._rclone
        bmod._rclone = fake_rclone
        try:
            bmod._delete_retention_item(
                bmod.RetentionItem(Path(target).name, 0.0, 200, False, target), "rclone.conf"
            )
        except RuntimeError as e:
            assert f"rc={rc}" in str(e), str(e)
            assert stderr in str(e), str(e)
            assert target in str(e), str(e)
        else:
            raise AssertionError(f"delete silently ignored rc={rc}: {stderr}")
        finally:
            bmod._rclone = saved


def test_purge_remote_trash_idempotent_on_absent_trashed_object() -> None:
    """Scoped pre-upload trash purge tolerates rc=4 absence, warns on real errors."""
    calls: list[list[str]] = []

    def fake_rclone(args: list[str], conf: str, *, capture: bool = True):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 4, "", "ERROR: object not found")

    saved = bmod._rclone
    bmod._rclone = fake_rclone
    try:
        with mock.patch("sys.stderr", new=io.StringIO()) as err, mock.patch.object(
            bmod.fluidlog, "warning"
        ) as warn:
            bmod._purge_remote_trash("rclone.conf", "remote-a:", "Backups/Stacks/svc/**")
    finally:
        bmod._rclone = saved
    assert calls and calls[0][0] == "delete"
    assert "--drive-trashed-only" in calls[0] and "--drive-use-trash=false" in calls[0]
    assert err.getvalue() == ""
    warn.assert_not_called()

    def failing_rclone(args: list[str], conf: str, *, capture: bool = True):
        return subprocess.CompletedProcess(args, 1, "", "invalid_grant")

    bmod._rclone = failing_rclone
    try:
        with mock.patch("sys.stderr", new=io.StringIO()) as err, mock.patch.object(
            bmod.fluidlog, "warning"
        ) as warn:
            bmod._purge_remote_trash("rclone.conf", "remote-a:", "Backups/Stacks/svc/**")
    finally:
        bmod._rclone = saved
    assert "invalid_grant" in err.getvalue()
    warn.assert_called_once()


def test_mount_root_trash_scoped_purge() -> None:
    """Purge only trash on the mount that hosts a declared local destination."""
    base = time.time() - 86400
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td).resolve()
        mount_root = root / "mnt" / "vol-a"
        dest = mount_root / "Backups" / "Fluid"
        unrelated_mount = root / "mnt" / "vol-b"
        home_trash = root / "home" / "operator" / ".local" / "share" / "Trash"
        files = mount_root / ".Trash-1000" / "files"
        info = mount_root / ".Trash-1000" / "info"
        rclone_trash = mount_root / ".rclone-trash"

        # Live copies of the declared prefixes: only svc exceeds keep=2.
        for day in (1, 2, 3):
            _write(dest / f"svc_202601{day:02d}_000000.tar.gz", 200, base + day)
        _write(dest / "vzdump_20260101_000000.tar.gz", 200, base + 1)
        _write(dest / "backup_20260101_000000.tar.gz", 200, base + 1)

        # Multiple stale copies of each declared prefix at the mount root trash.
        stale_names = [
            *(f"svc_202601{day:02d}_000000.tar.gz" for day in range(12, 20)),
            *(f"vzdump_202601{day:02d}_000000.tar.gz" for day in (12, 13, 14)),
            *(f"backup_202601{day:02d}_000000.tar.gz" for day in (15, 16)),
        ]
        for idx, name in enumerate(stale_names):
            _write(files / name, 200, base + idx)
            _write(info / f"{name}.trashinfo", 40, base + idx)
        _write(files / "notes.pdf", 300, base + 30)
        _write(info / "notes.pdf.trashinfo", 40, base + 30)
        _write(rclone_trash / "svc_20251231_000000.tar.gz", 200, base)
        _write(rclone_trash / "notes.txt", 100, base)

        # Simulated general user trash and trash of an unrelated mount.
        _write(home_trash / "files" / "svc_20251230_000000.tar.gz", 200, base)
        _write(home_trash / "info" / "svc_20251230_000000.tar.gz.trashinfo", 40, base)
        _write(home_trash / "files" / "notes.pdf", 300, base)
        other_files = unrelated_mount / ".Trash-1000" / "files"
        other_info = unrelated_mount / ".Trash-1000" / "info"
        _write(other_files / "svc_20251230_000000.tar.gz", 200, base)
        _write(other_info / "svc_20251230_000000.tar.gz.trashinfo", 40, base)
        _write(other_files / "notes.pdf", 300, base)
        _write(unrelated_mount / ".rclone-trash" / "svc_20251230_000000.tar.gz", 200, base)

        stacks = _union_stacks(("svc", "vzdump", "backup"))
        bcfg = {"dir": str(dest), "keep": 2, "rclone": {"enabled": False}}
        with mock.patch.object(
            bmod, "_mountinfo_mount_points", lambda *a, **k: [mount_root, unrelated_mount]
        ):
            bmod.enforce_destination_keep(
                bcfg,
                dest,
                2,
                stacks=stacks,
                scope="local",
                destinations=[bmod.BackupDestination("local", str(dest), "")],
            )

        assert sorted(p.name for p in dest.glob("svc_*")) == [
            "svc_20260102_000000.tar.gz",
            "svc_20260103_000000.tar.gz",
        ]
        assert sorted(p.name for p in files.iterdir()) == ["notes.pdf"]
        assert sorted(p.name for p in info.iterdir()) == ["notes.pdf.trashinfo"]
        assert sorted(p.name for p in rclone_trash.iterdir()) == ["notes.txt"]
        assert (home_trash / "files" / "svc_20251230_000000.tar.gz").is_file()
        assert (home_trash / "info" / "svc_20251230_000000.tar.gz.trashinfo").is_file()
        assert (home_trash / "files" / "notes.pdf").is_file()
        assert (other_files / "svc_20251230_000000.tar.gz").is_file()
        assert (other_info / "svc_20251230_000000.tar.gz.trashinfo").is_file()
        assert (other_files / "notes.pdf").is_file()
        assert (unrelated_mount / ".rclone-trash" / "svc_20251230_000000.tar.gz").is_file()


def test_mount_root_resolution_and_local_trash_dirs() -> None:
    """Longest simulated mount wins, st_dev fallback works, mount-root trash is discovered."""
    with tempfile.TemporaryDirectory(prefix="fluid-ret-test-") as td:
        root = Path(td).resolve()
        outer = root / "mnt"
        inner = outer / "nested"
        dest = inner / "Backups" / "Fluid"
        files = inner / ".Trash-1000" / "files"
        info = inner / ".Trash-1000" / "info"
        rclone_trash = inner / ".rclone-trash"
        for p in (dest, files, info, rclone_trash):
            p.mkdir(parents=True, exist_ok=True)

        with mock.patch.object(
            bmod, "_mountinfo_mount_points", lambda *a, **k: [root, outer, inner]
        ):
            assert bmod._mount_root(dest) == inner
            assert bmod._mount_root(outer / "other") == outer
            assert bmod._mount_root(root / "top") == root
            got_dirs = bmod._local_trash_dirs(dest, [])
        assert {files, info, rclone_trash} <= set(got_dirs)

        with mock.patch.object(bmod, "_mountinfo_mount_points", lambda *a, **k: []):
            got = bmod._mount_root(dest)
        dev = os.stat(dest).st_dev
        expected = dest
        while expected.parent != expected and os.stat(expected.parent).st_dev == dev:
            expected = expected.parent
        assert got == expected
        assert dest.is_relative_to(got)
        assert os.stat(got).st_dev == dev


def main() -> int:
    tests = [
        test_local_live_and_colocated_trash_union,
        test_local_nested_rclone_trash_and_configured_backup_dir,
        test_keep_validation_and_enforce_keep_primitive,
        test_remote_live_and_trashed_union_capped_at_two,
        test_remote_drops_tiny_preexisting_archive,
        test_integrity_gate_blocks_remote_and_local_rotation,
        test_non_holder_caps_each_destination_without_new_backups,
        test_per_destination_three_to_two_by_timestamp,
        test_per_destination_preserves_unrelated_and_general_trash,
        test_protected_name_never_deleted,
        test_remote_enumeration_failure_still_enforces_local,
        test_remote_delete_idempotent_when_object_already_absent,
        test_remote_delete_still_fails_closed_on_real_errors,
        test_purge_remote_trash_idempotent_on_absent_trashed_object,
        test_mount_root_trash_scoped_purge,
        test_mount_root_resolution_and_local_trash_dirs,
        test_config_keep_is_two_everywhere,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
