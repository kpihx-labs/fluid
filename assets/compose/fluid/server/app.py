#!/usr/bin/env python3
"""Fluid P2P peer API — stdlib only.

Endpoints:
  GET  /health
  GET  /status/<service>
  GET  /leases
  POST /signal          {service, holder, epoch, timestamp, status}
  POST /hold            {service, holder, epoch?, status}  — local acquire/announce
  POST /release         {service, holder, epoch?}
  GET  /sync            — auto_enabled + timings
  POST /sync            {auto_enabled: bool}  — runtime override (manual vs auto)
  GET  /peers
  GET  /config
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

FULL_LINE_COMMENT = re.compile(r"^[ \t]*//")


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_jsonc(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not FULL_LINE_COMMENT.match(ln)]
    return json.loads("\n".join(lines))


def env_float(name: str, default: float) -> float:
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default


def env_int(name: str, default: int) -> int:
    v = os.environ.get(name)
    return int(v) if v not in (None, "") else default


class FluidState:
    def __init__(
        self, cfg: dict[str, Any], stacks: dict[str, Any], infra: dict[str, Any]
    ):
        self.cfg = cfg
        self.stacks = stacks
        self.infra = infra
        self.lock = threading.RLock()
        # service -> record
        self.held: dict[str, dict[str, Any]] = {}
        # service -> last push received from predecessor
        self.signals: dict[str, dict[str, Any]] = {}
        # None = use fluid.jsonc; bool = runtime override (`fluid.sh auto`)
        self.auto_override: bool | None = None
        state_dir = Path(
            os.environ.get("FLUID_STATE_DIR")
            or cfg.get("paths", {}).get("state_dir")
            or "/var/lib/fluid"
        )
        state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = state_dir / "state.json"
        self.identity = (
            os.environ.get("FLUID_IDENTITY", "").strip() or self._detect_identity()
        )
        self._load()

    def _detect_identity(self) -> str:
        # Prefer explicit infra match via hostname / env
        host = os.environ.get("HOSTNAME", "") or os.uname().nodename
        host_l = host.lower()
        for name, meta in (self.infra.get("infras") or {}).items():
            hn = str(meta.get("hostname") or name).lower()
            if host_l == hn or host_l.replace("_", "-") == hn or name in host_l:
                return name
        if "pve-debian" in host_l:
            return "node-a"
        if "ubuntu" in host_l:
            return "node-b"
        if "s25" in host_l:
            return "kpihx-s25"
        return host_l or "unknown"

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.held = data.get("held") or {}
            self.signals = data.get("signals") or {}
            if "auto_enabled" in data:
                self.auto_override = bool(data["auto_enabled"])
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        payload: dict[str, Any] = {
            "held": self.held,
            "signals": self.signals,
            "identity": self.identity,
        }
        if self.auto_override is not None:
            payload["auto_enabled"] = self.auto_override
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def auto_enabled(self) -> bool:
        if self.auto_override is not None:
            return self.auto_override
        env = os.environ.get("FLUID_AUTO_ENABLED")
        if env is not None and env != "":
            return env.strip().lower() in ("1", "true", "yes", "on")
        return bool(self.sync_cfg().get("auto_enabled", True))

    def set_auto_enabled(self, enabled: bool) -> dict[str, Any]:
        with self.lock:
            self.auto_override = bool(enabled)
            self._save()
            return self.sync_view()

    def sync_view(self) -> dict[str, Any]:
        return {
            "auto_enabled": self.auto_enabled(),
            "auto_source": (
                "runtime"
                if self.auto_override is not None
                else ("env" if os.environ.get("FLUID_AUTO_ENABLED") else "config")
            ),
            "heartbeat_sec": self.heartbeat_sec(),
            "ttl_sec": self.ttl_sec(),
            "identity": self.identity,
        }

    def leases_view(self) -> dict[str, Any]:
        with self.lock:
            held = {k: dict(v) for k, v in self.held.items()}
            signals = {}
            for k, v in self.signals.items():
                rec = dict(v)
                rec.pop("_recv_mono", None)
                signals[k] = rec
        return {"identity": self.identity, "held": held, "signals": signals}

    def sync_cfg(self) -> dict[str, Any]:
        return self.cfg.get("sync") or {}

    def api_cfg(self) -> dict[str, Any]:
        return self.cfg.get("api") or {}

    def ttl_sec(self) -> float:
        return env_float("FLUID_TTL_SEC", float(self.sync_cfg().get("ttl_sec", 45)))

    def heartbeat_sec(self) -> float:
        return env_float(
            "FLUID_HEARTBEAT_SEC", float(self.sync_cfg().get("heartbeat_sec", 15))
        )

    def http_timeout(self) -> float:
        return env_float(
            "FLUID_HTTP_TIMEOUT_SEC", float(self.api_cfg().get("http_timeout_sec", 2.0))
        )

    def peer_base(self, name: str) -> str | None:
        meta = (self.infra.get("infras") or {}).get(name) or {}
        port = env_int(
            "FLUID_LISTEN_PORT", int(self.api_cfg().get("listen_port", 7676))
        )
        magic = meta.get("magicdns")
        ips = meta.get("tailscale_ips") or []
        host = magic or (ips[0] if ips else None)
        if not host:
            return None
        return f"http://{host}:{port}"

    def carriers(self, service: str) -> list[str]:
        st = (self.stacks.get("stacks") or {}).get(service) or {}
        return list(st.get("carriers") or [])

    def placement(self, service: str) -> str:
        st = (self.stacks.get("stacks") or {}).get(service) or {}
        return str(st.get("placement") or "single-writer")

    def successor(self, service: str) -> str | None:
        carriers = self.carriers(service)
        try:
            i = carriers.index(self.identity)
        except ValueError:
            return None
        if i + 1 < len(carriers):
            return carriers[i + 1]
        return None

    def status_for(self, service: str) -> dict[str, Any]:
        with self.lock:
            if service in self.held:
                rec = dict(self.held[service])
                rec["source"] = "local"
                return rec
            sig = self.signals.get(service)
            if sig:
                age = time.time() - float(sig.get("_recv_mono", time.time()))
                fresh = age <= self.ttl_sec()
                out = dict(sig)
                out.pop("_recv_mono", None)
                out["source"] = "signal"
                out["fresh"] = fresh
                out["age_sec"] = round(age, 1)
                return out
            return {
                "service": service,
                "holder": None,
                "epoch": 0,
                "timestamp": None,
                "status": "absent",
                "source": "none",
            }

    def apply_signal(self, body: dict[str, Any]) -> dict[str, Any]:
        service = body.get("service") or body.get("stack")
        if not service:
            raise ValueError("service required")
        with self.lock:
            rec = {
                "service": service,
                "holder": body.get("holder"),
                "epoch": int(body.get("epoch") or 0),
                "timestamp": body.get("timestamp") or utc_now(),
                "status": body.get("status") or "running",
                "_recv_mono": time.time(),
            }
            self.signals[service] = rec
            self._save()
            out = dict(rec)
            out.pop("_recv_mono", None)
            return out

    def hold(
        self, service: str, holder: str, epoch: int | None, status: str
    ) -> dict[str, Any]:
        with self.lock:
            current = self.held.get(service) or self.signals.get(service)
            cur_epoch = int((current or {}).get("epoch") or 0)
            if epoch is None:
                new_epoch = cur_epoch + 1 if current else 1
            else:
                new_epoch = int(epoch)
                if (
                    current
                    and holder != (current.get("holder"))
                    and new_epoch <= cur_epoch
                ):
                    raise PermissionError(
                        f"stale epoch {new_epoch} <= {cur_epoch} held by {current.get('holder')}"
                    )
            rec = {
                "service": service,
                "holder": holder,
                "epoch": new_epoch,
                "timestamp": utc_now(),
                "status": status,
            }
            self.held[service] = rec
            # Clear conflicting signal from old holder if any
            self.signals.pop(service, None)
            self._save()
            return dict(rec)

    def release(self, service: str, holder: str) -> dict[str, Any]:
        with self.lock:
            cur = self.held.get(service)
            if cur and cur.get("holder") not in (None, holder):
                raise PermissionError(f"not holder (is {cur.get('holder')})")
            self.held.pop(service, None)
            self._save()
            return {"service": service, "status": "released", "holder": holder}


STATE: FluidState | None = None


def http_json(
    url: str, method: str = "GET", body: dict | None = None, timeout: float = 2.0
) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def push_loop() -> None:
    assert STATE is not None
    while True:
        try:
            timeout = STATE.http_timeout()
            with STATE.lock:
                held_items = list(STATE.held.items())
            for service, rec in held_items:
                succ = STATE.successor(service)
                if not succ:
                    continue
                base = STATE.peer_base(succ)
                if not base:
                    continue
                payload = {
                    "service": service,
                    "holder": rec.get("holder"),
                    "epoch": rec.get("epoch"),
                    "timestamp": utc_now(),
                    "status": rec.get("status") or "running",
                }
                try:
                    http_json(
                        f"{base}/signal", method="POST", body=payload, timeout=timeout
                    )
                except (
                    urllib.error.URLError,
                    TimeoutError,
                    json.JSONDecodeError,
                    OSError,
                ):
                    pass
            with STATE.lock:
                for rec in STATE.held.values():
                    if rec.get("holder") == STATE.identity:
                        rec["timestamp"] = utc_now()
                STATE._save()
        except (OSError, RuntimeError, ValueError):
            pass
        time.sleep(max(1.0, STATE.heartbeat_sec()))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        assert STATE is not None
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/health":
            self._send(
                200,
                {
                    "ok": True,
                    "identity": STATE.identity,
                    "heartbeat_sec": STATE.heartbeat_sec(),
                    "ttl_sec": STATE.ttl_sec(),
                },
            )
            return
        if path == "/config":
            self._send(
                200,
                {
                    "identity": STATE.identity,
                    "api": STATE.api_cfg(),
                    "sync": STATE.sync_view(),
                    "ui": STATE.cfg.get("ui"),
                },
            )
            return
        if path == "/sync":
            self._send(200, STATE.sync_view())
            return
        if path == "/leases":
            self._send(200, STATE.leases_view())
            return
        if path == "/peers":
            peers = []
            for name, meta in (STATE.infra.get("infras") or {}).items():
                peers.append(
                    {
                        "name": name,
                        "magicdns": meta.get("magicdns"),
                        "tailscale_ips": meta.get("tailscale_ips"),
                        "base": STATE.peer_base(name),
                        "self": name == STATE.identity,
                    }
                )
            self._send(200, {"identity": STATE.identity, "peers": peers})
            return
        if path.startswith("/status/"):
            service = path[len("/status/") :]
            if not service:
                self._send(400, {"error": "service required"})
                return
            self._send(200, STATE.status_for(service))
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        assert STATE is not None
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            body = self._read_json()
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return
        try:
            if path == "/sync":
                if "auto_enabled" not in body:
                    self._send(400, {"error": "auto_enabled required"})
                    return
                self._send(200, STATE.set_auto_enabled(bool(body["auto_enabled"])))
                return
            if path == "/signal":
                self._send(200, STATE.apply_signal(body))
                return
            if path == "/hold":
                service = body.get("service") or body.get("stack")
                holder = body.get("holder") or STATE.identity
                epoch = body.get("epoch")
                status = body.get("status") or "running"
                if not service:
                    self._send(400, {"error": "service required"})
                    return
                self._send(
                    200,
                    STATE.hold(
                        service, holder, epoch if epoch is not None else None, status
                    ),
                )
                return
            if path == "/release":
                service = body.get("service") or body.get("stack")
                holder = body.get("holder") or STATE.identity
                force = bool(body.get("force"))
                if not service:
                    self._send(400, {"error": "service required"})
                    return
                if force:
                    with STATE.lock:
                        STATE.held.pop(service, None)
                        STATE.signals.pop(service, None)
                        STATE._save()
                    self._send(
                        200,
                        {
                            "service": service,
                            "status": "released",
                            "holder": holder,
                            "force": True,
                        },
                    )
                    return
                self._send(200, STATE.release(service, holder))
                return
        except PermissionError as e:
            self._send(409, {"error": str(e)})
            return
        except ValueError as e:
            self._send(400, {"error": str(e)})
            return
        self._send(404, {"error": "not found"})


def main() -> None:
    global STATE
    cfg_path = Path(os.environ.get("FLUID_CONFIG", "/config/fluid.jsonc"))
    stacks_path = Path(os.environ.get("FLUID_STACKS", "/config/stacks.jsonc"))
    infra_path = Path(os.environ.get("FLUID_INFRA", "/config/infra.json"))
    cfg = parse_jsonc(cfg_path) if cfg_path.exists() else {}
    stacks = parse_jsonc(stacks_path) if stacks_path.exists() else {"stacks": {}}
    if infra_path.suffix == ".jsonc":
        infra = parse_jsonc(infra_path)
    else:
        infra = (
            json.loads(infra_path.read_text(encoding="utf-8"))
            if infra_path.exists()
            else {"infras": {}}
        )

    STATE = FluidState(cfg, stacks, infra)
    host = (
        os.environ.get("FLUID_LISTEN_HOST")
        or (cfg.get("api") or {}).get("listen_host")
        or "0.0.0.0"
    )
    port = env_int(
        "FLUID_LISTEN_PORT", int((cfg.get("api") or {}).get("listen_port") or 7676)
    )

    threading.Thread(target=push_loop, name="fluid-push", daemon=True).start()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"fluid api identity={STATE.identity} listen={host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
