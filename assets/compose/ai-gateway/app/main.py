"""AI Gateway v2.4 — FastAPI admin dashboard + unified /v1/* & failover streaming reverse proxy."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth import (
    CSRF_COOKIE,
    DEFAULT_ADMIN_USERNAME,
    LOCKOUT_SEC,
    MAX_LOGIN_FAILS,
    SESSION_COOKIE,
    SESSION_TTL_SEC,
    LoginGuard,
    SessionManager,
    verify_password,
    verify_username,
)
from app.db import Database, meta_config_merged, utc_now
from app.runtime import GatewayState, ResizableSemaphore, request_timeout_kwargs
from app.studio import (
    STUDIO_CAPABILITIES,
    build_meta_config_registry,
    build_studio_schema,
    effective_max_body_bytes,
    execute_studio_request,
    filter_studio_schema_for_token,
    invalidate_studio_schema,
    meta_scope_for_path,
    request_timeout_override,
)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(message)s")
log = logging.getLogger("ai-gateway")

ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")

HOP_BY_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
    "authorization", "x-api-key", "content-length", "content-encoding",
    "origin", "referer", "cookie",
}


def _strip_upstream_header(name: str) -> bool:
    low = name.lower()
    return low in HOP_BY_HOP_HEADERS or low.startswith(("sec-fetch-", "sec-ch-"))

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-XSS-Protection": "0",
}

PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


class SecurityHeadersMiddleware:
    """Pure-ASGI middleware: adds headers without buffering SSE streams."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS.items():
                    headers.setdefault(key, value)
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            return os.getenv(m.group(1), m.group(2) if m.group(2) is not None else "")
        return ENV_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def _load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path or os.getenv("AI_GATEWAY_CONFIG", "/app/config.yaml"))
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return _expand_env(raw)


def _bool(value: Any, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _parse_upstreams(value: Any) -> list[str]:
    """Normalize a YAML list or comma-separated env var into ordered unique URLs."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, (list, tuple)):
        parts = [str(p) for p in value]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        url = str(part or "").strip().rstrip("/")
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


BACKEND_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
FAILOVER_STATUS_CODES = {502, 503, 504}
CATALOG_TTL_SEC = 60.0


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()[:128]
    return (request.client.host if request.client else "unknown")[:128]


def _set_admin_cookies(resp: JSONResponse, session: str, csrf: str, secure: bool) -> None:
    resp.set_cookie(
        SESSION_COOKIE, session, httponly=True, secure=secure,
        samesite="strict", path="/", max_age=SESSION_TTL_SEC,
    )
    resp.set_cookie(
        CSRF_COOKIE, csrf, httponly=False, secure=secure,
        samesite="strict", path="/", max_age=SESSION_TTL_SEC,
    )


def _clear_admin_cookies(resp: JSONResponse, secure: bool) -> None:
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        resp.delete_cookie(name, path="/", secure=secure, samesite="strict")


def _public_token(row: dict[str, Any]) -> dict[str, Any]:
    """Never expose stored SHA-256 hashes through the admin API."""
    return {k: v for k, v in row.items() if k != "token_hash"}


def _err(detail: str, status_code: int, retry_after: float | None = None) -> JSONResponse:
    headers = {"Retry-After": str(max(int(retry_after or 0), 1))} if retry_after else None
    return JSONResponse({"detail": detail}, status_code=status_code, headers=headers)


def _extract_catalog_names(payload: Any, kind: str) -> list[str]:
    """Extract model IDs from /v1/models or capability names from /capabilities."""
    names: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, str):
            text = value.strip()
        elif isinstance(value, dict):
            text = str(value.get("id") or value.get("name") or value.get("capability") or "").strip()
        else:
            return
        if text and len(text) <= 256 and text not in seen:
            seen.add(text)
            names.append(text)

    if isinstance(payload, list):
        for item in payload:
            add(item)
    elif isinstance(payload, dict):
        if kind == "capabilities":
            container = payload.get("capabilities")
            if isinstance(container, dict):
                for key, val in container.items():
                    add(key)
                    if isinstance(val, list):
                        for sub in val:
                            add(sub)
            elif isinstance(container, list):
                for item in container:
                    add(item)
            for key in ("models", "data", "tools", "skills", "providers"):
                candidate = payload.get(key)
                if isinstance(candidate, list):
                    for item in candidate:
                        add(item)
            if not names:
                for key, val in payload.items():
                    if key.lower() in {"status", "ok", "version", "name", "error", "healthy"}:
                        continue
                    add(key)
                    if isinstance(val, list):
                        for sub in val:
                            add(sub)
        else:
            for key in ("data", "models", "items"):
                candidate = payload.get(key)
                if isinstance(candidate, list):
                    for item in candidate:
                        add(item)
            if not names:
                add(payload)
    return names[:200]


def _upstream_headers(cfg: dict[str, Any]) -> dict[str, str]:
    """Headers applied to health probes, discovery and proxied upstream requests."""
    headers: dict[str, str] = {}
    host_header = cfg.get("host_header") or ""
    if host_header:
        headers["Host"] = host_header
    if cfg.get("upstream_api_key"):
        headers["Authorization"] = f"Bearer {cfg['upstream_api_key']}"
    return headers


def _model_info_name(item: dict[str, Any]) -> str:
    for key in ("model_name", "id", "name"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


async def _fetch_model_info(
    cfg: dict[str, Any],
    *,
    gw: GatewayState | None = None,
    name: str = "",
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch LiteLLM /v1/model/info from upstreams that expose it; return (items, supported)."""
    headers = _upstream_headers(cfg)
    short_timeout = httpx.Timeout(connect=2.0, read=3.0, write=2.0, pool=2.0)
    for url in cfg["upstreams"]:
        try:
            if gw is not None and name:
                client = await gw.get_upstream_client(name, url)
                resp = await client.get("/v1/model/info", headers=headers, timeout=short_timeout)
            else:
                async with httpx.AsyncClient(
                    base_url=url,
                    verify=cfg["verify_tls"],
                    timeout=short_timeout,
                    follow_redirects=False,
                ) as client:
                    resp = await client.get("/v1/model/info", headers=headers)
            if resp.status_code == 404:
                return [], False
            if resp.status_code >= 400:
                continue
            payload = resp.json()
            if isinstance(payload, dict):
                data = payload.get("data")
                if isinstance(data, list):
                    return [d for d in data if isinstance(d, dict)], True
                if "model_name" in payload or "model_info" in payload:
                    return [payload], True
            elif isinstance(payload, list):
                return [d for d in payload if isinstance(d, dict)], True
            return [], False
        except Exception:
            continue
    return [], False


async def _fetch_catalog(
    cfg: dict[str, Any],
    *,
    gw: GatewayState | None = None,
    name: str = "",
) -> tuple[list[str], str]:
    """Fetch discovery data from the first reachable upstream in priority order."""
    path = cfg["discovery_path"]
    kind = cfg["discovery_kind"]
    last_err = "no upstreams"
    headers = _upstream_headers(cfg)
    short_timeout = httpx.Timeout(connect=2.0, read=3.0, write=2.0, pool=2.0)
    for url in cfg["upstreams"]:
        try:
            if gw is not None and name:
                client = await gw.get_upstream_client(name, url)
                resp = await client.get(path, headers=headers, timeout=short_timeout)
            else:
                async with httpx.AsyncClient(
                    base_url=url,
                    verify=cfg["verify_tls"],
                    timeout=short_timeout,
                    follow_redirects=False,
                ) as client:
                    resp = await client.get(path, headers=headers)
            if resp.status_code >= 400:
                last_err = f"HTTP {resp.status_code}"
                continue
            try:
                payload = resp.json()
            except ValueError:
                last_err = "Invalid JSON"
                continue
            return _extract_catalog_names(payload, kind), ""
        except Exception as exc:
            last_err = type(exc).__name__
    return [], last_err


def _extract_model(body: bytes, content_type: str) -> str:
    ct = content_type.lower()
    if not body or (ct and "json" not in ct and not body.lstrip().startswith(b"{")):
        return ""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return ""
    if isinstance(payload, dict):
        model = payload.get("model")
        if isinstance(model, str):
            return model.strip()[:256]
    return ""


def _authenticate_token(request: Request, gw: GatewayState) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str, int]:
    auth = request.headers.get("authorization", "")
    raw = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not raw:
        raw = (request.headers.get("x-api-key") or "").strip()
    if not raw or len(raw) > 512:
        return None, None, "Missing API token", 401
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    candidates = gw.db.find_token_by_prefix(raw[:12])
    tok = None
    for cand in candidates:
        if hmac.compare_digest(cand["token_hash"], digest):
            tok = cand
            break
    if tok is None:
        return None, None, "Invalid API token", 401
    user = gw.db.get_user(tok["user_id"])
    if not user or user["status"] != "active":
        return tok, user, "User account is blocked", 403
    if tok["status"] == "blocked":
        return tok, user, "Token is blocked", 403
    if tok["status"] == "revoked":
        return tok, user, "Token is revoked", 403
    if tok["expires_at"] and tok["expires_at"] <= utc_now():
        return tok, user, "Token expired", 403
    return tok, user, "", 200


def create_app(config_path: str | Path | None = None) -> FastAPI:
    """Build an isolated gateway application (used by uvicorn and pytest)."""
    config = _load_config(config_path)
    limits_cfg = config.get("limits") or {}
    backends: dict[str, dict[str, Any]] = {}
    for name, bcfg in (config.get("backends") or {}).items():
        name = str(name)
        if not isinstance(bcfg, dict) or not BACKEND_NAME_PATTERN.fullmatch(name):
            continue
        # Priority order: upstream_url first, then any additional upstreams
        # (comma-separated env string or YAML list). Deduplicate while preserving order.
        urls = _parse_upstreams(bcfg.get("upstream_url")) + _parse_upstreams(bcfg.get("upstreams"))
        unique_urls: list[str] = []
        for u in urls:
            if u not in unique_urls:
                unique_urls.append(u)
        discovery_path = str(bcfg.get("discovery_path") or "/v1/models").strip()
        if not discovery_path.startswith("/"):
            discovery_path = "/" + discovery_path
        health_path = str(bcfg.get("health_path") or "/health").strip()
        if not health_path.startswith("/"):
            health_path = "/" + health_path
        scope = str(bcfg.get("scope") or name).strip().lower() or name
        kind = "capabilities" if "capabilities" in discovery_path.lower() else "models"
        enabled = _bool(bcfg.get("enabled"), False) and bool(unique_urls)
        openai_compatible = bcfg.get("openai_compatible")
        if openai_compatible is None:
            openai_compatible = kind == "models"
        static_models = bcfg.get("models") or []
        if isinstance(static_models, str):
            static_models = [m.strip() for m in static_models.split(",") if m.strip()]
        elif isinstance(static_models, (list, tuple)):
            static_models = [str(m).strip() for m in static_models if str(m).strip()]
        else:
            static_models = []
        backends[name] = {
            "enabled": enabled,
            "upstream_url": unique_urls[0] if unique_urls else "",
            "upstreams": unique_urls,
            "verify_tls": _bool(bcfg.get("verify_tls"), True),
            "timeout_sec": float(bcfg.get("timeout_sec") or limits_cfg.get("stream_timeout_sec") or 600),
            "max_concurrency": int(bcfg.get("max_concurrency") or limits_cfg.get("max_concurrency_per_backend") or 8),
            "strip_prefix": _bool(bcfg.get("strip_prefix"), True),
            "upstream_api_key": str(bcfg.get("upstream_api_key") or "").strip(),
            "host_header": str(bcfg.get("host_header") or "").strip(),
            "openai_compatible": _bool(openai_compatible, False),
            "models": list(dict.fromkeys(static_models))[:200],
            "discovery_path": discovery_path,
            "discovery_kind": kind,
            "health_path": health_path,
            "scope": scope,
            "rate_limit_rpm": max(int(bcfg.get("rate_limit_rpm") or 0), 0),
            "rate_limit_burst": max(int(bcfg.get("rate_limit_burst") or 0), 0),
            "test_path": str(bcfg.get("test_path") or "/v1/chat/completions").strip(),
        }

    initial_limits = dict(limits_cfg)
    if "token_rpm" in initial_limits:
        initial_limits["default_token_rpm"] = initial_limits["token_rpm"]
    if "token_burst" in initial_limits:
        initial_limits["default_token_burst"] = initial_limits["token_burst"]
    db = Database()
    db.init(initial=initial_limits)
    secret = os.getenv("AI_GATEWAY_SESSION_SECRET", "").strip()
    session = SessionManager(secret) if len(secret) >= 16 else None
    admin_hash = os.getenv("AI_GATEWAY_ADMIN_PASSWORD_HASH", "").strip() or None
    admin_username = (
        os.getenv("AI_GATEWAY_ADMIN_USERNAME", "").strip() or DEFAULT_ADMIN_USERNAME
    )
    secure_cookies = not _bool(os.getenv("AI_GATEWAY_INSECURE_COOKIES"), False)

    auth_cfg = config.get("auth") or {}
    lockout_enabled = _bool(
        auth_cfg.get("lockout_enabled")
        if "lockout_enabled" in auth_cfg
        else os.getenv("AI_GATEWAY_LOCKOUT_ENABLED"),
        False,
    )
    lockout_seconds = int(
        auth_cfg.get("lockout_seconds")
        or os.getenv("AI_GATEWAY_LOCKOUT_SECONDS")
        or LOCKOUT_SEC
    )
    lockout_max_attempts = int(
        auth_cfg.get("lockout_max_attempts")
        or os.getenv("AI_GATEWAY_LOCKOUT_MAX_ATTEMPTS")
        or MAX_LOGIN_FAILS
    )

    gw = GatewayState(
        db=db,
        config=config,
        backends=backends,
        admin_password_hash=admin_hash,
        admin_username=admin_username,
        session=session,
        secure_cookies=secure_cookies,
        www_dir=os.getenv("AI_GATEWAY_WWW_DIR", "/app/www"),
        login_guard=LoginGuard(
            max_fails=lockout_max_attempts,
            lockout_sec=lockout_seconds,
            enabled=lockout_enabled,
        ),
    )
    gw.reload_settings()

    # Declarative Studio v5 registry: capability scopes plus configured backend
    # scopes, with original config.yaml backend limits kept as immutable defaults
    # and legacy global settings as fallback for backends without explicit limits.
    base_backend_defaults = {
        name: (
            float(cfg.get("timeout_sec") or gw.settings["stream_timeout_sec"]),
            int(cfg.get("max_concurrency") or gw.settings["max_concurrency_per_backend"]),
        )
        for name, cfg in gw.backends.items()
    }
    meta_registry = build_meta_config_registry(gw, base_backend_defaults)

    def sync_meta_runtime() -> None:
        """Apply live meta-config timeout/concurrency overrides without resetting limiters."""
        overrides = gw.db.get_meta_config_overrides()
        merged = meta_config_merged(meta_registry, overrides)
        for name, cfg in gw.backends.items():
            limits = (merged.get(name) or {}).get("limits") or {}
            if "timeout_sec" in limits:
                cfg["timeout_sec"] = float(limits["timeout_sec"])
            if "max_concurrency" in limits:
                cfg["max_concurrency"] = int(limits["max_concurrency"])
        gw.refresh_settings()
        gw.sync_backend_concurrency()
        invalidate_studio_schema(gw)

    sync_meta_runtime()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        for name, cfg in gw.backends.items():
            for url in cfg["upstreams"]:
                read = float(cfg.get("timeout_sec") or gw.settings["stream_timeout_sec"])
                gw.http_clients[(name, url)] = httpx.AsyncClient(
                    base_url=url,
                    verify=cfg["verify_tls"],
                    timeout=httpx.Timeout(connect=10.0, read=read, write=30.0, pool=10.0),
                    follow_redirects=False,
                )
        async def _background_poller() -> None:
            interval = max(5.0, float(os.getenv("AI_GATEWAY_POLL_INTERVAL_SEC", "25")))
            initial_delay = max(0.0, float(os.getenv("AI_GATEWAY_POLL_INITIAL_DELAY_SEC", "1.5")))
            if initial_delay > 0:
                await asyncio.sleep(initial_delay)
            while True:
                try:
                    await gw.probe_backends(force=True)
                    now = time.monotonic()

                    async def _refresh_one(bname: str, bcfg: dict[str, Any]) -> None:
                        if not bcfg.get("enabled") or not bcfg.get("upstreams"):
                            return
                        items, err = await _fetch_catalog(bcfg, gw=gw, name=bname)
                        prev = gw.catalog_cache.get(bname)
                        if err and prev and prev[1].get("items"):
                            gw.catalog_cache[bname] = (now, {"items": prev[1]["items"], "catalog_error": err})
                        else:
                            gw.catalog_cache[bname] = (now, {"items": items, "catalog_error": err})

                    await asyncio.gather(*(_refresh_one(n, c) for n, c in gw.backends.items()))
                    await build_studio_schema(gw, refresh=True, meta_registry=meta_registry)
                    await asyncio.to_thread(gw.db.flush_touches)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.debug("background poller tick failed: %s", exc)
                await asyncio.sleep(interval)

        poller_enabled = os.getenv("AI_GATEWAY_POLLER_ENABLED", "true").strip().lower() not in ("0", "false", "no")
        poller_task = asyncio.create_task(_background_poller()) if poller_enabled else None
        log.info(json.dumps({
            "event": "startup",
            "db": gw.db.path,
            "backends": sorted(gw.backends),
            "admin_configured": bool(gw.session and gw.admin_password_hash),
            "tokens_in_db": gw.db.metrics()["total_tokens"],
            "poller_enabled": poller_enabled,
        }))
        try:
            yield
        finally:
            if poller_task is not None:
                poller_task.cancel()
                try:
                    await poller_task
                except asyncio.CancelledError:
                    pass
            try:
                gw.db.flush_touches()
            except Exception:
                pass
            for client in gw.http_clients.values():
                await client.aclose()
            gw.http_clients.clear()

    app = FastAPI(
        title="AI Gateway",
        version="2.4",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.gw = gw
    app.add_middleware(SecurityHeadersMiddleware)

    # ------------------------------------------------------------------ helpers

    def admin_read(request: Request) -> dict[str, Any]:
        if not gw.session or not gw.admin_password_hash:
            raise HTTPException(status_code=503, detail="Admin authentication not configured")
        payload = gw.session.verify(request.cookies.get(SESSION_COOKIE))
        if payload is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return payload

    def admin_write(request: Request) -> dict[str, Any]:
        payload = admin_read(request)
        if not gw.login_guard.verify_csrf(
            request.headers.get("x-csrf-token"),
            request.cookies.get(CSRF_COOKIE),
            payload["csrf"],
        ):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
        return payload

    async def _json_body(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Invalid JSON body") from None
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        return data

    # --------------------------------------------------------------- static UI

    www_path = Path(gw.www_dir)

    @app.get("/", include_in_schema=False)
    async def ui_index() -> FileResponse:
        index = www_path / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=404, detail="Dashboard UI not installed")
        return FileResponse(index, media_type="text/html; charset=utf-8")

    @app.get("/studio", include_in_schema=False)
    async def ui_studio(request: Request) -> Response:
        """Standalone agnostic Studio — any active Bearer token may enter.

        A supplied Authorization / X-API-Key is strictly validated; browsers may
        load the shell and supply their Bearer token in sessionStorage (never
        localStorage) for Token Simulation Mode.
        """
        has_header = bool(request.headers.get("authorization") or request.headers.get("x-api-key"))
        if has_header:
            _tok, _user, err, code = _authenticate_token(request, gw)
            if code != 200:
                return _err(err, code)
        index = www_path / "studio.html"
        if not index.is_file():
            raise HTTPException(status_code=404, detail="Studio UI not installed")
        resp = FileResponse(index, media_type="text/html; charset=utf-8")
        resp.headers["X-Studio-Mode"] = "bearer" if has_header else "token-gate"
        return resp

    @app.get("/studio/capabilities", include_in_schema=False)
    async def studio_capabilities() -> JSONResponse:
        """Agnostic capability map (no admin state or credentials)."""
        return JSONResponse({"capabilities": STUDIO_CAPABILITIES})

    @app.get("/studio/schema", include_in_schema=False)
    async def studio_schema(request: Request, refresh: bool = False) -> JSONResponse:
        """Studio v4 live-discovered UI schema (Admin session or authenticated Bearer token).

        Introspects all enabled backends in parallel with a 30s TTL cache. Bearer
        callers receive only in-scope backends and token-allowed models.
        """
        has_bearer = bool(request.headers.get("authorization") or request.headers.get("x-api-key"))
        tok: dict[str, Any] | None = None
        if has_bearer:
            tok, _user, err, code = _authenticate_token(request, gw)
            if code != 200:
                return _err(err, code)
        else:
            payload = gw.session.verify(request.cookies.get(SESSION_COOKIE)) if (
                gw.session and gw.admin_password_hash
            ) else None
            if payload is None:
                return _err("Authentication required", 401)
        full, cached = await build_studio_schema(gw, refresh=refresh, meta_registry=meta_registry)
        if tok is not None:
            body = filter_studio_schema_for_token(full, tok, gw)
            body["cached"] = cached
        else:
            body = {**full, "auth_mode": "admin", "cached": cached}
        resp = JSONResponse(body)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    if www_path.is_dir():
        app.mount("/static", StaticFiles(directory=str(www_path)), name="static")

    # ----------------------------------------------------------- public health

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @app.get("/ready")
    async def ready() -> JSONResponse:
        admin_ok = bool(gw.session and gw.admin_password_hash)
        configured = sum(1 for b in gw.backends.values() if b["upstreams"])
        return JSONResponse({
            "status": "ready" if admin_ok and configured else "degraded",
            "backends_configured": configured,
            "backends_enabled": sum(1 for n in gw.backends if gw.backend_enabled(n)),
            "admin_configured": admin_ok,
        })

    # --------------------------------------------------------------- admin auth

    @app.post("/api/admin/login")
    async def admin_login(request: Request) -> JSONResponse:
        if not gw.session or not gw.admin_password_hash:
            raise HTTPException(status_code=503, detail="Admin authentication not configured")
        ip = _client_ip(request)
        lock = gw.login_guard.lock_remaining(ip)
        if lock:
            return _err(f"Too many failed logins; try again in {lock}s", 429, lock)
        body = await _json_body(request)
        username = body.get("username")
        password = body.get("password")
        if not isinstance(password, str):
            password = ""
        # Always run password verification to keep username/password failures uniform.
        username_ok = verify_username(username, gw.admin_username)
        password_ok = verify_password(password, gw.admin_password_hash)
        if not (username_ok and password_ok):
            lock = gw.login_guard.record_failure(ip)
            if lock:
                return _err(f"Too many failed logins; try again in {lock}s", 429, lock)
            return _err("Invalid credentials", 401)
        gw.login_guard.reset(ip)
        session, csrf, exp = gw.session.create()
        resp = JSONResponse({"ok": True, "csrf": csrf, "expires_at": exp})
        _set_admin_cookies(resp, session, csrf, gw.secure_cookies)
        return resp

    @app.post("/api/admin/logout")
    async def admin_logout(_: dict = Depends(admin_write)) -> JSONResponse:
        resp = JSONResponse({"ok": True})
        _clear_admin_cookies(resp, gw.secure_cookies)
        return resp

    @app.get("/api/admin/me")
    async def admin_me(payload: dict = Depends(admin_read)) -> JSONResponse:
        return JSONResponse({
            "authenticated": True,
            "csrf": payload["csrf"],
            "expires_at": payload["exp"],
        })

    # ------------------------------------------------------------ admin studio

    @app.post("/api/admin/studio/execute")
    async def studio_execute(request: Request, _: dict = Depends(admin_write)) -> Response:
        """Admin-authenticated Studio execution: JSON, multipart and SSE passthrough."""
        return await execute_studio_request(
            request, gw,
            hop_by_hop=HOP_BY_HOP_HEADERS,
            fetch_catalog=_fetch_catalog,
            err=_err,
            meta_registry=meta_registry,
        )

    @app.get("/api/admin/overview")
    async def admin_overview(_: dict = Depends(admin_read)) -> JSONResponse:
        metrics, recent, backends = await asyncio.gather(
            asyncio.to_thread(gw.db.metrics),
            asyncio.to_thread(gw.db.list_logs, limit=8),
            gw.probe_backends(),
        )
        return JSONResponse({
            "metrics": metrics,
            "inflight_count": len(gw.inflight),
            "inflight": gw.inflight_list(),
            "backends": backends,
            "recent": recent["items"],
            "server_time": utc_now(),
        })

    @app.get("/api/admin/catalog")
    async def admin_catalog(refresh: bool = False, _: dict = Depends(admin_read)) -> JSONResponse:
        """Live backend status + dynamically discovered models / capabilities (cached briefly)."""
        now = time.monotonic()
        probes = {b["name"]: b for b in await gw.probe_backends(force=refresh)}
        used_cache = False

        async def build(name: str, cfg: dict[str, Any]) -> dict[str, Any]:
            nonlocal used_cache
            probe = probes[name]
            path = cfg["discovery_path"]
            kind = cfg["discovery_kind"]
            cached = gw.catalog_cache.get(name)
            if not probe["enabled"] or not cfg["upstreams"]:
                items = cached[1]["items"] if cached else []
                err = ""
                from_cache = bool(cached)
            elif not refresh and cached and now - cached[0] < CATALOG_TTL_SEC:
                items, err = cached[1]["items"], cached[1]["catalog_error"]
                from_cache = True
                used_cache = True
            else:
                items, err = await _fetch_catalog(cfg, gw=gw, name=name)
                if err and cached and cached[1].get("items"):
                    items = cached[1]["items"]
                from_cache = False
                gw.catalog_cache[name] = (now, {"items": items, "catalog_error": err})
            return {
                "name": name,
                "enabled": probe["enabled"],
                "status": probe["status"],
                "latency_ms": probe["latency_ms"],
                "error": probe["error"],
                "upstreams": probe["upstreams"],
                "discovery_path": path,
                "health_path": cfg["health_path"],
                "scope": cfg["scope"],
                "rate_limit_rpm": cfg["rate_limit_rpm"],
                "kind": kind,
                "test_path": cfg["test_path"],
                "models": items if kind == "models" else [],
                "capabilities": items if kind == "capabilities" else [],
                "items": items,
                "catalog_error": err,
                "cached": from_cache,
            }

        backends = list(await asyncio.gather(*(build(n, c) for n, c in sorted(gw.backends.items()))))
        return JSONResponse({
            "backends": backends,
            "scopes": [b["name"] for b in backends],
            "cached": used_cache,
            "refreshed": bool(refresh),
            "server_time": utc_now(),
        })

    @app.get("/api/admin/stream")
    async def admin_stream(_: dict = Depends(admin_read)) -> StreamingResponse:
        async def events():
            q = gw.hub.subscribe()
            last_hb = time.monotonic()
            try:
                snap_metrics, snap_backends = await asyncio.gather(
                    asyncio.to_thread(gw.db.metrics),
                    gw.probe_backends(),
                )
                yield (
                    f"event: snapshot\ndata: {json.dumps({'metrics': snap_metrics, 'inflight': gw.inflight_list(), 'backends': snap_backends}, separators=(',', ':'))}\n\n"
                )
                while True:
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=5.0)
                        yield msg
                        last_hb = time.monotonic()
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                    if time.monotonic() - last_hb >= 15.0:
                        hb_metrics = await asyncio.to_thread(gw.db.metrics)
                        yield (
                            f"event: metrics\ndata: {json.dumps({'metrics': hb_metrics, 'inflight_count': len(gw.inflight)}, separators=(',', ':'))}\n\n"
                        )
                        last_hb = time.monotonic()
            finally:
                gw.hub.unsubscribe(q)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ----------------------------------------------------------- admin users

    @app.get("/api/admin/users")
    async def list_users(_: dict = Depends(admin_read)) -> JSONResponse:
        return JSONResponse({"items": await asyncio.to_thread(gw.db.list_users)})

    @app.post("/api/admin/users", status_code=201)
    async def create_user(request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        try:
            user = gw.db.create_user(
                name=body.get("name", ""),
                note=body.get("note", ""),
                status=body.get("status", "active"),
                rpm_limit=body.get("rpm_limit"),
                burst_limit=body.get("burst_limit"),
                concurrency_limit=body.get("concurrency_limit"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise HTTPException(status_code=409, detail="User name already exists") from None
            raise
        return JSONResponse(user, status_code=201)

    @app.put("/api/admin/users/{user_id}")
    async def update_user(user_id: int, request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        try:
            user = gw.db.update_user(user_id, body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise HTTPException(status_code=409, detail="User name already exists") from None
            raise
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        return JSONResponse(user)

    @app.post("/api/admin/users/{user_id}/status")
    async def set_user_status(user_id: int, request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        try:
            user = gw.db.update_user(user_id, {"status": body.get("status", "")})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        return JSONResponse(user)

    @app.delete("/api/admin/users/{user_id}")
    async def delete_user(user_id: int, _: dict = Depends(admin_write)) -> JSONResponse:
        if not gw.db.delete_user(user_id):
            raise HTTPException(status_code=404, detail="User not found")
        return JSONResponse({"ok": True})

    # ---------------------------------------------------------- admin tokens

    @app.get("/api/admin/tokens")
    async def list_tokens(_: dict = Depends(admin_read)) -> JSONResponse:
        rows = await asyncio.to_thread(gw.db.list_tokens)
        return JSONResponse({"items": [_public_token(t) for t in rows]})

    @app.post("/api/admin/tokens", status_code=201)
    async def create_token(request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        raw = "sk-ai-" + secrets.token_urlsafe(36)
        try:
            row = gw.db.create_token(
                user_id=int(body.get("user_id") or 0),
                label=body.get("label", ""),
                prefix=raw[:12],
                token_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                scopes=body.get("scopes") or ["*"],
                allowed_models=body.get("allowed_models") or [],
                rpm_override=body.get("rpm_override"),
                burst_override=body.get("burst_override"),
                expires_at=body.get("expires_at"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        # The plaintext token is returned exactly once and is never persisted.
        return JSONResponse({**_public_token(row), "token": raw, "one_time": True}, status_code=201)

    @app.put("/api/admin/tokens/{token_id}")
    async def update_token(token_id: int, request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        try:
            row = gw.db.update_token(token_id, body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return JSONResponse(_public_token(row))

    @app.post("/api/admin/tokens/{token_id}/status")
    async def set_token_status(token_id: int, request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        try:
            row = gw.db.set_token_status(token_id, body.get("status", ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return JSONResponse(_public_token(row))

    @app.post("/api/admin/tokens/{token_id}/rotate", status_code=201)
    async def rotate_token(token_id: int, _: dict = Depends(admin_write)) -> JSONResponse:
        existing = gw.db.get_token(token_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Token not found")
        raw = "sk-ai-" + secrets.token_urlsafe(36)
        try:
            row = gw.db.rotate_token(
                token_id=token_id,
                prefix=raw[:12],
                token_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return JSONResponse({**_public_token(row), "token": raw, "one_time": True, "rotated_from": token_id}, status_code=201)

    @app.delete("/api/admin/tokens/{token_id}")
    async def delete_token(token_id: int, _: dict = Depends(admin_write)) -> JSONResponse:
        if not gw.db.delete_token(token_id):
            raise HTTPException(status_code=404, detail="Token not found")
        return JSONResponse({"ok": True})

    # ---------------------------------------------------- admin logs/settings

    @app.get("/api/admin/logs")
    async def list_logs(
        user: str | None = None,
        token_prefix: str | None = None,
        backend: str | None = None,
        status: int | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
        _: dict = Depends(admin_read),
    ) -> JSONResponse:
        try:
            data = await asyncio.to_thread(
                gw.db.list_logs,
                user=user, token_prefix=token_prefix, backend=backend, status=status,
                search=search, limit=limit, offset=offset,
            )
            return JSONResponse(data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.get("/api/admin/settings")
    async def get_settings(_: dict = Depends(admin_read)) -> JSONResponse:
        return JSONResponse({
            "settings": gw.settings,
            "backends": [gw.backend_config(name) for name in sorted(gw.backends)],
        })

    @app.put("/api/admin/settings")
    async def put_settings(request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        body = await _json_body(request)
        try:
            gw.db.set_settings(body)
            settings = gw.reload_settings()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse({
            "settings": settings,
            "backends": [gw.backend_config(name) for name in sorted(gw.backends)],
        })

    # --------------------------------------------------------- admin meta-config

    @app.get("/api/admin/meta-config")
    async def admin_meta_config(_: dict = Depends(admin_read)) -> JSONResponse:
        """Live merged meta-config, stored overrides, defaults and field schema."""
        return JSONResponse(gw.db.get_meta_config_bundle(meta_registry))

    @app.patch("/api/admin/meta-config/{scope}")
    async def patch_admin_meta_config(scope: str, request: Request, _: dict = Depends(admin_write)) -> JSONResponse:
        """Atomically apply partial scope limits/parameters overrides."""
        if scope not in meta_registry:
            raise HTTPException(status_code=404, detail=f"Unknown meta-config scope: {scope}")
        body = await _json_body(request)
        try:
            bundle = gw.db.patch_meta_config(scope, body, meta_registry)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        sync_meta_runtime()
        return JSONResponse({
            "scope": bundle["meta_config"][scope],
            "scope_name": scope,
            **bundle,
        })

    @app.post("/api/admin/meta-config/{scope}/reset")
    async def reset_admin_meta_config(scope: str, _: dict = Depends(admin_write)) -> JSONResponse:
        """Atomically clear all stored overrides for one scope."""
        if scope not in meta_registry:
            raise HTTPException(status_code=404, detail=f"Unknown meta-config scope: {scope}")
        try:
            bundle = gw.db.reset_meta_config(scope, meta_registry)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        sync_meta_runtime()
        return JSONResponse({
            "scope": bundle["meta_config"][scope],
            "scope_name": scope,
            **bundle,
        })

    # -------------------------------------------------------------- discovery

    @app.get("/services")
    async def list_services(request: Request) -> JSONResponse:
        tok, user, err, code = _authenticate_token(request, gw)
        if code != 200:
            return _err(err, code)
        assert tok is not None and user is not None
        allowed = [
            name for name in sorted(gw.backends)
            if gw.backend_enabled(name)
            and ("*" in tok["scopes"] or gw.backend_scope(name) in tok["scopes"])
        ]
        return JSONResponse({"services": allowed, "user": user["name"], "token_prefix": tok["prefix"]})

    # ------------------------------------------------------ unified /v1/* router

    def _audit_v1(
        request: Request,
        tok: dict[str, Any] | None,
        user: dict[str, Any] | None,
        model: str,
        status_code: int,
        error: str,
        t0: float,
    ) -> None:
        row = gw.db.insert_log(
            client_ip=_client_ip(request),
            user_id=user["id"] if user else None,
            user_name=user["name"] if user else "",
            token_prefix=tok["prefix"] if tok else "",
            backend="v1",
            model=model,
            method=request.method,
            path=request.url.path[:512],
            status=status_code,
            latency_ms=round((time.monotonic() - t0) * 1000, 1),
            error=error[:500],
        )
        gw.publish_event("request", row)

    def _v1_candidates(tok: dict[str, Any]) -> list[str]:
        """Enabled, in-scope OpenAI-compatible backends in config priority order."""
        scopes = tok["scopes"]
        return [
            name for name in gw.backends
            if gw.backend_enabled(name)
            and gw.backends[name]["openai_compatible"]
            and gw.backend_urls(name)
            and ("*" in scopes or gw.backends[name]["scope"] in scopes)
        ]

    def _model_allowed(tok: dict[str, Any], model: str) -> bool:
        allowed = tok["allowed_models"]
        return not allowed or "*" in allowed or model in allowed

    async def _v1_backend_models(name: str, cfg: dict[str, Any]) -> list[str]:
        if cfg["models"]:
            return cfg["models"]
        now = time.monotonic()
        cached = gw.catalog_cache.get(name)
        if cached and now - cached[0] < CATALOG_TTL_SEC:
            return cached[1]["items"]
        items, err = await _fetch_catalog(cfg, gw=gw, name=name)
        if err and cached and cached[1].get("items"):
            # Stale-while-error: never poison known live models with [] on transient timeout.
            gw.catalog_cache[name] = (now - CATALOG_TTL_SEC + 10.0, {
                "items": cached[1]["items"],
                "catalog_error": err,
            })
            return cached[1]["items"]
        gw.catalog_cache[name] = (now, {"items": items, "catalog_error": err})
        return items

    async def _v1_model_info(name: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        now = time.monotonic()
        cached = gw.model_info_cache.get(name)
        if cached:
            if now - cached[0] < 15.0 and cached[1]:
                return cached[2]
            if now - cached[0] < 60.0 and not cached[1]:
                return []
        items, supported = await _fetch_model_info(cfg, gw=gw, name=name)
        gw.model_info_cache[name] = (now, supported, items)
        return items if supported else []

    async def _v1_authorized(
        request: Request, t0: float
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, JSONResponse | None]:
        ip = _client_ip(request)
        ok, retry = gw.ip_limiter.allow(ip)
        if not ok:
            err = "IP rate limit exceeded"
            _audit_v1(request, None, None, "", 429, err, t0)
            return None, None, _err(err, 429, retry)
        tok, user, err, code = _authenticate_token(request, gw)
        if code != 200:
            _audit_v1(request, tok, user, "", code, err, t0)
            return None, None, _err(err, code)
        assert tok is not None and user is not None
        tlim = await gw.get_token_limiter(tok["id"], tok["rpm_override"], tok["burst_override"])
        ok, retry = tlim.allow(f"tok:{tok['id']}")
        if not ok:
            err = "Token rate limit exceeded"
            _audit_v1(request, tok, user, "", 429, err, t0)
            return None, None, _err(err, 429, retry)
        if user["rpm_limit"] or user["burst_limit"]:
            ulim = await gw.get_user_limiter(user["id"], user["rpm_limit"], user["burst_limit"])
            if ulim is not None:
                ok_u, retry_u = ulim.allow(f"u:{user['id']}")
                if not ok_u:
                    err = "User rate limit exceeded"
                    _audit_v1(request, tok, user, "", 429, err, t0)
                    return None, None, _err(err, 429, retry_u)
        return tok, user, None

    @app.get("/v1/models")
    async def unified_models(request: Request) -> Response:
        """Aggregate OpenAI /v1/models across enabled, in-scope backends."""
        t0 = time.monotonic()
        tok, user, err_resp = await _v1_authorized(request, t0)
        if err_resp is not None:
            return err_resp
        assert tok is not None
        names = _v1_candidates(tok)
        discovered = await asyncio.gather(
            *(_v1_backend_models(n, gw.backend_config(n)) for n in names if gw.backend_config(n))
        )
        data: list[dict[str, Any]] = []
        seen: set[str] = set()
        for name, models in zip([n for n in names if gw.backend_config(n)], discovered):
            for model in models:
                if model in seen or not _model_allowed(tok, model):
                    continue
                seen.add(model)
                data.append({"id": model, "object": "model", "created": 0, "owned_by": name})
        gw.db.touch_token(tok["id"])
        _audit_v1(request, tok, user, "", 200, "", t0)
        return JSONResponse({"object": "list", "data": data})

    @app.get("/v1/model/info")
    async def unified_model_info(request: Request) -> Response:
        """Aggregate LiteLLM /v1/model/info from backends that expose it."""
        t0 = time.monotonic()
        tok, user, err_resp = await _v1_authorized(request, t0)
        if err_resp is not None:
            return err_resp
        assert tok is not None
        names = _v1_candidates(tok)
        configs = [(n, gw.backend_config(n)) for n in names]
        configs = [(n, c) for n, c in configs if c is not None]
        gathered = await asyncio.gather(*(_v1_model_info(n, c) for n, c in configs))
        data: list[dict[str, Any]] = []
        seen: set[str] = set()
        for (name, _cfg), items in zip(configs, gathered):
            for item in items:
                model_name = _model_info_name(item)
                if not model_name or model_name in seen or not _model_allowed(tok, model_name):
                    continue
                seen.add(model_name)
                row = dict(item)
                row.setdefault("owned_by", name)
                data.append(row)
        gw.db.touch_token(tok["id"])
        _audit_v1(request, tok, user, "", 200, "", t0)
        return JSONResponse({"object": "list", "data": data})

    @app.post("/v1/chat/completions")
    @app.post("/v1/completions")
    @app.post("/v1/embeddings")
    async def unified_completion(request: Request) -> Response:
        """Auto-route OpenAI requests by 'model' to the enabled backend owning it."""
        t0 = time.monotonic()
        ip = _client_ip(request)
        ok, retry = gw.ip_limiter.allow(ip)
        if not ok:
            err = "IP rate limit exceeded"
            _audit_v1(request, None, None, "", 429, err, t0)
            return _err(err, 429, retry)
        tok, user, err, code = _authenticate_token(request, gw)
        if code != 200:
            _audit_v1(request, tok, user, "", code, err, t0)
            return _err(err, code)
        assert tok is not None and user is not None

        max_body = int(gw.settings["max_body_bytes"])
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > max_body:
            _audit_v1(request, tok, user, "", 413, "Payload too large", t0)
            return _err("Payload too large", 413)
        body = await request.body()
        if len(body) > max_body:
            _audit_v1(request, tok, user, "", 413, "Payload too large", t0)
            return _err("Payload too large", 413)

        model = _extract_model(body, request.headers.get("content-type", ""))
        if not model:
            err = "Missing 'model' field"
            _audit_v1(request, tok, user, "", 400, err, t0)
            return _err(err, 400)
        if not _model_allowed(tok, model):
            err = "Model not allowed by token"
            _audit_v1(request, tok, user, model, 403, err, t0)
            return _err(err, 403)

        candidates = _v1_candidates(tok)
        if not candidates:
            err = "Token lacks scope for any OpenAI-compatible backend"
            _audit_v1(request, tok, user, model, 403, err, t0)
            return _err(err, 403)

        # Static model lists take precedence, then dynamically discovered catalogs.
        chosen = next((n for n in candidates if model in gw.backends[n]["models"]), None)
        if chosen is None:
            discovered = await asyncio.gather(
                *(_v1_backend_models(n, gw.backend_config(n)) for n in candidates if gw.backend_config(n))
            )
            for name, models in zip([n for n in candidates if gw.backend_config(n)], discovered):
                if model in models:
                    chosen = name
                    break
        if chosen is None:
            err = f"Unknown model '{model}'"
            _audit_v1(request, tok, user, model, 404, err, t0)
            return _err(err, 404)
        resp = await _proxy_request(chosen, request.url.path.lstrip("/"), request)
        auto_model = (request.headers.get("x-gateway-auto-model") or "").strip().lower() in ("1", "true", "yes")
        if resp.status_code in FAILOVER_STATUS_CODES and auto_model:
            try:
                parsed_body = json.loads(body) if body else None
            except ValueError:
                parsed_body = None
            if isinstance(parsed_body, dict):
                for alt in candidates:
                    if alt == chosen:
                        continue
                    alt_cfg = gw.backend_config(alt)
                    if not alt_cfg:
                        continue
                    alt_models = [m for m in await _v1_backend_models(alt, alt_cfg) if _model_allowed(tok, m)]
                    if not alt_models:
                        continue
                    alt_model = alt_models[0]
                    alt_bytes = json.dumps({**parsed_body, "model": alt_model}, separators=(",", ":")).encode("utf-8")
                    alt_resp = await _proxy_request(
                        alt, request.url.path.lstrip("/"), request, override_body=alt_bytes,
                    )
                    if alt_resp.status_code < 500:
                        alt_resp.headers["X-Gateway-Fallback-From"] = chosen
                        alt_resp.headers["X-Gateway-Fallback-Model"] = alt_model
                        return alt_resp
        return resp

    # ------------------------------------------------------------ proxy route

    async def _proxy_request(
        backend: str,
        path: str,
        request: Request,
        *,
        override_body: bytes | None = None,
    ) -> Response:
        t0 = time.monotonic()
        ip = _client_ip(request)
        settings = gw.settings
        audit: dict[str, Any] = {
            "client_ip": ip, "backend": backend[:64], "method": request.method,
            "path": ("/" + path)[:512], "model": "",
        }
        status_code = 500
        error = ""
        streaming = False
        sem: ResizableSemaphore | None = None
        user_sem: asyncio.Semaphore | None = None
        inflight_id: str | None = None

        def finish(code: int, err: str) -> None:
            if sem is not None:
                sem.release()
            if user_sem is not None:
                user_sem.release()
            if inflight_id is not None:
                gw.inflight.pop(inflight_id, None)
                gw.publish_event("inflight", {"inflight": gw.inflight_list(), "count": len(gw.inflight)})
            row = gw.db.insert_log(
                client_ip=audit["client_ip"],
                user_id=audit.get("user_id"),
                user_name=audit.get("user_name", ""),
                token_prefix=audit.get("token_prefix", ""),
                backend=audit["backend"],
                model=audit.get("model", ""),
                method=audit["method"],
                path=audit["path"],
                status=code,
                latency_ms=round((time.monotonic() - t0) * 1000, 1),
                error=err,
            )
            gw.publish_event("request", row)

        try:
            ok, retry = gw.ip_limiter.allow(ip)
            if not ok:
                status_code, error = 429, "IP rate limit exceeded"
                return _err(error, status_code, retry)

            tok, user, err, code = _authenticate_token(request, gw)
            if code != 200:
                status_code, error = code, err
                return _err(error, status_code)
            assert tok is not None and user is not None
            audit.update(user_id=user["id"], user_name=user["name"], token_prefix=tok["prefix"])

            bcfg = gw.backend_config(backend)
            if not bcfg or not bcfg["upstreams"]:
                status_code, error = 404, f"Unknown backend '{backend}'"
                return _err(error, status_code)
            if not bcfg["enabled"]:
                status_code, error = 403, "Backend disabled"
                return _err(error, status_code)

            scopes = tok["scopes"]
            scope = bcfg["scope"]
            if "*" not in scopes and scope not in scopes:
                status_code, error = 403, "Token lacks scope for this backend"
                return _err(error, status_code)

            req_path = f"/{backend}/{path}"
            config_overrides = gw.db.get_meta_config_overrides()
            meta = meta_config_merged(meta_registry, config_overrides)
            cap_scope = meta_scope_for_path(req_path)
            max_body = effective_max_body_bytes(
                gw, req_path, request.headers.get("content-type", ""), meta, config_overrides,
                backend=backend,
            )
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > max_body:
                status_code, error = 413, "Payload too large"
                return _err(error, status_code)
            body = override_body if override_body is not None else await request.body()
            if len(body) > max_body:
                status_code, error = 413, "Payload too large"
                return _err(error, status_code)

            model = _extract_model(body, request.headers.get("content-type", ""))
            audit["model"] = model
            allowed_models = tok["allowed_models"]
            if allowed_models and model and "*" not in allowed_models and model not in allowed_models:
                status_code, error = 403, "Model not allowed by token"
                return _err(error, status_code)

            tlim = await gw.get_token_limiter(
                tok["id"], tok["rpm_override"], tok["burst_override"]
            )
            ok, retry = tlim.allow(f"tok:{tok['id']}")
            if not ok:
                status_code, error = 429, "Token rate limit exceeded"
                return _err(error, status_code, retry)

            if user["rpm_limit"] or user["burst_limit"]:
                ulim = await gw.get_user_limiter(
                    user["id"], user["rpm_limit"], user["burst_limit"]
                )
                if ulim is not None:
                    ok_u, retry_u = ulim.allow(f"u:{user['id']}")
                    if not ok_u:
                        status_code, error = 429, "User rate limit exceeded"
                        return _err(error, status_code, retry_u)

            blim = await gw.get_backend_ratelimiter(backend)
            if blim is not None:
                ok_b, retry_b = blim.allow(f"backend:{backend}")
                if not ok_b:
                    status_code, error = 429, "Backend rate limit exceeded"
                    return _err(error, status_code, retry_b)

            sem = await gw.get_backend_semaphore(backend)
            try:
                if sem.locked():
                    await asyncio.wait_for(sem.acquire(), timeout=2.0)
                else:
                    await sem.acquire()
            except asyncio.TimeoutError:
                sem = None
                status_code, error = 429, "Backend concurrency limit reached"
                return _err(error, status_code)

            if user["concurrency_limit"]:
                user_sem = await gw.get_user_semaphore(user["id"], user["concurrency_limit"])
                if user_sem is not None:
                    try:
                        if user_sem.locked():
                            await asyncio.wait_for(user_sem.acquire(), timeout=2.0)
                        else:
                            await user_sem.acquire()
                    except asyncio.TimeoutError:
                        user_sem = None
                        status_code, error = 429, "User concurrency limit reached"
                        return _err(error, status_code)

            inflight_id = secrets.token_hex(6)
            gw.inflight[inflight_id] = {
                "id": inflight_id,
                "started_ts": utc_now(),
                "client_ip": ip,
                "user_id": user["id"],
                "user_name": user["name"],
                "token_prefix": tok["prefix"],
                "backend": backend,
                "model": model,
                "method": request.method,
                "path": audit["path"],
            }
            gw.publish_event("inflight", {"inflight": gw.inflight_list(), "count": len(gw.inflight)})

            fwd_headers = {
                k: v for k, v in request.headers.items()
                if not _strip_upstream_header(k)
            }
            fwd_headers.update(_upstream_headers(bcfg))

            target_path = f"/{path}" if bcfg["strip_prefix"] else f"/{backend}/{path}"
            if request.url.query:
                target_path = f"{target_path}?{request.url.query}"

            # Priority-ordered upstreams: fail over on connect error, timeout or 502/503/504.
            urls = bcfg["upstreams"] or ([bcfg["upstream_url"]] if bcfg["upstream_url"] else [])
            upstream_resp: httpx.Response | None = None
            chosen_index = -1
            failovers = 0
            timeout_override = request_timeout_override(config_overrides, cap_scope, backend)
            for idx, url in enumerate(urls):
                for attempt in range(2):
                    client = await gw.get_upstream_client(backend, url)
                    req = client.build_request(
                        method=request.method,
                        url=target_path,
                        headers=fwd_headers,
                        content=body if body else None,
                        **request_timeout_kwargs(client, timeout_override),
                    )
                    t_up = time.monotonic()
                    try:
                        candidate = await client.send(req, stream=True)
                    except httpx.TimeoutException as exc:
                        gw.record_upstream_outcome(backend, url, "down", (time.monotonic() - t_up) * 1000, type(exc).__name__)
                        status_code, error = 504, "Upstream timeout"
                        break
                    except httpx.HTTPError as exc:
                        gw.record_upstream_outcome(backend, url, "down", (time.monotonic() - t_up) * 1000, type(exc).__name__)
                        status_code, error = 502, f"Upstream unreachable ({type(exc).__name__})"
                        await gw.reset_upstream_client(backend, url)
                        if attempt == 0:
                            await asyncio.sleep(0.35)
                            continue
                        break
                    else:
                        latency_ms = (time.monotonic() - t_up) * 1000
                        if candidate.status_code in FAILOVER_STATUS_CODES:
                            await candidate.aclose()
                            gw.record_upstream_outcome(backend, url, "down", latency_ms, f"HTTP {candidate.status_code}")
                            status_code, error = candidate.status_code, f"Upstream returned {candidate.status_code}"
                            await gw.reset_upstream_client(backend, url)
                            if attempt == 0:
                                await asyncio.sleep(0.35)
                                continue
                            break
                        elif 200 <= candidate.status_code < 300:
                            gw.record_upstream_outcome(backend, url, "up", latency_ms, "")
                            upstream_resp = candidate
                            chosen_index = idx
                            failovers = idx
                            break
                        else:
                            # Strict health: non-2xx (including 403/404) is never "up".
                            gw.record_upstream_outcome(backend, url, "down", latency_ms, f"HTTP {candidate.status_code}")
                            status_code, error = candidate.status_code, f"Upstream returned {candidate.status_code}"
                            upstream_resp = candidate
                            chosen_index = idx
                            failovers = idx
                            break
                if upstream_resp is not None:
                    break
                log.warning(json.dumps({
                    "event": "upstream_failover", "backend": backend,
                    "upstream_index": idx, "status": status_code, "error": error,
                }))

            if upstream_resp is None:
                if not urls:
                    status_code, error = 502, "No upstreams configured"
                return _err(error or "Upstream unreachable", status_code)

            status_code = upstream_resp.status_code
            gw.db.touch_token(tok["id"])

            resp_headers = {
                k: v for k, v in upstream_resp.headers.items()
                if k.lower() not in HOP_BY_HOP_HEADERS
            }
            resp_headers["X-Accel-Buffering"] = "no"
            resp_headers["X-Gateway-Upstream"] = str(chosen_index)
            if failovers:
                resp_headers["X-Gateway-Failover"] = str(failovers)

            done = False

            def finish_once() -> None:
                nonlocal done
                if done:
                    return
                done = True
                finish(status_code, error)

            async def stream_body():
                try:
                    # httpx streaming decode yields each arrived chunk immediately (zero buffering).
                    async for chunk in upstream_resp.aiter_bytes():
                        yield chunk
                except (httpx.HTTPError, asyncio.CancelledError) as exc:
                    nonlocal error
                    error = "Client disconnected" if isinstance(exc, asyncio.CancelledError) else type(exc).__name__
                    raise
                finally:
                    await upstream_resp.aclose()
                    finish_once()

            streaming = True
            return StreamingResponse(
                stream_body(),
                status_code=status_code,
                headers=resp_headers,
            )
        except httpx.TimeoutException:
            status_code, error = 504, "Upstream timeout"
            return _err(error, status_code)
        except httpx.HTTPError as exc:
            status_code, error = 502, f"Upstream unreachable ({type(exc).__name__})"
            return _err(error, status_code)
        finally:
            if not streaming:
                finish(status_code, error)

    @app.api_route("/{backend}/{path:path}", methods=PROXY_METHODS)
    async def proxy(backend: str, path: str, request: Request) -> Response:
        """Explicit /<backend>/... proxy route (kept 100% intact)."""
        return await _proxy_request(backend, path, request)

    return app


app = create_app()
