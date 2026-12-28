"""In-process rate limiters, live SSE broadcast hub, multi-upstream health and gateway runtime state."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.auth import DEFAULT_ADMIN_USERNAME, LoginGuard, SessionManager
from app.db import Database


class ResizableSemaphore:
    """Semaphore whose limit can change live without losing active accounting.

    Lowering the limit never revokes permits already held by in-flight requests;
    new acquires wait until active holders fall below the new limit. Raising the
    limit immediately wakes queued waiters.
    """

    def __init__(self, limit: int) -> None:
        self._limit = max(int(limit), 1)
        self._active = 0
        self._waiters: deque[asyncio.Future[bool]] = deque()

    @property
    def limit(self) -> int:
        return self._limit

    def locked(self) -> bool:
        return self._active >= self._limit

    def set_limit(self, limit: int) -> None:
        self._limit = max(int(limit), 1)
        self._wake_waiters()

    def _wake_waiters(self) -> None:
        while self._waiters and self._active < self._limit:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(True)
                self._active += 1

    async def acquire(self) -> bool:
        if self._active < self._limit and not self._waiters:
            self._active += 1
            return True
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await waiter
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                # A permit was granted right before cancellation; hand it on.
                self._active -= 1
                self._wake_waiters()
            else:
                with suppress(ValueError):
                    self._waiters.remove(waiter)
            raise
        return True

    def release(self) -> None:
        if self._active <= 0:
            raise ValueError("Semaphore released too many times")
        self._active -= 1
        self._wake_waiters()


def request_timeout_kwargs(
    client: httpx.AsyncClient,
    timeout_sec: float | None,
) -> dict[str, Any]:
    """Per-request httpx timeout kwargs preserving the client's connect/write/pool settings."""
    if timeout_sec is None:
        return {}
    base = client.timeout
    return {
        "timeout": httpx.Timeout(
            connect=base.connect,
            read=float(timeout_sec),
            write=base.write,
            pool=base.pool,
        )
    }


def safe_upstream_url(url: str) -> str:
    """Return a display-safe upstream label (no credentials or query secrets)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path or "", "", ""))
    except ValueError:
        return "unknown"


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
    backend_sems: dict[str, ResizableSemaphore] = field(default_factory=dict)
    backend_ratelimiters: dict[str, TokenBucket] = field(default_factory=dict)
    backend_limiter_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    login_guard: LoginGuard = field(default_factory=LoginGuard)
    hub: EventHub = field(default_factory=EventHub)
    inflight: dict[str, dict[str, Any]] = field(default_factory=dict)
    http_clients: dict[tuple[str, str], httpx.AsyncClient] = field(default_factory=dict)
    probe_cache: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)
    upstream_health: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    catalog_cache: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)
    model_info_cache: dict[str, tuple[float, bool, list[dict[str, Any]]]] = field(default_factory=dict)
    studio_schema_cache: tuple[float, dict[str, Any]] | None = None

    def refresh_settings(self) -> dict[str, Any]:
        """Reload settings without resetting live limiters or concurrency accounting."""
        self.settings = self.db.get_settings()
        return self.settings

    def reload_settings(self) -> dict[str, Any]:
        """Apply general settings changes (resets limiters to new rate/concurrency values)."""
        self.settings = self.db.get_settings()
        self.ip_limiter = TokenBucket(self.settings["ip_rpm"], self.settings["ip_burst"])
        self.token_limiters.clear()
        self.user_limiters.clear()
        self.user_sems.clear()
        self.backend_sems.clear()
        self.backend_ratelimiters.clear()
        for (name, _url), client in self.http_clients.items():
            cfg = self.backends.get(name)
            if cfg is not None:
                read = float(cfg.get("timeout_sec") or self.settings["stream_timeout_sec"])
                client.timeout = httpx.Timeout(connect=10.0, read=read, write=30.0, pool=10.0)
        return self.settings

    def _backend_concurrency_limit(self, name: str) -> int:
        cfg = self.backends.get(name) or {}
        return max(min(
            int(self.settings["max_concurrency_per_backend"]),
            int(cfg.get("max_concurrency") or 8),
        ), 1)

    def sync_backend_concurrency(self) -> None:
        """Apply live backend concurrency limits in place, preserving active holders."""
        for name, sem in self.backend_sems.items():
            sem.set_limit(self._backend_concurrency_limit(name))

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

    def backend_scope(self, name: str) -> str:
        cfg = self.backends.get(name)
        return str((cfg or {}).get("scope") or name).strip().lower() or name

    def backend_urls(self, name: str) -> list[str]:
        cfg = self.backend_config(name)
        if not cfg:
            return []
        return list(cfg.get("upstreams") or ([cfg["upstream_url"]] if cfg["upstream_url"] else []))

    async def get_upstream_client(self, name: str, url: str) -> httpx.AsyncClient:
        """Return (and lazily create) an HTTP client pinned to one upstream URL."""
        key = (name, url)
        loop_id = id(asyncio.get_running_loop())
        client = self.http_clients.get(key)
        if client is None or getattr(client, "_bound_loop_id", loop_id) != loop_id:
            cfg = self.backends.get(name)
            read = float((cfg or {}).get("timeout_sec") or self.settings["stream_timeout_sec"])
            client = httpx.AsyncClient(
                base_url=url,
                verify=cfg["verify_tls"] if cfg else True,
                timeout=httpx.Timeout(connect=10.0, read=read, write=30.0, pool=10.0),
                follow_redirects=False,
            )
            client._bound_loop_id = loop_id  # type: ignore[attr-defined]
            self.http_clients[key] = client
        return client

    async def reset_upstream_client(self, name: str, url: str) -> None:
        """Close and drop a pooled HTTP client so the next retry uses a fresh socket."""
        client = self.http_clients.pop((name, url), None)
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass

    async def get_backend_semaphore(self, name: str) -> ResizableSemaphore:
        async with self.backend_limiter_lock:
            sem = self.backend_sems.get(name)
            if sem is None:
                sem = ResizableSemaphore(self._backend_concurrency_limit(name))
                self.backend_sems[name] = sem
            return sem

    async def get_backend_ratelimiter(self, name: str) -> TokenBucket | None:
        """Optional per-backend token bucket (rpm/burst) configured in config.yaml."""
        cfg = self.backends.get(name) or {}
        rpm = int(cfg.get("rate_limit_rpm") or 0)
        burst = int(cfg.get("rate_limit_burst") or 0)
        if rpm <= 0:
            return None
        async with self.backend_limiter_lock:
            bucket = self.backend_ratelimiters.get(name)
            if bucket is None or (
                int(bucket.rate_per_sec * 60), int(bucket.capacity)
            ) != (rpm, max(burst, 1)):
                bucket = TokenBucket(rpm, burst)
                self.backend_ratelimiters[name] = bucket
            return bucket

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

    # ------------------------------------------------------- upstream health

    @staticmethod
    def _disabled_entry(name: str, urls: list[str], health_path: str = "/health") -> dict[str, Any]:
        return {
            "name": name,
            "status": "disabled",
            "enabled": False,
            "health_path": health_path,
            "latency_ms": None,
            "error": "",
            "upstreams": [
                {"url": safe_upstream_url(u), "status": "disabled", "latency_ms": None, "error": "backend disabled"}
                for u in urls
            ],
            "healthy_upstreams": 0,
            "upstreams_count": len(urls),
            "degraded": False,
        }

    def _build_entry(self, name: str, cfg: dict[str, Any], urls: list[str]) -> dict[str, Any]:
        ups = []
        for url in urls:
            cached = self.upstream_health.get((name, url))
            if cached is None:
                ups.append({"url": safe_upstream_url(url), "status": "unknown", "latency_ms": None, "error": ""})
            else:
                ups.append(dict(cached))
        healthy = [u for u in ups if u["status"] == "up"]
        latencies = [u["latency_ms"] for u in healthy if u["latency_ms"] is not None]
        errors = [u["error"] for u in ups if u["status"] == "down" and u["error"]]
        return {
            "name": name,
            "status": "up" if healthy else "down",
            "enabled": True,
            "health_path": cfg.get("health_path", "/health"),
            "latency_ms": min(latencies) if latencies else None,
            "error": "" if healthy else "; ".join(errors[:3]),
            "upstreams": ups,
            "healthy_upstreams": len(healthy),
            "upstreams_count": len(ups),
            "degraded": bool(healthy) and len(healthy) < len(ups),
        }

    def record_upstream_outcome(
        self,
        name: str,
        url: str,
        status: str,
        latency_ms: float,
        error: str = "",
    ) -> None:
        """Record a proxy attempt's outcome so /overview reflects live upstream health."""
        self.upstream_health[(name, url)] = {
            "url": safe_upstream_url(url),
            "status": status,
            "latency_ms": round(latency_ms, 1),
            "error": str(error or "")[:200],
        }
        cached = self.probe_cache.get(name)
        if cached is not None:
            cfg = self.backend_config(name)
            if cfg is not None:
                self.probe_cache[name] = (cached[0], self._build_entry(name, cfg, self.backend_urls(name)))

    async def _probe_upstream(self, name: str, cfg: dict[str, Any], url: str) -> dict[str, Any]:
        t0 = time.monotonic()
        headers = {}
        host_header = cfg.get("host_header") or ""
        if host_header:
            headers["Host"] = host_header
        try:
            client = await self.get_upstream_client(name, url)
            resp = await client.get(
                cfg.get("health_path") or "/health",
                headers=headers,
                timeout=httpx.Timeout(connect=2.0, read=2.0, write=2.0, pool=2.0),
            )
            # Strict: ONLY 2xx is healthy. 3xx/403/404/5xx are all DOWN.
            status = "up" if 200 <= resp.status_code < 300 else "down"
            err = "" if status == "up" else f"HTTP {resp.status_code}"
        except Exception as exc:
            status, err = "down", type(exc).__name__
        return {
            "url": safe_upstream_url(url),
            "status": status,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "error": err,
        }

    async def probe_backends(self, force: bool = False) -> list[dict[str, Any]]:
        """Best-effort lightweight per-upstream reachability probes (URLs sanitized)."""
        now = time.monotonic()
        names = sorted(self.backends)

        async def _one(name: str) -> dict[str, Any]:
            cfg = self.backend_config(name)
            assert cfg is not None
            urls = self.backend_urls(name)
            if not cfg["enabled"] or not urls:
                entry = self._disabled_entry(name, urls, cfg.get("health_path", "/health"))
                self.probe_cache[name] = (now, entry)
                return entry
            cached = self.probe_cache.get(name)
            if not force and cached and now - cached[0] < 35.0:
                return cached[1]
            probes = await asyncio.gather(*(self._probe_upstream(name, cfg, u) for u in urls))
            for url, probe in zip(urls, probes):
                self.upstream_health[(name, url)] = probe
            entry = self._build_entry(name, cfg, urls)
            self.probe_cache[name] = (now, entry)
            return entry

        return list(await asyncio.gather(*(_one(n) for n in names)))

    def inflight_list(self) -> list[dict[str, Any]]:
        return sorted(self.inflight.values(), key=lambda x: x.get("started_ts", ""))

    def publish_event(self, event: str, data: dict[str, Any]) -> None:
        self.hub.publish(event, data)
