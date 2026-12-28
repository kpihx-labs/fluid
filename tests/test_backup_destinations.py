#!/usr/bin/env python3
"""Per-destination backup retention + unification convergence tests.

Three declared destinations (two rclone remotes + one local mount), seven backup
services, asymmetric stale/trashed copies. One `fluid backup all` converges every
destination to the 2 most recent valid archives per service with zero matching
copies left in those destinations' trash. No global-union budget, no general user
trash purge, no hardcoded deployment names.
"""

from __future__ import annotations

import fnmatch
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.backup import backup as bmod  # noqa: E402
from fluid.core import notify as notify_mod  # noqa: E402
from fluid.validate.assets import assert_backup_destinations  # noqa: E402

SERVICES = (
    ("alpha", "Alpha"),
    ("bravo", "Bravo"),
    ("charlie", "Charlie"),
    ("delta", "Delta"),
    ("echo", "Echo"),
    ("foxtrot", "Foxtrot"),
    ("golf", "Golf"),
)
REMOTE_A = "remote-a:Backups/Core"
REMOTE_B = "remote-b:Backups/Core"
AUTH_REMOTE = "remote-broken:Backups/Core"
KEEP = 2
SIZE = 200


def _fname(service: str, stamp: str) -> str:
    return f"{service}_{stamp}.tar.gz.gpg"


def _stamp_mtime(name: str) -> float:
    return bmod._name_mtime(name) or 0.0


def _write(path: Path, size: int = SIZE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    mt = _stamp_mtime(path.name)
    if mt:
        os.utime(path, (mt, mt))


def _live_files(directory: Path) -> list[str]:
    """Live archive names under a local destination, excluding trash + sidecars."""
    return [
        p.name
        for p in directory.rglob("*")
        if p.is_file()
        and not any(
            part in {".Trash", ".rclone-trash"} or part.startswith(".Trash-")
            for part in p.relative_to(directory).parts
        )
        and not p.name.endswith(".trashinfo")
    ]


def _stacks() -> dict:
    return {
        "order": [name for name, _ in SERVICES],
        "stacks": {
            name: {
                "placement": "single-writer",
                "backup": True,
                "backup_spec": {"method": "test-noop", "rclone_subdir": subdir},
            }
            for name, subdir in SERVICES
        },
    }


class FakeRclone:
    """In-memory rclone double with live + trashed files across two remotes."""

    def __init__(self) -> None:
        self.live: dict[str, tuple[int, float]] = {}
        self.trashed: dict[str, tuple[int, float]] = {}
        self.calls: list[list[str]] = []
        self.deleted: list[str] = []

    def add(self, path: str, *, trashed: bool = False, size: int = SIZE) -> None:
        entry = (size, _stamp_mtime(Path(path).name))
        (self.trashed if trashed else self.live)[path] = entry

    def entries(self, prefix: str, *, trashed: bool = False) -> list[str]:
        bucket = self.trashed if trashed else self.live
        return sorted(p for p in bucket if Path(p).name.startswith(f"{prefix}_"))

    def _match(self, args: list[str], trashed: bool) -> dict[str, tuple[int, float]]:
        target = str(args[1]).rstrip("/")
        bucket = self.trashed if trashed else self.live
        include = str(args[args.index("--include") + 1]) if "--include" in args else None
        out: dict[str, tuple[int, float]] = {}
        for path, meta in bucket.items():
            rname, _, rel = path.partition(":")
            if not path.startswith(target):
                continue
            if include is not None:
                rel_no_slash = rel.lstrip("/")
                if not fnmatch.fnmatchcase(rel_no_slash, include.lstrip("/")):
                    continue
            key = rel.lstrip("/") if trashed else Path(path).name
            out[key] = meta
        return out

    @staticmethod
    def _iso(mtime: float) -> str:
        from datetime import datetime, timezone

        return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def __call__(self, args: list[str], conf: str, *, capture: bool = True):
        self.calls.append(list(args))
        cmd = args[0]
        if cmd == "lsf":
            trashed = "--drive-trashed-only" in args
            entries = self._match(args, trashed)
            lines = sorted(entries)
            return subprocess.CompletedProcess(args, 0, "\n".join(lines) + ("\n" if lines else ""), "")
        if cmd == "lsjson":
            trashed = "--drive-trashed-only" in args
            entries = self._match(args, trashed)
            data = [
                {"Path": key, "Size": size, "ModTime": self._iso(mt)}
                for key, (size, mt) in entries.items()
            ]
            return subprocess.CompletedProcess(args, 0, json.dumps(data), "")
        if cmd in ("copyto", "copy"):
            src, dst = str(args[1]), str(args[2])
            if ":" in src:
                size, mt = self.live.get(src, self.trashed.get(src, (SIZE, _stamp_mtime(Path(src).name))))
                content = b"x" * size
            else:
                local = Path(src)
                if not local.is_file():
                    return subprocess.CompletedProcess(args, 1, "", f"missing source {src}")
                content = local.read_bytes()
                size, mt = len(content), _stamp_mtime(local.name)
            if ":" in dst:
                if cmd == "copy":
                    dst = f"{dst.rstrip('/')}/{Path(src).name}"
                self.live[dst] = (size, mt)
            else:
                Path(dst).write_bytes(content)
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd == "deletefile":
            target = str(args[1]).rstrip("/")
            self.deleted.append(target)
            bucket = self.trashed if "--drive-trashed-only" in args else self.live
            bucket.pop(target, None)
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd == "delete":
            include = str(args[args.index("--include") + 1])
            self.trashed = {
                p: meta
                for p, meta in self.trashed.items()
                if not fnmatch.fnmatchcase(p.partition(":")[2].lstrip("/"), include.lstrip("/"))
            }
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", f"unexpected rclone {cmd}")


class _InvalidGrantRclone(FakeRclone):
    """One declared remote fails every rclone operation with an OAuth invalid_grant."""

    def __init__(self, broken: str) -> None:
        super().__init__()
        self.broken = broken
        self.broken_calls: list[list[str]] = []

    def __call__(self, args: list[str], conf: str, *, capture: bool = True):
        if any(str(a).startswith(self.broken) for a in args[1:]):
            self.broken_calls.append(list(args))
            return subprocess.CompletedProcess(
                args,
                1,
                "",
                "ERROR: oauth2: invalid_grant (Token has been expired or revoked.)",
            )
        return super().__call__(args, conf, capture=capture)


def _make_destinations(root: Path, fake: FakeRclone) -> tuple[dict, Path, Path]:
    """Build the exact asymmetric scenario described by the bug report."""
    conf = root / "rclone.conf"
    conf.write_text("[remote-a]\ntype = drive\n[remote-b]\ntype = drive\n", encoding="utf-8")
    local_work = root / "home" / ".local" / "share" / "fluid" / "backups"
    external = root / "external" / "backups"
    external.mkdir(parents=True, exist_ok=True)

    # Destination A: all 7 services × 1 newest common copy.
    for name, subdir in SERVICES:
        fake.add(f"{REMOTE_A}/{subdir}/{_fname(name, '20261228_052626')}")
    fake.add(f"{REMOTE_A}/Alpha/{_fname('alpha', '20251230_000000')}", trashed=True)
    fake.add("remote-a:Misc/notes.pdf", trashed=True, size=300)

    # Destination B (local external mount): 5 services; bravo has 9 stale copies.
    _write(external / "Alpha" / _fname("alpha", "20261228_052626"))
    _write(external / "Alpha" / _fname("alpha", "20261227_000000"))
    for day in range(1, 10):
        _write(external / "Bravo" / _fname("bravo", f"202601{day:02d}_000000"))
    for name, subdir in SERVICES[2:5]:
        _write(external / subdir / _fname(name, "20261228_052626"))
        _write(external / subdir / _fname(name, "20261227_000000"))
    colocated = external / ".Trash-1000"
    _write(colocated / "files" / _fname("bravo", "20251231_000000"))
    _write(colocated / "info" / f"{_fname('bravo', '20251231_000000')}.trashinfo", 40)
    _write(colocated / "files" / _fname("alpha", "20251229_000000"))
    _write(colocated / "info" / f"{_fname('alpha', '20251229_000000')}.trashinfo", 40)
    _write(colocated / "files" / "notes.pdf", 300)
    _write(colocated / "info" / "notes.pdf.trashinfo", 40)
    _write(external / "sub" / ".rclone-trash" / _fname("charlie", "20251229_000000"))

    # Destination C: only 2 services with 6 older copies each.
    for name, subdir in SERVICES[:2]:
        for day in range(11, 17):
            fake.add(f"{REMOTE_B}/{subdir}/{_fname(name, f'202612{day:02d}_000000')}")
    fake.add(f"{REMOTE_B}/Alpha/{_fname('alpha', '20261228_052626')}", trashed=True)
    fake.add(f"{REMOTE_B}/Bravo/{_fname('bravo', '20251230_000000')}", trashed=True)

    # Local working dir: newest archives for alpha/bravo + second copies for foxtrot/golf.
    _write(local_work / _fname("alpha", "20261228_060000"))
    _write(local_work / _fname("bravo", "20261228_060000"))
    _write(local_work / _fname("foxtrot", "20261227_000000"))
    _write(local_work / _fname("golf", "20261227_000000"))

    bcfg = {
        "enabled": True,
        "interval_sec": 86400,
        "keep": KEEP,
        "dir": str(local_work),
        "rclone": {"enabled": True, "config": str(conf), "remote": REMOTE_A},
        "destinations": [REMOTE_A, REMOTE_B, str(external)],
    }
    return {"backup": bcfg}, local_work, external


def _expected_newest() -> dict[str, list[str]]:
    return {
        "alpha": [_fname("alpha", "20261228_052626"), _fname("alpha", "20261228_060000")],
        "bravo": [_fname("bravo", "20261228_052626"), _fname("bravo", "20261228_060000")],
        "charlie": [_fname("charlie", "20261227_000000"), _fname("charlie", "20261228_052626")],
        "delta": [_fname("delta", "20261227_000000"), _fname("delta", "20261228_052626")],
        "echo": [_fname("echo", "20261227_000000"), _fname("echo", "20261228_052626")],
        "foxtrot": [_fname("foxtrot", "20261227_000000"), _fname("foxtrot", "20261228_052626")],
        "golf": [_fname("golf", "20261227_000000"), _fname("golf", "20261228_052626")],
    }


def test_three_destinations_seven_services_converge_via_backup_all() -> None:
    with tempfile.TemporaryDirectory(prefix="fluid-dests-test-") as td:
        root = Path(td)
        fake = FakeRclone()
        cfg, local_work, external = _make_destinations(root, fake)
        general_trash = root / "home" / ".local" / "share" / "Trash"
        _write(general_trash / "files" / _fname("alpha", "20251230_000000"))
        _write(general_trash / "info" / f"{_fname('alpha', '20251230_000000')}.trashinfo", 40)
        _write(general_trash / "files" / "unrelated.txt", 100)

        saved = (bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone)
        bmod.load_all_stacks = _stacks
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
        expected = _expected_newest()
        expected_names = {n for names in expected.values() for n in names}
        for remote in (REMOTE_A, REMOTE_B):
            live = {p: meta for p, meta in fake.live.items() if p.startswith(remote)}
            assert len(live) == len(SERVICES) * KEEP, (remote, len(live))
            for name, _subdir in SERVICES:
                got = sorted(Path(p).name for p in live if Path(p).name.startswith(f"{name}_"))
                assert got == sorted(expected[name]), (remote, name, got)
        # Zero backup copies in remote trash (unrelated trash untouched).
        assert "remote-a:Misc/notes.pdf" in fake.trashed
        assert len(fake.trashed) == 1, fake.trashed

        # Local external destination: exactly the 2 newest per service.
        ext_live = _live_files(external)
        assert sorted(ext_live) == sorted(expected_names), (len(ext_live), ext_live)
        # backup.dir is a publication destination too: 2 newest per service.
        local_live = _live_files(local_work)
        assert sorted(local_live) == sorted(expected_names), (len(local_live), local_live)
        # Colocated trash: only unrelated files survive, sidecars of backups purged.
        colocated = external / ".Trash-1000"
        assert sorted(p.name for p in (colocated / "files").iterdir()) == ["notes.pdf"]
        assert sorted(p.name for p in (colocated / "info").iterdir()) == ["notes.pdf.trashinfo"]
        assert list((external / "sub" / ".rclone-trash").iterdir()) == []
        # General user trash untouched.
        assert (general_trash / "files" / _fname("alpha", "20251230_000000")).is_file()
        assert (general_trash / "info" / f"{_fname('alpha', '20251230_000000')}.trashinfo").is_file()
        assert (general_trash / "files" / "unrelated.txt").is_file()
        # No global-union budget: 4 destinations × 14 = 56 live copies total.
        assert len(fake.live) + len(ext_live) + len(local_live) == 4 * len(SERVICES) * KEEP
        # No global trash purge, all remote deletes are direct & permanent.
        assert all(call[0] != "cleanup" for call in fake.calls)
        delete_calls = [c for c in fake.calls if c[0] == "deletefile"]
        assert delete_calls
        assert all("--drive-use-trash=false" in c for c in delete_calls)
        assert all(
            "--drive-trashed-only" in c for c in delete_calls if any(c[1] == p for p in [
                f"{REMOTE_A}/Alpha/{_fname('alpha', '20251230_000000')}",
                f"{REMOTE_B}/Alpha/{_fname('alpha', '20261228_052626')}",
                f"{REMOTE_B}/Bravo/{_fname('bravo', '20251230_000000')}",
            ])
        )


def test_post_archive_convergence_publishes_freshest_copy_everywhere() -> None:
    with tempfile.TemporaryDirectory(prefix="fluid-dests-test-") as td:
        root = Path(td)
        fake = FakeRclone()
        cfg, local_work, external = _make_destinations(root, fake)
        saved = bmod._rclone
        bmod._rclone = fake
        try:
            with mock.patch("fluid.core.compose.compose_is_up", return_value=False):
                bmod.converge_backup_destinations(
                    cfg["backup"], local_work, KEEP, stacks=_stacks(), strict=True
                )
            fresh = _fname("alpha", "20261229_000000")
            _write(local_work / fresh)
            bmod.converge_backup_destinations(
                cfg["backup"],
                local_work,
                KEEP,
                protected_name=fresh,
                stacks=_stacks(),
                strict=True,
            )
        finally:
            bmod._rclone = saved

        assert (local_work / fresh).is_file()
        for remote in (REMOTE_A, REMOTE_B):
            alpha = sorted(
                Path(p).name
                for p in fake.live
                if p.startswith(remote) and Path(p).name.startswith("alpha_")
            )
            assert alpha == sorted([fresh, _fname("alpha", "20261228_060000")]), (remote, alpha)
        ext_alpha = sorted(
            p.name for p in (external / "Alpha").glob("alpha_*")
        )
        assert ext_alpha == sorted([fresh, _fname("alpha", "20261228_060000")]), ext_alpha
        local_alpha = sorted(
            p.name for p in local_work.glob("alpha_*")
        )
        assert local_alpha == sorted([fresh, _fname("alpha", "20261228_060000")]), local_alpha
        assert len(fake.trashed) == 1


def test_configured_remote_backup_dir_trash_purged() -> None:
    """Configured rclone.backup_dir trash is scoped to backup prefixes only."""
    with tempfile.TemporaryDirectory(prefix="fluid-dests-test-") as td:
        root = Path(td)
        fake = FakeRclone()
        cfg, local_work, _external = _make_destinations(root, fake)
        cfg["backup"]["rclone"]["backup_dir"] = "remote-a:Trash/Backups"
        stale = f"remote-a:Trash/Backups/Alpha/{_fname('alpha', '20251230_000000')}"
        unrelated = "remote-a:Trash/Backups/Alpha/notes.pdf"
        fake.add(stale, trashed=True)
        fake.add(unrelated, trashed=True, size=300)
        saved = bmod._rclone
        bmod._rclone = fake
        try:
            bmod.converge_backup_destinations(
                cfg["backup"], local_work, KEEP, stacks=_stacks(), strict=True
            )
        finally:
            bmod._rclone = saved
        assert stale not in fake.trashed
        assert unrelated in fake.trashed
        assert any(
            c[0] == "deletefile"
            and c[1] == stale
            and "--drive-use-trash=false" in c
            and "--drive-trashed-only" in c
            for c in fake.calls
        )
        assert len(fake.live) == 2 * len(SERVICES) * KEEP


def test_destination_config_defaults_and_validation() -> None:
    bcfg = {
        "dir": "/tmp/work-backups",
        "rclone": {"enabled": True, "config": "/tmp/rclone.conf", "remote": REMOTE_A},
    }
    with mock.patch("pathlib.Path.is_file", return_value=True):
        assert bmod.backup_destinations(bcfg) == [
            bmod.BackupDestination("local", "/tmp/work-backups", ""),
            bmod.BackupDestination("remote", REMOTE_A, "/tmp/rclone.conf"),
        ]
    bcfg["destinations"] = [REMOTE_A, "/tmp/external-backups", REMOTE_B]
    with mock.patch("pathlib.Path.is_file", return_value=True):
        got = bmod.backup_destinations(bcfg)
    assert [d.kind for d in got] == ["local", "remote", "local", "remote"]
    assert [d.root for d in got] == [
        "/tmp/work-backups", REMOTE_A, "/tmp/external-backups", REMOTE_B
    ]
    # Normalized duplicate local roots (backup.dir already listed / trailing slash) dedup.
    bcfg["destinations"] = [
        REMOTE_A, "/tmp/work-backups/", "/tmp/external-backups", "/tmp/work-backups", REMOTE_B
    ]
    with mock.patch("pathlib.Path.is_file", return_value=True):
        got = bmod.backup_destinations(bcfg)
    assert [d.kind for d in got] == ["local", "remote", "local", "remote"]
    assert [d.root for d in got] == [
        "/tmp/work-backups", REMOTE_A, "/tmp/external-backups", REMOTE_B
    ]

    default_bcfg = {
        "dir": "/tmp/work-backups",
        "rclone": {"enabled": True, "config": "/tmp/rclone.conf", "remote": REMOTE_A},
    }
    good = {"backup": {**default_bcfg, "destinations": [REMOTE_A]}}
    assert assert_backup_destinations(good) == [REMOTE_A]
    assert assert_backup_destinations({"backup": default_bcfg}) == []
    for bad in ([], "remote-a:Backups", [""], [REMOTE_A, REMOTE_A], [123]):
        try:
            assert_backup_destinations({"backup": {**default_bcfg, "destinations": bad}})
        except AssertionError:
            pass
        else:
            raise AssertionError(f"assert_backup_destinations accepted {bad!r}")

    shipped = bmod.load_jsonc(ROOT / "assets" / "fluid.jsonc")
    assert len(assert_backup_destinations(shipped)) == 3
    assert shipped["backup"]["keep"] == 2
    assert shipped["backup"]["interval_sec"] == 86400


class _ConcurrentPeerRclone(FakeRclone):
    """Shared remote where two peers enumerate a stale view and race on deletefile."""

    def __init__(self, barrier_target: str) -> None:
        super().__init__()
        self.stale_live: dict[str, tuple[int, float]] = {}
        self.stale_trashed: dict[str, tuple[int, float]] = {}
        self.barrier_target = barrier_target
        self.barrier = threading.Barrier(2, timeout=10)
        self.lock = threading.Lock()
        self.absence_errors: list[tuple[str, int, str]] = []

    def freeze(self) -> None:
        """Snapshot the view both peers enumerate before any delete happens."""
        self.stale_live = dict(self.live)
        self.stale_trashed = dict(self.trashed)

    def _match(self, args: list[str], trashed: bool) -> dict[str, tuple[int, float]]:
        """Enumeration never sees concurrent deletes (stale remote listing view)."""
        target = str(args[1]).rstrip("/")
        bucket = self.stale_trashed if trashed else self.stale_live
        include = str(args[args.index("--include") + 1]) if "--include" in args else None
        out: dict[str, tuple[int, float]] = {}
        for path, meta in bucket.items():
            if not path.startswith(target):
                continue
            if include is not None:
                rel_no_slash = path.partition(":")[2].lstrip("/")
                if not fnmatch.fnmatchcase(rel_no_slash, include.lstrip("/")):
                    continue
            key = path.partition(":")[2].lstrip("/") if trashed else Path(path).name
            out[key] = meta
        return out

    def __call__(self, args: list[str], conf: str, *, capture: bool = True):
        cmd = args[0]
        if cmd == "deletefile":
            target = str(args[1]).rstrip("/")
            trashed = "--drive-trashed-only" in args
            if target == self.barrier_target:
                self.barrier.wait()
            with self.lock:
                bucket = self.trashed if trashed else self.live
                if target not in bucket:
                    stderr = "doesn't exist" if trashed else "object not found"
                    self.absence_errors.append((target, 4, stderr))
                    return subprocess.CompletedProcess(args, 4, "", stderr)
                return super().__call__(args, conf, capture=capture)
        return super().__call__(args, conf, capture=capture)


def test_concurrent_peers_idempotent_remote_delete_no_error_notification() -> None:
    """Two peers converging on the same stale remote object both succeed, no [FLUID · ERR]."""
    with tempfile.TemporaryDirectory(prefix="fluid-dests-race-") as td:
        root = Path(td)
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n", encoding="utf-8")
        local_work = root / "backups"
        names = [
            _fname("svc", "20261226_000000"),
            _fname("svc", "20261227_000000"),
            _fname("svc", "20261228_000000"),
        ]
        for name in names[1:]:
            _write(local_work / name)
        stale_trashed = f"{REMOTE_A}/Svc/{_fname('svc', '20251230_000000')}"
        stale_live = f"{REMOTE_A}/Svc/{names[0]}"

        fake = _ConcurrentPeerRclone(stale_trashed)
        for name in names:
            fake.add(f"{REMOTE_A}/Svc/{name}")
        fake.add(stale_trashed, trashed=True)
        fake.add("remote-a:Misc/notes.pdf", trashed=True)
        fake.freeze()

        stacks = {
            "order": ["svc"],
            "stacks": {
                "svc": {
                    "placement": "single-writer",
                    "backup": True,
                    "backup_spec": {"method": "test-noop", "rclone_subdir": "Svc"},
                }
            },
        }
        cfg = {
            "backup": {
                "enabled": True,
                "interval_sec": 86400,
                "keep": KEEP,
                "dir": str(local_work),
                "rclone": {
                    "enabled": True,
                    "config": str(conf),
                    "remote": REMOTE_A,
                    "backup_dir": "remote-a:Trash/Backups",
                },
                "destinations": [REMOTE_A],
            }
        }
        sent: list[str] = []

        def spy_send_event(**kwargs) -> None:
            html, _level = notify_mod.format_event(**kwargs)
            sent.append(html)

        saved = (bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone)
        bmod.load_all_stacks = lambda: stacks
        bmod.load_jsonc = lambda path: cfg
        bmod._rclone = fake
        try:
            with mock.patch("fluid.core.compose.compose_is_up", return_value=False), mock.patch.object(
                notify_mod, "send_event", side_effect=spy_send_event
            ):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(lambda _: bmod.run_backup("all"), range(2)))
        finally:
            bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone = saved

        assert results == [0, 0], results
        assert sent == [], sent
        assert not any("[FLUID · ERR]" in msg for msg in sent)
        assert sorted(Path(p).name for p in fake.live) == sorted(names[1:]), fake.live
        assert sorted(fake.trashed) == ["remote-a:Misc/notes.pdf"], fake.trashed
        delete_calls = [c for c in fake.calls if c[0] == "deletefile"]
        assert delete_calls
        assert all("--drive-use-trash=false" in c for c in delete_calls)
        assert all(call[0] != "cleanup" for call in fake.calls)
        absence = {target: stderr for target, rc, stderr in fake.absence_errors if rc == 4}
        assert absence.get(stale_trashed) == "doesn't exist", fake.absence_errors
        assert absence.get(stale_live) == "object not found", fake.absence_errors


def test_backup_dir_publishes_and_mount_root_trash_scoped() -> None:
    """backup.dir is a capped publication destination with dedup and scoped trash purge."""
    with tempfile.TemporaryDirectory(prefix="fluid-dests-dir-") as td:
        root = Path(td).resolve()
        mount_root = root / "mnt" / "vol-a"
        local_work = mount_root / "Backups" / "Fluid"
        external = root / "external" / "backups"
        unrelated_mount = root / "mnt" / "vol-b"
        home_trash = root / "home" / "operator" / ".local" / "share" / "Trash"
        conf = root / "rclone.conf"
        conf.write_text("[remote-a]\ntype = drive\n[remote-b]\ntype = drive\n", encoding="utf-8")

        names = (("alpha", "Alpha"), ("bravo", "Bravo"), ("charlie", "Charlie"))
        subdirs = dict(names)
        stacks = {
            "order": [n for n, _ in names],
            "stacks": {
                n: {
                    "placement": "single-writer",
                    "backup": True,
                    "backup_spec": {"method": "test-noop", "rclone_subdir": sub},
                }
                for n, sub in names
            },
        }
        newest_stamp = "20261228_052626"
        older_stamp = "20261227_000000"
        expected = sorted(
            _fname(n, stamp) for n, _ in names for stamp in (older_stamp, newest_stamp)
        )

        fake = FakeRclone()
        for n, sub in names:
            fake.add(f"{REMOTE_A}/{sub}/{_fname(n, newest_stamp)}")
        for n in ("alpha", "bravo"):
            fake.add(f"{REMOTE_B}/{subdirs[n]}/{_fname(n, older_stamp)}")
        fake.add(f"{REMOTE_A}/Alpha/{_fname('alpha', '20251230_000000')}", trashed=True)
        fake.add("remote-a:Misc/notes.pdf", trashed=True, size=300)

        _write(external / "Charlie" / _fname("charlie", older_stamp))
        # backup.dir starts with only two services' archives (not in destinations).
        _write(local_work / _fname("alpha", older_stamp))
        _write(local_work / _fname("bravo", older_stamp))

        files = mount_root / ".Trash-1000" / "files"
        info = mount_root / ".Trash-1000" / "info"
        rclone_trash = mount_root / ".rclone-trash"
        stale_names = [
            f"{n}_202601{day:02d}_000000.tar.gz.gpg"
            for n, _ in names
            for day in range(12, 20)
        ]
        for idx, name in enumerate(stale_names):
            _write(files / name, 200 + idx)
            _write(info / f"{name}.trashinfo", 40)
        _write(files / "notes.pdf", 300)
        _write(info / "notes.pdf.trashinfo", 40)
        _write(rclone_trash / _fname("alpha", "20251201_000000"))
        _write(rclone_trash / "notes.txt", 100)

        _write(home_trash / "files" / _fname("alpha", "20251230_000000"))
        _write(home_trash / "info" / f"{_fname('alpha', '20251230_000000')}.trashinfo", 40)
        _write(home_trash / "files" / "notes.pdf", 300)
        other_files = unrelated_mount / ".Trash-1000" / "files"
        other_info = unrelated_mount / ".Trash-1000" / "info"
        _write(other_files / _fname("alpha", "20251230_000000"))
        _write(other_info / f"{_fname('alpha', '20251230_000000')}.trashinfo", 40)
        _write(other_files / "notes.pdf", 300)

        bcfg = {
            "enabled": True,
            "interval_sec": 86400,
            "keep": KEEP,
            "dir": str(local_work),
            "rclone": {"enabled": True, "config": str(conf), "remote": REMOTE_A},
            "destinations": [REMOTE_A, REMOTE_B, str(external), str(local_work) + "/"],
        }
        cfg = {"backup": bcfg}
        saved = (bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone)
        bmod.load_all_stacks = lambda: stacks
        bmod.load_jsonc = lambda path: cfg
        bmod._rclone = fake
        try:
            with mock.patch.object(
                bmod, "_mountinfo_mount_points", lambda *a, **k: [mount_root, unrelated_mount]
            ), mock.patch("fluid.core.compose.compose_is_up", return_value=False), mock.patch.dict(
                os.environ, {"FLUID_NO_NOTIFY": "1"}
            ):
                rc = bmod.run_backup("all")
                declared = bmod.backup_destinations(bcfg)
        finally:
            bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone = saved

        assert rc == 0
        # backup.dir + 3 declared destinations, with normalized local dedup.
        assert [d.kind for d in declared] == ["local", "remote", "remote", "local"]
        assert [d.root for d in declared] == [
            str(local_work), REMOTE_A, REMOTE_B, str(external)
        ]
        for remote in (REMOTE_A, REMOTE_B):
            live = sorted(Path(p).name for p in fake.live if p.startswith(remote))
            assert live == expected, (remote, live)
        assert sorted(_live_files(external)) == expected
        assert sorted(_live_files(local_work)) == expected
        assert (
            len(fake.live) + len(_live_files(external)) + len(_live_files(local_work))
            == 4 * len(names) * KEEP
        )
        assert f"{REMOTE_A}/Alpha/{_fname('alpha', '20251230_000000')}" not in fake.trashed
        assert "remote-a:Misc/notes.pdf" in fake.trashed
        assert all(call[0] != "cleanup" for call in fake.calls)

        # Mount-root trash of backup.dir's mount: backup prefixes gone, unrelated survives.
        assert sorted(p.name for p in files.iterdir()) == ["notes.pdf"]
        assert sorted(p.name for p in info.iterdir()) == ["notes.pdf.trashinfo"]
        assert sorted(p.name for p in rclone_trash.iterdir()) == ["notes.txt"]
        assert (home_trash / "files" / _fname("alpha", "20251230_000000")).is_file()
        assert (home_trash / "info" / f"{_fname('alpha', '20251230_000000')}.trashinfo").is_file()
        assert (home_trash / "files" / "notes.pdf").is_file()
        assert (other_files / _fname("alpha", "20251230_000000")).is_file()
        assert (other_info / f"{_fname('alpha', '20251230_000000')}.trashinfo").is_file()
        assert (other_files / "notes.pdf").is_file()


def test_one_auth_broken_destination_isolated_and_run_reports_degraded() -> None:
    """One invalid_grant remote never aborts convergence of the other 3 destinations."""
    with tempfile.TemporaryDirectory(prefix="fluid-dests-auth-") as td:
        root = Path(td)
        fake = _InvalidGrantRclone(AUTH_REMOTE)
        cfg, local_work, external = _make_destinations(root, fake)
        # Four declared destinations: backup.dir + 3 destinations, one auth-broken.
        cfg["backup"]["rclone"]["remote"] = REMOTE_B
        cfg["backup"]["destinations"] = [AUTH_REMOTE, REMOTE_B, str(external)]
        for name, subdir in SERVICES:
            fake.add(f"{REMOTE_B}/{subdir}/{_fname(name, '20261228_052626')}")
        fake.add(f"{AUTH_REMOTE}/Alpha/{_fname('alpha', '20251230_000000')}", trashed=True)
        fake.add("remote-broken:Misc/notes.pdf", trashed=True, size=300)
        general_trash = root / "home" / ".local" / "share" / "Trash"
        _write(general_trash / "files" / _fname("alpha", "20251230_000000"))
        _write(general_trash / "info" / f"{_fname('alpha', '20251230_000000')}.trashinfo", 40)
        _write(general_trash / "files" / "unrelated.txt", 100)

        sent: list[str] = []
        error_logs: list[str] = []
        real_error = bmod.fluidlog.error

        def spy_send_event(**kwargs) -> None:
            html, _level = notify_mod.format_event(**kwargs)
            sent.append(html)

        def spy_error(msg: str, *a) -> None:
            error_logs.append(msg % a if a else msg)
            real_error(msg, *a)

        saved = (bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone)
        bmod.load_all_stacks = _stacks
        bmod.load_jsonc = lambda path: cfg
        bmod._rclone = fake
        try:
            with mock.patch("fluid.core.compose.compose_is_up", return_value=False), mock.patch.object(
                notify_mod, "send_event", side_effect=spy_send_event
            ), mock.patch.object(
                bmod.fluidlog, "error", side_effect=spy_error
            ), mock.patch("sys.stderr", new=io.StringIO()) as err:
                rc = bmod.run_backup("all")
        finally:
            bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone = saved

        assert rc == 1, rc
        assert sent == [], sent
        assert not any("[FLUID · ERR]" in msg for msg in sent)
        # Failure is explicit in logs and run report, never silently ignored.
        assert any(
            AUTH_REMOTE in line and "invalid_grant" in line for line in error_logs
        ), error_logs
        assert "DEGRADED" in err.getvalue()
        assert AUTH_REMOTE in err.getvalue()
        assert "invalid_grant" in err.getvalue()
        # Bounded retries: broken destination skipped for the rest of the run.
        assert 1 <= len(fake.broken_calls) <= 4, fake.broken_calls

        expected = _expected_newest()
        expected_names = {n for names in expected.values() for n in names}
        healthy_remote = {
            p: meta for p, meta in fake.live.items() if p.startswith(REMOTE_B)
        }
        assert len(healthy_remote) == len(SERVICES) * KEEP, healthy_remote
        for name, _subdir in SERVICES:
            got = sorted(Path(p).name for p in healthy_remote if Path(p).name.startswith(f"{name}_"))
            assert got == sorted(expected[name]), (name, got)
        assert sorted(_live_files(external)) == sorted(expected_names)
        assert sorted(_live_files(local_work)) == sorted(expected_names)
        # No backup names left in healthy trash, unrelated trash untouched.
        assert "remote-broken:Misc/notes.pdf" in fake.trashed
        assert sorted(p.name for p in (external / ".Trash-1000" / "files").iterdir()) == ["notes.pdf"]
        assert sorted(p.name for p in (external / ".Trash-1000" / "info").iterdir()) == [
            "notes.pdf.trashinfo"
        ]
        assert (general_trash / "files" / _fname("alpha", "20251230_000000")).is_file()
        assert (general_trash / "files" / "unrelated.txt").is_file()
        assert all(call[0] != "cleanup" for call in fake.calls)


def test_convergence_result_and_maybe_rclone_report_degraded_destination() -> None:
    """Convergence returns explicit degraded status and maybe_rclone isolates auth errors."""
    with tempfile.TemporaryDirectory(prefix="fluid-dests-result-") as td:
        root = Path(td)
        fake = _InvalidGrantRclone(AUTH_REMOTE)
        cfg, local_work, external = _make_destinations(root, fake)
        cfg["backup"]["rclone"]["remote"] = AUTH_REMOTE
        cfg["backup"]["destinations"] = [AUTH_REMOTE, REMOTE_B, str(external)]
        for name, subdir in SERVICES:
            fake.add(f"{REMOTE_B}/{subdir}/{_fname(name, '20261228_052626')}")
        fake.add("remote-broken:Misc/notes.pdf", trashed=True, size=300)
        saved = (bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone)
        bmod.load_all_stacks = _stacks
        bmod.load_jsonc = lambda path: cfg
        bmod._rclone = fake
        try:
            with mock.patch.object(bmod.fluidlog, "error"), mock.patch("sys.stderr", new=io.StringIO()):
                archive = local_work / _fname("alpha", "20261228_060000")
                failure = bmod.maybe_rclone(archive, cfg["backup"], "Alpha")
                result = bmod.converge_backup_destinations(
                    cfg["backup"], local_work, KEEP, stacks=_stacks(), strict=True
                )
        finally:
            bmod.load_all_stacks, bmod.load_jsonc, bmod._rclone = saved

        assert isinstance(failure, bmod.DestinationFailure)
        assert failure.destination == AUTH_REMOTE
        assert "invalid_grant" in failure.reason
        assert isinstance(result, bmod.ConvergenceResult)
        assert result.ok is False
        assert [f.destination for f in result.degraded] == [AUTH_REMOTE]
        assert "invalid_grant" in result.degraded[0].reason
        assert len(fake.broken_calls) <= 3, fake.broken_calls
        expected_names = {n for names in _expected_newest().values() for n in names}
        assert sorted(_live_files(external)) == sorted(expected_names)
        assert sorted(_live_files(local_work)) == sorted(expected_names)
        assert "remote-broken:Misc/notes.pdf" in fake.trashed


def main() -> int:
    tests = [
        test_three_destinations_seven_services_converge_via_backup_all,
        test_post_archive_convergence_publishes_freshest_copy_everywhere,
        test_configured_remote_backup_dir_trash_purged,
        test_concurrent_peers_idempotent_remote_delete_no_error_notification,
        test_destination_config_defaults_and_validation,
        test_backup_dir_publishes_and_mount_root_trash_scoped,
        test_one_auth_broken_destination_isolated_and_run_reports_degraded,
        test_convergence_result_and_maybe_rclone_report_degraded_destination,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
