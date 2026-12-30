#!/usr/bin/env python3
"""Atomic snapshot restore for single-writer orphan adoption & failback.

Handles real-world constraints:
  - Uploaded snapshots may be owned by root:root (mode 0600) -> read via cached
    `alpine:latest` helper container streaming into host `zstd`/`gzip` and a
    volume extraction helper (100% offline, zero apk/internet required).
  - Interrupted uploads may leave empty/incomplete directories without
    `manifest.json` -> scans newest-first and picks the first valid committed snapshot.
  - Idempotent via `<run_dir>/applied/<stack>.id` so restarts never re-overwrite
    live data with an older snapshot.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fluid.core import logging as fluidlog
from fluid.core.paths import expand_path, load_fluid_config

_DEFAULT_HELPER_IMAGE = "alpine:latest"
_HELPER_IMAGE_ENV = "FLUID_TAR_HELPER_IMAGE"


def _helper_image() -> str:
    return os.environ.get(_HELPER_IMAGE_ENV) or _DEFAULT_HELPER_IMAGE


def _snapshot_root(cfg: dict[str, Any] | None = None) -> Path | None:
    c = cfg if cfg is not None else load_fluid_config()
    raw = os.environ.get("FLUID_SNAPSHOT_ROOT") or (c.get("snapshot") or {}).get("root")
    return expand_path(str(raw)) if raw else None


def _applied_marker_path(snap_root: Path, stack: str) -> Path:
    state_dir = Path(os.environ.get("FLUID_STATE_DIR") or (snap_root.parent / "state"))
    return state_dir / "applied" / f"{stack}.id"


def _read_manifest(snap_dir: Path) -> dict[str, Any] | None:
    """Read manifest.json directly if readable, else via offline helper container."""
    manifest_path = snap_dir / "manifest.json"
    if manifest_path.is_file() and os.access(manifest_path, os.R_OK):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None
    # Root-owned 0600 snapshot uploaded by fluid container: check via helper
    r = subprocess.run(
        [
            "docker", "run", "--rm", "--label", "fluid.helper=true",
            "-v", f"{snap_dir}:/snap:ro", _helper_image(),
            "sh", "-c", "[ -f /snap/manifest.json ] && cat /snap/manifest.json",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    try:
        data = json.loads(r.stdout)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def _list_archives(snap_dir: Path) -> list[str]:
    """List *.tar.zst and *.tar.gz filenames inside snap_dir (works for root 0600 dirs)."""
    try:
        names = [
            p.name
            for p in sorted(snap_dir.iterdir())
            if p.is_file() and (p.name.endswith(".tar.zst") or p.name.endswith(".tar.gz"))
        ]
        if names:
            return names
    except OSError:
        pass
    r = subprocess.run(
        [
            "docker", "run", "--rm", "--label", "fluid.helper=true",
            "-v", f"{snap_dir}:/snap:ro", _helper_image(),
            "sh", "-c", "ls -1 /snap 2>/dev/null || true",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if r.returncode != 0:
        return []
    return [
        ln.strip()
        for ln in (r.stdout or "").splitlines()
        if ln.strip().endswith((".tar.zst", ".tar.gz"))
    ]


def latest_valid_snapshot(stack_dir: Path, from_peer: str) -> Path | None:
    """Return the newest committed snapshot dir with a valid manifest.json."""
    peer_dir = stack_dir / from_peer
    if not peer_dir.is_dir():
        return None
    try:
        candidates = sorted(
            (p for p in peer_dir.iterdir() if p.is_dir() and not p.name.endswith(".partial")),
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


def _extract_archive_to_volume(snap_dir: Path, filename: str, volume_name: str) -> bool:
    """Stream archive -> host zstd/gzip decompress -> clean tar extract into Docker volume."""
    r_vol = subprocess.run(
        ["docker", "volume", "create", volume_name],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if r_vol.returncode != 0:
        fluidlog.error("restore volume create failed vol=%s err=%s", volume_name, (r_vol.stderr or "").strip())
        return False

    decomp = ["zstd", "-q", "-dc"] if filename.endswith(".tar.zst") else ["gzip", "-dc"]
    if not shutil.which(decomp[0]):
        fluidlog.error("restore decompressor missing bin=%s", decomp[0])
        return False

    archive_path = snap_dir / filename
    direct_readable = archive_path.is_file() and os.access(archive_path, os.R_OK)
    img = _helper_image()

    dst_cmd = [
        "docker", "run", "--rm", "-i", "--label", "fluid.helper=true",
        "-v", f"{volume_name}:/dst", img,
        "sh", "-c",
        (
            "find /dst -mindepth 1 -maxdepth 1 -exec rm -rf {} + && "
            "tar -C /dst -xpf - && "
            "if [ \"$(stat -c '%u:%g' /dst)\" = \"0:0\" ]; then "
            "  for f in /dst/* /dst/*/*; do "
            "    [ -e \"$f\" ] || continue; "
            "    own=$(stat -c '%u:%g' \"$f\"); "
            "    if [ \"$own\" != \"0:0\" ]; then chown \"$own\" /dst; break; fi; "
            "  done; "
            "fi"
        ),
    ]

    p_read = None
    p_decomp = None
    p_dst = None
    f_in = None
    try:
        if direct_readable:
            f_in = archive_path.open("rb")
            p_decomp = subprocess.Popen(decomp, stdin=f_in, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        else:
            p_read = subprocess.Popen(
                [
                    "docker", "run", "--rm", "--label", "fluid.helper=true",
                    "-v", f"{snap_dir}:/snap:ro", img,
                    "cat", f"/snap/{filename}",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            p_decomp = subprocess.Popen(
                decomp, stdin=p_read.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            if p_read.stdout:
                p_read.stdout.close()

        p_dst = subprocess.Popen(dst_cmd, stdin=p_decomp.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if p_decomp.stdout:
            p_decomp.stdout.close()

        _, dst_err = p_dst.communicate(timeout=300)
        decomp_err = p_decomp.stderr.read() if p_decomp.stderr else b""
        rc_decomp = p_decomp.wait(timeout=30)
        rc_read = p_read.wait(timeout=30) if p_read else 0

        if rc_read != 0 or rc_decomp != 0 or p_dst.returncode != 0:
            fluidlog.error(
                "restore extract failed vol=%s file=%s rc_read=%s rc_decomp=%s rc_dst=%s err=%s",
                volume_name,
                filename,
                rc_read,
                rc_decomp,
                p_dst.returncode,
                (dst_err or decomp_err).decode("utf-8", errors="replace")[:200],
            )
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        fluidlog.error("restore extract exception vol=%s file=%s err=%s", volume_name, filename, exc)
        return False
    finally:
        if f_in:
            try:
                f_in.close()
            except OSError:
                pass
        for proc in (p_dst, p_decomp, p_read):
            if proc and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass


def restore_snapshot_for_stack(
    stack: str,
    from_peer: str,
    *,
    cfg: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Restore newest valid snapshot of `stack` from `from_peer` into local Docker volumes."""
    snap_root = _snapshot_root(cfg)
    if not snap_root:
        return {"restored": False, "reason": "no_snapshot_root"}

    snap_dir = latest_valid_snapshot(snap_root / stack, from_peer)
    if snap_dir is None:
        return {"restored": False, "reason": "no_valid_snapshot", "from_peer": from_peer}

    marker = _applied_marker_path(snap_root, stack)
    if not force and marker.is_file():
        try:
            applied = marker.read_text(encoding="utf-8").strip()
        except OSError:
            applied = ""
        if applied == snap_dir.name:
            return {"restored": False, "reason": "already_applied", "snapshot_id": snap_dir.name}

    archives = _list_archives(snap_dir)
    if not archives:
        return {"restored": False, "reason": "empty_snapshot", "snapshot_id": snap_dir.name}

    restored_vols: list[str] = []
    for filename in archives:
        vol = _volume_name_from_archive(filename)
        fluidlog.step("restore volume stack=%s vol=%s snapshot=%s", stack, vol, snap_dir.name)
        if not _extract_archive_to_volume(snap_dir, filename, vol):
            return {
                "restored": False,
                "reason": "extract_failed",
                "snapshot_id": snap_dir.name,
                "failed_volume": vol,
            }
        restored_vols.append(vol)

    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(snap_dir.name + "\n", encoding="utf-8")
    except OSError as exc:
        fluidlog.warning("restore marker write failed path=%s err=%s", marker, exc)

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
