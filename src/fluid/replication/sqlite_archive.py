"""Archive a consistent SQLite database using Python in the container or a generic helper."""

import json
import os
import posixpath
import re
import subprocess
from pathlib import Path

# The container user owns the database and has access to its WAL shared memory.
# Only the standalone backup is archived; the live WAL and SHM stay in place.
COPY_AND_TAR = """
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import sys
import tarfile
import tempfile
import time

os.umask(0o077)
source = Path(sys.argv[1])
# Optional deadline in seconds supplied by the caller (headroom below subprocess timeout).
deadline = time.monotonic() + (float(sys.argv[2]) if len(sys.argv) > 2 else 80)

def check_deadline(status, remaining, total):
    if time.monotonic() > deadline:
        raise TimeoutError("SQLite snapshot timed out")

with tempfile.TemporaryDirectory(prefix="fluid-sqlite-") as work:
    image = Path(work) / source.name
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as live:
        with closing(sqlite3.connect(image)) as copy:
            live.backup(copy, pages=256, progress=check_deadline)
            copy.execute("PRAGMA journal_mode = DELETE")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
        archive.add(image, arcname=source.name)
"""

DEFAULT_HELPER_IMAGE = "python:3-alpine"
HELPER_MOUNT = "/data"


def _container_has_python(container: str) -> bool:
    """Probe Python availability inside the declared container (no assumed runtime)."""
    try:
        r = subprocess.run(
            ["docker", "exec", container, "python3", "-c", ""],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _docker_inspect_mounts(container: str) -> list[dict]:
    try:
        r = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Mounts}}", container],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    try:
        data = json.loads(r.stdout.strip())
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def _volume_mountpoint(volume: str) -> str:
    try:
        r = subprocess.run(
            ["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", volume],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _sqlite_owner_uid_gid(container: str, bind_source: str, rel: str, source: str) -> str:
    """Derive UID:GID generically from the DB file stat so WAL/SHM access works."""
    mp = bind_source if bind_source.startswith("/") else _volume_mountpoint(bind_source)
    if mp:
        try:
            st = os.stat(Path(mp) / rel)
            return f"{st.st_uid}:{st.st_gid}"
        except OSError:
            pass
    try:
        r = subprocess.run(
            ["docker", "exec", container, "stat", "-c", "%u:%g", source],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        out = r.stdout.strip()
        if r.returncode == 0 and re.fullmatch(r"\d+:\d+", out):
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    raise RuntimeError(f"cannot determine UID/GID for SQLite source {source}")


def _helper_command(
    container: str,
    source: str,
    volume: str | None = None,
    helper_image: str | None = None,
    *,
    deadline_sec: int,
) -> list[str]:
    """Build a generic Python helper command mounting the same Docker volume."""
    candidates = []
    for mount in _docker_inspect_mounts(container):
        if not isinstance(mount, dict):
            continue
        dest = mount.get("Destination")
        if not dest:
            continue
        rel = posixpath.relpath(posixpath.normpath(source), posixpath.normpath(dest))
        if rel == ".." or rel.startswith("../"):
            continue
        if volume and mount.get("Name") != volume and mount.get("Source") != volume:
            continue
        candidates.append((len(posixpath.normpath(dest)), mount, rel))
    if not candidates:
        raise RuntimeError(f"cannot map SQLite source {source} to a Docker volume")
    _, mount, rel = max(candidates, key=lambda c: c[0])
    bind_source = volume or mount.get("Name") or mount.get("Source")
    if not bind_source:
        raise RuntimeError(f"cannot resolve Docker volume for SQLite source {source}")
    helper_source = posixpath.normpath(posixpath.join(HELPER_MOUNT, rel))
    uid_gid = _sqlite_owner_uid_gid(container, str(bind_source), rel, source)
    image = helper_image or os.environ.get("FLUID_SQLITE_HELPER_IMAGE") or DEFAULT_HELPER_IMAGE
    return [
        "docker",
        "run",
        "--rm",
        "--label",
        "fluid.helper=true",
        "--user",
        uid_gid,
        "-v",
        f"{bind_source}:{HELPER_MOUNT}",
        image,
        "python3",
        "-c",
        COPY_AND_TAR,
        helper_source,
        str(deadline_sec),
    ]


def write_sqlite_archive(
    container,
    source,
    destination,
    compression,
    *,
    volume=None,
    helper_image=None,
    sqlite_timeout_sec: int,
):
    """Stream a live SQLite backup into destination, with a generic helper fallback."""
    if (
        isinstance(sqlite_timeout_sec, bool)
        or not isinstance(sqlite_timeout_sec, int)
        or sqlite_timeout_sec <= 0
    ):
        raise RuntimeError("snapshot.sqlite_timeout_sec must be an int > 0")
    # Leave compressor/drain headroom so the helper's internal deadline fires first.
    deadline_sec = max(1, sqlite_timeout_sec - 15)
    created = False
    try:
        command = (
            ["docker", "exec", container, "python3", "-c", COPY_AND_TAR, source, str(deadline_sec)]
            if _container_has_python(container)
            else _helper_command(
                container, source, volume, helper_image, deadline_sec=deadline_sec
            )
        )
        # Exclusive, private creation also prevents local concurrent writers
        # from truncating another snapshot's archive.
        with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            created = True
            with subprocess.Popen(compression, stdin=subprocess.PIPE, stdout=out) as compressor:
                try:
                    result = subprocess.run(
                        command,
                        stdout=compressor.stdin,
                        timeout=sqlite_timeout_sec,
                        check=False,
                    )
                finally:
                    compressor.stdin.close()
                try:
                    failed = compressor.wait(timeout=15) or result.returncode
                except subprocess.TimeoutExpired:
                    compressor.kill()
                    raise
                if failed:
                    raise RuntimeError("SQLite archive creation failed")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        if created:
            destination.unlink(missing_ok=True)
        raise RuntimeError(f"Could not archive live SQLite database: {exc}") from exc
