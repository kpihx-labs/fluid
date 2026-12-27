"""Interactive Studio tests: Bearer-gated /studio and admin /api/admin/studio/execute.

Covers auth, CSRF, JSON, multipart, SSE passthrough, unified /v1/* routing,
error handling and Token Simulation Mode against real scopes / models / limits.
"""

from __future__ import annotations

import json
import os
import subprocess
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


# ------------------------------------------- Studio JS -> multipart envelope regression

# Executes the real buildFetch() method from www/studio.js in Node (which has
# native FormData/File) so JS-side control-field wiring is tested, not guessed.
_BUILD_FETCH_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const header = '  buildFetch(preview) {';
const start = src.indexOf(header);
const end = src.indexOf('\n  async rawFetch(', start);
if (start < 0 || end < 0) throw new Error('buildFetch not found in studio.js');
const control = src.match(/^const ADMIN_CONTROL_FIELDS = (.*);$/m);
const envelope = src.match(/^const ADMIN_ENVELOPE_FIELDS = (.*);$/m);
if (!control || !envelope) throw new Error('Admin control field sets not found in studio.js');
const adminControlFields = new Function('return ' + control[1])();
const adminEnvelopeFields = new Function('return ' + envelope[1])();
const body = src.slice(start + header.length, end).replace(/\n  \}\s*$/, '');
const buildFetch = new Function('ADMIN_CONTROL_FIELDS', 'ADMIN_ENVELOPE_FIELDS', 'preview', body);
const file = new File([new Uint8Array([82, 73, 70, 70, 45, 102, 97, 107, 101])],
                      process.argv[2], { type: process.argv[3] });
const preview = {
  method: 'POST',
  path: process.argv[4],
  formData: JSON.parse(process.argv[5] || '{}'),
  file,
  fileField: 'file',
  headers: JSON.parse(process.argv[6] || '{}'),
};
const sim = process.argv[7] === 'sim';
const ctx = {
  mode: sim ? 'standalone' : 'admin',
  state: { simulation: sim },
  token: sim ? 'sk-ai-test-token' : null,
  csrf: 'csrf-test-value',
};
const out = buildFetch.call(ctx, adminControlFields, adminEnvelopeFields, preview);
const entries = [];
for (const [key, val] of out.init.body.entries()) {
  entries.push(typeof val === 'string'
    ? [key, val]
    : [key, { filename: val.name, type: val.type, size: val.size }]);
}
console.log(JSON.stringify({
  url: out.url, method: out.init.method, sim: out.sim, envelope: out.envelope,
  headers: out.init.headers, credentials: out.init.credentials, entries,
}));
"""


def _node_build_fetch(preview_path, filename, mime, form_data=None, headers=None, mode="admin"):
    cmd = [
        "node", "-e", _BUILD_FETCH_HARNESS, "--",
        str(ROOT / "www" / "studio.js"), filename, mime, preview_path,
        json.dumps(form_data or {}), json.dumps(headers or {}), mode,
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    result = json.loads(out.stdout)
    entries = result["entries"]
    return result, dict((k, v) for k, v in entries if isinstance(v, str)), [
        (k, v) for k, v in entries if isinstance(v, dict)
    ]


def test_studio_js_multipart_envelope_admin_and_token_modes():
    """buildFetch() must send control fields only in Admin Execute mode."""
    cases = [
        ("/web/audio", "capture.webm", "audio/webm;codecs=opus",
         {"mode": "recording", "offset": "0", "duration": "12"}),
        ("/k-ais/stt", "capture.webm", "audio/webm;codecs=opus", {"backend": "auto"}),
        ("/k-ais/ocr", "ocr.png", "image/png", {"backend": "auto", "lang": "eng"}),
        ("/k-ais/nobg", "photo.png", "image/png", {}),
        ("/k-ais/pdf/extract", "doc.pdf", "application/pdf", {"mode": "fast"}),
        ("/k-ais/pdf/audit", "doc.pdf", "application/pdf", {}),
        ("/k-ais/video/digest", "clip.mp4", "video/mp4",
         {"sampling_mode": "fixed", "ocr_keyframes": "true", "asr_model": "whisper_turbo"}),
    ]
    extra_headers = {"Accept": "application/json"}
    for path, filename, mime, form_data in cases:
        admin, fields, files = _node_build_fetch(
            path, filename, mime, form_data, extra_headers, mode="admin"
        )
        assert admin["url"] == "/api/admin/studio/execute"
        assert admin["method"] == "POST"
        assert admin["envelope"] is True and admin["sim"] is False
        assert admin["headers"]["X-CSRF-Token"] == "csrf-test-value"
        assert not any(k.lower() == "content-type" for k in admin["headers"])
        assert fields["path"] == path and fields["method"] == "POST"
        assert json.loads(fields["headers"]) == extra_headers
        assert len(files) == 1 and files[0][0] == "file"
        assert files[0][1]["filename"] == filename and files[0][1]["type"] == mime
        nested = {k: v for k, v in form_data.items() if k in ("backend", "body", "form_data", "query")}
        if nested:
            assert json.loads(fields["form_data"]) == nested
        assert all(fields[k] == v for k, v in form_data.items() if k not in nested)

        sim, sim_fields, sim_files = _node_build_fetch(
            path, filename, mime, form_data, extra_headers, mode="sim"
        )
        assert sim["url"] == path
        assert sim["method"] == "POST"
        assert sim["envelope"] is False and sim["sim"] is True
        assert sim["headers"]["Authorization"] == "Bearer sk-ai-test-token"
        assert "X-CSRF-Token" not in sim["headers"]
        assert not any(k.lower() == "content-type" for k in sim["headers"])
        assert not any(k in sim_fields for k in ("path", "method", "headers", "body", "form_data", "query"))
        assert len(sim_files) == 1 and sim_files[0][1]["filename"] == filename
        assert all(sim_fields[k] == v for k, v in form_data.items())

    # Reserved payload keys cannot shadow the Admin Execute control fields.
    admin, fields, _ = _node_build_fetch(
        "/web/audio", "clip.wav", "audio/wav", {"mode": "recording", "path": "/evil", "method": "GET"}
    )
    assert fields["path"] == "/web/audio" and fields["method"] == "POST"
    assert fields["mode"] == "recording"

    # k-ais 'backend' form field is reserved in the Admin envelope but must still
    # reach the upstream via nested form_data JSON; Token mode sends it directly.
    admin, fields, _ = _node_build_fetch(
        "/k-ais/ocr", "ocr.png", "image/png", {"backend": "tesseract", "lang": "eng"}
    )
    assert "backend" not in fields and fields["lang"] == "eng"
    assert json.loads(fields["form_data"]) == {"backend": "tesseract"}
    sim, sim_fields, _ = _node_build_fetch(
        "/k-ais/ocr", "ocr.png", "image/png", {"backend": "tesseract", "lang": "eng"}, mode="sim"
    )
    assert sim_fields["backend"] == "tesseract" and "form_data" not in sim_fields

    # Upstream builders must keep the exact multipart field names expected by web /audio and k-ais.
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    for needle in (
        "formData: { mode: modeSel.value, offset: offsetIn.value, duration: durationIn.value },",
        "formData: { backend: sttBackend.value,",
        "formData: { backend: ocrBackend.value, lang: ocrLang.value }",
        "formData: {\n      sampling_mode: samplingSel.value, ocr_keyframes: String(ocrKeyframes.checked), asr_model: asrSel.value,",
        "path: '/k-ais/nobg', file: nobgDrop.file(), fileField: 'file'",
        "path: '/k-ais/pdf/audit', file: pdfAuditDrop.file(), fileField: 'file'",
    ):
        assert needle in js


def test_studio_execute_multipart_js_envelope_roundtrip(monkeypatch):
    """Feed the exact FormData envelope from studio.js into /api/admin/studio/execute."""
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
                "raw": body.decode("latin-1"),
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
            db_name="studio-js-envelope.db",
            WEB_ENABLED="true", WEB_UPSTREAM_URL=echo,
            K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
        )
        with TestClient(app, base_url="https://testserver") as c:
            h = login(c)
            for filename, mime, payload in (
                ("clip.wav", "audio/wav", b"RIFF-fake-audio-bytes"),
                ("capture.webm", "audio/webm;codecs=opus", b"\x1aE\xdf\xa3FAKE-WEBM-AUDIO"),
            ):
                admin, fields, files = _node_build_fetch(
                    "/web/audio", filename, mime,
                    {"mode": "recording", "offset": "0", "duration": "12"},
                )
                data = {k: v for k, v in fields.items() if k != "headers"}
                if "headers" in fields:
                    data["headers"] = fields["headers"]
                upload = [(files[0][0], (files[0][1]["filename"], payload, files[0][1]["type"]))]

                r = c.post(STUDIO_EXECUTE, data=data, files=upload, headers=h)
                assert r.status_code == 200, r.text
                echoed = r.json()
                assert echoed["path"] == "/audio"
                assert "multipart/form-data" in echoed["content_type"]
                raw = echoed["raw"]
                assert payload.decode("latin-1") in raw
                assert f'filename="{filename}"' in raw
                assert f"Content-Type: {mime}" in raw
                assert 'name="mode"' in raw and "recording" in raw
                assert 'name="duration"' in raw and "12" in raw
                # Control fields are consumed by the gateway, never forwarded upstream.
                assert 'name="path"' not in raw
                assert 'name="method"' not in raw
                assert 'name="headers"' not in raw
                assert r.headers["x-studio-backend"] == "web"

                # The old buggy envelope (no control fields) produces the exact 400 seen in Studio.
                bad = c.post(
                    STUDIO_EXECUTE,
                    data={"mode": "recording", "offset": "0", "duration": "12"},
                    files=upload, headers=h,
                )
                assert bad.status_code == 400
                assert "Invalid path" in bad.json()["detail"]

            # Reserved 'backend' form field reaches k-ais via nested form_data JSON.
            admin, fields, files = _node_build_fetch(
                "/k-ais/ocr", "ocr.png", "image/png", {"backend": "tesseract", "lang": "eng"}
            )
            upload = [(files[0][0], (files[0][1]["filename"], b"FAKE-PNG-BYTES", files[0][1]["type"]))]
            r = c.post(STUDIO_EXECUTE, data=fields, files=upload, headers=h)
            assert r.status_code == 200, r.text
            assert r.headers["x-studio-backend"] == "k-ais"
            raw = r.json()["raw"]
            assert 'name="backend"' in raw and "tesseract" in raw
            assert 'name="lang"' in raw and "eng" in raw
            assert 'name="form_data"' not in raw
            assert 'name="path"' not in raw and 'name="method"' not in raw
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
