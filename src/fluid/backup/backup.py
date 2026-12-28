#!/usr/bin/env python3
"""Fluid backup — driven by stacks.jsonc backup/backup_spec + fluid.jsonc backup.*."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fluid.core import logging as fluidlog
from fluid.core.paths import ENV_FILE, ROOT, load_all_stacks
from fluid.replication.sqlite_archive import write_sqlite_archive
from fluid.validate.assets import assert_sqlite_timeout_sec


def load_jsonc(path: Path) -> dict:
    text = re.sub(r"(?m)^[ \t]*//.*\n", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def load_dotenv(path: Path = ENV_FILE) -> None:
    """Load KEY=VAL from assets/.env into os.environ (no override of existing)."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = val


def expand(s: str) -> str:
    return os.path.expandvars(os.path.expanduser(str(s)))


def cfg_backup(cfg: dict) -> dict:
    b = cfg.get("backup") or {}
    if not b:
        raise SystemExit("fluid.jsonc missing backup section")
    return b


def backup_stacks(stacks: dict) -> list[tuple[str, dict, dict]]:
    out: list[tuple[str, dict, dict]] = []
    order = stacks.get("order") or list((stacks.get("stacks") or {}).keys())
    for name in order:
        st = (stacks.get("stacks") or {}).get(name) or {}
        if st.get("backup") is not True:
            continue
        spec = st.get("backup_spec") or {}
        if not spec.get("method"):
            raise SystemExit(f"{name}: backup=true requires backup_spec.method")
        out.append((name, st, spec))
    return out


def backup_prefix_map(stacks: dict) -> dict[str, tuple[str, ...]]:
    """Map each backup subdir to sorted unique filename prefixes of its stacks.

    Archive filenames carry the stack name while remote subdirs may use a
    different label or casing; both are collected (dedup case-insensitively).
    """
    collected: dict[str, dict[str, str]] = {}
    for name, _st, spec in backup_stacks(stacks):
        subdir = str(spec.get("rclone_subdir") or name).strip("/")
        bucket = collected.setdefault(subdir, {})
        for p in (name, subdir):
            if p and p.lower() not in bucket:
                bucket[p.lower()] = p
    return {k: tuple(sorted(v.values(), key=str.lower)) for k, v in collected.items()}


def vol_mount(name: str) -> Path | None:
    try:
        r = subprocess.run(
            ["docker", "volume", "inspect", name, "--format", "{{.Mountpoint}}"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    if r.returncode != 0:
        return None
    p = r.stdout.strip()
    return Path(p) if p else None


def first_volume(names: list[str]) -> tuple[str, Path]:
    for n in names:
        mp = vol_mount(n)
        if mp:
            return n, mp
    raise FileNotFoundError(f"no docker volume among {names}")


MIN_BACKUP_BYTES = 64  # Smaller compressed archives are empty dumps, not backups.

MOUNTINFO_PATH = Path("/proc/self/mountinfo")
TRASH_DIR_NAMES = frozenset({".Trash", ".rclone-trash"})
TRASH_DIR_PREFIX = ".Trash-"
TRASH_INFO_SUFFIX = ".trashinfo"
STAMP_RE = re.compile(r"(?<!\d)(\d{8}_\d{6})(?!\d)")
_MOUNTINFO_ESCAPE_RE = re.compile(r"\\([0-7]{3})")
_RCLONE_DEST_RE = re.compile(r"^([A-Za-z0-9_.-]+):")


@dataclass(frozen=True)
class BackupDestination:
    """One declared backup destination: a local directory or an rclone remote root."""

    kind: str  # "local" | "remote"
    root: str  # expanded local path or "remote:path"
    conf: str = ""  # rclone config path (remote only)


@dataclass(frozen=True)
class RetentionItem:
    """One backup copy (live or trashed, local or remote) subject to retention."""

    name: str
    mtime: float
    size: int | None
    trashed: bool
    ref: Path | str  # Path for local mounts, rclone path for remote mounts

    @property
    def sort_key(self) -> tuple[float, float, str]:
        return (_name_mtime(self.name) or self.mtime, self.mtime, self.name)


def _name_mtime(name: str) -> float:
    """Fallback ordering key from a timestamp embedded in the backup filename."""
    m = STAMP_RE.search(name)
    if not m:
        return 0.0
    try:
        return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def enforce_keep(
    items: list[RetentionItem],
    keep: int,
    delete_fn,
    *,
    protected_name: str | None = None,
) -> list[RetentionItem]:
    """Single retention primitive shared by local backup mounts and remote mounts.

    Orders the union of live + trashed copies of one backup prefix by mtime with a
    deterministic name tie-break, permanently deletes suspiciously small existing
    archives and every copy beyond `keep`. `delete_fn` must delete directly (no
    trash wrapper, no global trash purge). Never deletes `protected_name`.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1")
    bad_ids = {id(it) for it in items if it.size is not None and it.size < MIN_BACKUP_BYTES}
    for it in items:
        if id(it) in bad_ids and it.name != protected_name:
            delete_fn(it)
    ordered = sorted(
        (it for it in items if id(it) not in bad_ids),
        key=lambda it: it.sort_key,
        reverse=True,
    )
    for old in ordered[keep:]:
        if old.name != protected_name:
            delete_fn(old)
    return ordered[:keep]


def configured_trash_dirs(bcfg: dict) -> list[Path]:
    """Extra local trash / --backup-dir destinations configured for the backup mount."""
    raw: list = []
    for key in ("trash_dirs", "backup_dir"):
        val = bcfg.get(key)
        if isinstance(val, (list, tuple)):
            raw.extend(val)
        elif isinstance(val, str) and val.strip():
            raw.append(val)
    return [Path(expand(str(v))) for v in raw if str(v).strip()]


def _mountinfo_mount_points(mountinfo: Path = MOUNTINFO_PATH) -> list[Path]:
    """Absolute mount points from Linux mountinfo (5th field, octal-escaped)."""
    try:
        lines = mountinfo.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    points: list[Path] = []
    for line in lines:
        fields = line.split()
        if len(fields) < 5:
            continue
        decoded = _MOUNTINFO_ESCAPE_RE.sub(
            lambda m: chr(int(m.group(1), 8)), fields[4]
        )
        p = Path(decoded)
        if p.is_absolute():
            points.append(p)
    return points


def _mount_root(path: Path) -> Path:
    """Mount root hosting `path`: deepest mountinfo match, else st_dev walk-up."""
    target = path.resolve()
    matches = [
        mp
        for mp in (p.resolve() for p in _mountinfo_mount_points())
        if mp == target or mp in target.parents
    ]
    if matches:
        return max(matches, key=lambda p: len(p.parts))

    cur = target
    while True:
        try:
            dev = cur.stat().st_dev
            break
        except OSError:
            if cur == cur.parent:
                return target
            cur = cur.parent
    root = cur
    while root.parent != root:
        try:
            if root.parent.stat().st_dev != dev:
                break
        except OSError:
            break
        root = root.parent
    return root


def _local_trash_dirs(dest: Path, trash_dirs: tuple[Path, ...] | list[Path]) -> list[Path]:
    """Colocated trash dirs of this backup mount only (never general user trash)."""
    found: set[Path] = set()
    for extra in trash_dirs:
        p = Path(expand(str(extra)))
        if p.is_dir():
            found.add(p)
            if p.name == "files" and (p.parent / "info").is_dir():
                found.add(p.parent / "info")
    if dest.is_dir():
        for p in dest.rglob("*"):
            if p.is_dir() and (p.name in TRASH_DIR_NAMES or p.name.startswith(TRASH_DIR_PREFIX)):
                found.add(p)
    # Sibling colocated trash dirs of the backup mount (direct children only).
    parent = dest.parent
    if parent.is_dir():
        try:
            for p in parent.iterdir():
                if p.is_dir() and (p.name in TRASH_DIR_NAMES or p.name.startswith(TRASH_DIR_PREFIX)):
                    found.add(p)
        except OSError:
            pass
    # Mount-root trash dirs (e.g. FreeDesktop .Trash-<uid>/files at the root of
    # the mount hosting dest), restricted to this declared destination's mount.
    root = _mount_root(dest)
    if root.is_dir():
        try:
            for p in root.iterdir():
                if not p.is_dir():
                    continue
                if p.name.startswith(TRASH_DIR_PREFIX):
                    for sub in ("files", "info"):
                        child = p / sub
                        if child.is_dir():
                            found.add(child)
                elif p.name in TRASH_DIR_NAMES:
                    found.add(p)
        except OSError:
            pass
    return sorted(found, key=str)


def _trashinfo_for(path: Path) -> Path | None:
    """FreeDesktop .trashinfo sidecar for a file inside <trash>/files/."""
    if path.parent.name == "files" and path.parent.parent.name.startswith(TRASH_DIR_PREFIX):
        return path.parent.parent / "info" / f"{path.name}{TRASH_INFO_SUFFIX}"
    return None


def _filename_prefix(name: str) -> str:
    """Text before the backup timestamp stamp, else before the first underscore."""
    m = STAMP_RE.search(name)
    if m:
        return name[: m.start()].rstrip("_")
    return name.split("_", 1)[0]


def _matches_prefix(name: str, prefixes) -> bool:
    """Case-insensitive `<prefix>_*` match; .trashinfo sidecars never match."""
    if name.endswith(TRASH_INFO_SUFFIX):
        return False
    low = name.lower()
    return any(p and low.startswith(f"{str(p).lower()}_") for p in prefixes)


def _collect_local_items(
    dest: Path,
    prefixes,
    trash_dirs: tuple[Path, ...] | list[Path],
) -> list[RetentionItem]:
    """Live + colocated-trash backup copies under `dest` and configured trash dirs."""
    items: list[RetentionItem] = []
    seen: set[Path] = set()

    def _add(path: Path, trashed: bool) -> None:
        if path in seen or not path.is_file() or path.suffix == TRASH_INFO_SUFFIX:
            return
        if not _matches_prefix(path.name, prefixes):
            return
        seen.add(path)
        st = path.stat()
        items.append(RetentionItem(path.name, st.st_mtime, st.st_size, trashed, path))

    if dest.is_dir():
        for p in dest.rglob("*"):
            rel_parts = p.relative_to(dest).parts
            in_trash = any(
                part in TRASH_DIR_NAMES or part.startswith(TRASH_DIR_PREFIX)
                for part in rel_parts
            )
            _add(p, in_trash)
    for tdir in _local_trash_dirs(dest, trash_dirs):
        for p in tdir.rglob("*"):
            _add(p, True)
    return items


def _collect_remote_items(
    rc: dict,
    conf: str,
    prefix_map: dict[str, tuple[str, ...]],
) -> list[RetentionItem]:
    """Live + trashed remote backup copies for the configured subdir/prefix map."""
    remote = rc.get("remote") or ""
    if not conf or not Path(conf).is_file() or not remote:
        fluidlog.warning("rclone enabled but config/remote incomplete — skip remote retention")
        return []
    items: list[RetentionItem] = []
    for subdir, prefixes in prefix_map.items():
        dest = f"{remote.rstrip('/')}/{subdir.strip('/')}/"
        try:
            live_names = [ln.rstrip("/") for ln in _rclone_lines(["lsf", dest, "--files-only"], conf)]
            live_meta = _rclone_metadata(dest, conf)
            for name in live_names:
                if not name or name.endswith("/") or not _matches_prefix(name, prefixes):
                    continue
                mt, size = live_meta.get(name, (0.0, None))
                if mt == 0.0:
                    mt = _name_mtime(name)
                items.append(RetentionItem(name, mt, size, False, f"{dest.rstrip('/')}/{name}"))
        except Exception as e:
            if is_destination_unavailable(e):
                raise RuntimeError(
                    f"rclone remote {remote} unavailable while enumerating {dest}: {_sanitize_cause(e)}"
                ) from e
            fluidlog.warning(
                "backup remote live enumeration failed for %s: %s", dest, _sanitize_cause(e)
            )
        for scope_root, include in _remote_trash_scopes(remote, subdir, rc):
            try:
                trashed = _rclone_lines(
                    ["lsf", scope_root, "--files-only", "--drive-trashed-only", "--include", include],
                    conf,
                )
                trash_meta = _rclone_metadata(
                    scope_root, conf, ("--drive-trashed-only", "--include", include)
                )
                for rel in trashed:
                    rel = rel.rstrip("/")
                    if not rel or rel.endswith("/"):
                        continue
                    name = rel.rsplit("/", 1)[-1]
                    if not _matches_prefix(name, prefixes):
                        continue
                    mt, size = trash_meta.get(rel, (0.0, None))
                    if mt == 0.0:
                        mt = _name_mtime(name)
                    items.append(
                        RetentionItem(name, mt, size, True, f"{scope_root}{rel.lstrip('/')}")
                    )
            except Exception as e:
                if is_destination_unavailable(e):
                    raise RuntimeError(
                        f"rclone remote {remote} unavailable while enumerating trash {include}: "
                        f"{_sanitize_cause(e)}"
                    ) from e
                fluidlog.warning(
                    "backup remote trash enumeration failed for %s: %s",
                    include,
                    _sanitize_cause(e),
                )
    return items


_RCLONE_ALREADY_ABSENT_RE = re.compile(
    r"object not found|doesn'?t exist|not found", re.IGNORECASE
)
_RCLONE_DEST_UNAVAILABLE_RE = re.compile(
    r"(?i)\b("
    r"invalid_grant|oauth2|unauthorized|forbidden|access\s+denied|"
    r"401|403|invalid\s+(?:access\s+)?token|token\s+has\s+been\s+(?:expired|revoked)|"
    r"token\s+(?:expired|revoked)|authentication\s+failed|authorization\s+failed|"
    r"couldn'?t\s+connect|connection\s+refused|connection\s+reset|"
    r"no\s+such\s+host|network\s+is\s+unreachable|dial\s+tcp|"
    r"i/o\s+timeout|timed?\s+out"
    r")\b"
)


def is_destination_unavailable(err: Exception | str) -> bool:
    """True for rclone auth/credential or unreachable-remote failures."""
    return bool(_RCLONE_DEST_UNAVAILABLE_RE.search(str(err)))


def _sanitize_cause(err: Exception | str) -> str:
    """One-line redacted cause for logs and reports (never prints tokens)."""
    return fluidlog.redact(" ".join(str(err).split()))[:400]


@dataclass(frozen=True)
class DestinationFailure:
    """One isolated per-destination failure recorded during a backup run."""

    destination: str
    operation: str
    reason: str


@dataclass(frozen=True)
class ConvergenceResult:
    """Kept items plus every isolated per-destination failure of one convergence."""

    items: list[RetentionItem]
    degraded: tuple[DestinationFailure, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.degraded


class DestinationTracker:
    """Aggregates isolated per-destination failures and skips broken destinations."""

    def __init__(self) -> None:
        self.failures: dict[str, DestinationFailure] = {}

    def record(
        self,
        destination: str,
        operation: str,
        err: Exception | str,
        *,
        is_error: bool | None = None,
    ) -> DestinationFailure:
        """Log one destination failure and mark it degraded (never re-raise)."""
        cause = _sanitize_cause(err)
        severe = is_destination_unavailable(err) if is_error is None else is_error
        log = fluidlog.error if severe else fluidlog.warning
        log("backup destination degraded dest=%s op=%s cause=%s", destination, operation, cause)
        failure = DestinationFailure(destination, operation, cause)
        self.failures.setdefault(destination, failure)
        return self.failures[destination]

    def is_broken(self, destination: str) -> bool:
        return destination in self.failures

    @property
    def degraded(self) -> tuple[DestinationFailure, ...]:
        return tuple(self.failures.values())


def _rclone_already_absent(r: subprocess.CompletedProcess[str]) -> bool:
    """True when rclone rc=4 reports the target is already permanently absent.

    Concurrent peers converging on the same declared destination can enumerate
    the same stale object: the first deletes it, the second gets rc=4 with an
    "object not found" / "doesn't exist" stderr. The desired end state (permanent
    absence) already holds, matching local `Path.unlink(missing_ok=True)`.
    """
    return r.returncode == 4 and bool(_RCLONE_ALREADY_ABSENT_RE.search(r.stderr or ""))


def _delete_retention_item(it: RetentionItem, conf: str) -> None:
    """Permanently delete one local or remote backup copy (never a global trash purge)."""
    target = it.ref
    if isinstance(target, Path):
        target.unlink(missing_ok=True)
        info = _trashinfo_for(target)
        if info is not None:
            info.unlink(missing_ok=True)
        return
    args = ["deletefile", target, "--drive-use-trash=false"]
    if it.trashed:
        args.append("--drive-trashed-only")
    r = _rclone(args, conf)
    if r.returncode == 0:
        return
    if _rclone_already_absent(r):
        fluidlog.info("backup remote delete already-absent target=%s", target)
        return
    raise RuntimeError(
        f"rclone permanent delete failed for {target} (rc={r.returncode}): {(r.stderr or '').strip()}"
    )


def backup_destinations(bcfg: dict) -> list[BackupDestination]:
    """Resolve all backup destinations: backup.dir plus backup.destinations entries.

    Deployment-specific destinations live in fluid.jsonc (`backup.destinations`) only.
    An entry containing `remote:` is an rclone destination; otherwise a local path.
    Local roots are normalized so equivalent paths deduplicate.
    """
    rc = bcfg.get("rclone") or {}
    conf = expand(rc.get("config") or "")
    raw = bcfg.get("destinations")
    entries: list[str] = []
    dir_val = str(bcfg.get("dir") or "")
    if dir_val.strip():
        entries.append(dir_val)
    if raw is None:
        if rc.get("enabled") and rc.get("remote"):
            entries.append(str(rc["remote"]))
    else:
        if not isinstance(raw, (list, tuple)) or not raw:
            raise ValueError("backup.destinations must be a non-empty list")
        entries.extend(str(v) for v in raw)
    out: list[BackupDestination] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        val = expand(entry.strip())
        if not val:
            raise ValueError("backup.destinations entries must be non-empty")
        if _RCLONE_DEST_RE.match(val):
            if not conf or not Path(conf).is_file():
                fluidlog.warning("rclone destination config/remote incomplete — skip %s", val)
                continue
            dest = BackupDestination("remote", val.rstrip("/"), conf)
        else:
            dest = BackupDestination("local", os.path.normpath(val) or "/", "")
        if (dest.kind, dest.root) not in seen:
            seen.add((dest.kind, dest.root))
            out.append(dest)
    return out


def _all_prefixes(prefix_map: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    seen: dict[str, str] = {}
    for p in [*prefix_map.keys(), *(p for vals in prefix_map.values() for p in vals)]:
        if p and p.lower() not in seen:
            seen[p.lower()] = p
    return tuple(seen.values())


def _destination_items(
    dest: BackupDestination,
    prefix_map: dict[str, tuple[str, ...]],
    local_prefixes: tuple[str, ...] | list[str],
    bcfg: dict,
) -> list[RetentionItem]:
    """Live + colocated-trash copies of matching prefixes in ONE destination only."""
    if dest.kind == "local":
        return _collect_local_items(Path(dest.root), local_prefixes, configured_trash_dirs(bcfg))
    rc = dict(bcfg.get("rclone") or {})
    rc["remote"] = dest.root
    return _collect_remote_items(rc, dest.conf, prefix_map)


def _cap_destination_items(
    items: list[RetentionItem],
    keep: int,
    delete_fn,
    *,
    protected_name: str | None = None,
) -> list[RetentionItem]:
    """Purge every matching trashed copy, then cap live copies of each prefix at `keep`."""
    for it in items:
        if it.trashed:
            delete_fn(it)
    groups: dict[str, list[RetentionItem]] = {}
    for it in items:
        if not it.trashed:
            groups.setdefault(_filename_prefix(it.name).lower(), []).append(it)
    kept: list[RetentionItem] = []
    for group in groups.values():
        kept.extend(enforce_keep(group, keep, delete_fn, protected_name=protected_name))
    return sorted(kept, key=lambda it: it.sort_key, reverse=True)


def enforce_destination_keep(
    bcfg: dict,
    dest: Path,
    keep: int,
    *,
    protected_name: str | None = None,
    stacks: dict | None = None,
    prefix_map: dict[str, tuple[str, ...]] | None = None,
    prefixes=None,
    scope: str = "all",
    strict: bool = True,
    destinations: list[BackupDestination] | None = None,
    tracker: DestinationTracker | None = None,
) -> list[RetentionItem]:
    """Cap each backup prefix IN EACH destination independently (never a global union).

    Enumeration and delete failures are isolated per destination and recorded in
    `tracker` (visible via log + degraded run status) so healthy destinations always
    complete their cap and scoped trash purge. `strict` keeps failing closed on the
    affected destination's deletes; it never aborts other declared destinations.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1")
    if scope not in ("all", "local", "remote"):
        raise ValueError(f"invalid retention scope: {scope!r}")
    if prefix_map is None:
        prefix_map = backup_prefix_map(stacks if stacks is not None else load_all_stacks())
    local_prefixes = (
        prefixes if prefixes is not None else _all_prefixes(prefix_map)
    )
    if destinations is None:
        destinations = backup_destinations(bcfg)
        local_dest = BackupDestination("local", os.path.normpath(expand(str(dest))), "")
        if local_dest not in destinations:
            destinations = [local_dest, *destinations]
    tracker = tracker if tracker is not None else DestinationTracker()

    def _delete(it: RetentionItem, conf: str) -> None:
        try:
            _delete_retention_item(it, conf if isinstance(it.ref, str) else "")
        except Exception as e:
            if strict:
                raise
            fluidlog.warning("backup retention delete failed for %s: %s", it.ref, _sanitize_cause(e))

    kept: list[RetentionItem] = []
    for d in destinations:
        if scope == "local" and d.kind != "local":
            continue
        if scope == "remote" and d.kind != "remote":
            continue
        if tracker.is_broken(d.root):
            continue
        try:
            items = _destination_items(d, prefix_map, local_prefixes, bcfg)
            kept.extend(
                _cap_destination_items(
                    items,
                    keep,
                    lambda it, c=d.conf: _delete(it, c),
                    protected_name=protected_name,
                )
            )
        except Exception as e:
            tracker.record(d.root, "retention", e)
            continue
    return sorted(kept, key=lambda it: it.sort_key, reverse=True)


# Backwards-compatible alias: retention is per-destination, not a global union budget.
enforce_global_keep = enforce_destination_keep


def rotate_keep(
    dest: Path,
    prefix: str,
    keep: int,
    *,
    trash_dirs: tuple[Path, ...] | list[Path] = (),
) -> list[RetentionItem]:
    """Cap live + colocated-trash copies of `<prefix>_*` on one backup mount at `keep`.

    Scanning stays strictly inside `dest` and explicitly configured trash dirs, and
    only matches this backup prefix — unrelated files in trash are never touched.
    """
    return enforce_destination_keep(
        {"dir": str(dest), "trash_dirs": [str(p) for p in trash_dirs]},
        dest,
        keep,
        prefixes=[prefix],
        stacks={},
        scope="local",
        destinations=[BackupDestination("local", os.path.normpath(str(dest)), "")],
    )


def _publish_archive(
    src: RetentionItem,
    src_dest: BackupDestination,
    dst: BackupDestination,
    subdir: str,
    conf: str,
    target_dir: Path | None = None,
) -> RetentionItem:
    """Publish one archive to a destination that lacks it (atomic for local files)."""
    if dst.kind == "local":
        root = Path(dst.root)
        rel = target_dir
        if rel is None:
            if src_dest.kind == "local" and isinstance(src.ref, Path):
                rel = src.ref.relative_to(Path(src_dest.root)).parent
            else:
                rel = Path(subdir.strip("/"))
        target = root / rel / src.name
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.parent / f".{target.name}.part"
        try:
            if isinstance(src.ref, Path):
                shutil.copyfile(src.ref, part)
            else:
                r = _rclone(["copyto", str(src.ref), str(part)], conf)
                if r.returncode != 0:
                    raise RuntimeError(
                        f"rclone download failed for {src.ref}: {(r.stderr or '').strip()}"
                    )
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
        st = target.stat()
        return RetentionItem(target.name, st.st_mtime, st.st_size, False, target)
    target = f"{dst.root.rstrip('/')}/{subdir.strip('/')}/{src.name}"
    r = _rclone(["copyto", str(src.ref), target], conf)
    if r.returncode != 0:
        raise RuntimeError(
            f"rclone publish failed for {src.name} → {target}: {(r.stderr or '').strip()}"
        )
    return RetentionItem(src.name, src.mtime, src.size, False, target)


def converge_backup_destinations(
    bcfg: dict,
    dest: Path,
    keep: int,
    *,
    protected_name: str | None = None,
    stacks: dict | None = None,
    prefix_map: dict[str, tuple[str, ...]] | None = None,
    strict: bool = False,
    tracker: DestinationTracker | None = None,
) -> ConvergenceResult:
    """Publish the `keep` newest valid archives to every destination, then cap each.

    Two passes, both per-destination: (1) select the `keep` most recent live valid
    archives (>= MIN_BACKUP_BYTES) from the union of all sources and publish any
    missing copies to every declared destination (never overwriting a newer archive);
    (2) enforce the per-destination cap so each destination holds at most `keep`
    live copies and zero matching trashed copies. No global-union budget.

    Every declared destination is isolated inside bounded try/except: an auth,
    credential or unreachable-remote failure for ONE destination is logged via
    `tracker`, recorded as degraded and skipped for the rest of the run, while all
    other destinations still converge. Integrity gates on the archive and idempotent
    rc=4 "object not found" deletes stay fail-closed.
    """
    if prefix_map is None:
        prefix_map = backup_prefix_map(stacks if stacks is not None else load_all_stacks())
    local_prefixes = _all_prefixes(prefix_map)
    declared = backup_destinations(bcfg)
    local_dest = BackupDestination("local", os.path.normpath(expand(str(dest))), "")
    sources = list(declared)
    if local_dest not in sources:
        sources.append(local_dest)
    tracker = tracker if tracker is not None else DestinationTracker()
    if not sources:
        return ConvergenceResult([], tracker.degraded)

    live_by_dest: dict[BackupDestination, list[RetentionItem]] = {}
    for d in sources:
        if tracker.is_broken(d.root):
            continue
        try:
            items = _destination_items(d, prefix_map, local_prefixes, bcfg)
        except Exception as e:
            tracker.record(d.root, "enumerate", e)
            continue
        live_by_dest[d] = [
            it
            for it in items
            if not it.trashed and (it.size is None or it.size >= MIN_BACKUP_BYTES)
        ]
    for subdir, prefixes in prefix_map.items():
        prefix_keys = {str(p).lower() for p in prefixes} | {subdir.lower()}
        by_dest = {
            d: [it for it in items if _filename_prefix(it.name).lower() in prefix_keys]
            for d, items in live_by_dest.items()
        }
        candidates: dict[str, tuple[RetentionItem, BackupDestination]] = {}
        for d, items in by_dest.items():
            for it in items:
                prev = candidates.get(it.name)
                if prev is None or (d.kind == "local" and prev[1].kind != "local"):
                    candidates[it.name] = (it, d)
        newest = sorted(
            candidates.values(), key=lambda pair: pair[0].sort_key, reverse=True
        )[:keep]
        target_dirs: dict[BackupDestination, Path] = {}
        for d in declared:
            if tracker.is_broken(d.root):
                continue
            existing = by_dest.get(d, [])
            if d.kind == "local" and existing:
                ref = existing[0].ref
                if isinstance(ref, Path) and ref.parent != Path(d.root):
                    target_dirs[d] = ref.parent.relative_to(Path(d.root))
        for it, src_dest in newest:
            for d in declared:
                if tracker.is_broken(d.root):
                    continue
                if any(x.name == it.name for x in by_dest.get(d, [])):
                    continue
                conf = d.conf or src_dest.conf
                try:
                    copied = _publish_archive(it, src_dest, d, subdir, conf, target_dirs.get(d))
                except Exception as e:
                    tracker.record(d.root, "publish", e)
                    continue
                by_dest.setdefault(d, []).append(copied)
                live_by_dest.setdefault(d, []).append(copied)
    kept = enforce_destination_keep(
        bcfg,
        dest,
        keep,
        protected_name=protected_name,
        prefix_map=prefix_map,
        strict=strict,
        tracker=tracker,
    )
    return ConvergenceResult(kept, tracker.degraded)


def maybe_encrypt(archive: Path, bcfg: dict) -> Path:
    gpg = bcfg.get("gpg") or {}
    if not gpg.get("enabled"):
        return archive
    fluidlog.step("backup encrypt archive=%s (passphrase never logged)", archive.name)
    passphrase = (os.environ.get("FLUID_VAULT_PASSPHRASE") or "").strip()
    if not passphrase:
        fluidlog.error("backup.gpg.enabled but FLUID_VAULT_PASSPHRASE empty")
        raise SystemExit(
            "backup.gpg.enabled=true but FLUID_VAULT_PASSPHRASE is empty — "
            f"set it in {ENV_FILE} (or run: fluid deploy to be prompted)"
        )
    gpg_bin = bcfg.get("gpg_bin") or "gpg"
    out = Path(str(archive) + ".gpg")
    result = subprocess.run(
        [
            gpg_bin,
            "--batch",
            "--yes",
            "--pinentry-mode",
            "loopback",
            "--passphrase-fd",
            "0",
            "-c",
            "-o",
            str(out),
            str(archive),
        ],
        input=(passphrase + "\n").encode(),
        check=False,
    )
    if result.returncode:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"Backup encryption failed (GPG exit {result.returncode})")
    archive.unlink(missing_ok=True)
    fluidlog.info("backup encrypt ok → %s", out.name)
    return out


def _rclone(args: list[str], conf: str, *, capture: bool = True) -> subprocess.CompletedProcess[str]:
    """Run rclone with the configured config file (never a global trash purge)."""
    return subprocess.run(
        ["rclone", "--config", conf, *args],
        check=False,
        capture_output=capture,
        text=True,
    )


def _rclone_lines(args: list[str], conf: str) -> list[str]:
    r = _rclone(args, conf)
    if r.returncode != 0:
        raise RuntimeError(
            f"rclone {args[0]} failed (rc={r.returncode}): {(r.stderr or '').strip()}"
        )
    return [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]


def _parse_rclone_time(value: str) -> float:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _rclone_metadata(target: str, conf: str, extra: tuple[str, ...] = ()) -> dict[str, tuple[float, int]]:
    """Optional mtime/size via `rclone lsjson`; returns {} when unsupported."""
    r = _rclone(["lsjson", target, *extra], conf)
    if r.returncode != 0:
        return {}
    try:
        data = json.loads(r.stdout or "[]")
    except (ValueError, TypeError):
        return {}
    out: dict[str, tuple[float, int]] = {}
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("Path"), str):
            continue
        size = entry.get("Size")
        out[entry["Path"]] = (
            _parse_rclone_time(str(entry.get("ModTime") or "")),
            int(size) if isinstance(size, (int, float)) else 0,
        )
    return out


def _remote_trash_scopes(remote: str, subdir: str, rc: dict) -> list[tuple[str, str]]:
    """Scoped (rclone_root, include) pairs for trashed copies of this backup prefix."""
    scopes: list[tuple[str, str]] = []
    if ":" in remote:
        rname, _, rpath = remote.partition(":")
        prefix = "/".join(
            p.strip("/") for p in (rpath.strip("/"), subdir.strip("/")) if p.strip("/")
        )
        if prefix:
            scopes.append((f"{rname}:", f"{prefix}/**"))
    backup_dir = rc.get("backup_dir")
    if backup_dir and ":" in str(backup_dir):
        bname, _, bpath = str(backup_dir).rstrip("/").partition(":")
        inc = "/".join(
            p.strip("/") for p in (bpath.strip("/"), subdir.strip("/")) if p.strip("/")
        )
        if inc:
            scopes.append((f"{bname}:", f"{inc}/**"))
    return scopes


def _purge_remote_trash(
    conf: str,
    scope_root: str,
    include: str,
    *,
    destination: str = "",
    tracker: DestinationTracker | None = None,
) -> None:
    """Pre-upload permanent purge of trashed copies under this backup prefix only.

    Non-fatal by design (frees quota without aborting the backup); never calls
    `rclone cleanup <remote>:` which would empty the whole Drive trash. Auth or
    unreachable-remote failures also mark the destination degraded in `tracker`.
    """
    r = _rclone(
        ["delete", scope_root, "--drive-trashed-only", "--drive-use-trash=false", "--include", include],
        conf,
    )
    if r.returncode == 0:
        return
    if _rclone_already_absent(r):
        fluidlog.info(
            "backup remote delete already-absent target=%s scope=%s", scope_root, include
        )
        return
    msg = f"pre-upload remote trash purge failed (rc={r.returncode}, scope={include}): {(r.stderr or '').strip()}"
    print(f"warn: {msg}", file=sys.stderr)
    fluidlog.warning("backup %s", _sanitize_cause(msg))
    if tracker is not None and is_destination_unavailable(r.stderr or ""):
        tracker.record(destination or scope_root, "trash-purge", r.stderr or msg, is_error=False)


def maybe_rclone(
    archive: Path,
    bcfg: dict,
    subdir: str,
    *,
    tracker: DestinationTracker | None = None,
) -> DestinationFailure | None:
    """Upload to the configured rclone remote; isolate auth/unreachable failures.

    Returns a `DestinationFailure` when this remote is degraded (never prints
    tokens), so the caller still converges all other declared destinations.
    Configuration / retention integrity errors stay fail-closed.
    """
    rc = bcfg.get("rclone") or {}
    if not rc.get("enabled"):
        return None
    conf = expand(rc.get("config") or "")
    remote = rc.get("remote") or ""
    if not conf or not Path(conf).is_file() or not remote:
        print("warn: rclone enabled but config/remote incomplete — skip upload")
        fluidlog.warning("rclone enabled but config/remote incomplete — skip")
        return None
    if "keep" not in bcfg:
        raise RuntimeError("backup.keep required for remote retention")
    keep = int(bcfg["keep"])
    if keep < 1:
        raise ValueError("backup.keep must be >= 1")
    dest_root = remote.rstrip("/")
    dest = f"{dest_root}/{subdir.strip('/')}/"
    scopes = _remote_trash_scopes(remote, subdir, rc)
    try:
        for scope_root, include in scopes:
            _purge_remote_trash(
                conf, scope_root, include, destination=dest_root, tracker=tracker
            )
        if tracker is not None and tracker.is_broken(dest_root):
            return tracker.failures[dest_root]
        fluidlog.step("backup rclone upload archive=%s dest=%s", archive.name, dest)
        res = _rclone(["copy", str(archive), dest, "--stats-one-line"], conf, capture=True)
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            if err:
                print(f"warn: {_sanitize_cause(err)}", file=sys.stderr)
            raise RuntimeError(
                f"rclone upload failed for {archive.name} → {dest} (rc={res.returncode}): {err}"
            )
        # Post-upload retention: cap this remote destination on its own (no global union).
        tail = subdir.rstrip("/").rsplit("/", 1)[-1]
        enforce_destination_keep(
            bcfg,
            Path(expand(str(bcfg.get("dir") or "."))),
            keep,
            protected_name=archive.name,
            prefix_map={
                subdir.strip("/"): tuple(dict.fromkeys([_filename_prefix(archive.name), tail]))
            },
            stacks={},
            scope="remote",
            strict=True,
            destinations=[BackupDestination("remote", dest_root, conf)],
            tracker=tracker,
        )
    except Exception as e:
        if is_destination_unavailable(e):
            local_tracker = tracker if tracker is not None else DestinationTracker()
            return local_tracker.record(dest_root, "upload", e)
        raise
    if tracker is not None and tracker.is_broken(dest_root):
        return tracker.failures[dest_root]
    return None


def tar_dir(src: Path, archive: Path) -> None:
    with tarfile.open(archive, "w:gz") as tf:
        tf.add(src, arcname=".")


def tar_docker_volume(vol: str, archive: Path) -> None:
    with archive.open("wb") as out:
        r = subprocess.run(
            ["docker", "run", "--rm", "--name", f"fluid-tar-backup-{archive.stem}-{os.getpid()}", "--label", "fluid.helper=true", "-v", f"{vol}:/src:ro", "alpine:latest", "tar", "-C", "/src", "-czf", "-", "."],
            stdout=out,
            stderr=subprocess.PIPE,
            check=False,
        )
        if r.returncode != 0:
            raise RuntimeError(f"docker volume tar failed for {vol}: {r.stderr.decode(errors='replace').strip()}")


def backup_sqlite_volume(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    vol, mp = first_volume(list(spec.get("volume_names") or []))
    archive = dest / f"{name}_{stamp}.tar.gz"
    if source := spec.get("sqlite_live_path"):
        if not (spec.get("encrypt") and (bcfg.get("gpg") or {}).get("enabled")):
            raise RuntimeError("Live SQLite backup requires Fluid backup encryption")
        # Stage privately and only publish an encrypted, completed archive.
        with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=dest) as work:
            staged = Path(work) / archive.name
            write_sqlite_archive(
                st["health"]["container"],
                source,
                staged,
                ["gzip", "-c"],
                volume=vol,
                sqlite_timeout_sec=assert_sqlite_timeout_sec(
                    load_jsonc(ROOT / "assets" / "fluid.jsonc")
                ),
            )
            encrypted = maybe_encrypt(staged, bcfg)
            target = dest / encrypted.name
            encrypted.replace(target)
        return target
    if not os.access(mp, os.R_OK | os.X_OK):
        tar_docker_volume(vol, archive)
    else:
        tmp = Path(tempfile.mkdtemp(prefix=f"fluid-bak-{name}-"))
        try:
            sqlite_db = spec.get("sqlite_db") or "db.sqlite3"
            db = mp / sqlite_db
            sqlite3_bin = bcfg.get("sqlite3_bin") or "sqlite3"
            if shutil.which(sqlite3_bin) and db.is_file():
                subprocess.run(
                    [sqlite3_bin, str(db), f".backup '{tmp / sqlite_db}'"],
                    check=True,
                )
            else:
                for item in mp.iterdir():
                    target = tmp / item.name
                    if item.is_dir():
                        shutil.copytree(item, target, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, target)
            for rel in spec.get("extra_files") or []:
                src = mp / rel
                if src.is_file():
                    shutil.copy2(src, tmp / Path(rel).name)
            for rel in spec.get("extra_dirs") or []:
                src = mp / rel
                if src.is_dir():
                    shutil.copytree(src, tmp / Path(rel).name, dirs_exist_ok=True)
            tar_dir(tmp, archive)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    return archive


def _pg_user_from_stack(st: dict, spec: dict) -> str:
    if spec.get("pg_user"):
        return str(spec["pg_user"]).strip()
    compose_dir = str(st.get("compose_dir") or "")
    if compose_dir:
        cdir = Path(expand(compose_dir.replace("$FLUID_ROOT", str(ROOT))))
        env_file = cdir / ".env"
        if env_file.is_file():
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line.startswith("POSTGRES_USER="):
                    val = line.split("=", 1)[1].strip().strip("'").strip('"')
                    if val:
                        return val
    return (os.environ.get("POSTGRES_USER") or "postgres").strip()


def backup_pg_dump(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    container = spec.get("container") or name
    user = _pg_user_from_stack(st, spec)
    archive = dest / f"{name}_{stamp}.sql.gz"
    with archive.open("wb") as out:
        dump = subprocess.Popen(
            ["docker", "exec", container, "pg_dumpall", "-U", user],
            stdout=subprocess.PIPE,
        )
        assert dump.stdout is not None
        gz = subprocess.Popen(["gzip", "-c"], stdin=dump.stdout, stdout=out)
        dump.stdout.close()
        if gz.wait() != 0 or dump.wait() != 0:
            archive.unlink(missing_ok=True)
            raise RuntimeError(f"{name}: pg_dumpall failed (user={user})")
    if not archive.is_file() or archive.stat().st_size < 100:
        archive.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: pg_dumpall produced empty archive")
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    return archive


def backup_docker_volume(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    vol, mp = first_volume(list(spec.get("volume_names") or []))
    archive = dest / f"{name}_{stamp}.tar.gz"
    if not os.access(mp, os.R_OK | os.X_OK):
        tar_docker_volume(vol, archive)
    else:
        tar_dir(mp, archive)
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    return archive


def backup_paths(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    base_mode = spec.get("base") or "absolute"
    if base_mode == "compose_dir":
        base = Path(expand(st.get("compose_dir") or ""))
    else:
        base = Path(expand(spec.get("base_path") or "."))
    paths = list(spec.get("paths") or [])
    if not paths:
        raise ValueError(f"{name}: backup_spec.paths required")
    tmp = Path(tempfile.mkdtemp(prefix=f"fluid-bak-{name}-"))
    try:
        for rel in paths:
            src = base / rel
            if not src.exists():
                continue
            dst = tmp / Path(rel).name
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
        archive = dest / f"{name}_{stamp}.tar.gz"
        tar_dir(tmp, archive)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    return archive


METHODS = {
    "sqlite-volume": backup_sqlite_volume,
    "pg-dump": backup_pg_dump,
    "docker-volume": backup_docker_volume,
    "paths": backup_paths,
}


def run_backup(target: str) -> int:
    load_dotenv()
    fluidlog.step("backup run target=%s", target)
    fluidlog.debug("config: loaded stacks.jsonc + fluid.jsonc (secrets from .env, not logged)")
    stacks = load_all_stacks()
    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    bcfg = cfg_backup(cfg)
    if "enabled" not in bcfg:
        raise SystemExit("FAIL: fluid.jsonc backup.enabled required")
    if not bcfg.get("enabled") and target != "force":
        print("backup.enabled=false in fluid.jsonc — skip (use: fluid backup force)")
        fluidlog.notice("backup skipped: enabled=false (use force)")
        return 0
    if not bcfg.get("dir"):
        raise SystemExit("FAIL: fluid.jsonc backup.dir required (no invented default)")
    if "keep" not in bcfg:
        raise SystemExit("FAIL: fluid.jsonc backup.keep required (no invented default)")
    if "interval_sec" not in bcfg:
        raise SystemExit("FAIL: fluid.jsonc backup.interval_sec required")
    dest = Path(expand(str(bcfg["dir"])))
    dest.mkdir(parents=True, exist_ok=True)
    keep = int(bcfg["keep"])
    if keep < 1:
        raise SystemExit("FAIL: fluid.jsonc backup.keep must be >= 1")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    selected = backup_stacks(stacks)
    if target not in ("all", "force", ""):
        selected = [(n, st, sp) for n, st, sp in selected if n == target]
        if not selected:
            print(f"no backupable stack matching {target!r} (backup=true?)", file=sys.stderr)
            fluidlog.error("no backupable stack matching %r", target)
            return 2
    tracker = DestinationTracker()
    # Pre-pass: on full runs, converge & cap every declared destination even on
    # non-holder hosts (targeted runs rotate only after a valid new archive).
    if target in ("all", "force", ""):
        fluidlog.step("backup destinations convergence pre-pass dest=%s keep=%s", dest, keep)
        converge_backup_destinations(
            bcfg, dest, keep, stacks=stacks, strict=False, tracker=tracker
        )
    rc = 0
    failed_stacks: list[str] = []
    for name, st, spec in selected:
        placement = str(st.get("placement") or "single-writer")
        if target in ("all", "") and placement == "single-writer":
            from fluid.core.compose import compose_is_up

            if not compose_is_up(name):
                print(f"SKIP {name}: single-writer not running locally")
                fluidlog.info("backup skip stack=%s reason=not_local", name)
                continue
        method = spec.get("method")
        fn = METHODS.get(method)
        if not fn:
            print(f"{name}: unknown method {method!r}", file=sys.stderr)
            fluidlog.error("%s: unknown backup method %r", name, method)
            failed_stacks.append(f"{name}(unknown method)")
            rc = 1
            continue
        fluidlog.step("backup stack=%s method=%s", name, method)
        try:
            archive = fn(name, st, spec, dest, stamp, bcfg)
            size = archive.stat().st_size
            if size < MIN_BACKUP_BYTES:
                archive.unlink(missing_ok=True)
                raise RuntimeError(
                    f"empty/suspiciously small archive ({size} bytes < {MIN_BACKUP_BYTES})"
                )
            # Integrity gate passed: upload, then converge + cap every destination.
            maybe_rclone(archive, bcfg, spec.get("rclone_subdir") or name, tracker=tracker)
            converge_backup_destinations(
                bcfg,
                dest,
                keep,
                protected_name=archive.name,
                stacks=stacks,
                strict=True,
                tracker=tracker,
            )
            print(f"OK {name} -> {archive}")
            fluidlog.info("backup ok stack=%s archive=%s", name, archive.name)
        except Exception as e:
            print(f"FAIL {name}: {e}", file=sys.stderr)
            fluidlog.fail(f"backup stack={name}: {e}", rc=1)
            failed_stacks.append(f"{name}({e})")
            rc = 1
    if failed_stacks:
        try:
            from fluid.core import notify as fluid_notify
            from fluid.core.compose import current_infra

            fluid_notify.send_event(
                title=f"Fluid backup failed ({len(failed_stacks)})",
                body="; ".join(failed_stacks),
                severity="error",
                infra=current_infra(),
                op="backup",
            )
        except Exception:
            pass
    # Degraded destinations are visible in the run result (log + stderr + non-zero
    # rc) without emitting a stack-level [FLUID · ERR] notification: other declared
    # destinations converged normally.
    for failure in tracker.degraded:
        print(
            f"DEGRADED destination={failure.destination} op={failure.operation} "
            f"cause={failure.reason}",
            file=sys.stderr,
        )
    if tracker.degraded:
        fluidlog.error("backup run degraded destinations=%d", len(tracker.degraded))
        rc = 1
    fluidlog.notice(
        "backup run done target=%s rc=%s degraded=%d", target, rc, len(tracker.degraded)
    )
    return rc


def install_schedule() -> int:
    """Redirect to setup.py — sole installer for all timers including backup."""
    print(
        "NOTE: backup schedule → setup.py (sole installer for timers + Syncthing)",
        file=sys.stderr,
    )
    r = subprocess.run(
        [sys.executable, "-m", "fluid.ops.setup", "install"],
        check=False,
    )
    return r.returncode


def main() -> int:
    ap = argparse.ArgumentParser(prog="backup.py")
    ap.add_argument(
        "action",
        nargs="?",
        default="all",
        help="all | <stack> | schedule | force",
    )
    args = ap.parse_args()
    fluidlog.session_start("backup.py", [args.action])
    try:
        if args.action == "schedule":
            fluidlog.step("backup install schedule")
            rc = install_schedule()
        else:
            rc = run_backup(args.action)
    except Exception as exc:  # noqa: BLE001
        fluidlog.fail(f"unhandled: {exc}", rc=1)
        fluidlog.session_end(1)
        raise
    fluidlog.session_end(rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
