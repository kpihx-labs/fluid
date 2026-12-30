"""Push stack volume snapshots to the K successor window over HTTP.

Transport: authenticated HTTP streaming of tar.zst (or tar.gz fallback) to the
peer's ``POST /api/v1/snapshot/upload`` endpoint. Auth is Fluid's native
``FLUID_DEPLOY_TOKEN`` sent as ``Authorization: Bearer <token>`` (plus
``X-Fluid-Token`` for older peers). No SSH key or separate transfer daemon.

The receiver stores the compressed snapshot under its own snapshot root and,
when ``restic`` is available in the Fluid API image, commits it to a local
Restic repository with keep-N retention. See ``fluid.api.v1``.
"""

from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import os
import posixpath
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fluid.core import logging as fluidlog
from fluid.core.compose import compose_is_up, current_infra, stack_meta
from fluid.core.paths import (
    expand_path,
    load_fluid_config,
    load_infras,
    load_root_env,
)
from fluid.core.peer_url import peer_host_candidates
from fluid.ops.p2p import api_token
from fluid.ops.window import global_snapshot_keep, replication_of, successors_of
from fluid.replication.sqlite_archive import write_sqlite_archive
from fluid.validate.assets import assert_sqlite_timeout_sec

UPLOAD_PATH = "/api/v1/snapshot/upload"
CHUNK_BYTES = 64 * 1024
_FINGERPRINT_FILE = ".last_fingerprint"
_FINGERPRINT_VOLUME_TIMEOUT_SEC = 5.0

# Re-entrant within one Python process; separate processes serialize on flock.
_LOCK_COUNT = 0
_LOCK_PID = 0
_LOCK_GUARD = threading.Lock()


def _writable_lock_path(lock_path: Path) -> Path:
    """Resolve a lock file writable by the current uid, preserving cross-process exclusion.

    The canonical run/ directory may be owned by another uid (e.g. a privileged
    helper created it for api.sock). Fall back deterministically to a private
    per-user runtime directory keyed by uid and lock identity so concurrent
    snapshot processes still serialize on the same flock without manual chmod.
    """
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        if os.access(lock_path.parent, os.W_OK | os.X_OK):
            return lock_path
    except OSError:
        pass
    runtime = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    digest = hashlib.sha256(f"{os.getuid()}|{lock_path}".encode()).hexdigest()[:16]
    fallback = Path(runtime) / f"fluid-lock-{os.getuid()}-{digest}"
    fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
    return fallback / lock_path.name


@contextmanager
def _snapshot_lock(lock_path: Path):
    """Exclusive blocking flock so two fluid-snapshot@* runs never overlap."""
    global _LOCK_COUNT, _LOCK_PID
    fh = None
    pid = os.getpid()
    with _LOCK_GUARD:
        if pid != _LOCK_PID:  # fork inherits module counters, not the kernel lock
            _LOCK_COUNT = 0
            _LOCK_PID = pid
        if _LOCK_COUNT == 0:
            fh = _writable_lock_path(lock_path).open("a+")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        _LOCK_COUNT += 1
    try:
        yield lock_path
    finally:
        with _LOCK_GUARD:
            _LOCK_COUNT -= 1
            release = _LOCK_COUNT == 0
        if release and fh is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            finally:
                fh.close()


def _volume_fingerprint(mp: Path) -> tuple[int, int, int] | None:
    """Fast stat walk: (file count, total bytes, max mtime_ns); None if unreadable."""
    if not os.access(mp, os.R_OK | os.X_OK):
        return None
    count = 0
    total = 0
    max_mtime = 0
    pending = [mp]
    while pending:
        cur = pending.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    else:
                        count += 1
                        total += st.st_size
                        max_mtime = max(max_mtime, st.st_mtime_ns)
        except OSError:
            return None
    return count, total, max_mtime


def _stack_fingerprint(vols: list[str]) -> str | None:
    """Metadata fingerprint of stack volumes; None disables the dirty-check safely."""
    if not shutil.which("docker"):
        return None
    records: list[list[Any]] = []
    for vol in vols:
        mp = _volume_mountpoint(vol, timeout=_FINGERPRINT_VOLUME_TIMEOUT_SEC)
        if mp is None:
            return None
        fp = _volume_fingerprint(mp)
        if fp is None:
            return None
        count, total, max_mtime = fp
        records.append([vol, count, total, max_mtime])
    return hashlib.sha256(
        json.dumps(records, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def _load_last_fingerprint(stack_dir: Path) -> str | None:
    try:
        value = (stack_dir / _FINGERPRINT_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def _save_last_fingerprint(stack_dir: Path, fingerprint: str) -> None:
    try:
        stack_dir.mkdir(parents=True, exist_ok=True)
        target = stack_dir / _FINGERPRINT_FILE
        tmp = stack_dir / f".{_FINGERPRINT_FILE}.{os.getpid()}.tmp"
        tmp.write_text(fingerprint + "\n", encoding="utf-8")
        tmp.replace(target)
    except OSError as exc:
        fluidlog.warning(
            "snapshot fingerprint persist failed stack_dir=%s err=%s",
            stack_dir.name,
            _safe_err(str(exc)),
        )


def _has_valid_local_snapshot(stack_dir: Path) -> bool:
    """True when at least one committed snapshot has a complete matching manifest."""
    if not stack_dir.is_dir():
        return False
    for snap in stack_dir.iterdir():
        if not snap.is_dir() or snap.name.endswith(".partial"):
            continue
        try:
            manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(manifest, dict) and manifest.get("snapshot_id") == snap.name:
            return True
    return False


def new_snapshot_id() -> str:
    """Unique, sortable snapshot id: UTC timestamp + short random suffix.

    Concurrent invocations in the same second never share a `.partial` directory
    or receiver id; the timestamp prefix keeps lexical rotation chronological.
    """
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}-{secrets.token_hex(4)}"


def _is_linux(infras: dict, peer: str) -> bool:
    osname = str((infras.get(peer) or {}).get("os") or "linux").lower()
    return osname not in ("android", "ios", "termux")


def _api_port(cfg: dict) -> int:
    return int(
        os.environ.get("FLUID_LISTEN_PORT")
        or (cfg.get("api") or {}).get("listen_port")
        or 7676
    )


def _peer_api_bases(infras: dict, cfg: dict, peer: str) -> list[tuple[str, int]]:
    """Peer API host candidates (MagicDNS then Tailscale IPs) — never SSH."""
    meta = (infras.get(peer) or {}) if "infras" not in infras else (
        (infras.get("infras") or {}).get(peer) or {}
    )
    hosts = peer_host_candidates(meta)
    port = _api_port(cfg)
    return [(h, port) for h in hosts]


def _snapshot_ext() -> str:
    return ".tar.zst" if shutil.which("zstd") else ".tar.gz"


_TAR_HELPER_IMAGE_ENV = "FLUID_TAR_HELPER_IMAGE"
_DEFAULT_TAR_HELPER_IMAGE = "alpine:latest"

# GNU tar exit 1 on a live filesystem is a warning, not a truncated archive, when
# the produced archive still passes full integrity verification below.
_BENIGN_TAR_WARNINGS = ("file changed as we read it",)
_ERR_MAX = 400

# Snapshot context for logging from generic tar helpers without changing call sites.
_LOG_STACK: ContextVar[str] = ContextVar("fluid_snapshot_stack", default="")
_LOG_VOL: ContextVar[str] = ContextVar("fluid_snapshot_vol", default="")


def _compress_cmd(dest: Path) -> list[str]:
    if dest.name.endswith(".tar.zst"):
        return ["zstd", "-1", "-T1", "-q", "-c"]
    return ["gzip", "-c"]


def _decompress_cmd(dest: Path) -> list[str]:
    cmd = _compress_cmd(dest)
    if cmd and cmd[0] == "zstd":
        return ["zstd", "-q", "-dc"]
    if cmd and cmd[0] == "gzip":
        return ["gzip", "-dc"]
    return ["cat"]


def _safe_err(raw: bytes | str) -> str:
    """Sanitize a captured stderr excerpt for logs (never emit secrets)."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    return fluidlog.redact(text).strip().replace("\r", " ").replace("\n", " | ")[:_ERR_MAX]


def _verify_archive(dest: Path) -> tuple[bool, str]:
    """Verify decompressor integrity and tar structure of a produced archive."""
    try:
        if not dest.is_file() or dest.stat().st_size == 0:
            return False, "empty or missing archive"
        decomp = subprocess.Popen(
            _decompress_cmd(dest) + [str(dest)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert decomp.stdout is not None and decomp.stderr is not None
        tar = subprocess.Popen(
            ["tar", "-tf", "-"],
            stdin=decomp.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        decomp.stdout.close()
        _, tar_err = tar.communicate()
        dec_err = decomp.stderr.read()
        rc_dec = decomp.wait()
        rc_tar = tar.returncode
        err = _safe_err(dec_err) or _safe_err(tar_err)
        if rc_dec != 0 or rc_tar != 0:
            return False, err or f"verify rc_dec={rc_dec} rc_tar={rc_tar}"
        return True, ""
    except OSError as exc:
        return False, _safe_err(str(exc))


def _discard_archive(dest: Path) -> None:
    """Remove an incomplete or corrupt archive so no debris enters the snapshot."""
    try:
        dest.unlink(missing_ok=True)
    except OSError as exc:
        fluidlog.warning("snapshot archive cleanup failed path=%s err=%s", dest.name, _safe_err(str(exc)))


def _is_benign_tar_warning(raw: bytes | str) -> bool:
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    return all(any(w in ln.lower() for w in _BENIGN_TAR_WARNINGS) for ln in lines)


def _stream_tar(
    dest: Path,
    tar_cmd: list[str],
    *,
    vol: str | None = None,
    stack: str | None = None,
    helper: bool = False,
) -> bool:
    """Stream a tar command through zstd/gzip, verify the archive, log precisely."""
    label_vol = vol if vol is not None else _LOG_VOL.get()
    label_stack = stack if stack is not None else _LOG_STACK.get()
    try:
        with dest.open("wb") as out:
            comp = subprocess.Popen(
                _compress_cmd(dest), stdin=subprocess.PIPE, stdout=out, stderr=subprocess.PIPE
            )
            assert comp.stdin is not None and comp.stderr is not None
            try:
                tar = subprocess.Popen(tar_cmd, stdout=comp.stdin, stderr=subprocess.PIPE)
            except OSError:
                comp.stdin.close()
                comp.wait()
                raise
            comp.stdin.close()
            assert tar.stderr is not None
            tar_err = tar.stderr.read()
            rc_tar = tar.wait()
            comp_err = comp.stderr.read()
            rc_comp = comp.wait()
    except OSError as exc:
        fluidlog.error(
            "snapshot volume tar failed stack=%s vol=%s err=%s",
            label_stack,
            label_vol,
            _safe_err(str(exc)),
        )
        _discard_archive(dest)
        return False
    tar_msg = _safe_err(tar_err)
    comp_msg = _safe_err(comp_err)
    details = "; ".join(
        part
        for part in (
            f"helper_rc={rc_tar}" if helper else "",
            f"tar={tar_msg}" if tar_msg else "",
            f"compressor={comp_msg}" if comp_msg else "",
        )
        if part
    )
    ok, verify_err = _verify_archive(dest)
    if ok and rc_comp == 0 and rc_tar == 1 and _is_benign_tar_warning(tar_err):
        fluidlog.warning(
            "snapshot volume tar warning stack=%s vol=%s rc_tar=%s rc_comp=%s — archive verified OK",
            label_stack,
            label_vol,
            rc_tar,
            rc_comp,
        )
        return True
    if ok and rc_tar == 0 and rc_comp == 0:
        return True
    fluidlog.error(
        "snapshot volume tar failed stack=%s vol=%s rc_tar=%s rc_comp=%s err=%s",
        label_stack,
        label_vol,
        rc_tar,
        rc_comp,
        "; ".join(part for part in (details, f"verify={verify_err}" if verify_err else "") if part)[:_ERR_MAX],
    )
    _discard_archive(dest)
    return False


def _tar_dir(source: Path, dest: Path, *, vol: str | None = None, stack: str | None = None) -> bool:
    """Stream `tar -C source .` through zstd/gzip into dest without shell."""
    return _stream_tar(
        dest,
        ["tar", "-C", str(source), "-cf", "-", "."],
        vol=vol,
        stack=stack,
    )


def _tar_volume(vol: str, dest_tar: Path, *, stack: str | None = None) -> bool:
    r = subprocess.run(
        ["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", vol],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0 or not r.stdout.strip():
        fluidlog.error(
            "snapshot volume tar failed stack=%s vol=%s rc_inspect=%s err=%s",
            stack if stack is not None else _LOG_STACK.get(),
            vol,
            r.returncode,
            _safe_err(r.stderr),
        )
        return False
    mp = Path(r.stdout.strip())
    if os.access(mp, os.R_OK | os.X_OK):
        return _tar_dir(mp, dest_tar, vol=vol, stack=stack)
    # Unreadable mountpoint (root-owned volume): stream via a short-lived helper.
    helper_image = os.environ.get(_TAR_HELPER_IMAGE_ENV) or _DEFAULT_TAR_HELPER_IMAGE
    helper_name = f"fluid-tar-snapshot-{dest_tar.stem}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    return _stream_tar(
        dest_tar,
        [
            "docker", "run", "--rm", "--name", helper_name,
            "--cpus=0.5", "--blkio-weight=100",
            "--label", "fluid.helper=true", "-v", f"{vol}:/src:ro", helper_image,
            "tar", "-C", "/src", "-cf", "-", ".",
        ],
        vol=vol,
        stack=stack,
        helper=True,
    )


def _container_mounts(container: str) -> list[dict[str, Any]]:
    """Inspect container mounts (source of truth for which volume holds a DB path)."""
    if not container:
        return []
    r = subprocess.run(
        ["docker", "inspect", "--format", "{{json .Mounts}}", container],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        return []
    try:
        data = json.loads(r.stdout.strip())
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def _volume_mountpoint(vol: str, *, timeout: float | None = None) -> Path | None:
    try:
        r = subprocess.run(
            ["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", vol],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    mp = r.stdout.strip() if r.returncode == 0 else ""
    return Path(mp) if mp else None


def _sqlite_db_exists(
    *,
    container: str,
    vol: str,
    live_path: str,
    dest: str,
) -> bool:
    """Verify the DB file lives in the candidate volume, host-side or container-side."""
    mp = _volume_mountpoint(vol)
    if mp and dest:
        rel = posixpath.relpath(posixpath.normpath(live_path), posixpath.normpath(dest))
        if rel != ".." and not rel.startswith("../") and (mp / rel).is_file():
            return True
    r = subprocess.run(
        ["docker", "exec", container, "test", "-f", live_path],
        capture_output=True,
        text=True,
        check=False,
    )
    return r.returncode == 0


def _resolve_sqlite_volume(
    *,
    container: str,
    sqlite_live_path: str | None,
    sqlite_db: str | None,
    vols: list[str],
) -> tuple[str, str] | None:
    """Resolve the actual volume containing the declared SQLite DB (generic, no name hardcoding).

    Returns `(volume_name, container_db_path)` or None when the DB cannot be located.
    Extra unrelated volumes on the container are ignored instead of causing a
    cardinality mismatch failure.
    """
    target = str(sqlite_live_path or "").strip()
    db_name = str(sqlite_db or "").strip()
    candidates: list[tuple[str, str, str]] = []  # (volume, container_path, mount_dest)
    for mount in _container_mounts(container):
        if str(mount.get("Type") or "") != "volume":
            continue
        name = str(mount.get("Name") or "").strip()
        dest = str(mount.get("Destination") or "").strip()
        if not name or not dest:
            continue
        norm_dest = posixpath.normpath(dest)
        if target:
            norm_target = posixpath.normpath(target)
            if norm_target == norm_dest or norm_target.startswith(norm_dest.rstrip("/") + "/"):
                candidates.append((name, norm_target, norm_dest))
        elif db_name:
            candidates.append((name, posixpath.join(norm_dest, db_name), norm_dest))
    # Prefer volumes already known to _discover_volumes without excluding unknown ones.
    candidates.sort(key=lambda item: item[0] not in vols)
    for vol, live_path, dest in candidates:
        if _sqlite_db_exists(container=container, vol=vol, live_path=live_path, dest=dest):
            return vol, live_path
    return None


def prune_partial(root: Path, max_age_sec: float, *, now: float | None = None) -> list[Path]:
    """Remove stale uncommitted `<stack>/<source>/<id>.partial` snapshot debris.

    Only directories whose name ends in `.partial` and whose mtime (including
    contained files) is older than `max_age_sec` are eligible. Bounded by root.
    """
    if not root.is_dir() or max_age_sec <= 0:
        return []
    cutoff = (time.time() if now is None else now) - max_age_sec
    removed: list[Path] = []
    for partial in sorted(root.glob("*/*/*.partial")):
        if not partial.is_dir() or partial.is_symlink():
            continue
        try:
            mtimes = [partial.stat().st_mtime]
            mtimes.extend(p.stat().st_mtime for p in partial.iterdir())
        except OSError:
            continue
        if max(mtimes) > cutoff:
            continue
        try:
            shutil.rmtree(partial)
        except OSError as exc:
            fluidlog.warning("snapshot prune partial failed path=%s err=%s", partial, exc)
            continue
        removed.append(partial)
    return removed


def _discover_volumes(project: str, st: dict) -> list[str]:
    if not shutil.which("docker"):
        return []
    r = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"],
        capture_output=True,
        text=True,
        check=False,
    )
    vols = [v.strip() for v in r.stdout.splitlines() if v.strip()]
    if not vols:
        r2 = subprocess.run(["docker", "volume", "ls", "-q"], capture_output=True, text=True, check=False)
        vols = [v.strip() for v in r2.stdout.splitlines() if v.strip().startswith(f"{project}_")]
    if not vols:
        rep = st.get("replication") or {}
        for key in ("volumes", "volume_names", "data_volumes"):
            if isinstance(rep.get(key), list):
                vols.extend(str(x) for x in rep[key])
        bs = st.get("backup_spec") or {}
        if bs.get("method") == "docker-volume":
            vols.extend(str(x) for x in (bs.get("volume_names") or []))
    return sorted(set(vols))


def _upload_file(
    host: str,
    port: int,
    token: str,
    headers: dict[str, str],
    file_path: Path,
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    """POST one snapshot file, streaming it without loading it into memory."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", UPLOAD_PATH, skip_accept_encoding=True)
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("X-Fluid-Token", token)  # compatibility with older peers
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(file_path.stat().st_size))
        for key, value in headers.items():
            conn.putheader(key, str(value))
        conn.endheaders()
        with file_path.open("rb") as fh:
            while True:
                chunk = fh.read(CHUNK_BYTES)
                if not chunk:
                    break
                conn.send(chunk)
        resp = conn.getresponse()
        raw = resp.read(8192)
        code = int(resp.status)
    except (OSError, http.client.HTTPException) as exc:
        return 0, {"error": str(exc)}
    finally:
        conn.close()
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    except ValueError:
        payload = {"error": raw[:200].decode("utf-8", errors="replace")}
    return code, payload if isinstance(payload, dict) else {"error": "bad response"}


def _classify_error(detail: str) -> str:
    low = detail.lower()
    if "name or service not known" in low or "temporary failure in name resolution" in low:
        return "dns"
    if "connection refused" in low:
        return "refused"
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "broken pipe" in low or "remote end closed" in low:
        return "disconnect"
    return "other"


def _notify(title: str, body: str, severity: str, identity: str, op: str) -> None:
    try:
        from fluid.core import notify as fluid_notify

        fluid_notify.send_event(
            title=title, body=body, severity=severity, infra=identity, op=op
        )
    except Exception as exc:  # noqa: BLE001 — notifications are best-effort
        fluidlog.warning("snapshot notification failed: %s", exc)


def snapshot_push(stack: str, dry_run: bool = False, force: bool = False) -> int:
    fluidlog.step("snapshot-push stack=%s dry=%s force=%s", stack, dry_run, force)
    load_root_env()  # deploy secret comes from the Fluid env file, never fluid.jsonc
    cfg = load_fluid_config()
    try:
        st = stack_meta(stack)
    except KeyError:
        print(f"skip {stack}: unknown/removed stack")
        fluidlog.info("snapshot skip stack=%s reason=unknown_removed", stack)
        return 0
    identity = current_infra()
    k = int(os.environ.get("FLUID_SUCCESSOR_WINDOW_K") or (cfg.get("sync") or {}).get("successor_window_k") or 1)

    snap_root_raw = os.environ.get("FLUID_SNAPSHOT_ROOT") or (cfg.get("snapshot") or {}).get("root")
    if not snap_root_raw:
        print("FAIL: snapshot.root missing in fluid.jsonc", file=sys.stderr)
        return 1
    snap_root = expand_path(str(snap_root_raw))
    snap_root.mkdir(parents=True, exist_ok=True)

    # Exclusive blocking flock on a shared run/ lock file: two fluid-snapshot@*
    # processes can never tar/compress/upload concurrently, regardless of stack.
    lock_path = snap_root.parent / "run" / "snapshot.lock"
    with _snapshot_lock(lock_path):
        return _snapshot_push_locked(
            stack, cfg, st, identity, k, snap_root, dry_run=dry_run, force=force
        )


def _snapshot_push_locked(
    stack: str,
    cfg: dict,
    st: dict,
    identity: str,
    k: int,
    snap_root: Path,
    *,
    dry_run: bool,
    force: bool,
) -> int:
    placement = str(st.get("placement") or "single-writer")
    if placement == "replicated":
        print(f"skip {stack}: replicated (no snapshot push)")
        return 0
    if not compose_is_up(stack):
        print(f"skip {stack}: not running locally on {identity}")
        return 0

    rep = replication_of(st, cfg)
    mode = rep.get("mode")
    if mode in ("native", "continuous"):
        print(f"skip {stack}: replication.mode={mode}")
        return 0

    token = api_token()
    if not token:
        msg = "FLUID_DEPLOY_TOKEN missing — HTTP snapshot push requires Bearer auth"
        print(f"FAIL: {msg}", file=sys.stderr)
        _notify(f"Snapshot push failed: {stack}", msg, "error", identity, "snapshot.push")
        return 1

    global_keep = global_snapshot_keep(cfg)
    keep = max(1, min(int(rep.get("keep") or global_keep), global_keep))
    timeout = float(
        os.environ.get("FLUID_SNAPSHOT_HTTP_TIMEOUT_SEC")
        or (cfg.get("snapshot") or {}).get("http_timeout_sec")
        or 120
    )
    carriers = list(st.get("carriers") or [])
    infras = load_infras()

    window = successors_of(carriers, identity, k)
    dests = [p for p in window if _is_linux(infras.get("infras") or {}, p)]
    if not dests:
        dests = [c for c in carriers if c != identity and _is_linux(infras.get("infras") or {}, c)]
    if not dests:
        print(f"skip {stack}: no Linux snapshot targets for {identity} (K={k})")
        return 0

    project = str(st.get("project_name") or f"fluid-{stack}")
    backup_spec = st.get("backup_spec") or {}
    sqlite_live_path = backup_spec.get("sqlite_live_path")
    sqlite_db = backup_spec.get("sqlite_db")
    sqlite_online = bool(sqlite_live_path)
    container = str((st.get("health") or {}).get("container") or "")

    vols = _discover_volumes(project, st)
    if sqlite_online or sqlite_db:
        resolved = _resolve_sqlite_volume(
            container=container,
            sqlite_live_path=sqlite_live_path,
            sqlite_db=sqlite_db,
            vols=vols,
        )
        if resolved:
            vol, sqlite_live_path = resolved
            # Extra unrelated volumes are tolerated: only the DB-bearing volume is archived.
            vols = [vol]
        elif sqlite_online:
            print(
                f"FAIL: {stack} SQLite DB volume could not be located "
                f"(path={sqlite_live_path or ''}, db={sqlite_db or ''}, volumes={vols})",
                file=sys.stderr,
            )
            return 1

    stack_dir = snap_root / stack / identity
    fingerprint: str | None = None
    if not dry_run:
        try:
            fingerprint = _stack_fingerprint(vols)
        except Exception as exc:  # noqa: BLE001 — fingerprint must never block a snapshot
            fluidlog.warning("snapshot fingerprint skipped stack=%s err=%s", stack, _safe_err(str(exc)))
            fingerprint = None
        if (
            not force
            and fingerprint is not None
            and fingerprint == _load_last_fingerprint(stack_dir)
            and _has_valid_local_snapshot(stack_dir)
        ):
            fluidlog.info("snapshot skip stack=%s reason=unchanged", stack)
            print(f"skip {stack}: unchanged")
            return 0

    snapshot_id = new_snapshot_id()
    partial_dir = stack_dir / f"{snapshot_id}.partial"
    final_dir = stack_dir / snapshot_id
    created_here = False
    committed = False
    try:
        try:
            partial_dir.mkdir(parents=True, mode=0o700, exist_ok=not sqlite_online)
        except FileExistsError:
            print(f"FAIL: {stack} snapshot already in progress for {snapshot_id}", file=sys.stderr)
            return 1
        created_here = True

        print(f"snapshot {stack}@{identity} → {dests} keep={keep} (HTTP {UPLOAD_PATH})")
        ext = _snapshot_ext()
        stack_token = _LOG_STACK.set(stack)
        try:
            for v in vols:
                vol_token = _LOG_VOL.set(v)
                try:
                    archive = partial_dir / f"{v}{ext}"
                    if dry_run:
                        print(f"DRY {'SQLite online backup' if sqlite_live_path else 'tar'} volume {v} → {archive}")
                        continue
                    if sqlite_live_path:
                        try:
                            write_sqlite_archive(
                                container,
                                sqlite_live_path,
                                archive,
                                _compress_cmd(archive),
                                volume=vol if resolved else None,
                                sqlite_timeout_sec=assert_sqlite_timeout_sec(cfg),
                            )
                        except RuntimeError as exc:
                            fluidlog.error("snapshot failed stack=%s: %s", stack, exc)
                            return 1
                    elif not _tar_volume(v, archive):
                        # _tar_volume already logged the precise level/reason (verified
                        # benign warning vs genuine failure) and removed corrupt output.
                        return 1
                finally:
                    _LOG_VOL.reset(vol_token)
        finally:
            _LOG_STACK.reset(stack_token)

        if dry_run:
            for peer in dests:
                for host, port in _peer_api_bases(infras, cfg, peer):
                    print(f"DRY POST http://{host}:{port}{UPLOAD_PATH} ← {partial_dir} (Bearer)")
            return 0

        # Always ship a manifest so an empty-volume stack still produces a restic snapshot.
        manifest = {
            "stack": stack,
            "source": identity,
            "snapshot_id": snapshot_id,
            "volumes": vols,
            "keep": keep,
            "format": ext.lstrip("."),
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        (partial_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

        partial_dir.rename(final_dir)
        committed = True
    finally:
        # Any exception or early exit before commit leaves zero .partial debris.
        if created_here and not committed:
            shutil.rmtree(partial_dir, ignore_errors=True)
    # Rotate local snapshots (all-or-nothing per snapshot id; never prune the just-created final_dir).
    snaps = sorted(
        [p for p in stack_dir.iterdir() if p.is_dir() and not p.name.endswith(".partial") and p != final_dir],
        reverse=True,
    )
    for old in snaps[max(0, keep - 1) :]:
        shutil.rmtree(old, ignore_errors=True)

    files = sorted(p for p in final_dir.iterdir() if p.is_file())
    failed_peers: list[str] = []
    deferred_peers: list[str] = []
    delivered_peers: list[str] = []
    last_payload: dict[str, Any] = {}

    from fluid.ops.tailscale import is_peer_known_offline, tailscale_status

    ts_data = tailscale_status()
    for peer in dests:
        if ts_data is not None and is_peer_known_offline(peer, infras, status_data=ts_data):
            deferred_peers.append(peer)
            fluidlog.info(
                "snapshot upload deferred stack=%s peer=%s reason=peer_offline",
                stack,
                peer,
            )
            continue
        delivered = False
        errors: list[str] = []
        for host, port in _peer_api_bases(infras, cfg, peer):
            file_errors: list[str] = []
            for path in files:
                headers = {
                    "X-Fluid-Source": identity,
                    "X-Fluid-Stack": stack,
                    "X-Fluid-Snapshot-Id": snapshot_id,
                    "X-Fluid-File": path.name,
                    "X-Fluid-Keep": str(keep),
                }
                code, payload = _upload_file(host, port, token, headers, path, timeout)
                if code == 200 and payload.get("ok"):
                    last_payload = payload
                else:
                    detail = payload.get("error") or payload.get("reason") or f"HTTP {code}"
                    file_errors.append(f"{path.name}: {detail}")
            if not file_errors:
                delivered = True
                delivered_peers.append(peer)
                fluidlog.info("snapshot uploaded stack=%s peer=%s via=%s:%s files=%s", stack, peer, host, port, len(files))
                break
            first_detail = file_errors[0]
            fluidlog.warning(
                "snapshot candidate failed stack=%s peer=%s host=%s kind=%s detail=%s",
                stack, peer, host, _classify_error(first_detail), first_detail[:180],
            )
            errors.append(f"{host}:{port} {'; '.join(file_errors[:2])}")
        if not delivered:
            failed_peers.append(f"{peer}({'; '.join(errors)[:300]})")
            fluidlog.error("snapshot HTTP push failed stack=%s peer=%s", stack, peer)

    if failed_peers:
        _notify(
            f"Snapshot push failed: {stack}",
            f"HTTP upload from {identity} failed for: {', '.join(failed_peers)}",
            "error",
            identity,
            "snapshot.push",
        )
        return 1

    if deferred_peers and not delivered_peers:
        # Local snapshot kept; do NOT persist fingerprint so push happens once peer returns online.
        fluidlog.info(
            "snapshot kept locally stack=%s deferred=%s reason=peers_offline",
            stack,
            ",".join(deferred_peers),
        )
        return 0

    restic = last_payload.get("restic") or {}
    body = (
        f"{identity} → {', '.join(delivered_peers or dests)} · {len(files)} file(s) · "
        f"restic={restic.get('status', 'n/a')} · keep={keep}"
    )
    if fingerprint is not None and not deferred_peers:
        _save_last_fingerprint(stack_dir, fingerprint)
    _notify(f"Snapshot pushed: {stack}", body, "ok", identity, "snapshot.push")
    fluidlog.info("snapshot ok stack=%s dests=%s", stack, ",".join(delivered_peers or dests))
    return 0
