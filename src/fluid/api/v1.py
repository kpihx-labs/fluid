"""Fluid unified Control Plane API v1 — stdlib only.

Mounted under `/api/v1/*` by `fluid.api.app`.
Provides:
- Operations catalog & OpenAPI 3.1 schema (`GET /api/v1/ops`, `GET /api/v1/openapi.json`)
- Unified sync/async execution (`POST /api/v1/ops/{name}`)
- Background Job manager with live SSE log streaming (`GET /api/v1/jobs`, `/jobs/{id}`, `/jobs/{id}/stream`, `POST /jobs/{id}/cancel`)
- Fleet telemetry & state (`GET /api/v1/infras`, `/stacks`, `/stacks/{s}`, `/leases`, `/peers`, `/replication`, `/backups`, `/ci/contracts`, `/config/{file}`)
- Docker container inspection, logs & lifecycle (`GET /api/v1/containers`, `/containers/{name}/logs`, `POST /api/v1/containers/{name}/{start,stop,restart}`)
- Centralized Telegram notifier (`GET /api/v1/notify/status`, `POST /api/v1/notify/test`)
- Transparent multi-infra forwarding via `?infra=<peer>` over Tailscale
"""

from __future__ import annotations

import http.client
import json
import os
import queue
import socket
import threading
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
from fluid.core import notify as fluid_notify
from fluid.core.paths import ROOT, load_all_stacks, load_fluid_config
from fluid.ops.registry import OPERATIONS, get_operation, list_operations, run_operation
from fluid.ops.window import replication_of

DOCKER_SOCK = "/var/run/docker.sock"
MAX_JOBS_RETAINED = 100
MAX_LOG_LINES_PER_JOB = 2000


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


def handle_get(handler: Any, state: Any, raw_path: str) -> bool:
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

    if sub == "/infras":
        from concurrent.futures import ThreadPoolExecutor

        infras = state.infra.get("infras") or {}

        def _fetch(item: tuple[str, dict[str, Any]]) -> dict[str, Any]:
            name, meta = item
            is_self = name == state.identity
            node: dict[str, Any] = {
                "name": name,
                "magicdns": meta.get("magicdns"),
                "tailscale_ips": meta.get("tailscale_ips") or [],
                "self": is_self,
            }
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
