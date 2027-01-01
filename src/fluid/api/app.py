#!/usr/bin/env python3
"""Fluid P2P peer API — stdlib only.

Hot-reloads stacks/infra/fluid.jsonc via mtime poll; chains reload to K successors.
Deploy endpoint (auto_enabled guard) runs host git sync + optional carry.

Graceful fencing: stale-epoch heartbeats from a returning old holder are soft-rejected
(HTTP 200 + step_down_required) instead of spamming 409. The fenced node auto
step-downs compose (and continuous → receive-only) when auto_adopt/auto_enabled.
Hard 409 remains for hostile low-epoch hold attempts by a non-self holder.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fluid.api import v1 as api_v1
from fluid.api.metrics import collect_metrics
from fluid.core.paths import ROOT, parse_jsonc_text, write_external_stacks
from fluid.core.peer_url import peer_base_candidates, peer_primary_base
from fluid.ops.edge_resilience import ACME_JSON_REL
from fluid.ops.window import replication_of, successor_window_k, successors_of

FULL_LINE_COMMENT = re.compile(r"^[ \t]*//")
CONFIG_RELOAD_SERVICE = "__config__"
MAX_BODY = 1_000_000
STARTING_TTL_SEC = 180  # lease status=starting older than this → treat as stale
STEP_DOWN_COOLDOWN_SEC = 60  # debounce repeated grace step-downs per stack


class ConflictError(PermissionError):
    """HTTP 409 — fencing / epoch conflict (hostile / non-grace path)."""

    def __init__(self, message: str, *, current_epoch: int = 0):
        super().__init__(message)
        self.current_epoch = current_epoch


# service → monotonic time of last scheduled/completed step-down
_STEP_DOWN_LAST: dict[str, float] = {}
_STEP_DOWN_LOCK = threading.Lock()
_STEP_DOWN_INFLIGHT: set[str] = set()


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
        ext_env = os.environ.get("FLUID_EXTERNAL_STACKS")
        self.external_stacks_path = (
            Path(ext_env)
            if ext_env
            else (
                Path("/config-ext/external-stacks.jsonc")
                if Path("/config-ext").is_dir()
                else Path.home() / ".config" / "fluid" / "external-stacks.jsonc"
            )
        )
        self.infra_path = infra_path
        self._mtimes = {
            "cfg": file_mtime(cfg_path),
            "stacks": file_mtime(stacks_path),
            "external_stacks": file_mtime(self.external_stacks_path),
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
        api_v1.heal_snapshots_ownership(self)

    def _detect_identity(self) -> str:
        host = os.environ.get("HOSTNAME", "") or os.uname().nodename
        host_l = host.lower()
        for name, meta in (self.infra.get("infras") or {}).items():
            hn = str(meta.get("hostname") or name).lower()
            if host_l == hn or host_l.replace("_", "-") == hn or name in host_l:
                return name
        return host_l or "unknown"

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.held = data.get("held") or {}
            self.signals = data.get("signals") or {}
            # Reconcile stale local holds against removed stacks, replicated placement, or higher-epoch signals
            stacks_cfg = (self.stacks.get("stacks") or {}) if isinstance(self.stacks, dict) else {}
            if stacks_cfg:
                for k in list(self.held.keys()):
                    if k not in stacks_cfg and k != CONFIG_RELOAD_SERVICE:
                        self.held.pop(k, None)
                for k in list(self.signals.keys()):
                    if k not in stacks_cfg and k != CONFIG_RELOAD_SERVICE:
                        self.signals.pop(k, None)
            for k in list(self.held.keys()):
                st_meta = stacks_cfg.get(k) or {}
                if str(st_meta.get("placement") or "") == "replicated":
                    self.held.pop(k, None)
                    continue
                sig = self.signals.get(k)
                if sig and sig.get("holder") and sig.get("holder") != self.identity:
                    if int(sig.get("epoch") or 0) > int((self.held[k] or {}).get("epoch") or 0):
                        self.held.pop(k, None)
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
        sync = self.sync_cfg()
        if "auto_adopt" in sync:
            return bool(sync["auto_adopt"])
        return self.auto_enabled()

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
        """Preferred peer API URL (MagicDNS if set, else first Tailscale IP)."""
        # peer_primary_base imported at module level

        port = env_int(
            "FLUID_LISTEN_PORT", int(self.api_cfg().get("listen_port", 7676))
        )
        return peer_primary_base(self.infra, name, port)

    def peer_bases(self, name: str) -> list[str]:
        """MagicDNS then Tailscale IP candidates for HTTP with fallback."""
        # peer_base_candidates imported at module level

        port = env_int(
            "FLUID_LISTEN_PORT", int(self.api_cfg().get("listen_port", 7676))
        )
        return peer_base_candidates(self.infra, name, port)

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
                if self.external_stacks_path.exists():
                    ext_data = load_json_file(self.external_stacks_path)
                    stacks = dict(stacks)
                    merged = dict(stacks.get("stacks") or {})
                    merged.update(ext_data.get("stacks") or {})
                    stacks["stacks"] = merged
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
            valid_stacks = set((stacks.get("stacks") or {}).keys())
            if valid_stacks:
                for ghost in [s for s in list(self.held) if s not in valid_stacks and s != CONFIG_RELOAD_SERVICE]:
                    self.held.pop(ghost, None)
                    self._held_mono.pop(ghost, None)
                for ghost in [s for s in list(self.signals) if s not in valid_stacks and s != CONFIG_RELOAD_SERVICE]:
                    self.signals.pop(ghost, None)
            self._mtimes = {
                "cfg": file_mtime(self.cfg_path),
                "stacks": file_mtime(self.stacks_path),
                "external_stacks": file_mtime(self.external_stacks_path),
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
            or file_mtime(self.external_stacks_path) != self._mtimes["external_stacks"]
            or file_mtime(self.infra_path) != self._mtimes["infra"]
        )

    def _mark_external_prunes(self, stacks: list[str]) -> None:
        """Record a grace marker before pruning an app dir removed from this carrier."""
        grace = float(os.environ.get("FLUID_EXTERNAL_PRUNE_GRACE_SEC") or 600)
        pdir = self.external_stacks_path.parent / "external-prune"
        pdir.mkdir(parents=True, exist_ok=True)
        for name in stacks:
            marker = pdir / f"{name}.json"
            marker.write_text(
                json.dumps({"stack": name, "remove_after": time.time() + grace}) + "\n",
                encoding="utf-8",
            )

    def reconcile_external_stacks(
        self, raw_content: str | None, *, dry_run: bool = False
    ) -> dict[str, Any]:
        """Reconcile the local external-stacks cache from the origin's manifest.

        Only entries whose `carriers` include this carrier are kept. Removed entries
        are released before the local declaration is dropped, so `fluid release`
        still resolves compose metadata. Idempotent on unchanged content.
        """
        if os.environ.get("FLUID_EXTERNAL_SYNC_DRY_RUN", "").strip().lower() in (
            "1", "true", "yes", "on"
        ):
            dry_run = True
        try:
            desired = parse_jsonc_text(raw_content or "") if raw_content else {}
            desired_stacks = desired.get("stacks") or {}
            if not isinstance(desired_stacks, dict):
                raise ValueError("external-stacks stacks must be an object")
            local_stacks = {
                name: meta
                for name, meta in desired_stacks.items()
                if isinstance(meta, dict)
                and self.identity in (list(meta.get("carriers") or []))
            }
            before_stacks: dict[str, Any] = {}
            if self.external_stacks_path.is_file():
                before = parse_jsonc_text(
                    self.external_stacks_path.read_text(encoding="utf-8")
                )
                before_stacks = before.get("stacks") or {}
            # Preserve locally registered stacks (stamped with updated_at by api_register)
            # when absent from or newer than the peer manifest (unless explicitly tombstoned).
            for name, meta in before_stacks.items():
                if not isinstance(meta, dict):
                    continue
                if self.identity not in (list(meta.get("carriers") or [])):
                    continue
                local_ts = str(meta.get("updated_at") or "")
                if not local_ts:
                    continue
                peer_meta = desired_stacks.get(name)
                if isinstance(peer_meta, dict) and peer_meta.get("deleted"):
                    continue
                peer_ts = str(peer_meta.get("updated_at") or "") if isinstance(peer_meta, dict) else ""
                if name not in local_stacks or local_ts > peer_ts:
                    local_stacks[name] = meta
            removed = sorted(set(before_stacks) - set(local_stacks))
            added = sorted(set(local_stacks) - set(before_stacks))
            changed = bool(added or removed) or any(
                before_stacks.get(k) != v for k, v in local_stacks.items()
            )
            if dry_run:
                return {
                    "ok": True,
                    "identity": self.identity,
                    "dry_run": True,
                    "added": added,
                    "removed": removed,
                    "changed": False,
                    "reload_generation": self.reload_generation,
                }
            if not changed:
                # Idempotent path: still normalize canonical format and host ownership.
                write_external_stacks(
                    self.external_stacks_path, {"version": 1, "stacks": local_stacks}
                )
                return {
                    "ok": True,
                    "identity": self.identity,
                    "dry_run": False,
                    "added": added,
                    "removed": removed,
                    "changed": False,
                    "reload_generation": self.reload_generation,
                }
            released: dict[str, Any] = {}
            if STATE is not None:
                for name in removed:
                    try:
                        released[name] = run_step_down(
                            name,
                            reason="external_stacks_carrier_removed",
                            force_actuation=True,
                        )
                    except Exception as e:  # keep reconciling other stacks
                        released[name] = {"ok": False, "error": str(e)}
            write_external_stacks(
                self.external_stacks_path, {"version": 1, "stacks": local_stacks}
            )
            result = self.reload_from_disk(reason="external_reconcile")
            self._mark_external_prunes(removed)
            return {
                **result,
                "identity": self.identity,
                "dry_run": False,
                "added": added,
                "removed": removed,
                "changed": True,
                "released": released,
            }
        except (OSError, ValueError, json.JSONDecodeError) as e:
            print(
                f"fluid external reconcile failed identity={self.identity}: {e}",
                flush=True,
            )
            return {"ok": False, "identity": self.identity, "error": str(e)}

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
        rep = replication_of(st, self.cfg)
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

    def _grace_stale_payload(
        self,
        service: str,
        *,
        incoming_epoch: int,
        max_ep: int,
        reason: str,
        sender: str | None = None,
    ) -> dict[str, Any]:
        """Soft-reject payload: fencing held, sender should step down / reintegrate."""
        cur = None
        with self.lock:
            if service in self.held:
                cur = dict(self.held[service])
            elif service in self.signals:
                cur = dict(self.signals[service])
                cur.pop("_recv_mono", None)
        return {
            "accepted": False,
            "service": service,
            "reason": reason,
            "action": "step_down_required",
            "incoming_epoch": incoming_epoch,
            "max_epoch": max_ep,
            "current_holder": (cur or {}).get("holder"),
            "current_epoch": int((cur or {}).get("epoch") or max_ep),
            "sender": sender,
            "identity": self.identity,
            "message": (
                "stale epoch fenced — do not overwrite mesh; step down local compose "
                "(receive-only for continuous), then reintegrate with place --force "
                f"if this node should hold again"
            ),
            "reintegrate": f"fluid place --force {service}",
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
        sender = body.get("holder")

        # Config reload chain (existing push channel)
        if service == CONFIG_RELOAD_SERVICE or status == "config_reload":
            if "external_stacks" in body:
                result = self.reconcile_external_stacks(body.get("external_stacks"))
                return {
                    **result,
                    "service": CONFIG_RELOAD_SERVICE,
                    "status": "reconciled",
                }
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

        fenced_out_self = False
        with self.lock:
            max_ep = int(self.max_epoch.get(service) or 0)
            # Stale heartbeat: soft-reject (no state write, no 409 spam)
            if incoming_epoch < max_ep:
                print(
                    f"fluid grace: stale signal refused service={service} "
                    f"epoch={incoming_epoch} < max_epoch={max_ep} "
                    f"from={sender or '?'}",
                    flush=True,
                )
                return self._grace_stale_payload(
                    service,
                    incoming_epoch=incoming_epoch,
                    max_ep=max_ep,
                    reason="stale_epoch",
                    sender=sender,
                )
            if service in self.held:
                local = self.held[service]
                local_ep = int(local.get("epoch") or 0)
                if incoming_epoch < local_ep:
                    print(
                        f"fluid grace: signal below local hold service={service} "
                        f"signal={incoming_epoch} local={local_ep} from={sender or '?'}",
                        flush=True,
                    )
                    return self._grace_stale_payload(
                        service,
                        incoming_epoch=incoming_epoch,
                        max_ep=max(max_ep, local_ep),
                        reason="below_local_hold",
                        sender=sender,
                    )
                if (
                    local.get("holder") != body.get("holder")
                    and incoming_epoch <= local_ep
                ):
                    # Equal epoch from other holder while we hold — soft reject
                    print(
                        f"fluid grace: signal rejected local hold active "
                        f"service={service} local_ep={local_ep} from={sender or '?'}",
                        flush=True,
                    )
                    return self._grace_stale_payload(
                        service,
                        incoming_epoch=incoming_epoch,
                        max_ep=max(max_ep, local_ep),
                        reason="local_hold_active",
                        sender=sender,
                    )
                # Higher epoch from peer → we are fenced out
                if incoming_epoch > local_ep:
                    was_us = local.get("holder") == self.identity
                    self.held.pop(service, None)
                    self._held_mono.pop(service, None)
                    if was_us:
                        fenced_out_self = True
                        print(
                            f"fluid grace: fenced out by higher epoch signal "
                            f"service={service} local={local_ep} peer={incoming_epoch} "
                            f"from={sender or '?'} — scheduling step-down",
                            flush=True,
                        )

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
            out["accepted"] = True
            out["max_epoch"] = int(self.max_epoch.get(service) or 0)

        if fenced_out_self:
            schedule_step_down(
                service, reason="fenced_by_higher_epoch_signal", peer=sender
            )
            out["step_down"] = "scheduled"
            out["action"] = "stepped_down_local"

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
        - Returning self with stale epoch: soft step-down (no 409) when
          auto_adopt/auto_enabled; hard 409 only for foreign hostile holds.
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
            if not is_refresh and new_epoch <= max_ep:
                # Returning old holder (self) → grace; foreign → hard 409
                if holder == self.identity:
                    print(
                        f"fluid grace: hold refused stale epoch for self "
                        f"service={service} got={new_epoch} max_epoch={max_ep} "
                        f"— scheduling step-down",
                        flush=True,
                    )
                    payload = self._grace_stale_payload(
                        service,
                        incoming_epoch=new_epoch,
                        max_ep=max_ep,
                        reason="fencing_stale_hold",
                        sender=holder,
                    )
                    # Drop zombie local hold if any
                    if held and cur_holder == self.identity:
                        self.held.pop(service, None)
                        self._held_mono.pop(service, None)
                        self._save()
                    schedule_step_down(
                        service, reason="stale_hold_self", peer=holder
                    )
                    payload["status"] = "step_down"
                    payload["step_down"] = "scheduled"
                    return payload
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
            out["accepted"] = True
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


def _fluid_cli_cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", "fluid.cli", *args]


def grace_actuation_enabled() -> bool:
    """Auto compose step-down when mesh should self-heal."""
    assert STATE is not None
    return bool(STATE.auto_enabled() or STATE.auto_adopt())


def run_step_down(
    service: str,
    *,
    reason: str,
    peer: str | None = None,
    force_actuation: bool = False,
) -> dict[str, Any]:
    """Graceful demotion: clear lease, compose down, continuous reconcile (receive-only).

    Fencing already dropped the lease when applicable; this stops the old writer
    containers so the mesh is single-writer again.
    ``force_actuation`` (remote migrate / explicit POST /step-down) always stops compose.
    """
    assert STATE is not None
    actuate = bool(force_actuation or grace_actuation_enabled())
    out: dict[str, Any] = {
        "service": service,
        "reason": reason,
        "peer": peer,
        "identity": STATE.identity,
        "actuation": actuate,
    }
    print(
        f"fluid grace step-down BEGIN service={service} reason={reason} "
        f"peer={peer or '-'} actuation={out['actuation']}",
        flush=True,
    )
    # Ensure lease gone locally
    with STATE.lock:
        if service in STATE.held:
            STATE.held.pop(service, None)
            STATE._held_mono.pop(service, None)
            STATE.signals.pop(service, None)
            STATE._save()
            out["lease"] = "released"
        else:
            out["lease"] = "already_clear"

    if not actuate:
        out["ok"] = True
        out["compose"] = "skipped_manual_mode"
        out["hint"] = f"run: fluid release {service} && fluid continuous apply"
        print(
            f"fluid grace step-down SKIP compose (auto off) service={service} "
            f"— operator: {out['hint']}",
            flush=True,
        )
        return out

    steps: list[dict[str, Any]] = []
    # release: compose down + lease clear (idempotent)
    try:
        r = subprocess.run(
            _fluid_cli_cmd("release", service),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            env={**os.environ},
        )
        steps.append(
            {
                "cmd": "release --force",
                "rc": r.returncode,
                "out": (r.stdout or "")[-400:],
                "err": (r.stderr or "")[-200:],
            }
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        steps.append({"cmd": "release --force", "error": str(e)})

    # Flip continuous folders to receive-only if this node is a successor
    try:
        r2 = subprocess.run(
            _fluid_cli_cmd("continuous", "apply"),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            env={**os.environ},
        )
        steps.append(
            {
                "cmd": "continuous apply",
                "rc": r2.returncode,
                "out": (r2.stdout or "")[-400:],
                "err": (r2.stderr or "")[-200:],
            }
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        steps.append({"cmd": "continuous apply", "error": str(e)})

    out["steps"] = steps
    out["ok"] = all(
        s.get("rc", 1) == 0 for s in steps if "rc" in s
    ) and not any("error" in s and "rc" not in s for s in steps)
    out["reintegrate"] = f"fluid place --force {service}"
    print(
        f"fluid grace step-down END service={service} ok={out['ok']} "
        f"reintegrate={out['reintegrate']}",
        flush=True,
    )
    return out


def schedule_step_down(
    service: str, *, reason: str, peer: str | None = None
) -> bool:
    """Debounced background step-down. Returns False if skipped (cooldown/inflight)."""
    now = time.time()
    with _STEP_DOWN_LOCK:
        if service in _STEP_DOWN_INFLIGHT:
            print(
                f"fluid grace step-down skip inflight service={service}",
                flush=True,
            )
            return False
        last = _STEP_DOWN_LAST.get(service, 0.0)
        if now - last < STEP_DOWN_COOLDOWN_SEC:
            print(
                f"fluid grace step-down skip cooldown service={service} "
                f"remain={STEP_DOWN_COOLDOWN_SEC - (now - last):.0f}s",
                flush=True,
            )
            return False
        _STEP_DOWN_INFLIGHT.add(service)
        _STEP_DOWN_LAST[service] = now

    def _run() -> None:
        try:
            run_step_down(service, reason=reason, peer=peer)
        finally:
            with _STEP_DOWN_LOCK:
                _STEP_DOWN_INFLIGHT.discard(service)

    threading.Thread(
        target=_run, name=f"fluid-stepdown-{service}", daemon=True
    ).start()
    return True


def signal_fanout(
    *,
    service: str,
    holder: str,
    epoch: int,
    status: str,
    recipients: list[str],
    origin: str,
) -> list[dict[str, Any]]:
    """POST /signal to each recipient (no nested fanout).

    Soft-reject (accepted=false / step_down_required) and legacy HTTP 409 are
    reported as grace=True so push_loop can demote a returning old holder.
    """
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
        bases = STATE.peer_bases(peer)
        if not bases:
            results.append({"peer": peer, "ok": False, "error": "no_base"})
            continue
        last_err: Exception | None = None
        done = False
        for base in bases:
            try:
                resp = http_json(
                    f"{base}/signal", method="POST", body=payload, timeout=timeout
                )
                if resp.get("accepted") is False or resp.get("action") == "step_down_required":
                    results.append(
                        {
                            "peer": peer,
                            "ok": False,
                            "grace": True,
                            "action": resp.get("action") or "step_down_required",
                            "max_epoch": resp.get("max_epoch"),
                            "reason": resp.get("reason"),
                            "response": resp,
                            "peer_base_used": base,
                        }
                    )
                else:
                    results.append(
                        {
                            "peer": peer,
                            "ok": True,
                            "response": resp,
                            "peer_base_used": base,
                        }
                    )
                done = True
                break
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (404, 409) or len(bases) == 1:
                    break
                continue
            except (
                urllib.error.URLError,
                TimeoutError,
                json.JSONDecodeError,
                OSError,
            ) as e:
                last_err = e
                continue
        if done:
            continue
        e = last_err
        if isinstance(e, urllib.error.HTTPError):
            raw = e.read().decode("utf-8", errors="replace")[:500]
            parsed: dict[str, Any] = {}
            try:
                parsed = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                parsed = {"error": raw}
            if e.code == 409:
                # Legacy peers still return hard 409 — treat as grace for self-heal
                results.append(
                    {
                        "peer": peer,
                        "ok": False,
                        "grace": True,
                        "action": "step_down_required",
                        "http_code": 409,
                        "max_epoch": parsed.get("current_epoch")
                        or parsed.get("max_epoch"),
                        "error": parsed.get("error") or raw,
                    }
                )
            else:
                results.append(
                    {
                        "peer": peer,
                        "ok": False,
                        "http_code": e.code,
                        "error": parsed.get("error") or raw,
                    }
                )
        elif e is not None:
            results.append({"peer": peer, "ok": False, "error": str(e)})
        else:
            results.append({"peer": peer, "ok": False, "error": "unreachable"})
    return results


def external_stacks_content() -> str | None:
    """Read the local external-stacks manifest (None when absent)."""
    assert STATE is not None
    p = STATE.external_stacks_path
    return p.read_text(encoding="utf-8") if p.is_file() else None


def notify_external_stacks(*, origin: str) -> None:
    """Broadcast the external-stacks manifest to every declared peer via __config__."""
    assert STATE is not None
    peers = [
        name
        for name, meta in (STATE.infra.get("infras") or {}).items()
        if name != origin and (meta or {}).get("peer", True)
    ]
    notify_successor_reload(
        origin=origin,
        peers=peers,
        external_content=external_stacks_content(),
        propagate_external=True,
    )


def notify_successor_reload(
    *,
    origin: str,
    peers: list[str] | None = None,
    external_content: str | None = None,
    propagate_external: bool = False,
) -> None:
    """Push config-reload to the K-window of fluid carriers (or explicit peers)."""
    assert STATE is not None
    succs = [
        s
        for s in (peers if peers is not None else STATE.successors("fluid"))
        if s != origin
    ]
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
    if propagate_external:
        payload_base["external_stacks"] = external_content
    for succ in succs:
        bases = STATE.peer_bases(succ)
        if not bases:
            continue
        last_err: Exception | None = None
        for base in bases:
            try:
                http_json(
                    f"{base}/signal",
                    method="POST",
                    body=payload_base,
                    timeout=STATE.http_timeout(),
                )
                last_err = None
                break
            except (
                urllib.error.URLError,
                TimeoutError,
                json.JSONDecodeError,
                OSError,
            ) as e:
                last_err = e
        if last_err is not None:
            print(f"fluid reload notify {succ} failed: {last_err}", flush=True)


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
                # Only the local holder pushes; skip if lease is someone else
                if holder != STATE.identity:
                    continue
                succs = STATE.successors(service, of=holder)
                if not succs:
                    continue
                results = signal_fanout(
                    service=service,
                    holder=holder,
                    epoch=int(rec.get("epoch") or 0),
                    status=rec.get("status") or "running",
                    recipients=succs,
                    origin=STATE.identity,
                )
                # Returning old holder: peers soft-reject / 409 → self step-down
                grace_hits = [r for r in results if r.get("grace")]
                if grace_hits:
                    peer = grace_hits[0].get("peer")
                    print(
                        f"fluid grace: push rejected as stale service={service} "
                        f"by={peer} — scheduling step-down "
                        f"detail={grace_hits[0].get('reason') or grace_hits[0].get('action')}",
                        flush=True,
                    )
                    schedule_step_down(
                        service,
                        reason="stale_epoch_rejected_by_peer",
                        peer=str(peer) if peer else None,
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
            ext_changed = file_mtime(STATE.external_stacks_path) != STATE._mtimes.get(
                "external_stacks"
            )
            if STATE.poll_disk_changed():
                STATE.reload_from_disk(reason="mtime")
                if ext_changed:
                    notify_external_stacks(origin=STATE.identity)
                else:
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
    results = []
    for stack in stacks:
        try:
            r = subprocess.run(
                _fluid_cli_cmd("place", "--force", stack),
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
    if not expected_api_token():
        _warn_auth_disabled("POST /deploy")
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
    notify_external_stacks(origin=STATE.identity)
    if do_carry and git_ok:
        out["carry"] = run_carry_stacks(list(stacks))
    elif do_carry and not git_ok:
        out["carry"] = {
            "skipped": True,
            "reason": "git_sync_failed — place --force not run",
        }
        out["error"] = "git_sync_failed"
    out["ok"] = bool(out.get("reload", {}).get("ok", True)) and git_ok
    return out


_AUTH_DISABLED_WARNED = False


def expected_api_token() -> str:
    """Shared secret from FLUID_DEPLOY_TOKEN env only (assets/.env) — never fluid.jsonc."""
    return (os.environ.get("FLUID_DEPLOY_TOKEN") or "").strip()


def acme_status(root: Path | None = None) -> dict[str, Any]:
    """Read local Traefik acme.json state (base64 only when certs exist; never logged)."""
    acme_path = (root or ROOT) / ACME_JSON_REL
    raw = b""
    if acme_path.is_file():
        try:
            raw = acme_path.read_bytes()
        except PermissionError:
            if shutil.which("docker"):
                r = subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "-v",
                        f"{acme_path.parent}:/le:ro",
                        "alpine",
                        "cat",
                        "/le/acme.json",
                    ],
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
                if r.returncode == 0:
                    raw = r.stdout
        except OSError:
            raw = b""
    has_certs = False
    try:
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            has_certs = any(
                isinstance(resolver, dict) and bool(resolver.get("Certificates"))
                for resolver in data.values()
            )
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    return {
        "has_certs": has_certs,
        "acme_b64": base64.b64encode(raw).decode("ascii") if has_certs and raw else "",
    }


def _warn_auth_disabled(context: str) -> None:
    global _AUTH_DISABLED_WARNED
    msg = (
        f"WARN: FLUID_DEPLOY_TOKEN missing/empty — mutation auth DISABLED ({context}); "
        "comms are unsecured by design until the token is set in assets/.env"
    )
    print(msg, flush=True)
    _AUTH_DISABLED_WARNED = True


def check_token(handler: BaseHTTPRequestHandler) -> bool:
    """If token configured: require matching Bearer / X-Fluid-Token. Else allow."""
    expected = expected_api_token()
    if not expected:
        if not _AUTH_DISABLED_WARNED:
            _warn_auth_disabled("request")
        return True
    got = handler.headers.get("X-Fluid-Token") or ""
    if not got:
        # Native Fluid snapshot/peer auth: Authorization: Bearer <token>.
        auth = handler.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            got = auth[7:].strip()
    return got == expected and got != ""


def require_mutation_auth(handler: BaseHTTPRequestHandler) -> bool:
    """Mutations: enforce X-Fluid-Token when FLUID_DEPLOY_TOKEN is set; else allow unsecured."""
    return check_token(handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # Client disconnected before reading the response — not an API error.
            return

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
        if path.startswith("/api/v1") and api_v1.handle_get(
            self, STATE, self.path, auth_checker=require_mutation_auth
        ):
            return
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
                is_peer = bool(meta.get("peer", True))
                peers.append(
                    {
                        "name": name,
                        "magicdns": meta.get("magicdns"),
                        "tailscale_ips": meta.get("tailscale_ips"),
                        "os": meta.get("os", "linux"),
                        "peer": is_peer,
                        "role": "peer" if is_peer else "client",
                        "note": meta.get("note", ""),
                        "base": STATE.peer_base(name) if is_peer else None,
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
        if path == "/metrics":
            self._send(200, collect_metrics(STATE.identity))
            return
        if path == "/acme":
            if not check_token(self):
                self._send(401, {"error": "invalid token"})
                return
            self._send(200, {"identity": STATE.identity, **acme_status()})
            return
        if path == "/cluster/metrics":
            infras = STATE.infra.get("infras") or {}

            def _fetch_node(item: tuple[str, dict[str, Any]]) -> dict[str, Any]:
                name, meta = item
                is_self = name == STATE.identity
                is_peer = bool(meta.get("peer", True))
                base_node: dict[str, Any] = {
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
                    base_node["reachable"] = False
                    return base_node
                if is_self:
                    base_node["reachable"] = True
                    base_node["metrics"] = collect_metrics(STATE.identity)
                    return base_node
                data = None
                for base in STATE.peer_bases(name):
                    try:
                        with urllib.request.urlopen(f"{base}/metrics", timeout=2.5) as resp:
                            if resp.status == 200:
                                data = json.loads(resp.read().decode("utf-8"))
                                base_node["base_used"] = base
                                break
                    except Exception:
                        continue
                if data is not None:
                    base_node["reachable"] = True
                    base_node["metrics"] = data
                else:
                    base_node["reachable"] = False
                    base_node["error"] = "peer unreachable or /metrics unsupported"
                return base_node

            items = list(infras.items())
            with ThreadPoolExecutor(max_workers=max(1, min(8, len(items)))) as pool:
                nodes = list(pool.map(_fetch_node, items))
            self._send(
                200,
                {
                    "identity": STATE.identity,
                    "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "nodes": nodes,
                },
            )
            return
        if path == "/continuous":
            stacks = STATE.stacks.get("stacks") or {}
            items = []
            for name, st in stacks.items():
                if replication_of(st, STATE.cfg).get("mode") == "continuous":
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
        # Raw binary streaming endpoint: bypass JSON parsing. Bearer auth is
        # enforced inside api_v1.handle_snapshot_upload (same token checker).
        if path == api_v1.SNAPSHOT_UPLOAD_PATH:
            api_v1.handle_snapshot_upload(
                self, STATE, self.path, auth_checker=require_mutation_auth
            )
            return
        if path == api_v1.BUNDLE_UPLOAD_PATH:
            api_v1.handle_bundle_upload(
                self, STATE, self.path, auth_checker=require_mutation_auth
            )
            return
        try:
            body = self._read_json()
        except (json.JSONDecodeError, ValueError) as e:
            self._send(400, {"error": str(e)})
            return
        try:
            if path.startswith("/api/v1") and api_v1.handle_post(
                self,
                STATE,
                self.path,
                body,
                auth_checker=require_mutation_auth,
                on_external_register=lambda: notify_external_stacks(origin=STATE.identity),
            ):
                return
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
                    notify_external_stacks(origin=STATE.identity)
                self._send(200, result)
                return
            if path == "/deploy":
                if not check_token(self):
                    self._send(401, {"error": "invalid token"})
                    return
                self._send(200, handle_deploy(body))
                return
            if path == "/step-down":
                # Explicit remote demotion (migrate): always actuate compose+lease
                if not require_mutation_auth(self):
                    self._send(401, {"error": "invalid token"})
                    return
                service = body.get("service") or body.get("stack")
                if not service:
                    self._send(400, {"error": "service required"})
                    return
                reason = str(body.get("reason") or "remote_step_down")
                requester = body.get("requester") or body.get("holder")
                result = run_step_down(
                    service,
                    reason=reason,
                    peer=str(requester) if requester else None,
                    force_actuation=True,
                )
                code = 200 if result.get("ok", False) else 500
                self._send(code, result)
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
    infra_path = Path(os.environ.get("FLUID_INFRA", "/config/infras.json"))
    cfg = load_json_file(cfg_path) if cfg_path.exists() else {}
    stacks = load_json_file(stacks_path) if stacks_path.exists() else {"stacks": {}}
    ext_env = os.environ.get("FLUID_EXTERNAL_STACKS")
    ext_path = (
        Path(ext_env)
        if ext_env
        else (
            Path("/config-ext/external-stacks.jsonc")
            if Path("/config-ext").is_dir()
            else Path.home() / ".config" / "fluid" / "external-stacks.jsonc"
        )
    )
    if ext_path.exists():
        ext_data = load_json_file(ext_path)
        merged = dict(stacks.get("stacks") or {})
        merged.update(ext_data.get("stacks") or {})
        stacks["stacks"] = merged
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

    sock_env = os.environ.get("FLUID_API_SOCKET") or "/run/fluid/api.sock"
    sock_path = Path(sock_env)
    if sock_path.parent.is_dir():
        try:
            sock_path.unlink(missing_ok=True)

            class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
                daemon_threads = True

                def get_request(self):
                    req, _ = super().get_request()
                    return req, ("unix", 0)

            unix_server = ThreadingUnixHTTPServer(str(sock_path), Handler)
            os.chmod(sock_path, 0o666)
            threading.Thread(target=unix_server.serve_forever, name="fluid-unix", daemon=True).start()
            print(f"fluid api unix socket={sock_path}", flush=True)
        except OSError as exc:
            print(f"fluid api unix socket skipped ({sock_path}): {exc}", flush=True)

    server = ThreadingHTTPServer((host, port), Handler)
    print(
        f"fluid api identity={STATE.identity} listen={host}:{port} "
        f"reload_poll={STATE.reload_poll_sec()}s",
        flush=True,
    )
    if not expected_api_token():
        _warn_auth_disabled("api start")
    else:
        print("fluid api mutation auth: enabled (FLUID_DEPLOY_TOKEN set)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
