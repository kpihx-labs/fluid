"""Agnostic interactive Studio execution engine.

Handles JSON, multipart/form-data and zero-buffering SSE passthrough for ANY
enabled gateway backend (explicit /<backend>/... and unified /v1/* routes).
No domains, IPs, model names or secrets are hardcoded here.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.db import (
    META_CONFIG_DEFAULTS,
    meta_config_merged,
    utc_now,
)
from app.runtime import GatewayState, request_timeout_kwargs, safe_upstream_url

STUDIO_SCHEMA_VERSION = 4
STUDIO_SCHEMA_TTL_SEC = 30.0
STUDIO_INTROSPECT_TIMEOUT_SEC = 8.0
STUDIO_SCHEMA_MAX_BYTES = 1_200_000
_SENSITIVE_KEY = re.compile(
    r"^(authorization|proxy-authorization|cookie|set-cookie|api[_-]?key|x-api-key|token|token_hash"
    r"|[a-z0-9_-]*(secret|password|passwd|credential)[a-z0-9_-]*"
    r"|(access|refresh|bearer|api|session|auth)[_-]?token)$",
    re.I,
)

CONTROL_FIELDS = frozenset({"method", "path", "backend", "body", "form_data", "query"})
BLOCKED_REQUEST_HEADERS = frozenset({
    "authorization", "x-api-key", "cookie", "host", "content-length",
    "content-type", "accept-encoding", "connection", "keep-alive",
    "transfer-encoding", "upgrade", "te", "trailers", "proxy-authorization",
    "x-csrf-token", "origin", "referer",
})
FAILOVER_STATUS_CODES = {502, 503, 504}
PROXY_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"})

STUDIO_CAPABILITIES = [
    {
        "id": "chat",
        "title": "Chat & Reasoning",
        "backends": ["openvino", "colibri", "v1"],
        "endpoints": ["/openvino/v1/chat/completions", "/colibri/v1/chat/completions", "/v1/chat/completions"],
    },
    {
        "id": "systemone",
        "title": "System-1 Decisions",
        "backends": ["ollaya", "colibri"],
        "endpoints": ["/ollaya/v1/systemone"],
    },
    {
        "id": "audio-id",
        "title": "Shazam Audio ID",
        "backends": ["web"],
        "endpoints": ["/web/audio"],
    },
    {
        "id": "voice",
        "title": "Voice TTS & STT",
        "backends": ["k-ais"],
        "endpoints": ["/k-ais/tts", "/k-ais/stt"],
    },
    {
        "id": "vision",
        "title": "Images & Vision",
        "backends": ["k-ais"],
        "endpoints": ["/k-ais/image/generate", "/k-ais/nobg", "/k-ais/ocr"],
    },
    {
        "id": "documents",
        "title": "PDF & Video",
        "backends": ["k-ais"],
        "endpoints": ["/k-ais/pdf/extract", "/k-ais/pdf/audit", "/k-ais/video/digest", "/k-ais/jobs/{id}"],
    },
    {
        "id": "detectors",
        "title": "AI Detectors",
        "backends": ["k-ais"],
        "endpoints": ["/k-ais/detect"],
    },
    {
        "id": "research",
        "title": "Web Research",
        "backends": ["web"],
        "endpoints": ["/web/search", "/web/fetch", "/web/map", "/web/archive"],
    },
    {
        "id": "qmd",
        "title": "Knowledge Base QMD",
        "backends": ["qmd"],
        "endpoints": ["/qmd/mcp"],
    },
]

META_CONFIG_VIDEO_ASR_ENGINES = ("auto", "hex", "docling_whisper")
META_CONFIG_MULTIPART_OVERHEAD_BYTES = 64 * 1024
_FORM_SUPPORTS_MAX_PART_SIZE = "max_part_size" in inspect.signature(Request.form).parameters


def build_meta_config_registry(
    gw: GatewayState,
    base_backend_defaults: dict[str, tuple[float, int]] | None = None,
) -> dict[str, dict[str, dict[str, dict[str, Any]]]]:
    """Build the live declarative registry for capability and configured backend scopes.

    Precedence (lowest to highest):
      1. Declared per-capability defaults in META_CONFIG_DEFAULTS stay verbatim so
         each capability's declared timeout/concurrency is authoritative and live.
      2. The ``global`` scope is runtime-bound to stream_timeout_sec and
         max_concurrency_per_backend (declarations are fallbacks), preserving the
         legacy global default timeout/concurrency behavior.
      3. Backend scopes bind to immutable config.yaml defaults when supplied, or
         the legacy ``cfg.timeout_sec or stream_timeout_sec`` /
         ``cfg.max_concurrency or max_concurrency_per_backend`` fallbacks.
      4. Stored overrides applied by meta_config_merged (global override < scope override).
    """
    global_declared = META_CONFIG_DEFAULTS["global"]["limits"]
    stream_timeout = int(gw.settings.get("stream_timeout_sec") or global_declared["timeout_sec"]["default"])
    max_conc = int(gw.settings.get("max_concurrency_per_backend") or global_declared["max_concurrency"]["default"])
    registry: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
    for scope, entry in META_CONFIG_DEFAULTS.items():
        limits = {key: dict(spec) for key, spec in (entry.get("limits") or {}).items()}
        if scope == "global":
            if "timeout_sec" in limits:
                limits["timeout_sec"]["default"] = stream_timeout
            if "max_concurrency" in limits:
                limits["max_concurrency"]["default"] = max_conc
        registry[scope] = {
            "limits": limits,
            "parameters": {key: dict(spec) for key, spec in (entry.get("parameters") or {}).items()},
        }
    for name in sorted(gw.backends):
        cfg = gw.backends[name]
        default_timeout, default_conc = (base_backend_defaults or {}).get(
            name, (float(cfg.get("timeout_sec") or stream_timeout), int(cfg.get("max_concurrency") or max_conc))
        )
        if name in registry:
            if "timeout_sec" in registry[name]["limits"]:
                registry[name]["limits"]["timeout_sec"]["default"] = float(default_timeout)
            if "max_concurrency" in registry[name]["limits"]:
                registry[name]["limits"]["max_concurrency"]["default"] = int(default_conc)
            continue
        registry[name] = {
            "limits": {
                "max_upload_mb": dict(registry["global"]["limits"]["max_upload_mb"]),
                "timeout_sec": {
                    "type": "int", "min": 1, "max": 7200, "step": 1,
                    "default": float(default_timeout), "unit": "s",
                },
                "max_concurrency": {
                    "type": "int", "min": 1, "max": 1000, "step": 1,
                    "default": int(default_conc),
                },
            },
            "parameters": {},
        }
    return registry


def effective_meta_config(
    gw: GatewayState,
    meta_registry: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return merged live limits/parameters for every scope."""
    registry = meta_registry if meta_registry is not None else build_meta_config_registry(gw)
    return meta_config_merged(registry, gw.db.get_meta_config_overrides())


def invalidate_studio_schema(gw: GatewayState) -> None:
    """Force the next /studio/schema call to rebuild live introspection + meta_config."""
    gw.studio_schema_cache = None


def meta_scope_for_path(raw_path: str) -> str:
    """Resolve a request path to its capability scope via the agnostic capability map."""
    path = "/" + str(raw_path or "").split("?", 1)[0].lstrip("/")
    for cap in STUDIO_CAPABILITIES:
        for endpoint in cap.get("endpoints") or []:
            if "{" in endpoint:
                prefix = endpoint.split("{", 1)[0].rstrip("/")
                if path == prefix or path.startswith(prefix + "/"):
                    return cap["id"]
            elif path == endpoint or path.startswith(endpoint + "/"):
                return cap["id"]
    return "global"


def _meta_scalar(container: dict[str, Any], key: str, default: Any = None) -> Any:
    """Read a scalar from a merged meta map (value or bound descriptor)."""
    val = container.get(key)
    if isinstance(val, dict):
        return val.get("value", val.get("default", default))
    return default if val is None else val


def _is_scoped_upload_path(path: str) -> bool:
    lowered = "/" + str(path or "").split("?", 1)[0].lstrip("/").lower()
    return any(seg in lowered for seg in (
        "/video/digest", "/pdf/", "/audio", "/stt", "/tts",
        "/image", "/nobg", "/ocr", "/detect",
    ))


def upload_file_limit_bytes(
    meta: dict[str, Any],
    raw_path: str,
    *,
    backend: str = "",
    overrides: dict[str, Any] | None = None,
) -> int:
    """Return the scoped maximum single-file upload size in bytes for a request path."""
    path = "/" + str(raw_path or "").split("?", 1)[0].lstrip("/").lower()
    scope = meta_scope_for_path(path)
    if "/video/digest" in path:
        docs = meta.get("documents") or {}
        mb = _meta_scalar(docs.get("parameters") or {}, "video_max_upload_mb")
        if mb is None:
            mb = _meta_scalar(docs.get("limits") or {}, "max_upload_mb", 250)
    elif "/pdf/" in path:
        docs = meta.get("documents") or {}
        mb = _meta_scalar(docs.get("parameters") or {}, "pdf_max_upload_mb")
        if mb is None:
            mb = _meta_scalar(docs.get("limits") or {}, "max_upload_mb", 50)
    elif path.endswith("/audio"):
        mb = _meta_scalar((meta.get("audio-id") or {}).get("limits") or {}, "max_upload_mb", 50)
    elif path.endswith("/stt") or path.endswith("/tts"):
        mb = _meta_scalar((meta.get("voice") or {}).get("limits") or {}, "max_upload_mb", 50)
    elif any(seg in path for seg in ("/image", "/nobg", "/ocr", "/detect")):
        cap_scope = "detectors" if "/detect" in path and "/detectors" not in path else "vision"
        mb = _meta_scalar((meta.get(cap_scope) or {}).get("limits") or {}, "max_upload_mb", 25)
    else:
        mb = _meta_scalar((meta.get("global") or {}).get("limits") or {}, "max_upload_mb", 10)
        if scope != "global":
            scoped_mb = _meta_scalar((meta.get(scope) or {}).get("limits") or {}, "max_upload_mb")
            if scoped_mb is not None:
                mb = min(float(mb), float(scoped_mb))
    backend_override = (((overrides or {}).get(backend) or {}).get("limits") or {}).get("max_upload_mb") if backend else None
    if backend_override is not None:
        mb = backend_override
    return max(int(float(mb) * 1024 * 1024), 1)


def effective_max_body_bytes(
    gw: GatewayState,
    raw_path: str,
    content_type: str,
    meta: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    backend: str = "",
) -> int:
    """Return the effective request body cap, honoring scoped multipart upload limits."""
    config_cap = int(gw.settings["max_body_bytes"])
    if "multipart/form-data" not in str(content_type or "").lower():
        return config_cap
    merged = meta if meta is not None else effective_meta_config(gw)
    path = str(raw_path or "").split("?", 1)[0].strip()
    file_cap = upload_file_limit_bytes(merged, path, backend=backend, overrides=overrides)
    frame_cap = file_cap + META_CONFIG_MULTIPART_OVERHEAD_BYTES
    if _is_scoped_upload_path(path):
        return frame_cap
    return min(config_cap, frame_cap)


def request_timeout_override(
    overrides: dict[str, Any],
    scope: str,
    backend: str = "",
) -> float | None:
    """Return an explicit capability/global timeout override (backend override wins)."""
    backend_val = (((overrides.get(backend) or {}).get("limits") or {}).get("timeout_sec") if backend else None)
    if backend_val is not None:
        return float(backend_val)
    scope_val = ((overrides.get(scope) or {}).get("limits") or {}).get("timeout_sec")
    if scope_val is not None:
        return float(scope_val)
    global_val = ((overrides.get("global") or {}).get("limits") or {}).get("timeout_sec")
    if global_val is not None:
        return float(global_val)
    return None


def _clean_headers(candidate: Any, hop_by_hop: set[str] | frozenset[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(candidate, dict):
        for k, v in candidate.items():
            name = str(k or "").strip()
            if not name or name.lower() in BLOCKED_REQUEST_HEADERS or name.lower() in hop_by_hop:
                continue
            if len(name) > 128 or any(c in name for c in "\r\n:"):
                continue
            value = str(v or "")
            if len(value) > 1024 or any(c in value for c in "\r\n"):
                continue
            out[name] = value
    return out


async def _watch_disconnect(request: Request, on_disconnect) -> None:
    """Poll ASGI receive for client disconnect, then cancel/close the upstream call."""
    try:
        while not await request.is_disconnected():
            await asyncio.sleep(0.1)
    except asyncio.CancelledError:
        raise
    except Exception:
        # A closed receive channel means the client is already gone.
        pass
    result = on_disconnect()
    if inspect.isawaitable(result):
        await result


async def _send_with_disconnect_watch(
    client: httpx.AsyncClient,
    req: httpx.Request,
    request: Request,
) -> httpx.Response:
    """Cancel an in-flight upstream httpx request the instant the client disconnects."""
    send_task = asyncio.create_task(client.send(req, stream=True))
    watch_task = asyncio.create_task(_watch_disconnect(
        request, lambda: send_task.cancel() if not send_task.done() else None,
    ))
    try:
        return await send_task
    finally:
        watch_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await watch_task


def _target_for_backend(gw: GatewayState, backend: str, rest: str, query: str) -> str:
    cfg = gw.backend_config(backend)
    assert cfg is not None
    path = rest if cfg["strip_prefix"] else f"/{backend}/{rest}"
    if not path.startswith("/"):
        path = "/" + path
    return f"{path}?{query}" if query else path


async def _v1_backend_for_model(
    gw: GatewayState,
    model: str,
    fetch_catalog,
) -> str | None:
    """Resolve a unified /v1/* model to the owning enabled OpenAI-compatible backend."""
    candidates = [
        name for name in gw.backends
        if gw.backend_enabled(name)
        and gw.backends[name]["openai_compatible"]
        and gw.backend_urls(name)
    ]
    for name in candidates:
        if model in gw.backends[name]["models"]:
            return name
    for name in candidates:
        cfg = gw.backend_config(name)
        assert cfg is not None
        cached = gw.catalog_cache.get(name)
        if cached:
            items = cached[1]["items"]
        else:
            items, err = await fetch_catalog(cfg)
            gw.catalog_cache[name] = (time.monotonic(), {"items": items, "catalog_error": err})
        if model in items:
            return name
    return None


async def resolve_target(
    gw: GatewayState,
    raw_path: str,
    body: Any,
    *,
    fetch_catalog,
    err,
) -> tuple[str, str] | JSONResponse:
    """Return (backend, target_path) or a JSON error response."""
    path = str(raw_path or "").strip()
    if not path.startswith("/") or len(path) > 512 or ".." in path.split("/") or any(c in path for c in "\r\n"):
        return err("Invalid path (must start with '/', no traversal)", 400)
    parts = urlsplit(path)
    first = next((seg for seg in parts.path.split("/") if seg), "")
    rest = parts.path.lstrip("/")[len(first):] if first else ""
    query = parts.query

    if first == "v1":
        candidates = [
            name for name in gw.backends
            if gw.backend_enabled(name)
            and gw.backends[name]["openai_compatible"]
            and gw.backend_urls(name)
        ]
        if not candidates:
            return err("No enabled OpenAI-compatible backends for /v1/*", 403)
        model = ""
        if isinstance(body, dict):
            raw_model = body.get("model")
            if isinstance(raw_model, str):
                model = raw_model.strip()[:256]
        # Unified /v1/* keeps the full 'v1/...' suffix when strip_prefix is on.
        v1_rest = parts.path.lstrip("/")
        if model:
            owner = await _v1_backend_for_model(gw, model, fetch_catalog)
            if owner is None:
                return err(f"Unknown model '{model}'", 404)
            return owner, _target_for_backend(gw, owner, v1_rest, query)
        return candidates[0], _target_for_backend(gw, candidates[0], v1_rest, query)

    if not first:
        return err("Missing backend path", 400)
    cfg = gw.backend_config(first)
    if cfg is None:
        return err(f"Unknown backend '{first}'", 404)
    if not cfg["enabled"] or not cfg["upstreams"]:
        return err(f"Backend '{first}' is disabled", 403)
    return first, _target_for_backend(gw, first, rest.lstrip("/"), query)


async def forward_to_upstream(
    request: Request,
    gw: GatewayState,
    backend: str,
    method: str,
    target_path: str,
    *,
    body_bytes: bytes = b"",
    content_type: str = "",
    files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
    data: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    hop_by_hop: set[str] | frozenset[str],
    err,
    t0: float,
    timeout_sec: float | None = None,
) -> Response:
    """Forward with ordered upstream failover and zero-buffering response streaming."""
    urls = gw.backend_urls(backend)
    cfg = gw.backend_config(backend)
    if not urls or cfg is None:
        return err(f"No upstreams configured for '{backend}'", 502)

    fwd_headers = _clean_headers(extra_headers or {}, hop_by_hop)
    host_header = cfg.get("host_header") or ""
    if host_header:
        fwd_headers["Host"] = host_header
    if cfg.get("upstream_api_key"):
        fwd_headers["Authorization"] = f"Bearer {cfg['upstream_api_key']}"
    if content_type and not files:
        fwd_headers["Content-Type"] = content_type
    fwd_headers.setdefault("Accept", "*/*")

    upstream_resp: httpx.Response | None = None
    chosen_idx = -1
    chosen_url = ""
    latency_ms = 0.0
    status_code = 502
    error = ""

    for idx, url in enumerate(urls):
        for attempt in range(2):
            client = await gw.get_upstream_client(backend, url)
            kwargs: dict[str, Any] = {
                "method": method,
                "url": target_path,
                "headers": fwd_headers,
                **request_timeout_kwargs(client, timeout_sec),
            }
            if files:
                kwargs["files"] = files
                if data:
                    kwargs["data"] = data
            elif body_bytes:
                kwargs["content"] = body_bytes
            elif data:
                kwargs["data"] = data
            req = client.build_request(**kwargs)
            t_up = time.monotonic()
            try:
                candidate = await _send_with_disconnect_watch(client, req, request)
            except asyncio.CancelledError:
                # Client disconnected (or server cancelled): the upstream request is
                # already aborted so k-ais/openvino/colibri sees EOF and kills its subprocess.
                raise
            except httpx.TimeoutException as exc:
                if await request.is_disconnected():
                    raise asyncio.CancelledError from exc
                gw.record_upstream_outcome(backend, url, "down", (time.monotonic() - t_up) * 1000, type(exc).__name__)
                status_code, error = 504, "Upstream timeout"
                break
            except httpx.HTTPError as exc:
                if await request.is_disconnected():
                    raise asyncio.CancelledError from exc
                gw.record_upstream_outcome(backend, url, "down", (time.monotonic() - t_up) * 1000, type(exc).__name__)
                status_code, error = 502, f"Upstream unreachable ({type(exc).__name__})"
                await gw.reset_upstream_client(backend, url)
                if attempt == 0:
                    await asyncio.sleep(0.35)
                    continue
                break

            latency_ms = (time.monotonic() - t_up) * 1000
            if candidate.status_code in FAILOVER_STATUS_CODES:
                await candidate.aclose()
                if await request.is_disconnected():
                    raise asyncio.CancelledError
                gw.record_upstream_outcome(backend, url, "down", latency_ms, f"HTTP {candidate.status_code}")
                status_code, error = candidate.status_code, f"Upstream returned {candidate.status_code}"
                await gw.reset_upstream_client(backend, url)
                if attempt == 0:
                    await asyncio.sleep(0.35)
                    continue
                break
            gw.record_upstream_outcome(
                backend, url, "up" if 200 <= candidate.status_code < 300 else "down",
                latency_ms, "" if 200 <= candidate.status_code < 300 else f"HTTP {candidate.status_code}",
            )
            upstream_resp = candidate
            chosen_idx, chosen_url = idx, url
            break
        if upstream_resp is not None:
            break

    studio_meta = {
        "X-Studio-Backend": backend,
        "X-Studio-Upstream": safe_upstream_url(chosen_url) if chosen_url else "unreachable",
        "X-Studio-Upstream-Index": str(chosen_idx),
        "X-Studio-Latency-Ms": str(round((time.monotonic() - t0) * 1000, 1)),
        "X-Accel-Buffering": "no",
        "Cache-Control": "no-store",
    }
    if chosen_idx > 0:
        studio_meta["X-Studio-Failover"] = str(chosen_idx)

    if upstream_resp is None:
        resp = err(error or "Upstream unreachable", status_code)
        resp.headers.update(studio_meta)
        return resp

    resp_headers = {
        k: v for k, v in upstream_resp.headers.items()
        if k.lower() not in hop_by_hop
    }
    resp_headers.update(studio_meta)
    resp_headers["X-Gateway-Upstream"] = str(chosen_idx)
    if chosen_idx > 0:
        resp_headers["X-Gateway-Failover"] = str(chosen_idx)
    # Attach the per-attempt latency when it is known (single-upstream fast path).
    resp_headers["X-Studio-Upstream-Latency-Ms"] = str(round(latency_ms, 1))

    async def stream_body():
        # Closing the httpx response on disconnect also unblocks a stalled
        # aiter_bytes() read (SSE / long-running subprocess), killing upstream work.
        watch_task = asyncio.create_task(_watch_disconnect(request, upstream_resp.aclose))
        try:
            async for chunk in upstream_resp.aiter_bytes():
                if await request.is_disconnected():
                    break
                yield chunk
        finally:
            watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watch_task
            with contextlib.suppress(Exception):
                await upstream_resp.aclose()

    return StreamingResponse(
        stream_body(),
        status_code=upstream_resp.status_code,
        headers=resp_headers,
        media_type=upstream_resp.headers.get("content-type") or None,
    )


class _PayloadTooLarge(Exception):
    """Raised when a bounded request-body receive exceeds its ceiling."""


async def _receive_bounded(request: Request, cap: int) -> bytes:
    """Consume the request body in bounded chunks, refusing anything over ``cap``."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cap:
            raise _PayloadTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


async def execute_studio_request(
    request: Request,
    gw: GatewayState,
    *,
    hop_by_hop: set[str] | frozenset[str],
    fetch_catalog,
    err,
    meta_registry: dict[str, Any] | None = None,
) -> Response:
    """Parse JSON or multipart Studio execute envelope and proxy to the resolved backend."""
    t0 = time.monotonic()
    registry = meta_registry if meta_registry is not None else build_meta_config_registry(gw)
    overrides = gw.db.get_meta_config_overrides()
    meta = meta_config_merged(registry, overrides)
    max_body = int(gw.settings["max_body_bytes"])
    # Pre-parse ceiling covers the largest scoped upload so >10 MB media is not
    # refused before the target capability is known; exact checks follow below.
    highest_upload = max(
        int(float((entry.get("limits") or {}).get("max_upload_mb", 10)) * 1024 * 1024)
        for entry in meta.values()
    )
    coarse_cap = max(max_body, highest_upload + META_CONFIG_MULTIPART_OVERHEAD_BYTES)
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > coarse_cap:
        return err("Payload too large", 413)

    content_type = request.headers.get("content-type", "").lower()
    method = "POST"
    raw_path = ""
    body_bytes = b""
    upstream_ct = ""
    files: list[tuple[str, tuple[str, bytes, str]]] | None = None
    data: dict[str, Any] | None = None
    extra_headers: dict[str, str] = {}
    json_body: Any = None
    query = ""
    multipart_raw: bytes | None = None

    if "multipart/form-data" in content_type:
        try:
            multipart_raw = await _receive_bounded(request, coarse_cap)
        except _PayloadTooLarge:
            return err("Payload too large", 413)
        except asyncio.CancelledError:
            raise
        except Exception:
            return err("Invalid multipart/form-data body", 400)
        # Replay the bounded bytes into Starlette's form parser so chunked bodies
        # and Content-Length-less extended multipart envelopes behave identically.
        request._body = multipart_raw
        form_kwargs = {"max_part_size": coarse_cap} if _FORM_SUPPORTS_MAX_PART_SIZE else {}
        try:
            form = await request.form(**form_kwargs)
        except asyncio.CancelledError:
            raise
        except Exception:
            return err("Invalid multipart/form-data body", 400)
        method = str(form.get("method") or "POST").upper()
        raw_path = str(form.get("path") or "").strip()
        query = str(form.get("query") or "")
        extra_headers = _clean_headers(_parse_json_object(form.get("headers")), hop_by_hop)
        form_data: dict[str, Any] = {}
        files = []
        for key, val in form.multi_items():
            if key in CONTROL_FIELDS:
                continue
            if hasattr(val, "read"):
                chunk = await val.read()
                files.append((key, (val.filename or "upload", chunk, val.content_type or "application/octet-stream")))
            else:
                if key in form_data:
                    prev = form_data[key]
                    form_data[key] = (prev if isinstance(prev, list) else [prev]) + [str(val)]
                else:
                    form_data[key] = str(val)
        nested = _parse_json_object(form.get("form_data"))
        if nested is not None:
            form_data.update(nested)
        if "body" in form and not files and not form_data:
            raw = str(form.get("body") or "")
            try:
                json_body = json.loads(raw) if raw else {}
            except ValueError:
                body_bytes = raw.encode("utf-8")
                upstream_ct = "text/plain; charset=utf-8"
            else:
                body_bytes = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
                upstream_ct = "application/json"
        elif files or form_data:
            data = form_data or None
        if str(raw_path).split("?", 1)[0].rstrip("/").endswith("/video/digest"):
            # Video Digest requires an explicit ASR engine; default to auto.
            form_data.setdefault("asr_engine", "auto")
            if not str(form_data.get("asr_engine") or "").strip():
                form_data["asr_engine"] = "auto"
            data = form_data
    elif "application/json" in content_type or not content_type or "text/plain" in content_type:
        try:
            payload = await request.json()
        except (ValueError, UnicodeDecodeError):
            return err("Invalid JSON body", 400)
        if not isinstance(payload, dict):
            return err("JSON body must be an object", 400)
        method = str(payload.get("method") or "POST").upper()
        raw_path = str(payload.get("path") or "").strip()
        query = str(payload.get("query") or "")
        extra_headers = _clean_headers(payload.get("headers"), hop_by_hop)
        body = payload.get("body")
        if isinstance(body, str):
            body_bytes = body.encode("utf-8")
            upstream_ct = "text/plain; charset=utf-8"
        elif body is not None:
            json_body = body
            body_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8")
            upstream_ct = "application/json"
    else:
        body_bytes = await request.body()
        upstream_ct = content_type
        method = str(request.query_params.get("method") or "POST").upper()
        raw_path = str(request.query_params.get("path") or "").strip()

    effective_body_cap = effective_max_body_bytes(gw, raw_path, content_type, meta, overrides)
    # The complete extended multipart envelope (all files + all non-control
    # fields + framing) must fit the classified aggregate scoped cap, which
    # already includes ordinary multipart overhead.
    if multipart_raw is not None and len(multipart_raw) > effective_body_cap:
        return err("Payload too large", 413)
    if len(body_bytes) > effective_body_cap:
        return err("Payload too large", 413)
    if files:
        file_cap = upload_file_limit_bytes(meta, raw_path, overrides=overrides)
        if any(len(item[1]) > file_cap for _key, item in files):
            return err("Payload too large", 413)
    if method not in PROXY_METHODS:
        return err(f"Unsupported method '{method}'", 400)
    if query and "?" not in raw_path:
        raw_path = f"{raw_path}?{query}"

    if await request.is_disconnected():
        raise asyncio.CancelledError

    resolved = await resolve_target(gw, raw_path, json_body, fetch_catalog=fetch_catalog, err=err)
    if isinstance(resolved, Response):
        resp = resolved
        resp.headers.update({
            "X-Studio-Backend": "",
            "X-Studio-Upstream": "unresolved",
            "X-Studio-Latency-Ms": str(round((time.monotonic() - t0) * 1000, 1)),
        })
        return resp
    backend, target_path = resolved
    if multipart_raw is not None:
        backend_body_cap = effective_max_body_bytes(
            gw, raw_path, content_type, meta, overrides, backend=backend,
        )
        if len(multipart_raw) > backend_body_cap:
            return err("Payload too large", 413)
    if files:
        backend_cap = upload_file_limit_bytes(meta, raw_path, backend=backend, overrides=overrides)
        if any(len(item[1]) > backend_cap for _key, item in files):
            return err("Payload too large", 413)
    if await request.is_disconnected():
        raise asyncio.CancelledError

    primary_resp = await forward_to_upstream(
        request, gw, backend, method, target_path,
        body_bytes=body_bytes, content_type=upstream_ct,
        files=files, data=data, extra_headers=extra_headers,
        hop_by_hop=hop_by_hop, err=err, t0=t0,
        timeout_sec=request_timeout_override(
            overrides, meta_scope_for_path(raw_path), backend,
        ),
    )

    # Cross-backend resilient failover when Auto (/v1) primary backend returns 502/503/504.
    auto_model = any(
        k.lower() == "x-gateway-auto-model" and str(v).strip() in ("1", "true", "yes")
        for k, v in extra_headers.items()
    )
    if (
        primary_resp.status_code in FAILOVER_STATUS_CODES
        and raw_path.startswith("/v1/")
        and isinstance(json_body, dict)
        and auto_model
    ):
        for alt in gw.backends:
            if alt == backend or not gw.backend_enabled(alt):
                continue
            alt_cfg = gw.backend_config(alt)
            if not alt_cfg or not alt_cfg.get("openai_compatible") or not gw.backend_urls(alt):
                continue
            alt_models = list(alt_cfg.get("models") or [])
            if not alt_models:
                cached_alt = gw.catalog_cache.get(alt)
                if cached_alt and cached_alt[1].get("items"):
                    alt_models = list(cached_alt[1]["items"])
                else:
                    alt_models, _ = await fetch_catalog(alt_cfg)
            if not alt_models:
                continue
            alt_model = alt_models[0]
            alt_body = {**json_body, "model": alt_model}
            alt_bytes = json.dumps(alt_body, separators=(",", ":")).encode("utf-8")
            alt_resp = await forward_to_upstream(
                request, gw, alt, method, target_path,
                body_bytes=alt_bytes, content_type="application/json",
                files=None, data=None, extra_headers=extra_headers,
                hop_by_hop=hop_by_hop, err=err, t0=t0,
                timeout_sec=request_timeout_override(
                    overrides, meta_scope_for_path(raw_path), alt,
                ),
            )
            if alt_resp.status_code < 500:
                alt_resp.headers["X-Gateway-Fallback-From"] = backend
                alt_resp.headers["X-Gateway-Fallback-Model"] = alt_model
                return alt_resp
    return primary_resp


def _parse_json_object(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


# ------------------------------------------------- Studio v4 live introspection


def _sanitize_introspection(value: Any, depth: int = 0) -> Any:
    """Strip credential-like keys and bound untrusted upstream introspection payloads."""
    if depth > 12:
        return None
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if _SENSITIVE_KEY.search(key):
                continue
            out[key[:128]] = _sanitize_introspection(v, depth + 1)
        return out
    if isinstance(value, list):
        return [_sanitize_introspection(v, depth + 1) for v in value[:400]]
    if isinstance(value, str):
        return value[:2000]
    return value


def _parse_response_payload(resp: httpx.Response) -> Any:
    """Accept JSON or SSE ('data: {...}') capability/MCP responses."""
    ct = resp.headers.get("content-type", "").lower()
    if "text/event-stream" in ct:
        messages = []
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    messages.append(json.loads(raw))
                except ValueError:
                    continue
        return messages[-1] if messages else None
    return resp.json()


async def _upstream_introspect(
    cfg: dict[str, Any],
    path: str,
    *,
    method: str = "GET",
    body: Any = None,
    timeout: float = STUDIO_INTROSPECT_TIMEOUT_SEC,
) -> tuple[Any, dict[str, str]]:
    """Try each ordered upstream for one introspection request; return (payload, response_headers)."""
    headers: dict[str, str] = {"Accept": "application/json, text/event-stream"}
    host_header = cfg.get("host_header") or ""
    if host_header:
        headers["Host"] = host_header
    if cfg.get("upstream_api_key"):
        headers["Authorization"] = f"Bearer {cfg['upstream_api_key']}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    content = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
    for url in cfg["upstreams"]:
        try:
            async with httpx.AsyncClient(
                base_url=url,
                verify=cfg["verify_tls"],
                timeout=httpx.Timeout(connect=2.0, read=timeout, write=2.0, pool=2.0),
                follow_redirects=False,
            ) as client:
                resp = await client.request(method, path, headers=headers, content=content)
            if resp.status_code >= 400 or len(resp.content) > STUDIO_SCHEMA_MAX_BYTES:
                continue
            return _sanitize_introspection(_parse_response_payload(resp)), dict(resp.headers)
        except Exception:
            continue
    return None, {}


def _dict_items(container: Any, *keys: str) -> list[dict[str, Any]]:
    if isinstance(container, list):
        return [item for item in container if isinstance(item, dict)]
    if isinstance(container, dict):
        for key in keys:
            if isinstance(container.get(key), list):
                return [item for item in container[key] if isinstance(item, dict)]
    return []


def _model_id(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ("id", "model_name", "name", "model"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _merge_model_info(
    models: list[dict[str, Any]],
    info_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for item in info_items:
        name = _model_id(item)
        if name:
            by_name[name] = item
    out: list[dict[str, Any]] = []
    for model in models:
        row = dict(model)
        info = by_name.get(str(row.get("id") or ""), {})
        mi = info.get("model_info") if isinstance(info.get("model_info"), dict) else {}
        arch = row.get("architecture") if isinstance(row.get("architecture"), dict) else {}
        modalities = (
            arch.get("input_modalities")
            or (mi.get("modalities") or {}).get("input")
            or row.get("input_modalities")
            or []
        )
        row["context_length"] = (
            row.get("context_length") or row.get("max_model_len")
            or mi.get("max_input_tokens") or info.get("max_input_tokens")
        )
        row["max_output_tokens"] = row.get("max_output_tokens") or mi.get("max_output_tokens")
        row["modalities"] = modalities if isinstance(modalities, list) else []
        row["device"] = row.get("device") or mi.get("device")
        row["pipeline_kind"] = row.get("pipeline_kind") or mi.get("pipeline_kind")
        row["supports_reasoning"] = mi.get("supports_reasoning")
        if not row.get("description") and isinstance(info.get("description"), str):
            row["description"] = info["description"]
        out.append(row)
    return out


# Host-agnostic, concise live-UI guidance for natively introspected backends.
# No domains, IPs, credentials or host-specific model IDs: only runtime classes
# and trade-offs derived from the backend's own discovery contract.
NATIVE_GUIDANCE: dict[str, dict[str, Any]] = {
    "openvino": {
        "summary": "GPU-accelerated local LLM/VLM serving with live-discovered models, context lengths and modalities.",
        "when_to_use": "General chat, reasoning and multimodal prompts on GPU hosts; use ~0.6B-class models for fast replies, 4B/9B-class models for deeper reasoning, and VL-capable checkpoints when images must be read.",
        "limitations": "Only installed models are available; larger checkpoints use more VRAM and longer context increases prefill time. Reasoning checkpoints may emit <think> blocks.",
        "speed_hint": "Fast streaming on GPU; first-token latency scales with model size and context length.",
        "tips": [
            "Pick a ~0.6B model for latency-sensitive chat, 4B/9B-class for multi-step reasoning, and a VL (text+image) model for visual input.",
            "Check the live context-length and modality badges before sending long documents or images.",
            "Reasoning output may contain <think>...</think>; Studio collapses it into the Reasoning block.",
            "Keep a single in-flight request per GPU model (single-flight) to avoid contention and out-of-memory failures.",
            "Stream SSE responses for lower perceived latency.",
        ],
    },
    "colibri": {
        "summary": "Ultra-compact quantized local LLM serving with a low RAM/VRAM footprint and long context windows (e.g. compact 4B-class builds around 64K context).",
        "when_to_use": "Prefer over OpenVINO when memory is tight, cold start must be quick, or long-context work needs a compact quantized runtime; also serves typed /v1/systemone decisions when enabled.",
        "limitations": "Quantization trades some reasoning depth for footprint; available checkpoints come from live /v1/models and may be text-only.",
        "speed_hint": "Fast warm responses with low overhead; long prompts add prefill time.",
        "tips": [
            "Compare live context_length and modalities with OpenVINO before choosing a provider.",
            "Well suited to long-context extraction or constrained hosts where a larger runtime will not fit.",
            "Use Auto (/v1) to route by model ID when both OpenAI-compatible backends are enabled.",
            "Keep concurrent requests low so the compact runtime stays responsive.",
        ],
    },
    "ollaya": {
        "summary": "Zero-thinking System-1 typed decisions: one-shot noul, bool and choice answers with calibrated confidence and ordered multi-infra failover.",
        "when_to_use": "Triage, routing, spam and eligibility gates that need structured probabilities in ~100ms warm rather than free-form chain-of-thought prose.",
        "limitations": "Not a chat or multi-turn reasoning engine; it only returns the typed questions supplied. Ambiguous scores must escalate instead of acting.",
        "speed_hint": "~100ms warm per decision batch; scales with question count and state length.",
        "tips": [
            "Act on noul >= 0.8, decline on <= 0.2, and escalate the ambiguous middle band.",
            "Use choice (enum) with explicit per-option criteria and require >= 0.6 confidence.",
            "Use bool for crisp true/false flags; keep instructions short and literal.",
            "Ordered upstream failover keeps decisions available when the first infra node is unreachable.",
        ],
    },
    "qmd": {
        "summary": "Local markdown knowledge search over live-discovered collections via JSON-RPC MCP: lexical BM25, vector semantic, hybrid rerank and HyDE expansion.",
        "when_to_use": "Search indexed local markdown notes without cloud transfer; scope to one or more live collections to keep results relevant.",
        "limitations": "Only indexed markdown collections are searchable; vector modes require a built vector index (see status.hasVectorIndex), and hybrid/HyDE depend on embedding and rerank/LLM availability.",
        "speed_hint": "Lexical BM25 ~100ms; vector, hybrid and HyDE add embedding and reranking latency.",
        "tips": [
            "Start with hybrid (query) for general questions, lex (search) for exact keywords/identifiers, vec (vsearch) for semantic similarity, and hyde for conceptual expansion.",
            "Select specific live collections instead of searching everything when unrelated notes dilute relevance.",
            "Use 'Read' on a hit to open the exact document URI with line numbers.",
        ],
        "mode_guidance": {
            "hybrid": {
                "summary": "Hybrid query: BM25 lexical recall combined with vector similarity and LLM reranking.",
                "when_to_use": "Default mode for natural-language questions across one or more markdown collections.",
                "limitations": "Needs a vector index and a working reranker; rerank adds latency and depends on LLM availability.",
                "speed_hint": "BM25 + vector + rerank; slower than pure lexical search but higher precision.",
                "tips": [
                    "Toggle rerank in Advanced Parameters when you want faster recall without the final ranking pass.",
                    "Combine with collection scoping to avoid diluting candidates.",
                ],
            },
            "lex": {
                "summary": "Lexical BM25 via search: exact keyword and identifier matching.",
                "when_to_use": "Known symbols, error strings, config keys, file names or rare exact terms.",
                "limitations": "No semantic expansion; misses paraphrases and synonyms.",
                "speed_hint": "~100ms for local BM25 over indexed markdown.",
                "tips": [
                    "Search for literals such as identifiers, flags or log messages.",
                    "Use short queries; add collections to narrow exact matches further.",
                ],
            },
            "vec": {
                "summary": "Vector semantic search via vsearch: embedding-based similarity.",
                "when_to_use": "Conceptual questions where the wording differs from the documents.",
                "limitations": "Requires a built vector index; can return loosely related passages for exact identifier lookups.",
                "speed_hint": "Embedding the query plus vector scan; typically faster than hybrid rerank.",
                "tips": [
                    "Check status.hasVectorIndex before relying on vector modes.",
                    "Use natural-language phrasing of the concept rather than exact symbols.",
                ],
            },
            "hyde": {
                "summary": "HyDE expansion: generates a hypothetical answer and searches against it.",
                "when_to_use": "Exploratory or abstract questions when useful keywords are unknown.",
                "limitations": "Depends on a generating model and vector index; hypothetical phrasing can bias recall.",
                "speed_hint": "Slower than lex/vec because of the extra generation step.",
                "tips": [
                    "Provide an optional intent to disambiguate broad conceptual questions.",
                    "Fall back to hybrid or lex when an exact answer string is already known.",
                ],
            },
        },
    },
}


async def introspect_openvino(cfg: dict[str, Any]) -> dict[str, Any]:
    """Live OpenAI /v1/models + LiteLLM /v1/model/info (context length, modalities)."""
    (models_raw, _), (info_raw, _) = await asyncio.gather(
        _upstream_introspect(cfg, "/v1/models"),
        _upstream_introspect(cfg, "/v1/model/info"),
    )
    candidates = _dict_items(models_raw, "data", "models", "items")
    if not candidates and isinstance(models_raw, dict):
        candidates = [{"id": m} for m in (models_raw.get("items") or []) if isinstance(m, str)]
    info_items = _dict_items(info_raw, "data", "models", "items")
    models = _merge_model_info(
        [{"id": _model_id(item), **item} if _model_id(item) else item for item in candidates],
        info_items,
    )
    return {"models": models, "model_info": info_items, "guidance": NATIVE_GUIDANCE["openvino"]}


async def introspect_colibri(cfg: dict[str, Any]) -> dict[str, Any]:
    """Live /v1/models with OpenAI data plus Colibri descriptions/capabilities."""
    raw, _ = await _upstream_introspect(cfg, "/v1/models")
    data = _dict_items(raw, "data", "models", "items")
    descriptions: dict[str, str] = {}
    for item in _dict_items(raw.get("models") if isinstance(raw, dict) else None):
        name = _model_id(item)
        if name and isinstance(item.get("description"), str):
            descriptions[name] = item["description"]
    models = []
    seen: set[str] = set()
    for item in data:
        mid = _model_id(item)
        if not mid or mid in seen:
            continue
        seen.add(mid)
        row = dict(item)
        row["id"] = mid
        if not row.get("description") and mid in descriptions:
            row["description"] = descriptions[mid]
        row["context_length"] = row.get("context_length") or row.get("max_model_len")
        row["modalities"] = row.get("input_modalities") or row.get("modalities") or []
        models.append(row)
    for item in _dict_items(raw.get("models") if isinstance(raw, dict) else None):
        mid = _model_id(item)
        if mid and mid not in seen:
            seen.add(mid)
            models.append({**item, "id": mid})
    return {"models": models, "guidance": NATIVE_GUIDANCE["colibri"]}


async def introspect_ollaya(cfg: dict[str, Any]) -> dict[str, Any]:
    """Live /v1/models (id + description) for System-1 typed decisions."""
    raw, _ = await _upstream_introspect(cfg, "/v1/models")
    candidates = _dict_items(raw, "models", "data", "items")
    models = []
    seen: set[str] = set()
    for item in candidates:
        mid = _model_id(item)
        if not mid or mid in seen:
            continue
        seen.add(mid)
        models.append({
            "id": mid,
            "name": mid,
            "description": item.get("description") or "",
            "release_date": item.get("release_date"),
        })
    return {
        "models": models,
        "default_model": models[0]["id"] if models else "",
        "guidance": NATIVE_GUIDANCE["ollaya"],
    }


async def introspect_capabilities(cfg: dict[str, Any]) -> dict[str, Any]:
    """Live /capabilities full schema/options (k-ais and web share this discovery path)."""
    raw, _ = await _upstream_introspect(cfg, "/capabilities")
    if not isinstance(raw, dict):
        return {}
    schema = raw.get("schema") if isinstance(raw.get("schema"), dict) else None
    options = raw.get("options") if isinstance(raw.get("options"), dict) else None
    schema = schema or options or {}
    options = options or schema
    return {
        "version": raw.get("version"),
        "schema": schema,
        "options": options,
        "capabilities": raw.get("capabilities"),
        "tools": raw.get("tools"),
        "available": raw.get("available"),
        "native": raw.get("native"),
    }


def _parse_mcp_message(raw: str) -> Any:
    for line in str(raw or "").splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                try:
                    return json.loads(payload)
                except ValueError:
                    continue
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


async def introspect_qmd(cfg: dict[str, Any]) -> dict[str, Any]:
    """Live MCP initialize + tools/list introspection over POST /mcp."""
    init_body = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "ai-gateway-studio", "version": "4.0"},
        },
    }
    init_raw, init_headers = await _upstream_introspect(cfg, "/mcp", method="POST", body=init_body)
    if isinstance(init_raw, dict):
        init_msg = init_raw
    else:
        init_msg = _parse_mcp_message(str(init_raw or ""))
    session_id = ""
    for k, v in init_headers.items():
        if k.lower() == "mcp-session-id":
            session_id = str(v)
            break
    extra = {"Mcp-Session-Id": session_id} if session_id else {}
    list_body = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    tools_raw, _ = await _upstream_introspect(cfg, "/mcp", method="POST", body=list_body)
    if isinstance(tools_raw, dict):
        list_msg = tools_raw
    else:
        list_msg = _parse_mcp_message(str(tools_raw or ""))
    result = (list_msg or {}).get("result") if isinstance(list_msg, dict) else None
    tools = []
    if isinstance(result, dict) and isinstance(result.get("tools"), list):
        for tool in result["tools"]:
            if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                tools.append({
                    "name": tool["name"],
                    "description": tool.get("description") or "",
                    "inputSchema": tool.get("inputSchema") or {},
                })
    init_result = (init_msg or {}).get("result") if isinstance(init_msg, dict) else None
    collections: list[dict[str, Any]] = []
    total_documents = 0
    has_vector_index = False
    if any(t.get("name") == "status" for t in tools):
        status_body = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "status", "arguments": {}}}
        status_raw, _ = await _upstream_introspect(cfg, "/mcp", method="POST", body=status_body)
        status_msg = status_raw if isinstance(status_raw, dict) else _parse_mcp_message(str(status_raw or ""))
        status_res = (status_msg or {}).get("result") if isinstance(status_msg, dict) else None
        sc = status_res.get("structuredContent") if isinstance(status_res, dict) else None
        if isinstance(sc, dict):
            total_documents = int(sc.get("totalDocuments") or 0)
            has_vector_index = bool(sc.get("hasVectorIndex"))
            for col in sc.get("collections") or []:
                if isinstance(col, dict) and isinstance(col.get("name"), str):
                    collections.append({
                        "name": col["name"],
                        "documents": int(col.get("documents") or 0),
                        "pattern": str(col.get("pattern") or ""),
                        "lastUpdated": str(col.get("lastUpdated") or ""),
                    })
    return {
        "tools": tools,
        "collections": collections,
        "totalDocuments": total_documents,
        "hasVectorIndex": has_vector_index,
        "searchModes": [
            {"value": "hybrid", "label": "Hybrid (query · BM25 + Vector + Rerank)"},
            {"value": "lex", "label": "Lexical BM25 (search · exact keywords)"},
            {"value": "vec", "label": "Vector Semantic (vsearch · embeddings)"},
            {"value": "hyde", "label": "HyDE Expansion (hypothetical answer)"},
        ],
        "guidance": NATIVE_GUIDANCE["qmd"],
        "serverInfo": init_result.get("serverInfo") if isinstance(init_result, dict) else None,
        "instructions": init_result.get("instructions") if isinstance(init_result, dict) else None,
        "transport": "mcp",
    }


INTROSPECTORS = {
    "openvino": introspect_openvino,
    "colibri": introspect_colibri,
    "ollaya": introspect_ollaya,
    "k-ais": introspect_capabilities,
    "web": introspect_capabilities,
    "qmd": introspect_qmd,
}


def _apply_video_asr_schema_fallback(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure Video Digest advertises auto/hex/docling_whisper ASR engines."""
    backends = payload.get("backends")
    k_ais = backends.get("k-ais") if isinstance(backends, dict) else None
    schema = k_ais.get("schema") if isinstance(k_ais, dict) else None
    video = schema.get("video") if isinstance(schema, dict) else None
    if not isinstance(video, dict):
        return payload
    models = video.get("asr_models")
    clean = [str(m) for m in models if isinstance(m, str) and m.strip()] if isinstance(models, list) else []
    for engine in META_CONFIG_VIDEO_ASR_ENGINES:
        if engine not in clean:
            clean.append(engine)
    updated = dict(video)
    updated["asr_models"] = clean
    updated.setdefault("default_asr_model", "auto")
    updated["asr_engines"] = list(META_CONFIG_VIDEO_ASR_ENGINES)
    engine_spec = dict(video.get("asr_engine")) if isinstance(video.get("asr_engine"), dict) else {}
    engine_spec.setdefault("default", "auto")
    engine_spec.setdefault("options", list(META_CONFIG_VIDEO_ASR_ENGINES))
    updated["asr_engine"] = engine_spec
    schema["video"] = updated
    return payload


async def build_studio_schema(
    gw: GatewayState,
    *,
    refresh: bool = False,
    meta_registry: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Build (or return cached) live dynamic UI schema across all enabled backends."""
    now = time.monotonic()
    cached = gw.studio_schema_cache
    if not refresh and cached and now - cached[0] < STUDIO_SCHEMA_TTL_SEC:
        payload = _apply_video_asr_schema_fallback(cached[1])
        payload["meta_config"] = effective_meta_config(gw, meta_registry)
        return payload, True
    names = [
        name for name in sorted(gw.backends)
        if gw.backend_enabled(name) and gw.backend_urls(name)
    ]

    async def one(name: str) -> dict[str, Any]:
        cfg = gw.backend_config(name)
        assert cfg is not None
        fn = INTROSPECTORS.get(name, introspect_capabilities)
        error = ""
        try:
            data = await asyncio.wait_for(fn(cfg), timeout=STUDIO_INTROSPECT_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            data, error = {}, "introspection timeout"
        except Exception as exc:
            data, error = {}, type(exc).__name__
        if not isinstance(data, dict):
            data = {}
        has_payload = bool(data.get("models") or data.get("schema") or data.get("options") or data.get("tools"))
        error = error or ("discovery unavailable" if not has_payload else "")
        if error:
            data["error"] = error
        return {
            "enabled": True,
            "status": "up" if has_payload and not error else ("degraded" if has_payload else "down"),
            "error": error,
            "discovery_error": "" if has_payload else error,
            **data,
        }

    pairs = await asyncio.gather(*(one(name) for name in names), return_exceptions=True)
    backends: dict[str, dict[str, Any]] = {}
    for name, result in zip(names, pairs):
        if isinstance(result, BaseException):
            backends[name] = {"enabled": True, "status": "down", "error": type(result).__name__}
        else:
            backends[name] = result
    payload = {
        "version": STUDIO_SCHEMA_VERSION,
        "server_time": utc_now(),
        "cached": False,
        "refreshed": bool(refresh),
        "ttl_sec": STUDIO_SCHEMA_TTL_SEC,
        "backends": backends,
        "capabilities": STUDIO_CAPABILITIES,
        "meta_config": effective_meta_config(gw, meta_registry),
    }
    _apply_video_asr_schema_fallback(payload)
    gw.studio_schema_cache = (now, payload)
    return payload, False


def filter_studio_schema_for_token(
    payload: dict[str, Any],
    tok: dict[str, Any],
    gw: GatewayState,
) -> dict[str, Any]:
    """Return a copy of the live schema limited to the token's scopes and allowed models."""
    scopes = tok["scopes"]
    allowed_models = tok["allowed_models"]
    model_filter = None if (not allowed_models or "*" in allowed_models) else set(allowed_models)
    out: dict[str, Any] = {}
    for name, entry in (payload.get("backends") or {}).items():
        if "*" not in scopes and gw.backend_scope(name) not in scopes:
            continue
        item = dict(entry)
        if model_filter is not None:
            if isinstance(item.get("models"), list):
                item["models"] = [m for m in item["models"] if _model_id(m) in model_filter]
            if isinstance(item.get("model_info"), list):
                item["model_info"] = [m for m in item["model_info"] if _model_id(m) in model_filter]
            image_schema = (item.get("schema") or {}).get("image")
            if isinstance(image_schema, dict) and isinstance(image_schema.get("models"), list):
                image_schema = dict(image_schema)
                image_schema["models"] = [m for m in image_schema["models"] if _model_id(m) in model_filter]
                item["schema"] = {**(item.get("schema") or {}), "image": image_schema}
        out[name] = item
    allowed_backends = set(out.keys())
    filtered = {
        k: v for k, v in payload.items()
        if k not in ("meta_config_schema", "backends")
    }
    return {
        **filtered,
        "auth_mode": "bearer",
        "token_prefix": tok["prefix"],
        "token_scopes": list(scopes),
        "allowed_models": list(allowed_models),
        "allowed_backends": sorted(allowed_backends),
        "backends": out,
    }
