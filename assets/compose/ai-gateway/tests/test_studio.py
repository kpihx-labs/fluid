"""Interactive Studio tests: Bearer-gated /studio and admin /api/admin/studio/execute.

Covers auth, CSRF, JSON, multipart, SSE passthrough, unified /v1/* routing,
error handling and Token Simulation Mode against real scopes / models / limits.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("AI_GATEWAY_CONFIG", str(ROOT / "config.yaml"))
os.environ.setdefault("AI_GATEWAY_DB_PATH", str(Path(tempfile.gettempdir()) / "ai_gateway_studio_import.db"))

from test_gateway import (  # noqa: E402, F401
    ADMIN_PASSWORD, ADMIN_USERNAME, SESSION_SECRET,
    _isolated_app, auth_header, create_token, create_user, login,
    dead_upstream, error_upstream, fixed_health_upstream_factory,
    gw, host_strict_upstream, ollaya_like_upstream, slow_upstream,
    unified_app, upstream,
)

STUDIO_EXECUTE = "/api/admin/studio/execute"


# ------------------------------------------------------------------ /studio

def test_studio_route_bearer_gate_and_no_admin_tabs(gw):
    client = gw.client
    html = (ROOT / "www" / "studio.html").read_text(encoding="utf-8")
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")

    # Shell loads for browsers (they supply a Bearer token in sessionStorage).
    no_header = client.get("/studio")
    assert no_header.status_code == 200, no_header.text
    assert "text/html" in no_header.headers["content-type"]
    assert no_header.headers["x-studio-mode"] == "token-gate"
    assert "/static/studio.js" in no_header.text and "/static/studio.css" in no_header.text

    # No admin Users / Tokens / Audit tabs in the standalone Studio.
    for forbidden in ("Users & Tokens", "Audit Logs", "/api/admin/users", "/api/admin/tokens", "/api/admin/logs"):
        assert forbidden not in html
        assert forbidden not in js
    assert "sessionStorage" in js and "localStorage" not in js

    # Any active Bearer token can enter; invalid / blocked tokens are refused.
    assert client.get("/studio", headers={"Authorization": "Bearer invalid-token"}).status_code == 401
    headers = login(client)
    user = create_user(client, headers, "studio-user")
    tok = create_token(client, headers, user["id"], scopes=["*"])
    ok = client.get("/studio", headers=auth_header(tok["token"]))
    assert ok.status_code == 200 and ok.headers["x-studio-mode"] == "bearer"
    assert client.get("/studio", headers={"X-API-Key": tok["token"]}).status_code == 200

    assert client.post(f"/api/admin/tokens/{tok['id']}/status", json={"status": "blocked"}, headers=headers).status_code == 200
    assert client.get("/studio", headers=auth_header(tok["token"])).status_code == 403

    caps = client.get("/studio/capabilities").json()["capabilities"]
    assert len(caps) == 9
    assert {c["id"] for c in caps} == {
        "chat", "systemone", "audio-id", "voice", "vision",
        "documents", "detectors", "research", "qmd",
    }


def test_studio_admin_dashboard_tab_wiring():
    html = (ROOT / "www" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "www" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "www" / "style.css").read_text(encoding="utf-8")
    assert "/static/studio.css" in html
    assert "{ id: 'studio', label: 'Studio' }" in js
    assert "renderStudio()" in js and "import('/static/studio.js')" in js
    assert "mode: 'admin'" in js
    assert (ROOT / "www" / "studio.css").is_file()
    assert ".st-shell" in (ROOT / "www" / "studio.css").read_text(encoding="utf-8")


def test_studio_js_shell_sanity():
    """Guard against ES-module `this` loss, escaped markup and missing live sync."""
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    css = (ROOT / "www" / "studio.css").read_text(encoding="utf-8")
    # renderList is an arrow closure: a plain function loses `this` in strict ES modules.
    assert "const renderList = (filter = '') => {" in js
    assert "function renderList(" not in js
    # Inspector toggle renders real markup, not escaped HTML text.
    assert "'⌘ <span class=\"label\">Inspector</span>'" not in js
    assert "el('span', { class: 'label', text: 'Inspector' })" in js
    # Responsive drawer toggle class must match studio.css media queries.
    assert "st-btn sm st-drawer-toggle insp" in js
    assert ".st-drawer-toggle.insp { display: inline-flex; }" in css
    # Delegated Human → Dev Inspector real-time sync on every builder input.
    assert "instance.node.addEventListener('input', syncInspector)" in js
    assert "instance.node.addEventListener('change', syncInspector)" in js
    # System-1 default enum options must be normalized before .join().
    assert "const initialOptions = Array.isArray(data.options)" in js
    assert "(data.options || 'approve, reject, escalate').join" not in js
    # Switching capability must not collapse the desktop Dev Inspector pane.
    assert "this.state.railOpen = false;\n              this.syncShellClasses();\n              this.renderRail();" in js
    # el() must set the live value property after children so Raw Editor seeds correctly.
    assert "node.value = String(attrs.value);" in js
    # Mobile rail toggle must match .st-drawer-toggle.rail and topbar stays above backdrop.
    assert "'sm icon st-drawer-toggle rail'" in js
    assert "z-index: 45;" in css


# --------------------------------------------------- /api/admin/studio/execute

def test_studio_execute_auth_and_csrf(gw):
    client = gw.client
    body = {"method": "GET", "path": "/openvino/v1/models"}
    assert client.post(STUDIO_EXECUTE, json=body).status_code == 401
    headers = login(client)
    assert client.post(STUDIO_EXECUTE, json=body, headers={"X-Forwarded-For": "10.0.0.1"}).status_code == 403
    assert client.post(
        STUDIO_EXECUTE, json=body,
        headers={"X-Forwarded-For": "10.0.0.1", "X-CSRF-Token": "wrong"},
    ).status_code == 403
    ok = client.post(STUDIO_EXECUTE, json=body, headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["object"] == "list"
    assert ok.headers["x-studio-backend"] == "openvino"
    assert ok.headers["x-studio-upstream"]
    assert float(ok.headers["x-studio-latency-ms"]) >= 0
    assert ok.headers["x-accel-buffering"] == "no"
    assert client.post("/api/admin/logout", headers=headers).status_code == 200
    assert client.post(STUDIO_EXECUTE, json=body, headers=headers).status_code == 401


def test_studio_execute_json_unified_v1_and_sse(gw):
    client = gw.client
    headers = login(client)

    # Explicit backend POST (JSON envelope).
    r = client.post(STUDIO_EXECUTE, json={
        "method": "POST", "path": "/openvino/v1/chat/completions",
        "body": {"model": "model-alpha", "messages": [{"role": "user", "content": "ping"}], "stream": False},
    }, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["path"] == "/v1/chat/completions"
    assert r.json()["model"] == "model-alpha"
    assert r.headers["x-studio-backend"] == "openvino"
    assert r.headers["content-type"].startswith("application/json")

    # Unified /v1/* model-based auto-routing.
    v1 = client.post(STUDIO_EXECUTE, json={
        "method": "POST", "path": "/v1/chat/completions",
        "body": {"model": "model-beta", "stream": False},
    }, headers=headers)
    assert v1.status_code == 200, v1.text
    assert v1.headers["x-studio-backend"] == "openvino"
    assert v1.json()["path"] == "/v1/chat/completions"

    # Zero-buffering SSE passthrough with full Studio headers.
    with client.stream("GET", "/openvino/sse", headers=auth_header(create_token(
        client, headers, create_user(client, headers, "sse-studio")["id"]
    )["token"])) as direct:
        direct_body = "".join(direct.iter_text())
    assert [l.strip() for l in direct_body.splitlines() if l.startswith("data: chunk-")] == [
        "data: chunk-0", "data: chunk-1", "data: chunk-2",
    ]
    with client.stream("POST", STUDIO_EXECUTE, json={
        "method": "GET", "path": "/openvino/sse",
    }, headers=headers) as sse:
        assert sse.status_code == 200
        assert "text/event-stream" in sse.headers["content-type"]
        assert sse.headers["x-studio-upstream"]
        assert float(sse.headers["x-studio-latency-ms"]) >= 0
        body = "".join(sse.iter_text())
    assert [l.strip() for l in body.splitlines() if l.startswith("data: chunk-")] == [
        "data: chunk-0", "data: chunk-1", "data: chunk-2",
    ]


def test_studio_execute_multipart_form_and_file(gw, monkeypatch):
    client = gw.client
    headers = login(client)
    resp = client.post(STUDIO_EXECUTE, data={
        "method": "POST",
        "path": "/k-ais/stt",
        "backend": "k-ais",
        "language": "en",
        "mode": "recording",
    }, files={"file": ("clip.wav", b"RIFF-fake-audio-bytes", "audio/wav")}, headers=headers)
    # k-ais is not enabled in gw fixture -> clean 403 before multipart forwarding.
    assert resp.status_code == 403
    assert "disabled" in resp.json()["detail"].lower()

    # Dedicated echo upstream proves multipart file bytes & form fields reach the backend.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class EchoMultipart(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            out = json.dumps({
                "path": self.path,
                "content_type": self.headers.get("Content-Type", ""),
                "raw": body.decode("utf-8", "replace"),
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), EchoMultipart)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    echo = f"http://127.0.0.1:{srv.server_port}"
    try:
        app = _isolated_app(
            Path(tempfile.mkdtemp()), monkeypatch, echo,
            db_name="studio-multipart.db", WEB_ENABLED="true", WEB_UPSTREAM_URL=echo,
        )
        with TestClient(app, base_url="https://testserver") as c:
            h = login(c)
            r = c.post(STUDIO_EXECUTE, data={
                "method": "POST", "path": "/web/audio", "mode": "recording", "duration": "12",
            }, files={"file": ("clip.wav", b"RIFF-fake-audio-bytes", "audio/wav")}, headers=h)
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["path"] == "/audio"
            assert "multipart/form-data" in data["content_type"]
            assert "RIFF-fake-audio-bytes" in data["raw"]
            assert 'name="mode"' in data["raw"] and "recording" in data["raw"]
            assert 'name="duration"' in data["raw"] and "12" in data["raw"]
            assert r.headers["x-studio-backend"] == "web"
            assert r.headers["x-studio-upstream"]
            assert float(r.headers["x-studio-latency-ms"]) >= 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_studio_execute_all_enabled_backends(tmp_path, monkeypatch, upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="studio-all.db",
        OPENVINO_ENABLED="true", OPENVINO_UPSTREAM_URL=upstream,
        COLIBRI_ENABLED="true", COLIBRI_UPSTREAM_URL=upstream,
        OLLAYA_ENABLED="true", OLLAYA_UPSTREAM_URL=upstream,
        K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=upstream,
        QMD_ENABLED="true", QMD_UPSTREAM_URL=upstream,
        WEB_ENABLED="true", WEB_UPSTREAM_URL=upstream,
        HEX_ENABLED="true", HEX_UPSTREAM_URL=upstream,
    )
    with TestClient(app, base_url="https://testserver") as c:
        h = login(c)
        for path, backend in [
            ("/openvino/v1/chat/completions", "openvino"),
            ("/colibri/v1/chat/completions", "colibri"),
            ("/ollaya/v1/systemone", "ollaya"),
            ("/k-ais/detect", "k-ais"),
            ("/qmd/mcp", "qmd"),
            ("/web/search", "web"),
            ("/hex/v1/models", "hex"),
            ("/v1/chat/completions", "openvino"),
        ]:
            payload = {"method": "GET" if path.endswith("/models") else "POST", "path": path}
            if payload["method"] == "POST":
                payload["body"] = {"model": "model-alpha", "query": "studio", "text": "hello"}
            r = c.post(STUDIO_EXECUTE, json=payload, headers=h)
            assert r.status_code == 200, (path, r.text)
            assert r.headers["x-studio-backend"] == backend
            assert r.headers["x-studio-upstream"]
            assert float(r.headers["x-studio-latency-ms"]) >= 0


def test_studio_execute_error_handling(gw, dead_upstream, monkeypatch):
    client = gw.client
    headers = login(client)

    assert client.post(STUDIO_EXECUTE, content=b"{not-json", headers={**headers, "Content-Type": "application/json"}).status_code == 400
    assert client.post(STUDIO_EXECUTE, json=[], headers=headers).status_code == 400
    assert client.post(STUDIO_EXECUTE, json={"path": "openvino/v1/models"}, headers=headers).status_code == 400
    assert client.post(STUDIO_EXECUTE, json={"path": "/openvino/../etc/passwd"}, headers=headers).status_code == 400
    assert client.post(STUDIO_EXECUTE, json={"path": "/no-such-backend/v1/models"}, headers=headers).status_code == 404
    assert client.post(STUDIO_EXECUTE, json={"path": "/hex/v1/models"}, headers=headers).status_code == 403
    assert client.post(STUDIO_EXECUTE, json={"method": "TRACE", "path": "/openvino/v1/models"}, headers=headers).status_code == 400
    assert client.post(STUDIO_EXECUTE, json={"method": "POST", "path": "/v1/chat/completions", "body": {"model": "unknown-xyz"}}, headers=headers).status_code == 404
    assert client.put("/api/admin/settings", json={"max_body_bytes": 4096}, headers=headers).status_code == 200
    assert client.post(STUDIO_EXECUTE, json={"method": "POST", "path": "/openvino/v1/chat/completions", "body": {"x": "y" * 5000}}, headers=headers).status_code == 413

    app = _isolated_app(
        Path(tempfile.mkdtemp()), monkeypatch, dead_upstream,
        db_name="studio-dead.db", OPENVINO_ENABLED="true", OPENVINO_UPSTREAM_URL=dead_upstream,
    )
    with TestClient(app, base_url="https://testserver") as c:
        h = login(c)
        r = c.post(STUDIO_EXECUTE, json={"method": "GET", "path": "/openvino/v1/models"}, headers=h)
        assert r.status_code == 502
        assert r.headers["x-studio-upstream"] == "unreachable"
        assert float(r.headers["x-studio-latency-ms"]) >= 0


def test_studio_token_simulation_real_scopes_models_and_limits(gw):
    """Direct /<backend>/... calls with a simulated Bearer enforce real token policy."""
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "sim-user")
    tok = create_token(client, headers, user["id"], scopes=["openvino"], allowed_models=["model-alpha"])
    raw = tok["token"]

    assert client.get("/openvino/v1/models", headers=auth_header(raw)).status_code == 200
    assert client.get("/qmd/v1/models", headers=auth_header(raw)).status_code == 403
    bad_model = client.post(
        "/openvino/v1/chat/completions", json={"model": "model-beta"}, headers=auth_header(raw)
    )
    assert bad_model.status_code == 403 and "model" in bad_model.json()["detail"].lower()
    allowed = client.post(
        "/openvino/v1/chat/completions", json={"model": "model-alpha"}, headers=auth_header(raw)
    )
    assert allowed.status_code == 200

    assert client.put("/api/admin/settings", json={
        "default_token_rpm": 1, "default_token_burst": 1,
    }, headers=headers).status_code == 200
    assert client.get("/openvino/v1/models", headers=auth_header(raw)).status_code == 200
    limited = client.get("/openvino/v1/models", headers=auth_header(raw))
    assert limited.status_code == 429 and "token" in limited.json()["detail"].lower()
