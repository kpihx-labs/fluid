"""In-process rate limiters, live SSE broadcast hub and gateway runtime state."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.auth import DEFAULT_ADMIN_USERNAME, LoginGuard, SessionManager
from app.db import Database


class TokenBucket:
    """Token-bucket limiter with lazy refill and bounded key table."""

    def __init__(self, rate_per_min: int, burst: int) -> None:
        self.rate_per_sec = max(rate_per_min, 1) / 60.0
        self.capacity = float(max(burst, 1))
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> tuple[bool, float]:
        now = time.monotonic()
        if len(self._buckets) > 5000:
            cutoff = now - 3600
            self._buckets = {k: v for k, v in self._buckets.items() if v[1] >= cutoff}
        tokens, last = self._buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate_per_sec)
        if tokens >= 1.0:
            self._buckets[key] = (tokens - 1.0, now)
            return True, 0.0
        self._buckets[key] = (tokens, now)
        return False, max((1.0 - tokens) / self.rate_per_sec, 1.0)

    def reset(self, key: str) -> None:
        self._buckets.pop(key, None)

    def clear(self) -> None:
        self._buckets.clear()


class EventHub:
    """Fan-out queue hub for the admin dashboard's live SSE stream."""

    def __init__(self, maxsize: int = 200) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._maxsize = maxsize

    def subscribe(self) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=self._maxsize)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[str]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        import json

        message = f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"
        for q in list(self._subscribers):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                # Slow dashboard clients drop stale events rather than blocking proxies.
                try:
                    q.get_nowait()
                    q.put_nowait(message)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass


@dataclass
class GatewayState:
    db: Database
    config: dict[str, Any]
    backends: dict[str, dict[str, Any]]
    admin_password_hash: str | None
    admin_username: str = DEFAULT_ADMIN_USERNAME
    session: SessionManager | None = None
    secure_cookies: bool = True
    www_dir: str = "/app/www"
    settings: dict[str, Any] = field(default_factory=dict)
    ip_limiter: TokenBucket = field(default_factory=lambda: TokenBucket(30, 15))
    token_limiters: dict[int, TokenBucket] = field(default_factory=dict)
    user_limiters: dict[int, TokenBucket] = field(default_factory=dict)
    user_sems: dict[int, asyncio.Semaphore] = field(default_factory=dict)
    backend_sems: dict[str, asyncio.Semaphore] = field(default_factory=dict)
    backend_limiter_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    login_guard: LoginGuard = field(default_factory=LoginGuard)
    hub: EventHub = field(default_factory=EventHub)
    inflight: dict[str, dict[str, Any]] = field(default_factory=dict)
    http_clients: dict[str, httpx.AsyncClient] = field(default_factory=dict)
    probe_cache: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)

    def reload_settings(self) -> dict[str, Any]:
        self.settings = self.db.get_settings()
        self.ip_limiter = TokenBucket(self.settings["ip_rpm"], self.settings["ip_burst"])
        self.token_limiters.clear()
        self.user_limiters.clear()
        self.user_sems.clear()
        self.backend_sems.clear()
        for name, client in self.http_clients.items():
            cfg = self.backends.get(name)
            if cfg is not None:
                read = max(cfg["timeout_sec"], float(self.settings["stream_timeout_sec"]))
                client.timeout = httpx.Timeout(connect=10.0, read=read, write=30.0, pool=10.0)
        return self.settings

    def backend_enabled(self, name: str) -> bool:
        base = self.backends.get(name)
        if not base:
            return False
        overrides = self.settings.get("backends_enabled") or {}
        return bool(overrides.get(name, base["enabled"]))

    def backend_config(self, name: str) -> dict[str, Any] | None:
        if name not in self.backends:
            return None
        return {
            **self.backends[name],
            "enabled": self.backend_enabled(name),
        }

    async def get_backend_semaphore(self, name: str) -> asyncio.Semaphore:
        async with self.backend_limiter_lock:
            sem = self.backend_sems.get(name)
            if sem is None:
                cfg = self.backends[name]
                limit = min(
                    int(self.settings["max_concurrency_per_backend"]),
                    int(cfg.get("max_concurrency", 8)),
                )
                sem = asyncio.Semaphore(max(limit, 1))
                self.backend_sems[name] = sem
            return sem

    async def get_user_semaphore(self, user_id: int, limit: int | None) -> asyncio.Semaphore | None:
        if not limit or limit <= 0:
            return None
        async with self.backend_limiter_lock:
            sem = self.user_sems.get(user_id)
            if sem is None or sem._value != limit:  # internal inspection; single-process state
                sem = asyncio.Semaphore(limit)
                self.user_sems[user_id] = sem
            return sem

    async def get_token_limiter(
        self, token_id: int, rpm: int | None, burst: int | None
    ) -> TokenBucket:
        effective_rpm = int(rpm or self.settings["default_token_rpm"])
        effective_burst = int(burst or self.settings["default_token_burst"])
        async with self.backend_limiter_lock:
            bucket = self.token_limiters.get(token_id)
            if bucket is None or (
                int(bucket.rate_per_sec * 60), int(bucket.capacity)
            ) != (effective_rpm, effective_burst):
                bucket = TokenBucket(effective_rpm, effective_burst)
                self.token_limiters[token_id] = bucket
            return bucket

    async def get_user_limiter(self, user_id: int, rpm: int | None, burst: int | None) -> TokenBucket | None:
        if not rpm and not burst:
            return None
        async with self.backend_limiter_lock:
            key = (int(rpm or self.settings["default_token_rpm"]), int(burst or self.settings["default_token_burst"]))
            bucket = self.user_limiters.get(user_id)
            if bucket is None or (int(bucket.rate_per_sec * 60), int(bucket.capacity)) != key:
                bucket = TokenBucket(key[0], key[1])
                self.user_limiters[user_id] = bucket
            return bucket

    async def probe_backends(self, force: bool = False) -> list[dict[str, Any]]:
        """Best-effort lightweight reachability probes (never exposes upstream URLs)."""
        now = time.monotonic()
        results: list[dict[str, Any]] = []
        for name in sorted(self.backends):
            cfg = self.backend_config(name)
            assert cfg is not None
            if not cfg["enabled"] or not cfg["upstream_url"]:
                cached = self.probe_cache.get(name)
                entry = {
                    "name": name,
                    "status": "disabled",
                    "enabled": False,
                    "latency_ms": None,
                    "error": "",
                }
                self.probe_cache[name] = (now, entry)
                results.append(entry)
                continue
            cached = self.probe_cache.get(name)
            if not force and cached and now - cached[0] < 10.0:
                results.append(cached[1])
                continue
            entry = await self._probe(name, cfg)
            self.probe_cache[name] = (now, entry)
            results.append(entry)
        return results

    async def _probe(self, name: str, cfg: dict[str, Any]) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(
                base_url=cfg["upstream_url"],
                verify=cfg["verify_tls"],
                timeout=httpx.Timeout(connect=2.0, read=2.0, write=2.0, pool=2.0),
                follow_redirects=False,
            ) as client:
                resp = await client.get("/health")
            status = "up" if resp.status_code < 500 else "down"
            err = "" if status == "up" else f"HTTP {resp.status_code}"
        except Exception as exc:
            status = "down"
            err = type(exc).__name__
        return {
            "name": name,
            "status": status,
            "enabled": True,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "error": err,
        }

    def inflight_list(self) -> list[dict[str, Any]]:
        return sorted(self.inflight.values(), key=lambda x: x.get("started_ts", ""))

    def publish_event(self, event: str, data: dict[str, Any]) -> None:
        self.hub.publish(event, data)
