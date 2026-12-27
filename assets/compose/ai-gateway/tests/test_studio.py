"""Interactive Studio tests: Bearer-gated /studio and admin /api/admin/studio/execute.

Covers auth, CSRF, JSON, multipart, SSE passthrough, unified /v1/* routing,
error handling and Token Simulation Mode against real scopes / models / limits.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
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
    assert "sessionStorage" in js
    # UI collapse preferences may use localStorage, but bearer tokens never do.
    assert "localStorage" not in js or "localStorage.setItem(TOKEN_KEY" not in js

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
    # Responsive drawer toggles must match studio.css toggle styles.
    assert "st-toggle st-drawer-toggle insp" in js
    assert ".st-toggle" in css and ".st-drawer-toggle { display: inline-flex; }" in css
    # Delegated Human → Dev Inspector real-time sync on every builder input.
    assert "instance.node.addEventListener('input', syncInspector)" in js
    assert "instance.node.addEventListener('change', syncInspector)" in js
    # System-1 default enum options must be normalized before .join().
    assert "const initialOptions = Array.isArray(data.options)" in js
    assert "(data.options || 'approve, reject, escalate').join" not in js
    # Ollaya /v1/systemone rejects 'bool' with HTTP 422 INVALID_REQUEST.
    assert "'bool', 'bool (true/false)'" not in js
    assert "type: 'bool'" not in js
    # Switching capability must not collapse the desktop Dev Inspector pane.
    assert "this.state.railOpen = false;\n              this.syncShellClasses();\n              this.renderRail();" in js
    # el() must set the live value property after children so Raw Editor seeds correctly.
    assert "node.value = String(attrs.value);" in js
    # Mobile rail toggle must match .st-drawer-toggle; top bars stack above
    # drawers/backdrops and syncDrawerTop() offsets both from the live top bar height.
    assert "st-toggle st-drawer-toggle rail" in js
    style_css = (ROOT / "www" / "style.css").read_text(encoding="utf-8")

    def z_values(text, selector):
        out = []
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
            if any(part.strip() == selector for part in sel.split(",")):
                m = re.search(r"z-index:\s*(\d+)", body)
                if m:
                    out.append(int(m.group(1)))
        return out

    top_z = z_values(css, ".st-topbar") + z_values(style_css, ".topbar")
    drawer_z = (
        z_values(css, ".st-backdrop") + z_values(css, ".st-shell .st-inspector")
        + z_values(css, ".st-shell .st-rail") + z_values(style_css, ".sidebar-backdrop")
        + z_values(style_css, ".sidebar")
    )
    assert top_z and drawer_z and min(top_z) > max(drawer_z)
    assert "--drawer-top" in css and "--drawer-top" in style_css
    assert "function syncDrawerTop()" in js
    assert "document.querySelectorAll('.topbar, .st-topbar')" in js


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
const reqMethod = process.argv[8] || 'POST';
const file = reqMethod === 'POST'
  ? new File([new Uint8Array([82, 73, 70, 70, 45, 102, 97, 107, 101])],
             process.argv[2], { type: process.argv[3] })
  : undefined;
const preview = {
  method: reqMethod,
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
if (out.init.body && typeof out.init.body.entries === 'function') {
  for (const [key, val] of out.init.body.entries()) {
    entries.push(typeof val === 'string'
      ? [key, val]
      : [key, { filename: val.name, type: val.type, size: val.size }]);
  }
}
console.log(JSON.stringify({
  url: out.url, method: out.init.method, sim: out.sim, envelope: out.envelope,
  headers: out.init.headers, credentials: out.init.credentials, entries,
  body: typeof out.init.body === 'string' ? out.init.body : null,
}));
"""


def _node_build_fetch(preview_path, filename, mime, form_data=None, headers=None, mode="admin", method=None):
    cmd = [
        "node", "-e", _BUILD_FETCH_HARNESS, "--",
        str(ROOT / "www" / "studio.js"), filename, mime, preview_path,
        json.dumps(form_data or {}), json.dumps(headers or {}), mode, method or "POST",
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
        "formData: { mode: modeSel.value, offset: String(offsetIn.value()), duration: String(durationIn.value()) },",
        "formData: { backend: sttBackend.value,",
        "formData: { backend: ocrBackend.value, lang: ocrLang.value }",
        "formData: {\n      sampling_mode: samplingSel.value, ocr_keyframes: String(ocrKeyframes.checked),\n      asr_model: asrSel.value, asr_engine: asrEngineSel.value || 'auto',",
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


def test_studio_execute_binary_png_keyframe_roundtrip(monkeypatch):
    """Binary image/png keyframe GET streams raw bytes without JSON decoding."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import struct
    import threading
    import zlib

    def png_chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        + png_chunk(b"IEND", b"")
    )
    seen: list[tuple[str, str, str]] = []

    class EchoKeyframe(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            seen.append((self.command, self.path, self.headers.get("Accept", "")))
            body = png_bytes if re.fullmatch(
                r"/jobs/[A-Za-z0-9_-]+/keyframes/keyframe_\d+\.png", self.path
            ) else b'{"detail":"not found"}'
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if body == png_bytes else "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), EchoKeyframe)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    echo = f"http://127.0.0.1:{srv.server_port}"
    studio_path = "/k-ais/jobs/job-123/keyframes/keyframe_0001.png"
    upstream_path = "/jobs/job-123/keyframes/keyframe_0001.png"
    try:
        app = _isolated_app(
            Path(tempfile.mkdtemp()), monkeypatch, echo,
            db_name="studio-png.db", K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
        )
        with TestClient(app, base_url="https://testserver") as c:
            h = login(c)
            r = c.post(STUDIO_EXECUTE, json={
                "method": "GET", "path": studio_path, "headers": {},
            }, headers=h)
            assert r.status_code == 200, r.text
            assert r.headers["content-type"].startswith("image/png")
            assert r.content == png_bytes
            assert r.headers["x-studio-backend"] == "k-ais"
            assert r.headers["x-studio-upstream"]
            assert float(r.headers["x-studio-latency-ms"]) >= 0
            assert seen == [("GET", upstream_path, "*/*")]

            # Exact bodyless GET Admin Execute envelope from real buildFetch().
            admin, _, _ = _node_build_fetch(studio_path, "unused.png", "image/png", method="GET")
            assert admin["url"] == STUDIO_EXECUTE
            assert admin["method"] == "POST"
            assert admin["envelope"] is True and admin["sim"] is False
            assert admin["headers"]["Content-Type"] == "application/json"
            assert json.loads(admin["body"]) == {"method": "GET", "path": studio_path, "headers": {}}
            env_headers = {k: v for k, v in admin["headers"].items() if k.lower() != "x-csrf-token"}
            r2 = c.post(admin["url"], content=admin["body"], headers={**h, **env_headers})
            assert r2.status_code == 200, r2.text
            assert r2.headers["content-type"].startswith("image/png")
            assert r2.content == png_bytes
            assert r2.headers["x-studio-backend"] == "k-ais"
            assert r2.headers["x-studio-upstream"]
            assert float(r2.headers["x-studio-latency-ms"]) >= 0
            assert seen[-1] == ("GET", upstream_path, "*/*")

            # Standalone / Bearer-token mode targets the backend path directly.
            sim, _, _ = _node_build_fetch(studio_path, "unused.png", "image/png", method="GET", mode="sim")
            assert sim["url"] == studio_path
            assert sim["method"] == "GET"
            assert sim["sim"] is True and sim["envelope"] is False
            assert sim["headers"]["Authorization"] == "Bearer sk-ai-test-token"
            assert "X-CSRF-Token" not in sim["headers"]
            tok = create_token(c, h, create_user(c, h, "png-viewer")["id"])
            direct = c.get(sim["url"], headers=auth_header(tok["token"]))
            assert direct.status_code == 200, direct.text
            assert direct.headers["content-type"].startswith("image/png")
            assert direct.content == png_bytes
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------- Studio JS multi-backend nobg UI

# Executes the real buildVision() from www/studio.js in Node against a minimal
# DOM shim so live backend selection, guidance metadata and formData wiring are
# verified directly from the shipped JavaScript (no guessed snapshots).
_NODE_VISION_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
function slice(startMarker, endMarker) {
  const a = src.indexOf(startMarker);
  const b = src.indexOf(endMarker, a + 1);
  if (a < 0 || b < 0) throw new Error('Marker not found: ' + startMarker + ' / ' + endMarker);
  return src.slice(a, b);
}
const helpers = slice('const ADMIN_CONTROL_FIELDS', 'function parseSSE(');
const widgets = slice('function dropzoneWidget(', 'function recorderWidget(');
const vision = slice('function buildVision(app) {', 'function buildDocuments(app) {');

class FakeText {
  constructor(text) { this.textContent = String(text); }
}
class FakeNode {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.checked = false;
    this.listeners = {};
    this.style = { setProperty(k, v) { this[k] = v; } };
    this.classList = { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false };
  }
  append(...kids) {
    for (const k of kids.flat(Infinity)) {
      if (k === null || k === undefined || k === false) continue;
      this.children.push(k instanceof FakeNode || k instanceof FakeText ? k : new FakeText(k));
    }
  }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); }
  get firstChild() { return this.children[0] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'value') this.value = String(v); }
  addEventListener(k, fn) { (this.listeners[k] = this.listeners[k] || []).push(fn); }
  emit(k, evt = {}) { for (const fn of this.listeners[k] || []) fn(evt); }
  walk(out = []) { out.push(this); for (const c of this.children) if (c instanceof FakeNode) c.walk(out); return out; }
  all() { return this.walk(); }
  querySelector(sel) {
    const m = /^\[([^=\]]+)\]$/.exec(sel);
    const cls = sel.startsWith('.') ? sel.slice(1) : null;
    return this.all().find((n) => n !== this && (
      (m && n.attrs[m[1]] !== undefined) ||
      (cls && (n.className || '').split(/\s+/).includes(cls)) ||
      n.tagName === sel.toUpperCase()
    )) || null;
  }
  get text() {
    return this.textContent || this.children.map((c) => c instanceof FakeNode ? c.text : c.textContent).join('');
  }
}
global.Node = FakeNode;
global.HTMLInputElement = class HTMLInputElement extends FakeNode {};
global.HTMLSelectElement = class HTMLSelectElement extends FakeNode {};
global.HTMLTextAreaElement = class HTMLTextAreaElement extends FakeNode {};
global.document = { createElement: (t) => new FakeNode(t), createTextNode: (t) => new FakeText(t) };
global.URL = { createObjectURL: () => 'blob:test', revokeObjectURL: () => {} };

const app = JSON.parse(process.argv[2]);
app.refreshInspector = () => {};
app.liveUpdaters = [];
app.uploadBadgeUpdaters = [];
app.metaParam = () => ({});
app.uploadLimit = () => null;
app.backend = (name) => app.schema?.backends?.[name] || {};
app.schemaFor = (name, section) => app.backend(name).schema?.[section] || {};
const factory = new Function('app', helpers + '\n' + widgets + '\n' + vision + '\nreturn buildVision(app);');
const inst = factory(app);
const mode = process.argv[3];
const tab = (label) => inst.node.all().find((n) => n.tagName === 'BUTTON' && n.text === label);
const labels = () => inst.node.all().filter((n) => n.tagName === 'LABEL').map((n) => n.text);
const selects = () => inst.node.all().filter((n) => n.tagName === 'SELECT');
const options = (sel) => sel.all().filter((n) => n.tagName === 'OPTION').map((o) => [o.attrs.value, o.text]);
const inputs = () => inst.node.all().filter((n) => n.tagName === 'INPUT');

if (mode === 'result') {
  tab('Remove Background').emit('click');
  const host = new FakeNode('div');
  inst.renderResult(host, {
    status: 200, ok: true, headers: { 'x-backend': 'bgone' },
    blob: { type: 'image/png', size: 10 },
  }, { latencyMs: 12 });
  console.log(JSON.stringify({
    bar: host.all().find((n) => (n.className || '').includes('st-result-bar')).text,
    slider: !!host.all().find((n) => (n.className || '').includes('st-ba')),
  }));
} else {
  tab('Remove Background').emit('click');
  const allSelects = selects();
  const backendSel = allSelects.find((s) => options(s).some(([v]) => v === 'bgone'));
  const deviceSel = allSelects.find((s) => options(s).some(([v]) => v === 'cpu'));
  if (mode === 'bgone') {
    backendSel.value = 'bgone';
    backendSel.emit('change');
    inputs().find((n) => (n.attrs.placeholder || '').includes('ffffff')).value = 'ffffff';
    inputs().find((n) => (n.attrs.placeholder || '').includes('0.0')).value = '0.02';
    inputs().filter((n) => n.attrs.type === 'checkbox').forEach((c) => { c.checked = true; });
  } else if (mode === 'nobg') {
    backendSel.value = 'nobg';
    backendSel.emit('change');
    deviceSel.value = 'xpu';
  }
  const guide = inst.node.all().find((n) => n.attrs['data-nobg-guide'] !== undefined);
  const guideRow = (key) => guide?.querySelector(`[data-nobg-${key}]`)?.text || '';
  const out = {
    backendOptions: options(backendSel),
    backend: backendSel.value,
    device: deviceSel.value,
    guide: {
      description: guideRow('description'),
      when: guideRow('when'),
      limitations: guideRow('limitations'),
      speed: guideRow('speed'),
    },
    labels: labels(),
    preview: inst.preview(),
  };
  if (mode === 'other-tabs') {
    tab('Generate').emit('click');
    out.generateLabels = labels();
    tab('OCR').emit('click');
    out.ocrLabels = labels();
  }
  console.log(JSON.stringify(out));
}
"""

# Agnostic, schema-shaped fixture mirroring live k-ais /capabilities fields.
_NOBG_BACKENDS = [
    {
        "id": "auto", "label": "Auto (first available backend)",
        "description": "Selects the highest-priority installed background-removal backend.",
        "when_to_use": "Default choice when no specific engine is required.",
        "limitations": "The effective backend varies by host depending on installed binaries.",
        "speed_hint": "Depends on selected backend", "available": True,
        "supports": {"device": True, "bg_color": True, "fg_color": True,
                     "bg_threshold": True, "fg_threshold": True, "strict": True, "trim": True},
    },
    {
        "id": "nobg", "label": "nobg · Semantic Matting (AI)",
        "description": "Semantic alpha matting with a fine-tuned BiRefNet model.",
        "when_to_use": "Photos, gradients, anti-aliased edges, hair, logos and illustrations.",
        "limitations": "Slower on CPU; requires PyTorch and a ~200 MB model download.",
        "speed_hint": "~8-15s XPU / slower CPU", "available": True,
        "supports": {"device": True, "bg_color": False, "fg_color": False,
                     "bg_threshold": False, "fg_threshold": False, "strict": False, "trim": False},
    },
    {
        "id": "bgone", "label": "bgone · Fast Color Unmixing (Rust CPU)",
        "description": "Deterministic least-squares color unmixing for uniform backgrounds.",
        "when_to_use": "Uniform solid-color backgrounds with flat icons or simple logos.",
        "limitations": "Removes matching interior foreground colors; fails on gradients.",
        "speed_hint": "~0.2s CPU", "available": True,
        "supports": {"device": False, "bg_color": True, "fg_color": True,
                     "bg_threshold": True, "fg_threshold": True, "strict": True, "trim": True},
    },
    {
        "id": "rembg", "label": "rembg · ONNX Semantic Segmentation",
        "description": "Unavailable fallback backend.",
        "when_to_use": "Fallback when nobg is absent.",
        "limitations": "Requires ONNX weights.", "speed_hint": "~1-5s CPU", "available": False,
        "supports": {"device": False, "bg_color": False, "fg_color": False,
                     "bg_threshold": False, "fg_threshold": False, "strict": False, "trim": False},
    },
]


def _node_vision(schema, mode):
    cmd = ["node", "-e", _NODE_VISION_HARNESS, "--",
           str(ROOT / "www" / "studio.js"), json.dumps(schema), mode]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_studio_js_nobg_multibackend_guidance_and_supports():
    """Remove Background renders live backend catalog, guidance and supports-gated controls."""
    schema = {"schema": {"backends": {"k-ais": {
        "schema": {"nobg": {
            "devices": ["auto", "cpu", "cuda", "xpu"], "default_device": "auto",
            "default_backend": "auto", "backends": _NOBG_BACKENDS,
        }},
    }}}}
    auto = _node_vision(schema, "auto")
    ids = [v for v, _ in auto["backendOptions"]]
    assert ids == ["auto", "nobg", "bgone"]  # unavailable rembg filtered out
    assert "· ~0.2s CPU" in dict(auto["backendOptions"])["bgone"]
    assert "· ~8-15s XPU" in dict(auto["backendOptions"])["nobg"]
    assert auto["backend"] == "auto" and auto["device"] == "auto"
    assert "Selects the highest-priority" in auto["guide"]["description"]
    assert "Default choice" in auto["guide"]["when"]
    assert "varies by host" in auto["guide"]["limitations"]
    assert "Depends on selected backend" in auto["guide"]["speed"]
    assert auto["preview"]["formData"] == {"backend": "auto", "device": "auto"}

    bgone = _node_vision(schema, "bgone")
    # Guidance updates immediately on backend change and shows all live metadata.
    assert "least-squares color unmixing" in bgone["guide"]["description"]
    assert "Uniform solid-color backgrounds" in bgone["guide"]["when"]
    assert "matching interior foreground colors" in bgone["guide"]["limitations"]
    assert "~0.2s CPU" in bgone["guide"]["speed"]
    assert "Device" not in bgone["labels"]  # bgone does not support device
    for label in ("Background color (optional)", "Foreground color (optional)",
                  "BG snap threshold (0–1)", "FG similarity threshold (0–1)",
                  "Strict (require FG colors)", "Trim transparent edges"):
        assert label in bgone["labels"]
    assert bgone["preview"] == {
        "method": "POST", "path": "/k-ais/nobg", "file": None, "fileField": "file",
        "formData": {"backend": "bgone", "bg_color": "ffffff", "bg_threshold": "0.02",
                     "strict": "true", "trim": "true"},
    }

    nobg = _node_vision(schema, "nobg")
    assert "Semantic alpha matting" in nobg["guide"]["description"]
    assert "Photos, gradients" in nobg["guide"]["when"]
    assert "PyTorch" in nobg["guide"]["limitations"]
    assert "~8-15s XPU" in nobg["guide"]["speed"]
    assert "Device" in nobg["labels"]
    assert "Background color (optional)" not in nobg["labels"]
    assert "Strict (require FG colors)" not in nobg["labels"]
    assert nobg["preview"]["formData"] == {"backend": "nobg", "device": "xpu"}

    # X-Backend response badge rendered alongside the Before/After slider.
    result = _node_vision(schema, "result")
    assert "HTTP 200" in result["bar"] and "BACKEND bgone" in result["bar"]
    assert result["slider"] is True

    # Generate and OCR subtabs keep their original dynamic controls.
    other = _node_vision(schema, "other-tabs")
    assert "Prompt" in other["generateLabels"] and "Model / Checkpoint" in other["generateLabels"]
    assert "Language" in other["ocrLabels"] and "Backend" in other["ocrLabels"]


def test_studio_nobg_multibackend_envelope_and_x_backend_passthrough(monkeypatch):
    """nobg backend + options survive Admin Execute / Token Simulation and X-Backend reaches Studio."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import re

    cases = [
        {"backend": "bgone", "bg_color": "ffffff", "fg_threshold": "0.05",
         "strict": "true", "trim": "true"},
        {"backend": "nobg", "device": "xpu"},
    ]
    for fd in cases:
        admin, fields, files = _node_build_fetch("/k-ais/nobg", "emblem.png", "image/png", fd)
        assert json.loads(fields["form_data"]) == {"backend": fd["backend"]}
        assert "backend" not in fields
        assert all(fields[k] == v for k, v in fd.items() if k != "backend")
        sim, sim_fields, _ = _node_build_fetch("/k-ais/nobg", "emblem.png", "image/png", fd, mode="sim")
        assert sim_fields == fd and "form_data" not in sim_fields

    class EchoNobg(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("latin-1")
            m = re.search(r'name="backend"\r\n\r\n([a-z0-9_-]+)', body)
            out = json.dumps({"path": self.path, "raw": body}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Backend", m.group(1) if m else "unknown")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), EchoNobg)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    echo = f"http://127.0.0.1:{srv.server_port}"
    try:
        app = _isolated_app(
            Path(tempfile.mkdtemp()), monkeypatch, echo,
            db_name="studio-nobg-multi.db",
            K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
        )
        with TestClient(app, base_url="https://testserver") as c:
            h = login(c)
            for fd in cases:
                _, fields, files = _node_build_fetch("/k-ais/nobg", "emblem.png", "image/png", fd)
                upload = [(files[0][0], (files[0][1]["filename"], b"FAKE-PNG", files[0][1]["type"]))]
                r = c.post(STUDIO_EXECUTE, data=fields, files=upload, headers=h)
                assert r.status_code == 200, r.text
                assert r.headers["x-backend"] == fd["backend"]
                raw = r.json()["raw"]
                assert f'name="backend"' in raw and fd["backend"] in raw
                assert 'name="form_data"' not in raw
                for key, val in fd.items():
                    if key != "backend":
                        assert f'name="{key}"' in raw and val in raw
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


# ------------------------------------------------------- Studio v4 /studio/schema

# Agnostic live-guidance shape mirrored from upstream /capabilities contracts.
_GUIDANCE_STUB = {
    "summary": "Live backend summary.",
    "when_to_use": "Live when-to-use guidance.",
    "limitations": "Live limitations.",
    "speed_hint": "~1ms",
    "tips": ["Live tip one.", "Live tip two."],
}


def _with_guidance(sections):
    return {name: {**cfg, "guidance": dict(_GUIDANCE_STUB, summary=f"Live {name} summary.")}
            for name, cfg in sections.items()}


@contextmanager
def _studio_schema_app(tmp_path, monkeypatch):
    """Six distinct mock upstreams exposing their real live introspection contracts."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        MODELS = ["ov-chat-1"]
        OLLAYA_MODELS = [{"name": "largha:latest", "description": "Typed decisions model"}]
        CAPABILITIES = {"schema": {"stt": {"engines": ["hex"]}}, "options": {"search": {"categories": ["general"]}}}

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, payload, content_type="application/json"):
            body = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def do_GET(self):
            if self.path == "/v1/models":
                if self.server.backend == "ollaya":
                    return self._send(200, {"models": self.OLLAYA_MODELS})
                if self.server.backend == "colibri":
                    return self._send(200, {
                        "object": "list",
                        "data": [{"id": "bonsai-4b", "context_length": 65536}],
                        "models": [{"name": "bonsai-4b", "description": "Colibri decision model"}],
                    })
                return self._send(200, {"object": "list", "data": [{"id": m} for m in self.MODELS]})
            if self.path == "/v1/model/info":
                if self.server.backend != "openvino":
                    return self._send(404, {"detail": "Not Found"})
                return self._send(200, {"object": "list", "data": [{
                    "model_name": m,
                    "model_info": {"max_input_tokens": 32768, "max_output_tokens": 8192,
                                   "modalities": {"input": ["text", "image"]}, "device": "GPU"},
                } for m in self.MODELS]})
            if self.path == "/capabilities":
                if self.server.backend == "web":
                    return self._send(200, {
                        "version": "2.4.0",
                        "options": _with_guidance({
                            "search": {"categories": ["general", "news"], "active_engines_count": 85,
                                       "languages": ["auto", "en"], "time_ranges": ["", "day"]},
                            "audio": {"modes": [{"value": "recording"}, {"value": "hum"}],
                                      "defaults": {"offset": 0, "duration": 12}},
                            "fetch": {"fields": {}},
                            "map": {"actions": {"search": {"fields": ["query", "limit"]},
                                                "query": {"fields": ["query"]},
                                                "route": {"fields": ["vertices", "profile"]}}},
                            "archive": {"fields": {}},
                            "crawl": {"fields": {}},
                            "similar": {"fields": {}},
                        }) | {"map": {
                            **_with_guidance({"map": {"actions": {
                                "search": {"fields": ["query", "limit"]},
                                "query": {"fields": ["query"]},
                                "route": {"fields": ["vertices", "profile"]},
                            }}})["map"],
                            "guidance": dict(_GUIDANCE_STUB, summary="Live map summary.",
                                             actions={"search": dict(_GUIDANCE_STUB, summary="Live map search summary."),
                                                      "query": dict(_GUIDANCE_STUB, summary="Live map query summary."),
                                                      "route": dict(_GUIDANCE_STUB, summary="Live map route summary.")}),
                        }},
                        "schema": {"search": {"fields": {"limit": {"default": 10}}}},
                    })
                return self._send(200, {
                    "schema": _with_guidance({
                        "stt": {"engines": ["hex"], "models": [{"id": "orukeet", "label": "Orukeet"}],
                                "default_model": "orukeet", "languages": ["auto", "en", "fr"]},
                        "tts": {"voices": [{"id": "en-US-AriaNeural", "label": "Aria", "locale": "en-US"}],
                                "popular_voices": ["en-US-AriaNeural"], "locales": ["en-US"],
                                "default_voice": "en-US-AriaNeural", "rate": {"default": "+0%", "format": "[+-]N%"},
                                "pitch": {"default": "+0Hz", "format": "[+-]NHz"}},
                        "ocr": {"languages": ["eng", "fra"], "combos": ["eng+fra"], "default_lang": "eng+fra"},
                        "image": {"models": ["checkpoint.safetensors"], "default_model": "checkpoint.safetensors",
                                  "sizes": [{"width": 512, "height": 512, "label": "512x512"}], "steps": {"min": 1, "max": 100, "default": 20}},
                        "detect": {"backends": [{"id": "auto", "label": "Auto", "description": "First available"},
                                                {"id": "uncanny", "label": "Uncanny", "description": "Local detector"}],
                                   "default_backend": "auto"},
                        "pdf": {"extract_modes": ["fast", "ocr", "rich"], "pages_pattern": "^[0-9]+(-[0-9]+)?$",
                                "mode_metadata": {"fast": dict(_GUIDANCE_STUB, summary="Live fast PDF summary."),
                                                  "ocr": dict(_GUIDANCE_STUB, summary="Live ocr PDF summary."),
                                                  "rich": dict(_GUIDANCE_STUB, summary="Live rich PDF summary.")}},
                        "video": {"asr_models": ["whisper_turbo"], "default_asr_model": "whisper_turbo",
                                  "sampling_modes": ["scene", "fixed"], "ocr_keyframes": True,
                                  "sampling_mode_metadata": {"scene": dict(_GUIDANCE_STUB, summary="Live scene summary."),
                                                             "fixed": dict(_GUIDANCE_STUB, summary="Live fixed summary.")}},
                        "nobg": {"devices": ["auto", "cpu", "cuda"], "default_device": "auto",
                                 "default_backend": "bgone",
                                 "backends": [{"id": "bgone", "label": "bgone", "available": True,
                                               **dict(_GUIDANCE_STUB, summary="Live bgone summary.")}]},
                    }) | {"detect": {
                        **_with_guidance({"detect": {}})["detect"],
                        "backends": [{"id": "auto", "label": "Auto", "description": "First available",
                                      **dict(_GUIDANCE_STUB, summary="Live auto detector summary.")},
                                     {"id": "uncanny", "label": "Uncanny", "description": "Local detector",
                                      **dict(_GUIDANCE_STUB, summary="Live uncanny detector summary.")}],
                    }},
                    "options": {"stt": {"engines": ["hex"]}},
                    "capabilities": {"pdf_fast": True},
                    "tools": {"stt": {"hex": {"available": True}}, "ocr": {"tesseract": {"available": True}}},
                })
            return self._send(200, {"path": self.path})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                payload = {}
            if self.path == "/mcp" and self.server.backend == "qmd":
                method = payload.get("method")
                if method == "initialize":
                    return self._send(200, (
                        'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":'
                        '{"serverInfo":{"name":"qmd","version":"2.9.0"},"instructions":"local search"}}\n\n'
                    ).encode(), "text/event-stream")
                if method == "tools/list":
                    return self._send(200, (
                        'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"tools":'
                        '[{"name":"query","description":"Search docs","inputSchema":{"type":"object","properties":{"query":{"type":"string"}},"required":["query"]}},'
                        '{"name":"get","description":"Read doc","inputSchema":{"type":"object","properties":{"file":{"type":"string"}},"required":["file"]}}]}}\n\n'
                    ).encode(), "text/event-stream")
                return self._send(200, b'{"jsonrpc":"2.0","id":0,"result":{}}')
            return self._send(200, {"path": self.path, "method": payload.get("method")})

    servers = []
    try:
        env = {}
        for backend in ("openvino", "colibri", "ollaya", "k-ais", "web", "qmd"):
            sub = type(f"Handler_{backend.replace('-', '_')}", (Handler,), {})
            srv = ThreadingHTTPServer(("127.0.0.1", 0), sub)
            srv.backend = backend
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append((backend, srv))
            key = backend.upper().replace("-", "_")
            env[f"{key}_ENABLED"] = "true"
            env[f"{key}_UPSTREAM_URL"] = f"http://127.0.0.1:{srv.server_port}"
        app = _isolated_app(tmp_path, monkeypatch, f"http://127.0.0.1:{servers[0][1].server_port}",
                            db_name="studio_schema.db", **env)
        with TestClient(app, base_url="https://testserver") as client:
            yield SimpleNamespace(client=client, gw=app.state.gw, handler=Handler, servers=servers)
    finally:
        for _name, srv in servers:
            srv.shutdown()
            srv.server_close()


def test_studio_schema_live_introspection_admin_cache_refresh(tmp_path, monkeypatch):
    with _studio_schema_app(tmp_path, monkeypatch) as fixture:
        client = fixture.client
        assert client.get("/studio/schema").status_code == 401
        assert client.get("/studio/schema", headers={"Authorization": "Bearer invalid"}).status_code == 401
        headers = login(client)

        data = client.get("/studio/schema", headers=headers)
        assert data.status_code == 200, data.text
        payload = data.json()
        assert payload["version"] == 4
        assert payload["auth_mode"] == "admin"
        assert payload["cached"] is False and payload["refreshed"] is False
        assert payload["ttl_sec"] == 30
        backends = payload["backends"]
        assert set(backends) == {"openvino", "colibri", "ollaya", "k-ais", "web", "qmd"}

        # openvino: /v1/models + /v1/model/info (context_length, modalities)
        ov = backends["openvino"]
        assert ov["status"] == "up" and ov["models"][0]["id"] == "ov-chat-1"
        assert ov["models"][0]["context_length"] == 32768
        assert ov["models"][0]["max_output_tokens"] == 8192
        assert ov["models"][0]["modalities"] == ["text", "image"]

        # colibri / ollaya live models
        assert backends["colibri"]["models"][0]["description"] == "Colibri decision model"
        assert backends["ollaya"]["default_model"] == "largha:latest"
        assert "largha:latest" in [m["id"] for m in backends["ollaya"]["models"]]

        # k-ais full capability schema, web live options, qmd MCP tools
        k_ais = backends["k-ais"]
        assert set(k_ais["schema"]) >= {"stt", "tts", "ocr", "image", "detect", "pdf", "video", "nobg"}
        assert k_ais["schema"]["stt"]["models"][0]["id"] == "orukeet"
        assert len(k_ais["schema"]["stt"]["languages"]) == 3
        assert k_ais["schema"]["detect"]["backends"][1]["id"] == "uncanny"
        assert len(backends["web"]["options"]["search"]["categories"]) == 2
        assert backends["web"]["options"]["search"]["active_engines_count"] == 85
        assert set(backends["web"]["options"]["map"]["actions"]) == {"search", "query", "route"}
        assert [t["name"] for t in backends["qmd"]["tools"]] == ["query", "get"]
        assert backends["qmd"]["serverInfo"]["name"] == "qmd"
        assert "api_key" not in json.dumps(payload)

        # Native introspectors expose concise, host-agnostic live guidance.
        for name in ("openvino", "colibri", "ollaya", "qmd"):
            g = backends[name]["guidance"]
            assert set(g) >= {"summary", "when_to_use", "limitations", "speed_hint", "tips"}
            assert all(isinstance(g[k], str) and g[k] for k in
                       ("summary", "when_to_use", "limitations", "speed_hint"))
            assert isinstance(g["tips"], list) and len(g["tips"]) >= 3
        assert "<think>" in backends["openvino"]["guidance"]["limitations"]
        assert "single-flight" in backends["openvino"]["guidance"]["tips"][3]
        assert "64K" in backends["colibri"]["guidance"]["summary"]
        assert "~100ms" in backends["ollaya"]["guidance"]["speed_hint"]
        assert "0.8" in backends["ollaya"]["guidance"]["tips"][0]
        assert set(backends["qmd"]["guidance"]["mode_guidance"]) == {"hybrid", "lex", "vec", "hyde"}
        assert "~100ms" in backends["qmd"]["guidance"]["mode_guidance"]["lex"]["speed_hint"]
        for mode in ("hybrid", "lex", "vec", "hyde"):
            mg = backends["qmd"]["guidance"]["mode_guidance"][mode]
            assert {"summary", "when_to_use", "limitations", "speed_hint", "tips"} <= set(mg)

        # k-ais (all 8 sections) and web (all 7 sections + map.guidance.actions)
        # pass straight through /studio/schema intact.
        assert len(k_ais["schema"]) == 8
        for section in k_ais["schema"]:
            assert k_ais["schema"][section]["guidance"]["summary"] == f"Live {section} summary."
        web_opts = backends["web"]["options"]
        assert len(web_opts) == 7
        for section in web_opts:
            assert web_opts[section]["guidance"]["summary"] == f"Live {section} summary."
        assert set(web_opts["map"]["guidance"]["actions"]) == {"search", "query", "route"}
        for action, ag in web_opts["map"]["guidance"]["actions"].items():
            assert ag["summary"] == f"Live map {action} summary."
        assert "Live map summary." in web_opts["map"]["guidance"]["summary"]

        # 30s TTL cache, bypassed by ?refresh=true
        cached = client.get("/studio/schema", headers=headers).json()
        assert cached["cached"] is True
        try:
            fixture.handler.MODELS = ["ov-chat-2"]
            still = client.get("/studio/schema", headers=headers).json()
            assert still["backends"]["openvino"]["models"][0]["id"] == "ov-chat-1"
            refreshed = client.get("/studio/schema?refresh=true", headers=headers).json()
            assert refreshed["cached"] is False and refreshed["refreshed"] is True
            assert refreshed["backends"]["openvino"]["models"][0]["id"] == "ov-chat-2"
        finally:
            fixture.handler.MODELS = ["ov-chat-1"]


def test_studio_schema_bearer_scope_and_model_filtering(tmp_path, monkeypatch):
    with _studio_schema_app(tmp_path, monkeypatch) as fixture:
        client = fixture.client
        admin_headers = login(client)
        user = create_user(client, admin_headers, "schema-user")

        full_scope = create_token(client, admin_headers, user["id"], scopes=["*"])
        ok = client.get("/studio/schema", headers=auth_header(full_scope["token"]))
        assert ok.status_code == 200
        assert ok.json()["auth_mode"] == "bearer"
        assert ok.json()["token_prefix"] == full_scope["prefix"]
        assert set(ok.json()["backends"]) == {"openvino", "colibri", "ollaya", "k-ais", "web", "qmd"}

        scoped = create_token(client, admin_headers, user["id"], scopes=["ollaya", "openvino"],
                              allowed_models=["largha:latest"])
        limited = client.get("/studio/schema", headers=auth_header(scoped["token"]))
        assert limited.status_code == 200
        backends = limited.json()["backends"]
        assert set(backends) == {"ollaya", "openvino"}
        assert [m["id"] for m in backends["ollaya"]["models"]] == ["largha:latest"]
        assert backends["openvino"]["models"] == []

        blocked = create_token(client, admin_headers, user["id"], scopes=["*"])
        assert client.post(f"/api/admin/tokens/{blocked['id']}/status",
                           json={"status": "blocked"}, headers=admin_headers).status_code == 200
        assert client.get("/studio/schema", headers=auth_header(blocked["token"])).status_code == 403


def test_studio_schema_graceful_per_backend_fallback(tmp_path, monkeypatch):
    with _studio_schema_app(tmp_path, monkeypatch) as fixture:
        client = fixture.client
        headers = login(client)
        # A dead upstream for only one backend must not break parallel introspection.
        dead = dead_upstream
        cfg = fixture.gw.backends["qmd"]
        cfg["upstreams"] = [dead]
        resp = client.get("/studio/schema?refresh=true", headers=headers)
        assert resp.status_code == 200, resp.text
        backends = resp.json()["backends"]
        assert backends["qmd"]["status"] == "down"
        assert backends["qmd"]["error"]
        assert backends["openvino"]["status"] == "up"
        assert backends["web"]["options"]["map"]["actions"]


def test_studio_v4_js_sanity():
    """Guard dynamic live discovery, Simple+Advanced UX and zero hardcoded options."""
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    css = (ROOT / "www" / "studio.css").read_text(encoding="utf-8")
    schema_py = (ROOT / "app" / "studio.py").read_text(encoding="utf-8")
    main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")

    # Backend: parallel introspection, 30s TTL, auth/scope filtering.
    assert "STUDIO_SCHEMA_TTL_SEC = 30.0" in schema_py
    assert "asyncio.gather" in schema_py and "STUDIO_INTROSPECT_TIMEOUT_SEC" in schema_py
    assert "introspect_qmd" in schema_py and "filter_studio_schema_for_token" in schema_py
    assert '@app.get("/studio/schema"' in main_py
    assert "filter_studio_schema_for_token(full, tok, gw)" in main_py

    # Frontend: fetch /studio/schema on load + Refresh Catalog button (?refresh=true).
    assert "this.loadSchema();" in js
    assert "'↻ Refresh Catalog'" in js and "this.loadSchema(true)" in js
    assert "`/studio/schema${refresh ? '?refresh=true' : ''}`" in js
    assert "this.onSchemaRefresh" in js and "app.onSchemaRefresh" in js
    assert "app.schemaFor(" in js and "app.optionsFor(" in js and "app.modelsFor(" in js

    # Simple by default + collapsible Advanced Parameters accordion on every capability.
    assert js.count("advanced('Advanced Parameters'") >= 9
    assert ".st-advanced" in css and ".st-chip" in css

    # Zero hardcoded model/voice/language/category/detector option lists.
    assert "const VOICES" not in js
    for forbidden in ("largha:latest", "eng+fra", "whisper_turbo", "en-US-EmmaMultilingualNeural",
                      "lynote-ai", "houtini-ai", "orukeet", "bonsai-4b", "en-US-AriaNeural"):
        assert forbidden not in js, f"hardcoded option leaked into studio.js: {forbidden}"

    # Real-time Human -> Dev Inspector sync preserved.
    assert "instance.node.addEventListener('input', syncInspector)" in js
    assert "instance.node.addEventListener('change', syncInspector)" in js


# ------------------------- Studio Execute file-gate / abort regression (Node)

# Executes the REAL builders and run() method extracted from www/studio.js against
# a minimal DOM shim, so the TTS / Image Generate abort bug cannot silently return.
_NODE_EXECUTE_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');

class FakeNode {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = 1;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = {};
    this.listeners = {};
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.placeholder = '';
    this.checked = false;
    this.files = null;
    this.disabled = false;
    this.style = { setProperty(k, v) { this[k] = v; } };
    const classes = new Set();
    this.classList = {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    };
  }
  get firstChild() { return this.childNodes[0] || null; }
  get selectedOptions() { return [{ title: '' }]; }
  setAttribute(k, v) {
    const s = String(v);
    this.attributes[k] = s;
    if (['value', 'placeholder', 'min', 'max', 'title', 'type', 'accept', 'src', 'rows'].includes(k)) this[k] = s;
  }
  getAttribute(k) { return this.attributes[k] ?? null; }
  append(...items) {
    for (const it of items.flat(Infinity)) {
      if (it === null || it === undefined || it === false) continue;
      const n = (it && typeof it === 'object' && it.nodeType)
        ? it : { nodeType: 3, textContent: String(it), parentNode: this };
      n.parentNode = this;
      this.childNodes.push(n);
    }
  }
  removeChild(n) {
    const i = this.childNodes.indexOf(n);
    if (i >= 0) this.childNodes.splice(i, 1);
    n.parentNode = null;
    return n;
  }
  replaceChild(n, old) {
    const i = this.childNodes.indexOf(old);
    if (i < 0) return this.append(n);
    this.childNodes[i] = n;
    n.parentNode = this;
    old.parentNode = null;
    return old;
  }
  replaceWith(n) { if (this.parentNode) this.parentNode.replaceChild(n, this); }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  dispatch(t, ev = {}) {
    for (const f of (this.listeners[t] || [])) f({ preventDefault() {}, target: this, ...ev });
  }
  getContext() {
    return {
      clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
      getByteTimeDomainData(a) { a.fill(128); },
    };
  }
  click() { this.dispatch('click'); }
}
class FakeInput extends FakeNode {}
class FakeSelect extends FakeNode {}
class FakeTextArea extends FakeNode {}

const document = {
  createElement(tag) {
    const t = String(tag).toLowerCase();
    if (t === 'input') return new FakeInput(t);
    if (t === 'select') return new FakeSelect(t);
    if (t === 'textarea') return new FakeTextArea(t);
    return new FakeNode(t);
  },
  createTextNode(text) { return { nodeType: 3, textContent: String(text) }; },
  getElementById() { return null; },
  addEventListener() {},
};
const window = { innerWidth: 1400, addEventListener() {} };
const location = { origin: 'https://studio.test' };
const navigator = {};
const sessionStorage = { getItem: () => '', setItem() {}, removeItem() {} };
const URLStub = { createObjectURL: () => 'blob:test', revokeObjectURL() {} };

const clean = src.replace(/\nconst standaloneRoot = document\.getElementById\('studio-root'\);[\s\S]*$/, '\n')
                .replace(/^export /gm, '');
const mod = new Function(
  'document', 'window', 'location', 'navigator', 'sessionStorage', 'URL',
  'Node', 'HTMLInputElement', 'HTMLSelectElement', 'HTMLTextAreaElement',
  'MediaRecorder', 'requestAnimationFrame', 'cancelAnimationFrame',
  clean + '\nreturn { BUILDERS, CAP_META };',
)(document, window, location, navigator, sessionStorage, URLStub,
  FakeNode, FakeInput, FakeSelect, FakeTextArea, undefined,
  () => 1, () => {});

function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  for (const child of node.childNodes || []) walk(child, fn);
}
function hasClass(node, name) {
  return typeof node.className === 'string' && node.className.split(/\s+/).includes(name);
}

const schema = {
  backends: {
    openvino: { enabled: true, status: 'up', models: [{ id: 'ov-chat-1' }] },
    colibri: { enabled: true, status: 'up', models: [{ id: 'bonsai-4b' }] },
    ollaya: { enabled: true, status: 'up', default_model: 'largha:latest', models: [{ id: 'largha:latest' }] },
    'k-ais': {
      enabled: true, status: 'up',
      tools: {
        tts: { edge: { available: true } }, stt: { hex: { available: true } },
        ocr: { tesseract: { available: true } }, nobg: {}, detect: {}, image: {},
      },
      schema: {
        tts: { voices: [{ id: 'en-US-AriaNeural', label: 'Aria', locale: 'en-US' }],
               popular_voices: ['en-US-AriaNeural'], locales: ['en-US'],
               default_voice: 'en-US-AriaNeural', rate: { default: '+0%', format: '[+-]N%' },
               pitch: { default: '+0Hz', format: '[+-]NHz' } },
        stt: { engines: ['hex'], models: [{ id: 'orukeet', label: 'Orukeet' }],
               default_model: 'orukeet', languages: ['auto', 'en'] },
        image: { models: ['m.safetensors'], default_model: 'm.safetensors',
                 sizes: [{ width: 512, height: 512 }], steps: { min: 1, max: 100, default: 20 } },
        nobg: { devices: ['auto', 'cpu'], default_device: 'auto' },
        ocr: { languages: ['eng', 'fra'], combos: ['eng+fra'], default_lang: 'eng+fra' },
        detect: { backends: [{ id: 'auto' }, { id: 'uncanny' }], default_backend: 'auto' },
        pdf: { extract_modes: ['fast', 'ocr', 'rich'] },
        video: { asr_models: ['whisper_turbo'], default_asr_model: 'whisper_turbo',
                 sampling_modes: ['scene', 'fixed'], ocr_keyframes: true },
      },
      options: {},
    },
    web: {
      enabled: true, status: 'up',
      schema: { search: { fields: { limit: { default: 10 }, pages: { default: 1 } } } },
      options: {
        search: { categories: ['general'], languages: ['en'], time_ranges: ['', 'day'], top_engines: ['ddg'] },
        audio: { modes: [{ value: 'recording' }, { value: 'hum' }], defaults: { offset: 0, duration: 12 } },
        map: { actions: { search: { fields: ['query', 'limit'] }, query: { fields: ['query'] },
                          route: { fields: ['vertices', 'profile', 'params'] } }, attribution: 'OSM' },
      },
    },
    qmd: { enabled: true, status: 'up',
      tools: [{ name: 'query', description: 'Search docs', inputSchema: { properties: { query: { type: 'string' } } } }] },
  },
};
const app = {
  state: { capability: 'chat', simulation: false },
  cleanups: [], onSchemaRefresh: null,
  backend: (n) => schema.backends[n] || {},
  schemaFor: (n, s) => ({ ...(schema.backends[n]?.schema?.[s] || {}), ...(schema.backends[n]?.options?.[s] || {}) }),
  optionsFor: (n, s) => app.schemaFor(n, s),
  modelsFor: (n) => n === 'v1'
    ? [...schema.backends.openvino.models, ...schema.backends.colibri.models]
    : (schema.backends[n]?.models || []),
  modelMeta: () => ({}),
  refreshInspector() {},
  rawFetch: async () => ({ text: '{}', json: {}, headers: {} }),
  liveUpdaters: [], uploadBadgeUpdaters: [],
  metaParam: () => ({}), uploadLimit: () => null,
};

// 1) All 9 builders: requiresFile / ensureFile across every subtab, with and without a file.
const builders = {};
const file = new File([new Uint8Array([1, 2, 3])], 'sample.bin', { type: 'application/octet-stream' });
for (const [id, build] of Object.entries(mod.BUILDERS)) {
  const inst = build(app);
  const subButtons = [];
  walk(inst.node, (n) => { if (hasClass(n, 'st-subtab')) subButtons.push(n); });
  const states = [];
  const collect = (label) => {
    const req = typeof inst.requiresFile === 'function' ? inst.requiresFile() : null;
    const ens = typeof inst.ensureFile === 'function' ? inst.ensureFile() : null;
    states.push({ label, requiresFile: req, ensureFile: ens === true ? 'TRUE_SENTINEL' : (ens ? 'FILE' : 'NULL') });
  };
  const attachFile = () => {
    // Recorder widgets only mount their upload dropzone in "Upload" mode.
    walk(inst.node, (n) => {
      if (typeof n.textContent === 'string' && n.textContent.includes('Upload / Drop / Paste')) n.dispatch('click');
    });
    walk(inst.node, (n) => {
      if (n.tagName === 'INPUT' && n.attributes.type === 'file') n.dispatch('change', { target: { files: [file] } });
      if (hasClass(n, 'st-dropzone')) n.dispatch('drop', { dataTransfer: { files: [file] } });
    });
  };
  collect('initial');
  if (!subButtons.length) { attachFile(); collect('initial +file'); }
  for (const b of subButtons) {
    b.dispatch('click');
    collect(b.textContent);
    attachFile();
    collect(b.textContent + ' +file');
  }
  builders[id] = { previewPath: inst.preview().path, states };
}

// 2) Real run() gating with previewOverride (Raw Editor) and legacy instances.
const runStart = src.indexOf('  async run(previewOverride = null) {');
const runHeader = '  async run(previewOverride = null) {';
const runEnd = src.indexOf('\n  // --------------------------------------------------------------- snippets', runStart);
const runBody = src.slice(runStart + runHeader.length, runEnd).replace(/\n  \}\s*$/, '');
const fakeEl = () => ({ append() {}, replaceChildren() {} });
const calls = [], toasts = [];
const runFn = new Function('el', 'clear', 'formatJSON', 'toast',
  'return async function(ctx, previewOverride) {' + runBody.replace(/\bthis\./g, 'ctx.') + '\n};')(
  fakeEl, (n) => n, JSON.stringify, (m) => toasts.push(m),
);
const ctx = {
  instances: {}, state: { capability: 'x' },
  currentPreview: () => ({ method: 'POST', path: '/x', body: {} }),
  rawFetch: async (p) => {
    calls.push(p);
    return { status: 200, ok: true, text: 'ok', headers: {}, meta: { status: 200, ok: true, latencyMs: 1 } };
  },
  renderResponseInspector() {}, refreshInspector() {},
  revokeKeyframeUrls() {}, updateStopUI() {}, renderCancelled() {},
  abort: null, cancelled: false, runBtn: null, resultHost: null,
};
const invoke = async (inst, override = null) => {
  calls.length = 0; toasts.length = 0;
  ctx.instances.x = inst;
  await runFn(ctx, override);
  return { calls: calls.length, toasts: [...toasts] };
};
(async () => {
  const runner = {
    tts: await invoke({ requiresFile: () => false, ensureFile: () => true }),
    generate: await invoke({ requiresFile: () => false, ensureFile: () => true }),
    sttNoFile: await invoke({ requiresFile: () => true, ensureFile: () => null, fileError: 'Attach audio' }),
    sttWithFile: await invoke({ requiresFile: () => true, ensureFile: () => file }),
    rawEditorOnFileCap: await invoke(
      { requiresFile: () => true, ensureFile: () => null, fileError: 'Attach audio' },
      { method: 'POST', path: '/k-ais/stt', body: {} },
    ),
    legacyTrueSentinel: await invoke({ ensureFile: () => true }),
    legacyNoRequiresFile: await invoke({ ensureFile: () => null, fileError: 'Attach file' }),
  };
  console.log(JSON.stringify({ builders, runner }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_studio_execute_file_gates_and_ensure_file_regression():
    """TTS / Image Generate must never abort; all 9 capabilities gate files correctly."""
    out = subprocess.run(
        ["node", "-e", _NODE_EXECUTE_HARNESS, "--", str(ROOT / "www" / "studio.js")],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(out.stdout)
    builders, runner = data["builders"], data["runner"]

    assert set(builders) == {
        "chat", "systemone", "audio-id", "voice", "vision",
        "documents", "detectors", "research", "qmd",
    }
    # No builder may return a falsy sentinel for a subtab that has no file input.
    for cap, info in builders.items():
        assert cap in info["previewPath"] or info["previewPath"].startswith("/"), info
        for state in info["states"]:
            assert isinstance(state["requiresFile"], bool), (cap, state)
            if not state["requiresFile"]:
                assert state["ensureFile"] == "TRUE_SENTINEL", (cap, state)
            elif not state["label"].endswith("+file"):
                assert state["ensureFile"] == "NULL", (cap, state)
            elif state["ensureFile"] != "TRUE_SENTINEL":
                assert state["ensureFile"] == "FILE", (cap, state)

    # Explicit expectations for every capability and subtab.
    no_file_caps = {"chat", "systemone", "detectors", "research", "qmd"}
    for cap in no_file_caps:
        assert all(s["requiresFile"] is False and s["ensureFile"] == "TRUE_SENTINEL"
                   for s in builders[cap]["states"]), cap
    assert all(s["requiresFile"] is True for s in builders["audio-id"]["states"])
    assert all(s["requiresFile"] is True for s in builders["documents"]["states"])
    voice = {s["label"]: s for s in builders["voice"]["states"]}
    assert voice["TTS · Text → Speech"]["requiresFile"] is False
    assert voice["TTS · Text → Speech"]["ensureFile"] == "TRUE_SENTINEL"
    assert voice["STT · Speech → Text"]["requiresFile"] is True
    assert voice["STT · Speech → Text"]["ensureFile"] == "NULL"
    assert voice["STT · Speech → Text +file"]["ensureFile"] == "FILE"
    vision = {s["label"]: s for s in builders["vision"]["states"]}
    assert vision["Generate"]["requiresFile"] is False
    assert vision["Generate"]["ensureFile"] == "TRUE_SENTINEL"
    for label in ("Remove Background", "OCR"):
        assert vision[label]["requiresFile"] is True
        assert vision[label]["ensureFile"] == "NULL"
        assert vision[label + " +file"]["ensureFile"] == "FILE"

    # Runner executes non-file subtabs, blocks missing files and never blocks Raw Editor.
    assert runner["tts"] == {"calls": 1, "toasts": []}
    assert runner["generate"] == {"calls": 1, "toasts": []}
    assert runner["sttNoFile"] == {"calls": 0, "toasts": ["Attach audio"]}
    assert runner["sttWithFile"] == {"calls": 1, "toasts": []}
    assert runner["rawEditorOnFileCap"] == {"calls": 1, "toasts": []}
    assert runner["legacyTrueSentinel"] == {"calls": 1, "toasts": []}
    assert runner["legacyNoRequiresFile"] == {"calls": 1, "toasts": []}
    # Auto-first hardware acceleration: never force CPU by default.
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    assert "nsDevices.includes('cpu')" not in js
    assert "nsDevices.includes('auto') ? 'auto'" in js


# ---------------- Self-documenting guidance across ALL 9 capabilities (Node)

# Runs the REAL shipped builders + guidanceAccordion() from www/studio.js against
# a live-shaped /studio/schema fixture. No hardcoded guidance prose in studio.js.
_NODE_GUIDANCE_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');

class FakeNode {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = 1;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = {};
    this.listeners = {};
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.placeholder = '';
    this.checked = false;
    this.files = null;
    this.style = { setProperty(k, v) { this[k] = v; } };
    const classes = new Set();
    this.classList = {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    };
  }
  get firstChild() { return this.childNodes[0] || null; }
  get selectedOptions() { return [{ title: '' }]; }
  setAttribute(k, v) {
    const s = String(v);
    this.attributes[k] = s;
    if (['value', 'placeholder', 'min', 'max', 'title', 'type', 'accept', 'src', 'rows'].includes(k)) this[k] = s;
  }
  getAttribute(k) { return this.attributes[k] ?? null; }
  append(...items) {
    for (const it of items.flat(Infinity)) {
      if (it === null || it === undefined || it === false) continue;
      const n = (it && typeof it === 'object' && it.nodeType)
        ? it : { nodeType: 3, textContent: String(it), parentNode: this };
      n.parentNode = this;
      this.childNodes.push(n);
    }
  }
  removeChild(n) {
    const i = this.childNodes.indexOf(n);
    if (i >= 0) this.childNodes.splice(i, 1);
    n.parentNode = null;
    return n;
  }
  replaceChild(n, old) {
    const i = this.childNodes.indexOf(old);
    if (i < 0) return this.append(n);
    this.childNodes[i] = n; n.parentNode = this; old.parentNode = null;
    return old;
  }
  replaceWith(n) { if (this.parentNode) this.parentNode.replaceChild(n, this); }
  remove() { if (this.parentNode) this.parentNode.removeChild(n); }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  dispatch(t, ev = {}) {
    for (const f of (this.listeners[t] || [])) f({ preventDefault() {}, target: this, ...ev });
  }
  getContext() {
    return { clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
             getByteTimeDomainData(a) { a.fill(128); } };
  }
  click() { this.dispatch('click'); }
}
class FakeInput extends FakeNode {}
class FakeSelect extends FakeNode {}
class FakeTextArea extends FakeNode {}

const document = {
  createElement(tag) {
    const t = String(tag).toLowerCase();
    if (t === 'input') return new FakeInput(t);
    if (t === 'select') return new FakeSelect(t);
    if (t === 'textarea') return new FakeTextArea(t);
    return new FakeNode(t);
  },
  createTextNode(text) { return { nodeType: 3, textContent: String(text) }; },
  getElementById() { return null; },
  addEventListener() {},
};
const window = { innerWidth: 1400, addEventListener() {} };
const location = { origin: 'https://studio.test' };
const navigator = {};
const sessionStorage = { getItem: () => '', setItem() {}, removeItem() {} };
const URLStub = { createObjectURL: () => 'blob:test', revokeObjectURL() {} };

const clean = src.replace(/\nconst standaloneRoot = document\.getElementById\('studio-root'\);[\s\S]*$/, '\n')
                .replace(/^export /gm, '');
const mod = new Function(
  'document', 'window', 'location', 'navigator', 'sessionStorage', 'URL',
  'Node', 'HTMLInputElement', 'HTMLSelectElement', 'HTMLTextAreaElement',
  'MediaRecorder', 'requestAnimationFrame', 'cancelAnimationFrame',
  clean + '\nreturn { BUILDERS, CAP_META, guidanceAccordion };',
)(document, window, location, navigator, sessionStorage, URLStub,
  FakeNode, FakeInput, FakeSelect, FakeTextArea, undefined, () => 1, () => {});

function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  for (const child of node.childNodes || []) walk(child, fn);
}
function hasClass(node, name) {
  return typeof node.className === 'string' && node.className.split(/\s+/).includes(name);
}
function textOf(node) {
  if (!node) return '';
  return node.textContent || (node.childNodes || []).map(textOf).join('');
}
function guides(node) {
  const out = [];
  walk(node, (n) => {
    if (hasClass(n, 'st-guide')) {
      const summary = (n.childNodes || []).find((c) => hasClass(c, 'st-guide-summary'));
      const body = (n.childNodes || []).find((c) => hasClass(c, 'st-guide-body'));
      const rows = [];
      walk(body, (r) => { if (hasClass(r, 'st-guide-row')) rows.push(textOf(r)); });
      out.push({
        open: Object.prototype.hasOwnProperty.call(n.attributes, 'open'),
        summary: textOf(summary),
        body: textOf(body),
        rows,
        dataNobgGuide: Object.prototype.hasOwnProperty.call(n.attributes, 'data-nobg-guide'),
      });
    }
  });
  return out;
}
const g = (tag, extra = {}) => ({
  summary: `LIVE ${tag} summary`, when_to_use: `LIVE ${tag} when`,
  limitations: `LIVE ${tag} limits`, speed_hint: `LIVE ${tag} speed`,
  tips: [`LIVE ${tag} tip`], ...extra,
});

const sections = ['stt', 'tts', 'ocr', 'image', 'detect', 'pdf', 'video', 'nobg'];
const webSections = ['search', 'audio', 'fetch', 'map', 'archive', 'crawl', 'similar'];
const kSchema = Object.fromEntries(sections.map((s) => [s, {}]));
kSchema.pdf.extract_modes = ['fast', 'ocr', 'rich'];
kSchema.pdf.mode_metadata = { fast: g('pdf-fast'), ocr: g('pdf-ocr'), rich: g('pdf-rich') };
kSchema.video.sampling_modes = ['scene', 'fixed'];
kSchema.video.sampling_mode_metadata = { scene: g('video-scene'), fixed: g('video-fixed') };
kSchema.detect.default_backend = 'auto';
kSchema.detect.backends = [
  { id: 'auto', label: 'Auto', ...g('det-auto') },
  { id: 'uncanny', label: 'Uncanny', ...g('det-uncanny') },
];
kSchema.nobg.default_backend = 'auto';
kSchema.nobg.devices = ['auto', 'cpu'];
kSchema.nobg.backends = [
  { id: 'auto', label: 'Auto', available: true, ...g('nobg-auto') },
  { id: 'bgone', label: 'bgone', available: true, ...g('nobg-bgone') },
];
for (const s of sections) kSchema[s].guidance = g(s);
kSchema.nobg.guidance = g('nobg', { tips: ['LIVE nobg shared tip'] });

const webOptions = Object.fromEntries(webSections.map((s) => [s, { guidance: g(`web-${s}`) }]));
webOptions.audio.modes = [{ value: 'recording', description: 'LIVE recording mode' },
                          { value: 'hum', description: 'LIVE hum mode' }];
webOptions.audio.defaults = { offset: 0, duration: 12 };
webOptions.map.actions = {
  search: { fields: ['query', 'limit'] }, query: { fields: ['query'] },
  route: { fields: ['vertices', 'profile', 'params'] },
};
webOptions.map.guidance = g('web-map', {
  actions: { search: g('map-search'), query: g('map-query'), route: g('map-route') },
});

const schema = {
  backends: {
    openvino: { enabled: true, status: 'up', models: [{ id: 'ov-chat-1' }], guidance: g('openvino') },
    colibri: { enabled: true, status: 'up', models: [{ id: 'colibri-1' }], guidance: g('colibri') },
    ollaya: { enabled: true, status: 'up', default_model: 'ollaya-1',
              models: [{ id: 'ollaya-1' }], guidance: g('ollaya') },
    'k-ais': { enabled: true, status: 'up', schema: kSchema, options: {},
               tools: { tts: { edge: { available: true } }, ocr: { tesseract: { available: true } }, nobg: {} } },
    web: { enabled: true, status: 'up', schema: { search: { fields: { limit: { default: 10 } } } }, options: webOptions },
    qmd: { enabled: true, status: 'up', collections: [{ name: 'docs', documents: 5 }], guidance: g('qmd', {
      mode_guidance: { hybrid: g('qmd-hybrid'), lex: g('qmd-lex'), vec: g('qmd-vec'), hyde: g('qmd-hyde') },
    }) },
  },
};
const withGuidance = process.argv[2] !== 'noguidance';
if (!withGuidance) {
  for (const b of Object.values(schema.backends)) delete b.guidance;
  const strip = (o) => {
    if (!o || typeof o !== 'object') return;
    delete o.guidance; delete o.mode_guidance; delete o.mode_metadata;
    delete o.sampling_mode_metadata;
    if (o.id) {
      delete o.summary; delete o.when_to_use; delete o.limitations;
      delete o.speed_hint; delete o.tips;
    }
    for (const v of Object.values(o)) strip(v);
  };
  strip(schema.backends);
}
const app = {
  state: { capability: 'chat', simulation: false },
  cleanups: [], onSchemaRefresh: null,
  backend: (n) => schema.backends[n] || {},
  schemaFor: (n, s) => ({ ...(schema.backends[n]?.schema?.[s] || {}), ...(schema.backends[n]?.options?.[s] || {}) }),
  optionsFor: (n, s) => app.schemaFor(n, s),
  modelsFor: (n) => n === 'v1'
    ? [...schema.backends.openvino.models, ...schema.backends.colibri.models]
    : (schema.backends[n]?.models || []),
  modelMeta: () => ({}),
  refreshInspector() {},
  rawFetch: async () => ({ text: '{}', json: {}, headers: {} }),
  liveUpdaters: [], uploadBadgeUpdaters: [],
  metaParam: () => ({}), uploadLimit: () => null,
};

const report = { initial: {}, subtabs: {}, dynamic: {}, noguidance: null };
for (const [id, build] of Object.entries(mod.BUILDERS)) {
  const inst = build(app);
  report.initial[id] = guides(inst.node);
  const subButtons = [];
  walk(inst.node, (n) => { if (hasClass(n, 'st-subtab')) subButtons.push(n); });
  report.subtabs[id] = {};
  for (const b of subButtons) {
    b.dispatch('click');
    report.subtabs[id][b.textContent] = guides(inst.node);
  }
  // Dynamic selection updates on the first/default subtab.
  const selects = (root) => { const out = []; walk(root, (n) => { if (n.tagName === 'SELECT') out.push(n); }); return out; };
  const buttons = (root) => { const out = []; walk(root, (n) => { if (n.tagName === 'BUTTON') out.push(n); }); return out; };
  const setSelect = (sel, v) => { sel.value = v; sel.dispatch('change'); };
  const options = (sel) => (sel?.childNodes || [])
    .filter((o) => o.attributes && Object.prototype.hasOwnProperty.call(o.attributes, 'value'))
    .map((o) => [o.attributes.value, textOf(o)]);
  if (id === 'chat' && withGuidance) {
    const prov = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'colibri'));
    report.dynamic.chatV1 = guides(inst.node);
    setSelect(prov, 'openvino'); report.dynamic.chatOpenVino = guides(inst.node);
    setSelect(prov, 'colibri'); report.dynamic.chatColibri = guides(inst.node);
  }
  if (id === 'audio-id' && withGuidance) {
    const mode = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'hum'));
    setSelect(mode, 'hum'); report.dynamic.audioHum = guides(inst.node);
  }
  if (id === 'documents' && withGuidance) {
    const setChip = (label) => { const b = buttons(inst.node).find((x) => textOf(x) === label); if (b) b.click(); };
    setChip('PDF Extract');
    setChip('ocr'); report.dynamic.pdfOcr = guides(inst.node);
    walk(inst.node, (n) => { if (hasClass(n, 'st-subtab') && textOf(n) === 'Video Digest') n.click(); });
    const sampling = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'fixed'));
    setSelect(sampling, 'fixed'); report.dynamic.videoFixed = guides(inst.node);
    const engineSel = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'docling_whisper'));
    setSelect(engineSel, 'hex');
    report.dynamic.videoAsr = { options: options(engineSel), preview: inst.preview(), guides: guides(inst.node) };
  }
  if (id === 'detectors' && withGuidance) {
    const b = buttons(inst.node).find((x) => textOf(x) === 'Uncanny');
    if (b) b.click();
    report.dynamic.detUncanny = guides(inst.node);
  }
  if (id === 'vision' && withGuidance) {
    walk(inst.node, (n) => { if (hasClass(n, 'st-subtab') && textOf(n) === 'Remove Background') n.click(); });
    const backend = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'bgone'));
    setSelect(backend, 'bgone'); report.dynamic.nobgBgone = guides(inst.node);
  }
  if (id === 'research' && withGuidance) {
    walk(inst.node, (n) => { if (hasClass(n, 'st-subtab') && textOf(n) === 'Map') n.click(); });
    const action = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'route'));
    setSelect(action, 'route'); report.dynamic.mapRoute = guides(inst.node);
  }
  if (id === 'qmd' && withGuidance) {
    walk(inst.node, (n) => { if (hasClass(n, 'st-subtab') && textOf(n) === 'Search / Query') n.click(); });
    const mode = selects(inst.node).find((s) => (s.childNodes || []).some((o) => o.attributes.value === 'lex'));
    setSelect(mode, 'lex'); report.dynamic.qmdLex = guides(inst.node);
  }
}
if (!withGuidance) report.noguidance = Object.values(report.initial).flat().length +
  Object.values(report.subtabs).flatMap((s) => Object.values(s).flat()).length;
console.log(JSON.stringify(report));
"""


def _node_guidance(mode="live"):
    out = subprocess.run(
        ["node", "-e", _NODE_GUIDANCE_HARNESS, "--", str(ROOT / "www" / "studio.js"), mode],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def test_studio_js_guidance_all_9_capabilities_and_live_updates():
    """Every capability renders a collapsed <details class='st-guide'> driven by live schema."""
    report = _node_guidance("live")
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    assert "function guidanceAccordion(entry, options = {})" in js
    assert "el('details', attrs, summary, el('div', { class: 'st-guide-body' }, ...rows))" in js

    all9 = {"chat", "systemone", "audio-id", "voice", "vision",
            "documents", "detectors", "research", "qmd"}
    assert set(report["initial"]) == all9
    for cap, gs in report["initial"].items():
        assert len(gs) == 1, (cap, gs)
        guide = gs[0]
        assert guide["open"] is False, f"{cap} guide must be collapsed by default"
        assert "ⓘ" in guide["summary"] and "Guide · " in guide["summary"]
        for label in ("Description", "When to use", "Limitations", "Speed", "Tips"):
            assert label in guide["body"], (cap, label)
        assert "LIVE " in guide["body"], (cap, guide)
        assert "LIVE " in guide["summary"], (cap, guide)  # live speed badge in summary

    # Every subtab of every capability also has exactly one collapsed live guide.
    for cap, subtabs in report["subtabs"].items():
        for label, gs in subtabs.items():
            assert len(gs) == 1, (cap, label, gs)
            assert gs[0]["open"] is False, (cap, label)
            assert "LIVE " in gs[0]["body"], (cap, label)

    # Dynamic live updates on provider / mode / detector / action / backend changes.
    assert "LIVE openvino summary" in report["dynamic"]["chatOpenVino"][0]["body"]
    assert "LIVE colibri summary" in report["dynamic"]["chatColibri"][0]["body"]
    assert "LIVE openvino speed" in report["dynamic"]["chatV1"][0]["summary"]
    assert "LIVE colibri speed" in report["dynamic"]["chatV1"][0]["summary"]
    assert "LIVE openvino summary" in report["dynamic"]["chatV1"][0]["body"]
    assert "LIVE colibri summary" in report["dynamic"]["chatV1"][0]["body"]
    assert "LIVE hum mode" in report["dynamic"]["audioHum"][0]["body"]
    assert "LIVE pdf-ocr summary" in report["dynamic"]["pdfOcr"][0]["body"]
    assert "LIVE video-fixed summary" in report["dynamic"]["videoFixed"][0]["body"]
    assert "LIVE det-uncanny summary" in report["dynamic"]["detUncanny"][0]["body"]
    assert report["dynamic"]["nobgBgone"][0]["dataNobgGuide"] is True
    assert "LIVE nobg-bgone summary" in report["dynamic"]["nobgBgone"][0]["body"]
    assert "LIVE nobg shared tip" in report["dynamic"]["nobgBgone"][0]["body"]
    assert "LIVE map-route summary" in report["dynamic"]["mapRoute"][0]["body"]
    assert "LIVE qmd-lex summary" in report["dynamic"]["qmdLex"][0]["body"]

    # Gracefully hidden when no live guidance exists in the schema.
    assert _node_guidance("noguidance")["noguidance"] == 0

    # Zero hardcoded guidance prose in studio.js (all prose comes from /studio/schema).
    for forbidden in ("GPU-accelerated local LLM", "single-flight", "noul >= 0.8",
                      "ultra-compact quantized", "~100ms warm", "Ordered upstream failover",
                      "LIVE openvino summary", "Guide · QMD"):
        assert forbidden not in js, f"hardcoded guidance leaked into studio.js: {forbidden}"


# -------------------------- Auto-first defaults + Stop/Cancel UX (Node)

# Executes the REAL shipped StudioApp class and all 9 builders from www/studio.js
# against a minimal DOM + fetch shim to verify auto-first defaults and that
# Stop/Cancel actually aborts fetches, cancels async jobs and renders CANCELLED.
_NODE_STOP_HARNESS = r"""
const fs = require('fs');
(async () => {
const src = fs.readFileSync(process.argv[1], 'utf8');

class FakeNode {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = 1;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = {};
    this.dataset = {};
    this.listeners = {};
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.placeholder = '';
    this.checked = false;
    this.disabled = false;
    this.files = null;
    this.style = { setProperty(k, v) { this[k] = v; } };
    const classes = new Set();
    this.classList = {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    };
  }
  get firstChild() { return this.childNodes[0] || null; }
  get selectedOptions() { return [{ title: '' }]; }
  setAttribute(k, v) {
    const s = String(v);
    this.attributes[k] = s;
    if (['value', 'placeholder', 'min', 'max', 'title', 'type', 'accept', 'src', 'rows'].includes(k)) this[k] = s;
  }
  getAttribute(k) { return this.attributes[k] ?? null; }
  append(...items) {
    for (const it of items.flat(Infinity)) {
      if (it === null || it === undefined || it === false) continue;
      const n = (it && typeof it === 'object' && it.nodeType)
        ? it : { nodeType: 3, textContent: String(it), parentNode: this };
      n.parentNode = this;
      this.childNodes.push(n);
    }
  }
  removeChild(n) {
    const i = this.childNodes.indexOf(n);
    if (i >= 0) this.childNodes.splice(i, 1);
    n.parentNode = null;
    return n;
  }
  replaceChild(n, old) {
    const i = this.childNodes.indexOf(old);
    if (i < 0) return this.append(n);
    this.childNodes[i] = n; n.parentNode = this; old.parentNode = null;
    return old;
  }
  replaceWith(n) { if (this.parentNode) this.parentNode.replaceChild(n, this); }
  replaceChildren(...items) { this.childNodes = []; this.append(...items); }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  dispatch(t, ev = {}) {
    for (const f of (this.listeners[t] || [])) f({ preventDefault() {}, target: this, ...ev });
  }
  getContext() {
    return { clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
             getByteTimeDomainData(a) { a.fill(128); } };
  }
  click() { this.dispatch('click'); }
  getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  walk(out = []) { out.push(this); for (const c of this.childNodes) if (c && c.nodeType === 1) c.walk(out); return out; }
  querySelectorAll(sel) {
    const parts = sel.split(',').map((s) => s.trim());
    return this.walk().filter((n) => n !== this && parts.some((p) => {
      const cls = p.startsWith('.') ? p.slice(1) : null;
      return (cls && (n.className || '').split(/\s+/).includes(cls)) || n.tagName === p.toUpperCase();
    }));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  get text() {
    return this.textContent || (this.childNodes || []).map(
      (c) => c && c.nodeType === 1 ? c.text : String((c && c.textContent) || '')
    ).join('');
  }
}
class FakeInput extends FakeNode {}
class FakeSelect extends FakeNode {}
class FakeTextArea extends FakeNode {}

const document = {
  _roots: [],
  createElement(tag) {
    const t = String(tag).toLowerCase();
    if (t === 'input') return new FakeInput(t);
    if (t === 'select') return new FakeSelect(t);
    if (t === 'textarea') return new FakeTextArea(t);
    return new FakeNode(t);
  },
  createTextNode(text) { return { nodeType: 3, textContent: String(text) }; },
  getElementById() { return null; },
  querySelectorAll(sel) { return this._roots.flatMap((r) => r.querySelectorAll(sel)); },
  documentElement: { style: { setProperty(k, v) { this[k] = v; } } },
  addEventListener() {},
};
const window = { innerWidth: 1400, addEventListener() {} };
const location = { origin: 'https://studio.test' };
const navigator = {};
const sessionStorage = { getItem: () => '', setItem() {}, removeItem() {} };
const URLStub = { createObjectURL: () => 'blob:test', revokeObjectURL() {} };

const clean = src.replace(/\nconst standaloneRoot = document\.getElementById\('studio-root'\);[\s\S]*$/, '\n')
                .replace(/^export /gm, '');
const mod = new Function(
  'document', 'window', 'location', 'navigator', 'sessionStorage', 'URL',
  'Node', 'HTMLInputElement', 'HTMLSelectElement', 'HTMLTextAreaElement',
  'MediaRecorder', 'requestAnimationFrame', 'cancelAnimationFrame',
  clean + '\nreturn { BUILDERS, CAP_META, StudioApp };',
)(document, window, location, navigator, sessionStorage, URLStub,
  FakeNode, FakeInput, FakeSelect, FakeTextArea, undefined, () => 1, () => {});

const g = (tag) => ({ summary: `LIVE ${tag}`, when_to_use: 'w', limitations: 'l', speed_hint: 's', tips: ['t'] });
const kSchema = Object.fromEntries(['stt', 'tts', 'ocr', 'image', 'detect', 'pdf', 'video', 'nobg']
  .map((s) => [s, { guidance: g(s) }]));
kSchema.stt = { ...kSchema.stt, engines: ['hex'], models: [{ id: 'orukeet', label: 'Orukeet' }],
                default_model: 'orukeet', languages: ['auto', 'en', 'fr'] };
kSchema.tts = { ...kSchema.tts, voices: [{ id: 'en-US-AriaNeural', label: 'Aria', locale: 'en-US' }],
                popular_voices: ['en-US-AriaNeural'], locales: ['en-US'], default_voice: 'en-US-AriaNeural',
                rate: { default: '+0%', format: '[+-]N%' }, pitch: { default: '+0Hz', format: '[+-]NHz' } };
kSchema.ocr = { ...kSchema.ocr, languages: ['eng', 'fra'], combos: ['eng+fra'], default_lang: 'eng+fra' };
kSchema.image = { ...kSchema.image, models: ['m.safetensors'], default_model: 'm.safetensors',
                  sizes: [{ width: 512, height: 512 }], steps: { min: 1, max: 100, default: 20 } };
kSchema.nobg = { ...kSchema.nobg, devices: ['auto', 'cpu', 'cuda', 'xpu'], default_device: 'auto',
                 default_backend: 'auto',
                 backends: [
                   { id: 'auto', label: 'Auto', available: true, supports: { device: true } },
                   { id: 'nobg', label: 'nobg', available: true, supports: { device: true } },
                   { id: 'bgone', label: 'bgone', available: true, supports: {} },
                 ] };
kSchema.detect = { ...kSchema.detect, default_backend: 'auto',
                   backends: [{ id: 'auto', label: 'Auto' }, { id: 'uncanny', label: 'Uncanny' }] };
kSchema.pdf = { ...kSchema.pdf, extract_modes: ['fast', 'ocr', 'rich'] };
kSchema.video = { ...kSchema.video, asr_models: ['whisper_turbo'], default_asr_model: 'whisper_turbo',
                  sampling_modes: ['scene', 'fixed'], ocr_keyframes: true };

const schema = {
  backends: {
    openvino: { enabled: true, status: 'up', models: [{ id: 'ov-chat-1' }], guidance: g('openvino') },
    colibri: { enabled: true, status: 'up', models: [{ id: 'colibri-1' }], guidance: g('colibri') },
    ollaya: { enabled: true, status: 'up', default_model: 'ollaya-1',
              models: [{ id: 'ollaya-1' }], guidance: g('ollaya') },
    'k-ais': { enabled: true, status: 'up', schema: kSchema, options: {},
               tools: { tts: { 'edge-tts': { available: true } }, stt: { hex: { available: true } },
                        ocr: { tesseract: { available: true } }, nobg: {}, detect: {}, image: {} } },
    web: { enabled: true, status: 'up', schema: { search: { fields: { limit: { default: 10 }, pages: { default: 1 } } } },
           options: {
             search: { ...g('search'), categories: ['general'], languages: ['auto', 'en'],
                       time_ranges: ['', 'day', 'week'], top_engines: ['ddg'] },
             audio: { ...g('audio'), modes: [{ value: 'recording' }, { value: 'hum' }],
                      defaults: { offset: 0, duration: 12 } },
             map: { ...g('map'), actions: { search: { fields: ['query', 'limit'] } } },
           } },
    qmd: { enabled: true, status: 'up', collections: [], guidance: g('qmd') },
  },
};

function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  for (const child of node.childNodes || []) walk(child, fn);
}
const hasClass = (n, c) => typeof n.className === 'string' && n.className.split(/\s+/).includes(c);
const selects = (root) => { const out = []; walk(root, (n) => { if (n.tagName === 'SELECT') out.push(n); }); return out; };
const buttons = (root) => { const out = []; walk(root, (n) => { if (n.tagName === 'BUTTON') out.push(n); }); return out; };
const options = (sel) => (sel.childNodes || []).filter((o) => o.tagName === 'OPTION').map((o) => [o.attributes.value, o.text]);
const byText = (root, t) => buttons(root).find((b) => b.text === t);
const subButton = (root, t) => (root.walk().find((n) => hasClass(n, 'st-subtab') && n.text === t));

function okResponse(payload, init = {}) {
  const body = JSON.stringify(payload);
  return Promise.resolve({
    ok: true, status: 200, statusText: 'OK',
    headers: { forEach(fn) { fn('application/json', 'content-type'); } },
    text: async () => body, json: async () => payload,
    ...init,
  });
}
function sseResponse(text) {
  return Promise.resolve({
    ok: true, status: 200, statusText: 'OK',
    headers: { forEach(fn) { fn('text/event-stream', 'content-type'); } },
    text: async () => text,
  });
}
const calls = [];
let fetchHandler = async () => okResponse(schema);
global.fetch = async (url, init = {}) => {
  calls.push({ url, init });
  return fetchHandler(url, init);
};

const root = new FakeNode('div');
document._roots.push(root);
const app = new mod.StudioApp(root, { mode: 'admin', csrf: 'csrf-xyz' });
app.state.schema = schema;
app.mount();

// 1) Auto-first defaults across ALL 9 capabilities.
const defaults = {};
for (const cap of mod.CAP_META) {
  app.state.capability = cap.id;
  app.renderHuman();
  const pane = root.querySelector('.st-human');
  defaults[cap.id] = {
    selects: selects(pane).map((s) => [s.attributes['aria-label'] || (options(s)[0] || ['', ''])[1], s.value]),
    preview: app.currentPreview(),
    activeChips: pane.walk().filter((n) => n.tagName === 'BUTTON' && hasClass(n, 'st-chip') && hasClass(n, 'active')).map((n) => n.text),
  };
}
// Vision nobg defaults specifically.
app.state.capability = 'vision'; app.renderHuman();
subButton(root.querySelector('.st-human'), 'Remove Background').click();
const visionPane = root.querySelector('.st-human');
const nobgSelects = selects(visionPane);
defaults.visionNobg = {
  backend: nobgSelects.find((s) => options(s).some(([v]) => v === 'bgone')).value,
  device: nobgSelects.find((s) => options(s).some(([v]) => v === 'xpu')).value,
  formData: app.currentPreview().formData,
};
subButton(visionPane, 'OCR').click();
const ocrSel = selects(root.querySelector('.st-human')).find((s) => options(s).some(([v]) => v === 'tesseract'));
defaults.visionOcr = { backend: ocrSel.value, formData: app.currentPreview().formData };
// Voice STT defaults specifically.
app.state.capability = 'voice'; app.renderHuman();
subButton(root.querySelector('.st-human'), 'STT · Speech → Text').click();
const voicePane = root.querySelector('.st-human');
defaults.voiceStt = {
  selects: selects(voicePane).map((s) => [options(s)[0][0], s.value]),
  formData: app.currentPreview().formData,
};

// 2) Stop button + sync abort.
app.state.capability = 'chat'; app.renderHuman();
const initial = {
  heroStopVisible: app.stopBtn.style.display !== 'none',
  topStopVisible: app.topStopBtn.style.display !== 'none',
  executeDisabled: app.runBtn.disabled,
};
let capturedSignal = null;
fetchHandler = async (url, init) => {
  capturedSignal = init.signal;
  return new Promise((_resolve, reject) => {
    if (init.signal) init.signal.addEventListener('abort', () => reject(new Error('Aborted')));
  });
};
const runPromise = app.run();
const during = {
  heroStopVisible: app.stopBtn.style.display !== 'none',
  topStopVisible: app.topStopBtn.style.display !== 'none',
  executeDisabled: app.runBtn.disabled,
  hasAbort: !!app.abort,
};
byText(root.querySelector('.st-topbar'), '⏹ Stop').click();
await runPromise;
const afterStop = {
  heroStopVisible: app.stopBtn.style.display !== 'none',
  topStopVisible: app.topStopBtn.style.display !== 'none',
  executeDisabled: app.runBtn.disabled,
  hasAbort: !!app.abort,
  signalAborted: !!(capturedSignal && capturedSignal.aborted),
  resultText: root.querySelector('.st-result').text,
};

// 3) Switching capability aborts an in-flight sync request.
let switchSignal = null;
fetchHandler = async (_url, init) => {
  switchSignal = init.signal;
  return new Promise((_r, reject) => init.signal.addEventListener('abort', () => reject(new Error('Aborted'))));
};
const switchRun = app.run();
app.state.capability = 'detectors';
app.renderRail();
const capButton = root.querySelector('.st-rail').walk().find((n) => n.tagName === 'BUTTON' && hasClass(n, 'st-cap') && n.text.includes('AI Detectors'));
capButton.click();
await switchRun;
const afterSwitch = { aborted: !!(switchSignal && switchSignal.aborted), hasAbort: !!app.abort };

// 4) Async Video Digest Cancel Job (Admin Execute mode).
const getBody = (init) => {
  if (!init.body) return {};
  if (typeof FormData !== 'undefined' && init.body instanceof FormData) return Object.fromEntries(init.body.entries());
  return typeof init.body === 'string' ? JSON.parse(init.body) : {};
};
let pollGets = 0;
let cancelCalls = 0;
fetchHandler = async (url, init) => {
  const body = getBody(init);
  if (url === '/api/admin/studio/execute' && body.path === '/k-ais/video/digest') {
    return okResponse({ job_id: 'job-123', status: 'queued' }, { status: 202 });
  }
  if (url === '/api/admin/studio/execute' && body.path === '/k-ais/jobs/job-123') {
    pollGets++;
    return okResponse({ job_id: 'job-123', status: 'running', progress: 'working', elapsed_s: 1 });
  }
  if (url === '/api/admin/studio/execute' && body.path === '/k-ais/jobs/job-123/cancel') {
    cancelCalls++;
    return okResponse({ cancelled: true });
  }
  return okResponse({});
};
app.state.capability = 'documents'; app.renderHuman();
const docPane = root.querySelector('.st-human');
subButton(docPane, 'Video Digest').click();
// Attach a fake video via the hidden file input in the Video Digest dropzone.
const videoInput = docPane.walk().find((n) => n.tagName === 'INPUT' && n.attributes.type === 'file' && (n.attributes.accept || '').includes('video'));
videoInput.dispatch('change', { target: { files: [new File([new Uint8Array([1, 2, 3])], 'clip.mp4', { type: 'video/mp4' })] } });
await app.run();
const jobActive = {
  activeJobId: app.activeJobId,
  topStopVisible: app.topStopBtn.style.display !== 'none',
  executeDisabled: app.runBtn.disabled,
  cancelButton: !!byText(docPane, '⏹ Cancel Job'),
};
byText(docPane, '⏹ Cancel Job').click();
await new Promise((r) => setTimeout(r, 50));
const jobAfter = {
  activeJobId: app.activeJobId,
  topStopVisible: app.topStopBtn.style.display !== 'none',
  cancelCalls,
  cancelBody: calls.map((c) => getBody(c.init)).filter((b) => b.path === '/k-ais/jobs/job-123/cancel'),
  cancelledBadge: docPane.walk().some((n) => n.text === 'CANCELLED'),
};
const getsAfterCancel = pollGets;
await new Promise((r) => setTimeout(r, 1700));
const pollStopped = pollGets === getsAfterCancel;

// 5) Cancel Job wiring in Bearer Token simulation mode.
app.state.simulation = true;
app.token = 'sk-ai-test-token';
cancelCalls = 0;
fetchHandler = async (url, init) => {
  if (url === '/k-ais/video/digest') return okResponse({ job_id: 'job-456', status: 'queued' }, { status: 202 });
  if (url === '/k-ais/jobs/job-456') return okResponse({ job_id: 'job-456', status: 'running', elapsed_s: 1 });
  if (url === '/k-ais/jobs/job-456/cancel') { cancelCalls++; return okResponse({ cancelled: true }); }
  return okResponse({});
};
const simPane = root.querySelector('.st-human');
await app.run();
const simActive = { activeJobId: app.activeJobId, cancelButton: !!byText(simPane, '⏹ Cancel Job') };
byText(root.querySelector('.st-topbar'), '⏹ Stop').click();
await new Promise((r) => setTimeout(r, 50));
const simAfter = {
  activeJobId: app.activeJobId, cancelCalls,
  cancelReq: calls.find((c) => c.url === '/k-ais/jobs/job-456/cancel'),
};

console.log(JSON.stringify({
  defaults, initial, during, afterStop, afterSwitch,
  jobActive, jobAfter, pollStopped, simActive, simAfter,
}));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_studio_js_auto_first_defaults_and_stop_cancel():
    """No forced CPU/default overrides; Stop aborts sync requests and cancels async jobs."""
    out = subprocess.run(
        ["node", "-e", _NODE_STOP_HARNESS, "--", str(ROOT / "www" / "studio.js")],
        capture_output=True, text=True, check=True,
    )
    d = json.loads(out.stdout)
    defaults = d["defaults"]

    # Auto-first defaults across ALL 9 capabilities.
    assert defaults["chat"]["preview"]["path"] == "/v1/chat/completions"
    assert defaults["chat"]["selects"][0][1] == "v1"
    assert defaults["chat"]["selects"][1][1] == ""
    # System-1 model defaults to auto while preview still resolves the live default model.
    assert defaults["systemone"]["selects"][1][1] == ""
    assert defaults["systemone"]["preview"]["body"]["model"] == "ollaya-1"
    assert defaults["audio-id"]["preview"]["formData"]["mode"] == "recording"
    # Voice: TTS engine/voice auto, STT engine/model/language auto.
    assert defaults["voice"]["preview"]["body"]["backend"] == "auto"
    assert "voice" not in defaults["voice"]["preview"]["body"]
    tts_selects = dict(defaults["voice"]["selects"])
    assert tts_selects["auto"] == "auto"
    assert tts_selects["All languages"] == ""
    stt = defaults["voiceStt"]
    assert [s for s in stt["selects"] if s[0] in ("auto", "")] == [["auto", "auto"], ["", ""], ["auto", "auto"]]
    assert stt["formData"] == {"backend": "auto"}
    # Vision: image checkpoint auto, nobg backend+device auto, OCR backend auto.
    assert "model" not in defaults["vision"]["preview"]["body"]
    assert defaults["visionNobg"]["backend"] == "auto"
    assert defaults["visionNobg"]["device"] == "auto"
    assert defaults["visionNobg"]["formData"] == {"backend": "auto", "device": "auto"}
    assert defaults["visionOcr"]["backend"] == "auto"
    assert defaults["visionOcr"]["formData"]["backend"] == "auto"
    assert defaults["detectors"]["activeChips"] == ["Auto"]
    research_body = defaults["research"]["preview"]["body"]
    assert research_body["query"] == "open source local inference server"
    assert research_body["limit"] == 10 and research_body["pages"] == 1
    assert research_body.get("lang", "auto") == "auto"
    assert "time_range" not in research_body and "categories" not in research_body
    assert defaults["qmd"]["preview"]["body"]["params"]["name"] == "query"

    # Stop button visibility + real abort + clean CANCELLED state.
    assert d["initial"] == {"heroStopVisible": False, "topStopVisible": False, "executeDisabled": False}
    assert d["during"] == {"heroStopVisible": True, "topStopVisible": True, "executeDisabled": True, "hasAbort": True}
    assert d["afterStop"]["signalAborted"] is True
    assert d["afterStop"]["hasAbort"] is False
    assert d["afterStop"]["executeDisabled"] is False
    assert d["afterStop"]["heroStopVisible"] is False and d["afterStop"]["topStopVisible"] is False
    assert "CANCELLED" in d["afterStop"]["resultText"]
    assert "Network error" not in d["afterStop"]["resultText"]
    # Switching capability aborts the in-flight request.
    assert d["afterSwitch"] == {"aborted": True, "hasAbort": False}

    # Async Video Digest Cancel Job (Admin Execute + Bearer Token modes).
    assert d["jobActive"]["activeJobId"] == "job-123"
    assert d["jobActive"]["topStopVisible"] is True
    assert d["jobActive"]["executeDisabled"] is False
    assert d["jobActive"]["cancelButton"] is True
    assert d["jobAfter"]["activeJobId"] is None
    assert d["jobAfter"]["topStopVisible"] is False
    assert d["jobAfter"]["cancelCalls"] == 1
    assert d["jobAfter"]["cancelledBadge"] is True
    assert any(body.get("method") == "POST" for body in d["jobAfter"]["cancelBody"])
    assert d["pollStopped"] is True
    assert d["simActive"] == {"activeJobId": "job-456", "cancelButton": True}
    assert d["simAfter"]["activeJobId"] is None and d["simAfter"]["cancelCalls"] == 1
    assert d["simAfter"]["cancelReq"]["url"] == "/k-ais/jobs/job-456/cancel"
    assert d["simAfter"]["cancelReq"]["init"]["headers"]["Authorization"] == "Bearer sk-ai-test-token"


# ---------------------------- Backend disconnect / cancel propagation

def test_studio_execute_disconnect_cancels_upstream(monkeypatch):
    """Client abort or is_disconnected() must immediately close the upstream httpx stream."""
    import asyncio
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import httpx

    started = threading.Event()
    upstream_closed = threading.Event()

    class HangHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            started.set()
            self.connection.settimeout(5)
            try:
                if self.connection.recv(1) == b"":
                    upstream_closed.set()
            except OSError:
                upstream_closed.set()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), HangHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    echo = f"http://127.0.0.1:{srv.server_port}"
    try:
        app = _isolated_app(
            Path(tempfile.mkdtemp()), monkeypatch, echo,
            db_name="studio-disconnect.db",
            K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
        )

        with TestClient(app, base_url="https://testserver") as tc:
            tokens = login(tc)
            cookies = dict(tc.cookies)

        # 1) Client cancels the ASGI request -> asyncio.CancelledError propagates
        #    to _send_with_disconnect_watch and aborts the upstream httpx request.
        async def cancelled_client():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="https://testserver", cookies=cookies) as c:
                req = c.build_request(
                    "POST", STUDIO_EXECUTE,
                    json={"method": "POST", "path": "/k-ais/nobg"},
                    headers=tokens,
                )
                task = asyncio.create_task(c.send(req))
                await asyncio.to_thread(started.wait, 3)
                assert started.is_set()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await asyncio.to_thread(upstream_closed.wait, 3)
                assert upstream_closed.is_set()

        asyncio.run(cancelled_client())

        # 2) Explicit request.is_disconnected() detection closes the upstream stream.
        started.clear()
        upstream_closed.clear()
        from app.studio import forward_to_upstream
        from app.main import HOP_BY_HOP_HEADERS

        class DisconnectedRequest:
            headers = {"content-type": "application/json"}
            def __init__(self):
                self._n = 0
            async def is_disconnected(self):
                self._n += 1
                return self._n > 2

        gw = app.state.gw
        async def disconnected_call():
            with pytest.raises(asyncio.CancelledError):
                await forward_to_upstream(
                    DisconnectedRequest(), gw, "k-ais", "POST", "/nobg",
                    body_bytes=b"{}", content_type="application/json",
                    hop_by_hop=HOP_BY_HOP_HEADERS, err=lambda *a, **kw: None, t0=time.monotonic(),
                )
            await asyncio.to_thread(upstream_closed.wait, 3)
            assert upstream_closed.is_set()

        asyncio.run(disconnected_call())
    finally:
        srv.shutdown()
        srv.server_close()


def test_studio_js_disconnect_and_stop_wiring_present():
    """Guards the shipped frontend/backend Stop and disconnect code paths."""
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    py = (ROOT / "app" / "studio.py").read_text(encoding="utf-8")
    css = (ROOT / "www" / "studio.css").read_text(encoding="utf-8")
    assert "text: '⏹ Stop'" in js and "'⏹ Cancel Job'" in js
    assert "this.abortActive();" in js and "this.abort.abort();" in js
    assert "badge('CANCELLED', 'warn')" in js
    assert "/k-ais/jobs/${encodeURIComponent(jobId)}/cancel" in js
    assert "app.rawFetch({ method: 'POST', path: `/k-ais/jobs/" in js
    assert ".st-btn.st-stop-btn" in css
    assert "async def _watch_disconnect(request: Request, on_disconnect)" in py
    assert "async def _send_with_disconnect_watch(" in py
    assert "await request.is_disconnected()" in py
    assert "except asyncio.CancelledError:" in py
    assert "asyncio.create_task(_watch_disconnect(request, upstream_resp.aclose))" in py


# ----------------------------------------------------- Admin meta-config (SQLite)

META_CONFIG_URL = "/api/admin/meta-config"
META_CONFIG_SCOPES = (
    "global", "chat", "vision", "voice", "audio-id",
    "research", "qmd", "documents",
)


def test_admin_meta_config_auth_and_csrf(gw):
    """Meta-config read needs an admin session; writes additionally require valid CSRF."""
    client = gw.client
    patch_body = {"max_concurrency": 3}
    reset_url = f"{META_CONFIG_URL}/global/reset"

    assert client.get(META_CONFIG_URL).status_code == 401
    assert client.patch(f"{META_CONFIG_URL}/global", json=patch_body).status_code == 401
    assert client.post(reset_url).status_code == 401

    headers = login(client)
    # Read needs only the HttpOnly admin session cookie (no CSRF header).
    assert client.get(META_CONFIG_URL, headers={"X-Forwarded-For": "10.0.0.1"}).status_code == 200
    assert client.patch(
        f"{META_CONFIG_URL}/global", json=patch_body,
        headers={"X-Forwarded-For": "10.0.0.1"},
    ).status_code == 403
    assert client.patch(
        f"{META_CONFIG_URL}/global", json=patch_body,
        headers={"X-Forwarded-For": "10.0.0.1", "X-CSRF-Token": "wrong"},
    ).status_code == 403
    assert client.post(
        reset_url, headers={"X-Forwarded-For": "10.0.0.1"},
    ).status_code == 403
    assert client.post(
        reset_url, headers={"X-Forwarded-For": "10.0.0.1", "X-CSRF-Token": "wrong"},
    ).status_code == 403

    assert client.get(META_CONFIG_URL, headers=headers).status_code == 200
    assert client.patch(f"{META_CONFIG_URL}/global", json=patch_body, headers=headers).status_code == 200
    assert client.post(reset_url, headers=headers).status_code == 200

    assert client.post("/api/admin/logout", headers=headers).status_code == 200
    assert client.get(META_CONFIG_URL, headers=headers).status_code == 401
    assert client.patch(f"{META_CONFIG_URL}/global", json=patch_body, headers=headers).status_code == 401
    assert client.post(reset_url, headers=headers).status_code == 401

    # Bearer tokens are not admin sessions (no session cookie present).
    headers = login(client)
    user = create_user(client, headers, "meta-config-user")
    tok = create_token(client, headers, user["id"], scopes=["*"])
    assert client.post("/api/admin/logout", headers=headers).status_code == 200
    assert client.get(META_CONFIG_URL, headers=auth_header(tok["token"])).status_code == 401
    assert client.patch(
        f"{META_CONFIG_URL}/global", json=patch_body, headers=auth_header(tok["token"])
    ).status_code == 401
    assert client.post(reset_url, headers=auth_header(tok["token"])).status_code == 401


def _meta_maps(body):
    """Unwrap the merged meta-config scope map + overrides/defaults/schema."""
    assert isinstance(body, dict), body
    merged = body.get("meta_config")
    assert isinstance(merged, dict), body
    for key in ("overrides", "defaults", "schema", "scopes"):
        assert key in body, f"missing {key} in meta-config response"
    assert set(META_CONFIG_SCOPES) <= set(body["scopes"])
    return merged, body["overrides"], body["defaults"], body["schema"]


def _scope_value(scope, key):
    """Read a direct limit / parameter value from a merged scope map."""
    for section in ("limits", "parameters"):
        sub = scope.get(section)
        if isinstance(sub, dict) and key in sub:
            return sub[key]
    raise AssertionError(f"{key} absent from scope: {scope}")


@contextmanager
def _upload_echo_upstream():
    """Multipart echo upstream returning parsed form fields + uploaded file size."""
    import email
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class UploadEcho(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            ct = self.headers.get("Content-Type", "")
            msg = email.message_from_bytes(
                f"Content-Type: {ct}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + raw
            )
            fields = {}
            file_size = 0
            for part in msg.walk():
                if part.is_multipart():
                    continue
                name = part.get_param("name", header="content-disposition")
                payload = part.get_payload(decode=True) or b""
                if name == "file":
                    file_size = len(payload)
                elif name:
                    fields[name] = payload.decode("utf-8", "replace")
            self._send(200, {"path": self.path, "fields": fields, "file_size": file_size})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), UploadEcho)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_admin_meta_config_crud_reset_sqlite_and_live_schema(tmp_path, monkeypatch, upstream):
    """Merged scope map, partial + nested PATCH, SQLite persistence and reset."""
    with _upload_echo_upstream() as echo:
        db_name = "meta-config.db"
        app = _isolated_app(
            tmp_path, monkeypatch, echo, db_name=db_name,
            K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
            AI_GATEWAY_MAX_BODY_BYTES=str(64 * 1024 * 1024),
        )
        with TestClient(app, base_url="https://testserver") as client:
            h = login(client)
            body = client.get(META_CONFIG_URL, headers=h)
            merged, overrides, defaults, schema = _meta_maps(body.json())
            assert set(META_CONFIG_SCOPES) <= set(merged)
            assert set(merged) == set(defaults) == set(schema)
            assert overrides == {}

            # Direct limits on every scope + PDF/video-specific limits on documents.
            for scope in META_CONFIG_SCOPES:
                for key in ("max_upload_mb", "timeout_sec", "max_concurrency"):
                    assert _scope_value(merged[scope], key) > 0, (scope, key)
                assert set(schema[scope]["limits"]) >= {"max_upload_mb", "timeout_sec", "max_concurrency"}
            docs = merged["documents"]
            assert _scope_value(docs, "pdf_max_upload_mb") > 0
            video_limit = _scope_value(docs, "video_max_upload_mb")
            assert video_limit > 10, "video upload limit must allow >10 MB by default"
            assert "pdf_max_upload_mb" in schema["documents"]["parameters"]
            assert "video_max_upload_mb" in schema["documents"]["parameters"]

            # Studio schema carries the same merged meta_config map.
            schema_resp = client.get("/studio/schema", headers=h)
            assert schema_resp.status_code == 200, schema_resp.text
            assert schema_resp.json()["meta_config"] == merged

            # Partial PATCH (direct keys + nested section) and nested parameter update.
            patch = {"max_concurrency": 3, "parameters": {"temperature": 0.45}}
            r = client.patch(f"{META_CONFIG_URL}/chat", json=patch, headers=h)
            assert r.status_code == 200, r.text
            assert set(_meta_maps(r.json())[0]) >= set(META_CONFIG_SCOPES)
            after = client.get(META_CONFIG_URL, headers=h).json()
            assert _scope_value(_meta_maps(after)[0]["chat"], "max_concurrency") == 3
            assert _scope_value(_meta_maps(after)[0]["chat"], "temperature") == 0.45
            assert after["overrides"]["chat"]["limits"]["max_concurrency"] == 3
            assert after["overrides"]["chat"]["parameters"]["temperature"] == 0.45
            # Sibling scopes and sibling limits are preserved (deep merge).
            assert _scope_value(_meta_maps(after)[0]["chat"], "timeout_sec") == _scope_value(merged["chat"], "timeout_sec")
            assert _meta_maps(after)[0]["vision"] == merged["vision"]

            # Live /studio/schema reflects the override.
            live = client.get("/studio/schema?refresh=true", headers=h).json()["meta_config"]
            assert _scope_value(live["chat"], "max_concurrency") == 3

            # Reset restores defaults for that scope only.
            assert client.post(f"{META_CONFIG_URL}/chat/reset", headers=h).status_code == 200
            reset = _meta_maps(client.get(META_CONFIG_URL, headers=h).json())
            assert reset[0]["chat"] == defaults["chat"]
            assert "chat" not in reset[1]

            # Persistence in SQLite across a fresh app instance on the same DB.
            assert client.patch(
                f"{META_CONFIG_URL}/documents",
                json={"video_max_upload_mb": 24},
                headers=h,
            ).status_code == 200
            assert client.patch(
                f"{META_CONFIG_URL}/documents",
                json={"parameters": {"pdf_max_upload_mb": 12}},
                headers=h,
            ).status_code == 200

        app2 = _isolated_app(
            tmp_path, monkeypatch, echo, db_name=db_name,
            K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
            AI_GATEWAY_MAX_BODY_BYTES=str(64 * 1024 * 1024),
        )
        with TestClient(app2, base_url="https://testserver") as c2:
            h2 = login(c2)
            persisted = _meta_maps(c2.get(META_CONFIG_URL, headers=h2).json())
            assert _scope_value(persisted[0]["documents"], "video_max_upload_mb") == 24
            assert _scope_value(persisted[0]["documents"], "pdf_max_upload_mb") == 12

            # >10 MB video upload passes through both Studio Execute and direct proxy.
            payload = b"\x00VIDEO" + (b"x" * (11 * 1024 * 1024))
            user = create_user(c2, h2, "video-upload-user")
            tok = create_token(c2, h2, user["id"], scopes=["k-ais"])
            assert c2.get("/studio/schema", headers=auth_header(tok["token"])).json()["meta_config"] == persisted[0]
            for url, hdrs, data in (
                (STUDIO_EXECUTE, h2, {"method": "POST", "path": "/k-ais/video/digest"}),
                ("/k-ais/video/digest", auth_header(tok["token"]), {}),
            ):
                r = c2.post(
                    url, data=data,
                    files={"file": ("big.mp4", payload, "video/mp4")},
                    headers=hdrs,
                )
                assert r.status_code == 200, (url, r.text)
                assert r.json()["file_size"] == len(payload)
                assert r.json()["path"] == "/video/digest"


def test_admin_meta_config_invalid_scope_and_payload(gw):
    headers = login(gw.client)
    assert gw.client.patch(
        f"{META_CONFIG_URL}/no-such-scope", json={"max_concurrency": 1}, headers=headers
    ).status_code in (400, 404)
    assert gw.client.post(
        f"{META_CONFIG_URL}/no-such-scope/reset", headers=headers
    ).status_code in (400, 404)
    for bad in ([], "scalar", 42):
        assert gw.client.patch(
            f"{META_CONFIG_URL}/global", json=bad, headers=headers
        ).status_code == 400
    # Out-of-range / non-numeric values must be rejected against schema bounds.
    for bad in ({"max_concurrency": 0}, {"max_upload_mb": 1e6}, {"temperature": "hot"}):
        assert gw.client.patch(
            f"{META_CONFIG_URL}/chat", json=bad, headers=headers
        ).status_code == 400


def test_video_digest_asr_engine_and_scoped_upload_limits(tmp_path, monkeypatch):
    """Video Digest forwards asr_engine; >10 MB video works while PDF/video caps are enforced."""
    with _upload_echo_upstream() as echo:
        app = _isolated_app(
            tmp_path, monkeypatch, echo, db_name="video-digest-limits.db",
            K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=echo,
        )
        with TestClient(app, base_url="https://testserver") as c:
            h = login(c)
            merged = _meta_maps(c.get(META_CONFIG_URL, headers=h).json())[0]
            assert _scope_value(merged["documents"], "video_max_upload_mb") > 10
            assert _scope_value(merged["documents"], "pdf_max_upload_mb") > 0

            user = create_user(c, h, "video-digest-user")
            tok = create_token(c, h, user["id"], scopes=["k-ais"])
            bearer = auth_header(tok["token"])

            # Video Digest explicitly forwards asr_engine (and defaults to auto).
            routes = (
                (STUDIO_EXECUTE, h, {"method": "POST", "path": "/k-ais/video/digest"}),
                ("/k-ais/video/digest", bearer, {}),
            )
            for engine in ("hex", "docling_whisper"):
                for url, hdrs, data in routes:
                    r = c.post(
                        url, data={**data, "asr_engine": engine},
                        files={"file": ("clip.mp4", b"FAKE-MP4-BYTES", "video/mp4")},
                        headers=hdrs,
                    )
                    assert r.status_code == 200, (url, engine, r.text)
                    assert r.json()["fields"]["asr_engine"] == engine

            # >10 MB video accepted in Studio Execute and direct proxy.
            big_video = b"\x00VIDEO" + (b"v" * (11 * 1024 * 1024))
            for url, hdrs, data in routes:
                r = c.post(
                    url, data=data,
                    files={"file": ("big.mp4", big_video, "video/mp4")},
                    headers=hdrs,
                )
                assert r.status_code == 200, (url, r.text)
                assert r.json()["file_size"] == len(big_video)
                if url == STUDIO_EXECUTE:
                    assert r.json()["fields"]["asr_engine"] == "auto"

            # Scoped PDF upload cap is enforced in Studio (exact file size) and
            # direct proxy (body cap incl. multipart framing overhead).
            assert c.patch(
                f"{META_CONFIG_URL}/documents", json={"pdf_max_upload_mb": 2}, headers=h
            ).status_code == 200
            for url, hdrs, data, size_mb in (
                (STUDIO_EXECUTE, h, {"method": "POST", "path": "/k-ais/pdf/extract"}, 3),
                ("/k-ais/pdf/extract", bearer, {}, 5),
            ):
                r = c.post(
                    url, data=data,
                    files={"file": ("big.pdf", b"%PDF-1.7" + (b"p" * (size_mb * 1024 * 1024)), "application/pdf")},
                    headers=hdrs,
                )
                assert r.status_code == 413, (url, r.text)

            # Scoped video upload cap is enforced too (live override, no restart).
            assert c.patch(
                f"{META_CONFIG_URL}/documents", json={"video_max_upload_mb": 12}, headers=h
            ).status_code == 200
            for url, hdrs, data, size_mb in (
                (STUDIO_EXECUTE, h, {"method": "POST", "path": "/k-ais/video/digest"}, 13),
                ("/k-ais/video/digest", bearer, {}, 15),
            ):
                r = c.post(
                    url, data=data,
                    files={"file": ("too-big.mp4", b"\x00VIDEO" + (b"w" * (size_mb * 1024 * 1024)), "video/mp4")},
                    headers=hdrs,
                )
                assert r.status_code == 413, (url, r.text)


def test_studio_v5_js_css_sliders_toggles_and_no_hardcoded_cpu():
    """Live meta_config sliders, 3 collapsible toggles, and zero hardcoded CPU deployment params."""
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    css = (ROOT / "www" / "studio.css").read_text(encoding="utf-8")
    app_js = (ROOT / "www" / "app.js").read_text(encoding="utf-8")
    style_css = (ROOT / "www" / "style.css").read_text(encoding="utf-8")

    # Live metadata sliders: bounds/step/default come from /studio/schema meta_config.
    assert "function sliderControl(app, scope, paramKeys" in js
    assert "app.metaParam(scope, ...keys)" in js
    assert "type: 'range', class: 'st-input st-slider'" in js
    assert "app.liveUpdaters.push(" in js
    assert ".st-slider-row" in css and ".st-slider-badge" in css and ".st-slider-scale" in css
    assert '.st-input[type="range"]' in css

    # Upload badges and dropzone warnings reflect live scopes/limits.
    assert "function uploadLimitBadge(app, scope, kind" in js
    assert "app.uploadLimit(scope, kind)" in js
    assert "EXCEEDS MAX" in js and ".st-dropzone-limit" in css

    # Admin-only Meta-Config accordions edit live limits/bounds with CSRF.
    assert "function metaConfigSection(app)" in js
    assert "class: 'st-metacfg'" in js
    assert "/api/admin/meta-config/${encodeURIComponent(scope)}" in js
    assert "'X-CSRF-Token'" in js
    assert ".st-metacfg-summary" in css and ".st-metacfg-grid" in css

    # 3 collapsible toggles: admin sidebar, Studio capability rail, Dev Inspector.
    assert "class: 'topbar-toggle'" in app_js and "function toggleSidebar()" in app_js
    assert "loadBool(SIDEBAR_KEY" in app_js
    assert ".topbar-toggle" in style_css and ".shell.sidebar-collapsed" in style_css
    assert "toggleRail()" in js and "toggleInspector()" in js
    assert "class: 'st-toggle st-drawer-toggle rail'" in js
    assert "class: 'st-toggle st-drawer-toggle insp'" in js
    assert "loadBool(RAIL_KEY" in js and "loadBool(INSP_KEY" in js
    assert ".st-toggle" in css and ".st-shell.rail-collapsed" in css
    assert ".st-shell.inspector-closed" in css

    # Zero hardcoded CPU deployment parameters / forced CPU defaults.
    assert "nsDevices.includes('cpu')" not in js
    assert "nsDevices.includes('auto') ? 'auto'" in js
    for forbidden in (
        "device: 'cpu'", 'device: "cpu"', "default_device: 'cpu'",
        "CPU_ONLY", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    ):
        assert forbidden not in js, f"hardcoded CPU deployment parameter: {forbidden}"


def test_studio_js_video_digest_asr_engine_wiring():
    """Video Digest exposes live ASR engines and forwards asr_engine in preview."""
    report = _node_guidance("live")
    video = report["dynamic"]["videoAsr"]
    assert [v for v, _ in video["options"]] == ["auto", "hex", "docling_whisper"]
    assert video["preview"]["path"] == "/k-ais/video/digest"
    assert video["preview"]["formData"]["asr_engine"] == "hex"
    assert video["preview"]["formData"]["sampling_mode"] == "fixed"


# -------------------------- Video Digest keyframe viewer (Node)

# Executes the REAL shipped StudioApp class from www/studio.js against a minimal
# DOM + fetch shim to verify that completed keyframe jobs are fetched through
# rawFetch/buildFetch (Admin Execute and Bearer token modes), rendered as blob:
# filmstrip + OCR cards + lightbox, and cleaned up (object URL revocation).
_NODE_KEYFRAME_HARNESS = r"""
const fs = require('fs');
(async () => {
const src = fs.readFileSync(process.argv[1], 'utf8');
const realSetTimeout = global.setTimeout;
// pollJob waits 1500ms per poll; keep the harness fast without changing behavior.
global.setTimeout = (fn) => realSetTimeout(fn, 0);

class FakeNode {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = 1;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = {};
    this.dataset = {};
    this.listeners = {};
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.placeholder = '';
    this.checked = false;
    this.disabled = false;
    this.files = null;
    this.style = { setProperty(k, v) { this[k] = v; } };
    const classes = new Set();
    this.classList = {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    };
  }
  get firstChild() { return this.childNodes[0] || null; }
  get selectedOptions() { return [{ title: '' }]; }
  setAttribute(k, v) {
    const s = String(v);
    this.attributes[k] = s;
    if (['value', 'placeholder', 'min', 'max', 'title', 'type', 'accept', 'src', 'rows'].includes(k)) this[k] = s;
  }
  getAttribute(k) { return this.attributes[k] ?? null; }
  append(...items) {
    for (const it of items.flat(Infinity)) {
      if (it === null || it === undefined || it === false) continue;
      const n = (it && typeof it === 'object' && it.nodeType)
        ? it : { nodeType: 3, textContent: String(it), parentNode: this };
      n.parentNode = this;
      this.childNodes.push(n);
    }
  }
  removeChild(n) {
    const i = this.childNodes.indexOf(n);
    if (i >= 0) this.childNodes.splice(i, 1);
    n.parentNode = null;
    return n;
  }
  replaceChild(n, old) {
    const i = this.childNodes.indexOf(old);
    if (i < 0) return this.append(n);
    this.childNodes[i] = n; n.parentNode = this; old.parentNode = null;
    return old;
  }
  replaceWith(n) { if (this.parentNode) this.parentNode.replaceChild(n, this); }
  replaceChildren(...items) { this.childNodes = []; this.append(...items); }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  dispatch(t, ev = {}) {
    const e = { preventDefault() {}, stopPropagation() { this._stopped = true; }, target: this, ...ev };
    let node = this;
    while (node && !e._stopped) {
      for (const f of (node.listeners[t] || [])) f(e);
      node = node.parentNode;
    }
  }
  getContext() {
    return { clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
             getByteTimeDomainData(a) { a.fill(128); } };
  }
  click() { this.dispatch('click'); }
  getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  walk(out = []) { out.push(this); for (const c of this.childNodes) if (c && c.nodeType === 1) c.walk(out); return out; }
  querySelectorAll(sel) {
    const parts = sel.split(',').map((s) => s.trim());
    return this.walk().filter((n) => n !== this && parts.some((p) => {
      const cls = p.startsWith('.') ? p.slice(1) : null;
      return (cls && (n.className || '').split(/\s+/).includes(cls)) || n.tagName === p.toUpperCase();
    }));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  get text() {
    return this.textContent || (this.childNodes || []).map(
      (c) => c && c.nodeType === 1 ? c.text : String((c && c.textContent) || '')
    ).join('');
  }
}
class FakeInput extends FakeNode {}
class FakeSelect extends FakeNode {}
class FakeTextArea extends FakeNode {}

const docListeners = {};
const document = {
  _roots: [],
  createElement(tag) {
    const t = String(tag).toLowerCase();
    if (t === 'input') return new FakeInput(t);
    if (t === 'select') return new FakeSelect(t);
    if (t === 'textarea') return new FakeTextArea(t);
    return new FakeNode(t);
  },
  createTextNode(text) { return Object.assign(Object.create(FakeNode.prototype), { nodeType: 3, textContent: String(text) }); },
  getElementById() { return null; },
  querySelectorAll(sel) { return this._roots.flatMap((r) => r.querySelectorAll(sel)); },
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  documentElement: { style: { setProperty(k, v) { this[k] = v; } } },
  addEventListener(t, f) { (docListeners[t] ||= []).push(f); },
  removeEventListener(t, f) {
    const list = docListeners[t] || [];
    const i = list.indexOf(f);
    if (i >= 0) list.splice(i, 1);
  },
  dispatch(t, ev = {}) {
    for (const f of [...(docListeners[t] || [])]) f({ preventDefault() {}, ...ev });
  },
  body: null,
};
document.body = new FakeNode('body');
document._roots.push(document.body);
const window = { innerWidth: 1400, addEventListener() {} };
const location = { origin: 'https://studio.test' };
const navigator = {};
const sessionStorage = { getItem: () => '', setItem() {}, removeItem() {} };
const createdUrls = [];
const revokedUrls = [];
const URLStub = {
  createObjectURL() { const u = `blob:test-${createdUrls.length + 1}`; createdUrls.push(u); return u; },
  revokeObjectURL(u) { revokedUrls.push(u); },
};

const clean = src.replace(/\nconst standaloneRoot = document\.getElementById\('studio-root'\);[\s\S]*$/, '\n')
                .replace(/^export /gm, '');
const mod = new Function(
  'document', 'window', 'location', 'navigator', 'sessionStorage', 'URL',
  'Node', 'HTMLInputElement', 'HTMLSelectElement', 'HTMLTextAreaElement',
  'MediaRecorder', 'requestAnimationFrame', 'cancelAnimationFrame',
  clean + '\nreturn { BUILDERS, CAP_META, StudioApp };',
)(document, window, location, navigator, sessionStorage, URLStub,
  FakeNode, FakeInput, FakeSelect, FakeTextArea, undefined, () => 1, () => {});

const g = (tag) => ({ summary: `LIVE ${tag}`, when_to_use: 'w', limitations: 'l', speed_hint: 's', tips: ['t'] });
const kSchema = Object.fromEntries(['stt', 'tts', 'ocr', 'image', 'detect', 'pdf', 'video', 'nobg']
  .map((s) => [s, { guidance: g(s) }]));
kSchema.stt = { ...kSchema.stt, engines: ['hex'], models: [{ id: 'orukeet', label: 'Orukeet' }],
                default_model: 'orukeet', languages: ['auto', 'en', 'fr'] };
kSchema.pdf = { ...kSchema.pdf, extract_modes: ['fast', 'ocr', 'rich'] };
kSchema.video = { ...kSchema.video, asr_engines: ['auto', 'hex', 'docling_whisper'],
                  default_asr_engine: 'hex', asr_models: ['whisper_turbo'], default_asr_model: 'whisper_turbo',
                  sampling_modes: ['scene', 'fixed'], ocr_keyframes: true };
const schema = {
  backends: {
    'k-ais': { enabled: true, status: 'up', schema: kSchema, options: {},
               tools: { stt: { hex: { available: true } }, ocr: { tesseract: { available: true } } } },
    web: { enabled: true, status: 'up', schema: { search: { fields: {} } }, options: {} },
  },
};

const hasClass = (n, c) => typeof n.className === 'string' && n.className.split(/\s+/).includes(c);
const subButton = (root, t) => root.walk().find((n) => hasClass(n, 'st-subtab') && n.text === t);
const byText = (root, t) => root.walk().find((n) => n.tagName === 'BUTTON' && n.text === t);
const settle = () => new Promise((r) => realSetTimeout(r, 40));

function okResponse(payload, init = {}) {
  const body = JSON.stringify(payload);
  return Promise.resolve({
    ok: true, status: 200, statusText: 'OK',
    headers: { forEach(fn) { fn('application/json', 'content-type'); } },
    text: async () => body, json: async () => payload,
    ...init,
  });
}
function binaryResponse(contentType) {
  const data = new TextEncoder().encode('BINARY-PAYLOAD');
  return Promise.resolve({
    ok: true, status: 200, statusText: 'OK',
    headers: { forEach(fn) { fn(contentType, 'content-type'); } },
    arrayBuffer: async () => data.buffer,
  });
}
const getBody = (init) => {
  if (!init.body) return {};
  if (typeof FormData !== 'undefined' && init.body instanceof FormData) return Object.fromEntries(init.body.entries());
  return typeof init.body === 'string' ? JSON.parse(init.body) : {};
};

const keyframes = [
  { index: 1, filename: 'keyframe_0001.png', url: '/jobs/job-kf/keyframes/keyframe_0001.png', ocr_text: 'Slide one', size_bytes: 4096 },
  { index: 2, filename: 'keyframe_0002.png', url: '/jobs/job-kf/keyframes/keyframe_0002.png', ocr_text: '', size_bytes: 2048 },
];
const result = {
  markdown: '# Digest', transcript: 'Hello world', asr_engine: 'hex',
  keyframe_count: 2, keyframes, archive_url: '/jobs/job-kf/archive',
};
const legacyResult = { ...result };
delete legacyResult.keyframes;
const jobWithKeyframes = { job_id: 'job-kf', status: 'completed', result };
const jobLegacy = { job_id: 'job-kf', status: 'completed', result: legacyResult };
let legacyMode = false;
const calls = [];
global.fetch = async (url, init = {}) => {
  const body = getBody(init);
  calls.push({ url, init, body });
  const p = body.path || url;
  if (p === '/k-ais/video/digest' && (init.method || 'GET') === 'POST') {
    return okResponse({ job_id: 'job-kf', status: 'queued' }, { status: 202 });
  }
  if (p === '/k-ais/jobs/job-kf') return okResponse(legacyMode ? jobLegacy : jobWithKeyframes);
  if (p.includes('/keyframes/')) return binaryResponse('image/png');
  if (p === '/k-ais/jobs/job-kf/archive' || p.endsWith('/archive')) return binaryResponse('application/zip');
  return okResponse({});
};

const root = new FakeNode('div');
document._roots.push(root);
const app = new mod.StudioApp(root, { mode: 'admin', csrf: 'csrf-xyz' });
app.state.schema = schema;
app.mount();
app.state.capability = 'documents';
app.renderHuman();
const docPane = root.querySelector('.st-human');
subButton(docPane, 'Video Digest').click();
const videoInput = docPane.walk().find((n) => n.tagName === 'INPUT' &&
  n.attributes.type === 'file' && (n.attributes.accept || '').includes('video'));
videoInput.dispatch('change', { target: { files: [new File([new Uint8Array([1, 2, 3])], 'clip.mp4', { type: 'video/mp4' })] } });

// 1) Admin Execute mode: keyframe images + archive through /api/admin/studio/execute.
const adminStart = calls.length;
const adminCreatedStart = createdUrls.length;
await app.run();
await settle();
const adminCalls = calls.slice(adminStart);
const adminPaths = adminCalls.map((c) => c.body.path || c.url);
const adminUrls = adminCalls.map((c) => c.url);
const thumbs = docPane.querySelectorAll('.st-kf-thumb');
const cards = docPane.querySelectorAll('.st-kf-card');
const blobImgs = docPane.querySelectorAll('img').filter((n) => String(n.src || '').startsWith('blob:'));
const adminCreated = createdUrls.slice(adminCreatedStart);
const admin = {
  allEnvelope: adminUrls.length > 0 && adminUrls.every((u) => u === '/api/admin/studio/execute'),
  paths: adminPaths,
  strips: docPane.querySelectorAll('.st-kf-strip').length,
  thumbs: thumbs.length,
  cards: cards.length,
  blobImgs: blobImgs.length,
  blobSrcs: blobImgs.map((n) => n.src),
  metaTexts: docPane.querySelectorAll('.st-kf-meta-text').map((n) => n.text),
  ocrTexts: docPane.querySelectorAll('.st-kf-card-ocr').map((n) => n.text),
  badges: docPane.querySelectorAll('.st-badge').map((n) => n.text),
  paneText: docPane.text,
  rawMdDetails: docPane.querySelectorAll('.st-kf-raw-md').length,
  rawMdOpen: docPane.querySelectorAll('.st-kf-raw-md').some((n) => 'open' in n.attributes),
  rawMdSummary: docPane.querySelectorAll('.st-kf-raw-md').map((n) => n.querySelector('summary').text),
  rawMdCopy: docPane.querySelectorAll('.st-kf-raw-md-copy').map((n) => n.text),
  rawMdBody: docPane.querySelectorAll('.st-kf-raw-md-body').map((n) => n.text),
  openDigestTitles: docPane.querySelectorAll('.st-card-title').filter((n) => n.text === 'Digest Markdown').length,
  createdUrls: adminCreated.length,
  trackedUrls: app.keyframeObjectUrls.length,
};

// 2) Filmstrip selection + lightbox navigation/zoom/Escape cleanup.
thumbs[1].click();
const afterSecond = {
  firstThumb: hasClass(thumbs[0], 'active'), secondThumb: hasClass(thumbs[1], 'active'),
  firstCard: hasClass(cards[0], 'active'), secondCard: hasClass(cards[1], 'active'),
};
thumbs[0].click();
const afterFirst = {
  firstThumb: hasClass(thumbs[0], 'active'), secondThumb: hasClass(thumbs[1], 'active'),
  firstCard: hasClass(cards[0], 'active'), secondCard: hasClass(cards[1], 'active'),
};
const keydownBase = (docListeners.keydown || []).length;
docPane.querySelectorAll('.st-kf-media')[0].click();
const lightboxEl = () => document.body.querySelectorAll('.st-kf-lightbox')[0] || null;
const overlay = lightboxEl();
const counterEl = overlay && overlay.querySelector('.st-kf-lb-counter');
const counterInitial = counterEl ? counterEl.text : '';
const zoomBtn = overlay && overlay.walk().find((n) => n.tagName === 'BUTTON' && n.text === '1x');
if (zoomBtn) zoomBtn.click();
const zoomText = zoomBtn ? zoomBtn.text : '';
document.dispatch('keydown', { key: 'ArrowRight' });
const counterAfterRight = counterEl ? counterEl.text : '';
const keydownAfterOpen = (docListeners.keydown || []).length;
document.dispatch('keydown', { key: 'Escape' });
const lightbox = {
  opened: !!overlay,
  counterInitial,
  counterAfterRight,
  zoomText,
  closed: !lightboxEl() && app.keyframeLightboxClose === null,
  keydownBase,
  keydownAfterOpen,
  keydownAfterEscape: (docListeners.keydown || []).length,
};

// 2b) Clicking a keyframe card image or its expand affordance opens the lightbox.
const kfImgs = docPane.querySelectorAll('.st-kf-img');
const kfExpanders = docPane.querySelectorAll('.st-kf-expand');
kfImgs[1].click();
const imgLightboxCounter = (lightboxEl() && lightboxEl().querySelector('.st-kf-lb-counter') || {}).text || '';
document.dispatch('keydown', { key: 'Escape' });
kfExpanders[0].click();
const expandLightboxCounter = (lightboxEl() && lightboxEl().querySelector('.st-kf-lb-counter') || {}).text || '';
document.dispatch('keydown', { key: 'Escape' });
const clickToLightbox = {
  imgs: kfImgs.length,
  expanders: kfExpanders.length,
  imgLightboxCounter,
  expandLightboxCounter,
  closed: !lightboxEl() && app.keyframeLightboxClose === null,
};

// 3) Explicit revocation + revocation on capability switch.
const revokedBefore = revokedUrls.length;
app.revokeKeyframeUrls();
const explicitRevoke = {
  created: adminCreated.length,
  revoked: revokedUrls.length - revokedBefore,
  allRevoked: adminCreated.every((u) => revokedUrls.includes(u)),
  remaining: app.keyframeObjectUrls.length,
};
const beforeSwitchRun = createdUrls.length;
await app.run();
await settle();
const switchUrls = createdUrls.slice(beforeSwitchRun);
const capButton = root.querySelector('.st-rail').walk().find((n) =>
  n.tagName === 'BUTTON' && hasClass(n, 'st-cap') && n.text.includes('AI Detectors'));
capButton.click();
const capSwitchRevoke = {
  created: switchUrls.length,
  allRevoked: switchUrls.length > 0 && switchUrls.every((u) => revokedUrls.includes(u)),
  remaining: app.keyframeObjectUrls.length,
};

// 4) Bearer token mode: direct keyframe URLs with Authorization header.
app.state.capability = 'documents';
app.renderHuman();
const simPane = root.querySelector('.st-human');
subButton(simPane, 'Video Digest').click();
const simInput = simPane.walk().find((n) => n.tagName === 'INPUT' &&
  n.attributes.type === 'file' && (n.attributes.accept || '').includes('video'));
simInput.dispatch('change', { target: { files: [new File([new Uint8Array([1, 2, 3])], 'clip.mp4', { type: 'video/mp4' })] } });
app.state.simulation = true;
app.token = 'sk-ai-test-token';
const tokenStart = calls.length;
const tokenCreatedStart = createdUrls.length;
await app.run();
await settle();
const tokenCalls = calls.slice(tokenStart);
const tokenKf = tokenCalls.filter((c) => (c.body.path || c.url).includes('/keyframes/'));
const token = {
  urls: tokenKf.map((c) => c.url),
  methods: tokenKf.map((c) => c.init.method || 'GET'),
  auth: tokenKf.map((c) => (c.init.headers || {}).Authorization || ''),
  thumbs: simPane.querySelectorAll('.st-kf-thumb').length,
  cards: simPane.querySelectorAll('.st-kf-card').length,
  blobImgs: simPane.querySelectorAll('img').filter((n) => String(n.src || '').startsWith('blob:')).length,
  createdUrls: createdUrls.length - tokenCreatedStart,
  trackedUrls: app.keyframeObjectUrls.length,
};

// 5) Legacy fallback: no result.keyframes -> no keyframe fetches or strip.
legacyMode = true;
const legacyStart = calls.length;
await app.run();
await settle();
const legacyCalls = calls.slice(legacyStart);
const legacy = {
  strips: simPane.querySelectorAll('.st-kf-strip').length,
  thumbs: simPane.querySelectorAll('.st-kf-thumb').length,
  cards: simPane.querySelectorAll('.st-kf-card').length,
  keyframeFetches: legacyCalls.filter((c) => (c.body.path || c.url).includes('/keyframes/')).length,
  archiveFetches: legacyCalls.filter((c) => (c.body.path || c.url).includes('/archive')).length,
  completedBadge: simPane.querySelectorAll('.st-badge').some((n) => n.text === 'COMPLETED'),
  zipButton: !!byText(simPane, '↓ Download keyframes ZIP'),
  rawMdDetails: simPane.querySelectorAll('.st-kf-raw-md').length,
  openMarkdownCards: simPane.querySelectorAll('.st-md').length,
};

console.log(JSON.stringify({
  admin, afterSecond, afterFirst, lightbox, clickToLightbox, explicitRevoke, capSwitchRevoke, token, legacy,
}));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_studio_js_keyframe_viewer_admin_and_token_modes():
    """Keyframe digest renders real blob images + OCR + lightbox, revokes URLs, and falls back cleanly."""
    out = subprocess.run(
        ["node", "-e", _NODE_KEYFRAME_HARNESS, "--", str(ROOT / "www" / "studio.js")],
        capture_output=True, text=True, check=True,
    )
    d = json.loads(out.stdout)
    admin = d["admin"]

    # Admin Execute envelope for every fetch, including both keyframes and archive.
    assert admin["allEnvelope"]
    paths = admin["paths"]
    assert "/k-ais/video/digest" in paths
    assert "/k-ais/jobs/job-kf" in paths
    assert "/k-ais/jobs/job-kf/keyframes/keyframe_0001.png" in paths
    assert "/k-ais/jobs/job-kf/keyframes/keyframe_0002.png" in paths
    assert "/k-ais/jobs/job-kf/archive" in paths

    # Filmstrip + interleaved OCR cards with real blob: <img> elements.
    assert admin["strips"] == 1
    assert admin["thumbs"] == 2
    assert admin["cards"] == 2
    assert admin["blobImgs"] == 4  # 2 thumbs + 2 cards share one object URL per frame
    assert all(src.startswith("blob:") for src in admin["blobSrcs"])
    assert len(set(admin["blobSrcs"])) == 2
    assert admin["metaTexts"] == [
        "#1 · keyframe_0001.png · 4.0 KB",
        "#2 · keyframe_0002.png · 2.0 KB",
    ]
    assert "Slide one" in admin["ocrTexts"][0]
    assert "No text detected in this frame" in admin["ocrTexts"][1]
    assert "COMPLETED" in admin["badges"]
    assert "2 KEYFRAMES" in admin["badges"]
    assert "ASR hex" in admin["badges"]
    for expected in ("↓ Download keyframes ZIP", "Hello world", "ASR transcript", "Raw Digest Markdown", "Copy Markdown"):
        assert expected in admin["paneText"]

    # Digest Markdown is collapsed by default behind Raw Digest Markdown + subtle copy button.
    assert admin["rawMdDetails"] == 1
    assert admin["rawMdOpen"] is False
    assert admin["rawMdSummary"] == ["Raw Digest MarkdownCopy Markdown"]
    assert admin["rawMdCopy"] == ["Copy Markdown"]
    assert admin["rawMdBody"] == ["Digest"]
    assert admin["openDigestTitles"] == 0

    # Object URLs created and tracked by the app.
    assert admin["createdUrls"] >= 2
    assert admin["trackedUrls"] >= 2

    # Filmstrip selection propagates active to thumb and card.
    assert d["afterSecond"] == {
        "firstThumb": False, "secondThumb": True,
        "firstCard": False, "secondCard": True,
    }
    assert d["afterFirst"] == {
        "firstThumb": True, "secondThumb": False,
        "firstCard": True, "secondCard": False,
    }

    # Lightbox navigation, zoom, and Escape listener cleanup.
    lb = d["lightbox"]
    assert lb["opened"]
    assert lb["counterInitial"] == "1 / 2"
    assert lb["counterAfterRight"] == "2 / 2"
    assert lb["zoomText"] == "2x"
    assert lb["closed"]
    assert lb["keydownAfterOpen"] == lb["keydownBase"] + 1
    assert lb["keydownAfterEscape"] == lb["keydownBase"]

    # Both the card image and its expand button open the fullscreen Lightbox cleanly.
    ctl = d["clickToLightbox"]
    assert ctl["imgs"] == 2 and ctl["expanders"] == 2
    assert ctl["imgLightboxCounter"] == "2 / 2"
    assert ctl["expandLightboxCounter"] == "1 / 2"
    assert ctl["closed"]

    # Explicit revocation + capability switch revocation.
    assert d["explicitRevoke"]["created"] >= 2
    assert d["explicitRevoke"]["revoked"] == d["explicitRevoke"]["created"]
    assert d["explicitRevoke"]["allRevoked"]
    assert d["explicitRevoke"]["remaining"] == 0
    assert d["capSwitchRevoke"]["created"] >= 2
    assert d["capSwitchRevoke"]["allRevoked"]
    assert d["capSwitchRevoke"]["remaining"] == 0

    # Bearer token mode hits keyframe paths directly with Authorization header.
    token = d["token"]
    assert token["urls"] == [
        "/k-ais/jobs/job-kf/keyframes/keyframe_0001.png",
        "/k-ais/jobs/job-kf/keyframes/keyframe_0002.png",
    ]
    assert token["methods"] == ["GET", "GET"]
    assert token["auth"] == ["Bearer sk-ai-test-token", "Bearer sk-ai-test-token"]
    assert token["thumbs"] == 2 and token["cards"] == 2 and token["blobImgs"] >= 4
    assert token["createdUrls"] >= 2 and token["trackedUrls"] >= 2

    # Legacy fallback: completed job without keyframes does not fetch keyframe images.
    legacy = d["legacy"]
    assert legacy["strips"] == 0 and legacy["thumbs"] == 0 and legacy["cards"] == 0
    assert legacy["keyframeFetches"] == 0
    assert legacy["archiveFetches"] == 1
    assert legacy["completedBadge"]
    assert legacy["zipButton"]
    assert legacy["rawMdDetails"] == 0
    assert legacy["openMarkdownCards"] == 1


# ------------------------------- System-1 question type / preset regression (Node)

# Executes the real buildSystemOne() from www/studio.js against the shared DOM
# shim, so every dropdown option, quick-intent preset and emitted Ollaya
# /v1/systemone payload is verified from the shipped JavaScript.
_NODE_SYSTEMONE_HARNESS = (
    "const fs = require('fs');\n"
    "const src = fs.readFileSync(process.argv[1], 'utf8');\n"
    "function slice(startMarker, endMarker) {\n"
    "  const a = src.indexOf(startMarker);\n"
    "  const b = src.indexOf(endMarker, a + 1);\n"
    "  if (a < 0 || b < 0) throw new Error('Marker not found: ' + startMarker + ' / ' + endMarker);\n"
    "  return src.slice(a, b);\n"
    "}\n"
    "const helpers = slice('const ADMIN_CONTROL_FIELDS', 'function parseSSE(');\n"
    "const systemone = slice('function buildSystemOne(app) {', 'function buildAudioId(app) {');\n"
    + "class FakeText {"
    + _NODE_VISION_HARNESS.split("class FakeText {", 1)[1].split(
        "const app = JSON.parse(process.argv[2]);", 1
    )[0]
    + r"""
Object.defineProperty(FakeNode.prototype, 'selectedOptions', { get() { return [{ title: '' }]; } });
const ALLOWED = ['noul', 'score', 'choice'];
const app = {
  schema: { backends: {
    ollaya: { default_model: 'largha:latest', guidance: { summary: 'System-1 guidance' } },
    colibri: { default_model: 'bonsai-4b' },
  } },
};
app.modelsFor = (name) => (name === 'ollaya' ? [{ id: 'largha:latest' }] : [{ id: 'bonsai-4b' }]);
app.backend = (name) => app.schema.backends[name] || {};
app.refreshInspector = () => {};
const factory = new Function('app', helpers + '\n' + systemone + '\nreturn buildSystemOne(app);');
const inst = factory(app);
const all = () => inst.node.all();
const byText = (label) => all().find((n) => n.tagName === 'BUTTON' && n.text === label);
const options = (sel) => sel.all().filter((n) => n.tagName === 'OPTION').map((o) => [o.attrs.value, o.text]);
const typeSelects = () => all().filter((n) => n.tagName === 'SELECT' && options(n).some(([v]) => ALLOWED.includes(v)));
const validate = (preview) => {
  if (preview.method !== 'POST' || preview.path !== '/ollaya/v1/systemone') {
    throw new Error('Unexpected System-1 request: ' + JSON.stringify(preview));
  }
  const questions = preview.body.questions;
  if (!questions || !Object.keys(questions).length) throw new Error('Empty questions');
  for (const [key, q] of Object.entries(questions)) {
    if (!ALLOWED.includes(q.type)) {
      throw new Error('Invalid Ollaya question type for ' + key + ': ' + JSON.stringify(q));
    }
    if (q.type === 'choice') {
      if (!q.criteria || typeof q.criteria !== 'object' || Array.isArray(q.criteria) || !Object.keys(q.criteria).length) {
        throw new Error('choice requires a non-empty criteria object for ' + key + ': ' + JSON.stringify(q));
      }
      for (const [opt, desc] of Object.entries(q.criteria)) {
        if (!opt.trim() || typeof desc !== 'string' || !desc.trim()) {
          throw new Error('Invalid criteria for ' + key + ': ' + JSON.stringify(q));
        }
      }
      if ('instructions' in q) throw new Error('choice must not send instructions for ' + key);
    } else {
      if (typeof q.instructions !== 'string' || !q.instructions.trim()) {
        throw new Error(q.type + ' requires instructions for ' + key + ': ' + JSON.stringify(q));
      }
      if ('criteria' in q) throw new Error(q.type + ' must not send criteria for ' + key);
    }
  }
  return { path: preview.path, model: preview.body.model, state: preview.body.state, questions };
};

const out = {
  typeOptions: options(typeSelects()[0]),
  defaultPayload: validate(inst.preview()),
  presets: {},
};
for (const label of ['Refund Triage', 'Urgency / Spam', 'Intent']) {
  byText(label).emit('click');
  out.presets[label] = validate(inst.preview());
}
// Manual score row via the Type dropdown (third option).
byText('+ Add question').emit('click');
const selects = typeSelects();
const scoreSel = selects[selects.length - 1];
scoreSel.value = 'score';
scoreSel.emit('change');
const inputs = all().filter((n) => n.tagName === 'INPUT');
inputs[inputs.length - 3].value = 'urgency_score';
inputs[inputs.length - 2].value = 'How urgent is this message on a 0-1 scale?';
out.scorePayload = validate(inst.preview());
// Raw Editor legacy payloads must normalize to accepted Ollaya question types.
inst.applyRaw({
  state: 'Legacy raw payload',
  questions: {
    legacy_bool: { type: 'bool', instructions: 'Is this spam?' },
    legacy_enum: { type: 'enum', instructions: 'Which route?', criteria: { a: 'desc a', b: 'desc b' } },
    fresh_score: { type: 'score', instructions: 'Rate confidence' },
  },
});
out.rawNormalized = validate(inst.preview());
console.log(JSON.stringify(out));
"""
)


def test_studio_js_systemone_question_types_and_presets():
    """System-1 builder emits only Ollaya-valid noul/score/choice payloads (never bool)."""
    js = (ROOT / "www" / "studio.js").read_text(encoding="utf-8")
    assert "type: 'bool'" not in js
    out = subprocess.run(
        ["node", "-e", _NODE_SYSTEMONE_HARNESS, "--", str(ROOT / "www" / "studio.js")],
        capture_output=True, text=True, check=True,
    )
    d = json.loads(out.stdout)

    assert [v for v, _ in d["typeOptions"]] == ["noul", "score", "choice"]
    assert d["defaultPayload"]["path"] == "/ollaya/v1/systemone"
    assert d["defaultPayload"]["model"] == "largha:latest"
    assert d["defaultPayload"]["questions"]["wants_refund"] == {
        "type": "noul", "instructions": "Does the customer ask for their money back?",
    }

    presets = d["presets"]
    assert set(presets) == {"Refund Triage", "Urgency / Spam", "Intent"}
    assert presets["Refund Triage"]["questions"] == {
        "wants_refund": {"type": "noul", "instructions": "Does the customer ask for their money back?"},
        "duplicate_charge": {"type": "noul", "instructions": "Does the customer report being charged more than once?"},
        "route": {"type": "choice", "criteria": {
            "refund": "Which handling route fits best? (refund)",
            "review": "Which handling route fits best? (review)",
            "escalate": "Which handling route fits best? (escalate)",
        }},
    }
    assert presets["Urgency / Spam"]["questions"] == {
        "urgent": {"type": "noul", "instructions": "Does this require immediate attention?"},
        "spam": {"type": "noul", "instructions": "Is this unsolicited promotional content?"},
    }
    assert presets["Intent"]["questions"] == {
        "intent": {"type": "choice", "criteria": {
            "question": "What is the primary intent? (question)",
            "complaint": "What is the primary intent? (complaint)",
            "purchase": "What is the primary intent? (purchase)",
            "other": "What is the primary intent? (other)",
        }},
    }
    assert d["scorePayload"]["questions"]["urgency_score"] == {
        "type": "score", "instructions": "How urgent is this message on a 0-1 scale?",
    }
    assert d["rawNormalized"]["questions"]["legacy_bool"]["type"] == "noul"
    assert d["rawNormalized"]["questions"]["legacy_enum"]["type"] == "choice"
    assert set(d["rawNormalized"]["questions"]["legacy_enum"]["criteria"]) == {"a", "b"}
    assert d["rawNormalized"]["questions"]["fresh_score"]["type"] == "score"

