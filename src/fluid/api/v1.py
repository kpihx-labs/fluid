"""Fluid unified Control Plane API v1 — stdlib only.

Mounted under `/api/v1/*` by `fluid.api.app`.
Provides:
- Operations catalog & OpenAPI 3.1 schema (`GET /api/v1/ops`, `GET /api/v1/openapi.json`)
- Unified sync/async execution (`POST /api/v1/ops/{name}`)
- Background Job manager with live SSE log streaming (`GET /api/v1/jobs`, `/jobs/{id}`, `/jobs/{id}/stream`, `POST /jobs/{id}/cancel`)
- Fleet telemetry & state (`GET /api/v1/infras`, `/stacks`, `/stacks/{s}`, `/leases`, `/peers`, `/replication`, `/snapshots`, `/backups`, `/ci/contracts`, `/config/{file}`)
- Authenticated HTTP snapshot ingest (`POST /api/v1/snapshot/upload`) with optional Restic retention
- Notification feed for UI/Telegram parity (`GET /api/v1/notify/feed`)
- Docker container inspection, logs & lifecycle (`GET /api/v1/containers`, `/containers/{name}/logs`, `POST /api/v1/containers/{name}/{start,stop,restart}`)
- Centralized Telegram notifier (`GET /api/v1/notify/status`, `POST /api/v1/notify/test`)
- Transparent multi-infra forwarding via `?infra=<peer>` over Tailscale
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fluid import __version__
from fluid.api.metrics import collect_metrics
from fluid.core import logging as fluidlog
from fluid.core import notify as fluid_notify
from fluid.core.paths import ROOT, load_all_stacks, load_fluid_config
from fluid.ops.registry import OPERATIONS, get_operation, list_operations, run_operation
from fluid.ops.window import global_snapshot_keep, replication_of

DOCKER_SOCK = "/var/run/docker.sock"
MAX_JOBS_RETAINED = 100
MAX_LOG_LINES_PER_JOB = 2000

SNAPSHOT_UPLOAD_PATH = "/api/v1/snapshot/upload"
BUNDLE_UPLOAD_PATH = "/api/v1/app-bundle/upload"
SNAPSHOT_MAX_BYTES = int(os.environ.get("FLUID_SNAPSHOT_MAX_BYTES") or 2 * 1024**3)
SNAPSHOT_CHUNK_BYTES = 64 * 1024
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 10.0):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _docker_api(
    method: str,
    path: str,
    *,
    timeout: float = 10.0,
) -> tuple[int, bytes]:
    if not Path(DOCKER_SOCK).exists():
        return 503, b'{"message":"docker socket unavailable"}'
    conn = _UnixHTTPConnection(DOCKER_SOCK, timeout=timeout)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    except OSError as exc:
        return 503, json.dumps({"message": str(exc)}).encode("utf-8")
    finally:
        try:
            conn.close()
        except OSError:
            pass


def _strip_docker_log_frames(raw: bytes) -> str:
    """Decode Docker multiplexed stream frames (8-byte header) or raw TTY logs."""
    out: list[bytes] = []
    i = 0
    n = len(raw)
    # Detect multiplexed stream: byte 0 in (0,1,2), bytes 1..3 == 0
    if n >= 8 and raw[0] in (0, 1, 2) and raw[1:4] == b"\x00\x00\x00":
        while i + 8 <= n:
            size = int.from_bytes(raw[i + 4 : i + 8], "big")
            i += 8
            if size <= 0 or i + size > n:
                out.append(raw[i:])
                break
            out.append(raw[i : i + size])
            i += size
        return b"".join(out).decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


@dataclass
class JobRecord:
    id: str
    op: str
    infra: str
    params: dict[str, Any]
    status: str = "queued"  # queued | running | succeeded | failed | cancelled
    created_at: str = field(default_factory=_utc_now)
    started_at: str | None = None
    finished_at: str | None = None
    rc: int | None = None
    result: dict[str, Any] | None = None
    logs: list[dict[str, str]] = field(default_factory=list)
    _subscribers: list[queue.Queue[dict[str, Any] | None]] = field(default_factory=list, repr=False)
    _cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self, *, include_logs: bool = False) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "op": self.op,
            "infra": self.infra,
            "params": self.params,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "rc": self.rc,
            "log_count": len(self.logs),
        }
        if self.result is not None:
            d["result"] = self.result
        if include_logs:
            d["logs"] = self.logs[-500:]
        return d


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._order: list[str] = []

    def _append_log(self, job: JobRecord, stream: str, line: str) -> None:
        entry = {"ts": _utc_now(), "stream": stream, "line": line}
        with self._lock:
            if len(job.logs) < MAX_LOG_LINES_PER_JOB:
                job.logs.append(entry)
            subs = list(job._subscribers)
        for q in subs:
            try:
                q.put_nowait({"event": "log", "data": entry})
            except queue.Full:
                pass

    def _broadcast_state(self, job: JobRecord) -> None:
        payload = {"event": "state", "data": job.to_dict()}
        with self._lock:
            subs = list(job._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
                if job.status in ("succeeded", "failed", "cancelled"):
                    q.put_nowait(None)
            except queue.Full:
                pass

    def submit(self, op_name: str, infra: str, params: dict[str, Any]) -> JobRecord:
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        job = JobRecord(id=job_id, op=op_name, infra=infra, params=params)
        with self._lock:
            self._jobs[job_id] = job
            self._order.append(job_id)
            while len(self._order) > MAX_JOBS_RETAINED:
                old = self._order.pop(0)
                self._jobs.pop(old, None)

        def _runner() -> None:
            with self._lock:
                if job._cancel_event.is_set():
                    job.status = "cancelled"
                    job.finished_at = _utc_now()
                    self._broadcast_state(job)
                    return
                job.status = "running"
                job.started_at = _utc_now()
            self._append_log(job, "meta", f"starting op={op_name} infra={infra}")
            self._broadcast_state(job)
            try:
                res = run_operation(op_name, params)
                stdout = str(res.get("stdout") or "")
                stderr = str(res.get("stderr") or "")
                for ln in stdout.splitlines():
                    self._append_log(job, "stdout", ln)
                for ln in stderr.splitlines():
                    self._append_log(job, "stderr", ln)
                if res.get("plan"):
                    for step in res["plan"]:
                        self._append_log(job, "stdout", str(step))
                with self._lock:
                    job.rc = int(res.get("rc", 0 if res.get("ok") else 1))
                    job.result = {
                        k: v for k, v in res.items() if k not in ("stdout", "stderr")
                    }
                    if job._cancel_event.is_set():
                        job.status = "cancelled"
                    else:
                        job.status = "succeeded" if res.get("ok") else "failed"
                    job.finished_at = _utc_now()
            except Exception as exc:
                self._append_log(job, "stderr", f"exception: {exc}")
                with self._lock:
                    job.rc = 1
                    job.result = {"ok": False, "error": str(exc)}
                    job.status = "failed"
                    job.finished_at = _utc_now()
            self._append_log(job, "meta", f"finished status={job.status} rc={job.rc}")
            self._broadcast_state(job)

            # Notify Telegram on failure or destructive completion (best-effort, non-blocking)
            spec = get_operation(op_name)
            if job.status == "failed" or (spec and spec.danger == "destructive"):
                sev = "error" if job.status == "failed" else "ok"
                summary_lines = [ln["line"] for ln in job.logs[-8:]]
                fluid_notify.send_event(
                    title=f"Job {job.id} {job.status}: {op_name}",
                    body="\n".join(summary_lines),
                    severity=sev,
                    infra=infra,
                    op=op_name,
                )

        threading.Thread(target=_runner, daemon=True, name=f"fluid-{job_id}").start()
        return job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._jobs[jid].to_dict() for jid in reversed(self._order) if jid in self._jobs]

    def get(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job._cancel_event.set()
            if job.status == "queued":
                job.status = "cancelled"
                job.finished_at = _utc_now()
            return job.to_dict()

    def subscribe(self, job_id: str) -> tuple[JobRecord, queue.Queue[dict[str, Any] | None]] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=500)
            for entry in job.logs:
                q.put_nowait({"event": "log", "data": entry})
            q.put_nowait({"event": "state", "data": job.to_dict()})
            if job.status in ("succeeded", "failed", "cancelled"):
                q.put_nowait(None)
            else:
                job._subscribers.append(q)
            return job, q

    def unsubscribe(self, job: JobRecord, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            if q in job._subscribers:
                job._subscribers.remove(q)


JOBS = JobManager()

ALLOWED_CONFIG_FILES = {
    "fluid.jsonc": lambda state: state.cfg_path,
    "stacks.jsonc": lambda state: state.stacks_path,
    "infras.json": lambda state: state.infra_path,
    "external-stacks.jsonc": lambda state: state.external_stacks_path,
}


def build_openapi_spec() -> dict[str, Any]:
    paths: dict[str, Any] = {
        "/api/v1/ops": {"get": {"summary": "List all unified Fluid operations"}},
        "/api/v1/openapi.json": {"get": {"summary": "OpenAPI 3.1 schema"}},
        "/api/v1/infras": {"get": {"summary": "List fleet infras with live telemetry"}},
        "/api/v1/stacks": {"get": {"summary": "List all declared stacks with lease & replication state"}},
        "/api/v1/stacks/{stack}": {"get": {"summary": "Inspect a single stack"}},
        "/api/v1/leases": {"get": {"summary": "List active leases across mesh"}},
        "/api/v1/peers": {"get": {"summary": "List Tailscale mesh peers"}},
        "/api/v1/replication": {"get": {"summary": "Continuous Syncthing & snapshot replication status"}},
        "/api/v1/snapshots": {"get": {"summary": "List received HTTP snapshot files and Restic state"}},
        f"{SNAPSHOT_UPLOAD_PATH}": {
            "post": {
                "summary": "Receive a Bearer-authenticated tar.zst snapshot from a peer",
                "x-fluid-token": "Authorization: Bearer <FLUID_DEPLOY_TOKEN>",
            }
        },
        "/api/v1/app-bundles": {"get": {"summary": "List local external app-bundle SHA-256 fingerprints"}},
        "/api/v1/app-bundle/{stack}": {
            "get": {
                "summary": "Download authenticated tar.gz app bundle for an external stack",
                "x-fluid-token": "Authorization: Bearer <FLUID_DEPLOY_TOKEN>",
            }
        },
        f"{BUNDLE_UPLOAD_PATH}": {
            "post": {
                "summary": "Receive an authenticated tar.gz app bundle from a peer or CI runner",
                "x-fluid-token": "Authorization: Bearer <FLUID_DEPLOY_TOKEN>",
            }
        },
        "/api/v1/external-stacks/register": {
            "post": {
                "summary": "Register or update an external stack contract and broadcast to mesh",
                "x-fluid-token": "Authorization: Bearer <FLUID_DEPLOY_TOKEN>",
            }
        },
        "/api/v1/backups": {"get": {"summary": "List local encrypted backups & config"}},
        "/api/v1/ci/contracts": {"get": {"summary": "List external CI stack contracts"}},
        "/api/v1/config/{file}": {"get": {"summary": "Read non-secret Fluid config file"}},
        "/api/v1/containers": {"get": {"summary": "List Docker containers on target infra"}},
        "/api/v1/containers/{name}/logs": {"get": {"summary": "Fetch container logs"}},
        "/api/v1/containers/{name}/{action}": {"post": {"summary": "Start, stop, or restart a container"}},
        "/api/v1/jobs": {"get": {"summary": "List recent background jobs"}},
        "/api/v1/jobs/{id}": {"get": {"summary": "Inspect job status and logs"}},
        "/api/v1/jobs/{id}/stream": {"get": {"summary": "Stream live job logs via SSE"}},
        "/api/v1/jobs/{id}/cancel": {"post": {"summary": "Cancel a queued or running job"}},
        "/api/v1/notify/status": {"get": {"summary": "Check centralized Telegram notifier status"}},
        "/api/v1/notify/feed": {"get": {"summary": "Recent UI/Telegram notification events"}},
        "/api/v1/notify/test": {"post": {"summary": "Send a test Telegram notification"}},
    }
    for op in list_operations():
        paths[f"/api/v1/ops/{op['name']}"] = {
            "post": {
                "summary": op["summary"],
                "x-fluid-group": op["group"],
                "x-fluid-cli": op["cli_usage"],
                "x-fluid-mutating": op["mutating"],
                "x-fluid-danger": op["danger"],
                "x-fluid-kind": op["kind"],
            }
        }
    return {
        "openapi": "3.1.0",
        "info": {"title": "Fluid Control Plane API", "version": __version__},
        "paths": paths,
    }


def _forward_to_peer(
    state: Any,
    peer_name: str,
    method: str,
    full_path: str,
    body: dict[str, Any] | None = None,
    token: str = "",
) -> tuple[int, dict[str, Any]]:
    bases = state.peer_bases(peer_name)
    if not bases:
        return 404, {"error": f"unknown peer infra: {peer_name}"}
    # Strip ?infra=... to prevent forwarding loops
    parsed = urllib.parse.urlparse(full_path)
    qs = urllib.parse.parse_qs(parsed.query)
    qs.pop("infra", None)
    clean_query = urllib.parse.urlencode(qs, doseq=True)
    target_path = parsed.path + (f"?{clean_query}" if clean_query else "")

    payload = json.dumps(body).encode("utf-8") if body is not None else None
    headers: dict[str, str] = {}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Fluid-Token"] = token

    last_err = "peer unreachable"
    for base in bases:
        req = urllib.request.Request(
            f"{base}{target_path}",
            data=payload,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, {"error": raw[:300]}
        except Exception as exc:
            last_err = str(exc)
            continue
    return 502, {"error": f"peer {peer_name} unreachable: {last_err}"}


# ---------------------------------------------------------------------------
# HTTP snapshot ingest (replaces SSH/rsync). Wire format: tar.zst stream.
# Auth: Authorization: Bearer <FLUID_DEPLOY_TOKEN> (or X-Fluid-Token fallback).
# Optional Restic repository per stack with keep-N retention.
# ---------------------------------------------------------------------------


def _snapshots_root(state: Any) -> Path:
    raw = (
        os.environ.get("FLUID_SNAPSHOTS_DIR")
        or os.environ.get("FLUID_SNAPSHOT_ROOT")
        or (state.cfg.get("snapshot") or {}).get("root")
        or "~/.local/share/fluid/snapshots"
    )
    return Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve()


def _align_snapshot_ownership(target: Path, root: Path) -> None:
    """Align snapshot dirs/files created by the root container with host `root` uid:gid."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    try:
        st = root.stat()
        uid, gid = st.st_uid, st.st_gid
        if uid == 0 and gid == 0:
            return
        cur = target
        while cur != root and root in cur.parents:
            try:
                if cur.is_dir():
                    os.chmod(cur, 0o755)
                os.chown(cur, uid, gid)
            except OSError:
                pass
            cur = cur.parent
        if target.is_dir():
            for walk_root, dirs, files in os.walk(target):
                wp = Path(walk_root)
                for d in dirs:
                    dp = wp / d
                    try:
                        os.chmod(dp, 0o755)
                        os.chown(dp, uid, gid)
                    except OSError:
                        pass
                for f in files:
                    fp = wp / f
                    try:
                        os.chown(fp, uid, gid)
                    except OSError:
                        pass
    except OSError:
        pass


def heal_snapshots_ownership(state: Any) -> None:
    """One-shot startup self-heal for legacy root-owned snapshot subdirs under root."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    root = _snapshots_root(state)
    if not root.is_dir():
        return
    try:
        ref = root.stat()
        if ref.st_uid == 0 and ref.st_gid == 0:
            return
        for entry in root.iterdir():
            if not entry.is_dir() or entry.name == "restic":
                continue
            try:
                if entry.stat().st_uid != ref.st_uid:
                    _align_snapshot_ownership(entry, root)
            except OSError:
                continue
    except OSError:
        pass


def _restic_exe() -> str | None:
    return os.environ.get("FLUID_RESTIC_BIN") or shutil.which("restic")


def _restic_repo(root: Path, stack: str) -> Path:
    raw = os.environ.get("FLUID_RESTIC_REPO_ROOT")
    base = Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve() if raw else root / "restic"
    return base / stack


def _restic_env(state: Any, stack: str, root: Path) -> dict[str, str] | None:
    """Build restic env with a deterministic password derived from the fleet token.

    The derived password is never logged or returned; losing the fleet token
    would require re-seeding the repo, which is acceptable (it is the same
    secret that authorizes every mesh mutation).
    """
    exe = _restic_exe()
    token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
    if not exe or not token:
        return None
    env = os.environ.copy()
    repo = _restic_repo(root, stack)
    repo.mkdir(parents=True, exist_ok=True)
    env["RESTIC_REPOSITORY"] = str(repo)
    env["RESTIC_PASSWORD"] = hashlib.sha256(
        f"fluid-snapshot-repo:{token}:{stack}".encode("utf-8")
    ).hexdigest()
    env["RESTIC_CACHE_DIR"] = str(root / "restic" / ".cache")
    return env


def _restic_err(text: str, token: str) -> str:
    if token:
        text = text.replace(token, "[REDACTED]")
    return text.strip()[-300:]


def _restic_backup(
    state: Any, stack: str, source: str, snapshot_dir: Path, keep: int
) -> dict[str, Any]:
    root = _snapshots_root(state)
    exe = _restic_exe()
    if not exe:
        return {"status": "unavailable", "reason": "restic binary not found"}
    token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
    if not token:
        return {"status": "unavailable", "reason": "fleet token missing (no repo password)"}
    env = _restic_env(state, stack, root)
    assert env is not None
    try:
        if not (Path(env["RESTIC_REPOSITORY"]) / "config").is_file():
            init = subprocess.run(
                [exe, "init"], env=env, capture_output=True, text=True, timeout=90, check=False
            )
            if init.returncode != 0 and "already" not in (init.stderr or "").lower():
                return {"status": "error", "error": _restic_err(init.stderr or init.stdout, token)}
        backup = subprocess.run(
            [
                exe, "backup",
                "--tag", f"stack={stack}",
                "--tag", f"source={source}",
                "--host", source,
                str(snapshot_dir),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if backup.returncode != 0:
            return {"status": "error", "error": _restic_err(backup.stderr or backup.stdout, token)}
        snapshot_id = ""
        for line in (backup.stdout or "").splitlines():
            if line.startswith("snapshot ") and " saved" in line:
                snapshot_id = line.split()[1][:12]
        forget_rc = 0
        if keep > 0:
            forget = subprocess.run(
                [
                    exe, "forget", "--keep-last", str(keep), "--prune",
                    "--group-by", "tags", "--tag", f"stack={stack}",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            forget_rc = forget.returncode
        return {
            "status": "ok",
            "snapshot_id": snapshot_id,
            "repository": env["RESTIC_REPOSITORY"],
            "keep_last": keep,
            "prune_rc": forget_rc,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "error", "error": _restic_err(str(exc), token)}


def _safe_header(handler: Any, name: str, *, required: bool = True) -> str:
    value = str(handler.headers.get(name) or "").strip()
    if not value:
        if required:
            raise ValueError(f"missing header: {name}")
        return ""
    if not _SAFE_NAME_RE.match(value):
        raise ValueError(f"invalid header value: {name}")
    return value


def handle_snapshot_upload(
    handler: Any, state: Any, raw_path: str, *, auth_checker: Any
) -> bool:
    """Receive a streamed snapshot file, store it, rotate, then restic backup.

    Wired from ``fluid.api.app.Handler.do_POST`` before JSON body parsing.
    Returns True when this path was handled.
    """
    parsed = urllib.parse.urlparse(raw_path)
    if parsed.path.rstrip("/") != SNAPSHOT_UPLOAD_PATH:
        return False
    if not auth_checker(handler):
        handler._send(401, {"error": "invalid token"})
        return True

    qs = urllib.parse.parse_qs(parsed.query)
    target_infra = (qs.get("infra") or [""])[0].strip()
    if target_infra and target_infra != state.identity:
        handler._send(400, {"error": f"snapshot upload must target {state.identity}"})
        return True
    try:
        global_keep = global_snapshot_keep(getattr(state, "cfg", None) or load_fluid_config())
    except ValueError as exc:
        handler._send(500, {"error": f"global snapshot.keep invalid: {exc}"})
        return True
    try:
        source = _safe_header(handler, "X-Fluid-Source")
        stack = _safe_header(handler, "X-Fluid-Stack")
        snapshot_id = _safe_header(handler, "X-Fluid-Snapshot-Id")
        filename = Path(_safe_header(handler, "X-Fluid-File")).name
        keep_raw = str(handler.headers.get("X-Fluid-Keep") or "").strip()
        requested_keep = max(0, min(100, int(keep_raw))) if keep_raw.isdigit() else global_keep
        keep = max(1, min(requested_keep, global_keep))
        try:
            length = int(handler.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            handler._send(411, {"error": "Content-Length required"})
            return True
        if length > SNAPSHOT_MAX_BYTES:
            handler._send(413, {"error": f"snapshot exceeds {SNAPSHOT_MAX_BYTES} bytes"})
            return True
    except ValueError as exc:
        handler._send(400, {"error": str(exc)})
        return True

    root = _snapshots_root(state)
    dest_dir = root / stack / source / snapshot_id
    dest = dest_dir / filename
    partial = None
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        remaining = length
        with tempfile.NamedTemporaryFile(
            dir=dest_dir, prefix=f".{filename}.", suffix=".partial", delete=False,
        ) as out:
            partial = Path(out.name)
            while remaining > 0:
                chunk = handler.rfile.read(min(SNAPSHOT_CHUNK_BYTES, remaining))
                if not chunk:
                    raise OSError("incomplete snapshot upload body")
                out.write(chunk)
                remaining -= len(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, dest)
        _align_snapshot_ownership(dest_dir, root)
    except OSError as exc:
        try:
            if partial is not None:
                partial.unlink(missing_ok=True)
        except OSError:
            pass
        handler._send(500, {"error": f"snapshot write failed: {exc}"})
        return True

    # Keep only the newest N snapshot ids for this source+stack.
    rotated: list[str] = []
    try:
        snapshots = sorted(
            (p for p in dest_dir.parent.iterdir() if p.is_dir() and not p.name.endswith(".partial")),
            reverse=True,
        )
        for old in snapshots[keep:] if keep else []:
            shutil.rmtree(old, ignore_errors=True)
            rotated.append(old.name)
    except OSError:
        pass

    restic = _restic_backup(state, stack, source, dest_dir, keep)
    if filename == "manifest.json":
        try:
            fluid_notify.send_event(
                title=f"Snapshot received: {stack}",
                body=f"{source} · id={snapshot_id} · restic={restic.get('status', 'n/a')}",
                severity="ok",
                infra=state.identity,
                op="snapshot.receive",
            )
        except Exception as exc:  # noqa: BLE001
            fluidlog.debug("snapshot receive notification failed: %s", exc)

    handler._send(
        200,
        {
            "ok": True,
            "identity": state.identity,
            "source": source,
            "stack": stack,
            "snapshot_id": snapshot_id,
            "file": filename,
            "bytes": length,
            "path": str(dest),
            "rotated": rotated,
            "restic": restic,
        },
    )
    return True


def handle_bundle_upload(
    handler: Any, state: Any, raw_path: str, *, auth_checker: Any
) -> bool:
    """Receive a Bearer/X-Fluid-Token authenticated tar.gz app bundle and extract atomically."""
    from fluid.replication.bundle import (
        BUNDLE_MAX_BYTES,
        apps_root,
        extract_bundle_tar_gz,
        is_safe_stack_name,
    )

    parsed = urllib.parse.urlparse(raw_path)
    if parsed.path.rstrip("/") != BUNDLE_UPLOAD_PATH:
        return False
    if not auth_checker(handler):
        handler._send(401, {"error": "invalid token"})
        return True

    qs = urllib.parse.parse_qs(parsed.query)
    target_infra = (qs.get("infra") or [""])[0].strip()
    if target_infra and target_infra != state.identity:
        handler._send(400, {"error": f"bundle upload must target {state.identity}"})
        return True

    try:
        stack = _safe_header(handler, "X-Fluid-Stack")
        if not is_safe_stack_name(stack):
            raise ValueError(f"invalid stack name: {stack}")
        source = _safe_header(handler, "X-Fluid-Source", required=False) or "ci"
        expected_sha = str(handler.headers.get("X-Fluid-Bundle-Sha256") or "").strip().lower()
        try:
            length = int(handler.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            handler._send(411, {"error": "Content-Length required"})
            return True
        if length > BUNDLE_MAX_BYTES:
            handler._send(413, {"error": f"bundle exceeds {BUNDLE_MAX_BYTES} bytes"})
            return True
    except ValueError as exc:
        handler._send(400, {"error": str(exc)})
        return True

    data = handler.rfile.read(length)
    if len(data) != length:
        handler._send(400, {"error": "incomplete bundle upload body"})
        return True

    dest_dir = apps_root() / stack
    try:
        sha = extract_bundle_tar_gz(data, dest_dir)
    except Exception as exc:
        handler._send(400, {"error": f"bundle extract failed: {exc}"})
        return True

    if expected_sha and sha != expected_sha:
        fluidlog.warning(
            "bundle upload sha mismatch stack=%s expected=%s got=%s",
            stack,
            expected_sha[:12],
            sha[:12],
        )

    handler._send(
        200,
        {
            "ok": True,
            "identity": state.identity,
            "source": source,
            "stack": stack,
            "sha256": sha,
            "bytes": length,
            "path": str(dest_dir),
        },
    )
    return True


def _list_snapshots(state: Any) -> dict[str, Any]:
    root = _snapshots_root(state)
    items: list[dict[str, Any]] = []
    if root.is_dir():
        for path in root.glob("*/*/*"):
            try:
                stack, source, snapshot_id = path.parts[-3:]
            except ValueError:
                continue
            if not path.is_dir() or stack in ("restic", "incoming"):
                continue
            items.append(
                {
                    "stack": stack,
                    "source": source,
                    "snapshot_id": snapshot_id,
                    "files": [
                        {"name": f.name, "size_bytes": f.stat().st_size}
                        for f in sorted(path.iterdir())
                        if f.is_file()
                    ],
                }
            )
    items.sort(key=lambda x: (x["stack"], x["source"], x["snapshot_id"]), reverse=True)
    repo_root = root / "restic"
    return {
        "identity": state.identity,
        "root": str(root),
        "count": len(items),
        "snapshots": items[:100],
        "restic": {
            "available": bool(_restic_exe()),
            "repositories": (
                sorted(p.name for p in repo_root.iterdir() if p.is_dir() and p.name != ".cache")
                if repo_root.is_dir()
                else []
            ),
        },
    }


def _list_containers() -> tuple[int, dict[str, Any]]:
    code, raw = _docker_api("GET", "/containers/json?all=1")
    if code != 200:
        return code, {"error": raw.decode("utf-8", errors="replace")[:300]}
    items = json.loads(raw.decode("utf-8", errors="replace"))
    containers = []
    for c in items:
        names = [n.lstrip("/") for n in (c.get("Names") or [])]
        labels = c.get("Labels") or {}
        containers.append(
            {
                "id": (c.get("Id") or "")[:12],
                "name": names[0] if names else (c.get("Id") or "")[:12],
                "image": c.get("Image") or "",
                "state": c.get("State") or "",
                "status": c.get("Status") or "",
                "project": labels.get("com.docker.compose.project") or "",
                "service": labels.get("com.docker.compose.service") or "",
                "created": c.get("Created") or 0,
            }
        )
    containers.sort(key=lambda x: (x["project"], x["name"]))
    return 200, {"containers": containers, "count": len(containers)}


def _list_stacks(state: Any) -> dict[str, Any]:
    stacks_map = state.stacks.get("stacks") or {}
    order = state.stacks.get("order") or list(stacks_map.keys())
    leases = state.leases_view()
    held = leases.get("held") or {}
    signals = leases.get("signals") or {}
    items = []
    seen: set[str] = set()
    for name in list(order) + [k for k in stacks_map if k not in order]:
        if name in seen or name not in stacks_map:
            continue
        seen.add(name)
        st = stacks_map[name]
        lease = held.get(name) or signals.get(name) or {}
        rep = replication_of(st, state.cfg)
        items.append(
            {
                "name": name,
                "placement": st.get("placement") or "single-writer",
                "carriers": st.get("carriers") or [],
                "backup": bool(st.get("backup", False)),
                "backup_method": (st.get("backup_spec") or {}).get("method"),
                "replication": rep,
                "holder": lease.get("holder"),
                "epoch": lease.get("epoch", 0),
                "status": lease.get("status") or ("replicated" if st.get("placement") == "replicated" else "unplaced"),
                "external": bool(st.get("external", False)),
                "public_url": st.get("public_url") or "",
            }
        )
    return {"identity": state.identity, "stacks": items, "count": len(items)}


def _list_backups(state: Any) -> dict[str, Any]:
    bak_cfg = state.cfg.get("backup") or {}
    env_dir = (os.environ.get("FLUID_BACKUPS_DIR") or "").strip()
    raw_dir = env_dir or str(bak_cfg.get("dir") or "").replace("$HOME", str(Path.home()))
    bak_dir = Path(raw_dir) if raw_dir else Path.home() / ".local" / "share" / "fluid" / "backups"
    files = []
    if bak_dir.is_dir():
        for p in sorted(bak_dir.rglob("*"), key=lambda x: x.stat().st_mtime if x.is_file() else 0, reverse=True):
            if p.is_file():
                st = p.stat()
                files.append(
                    {
                        "name": str(p.relative_to(bak_dir)),
                        "size_bytes": st.st_size,
                        "modified_at": datetime.fromtimestamp(st.st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                )
    return {
        "identity": state.identity,
        "enabled": bool(bak_cfg.get("enabled", False)),
        "interval_sec": bak_cfg.get("interval_sec"),
        "keep": bak_cfg.get("keep"),
        "gpg_enabled": bool((bak_cfg.get("gpg") or {}).get("enabled", False)),
        "rclone_enabled": bool((bak_cfg.get("rclone") or {}).get("enabled", False)),
        "dir": str(bak_dir),
        "files": files[:100],
    }


def _list_ci_contracts(state: Any) -> dict[str, Any]:
    ext_path = state.external_stacks_path
    contracts: list[dict[str, Any]] = []
    if ext_path.is_file():
        try:
            text = ext_path.read_text(encoding="utf-8")
            lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("//")]
            data = json.loads("\n".join(lines))
            raw_stacks = data.get("stacks") or data
            if isinstance(raw_stacks, dict):
                for name, meta in raw_stacks.items():
                    if isinstance(meta, dict):
                        contracts.append({"name": name, **meta})
        except Exception as exc:
            return {"identity": state.identity, "error": str(exc), "contracts": []}
    return {"identity": state.identity, "path": str(ext_path), "contracts": contracts}


def handle_get(
    handler: Any, state: Any, raw_path: str, *, auth_checker: Any = None
) -> bool:
    """Handle GET /api/v1/* requests. Returns True if handled."""
    parsed = urllib.parse.urlparse(raw_path)
    path = parsed.path.rstrip("/")
    if not path.startswith("/api/v1"):
        return False

    qs = urllib.parse.parse_qs(parsed.query)
    target_infra = (qs.get("infra") or [""])[0].strip()
    if target_infra and target_infra != state.identity:
        token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
        code, data = _forward_to_peer(state, target_infra, "GET", raw_path, token=token)
        handler._send(code, data)
        return True

    sub = path[len("/api/v1") :] or "/"

    if sub == "/ops":
        handler._send(200, {"identity": state.identity, "ops": list_operations()})
        return True

    if sub == "/openapi.json":
        handler._send(200, build_openapi_spec())
        return True

    if sub == "/notify/status":
        handler._send(200, {"identity": state.identity, **fluid_notify.notify_status()})
        return True

    if sub == "/notify/feed":
        limit = int((qs.get("limit") or ["20"])[0] or 20)
        handler._send(
            200,
            {"identity": state.identity, "events": fluid_notify.notify_feed(limit)},
        )
        return True

    if sub == "/infras":
        from concurrent.futures import ThreadPoolExecutor

        infras = state.infra.get("infras") or {}

        def _fetch(item: tuple[str, dict[str, Any]]) -> dict[str, Any]:
            name, meta = item
            is_self = name == state.identity
            is_peer = bool(meta.get("peer", True))
            node: dict[str, Any] = {
                "name": name,
                "magicdns": meta.get("magicdns"),
                "tailscale_ips": meta.get("tailscale_ips") or [],
                "os": meta.get("os", "linux"),
                "peer": is_peer,
                "role": "peer" if is_peer else "client",
                "note": meta.get("note", ""),
                "self": is_self,
            }
            if not is_peer:
                node["reachable"] = False
                return node
            if is_self:
                node["reachable"] = True
                node["metrics"] = collect_metrics(state.identity)
                return node
            for base in state.peer_bases(name):
                try:
                    with urllib.request.urlopen(f"{base}/metrics", timeout=2.5) as resp:
                        if resp.status == 200:
                            node["reachable"] = True
                            node["base_used"] = base
                            node["metrics"] = json.loads(resp.read().decode("utf-8"))
                            return node
                except Exception:
                    continue
            node["reachable"] = False
            node["error"] = "peer unreachable"
            return node

        items = list(infras.items())
        with ThreadPoolExecutor(max_workers=max(1, min(8, len(items)))) as pool:
            nodes = list(pool.map(_fetch, items))
        handler._send(200, {"identity": state.identity, "timestamp": _utc_now(), "infras": nodes})
        return True

    if sub == "/stacks":
        handler._send(200, _list_stacks(state))
        return True

    if sub.startswith("/stacks/"):
        stack_name = urllib.parse.unquote(sub[len("/stacks/") :])
        data = _list_stacks(state)
        for st in data["stacks"]:
            if st["name"] == stack_name:
                handler._send(200, {"identity": state.identity, "stack": st, "lease": state.lease_for(stack_name)})
                return True
        handler._send(404, {"error": f"stack not found: {stack_name}"})
        return True

    if sub == "/leases":
        payload = state.leases_view()
        payload["auto_enabled"] = bool(state.auto_enabled())
        handler._send(200, payload)
        return True

    if sub == "/peers":
        peers = []
        for name, meta in (state.infra.get("infras") or {}).items():
            peers.append(
                {
                    "name": name,
                    "magicdns": meta.get("magicdns"),
                    "tailscale_ips": meta.get("tailscale_ips"),
                    "base": state.peer_base(name),
                    "self": name == state.identity,
                }
            )
        handler._send(200, {"identity": state.identity, "peers": peers})
        return True

    if sub == "/replication":
        stacks = state.stacks.get("stacks") or {}
        items = [
            state.continuous_status(name)
            for name, st in stacks.items()
            if replication_of(st, state.cfg).get("mode") == "continuous"
        ]
        dev_id_file = state.continuous_status_dir() / "device-id.txt"
        syncthing_device_id = (
            dev_id_file.read_text(encoding="utf-8").strip()
            if dev_id_file.is_file()
            else None
        )
        handler._send(
            200,
            {
                "identity": state.identity,
                "syncthing_device_id": syncthing_device_id,
                "continuous": items,
                "snapshot_cfg": state.cfg.get("snapshot") or {},
            },
        )
        return True

    if sub == "/snapshots":
        handler._send(200, _list_snapshots(state))
        return True

    if sub == "/app-bundles":
        from fluid.core.paths import parse_jsonc_text
        from fluid.replication.bundle import list_local_bundles

        ext_stacks: dict[str, Any] = {}
        ext_path = state.external_stacks_path
        if ext_path.is_file():
            try:
                loaded = parse_jsonc_text(ext_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("stacks"), dict):
                    ext_stacks = loaded["stacks"]
            except Exception:
                pass
        handler._send(
            200,
            {
                "identity": state.identity,
                "bundles": list_local_bundles(),
                "external_stacks": ext_stacks,
            },
        )
        return True

    if sub.startswith("/app-bundle/"):
        from fluid.replication.bundle import apps_root, is_safe_stack_name, pack_bundle_tar_gz

        if auth_checker is not None and not auth_checker(handler):
            handler._send(401, {"error": "invalid token"})
            return True
        stack_name = urllib.parse.unquote(sub[len("/app-bundle/") :]).strip()
        if not is_safe_stack_name(stack_name):
            handler._send(400, {"error": f"invalid stack name: {stack_name}"})
            return True
        app_dir = apps_root() / stack_name
        if not app_dir.is_dir():
            handler._send(404, {"error": f"app bundle not found: {stack_name}"})
            return True
        try:
            archive, sha = pack_bundle_tar_gz(app_dir)
        except Exception as exc:
            handler._send(500, {"error": f"bundle pack failed: {exc}"})
            return True
        handler.send_response(200)
        handler.send_header("Content-Type", "application/gzip")
        handler.send_header("Content-Length", str(len(archive)))
        handler.send_header("X-Fluid-Bundle-Sha256", sha)
        handler.end_headers()
        handler.wfile.write(archive)
        return True

    if sub == "/backups":
        handler._send(200, _list_backups(state))
        return True

    if sub == "/ci/contracts":
        handler._send(200, _list_ci_contracts(state))
        return True

    if sub.startswith("/config/"):
        fname = urllib.parse.unquote(sub[len("/config/") :])
        resolver = ALLOWED_CONFIG_FILES.get(fname)
        if resolver is None:
            handler._send(404, {"error": f"config file not allowed: {fname}"})
            return True
        fpath = resolver(state)
        if not fpath.is_file():
            if fname == "external-stacks.jsonc":
                handler._send(
                    200,
                    {"identity": state.identity, "file": fname, "exists": False, "content": ""},
                )
                return True
            handler._send(404, {"error": f"file not found: {fname}"})
            return True
        handler._send(
            200,
            {
                "identity": state.identity,
                "file": fname,
                "content": fpath.read_text(encoding="utf-8"),
            },
        )
        return True

    if sub == "/containers":
        code, data = _list_containers()
        handler._send(code, {"identity": state.identity, **data})
        return True

    if sub.startswith("/containers/") and sub.endswith("/logs"):
        cname = urllib.parse.unquote(sub[len("/containers/") : -len("/logs")])
        tail = int((qs.get("tail") or ["200"])[0])
        tail = max(1, min(2000, tail))
        code, raw = _docker_api(
            "GET",
            f"/containers/{urllib.parse.quote(cname, safe='')}/logs?stdout=1&stderr=1&timestamps=1&tail={tail}",
            timeout=10.0,
        )
        if code != 200:
            handler._send(code, {"error": raw.decode("utf-8", errors="replace")[:300]})
            return True
        text = _strip_docker_log_frames(raw)
        handler._send(
            200,
            {"identity": state.identity, "container": cname, "tail": tail, "logs": text},
        )
        return True

    if sub == "/jobs":
        handler._send(200, {"identity": state.identity, "jobs": JOBS.list()})
        return True

    if sub.startswith("/jobs/") and sub.endswith("/stream"):
        job_id = sub[len("/jobs/") : -len("/stream")]
        sub_res = JOBS.subscribe(job_id)
        if sub_res is None:
            handler._send(404, {"error": f"job not found: {job_id}"})
            return True
        job, q = sub_res
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "keep-alive")
        handler.end_headers()
        try:
            while True:
                try:
                    msg = q.get(timeout=15.0)
                except queue.Empty:
                    handler.wfile.write(b": keepalive\n\n")
                    handler.wfile.flush()
                    continue
                if msg is None:
                    break
                ev = msg["event"]
                payload = json.dumps(msg["data"])
                handler.wfile.write(f"event: {ev}\ndata: {payload}\n\n".encode("utf-8"))
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            JOBS.unsubscribe(job, q)
        return True

    if sub.startswith("/jobs/"):
        job_id = sub[len("/jobs/") :]
        job = JOBS.get(job_id)
        if job is None:
            handler._send(404, {"error": f"job not found: {job_id}"})
            return True
        handler._send(200, job.to_dict(include_logs=True))
        return True

    handler._send(404, {"error": f"unknown /api/v1 route: {sub}"})
    return True


def handle_post(
    handler: Any,
    state: Any,
    raw_path: str,
    body: dict[str, Any],
    *,
    auth_checker: Any,
    on_external_register: Any = None,
) -> bool:
    """Handle POST /api/v1/* requests. Returns True if handled."""
    parsed = urllib.parse.urlparse(raw_path)
    path = parsed.path.rstrip("/")
    if not path.startswith("/api/v1"):
        return False

    if not auth_checker(handler):
        handler._send(401, {"error": "invalid token"})
        return True

    qs = urllib.parse.parse_qs(parsed.query)
    target_infra = (qs.get("infra") or [str(body.get("infra") or "")])[0].strip()
    if target_infra and target_infra != state.identity:
        token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
        code, data = _forward_to_peer(state, target_infra, "POST", raw_path, body=body, token=token)
        handler._send(code, data)
        return True

    sub = path[len("/api/v1") :] or "/"

    if sub == "/notify/test":
        res = run_operation("notify.test", {**body, "infra": state.identity})
        handler._send(200 if res.get("ok") else 400, res)
        return True

    if sub == "/external-stacks/register":
        from fluid.core.paths import parse_jsonc_text, write_external_stacks
        from fluid.replication.bundle import is_safe_stack_name

        stack_name = str(body.get("stack") or "").strip()
        if not is_safe_stack_name(stack_name):
            handler._send(400, {"error": "valid 'stack' name required"})
            return True
        carriers_raw = body.get("carriers")
        if isinstance(carriers_raw, str):
            carriers = [c.strip() for c in carriers_raw.split(",") if c.strip()]
        elif isinstance(carriers_raw, list):
            carriers = [str(c).strip() for c in carriers_raw if str(c).strip()]
        else:
            carriers = []
        if not carriers:
            handler._send(400, {"error": "'carriers' required"})
            return True
        placement = str(body.get("placement") or "single-writer").strip()
        if placement not in ("single-writer", "replicated"):
            handler._send(400, {"error": f"invalid placement: {placement}"})
            return True
        rep_mode = str(body.get("replication_mode") or ("none" if placement == "replicated" else "snapshot")).strip()
        if rep_mode not in ("none", "native", "snapshot", "continuous"):
            handler._send(400, {"error": f"invalid replication_mode: {rep_mode}"})
            return True
        rep_block: dict[str, Any]
        if rep_mode == "snapshot":
            rep_block = {
                "mode": "snapshot",
                "interval_sec": int(body.get("replication_interval_sec") or 300),
                "keep": int(body.get("replication_keep") or 2),
            }
        else:
            rep_block = {"mode": rep_mode}

        ext_path = state.external_stacks_path
        data: dict[str, Any] = {"version": 1, "stacks": {}}
        if ext_path.is_file():
            try:
                loaded = parse_jsonc_text(ext_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                pass
        entry: dict[str, Any] = {
            "description": str(body.get("description") or stack_name),
            "kind": "container",
            "placement": placement,
            "carriers": carriers,
            "compose_dir": f"$HOME/.config/fluid/apps/{stack_name}",
            "compose_file": str(body.get("compose_file") or "docker-compose.yml"),
            "project_name": str(body.get("project_name") or f"fluid-{stack_name}"),
            "health": {
                "type": "docker",
                "container": str(body.get("health_container") or stack_name),
            },
            "replication": rep_block,
            "backup": bool(body.get("backup", False)),
            "exposure": str(body.get("exposure") or "public-tunnel").strip(),
            "verify_path": str(body.get("verify_path") or "/").strip(),
            "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        host_val = str(body.get("host") or "").strip()
        if host_val:
            entry["host"] = host_val
        data.setdefault("stacks", {})[stack_name] = entry
        write_external_stacks(ext_path, data)
        state.reload_from_disk(reason="api_register")
        if callable(on_external_register):
            try:
                on_external_register()
            except Exception as exc:
                fluidlog.warning("external register broadcast failed: %s", exc)
        handler._send(200, {"ok": True, "identity": state.identity, "stack": stack_name, "entry": entry})
        return True

    if sub.startswith("/ops/"):
        op_name = urllib.parse.unquote(sub[len("/ops/") :])
        spec = get_operation(op_name)
        if spec is None:
            handler._send(404, {"error": f"unknown operation: {op_name}"})
            return True
        params = dict(body.get("params") if isinstance(body.get("params"), dict) else body)
        params.pop("infra", None)
        force_sync = bool(body.get("sync", False))
        if spec.kind == "job" and not force_sync:
            job = JOBS.submit(op_name, state.identity, params)
            handler._send(202, {"job": job.to_dict()})
            return True
        res = run_operation(op_name, params)
        handler._send(200 if res.get("ok") else 400, {"op": op_name, "infra": state.identity, **res})
        return True

    if sub.startswith("/jobs/") and sub.endswith("/cancel"):
        job_id = sub[len("/jobs/") : -len("/cancel")]
        cancelled = JOBS.cancel(job_id)
        if cancelled is None:
            handler._send(404, {"error": f"job not found: {job_id}"})
            return True
        handler._send(200, {"job": cancelled})
        return True

    if sub.startswith("/containers/"):
        rest = sub[len("/containers/") :]
        parts = rest.rsplit("/", 1)
        if len(parts) == 2 and parts[1] in ("start", "stop", "restart"):
            cname = urllib.parse.unquote(parts[0])
            action = parts[1]
            code, raw = _docker_api(
                "POST",
                f"/containers/{urllib.parse.quote(cname, safe='')}/{action}",
                timeout=30.0,
            )
            ok = code in (200, 204, 304)
            handler._send(
                200 if ok else code,
                {
                    "ok": ok,
                    "identity": state.identity,
                    "container": cname,
                    "action": action,
                    "docker_status": code,
                    "detail": raw.decode("utf-8", errors="replace")[:300] if not ok else "",
                },
            )
            return True

    handler._send(404, {"error": f"unknown /api/v1 POST route: {sub}"})
    return True
