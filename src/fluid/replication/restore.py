#!/usr/bin/env python3
"""Atomic offline snapshot restore for single-writer orphan adoption & failback.

Handles real-world constraints:
  - Uploaded snapshots may be owned by root:root (mode 0600) -> read and extract
    via a *locally cached* helper container (100% offline, no docker pull, no DNS,
    no apk/internet), discovered with `docker images` and run with `--network=none`.
  - Interrupted uploads may leave empty/incomplete directories without
    `manifest.json` -> scans newest-first and picks the first valid committed snapshot.
  - Idempotent via `<run_dir>/applied/<stack>.id` so restarts never re-overwrite
    live data with an older snapshot.
  - Stale /dst contents (including dotfiles/WAL/lock files) are cleared before
    extraction, and root-owned volume root ownership is preserved after extraction.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fluid.core import logging as fluidlog
from fluid.core.paths import expand_path, load_fluid_config

_DEFAULT_HELPER_IMAGE = "alpine:latest"
_HELPER_IMAGE_ENV = "FLUID_TAR_HELPER_IMAGE"
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ARCHIVE_SUFFIXES = (".tar.zst", ".tar.gz")
_PREFERRED_IMAGE_PARTS = ("fluid-api", "alpine", "busybox", "debian", "ubuntu")
_DOCKER_TIMEOUT = 120
_IMAGE_TIMEOUT = 20
_ERR_MAX = 400


def _helper_image() -> str:
    return os.environ.get(_HELPER_IMAGE_ENV) or _DEFAULT_HELPER_IMAGE


def _safe_name(value: str) -> bool:
    """Reject path traversal and shell-hostile identifiers."""
    return bool(value) and bool(_SAFE_NAME_RE.match(value))


def _safe_err(raw: bytes | str | None) -> str:
    """Redact secrets and flatten stderr excerpts before logging or returning."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else (raw or "")
    return fluidlog.redact(text).strip().replace("\r", " ").replace("\n", " | ")[:_ERR_MAX]


def _run(cmd: list[str], *, timeout: float = _DOCKER_TIMEOUT) -> subprocess.CompletedProcess | None:
    """Run a local command; return None on OSError/timeout (never raises)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        fluidlog.debug("restore command failed argv=%s err=%s", shlex.join(cmd[:4]), _safe_err(str(exc)))
        return None


def _parse_image_lines(raw: str) -> list[str]:
    """Extract usable image references, skipping dangling/<none> entries."""
    out: list[str] = []
    for line in (raw or "").splitlines():
        ref = line.strip()
        if not ref or "<none>" in ref or any(c.isspace() for c in ref):
            continue
        if not re.fullmatch(r"[A-Za-z0-9._/@:+-]+", ref) or ref.startswith("-"):
            continue
        if ref not in out:
            out.append(ref)
    return out


def _prefer_images(images: list[str]) -> list[str]:
    """Prefer small POSIX shells first, then any other locally cached image."""
    def rank(ref: str) -> int:
        repo = ref.split("/", 1)[-1].split(":", 1)[0].lower()
        return 0 if any(part in repo for part in _PREFERRED_IMAGE_PARTS) else 1

    return sorted(images, key=rank)


def _cached_images(fmt: str = "{{.Repository}}:{{.Tag}}") -> list[str]:
    """Discover locally cached Docker images; never pull or contact a registry."""
    r = _run(["docker", "images", "--format", fmt], timeout=_IMAGE_TIMEOUT)
    names = _parse_image_lines(r.stdout) if r is not None and r.returncode == 0 else []
    if not names and fmt != "{{.ID}}":
        r2 = _run(["docker", "images", "--format", "{{.ID}}"], timeout=_IMAGE_TIMEOUT)
        names = _parse_image_lines(r2.stdout) if r2 is not None and r2.returncode == 0 else []
    images = _prefer_images(names)
    override = os.environ.get(_HELPER_IMAGE_ENV)
    if override and _safe_name(override.replace("/", "").replace(":", "").replace("@", "")):
        return [override] + [i for i in images if i != override]
    return images


def _run_docker_helper(
    docker_args: list[str],
    image: str,
    cmd_args: list[str],
    *,
    timeout: float = _DOCKER_TIMEOUT,
) -> subprocess.CompletedProcess | None:
    """Run a one-shot offline helper container with --entrypoint '' and guaranteed cleanup on timeout."""
    cname = f"fluid-helper-{uuid.uuid4().hex[:12]}"
    argv = [
        "docker", "run", "--rm", "--name", cname, "--network=none",
        "--entrypoint", "", "--label", "fluid.helper=true",
        *docker_args, image, *cmd_args,
    ]
    try:
        return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        fluidlog.debug("restore helper failed name=%s image=%s err=%s", cname, image, _safe_err(str(exc)))
        # Force-remove any timed-out container so it NEVER leaks as a zombie in dockerd
        try:
            subprocess.run(["docker", "rm", "-f", cname], capture_output=True, text=True, check=False, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
        return None


def _image_has_cmd(image: str, cmd: str) -> bool:
    """Check a cached image for a CLI tool, fully offline."""
    tool = shlex.quote(cmd)
    r = _run_docker_helper([], image, ["sh", "-c", f"command -v {tool}"], timeout=_IMAGE_TIMEOUT)
    return r is not None and r.returncode == 0


def _manifest_via_container(stack_dir: Path, rel_manifest: str) -> dict[str, Any] | None:
    """Verify an unreadable manifest with a read-only offline helper container.

    ``stack_dir`` is mounted at ``/snap``, so ``rel_manifest`` is relative to it
    (``<peer>/<snapshot_id>/manifest.json``). The path is validated and quoted.
    """
    images = _cached_images()
    if not images:
        return None
    target = shlex.quote("/snap/" + rel_manifest)
    mount = f"{stack_dir.resolve()}:/snap:ro"
    # Bound work: the first few preferred POSIX images suffice; a Docker
    # timeout/OSError means the daemon is unavailable, so stop immediately.
    for image in images[:3]:
        r = _run_docker_helper(
            ["--read-only", "-v", mount],
            image,
            ["sh", "-c", f"[ -f {target} ] && cat {target}"],
            timeout=_IMAGE_TIMEOUT,
        )
        if r is None:
            break
        if r.returncode != 0:
            continue
        try:
            data = json.loads(r.stdout.strip())
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _snapshot_root(cfg: dict[str, Any] | None = None) -> Path | None:
    c = cfg if cfg is not None else load_fluid_config()
    raw = (
        os.environ.get("FLUID_SNAPSHOT_ROOT")
        or os.environ.get("FLUID_SNAPSHOTS_DIR")
        or (c.get("snapshot") or {}).get("root")
    )
    return expand_path(str(raw)) if raw else None


def _writable_run_dir(run_dir: Path) -> Path:
    """Resolve a writable runtime dir, falling back to a private per-uid directory."""
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        if os.access(run_dir, os.W_OK | os.X_OK):
            return run_dir
    except OSError:
        pass
    runtime = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    digest = hashlib.sha256(f"{os.getuid()}|{run_dir}".encode()).hexdigest()[:16]
    fallback = Path(runtime) / f"fluid-restore-{os.getuid()}-{digest}"
    fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
    return fallback


def _applied_marker_path(snap_root: Path, stack: str) -> Path:
    run_raw = os.environ.get("FLUID_RUN_DIR")
    run_dir = Path(run_raw) if run_raw else (snap_root.parent / "run")
    return _writable_run_dir(run_dir) / "applied" / f"{stack}.id"


def _read_applied_marker(marker: Path) -> str | None:
    try:
        value = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def _write_applied_marker(marker: Path, snapshot_id: str) -> None:
    """Atomically persist the applied snapshot id (mode 600)."""
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(snapshot_id + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, marker)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _read_manifest(snap_dir: Path) -> dict[str, Any] | None:
    """Read manifest.json directly if readable, else via a cached offline helper."""
    manifest_path = snap_dir / "manifest.json"
    rel = f"{snap_dir.parent.name}/{snap_dir.name}/manifest.json"
    if os.access(manifest_path, os.R_OK):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None
    # A host-readable snapshot dir with no manifest.json is simply empty/incomplete
    # (interrupted upload) — no root-owned 0600 file to verify via a container.
    if os.access(snap_dir, os.R_OK | os.X_OK):
        try:
            if "manifest.json" not in os.listdir(snap_dir):
                return None
        except OSError:
            pass
    return _manifest_via_container(snap_dir.parent.parent, rel)


def _list_archives(snap_dir: Path) -> list[str]:
    """List *.tar.zst and *.tar.gz filenames inside snap_dir (works for root 0600 dirs)."""
    try:
        names = [
            p.name
            for p in sorted(snap_dir.iterdir())
            if p.is_file() and p.name.endswith(_ARCHIVE_SUFFIXES)
        ]
        if names:
            return names
    except OSError:
        pass
    images = _cached_images()
    if not images:
        return []
    r = _run_docker_helper(
        ["-v", f"{snap_dir.resolve()}:/snap:ro"],
        images[0],
        ["sh", "-c", "ls -1 /snap 2>/dev/null || true"],
        timeout=_IMAGE_TIMEOUT,
    )
    if r is None or r.returncode != 0:
        return []
    return [
        ln.strip()
        for ln in (r.stdout or "").splitlines()
        if ln.strip().endswith(_ARCHIVE_SUFFIXES)
    ]


def latest_valid_snapshot(stack_dir: Path, from_peer: str) -> Path | None:
    """Return the newest committed snapshot dir for ``from_peer`` with a valid manifest."""
    if not _safe_name(from_peer):
        return None
    peer_dir = stack_dir / from_peer
    try:
        if not peer_dir.is_dir():
            return None
        candidates = sorted(
            (p for p in peer_dir.iterdir()
             if p.is_dir() and not p.is_symlink()
             and not p.name.endswith(".partial") and _safe_name(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
    except OSError:
        return None
    for cand in candidates:
        manifest = _read_manifest(cand)
        if manifest and manifest.get("snapshot_id") == cand.name:
            return cand
    return None


def _volume_name_from_archive(filename: str) -> str:
    if filename.endswith(".tar.zst"):
        return filename[: -len(".tar.zst")]
    if filename.endswith(".tar.gz"):
        return filename[: -len(".tar.gz")]
    return filename


def _clear_dir_entries(path: Path) -> None:
    """Remove every entry in ``path``, including dotfiles, never ``.`` or ``..``."""
    for entry in path.iterdir():
        if entry.name in (".", ".."):
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink(missing_ok=True)


def _pipe_extract(stages: list[list[str]], mountpoint: Path, *, clear: bool = True) -> tuple[bool, str]:
    """Optionally clear ``mountpoint``, then stream ``stages`` (last is tar) into it."""
    if clear:
        try:
            _clear_dir_entries(mountpoint)
        except OSError as exc:
            return False, _safe_err(str(exc))
    procs: list[subprocess.Popen] = []
    try:
        for idx, cmd in enumerate(stages):
            procs.append(
                subprocess.Popen(
                    cmd,
                    stdin=procs[-1].stdout if procs else None,
                    stdout=subprocess.PIPE if idx + 1 < len(stages) else subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
            )
            if idx > 0 and procs[idx - 1].stdout is not None:
                procs[idx - 1].stdout.close()
        errs = [_safe_err(p.stderr.read()) if p.stderr is not None else "" for p in procs]
        codes = [p.wait() for p in procs]
    except OSError as exc:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        return False, _safe_err(str(exc))
    bad = [(i, code, err) for i, (code, err) in enumerate(zip(codes, errs)) if code != 0]
    if bad:
        detail = "; ".join(f"stage={i} rc={code} {err}".strip() for i, code, err in bad)
        return False, _safe_err(detail)
    return True, ""


def _host_extract(archive: Path, mountpoint: Path, *, clear: bool = True) -> tuple[bool, str]:
    decomp = ["zstd", "-q", "-dc"] if archive.name.endswith(".tar.zst") else ["gzip", "-dc"]
    return _pipe_extract(
        [decomp + [str(archive)], ["tar", "-xf", "-", "-C", str(mountpoint)]],
        mountpoint,
        clear=clear,
    )


def _container_clear_sh() -> str:
    """BusyBox-compatible clear of /dst/* including dotfiles, preserving /dst itself."""
    return "find /dst -mindepth 1 -maxdepth 1 -exec rm -rf {} +"


def _container_owner_preserve_sh() -> str:
    """Keep non-root volume root ownership (BusyBox-compatible stat/chown)."""
    return (
        'if [ "$(stat -c \'%u:%g\' /dst)" = "0:0" ]; then '
        "  for f in /dst/* /dst/*/*; do "
        '    [ -e "$f" ] || continue; '
        '    own=$(stat -c \'%u:%g\' "$f"); '
        '    if [ "$own" != "0:0" ]; then chown "$own" /dst; break; fi; '
        "  done; "
        "fi"
    )


def _container_extract(
    snap_dir: Path, filename: str, volume_name: str, image: str,
    *, gzip_available: bool, clear: bool = True,
) -> tuple[bool, str]:
    """Decompress and extract entirely inside an offline helper container."""
    target = shlex.quote("/snap/" + filename)
    decomp = (
        f"zstd -q -dc {target} | tar -C /dst -xpf -"
        if filename.endswith(".tar.zst")
        else (f"gzip -dc {target} | tar -C /dst -xpf -" if gzip_available else f"tar -C /dst -xzpf {target}")
    )
    script = " && ".join(
        part for part in (
            _container_clear_sh() if clear else "",
            decomp,
            _container_owner_preserve_sh(),
        ) if part
    )
    r = _run_docker_helper(
        ["-v", f"{snap_dir.resolve()}:/snap:ro", "-v", f"{volume_name}:/dst"],
        image,
        ["sh", "-c", script],
    )
    if r is None or r.returncode != 0:
        return False, _safe_err(r.stderr if r is not None else "helper container failed")
    return True, ""


def _find_extract_image(filename: str) -> str | None:
    """Pick a cached image able to decompress and untar ``filename``."""
    images = _cached_images()
    if not images:
        return None
    needed = "zstd" if filename.endswith(".tar.zst") else "gzip"
    for image in images:
        if _image_has_cmd(image, needed) and _image_has_cmd(image, "tar"):
            return image
    if not filename.endswith(".tar.zst"):
        for image in images:
            if _image_has_cmd(image, "tar"):
                return image
    return None


def _cat_container_extract(
    snap_dir: Path, filename: str, mountpoint: Path, image: str, *, clear: bool = True
) -> tuple[bool, str]:
    """Fallback: offline container reads the archive, host zstd+tar extract."""
    target = shlex.quote("/snap/" + filename)
    stream = [
        "docker", "run", "--rm", "--network=none", "--entrypoint", "", "--label", "fluid.helper=true",
        "-v", f"{snap_dir.resolve()}:/snap:ro",
        image, "cat", target,
    ]
    decomp = ["zstd", "-q", "-dc"] if filename.endswith(".tar.zst") else ["gzip", "-dc"]
    return _pipe_extract(
        [stream, decomp, ["tar", "-xf", "-", "-C", str(mountpoint)]],
        mountpoint,
        clear=clear,
    )


def _volume_mountpoint(vol: str) -> str | None:
    r = _run(["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", vol], timeout=_IMAGE_TIMEOUT)
    if r is None or r.returncode != 0:
        return None
    return r.stdout.strip() or None


def _mountpoint_writable(mp: str | None) -> bool:
    if not mp:
        return False
    try:
        path = Path(mp)
        return path.is_dir() and os.access(path, os.W_OK | os.X_OK)
    except OSError:
        return False


def _restore_archive(
    snap_dir: Path, filename: str, volume_name: str, mountpoint: str | None,
    *, clear: bool = True,
) -> tuple[bool, str]:
    """Restore one archive into its Docker volume; return (ok, redacted error)."""
    archive_path = snap_dir / filename
    mp_writable = _mountpoint_writable(mountpoint)
    readable = os.access(archive_path, os.R_OK)
    if readable and mp_writable:
        decomp = "zstd" if filename.endswith(".tar.zst") else "gzip"
        if shutil.which(decomp):
            return _host_extract(archive_path, Path(mountpoint), clear=clear)

    # Root-owned 0600 archive or host-unwritable volume: cached offline helper.
    image = _find_extract_image(filename)
    if image is None:
        # No cached image has zstd/gzip; host decompressor can still consume the
        # archive streamed by any cached container when the volume is host-writable.
        decomp = "zstd" if filename.endswith(".tar.zst") else "gzip"
        if mp_writable and shutil.which(decomp) and (candidates := _cached_images()):
            return _cat_container_extract(snap_dir, filename, Path(mountpoint), candidates[0], clear=clear)
        return False, "no_cached_helper_image"

    gzip_available = _image_has_cmd(image, "gzip")
    return _container_extract(
        snap_dir, filename, volume_name, image, gzip_available=gzip_available, clear=clear
    )


def _extract_archive_to_volume(
    snap_dir: Path, filename: str, volume_name: str, *, clear: bool = True
) -> bool:
    """Create the Docker volume, clear stale contents, and extract ``filename``."""
    r_vol = _run(["docker", "volume", "create", volume_name], timeout=30)
    if r_vol is None or r_vol.returncode != 0:
        fluidlog.error(
            "restore volume create failed vol=%s err=%s",
            volume_name, _safe_err(r_vol.stderr if r_vol else "docker unavailable"),
        )
        return False
    mp = _volume_mountpoint(volume_name)
    if mp is None:
        fluidlog.error("restore volume inspect failed vol=%s", volume_name)
        return False
    ok, err = _restore_archive(snap_dir, filename, volume_name, mp, clear=clear)
    if not ok:
        fluidlog.error("restore extract failed vol=%s file=%s err=%s", volume_name, filename, err)
        return False
    return True


def _failure(reason: str, error: str = "", **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"restored": False, "reason": reason}
    if error:
        result["error"] = error
    result.update(extra)
    return result


def restore_snapshot_for_stack(
    stack: str,
    from_peer: str,
    *,
    cfg: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Restore newest valid snapshot of `stack` from `from_peer` into local Docker volumes."""
    if not _safe_name(stack) or not _safe_name(from_peer):
        return _failure("invalid_name", "stack or from_peer is not a safe identifier")

    snap_root = _snapshot_root(cfg)
    if not snap_root:
        return _failure("no_snapshot_root", "snapshot root is not configured")

    snap_dir = latest_valid_snapshot(snap_root / stack, from_peer)
    if snap_dir is None:
        return {"restored": False, "reason": "no_valid_snapshot", "stack": stack, "from_peer": from_peer}

    marker = _applied_marker_path(snap_root, stack)
    if not force and _read_applied_marker(marker) == snap_dir.name:
        return {"restored": False, "reason": "already_applied", "snapshot_id": snap_dir.name}

    archives = _list_archives(snap_dir)
    restored_vols: list[str] = []
    cleared_targets: set[str] = set()
    for filename in archives:
        vol = _volume_name_from_archive(filename)
        if not _safe_name(vol) or vol in (".", ".."):
            return _failure("invalid_volume_name", f"unsafe archive name: {filename}")
        fluidlog.step("restore volume stack=%s vol=%s snapshot=%s", stack, vol, snap_dir.name)
        mp = _volume_mountpoint(vol)
        clear_key = mp or vol
        clear = clear_key not in cleared_targets
        cleared_targets.add(clear_key)
        if not _extract_archive_to_volume(snap_dir, filename, vol, clear=clear):
            return _failure(
                "extract_failed", f"failed to restore {vol}",
                snapshot_id=snap_dir.name, failed_volume=vol,
            )
        restored_vols.append(vol)

    try:
        _write_applied_marker(marker, snap_dir.name)
    except OSError as exc:
        fluidlog.error("restore marker failed stack=%s err=%s", stack, _safe_err(str(exc)))
        return _failure("marker_failed", _safe_err(str(exc)), snapshot_id=snap_dir.name)

    fluidlog.notice(
        "restore ok stack=%s from=%s snapshot=%s volumes=%s",
        stack,
        from_peer,
        snap_dir.name,
        ",".join(restored_vols),
    )
    return {
        "restored": True,
        "snapshot_id": snap_dir.name,
        "from_peer": from_peer,
        "volumes": restored_vols,
    }
