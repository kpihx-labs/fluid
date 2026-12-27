"""Archive a consistent SQLite database using the running container's Python."""

import os
import subprocess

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
deadline = time.monotonic() + 80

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


def write_sqlite_archive(container, source, destination, compression):
    command = ["docker", "exec", container, "python3", "-c", COPY_AND_TAR, source]
    created = False
    try:
        # Exclusive, private creation also prevents local concurrent writers
        # from truncating another snapshot's archive.
        with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            created = True
            with subprocess.Popen(compression, stdin=subprocess.PIPE, stdout=out) as compressor:
                try:
                    result = subprocess.run(command, stdout=compressor.stdin, timeout=95, check=False)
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
        raise RuntimeError("Could not archive live SQLite database") from exc
