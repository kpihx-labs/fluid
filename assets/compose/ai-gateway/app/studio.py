"""Agnostic interactive Studio execution engine.

Handles JSON, multipart/form-data and zero-buffering SSE passthrough for ANY
enabled gateway backend (explicit /<backend>/... and unified /v1/* routes).
No domains, IPs, model names or secrets are hardcoded here.
"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.runtime import GatewayState, safe_upstream_url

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
        client = await gw.get_upstream_client(backend, url)
        kwargs: dict[str, Any] = {
            "method": method,
            "url": target_path,
            "headers": fwd_headers,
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
            candidate = await client.send(req, stream=True)
        except httpx.TimeoutException as exc:
            gw.record_upstream_outcome(backend, url, "down", (time.monotonic() - t_up) * 1000, type(exc).__name__)
            status_code, error = 504, "Upstream timeout"
            continue
        except httpx.HTTPError as exc:
            gw.record_upstream_outcome(backend, url, "down", (time.monotonic() - t_up) * 1000, type(exc).__name__)
            status_code, error = 502, f"Upstream unreachable ({type(exc).__name__})"
            continue

        latency_ms = (time.monotonic() - t_up) * 1000
        if candidate.status_code in FAILOVER_STATUS_CODES:
            await candidate.aclose()
            gw.record_upstream_outcome(backend, url, "down", latency_ms, f"HTTP {candidate.status_code}")
            status_code, error = candidate.status_code, f"Upstream returned {candidate.status_code}"
            continue
        gw.record_upstream_outcome(
            backend, url, "up" if 200 <= candidate.status_code < 300 else "down",
            latency_ms, "" if 200 <= candidate.status_code < 300 else f"HTTP {candidate.status_code}",
        )
        upstream_resp = candidate
        chosen_idx, chosen_url = idx, url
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
        try:
            async for chunk in upstream_resp.aiter_bytes():
                yield chunk
        finally:
            await upstream_resp.aclose()

    return StreamingResponse(
        stream_body(),
        status_code=upstream_resp.status_code,
        headers=resp_headers,
        media_type=upstream_resp.headers.get("content-type") or None,
    )


async def execute_studio_request(
    request: Request,
    gw: GatewayState,
    *,
    hop_by_hop: set[str] | frozenset[str],
    fetch_catalog,
    err,
) -> Response:
    """Parse JSON or multipart Studio execute envelope and proxy to the resolved backend."""
    t0 = time.monotonic()
    max_body = int(gw.settings["max_body_bytes"])
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > max_body:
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

    if "multipart/form-data" in content_type:
        try:
            form = await request.form()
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
    elif "application/json" in content_type or not content_type:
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

    if len(body_bytes) > max_body:
        return err("Payload too large", 413)
    if method not in PROXY_METHODS:
        return err(f"Unsupported method '{method}'", 400)
    if query and "?" not in raw_path:
        raw_path = f"{raw_path}?{query}"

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

    return await forward_to_upstream(
        gw, backend, method, target_path,
        body_bytes=body_bytes, content_type=upstream_ct,
        files=files, data=data, extra_headers=extra_headers,
        hop_by_hop=hop_by_hop, err=err, t0=t0,
    )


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
