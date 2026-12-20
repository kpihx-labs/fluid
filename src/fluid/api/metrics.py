#!/usr/bin/env python3
"""Host and Docker container telemetry collector for Fluid P2P peers — stdlib only."""

from __future__ import annotations

import http.client
import json
import os
import platform
import shutil
import socket
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_CACHE_LOCK = threading.Lock()
_CACHE_TS: float = 0.0
_CACHE_DATA: dict[str, Any] | None = None
_CACHE_TTL_SEC = 3.0


def _read_cpu_times() -> tuple[int, int] | None:
    try:
        line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
    except OSError:
        return None
    parts = line.split()
    if len(parts) < 5 or parts[0] != "cpu":
        return None
    vals = [int(x) for x in parts[1:]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    total = sum(vals)
    return idle, total


def _sample_cpu_pct(delay: float = 0.12) -> float:
    t1 = _read_cpu_times()
    if t1 is None:
        return 0.0
    time.sleep(delay)
    t2 = _read_cpu_times()
    if t2 is None:
        return 0.0
    d_idle = t2[0] - t1[0]
    d_total = t2[1] - t1[1]
    if d_total <= 0:
        return 0.0
    return round(max(0.0, min(100.0, 100.0 * (1.0 - d_idle / d_total))), 1)


def _read_memory() -> dict[str, Any]:
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            toks = rest.strip().split()
            if toks and toks[0].isdigit():
                info[key] = int(toks[0])  # kB
    except OSError:
        pass
    total_kb = info.get("MemTotal", 0)
    free_kb = info.get("MemFree", 0)
    buffers_kb = info.get("Buffers", 0)
    cached_kb = info.get("Cached", 0)
    sreclaimable_kb = info.get("SReclaimable", 0)
    cache_kb = buffers_kb + cached_kb + sreclaimable_kb
    avail_kb = info.get("MemAvailable", free_kb)
    used_kb = max(0, total_kb - avail_kb)
    swap_total_kb = info.get("SwapTotal", 0)
    swap_free_kb = info.get("SwapFree", 0)
    swap_used_kb = max(0, swap_total_kb - swap_free_kb)
    pct = round((used_kb / total_kb) * 100.0, 1) if total_kb > 0 else 0.0
    return {
        "total_mb": round(total_kb / 1024, 1),
        "used_mb": round(used_kb / 1024, 1),
        "cache_mb": round(cache_kb / 1024, 1),
        "free_mb": round(free_kb / 1024, 1),
        "available_mb": round(avail_kb / 1024, 1),
        "usage_pct": pct,
        "swap_total_mb": round(swap_total_kb / 1024, 1),
        "swap_used_mb": round(swap_used_kb / 1024, 1),
    }


def _read_disk(path: str = "/") -> dict[str, Any]:
    try:
        du = shutil.disk_usage(path)
        pct = round((du.used / du.total) * 100.0, 1) if du.total > 0 else 0.0
        return {
            "path": path,
            "total_gb": round(du.total / (1024**3), 2),
            "used_gb": round(du.used / (1024**3), 2),
            "free_gb": round(du.free / (1024**3), 2),
            "usage_pct": pct,
        }
    except OSError:
        return {"path": path, "total_gb": 0.0, "used_gb": 0.0, "free_gb": 0.0, "usage_pct": 0.0}


def _read_load_avg() -> list[float]:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return [0.0, 0.0, 0.0]


def _read_uptime_sec() -> int:
    try:
        raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        return int(float(raw))
    except (OSError, ValueError, IndexError):
        return 0


def _read_net_bytes() -> dict[str, int]:
    rx_total = 0
    tx_total = 0
    try:
        lines = Path("/proc/net/dev").read_text(encoding="utf-8").splitlines()[2:]
        for line in lines:
            if ":" not in line:
                continue
            iface, data = line.split(":", 1)
            iface = iface.strip()
            if iface == "lo" or iface.startswith("veth"):
                continue
            cols = data.split()
            if len(cols) >= 9:
                rx_total += int(cols[0])
                tx_total += int(cols[8])
    except (OSError, ValueError):
        pass
    return {"rx_bytes": rx_total, "tx_bytes": tx_total}


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 2.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _read_docker_containers(sock_path: str = "/var/run/docker.sock") -> list[dict[str, Any]]:
    if not Path(sock_path).exists():
        return []
    conn: _UnixHTTPConnection | None = None
    try:
        conn = _UnixHTTPConnection(sock_path, timeout=2.0)
        conn.request("GET", "/containers/json?all=1")
        resp = conn.getresponse()
        if resp.status != 200:
            return []
        raw = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    containers: list[dict[str, Any]] = []
    for c in raw:
        names = c.get("Names") or []
        name = (names[0] if names else (c.get("Id") or "")[:12]).lstrip("/")
        status = c.get("Status") or ""
        state = c.get("State") or "unknown"
        health = "none"
        if "(healthy)" in status:
            health = "healthy"
        elif "(unhealthy)" in status:
            health = "unhealthy"
        elif "(health: starting)" in status:
            health = "starting"
        containers.append(
            {
                "name": name,
                "image": c.get("Image") or "",
                "state": state,
                "status": status,
                "health": health,
            }
        )
    containers.sort(key=lambda item: (item["state"] != "running", item["name"]))
    return containers


def compute_alerts(
    cpu_pct: float,
    mem_pct: float,
    disk_pct: float,
    containers: list[dict[str, Any]],
) -> list[dict[str, str]]:
    alerts: list[dict[str, str]] = []
    if cpu_pct >= 95.0:
        alerts.append({"level": "crit", "kind": "cpu", "message": f"CPU critical ({cpu_pct}%)"})
    elif cpu_pct >= 80.0:
        alerts.append({"level": "warn", "kind": "cpu", "message": f"CPU high ({cpu_pct}%)"})

    if mem_pct >= 92.0:
        alerts.append({"level": "crit", "kind": "memory", "message": f"RAM critical ({mem_pct}%)"})
    elif mem_pct >= 80.0:
        alerts.append({"level": "warn", "kind": "memory", "message": f"RAM high ({mem_pct}%)"})

    if disk_pct >= 90.0:
        alerts.append({"level": "crit", "kind": "disk", "message": f"Disk critical ({disk_pct}%)"})
    elif disk_pct >= 80.0:
        alerts.append({"level": "warn", "kind": "disk", "message": f"Disk high ({disk_pct}%)"})

    for c in containers:
        if c.get("health") == "unhealthy":
            alerts.append({"level": "crit", "kind": "container", "message": f"{c['name']} is unhealthy"})
        elif c.get("state") == "restarting":
            alerts.append({"level": "crit", "kind": "container", "message": f"{c['name']} is restarting"})
    return alerts


def collect_metrics(identity: str, force: bool = False) -> dict[str, Any]:
    global _CACHE_TS, _CACHE_DATA
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force and _CACHE_DATA is not None and (now - _CACHE_TS) < _CACHE_TTL_SEC:
            return _CACHE_DATA

    cpu_pct = _sample_cpu_pct()
    mem = _read_memory()
    disk = _read_disk("/")
    containers = _read_docker_containers()
    running = sum(1 for c in containers if c.get("state") == "running")
    alerts = compute_alerts(cpu_pct, mem["usage_pct"], disk["usage_pct"], containers)

    data: dict[str, Any] = {
        "identity": identity,
        "hostname": socket.gethostname(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "uptime_sec": _read_uptime_sec(),
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cpu": {
            "cores": os.cpu_count() or 1,
            "usage_pct": cpu_pct,
            "load_avg": _read_load_avg(),
        },
        "memory": mem,
        "disk": disk,
        "network": _read_net_bytes(),
        "containers": {
            "total": len(containers),
            "running": running,
            "items": containers,
        },
        "alerts": alerts,
    }
    with _CACHE_LOCK:
        _CACHE_TS = time.monotonic()
        _CACHE_DATA = data
    return data
