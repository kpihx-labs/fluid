#!/usr/bin/env python3
"""Fluid P2P peer API — stdlib only.

Hot-reloads stacks/infra/fluid.jsonc via mtime poll; chains reload to K successors.
Deploy endpoint (auto_enabled guard) runs host git sync + optional carry.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from window import replication_of, successor_window_k, successors_of

FULL_LINE_COMMENT = re.compile(r"^[ \t]*//")
CONFIG_RELOAD_SERVICE = "__config__"
MAX_BODY = 1_000_000
STARTING_TTL_SEC = 180  # lease status=starting older than this → treat as stale


class ConflictError(PermissionError):
    """HTTP 409 — fencing / epoch conflict."""

    def __init__(self, message: str, *, current_epoch: int = 0):
        super().__init__(message)
        self.current_epoch = current_epoch


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_jsonc(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not FULL_LINE_COMMENT.match(ln)]
    return json.loads("\n".join(lines))


def load_json_file(path: Path) -> dict[str, Any]:
    if path.suffix == ".jsonc":
        return parse_jsonc(path)
    return json.loads(path.read_text(encoding="utf-8"))


def env_float(name: str, default: float) -> float:
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default


def env_int(name: str, default: int) -> int:
    v = os.environ.get(name)
    return int(v) if v not in (None, "") else default


def file_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


class FluidState:
    def __init__(
        self,
        cfg: dict[str, Any],
        stacks: dict[str, Any],
        infra: dict[str, Any],
        *,
        cfg_path: Path,
        stacks_path: Path,
        infra_path: Path,
    ):
        self.cfg = cfg
        self.stacks = stacks
        self.infra = infra
        self.cfg_path = cfg_path
        self.stacks_path = stacks_path
        self.infra_path = infra_path
        self._mtimes = {
            "cfg": file_mtime(cfg_path),
            "stacks": file_mtime(stacks_path),
            "infra": file_mtime(infra_path),
        }
        self.lock = threading.RLock()
        self.held: dict[str, dict[str, Any]] = {}
        self._held_mono: dict[str, float] = {}
        self.signals: dict[str, dict[str, Any]] = {}
        # Monotonic fencing high-water per stack (never decreases)
        self.max_epoch: dict[str, int] = {}
        self.auto_override: bool | None = None
        self.reload_generation = 0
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
            raw_max = data.get("max_epoch") or {}
            self.max_epoch = {str(k): int(v) for k, v in raw_max.items()}
            # Raise max_epoch to at least any persisted held/signal epoch
            for k, rec in {**self.signals, **self.held}.items():
                ev = int((rec or {}).get("epoch") or 0)
                if ev > self.max_epoch.get(k, 0):
                    self.max_epoch[k] = ev
            now = time.time()
            self._held_mono = {k: now for k in self.held}
            if "auto_enabled" in data:
                self.auto_override = bool(data["auto_enabled"])
            self.reload_generation = int(data.get("reload_generation") or 0)
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        payload: dict[str, Any] = {
            "held": self.held,
            "signals": self.signals,
            "max_epoch": self.max_epoch,
            "identity": self.identity,
            "reload_generation": self.reload_generation,
        }
        if self.auto_override is not None:
            payload["auto_enabled"] = self.auto_override
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def _bump_max_epoch(self, service: str, epoch: int) -> int:
        cur = int(self.max_epoch.get(service) or 0)
        if epoch > cur:
            self.max_epoch[service] = int(epoch)
            return int(epoch)
        return cur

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

    def window_k(self) -> int:
        return env_int(
            "FLUID_SUCCESSOR_WINDOW_K",
            successor_window_k(self.cfg),
        )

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
            "reload_poll_sec": self.reload_poll_sec(),
            "reload_generation": self.reload_generation,
            "successor_window_k": self.window_k(),
            "auto_adopt": self.auto_adopt(),
            "identity": self.identity,
        }

    def auto_adopt(self) -> bool:
        env = os.environ.get("FLUID_AUTO_ADOPT")
        if env is not None and env != "":
            return env.strip().lower() in ("1", "true", "yes", "on")
        return bool(self.sync_cfg().get("auto_adopt", False))

    def leases_view(self) -> dict[str, Any]:
        with self.lock:
            held = {k: dict(v) for k, v in self.held.items()}
            signals = {}
            for k, v in self.signals.items():
                rec = dict(v)
                rec.pop("_recv_mono", None)
                signals[k] = rec
            max_epoch = dict(self.max_epoch)
        return {
            "identity": self.identity,
            "held": held,
            "signals": signals,
            "max_epoch": max_epoch,
        }

    def sync_cfg(self) -> dict[str, Any]:
        return self.cfg.get("sync") or {}

    def api_cfg(self) -> dict[str, Any]:
        return self.cfg.get("api") or {}

    def deploy_cfg(self) -> dict[str, Any]:
        return self.cfg.get("deploy") or {}

    def ttl_sec(self) -> float:
        return env_float("FLUID_TTL_SEC", float(self.sync_cfg().get("ttl_sec", 45)))

    def heartbeat_sec(self) -> float:
        return env_float(
            "FLUID_HEARTBEAT_SEC", float(self.sync_cfg().get("heartbeat_sec", 15))
        )

    def reload_poll_sec(self) -> float:
        return env_float(
            "FLUID_RELOAD_POLL_SEC",
            float(self.sync_cfg().get("reload_poll_sec", 2)),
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

    def all_peer_names(self) -> list[str]:
        return list((self.infra.get("infras") or {}).keys())

    def carriers(self, service: str) -> list[str]:
        st = (self.stacks.get("stacks") or {}).get(service) or {}
        return list(st.get("carriers") or [])

    def placement(self, service: str) -> str:
        st = (self.stacks.get("stacks") or {}).get(service) or {}
        return str(st.get("placement") or "single-writer")

    def successors(self, service: str = "fluid", *, of: str | None = None) -> list[str]:
        """Next K carriers after `of` (default: self.identity)."""
        return successors_of(
            self.carriers(service), of or self.identity, self.window_k()
        )

    def successor(self, service: str = "fluid") -> str | None:
        succs = self.successors(service)
        return succs[0] if succs else None

    def reload_from_disk(self, *, reason: str = "mtime") -> dict[str, Any]:
        """Re-read config files under lock. Returns summary."""
        with self.lock:
            try:
                cfg = (
                    load_json_file(self.cfg_path)
                    if self.cfg_path.exists()
                    else self.cfg
                )
                stacks = (
                    load_json_file(self.stacks_path)
                    if self.stacks_path.exists()
                    else self.stacks
                )
                infra = (
                    load_json_file(self.infra_path)
                    if self.infra_path.exists()
                    else self.infra
                )
            except (OSError, json.JSONDecodeError) as e:
                return {"ok": False, "error": str(e), "reason": reason}

            self.cfg = cfg
            self.stacks = stacks
            self.infra = infra
            self._mtimes = {
                "cfg": file_mtime(self.cfg_path),
                "stacks": file_mtime(self.stacks_path),
                "infra": file_mtime(self.infra_path),
            }
            # Re-detect only if identity empty/unknown
            if not self.identity or self.identity == "unknown":
                self.identity = self._detect_identity()
            self.reload_generation += 1
            self._save()
            gen = self.reload_generation
        print(
            f"fluid reload ok gen={gen} reason={reason} identity={self.identity}",
            flush=True,
        )
        return {
            "ok": True,
            "reason": reason,
            "reload_generation": gen,
            "identity": self.identity,
        }

    def poll_disk_changed(self) -> bool:
        return (
            file_mtime(self.cfg_path) != self._mtimes["cfg"]
            or file_mtime(self.stacks_path) != self._mtimes["stacks"]
            or file_mtime(self.infra_path) != self._mtimes["infra"]
        )

    def continuous_status_dir(self) -> Path:
        c = self.cfg.get("continuous") or {}
        raw = (
            os.environ.get("FLUID_CONTINUOUS_STATUS_DIR")
            or c.get("status_dir")
            or str(self.state_path.parent / "continuous")
        )
        # Inside container, prefer bind at /var/lib/fluid/continuous
        p = Path(
            os.path.expandvars(raw.replace("$HOME", os.environ.get("HOME", "/root")))
        )
        alt = self.state_path.parent / "continuous"
        if not p.exists() and alt.exists():
            return alt
        return p

    def continuous_status(self, service: str) -> dict[str, Any]:
        st = (self.stacks.get("stacks") or {}).get(service) or {}
        rep = replication_of(st)
        if rep["mode"] != "continuous":
            return {
                "stack": service,
                "ok": False,
                "error": "not_continuous",
                "replication": rep,
            }
        path = self.continuous_status_dir() / f"{service}.json"
        if not path.exists():
            return {
                "stack": service,
                "ok": False,
                "error": "no_status",
                "mode": "continuous",
                "data_path": rep.get("data_path"),
                "interval_sec": rep.get("interval_sec"),
                "successors": self.successors(service),
                "latency_sec": {},
                "hint": "run continuous-sync.sh apply|status on the holder",
            }
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return {"stack": service, "ok": False, "error": str(e)}
        data["ok"] = True
        data["stack"] = service
        data.setdefault("latency_sec", {})
        data.setdefault("successors", self.successors(service))
        return data

    def status_for(self, service: str) -> dict[str, Any]:
        k = self.window_k()
        with self.lock:
            if service in self.held:
                rec = dict(self.held[service])
                rec["source"] = "local"
                holder = rec.get("holder") or self.identity
                rec["successor_window_k"] = k
                rec["successors"] = successors_of(self.carriers(service), holder, k)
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
                holder = out.get("holder")
                out["successor_window_k"] = k
                out["successors"] = (
                    successors_of(self.carriers(service), holder, k) if holder else []
                )
                return out
            return {
                "service": service,
                "holder": None,
                "epoch": 0,
                "timestamp": None,
                "status": "absent",
                "source": "none",
                "successor_window_k": k,
                "successors": [],
            }

    def lease_for(self, service: str) -> dict[str, Any]:
        """Authoritative lease view for fencing (includes persisted max_epoch)."""
        with self.lock:
            max_ep = int(self.max_epoch.get(service) or 0)
            if service in self.held:
                rec = dict(self.held[service])
                if rec.get("status") == "starting":
                    age = time.time() - self._held_mono.get(service, time.time())
                    if age > STARTING_TTL_SEC:
                        self.held.pop(service, None)
                        self._save()
                        return {
                            "service": service,
                            "holder": None,
                            "epoch": int(rec.get("epoch") or 0),
                            "max_epoch": max_ep,
                            "status": "absent",
                            "source": "expired_starting",
                            "stale_starting": True,
                        }
                rec["source"] = "local"
                rec["max_epoch"] = max(max_ep, int(rec.get("epoch") or 0))
                return rec
            sig = self.signals.get(service)
            if sig:
                age = time.time() - float(sig.get("_recv_mono", time.time()))
                out = dict(sig)
                out.pop("_recv_mono", None)
                out["source"] = "signal"
                out["fresh"] = age <= self.ttl_sec()
                out["age_sec"] = round(age, 1)
                out["max_epoch"] = max(max_ep, int(out.get("epoch") or 0))
                return out
            return {
                "service": service,
                "holder": None,
                "epoch": 0,
                "max_epoch": max_ep,
                "status": "absent",
                "source": "none",
            }

    def apply_signal(self, body: dict[str, Any]) -> dict[str, Any]:
        service = body.get("service") or body.get("stack")
        if not service:
            raise ValueError("service required")
        status = body.get("status") or "running"
        recipients = body.get("recipients") or body.get("to")
        if isinstance(recipients, str):
            recipients = [recipients]
        if recipients is not None and not isinstance(recipients, list):
            raise ValueError("recipients must be a list")
        incoming_epoch = int(body.get("epoch") or 0)

        # Config reload chain (existing push channel)
        if service == CONFIG_RELOAD_SERVICE or status == "config_reload":
            with self.lock:
                local_gen = self.reload_generation
            if incoming_epoch and incoming_epoch <= local_gen:
                return {
                    "service": CONFIG_RELOAD_SERVICE,
                    "status": "skip",
                    "reload_generation": local_gen,
                }
            result = self.reload_from_disk(reason="peer_signal")
            notify_successor_reload(origin=body.get("holder") or self.identity)
            return {**result, "status": "reloaded"}

        with self.lock:
            max_ep = int(self.max_epoch.get(service) or 0)
            # Refuse any heartbeat strictly below fencing high-water
            if incoming_epoch < max_ep:
                raise ConflictError(
                    f"stale signal epoch {incoming_epoch} < max_epoch {max_ep}",
                    current_epoch=max_ep,
                )
            if service in self.held:
                local = self.held[service]
                local_ep = int(local.get("epoch") or 0)
                if incoming_epoch < local_ep:
                    raise ConflictError(
                        f"local hold epoch {local_ep} > signal {incoming_epoch}",
                        current_epoch=local_ep,
                    )
                if (
                    local.get("holder") != body.get("holder")
                    and incoming_epoch <= local_ep
                ):
                    raise ConflictError(
                        "signal rejected: local hold active",
                        current_epoch=local_ep,
                    )
                # Higher epoch from peer → we are fenced out (lease drop; compose step-down is ops)
                if incoming_epoch > local_ep:
                    self.held.pop(service, None)
                    self._held_mono.pop(service, None)

            rec = {
                "service": service,
                "holder": body.get("holder"),
                "epoch": incoming_epoch,
                "timestamp": body.get("timestamp") or utc_now(),
                "status": status,
                "recipients": list(recipients) if recipients else None,
                "_recv_mono": time.time(),
            }
            if not rec["recipients"]:
                rec.pop("recipients")
            self._bump_max_epoch(service, incoming_epoch)
            self.signals[service] = rec
            self._save()
            out = dict(rec)
            out.pop("_recv_mono", None)
            out["max_epoch"] = int(self.max_epoch.get(service) or 0)

        fanout = []
        if recipients and body.get("fanout", False):
            fanout = signal_fanout(
                service=service,
                holder=body.get("holder") or self.identity,
                epoch=incoming_epoch,
                status=status,
                recipients=[r for r in recipients if r != self.identity],
                origin=self.identity,
            )
            out["fanout"] = fanout
        return out

    def hold(
        self, service: str, holder: str, epoch: int | None, status: str
    ) -> dict[str, Any]:
        """Acquire/refresh lease against persisted max_epoch (fencing).

        - Same-holder refresh: epoch == current held epoch (starting→running).
        - Acquire/takeover: epoch must be strictly > max_epoch (normally max+1;
          higher allowed when client observed a greater mesh max_epoch).
        """
        with self.lock:
            max_ep = int(self.max_epoch.get(service) or 0)
            held = self.held.get(service)
            cur_holder = (held or {}).get("holder")
            cur_epoch = int((held or {}).get("epoch") or 0)

            if epoch is None:
                if held and cur_holder == holder and cur_epoch > 0:
                    new_epoch = cur_epoch  # refresh
                else:
                    new_epoch = max_ep + 1
            else:
                new_epoch = int(epoch)

            is_refresh = (
                held is not None
                and cur_holder == holder
                and new_epoch == cur_epoch
                and cur_epoch > 0
            )
            if not is_refresh:
                if new_epoch <= max_ep:
                    raise ConflictError(
                        f"fencing: epoch must be > max_epoch "
                        f"(got {new_epoch}, max_epoch={max_ep})",
                        current_epoch=max_ep,
                    )

            rec = {
                "service": service,
                "holder": holder,
                "epoch": new_epoch,
                "timestamp": utc_now(),
                "status": status,
            }
            self.held[service] = rec
            self._held_mono[service] = time.time()
            self._bump_max_epoch(service, new_epoch)
            self.signals.pop(service, None)
            self._save()
            out = dict(rec)
            out["max_epoch"] = int(self.max_epoch.get(service) or 0)
            return out

    def release(self, service: str, holder: str) -> dict[str, Any]:
        with self.lock:
            cur = self.held.get(service)
            if cur and cur.get("holder") not in (None, holder):
                raise PermissionError(f"not holder (is {cur.get('holder')})")
            self.held.pop(service, None)
            self._held_mono.pop(service, None)
            self._save()
            return {"service": service, "status": "released", "holder": holder}


STATE: FluidState | None = None


def http_json(
    url: str, method: str = "GET", body: dict | None = None, timeout: float = 2.0
) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    token = ""
    if STATE is not None:
        token = expected_api_token()
    else:
        token = (os.environ.get("FLUID_DEPLOY_TOKEN") or "").strip()
    if token:
        headers["X-Fluid-Token"] = token
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def signal_fanout(
    *,
    service: str,
    holder: str,
    epoch: int,
    status: str,
    recipients: list[str],
    origin: str,
) -> list[dict[str, Any]]:
    """POST /signal to each recipient (no nested fanout)."""
    assert STATE is not None
    timeout = STATE.http_timeout()
    results: list[dict[str, Any]] = []
    payload = {
        "service": service,
        "holder": holder,
        "epoch": epoch,
        "timestamp": utc_now(),
        "status": status,
        "recipients": list(recipients),
        "fanout": False,
    }
    for peer in recipients:
        if peer == origin:
            continue
        base = STATE.peer_base(peer)
        if not base:
            results.append({"peer": peer, "ok": False, "error": "no_base"})
            continue
        try:
            http_json(f"{base}/signal", method="POST", body=payload, timeout=timeout)
            results.append({"peer": peer, "ok": True})
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            OSError,
        ) as e:
            results.append({"peer": peer, "ok": False, "error": str(e)})
    return results


def notify_successor_reload(*, origin: str) -> None:
    """Push config-reload to the K-window of fluid carriers."""
    assert STATE is not None
    succs = [s for s in STATE.successors("fluid") if s != origin]
    if not succs:
        return
    payload_base = {
        "service": CONFIG_RELOAD_SERVICE,
        "holder": STATE.identity,
        "epoch": STATE.reload_generation,
        "timestamp": utc_now(),
        "status": "config_reload",
        "recipients": succs,
    }
    for succ in succs:
        base = STATE.peer_base(succ)
        if not base:
            continue
        try:
            http_json(
                f"{base}/signal",
                method="POST",
                body=payload_base,
                timeout=STATE.http_timeout(),
            )
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            OSError,
        ) as e:
            print(f"fluid reload notify {succ} failed: {e}", flush=True)


def push_loop() -> None:
    assert STATE is not None
    while True:
        try:
            with STATE.lock:
                held_items = list(STATE.held.items())
            for service, rec in held_items:
                if service == CONFIG_RELOAD_SERVICE:
                    continue
                holder = rec.get("holder") or STATE.identity
                succs = STATE.successors(service, of=holder)
                if not succs:
                    continue
                signal_fanout(
                    service=service,
                    holder=holder,
                    epoch=int(rec.get("epoch") or 0),
                    status=rec.get("status") or "running",
                    recipients=succs,
                    origin=STATE.identity,
                )
            with STATE.lock:
                for rec in STATE.held.values():
                    if rec.get("holder") == STATE.identity:
                        rec["timestamp"] = utc_now()
                STATE._save()
        except (OSError, RuntimeError, ValueError):
            pass
        time.sleep(max(1.0, STATE.heartbeat_sec()))


def reload_watch_loop() -> None:
    assert STATE is not None
    while True:
        try:
            if STATE.poll_disk_changed():
                STATE.reload_from_disk(reason="mtime")
                notify_successor_reload(origin=STATE.identity)
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as e:
            print(f"fluid reload watch error: {e}", flush=True)
        time.sleep(max(0.5, STATE.reload_poll_sec()))


def run_git_sync() -> dict[str, Any]:
    agents = Path(
        os.environ.get("FLUID_AGENTS_DIR")
        or (STATE.deploy_cfg().get("agents_dir") if STATE else None)
        or "/agents"
    )
    if not agents.is_dir():
        return {"ok": False, "error": f"agents dir missing: {agents}"}
    steps = []
    try:
        r1 = subprocess.run(
            ["git", "-C", str(agents), "pull", "--ff-only"],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        steps.append(
            {
                "cmd": "git pull",
                "rc": r1.returncode,
                "out": (r1.stdout or "")[-500:],
                "err": (r1.stderr or "")[-500:],
            }
        )
        r2 = subprocess.run(
            [
                "git",
                "-C",
                str(agents),
                "submodule",
                "update",
                "--init",
                "skills/fluid",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        steps.append(
            {
                "cmd": "submodule update",
                "rc": r2.returncode,
                "out": (r2.stdout or "")[-500:],
                "err": (r2.stderr or "")[-500:],
            }
        )
        ok = r1.returncode == 0 and r2.returncode == 0
        return {"ok": ok, "agents": str(agents), "steps": steps}
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": str(e), "steps": steps}


def run_carry_stacks(stacks: list[str]) -> list[dict[str, Any]]:
    skill = Path(
        os.environ.get("FLUID_SKILL_DIR")
        or (Path(os.environ.get("FLUID_AGENTS_DIR", "/agents")) / "skills" / "fluid")
    )
    script = skill / "scripts" / "fluid.sh"
    results = []
    if not script.is_file():
        # Fallback: only reload happened
        return [{"stack": s, "ok": False, "error": f"missing {script}"} for s in stacks]
    for stack in stacks:
        try:
            r = subprocess.run(
                ["bash", str(script), "force-carry", stack],
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
                env={**os.environ},
            )
            results.append(
                {
                    "stack": stack,
                    "ok": r.returncode == 0,
                    "rc": r.returncode,
                    "out": (r.stdout or "")[-800:],
                    "err": (r.stderr or "")[-400:],
                }
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            results.append({"stack": stack, "ok": False, "error": str(e)})
    return results


def handle_deploy(body: dict[str, Any]) -> dict[str, Any]:
    assert STATE is not None
    if not STATE.auto_enabled():
        raise PermissionError("auto_enabled=false — refuse remote deploy (manual mode)")
    stacks = body.get("stacks") or STATE.deploy_cfg().get("default_stacks") or ["fluid"]
    if isinstance(stacks, str):
        stacks = [stacks]
    do_git = body.get("git_sync", True)
    do_carry = body.get("carry", True)
    out: dict[str, Any] = {"identity": STATE.identity, "auto_enabled": True}
    if do_git:
        out["git"] = run_git_sync()
    git_ok = (not do_git) or bool((out.get("git") or {}).get("ok", False))
    if do_git and not git_ok:
        print(
            f"fluid deploy REFUSED carry: git_sync failed identity={STATE.identity} "
            f"detail={out.get('git')}",
            flush=True,
        )
    out["reload"] = STATE.reload_from_disk(reason="deploy")
    notify_successor_reload(origin=STATE.identity)
    if do_carry and git_ok:
        out["carry"] = run_carry_stacks(list(stacks))
    elif do_carry and not git_ok:
        out["carry"] = {
            "skipped": True,
            "reason": "git_sync_failed — force-carry not run",
        }
        out["error"] = "git_sync_failed"
    out["ok"] = bool(out.get("reload", {}).get("ok", True)) and git_ok
    return out


def expected_api_token() -> str:
    """Shared secret — must be non-empty (env overrides fluid.jsonc deploy.token)."""
    env = os.environ.get("FLUID_DEPLOY_TOKEN")
    if env is not None and env.strip() != "":
        return env.strip()
    tok = (STATE.deploy_cfg().get("token") if STATE else None) or ""
    return str(tok).strip()


def check_token(handler: BaseHTTPRequestHandler) -> bool:
    expected = expected_api_token()
    if not expected:
        return False  # refuse mutations until token is configured
    got = handler.headers.get("X-Fluid-Token") or ""
    return got == expected and got != ""


def require_mutation_auth(handler: BaseHTTPRequestHandler) -> bool:
    """All mutating endpoints require a valid shared token (401 if missing/wrong)."""
    return check_token(handler)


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
        if length > MAX_BODY:
            raise ValueError("body too large")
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
                    "reload_generation": STATE.reload_generation,
                    "auto_enabled": STATE.auto_enabled(),
                    "successor_window_k": STATE.window_k(),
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
                    "snapshot": STATE.cfg.get("snapshot"),
                    "ui": STATE.cfg.get("ui"),
                    "deploy": {
                        k: v
                        for k, v in (STATE.deploy_cfg() or {}).items()
                        if k != "token"
                    },
                },
            )
            return
        if path == "/sync":
            self._send(200, STATE.sync_view())
            return
        if path == "/leases":
            self._send(200, STATE.leases_view())
            return
        if path.startswith("/leases/"):
            service = path[len("/leases/") :]
            if not service:
                self._send(400, {"error": "service required"})
                return
            self._send(200, STATE.lease_for(service))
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
        if path.startswith("/continuous/"):
            service = path[len("/continuous/") :]
            if not service:
                self._send(400, {"error": "service required"})
                return
            self._send(200, STATE.continuous_status(service))
            return
        if path == "/continuous":
            stacks = STATE.stacks.get("stacks") or {}
            items = []
            for name, st in stacks.items():
                if replication_of(st).get("mode") == "continuous":
                    items.append(STATE.continuous_status(name))
            self._send(
                200,
                {
                    "identity": STATE.identity,
                    "stacks": items,
                },
            )
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        assert STATE is not None
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            body = self._read_json()
        except (json.JSONDecodeError, ValueError) as e:
            self._send(400, {"error": str(e)})
            return
        try:
            if path == "/sync":
                if not require_mutation_auth(self):
                    self._send(401, {"error": "invalid token"})
                    return
                if "auto_enabled" not in body:
                    self._send(400, {"error": "auto_enabled required"})
                    return
                self._send(200, STATE.set_auto_enabled(bool(body["auto_enabled"])))
                return
            if path == "/reload":
                if not require_mutation_auth(self):
                    self._send(401, {"error": "invalid token"})
                    return
                result = STATE.reload_from_disk(reason="api")
                if body.get("notify", True):
                    notify_successor_reload(origin=STATE.identity)
                self._send(200, result)
                return
            if path == "/deploy":
                if not check_token(self):
                    self._send(401, {"error": "invalid token"})
                    return
                self._send(200, handle_deploy(body))
                return
            if path == "/signal":
                if not require_mutation_auth(self):
                    self._send(401, {"error": "invalid token"})
                    return
                self._send(200, STATE.apply_signal(body))
                return
            if path == "/hold":
                if not require_mutation_auth(self):
                    self._send(401, {"error": "invalid token"})
                    return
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
                if not require_mutation_auth(self):
                    self._send(401, {"error": "invalid token"})
                    return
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
                        STATE._held_mono.pop(service, None)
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
        except ConflictError as e:
            self._send(
                409,
                {
                    "error": str(e),
                    "current_epoch": getattr(e, "current_epoch", 0),
                },
            )
            return
        except PermissionError as e:
            self._send(403, {"error": str(e)})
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
    cfg = load_json_file(cfg_path) if cfg_path.exists() else {}
    stacks = load_json_file(stacks_path) if stacks_path.exists() else {"stacks": {}}
    infra = load_json_file(infra_path) if infra_path.exists() else {"infras": {}}

    STATE = FluidState(
        cfg,
        stacks,
        infra,
        cfg_path=cfg_path,
        stacks_path=stacks_path,
        infra_path=infra_path,
    )
    host = (
        os.environ.get("FLUID_LISTEN_HOST")
        or (cfg.get("api") or {}).get("listen_host")
        or "0.0.0.0"
    )
    port = env_int(
        "FLUID_LISTEN_PORT", int((cfg.get("api") or {}).get("listen_port") or 7676)
    )

    threading.Thread(target=push_loop, name="fluid-push", daemon=True).start()
    threading.Thread(target=reload_watch_loop, name="fluid-reload", daemon=True).start()
    server = ThreadingHTTPServer((host, port), Handler)
    print(
        f"fluid api identity={STATE.identity} listen={host}:{port} "
        f"reload_poll={STATE.reload_poll_sec()}s",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
