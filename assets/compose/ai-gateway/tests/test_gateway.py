"""AI Gateway v2 test suite.

Covers zero default tokens, admin login/CSRF/lockout, user & token creation with
one-time reveal, block/revoke enforcement, scope & model enforcement, rate
limiting, audit logs and zero-buffering SSE proxying.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Avoid bootstrapping container-only /app and /data paths during module import.
os.environ.setdefault("AI_GATEWAY_CONFIG", str(ROOT / "config.yaml"))
os.environ.setdefault("AI_GATEWAY_DB_PATH", str(Path(tempfile.gettempdir()) / "ai_gateway_import.db"))

from app.auth import hash_password, verify_password, verify_username  # noqa: E402
from app.main import create_app  # noqa: E402

ADMIN_PASSWORD = "correct-horse-battery-staple"
SESSION_SECRET = "test-session-secret-with-at-least-32-chars"


class UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    MODELS = ["model-alpha", "model-beta"]
    CAPABILITIES = ["chat", "vision"]

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, content_type: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Client may have timed out / failed over while we were responding.
            pass

    def do_GET(self):
        if self.path == "/health":
            self._send(200, b'{"status":"ok"}')
        elif self.path == "/v1/models":
            self._send(200, json.dumps({
                "path": self.path, "method": "GET", "object": "list",
                "data": [{"id": m, "object": "model"} for m in self.MODELS],
            }).encode())
        elif self.path == "/capabilities":
            self._send(200, json.dumps({
                "path": self.path, "method": "GET", "status": "ok",
                "capabilities": list(self.CAPABILITIES),
            }).encode())
        elif self.path.startswith("/sse"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i in range(3):
                chunk = f"data: chunk-{i}\n\n".encode()
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
                time.sleep(0.01)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        else:
            self._send(200, json.dumps({"path": self.path, "method": "GET"}).encode())

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"raw": raw.decode("utf-8", "replace")}
        self._send(200, json.dumps({
            "path": self.path, "method": "POST",
            "model": payload.get("model") if isinstance(payload, dict) else None,
            "received_headers": {k.lower(): v for k, v in self.headers.items()},
        }).encode())


class ErrorUpstreamHandler(UpstreamHandler):
    """Always returns 503 — exercises HTTP-status-driven failover."""

    def do_GET(self):
        self._send(503, b'{"detail":"temporarily unavailable"}')

    def do_POST(self):
        self._send(503, b'{"detail":"temporarily unavailable"}')


class SlowUpstreamHandler(UpstreamHandler):
    """Delays responses beyond a short configured read timeout."""

    def do_GET(self):
        time.sleep(1.8)
        try:
            super().do_GET()
        except OSError:
            pass


class TaggedUpstreamHandler(UpstreamHandler):
    """Distinct model catalog + LiteLLM /v1/model/info (optional) + backend tag."""

    BACKEND = "generic"
    MODEL_INFO: list[dict] | None = None

    def do_GET(self):
        if self.path == "/v1/models":
            self._send(200, json.dumps({
                "object": "list",
                "data": [{"id": m, "object": "model"} for m in self.MODELS],
            }).encode())
        elif self.path == "/v1/model/info":
            if self.MODEL_INFO is None:
                self._send(404, b'{"detail":"Not Found"}')
            else:
                self._send(200, json.dumps({"object": "list", "data": self.MODEL_INFO}).encode())
        else:
            super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {}
        self._send(200, json.dumps({
            "path": self.path, "method": "POST", "backend": self.BACKEND,
            "model": payload.get("model") if isinstance(payload, dict) else None,
            "host": self.headers.get("Host", ""),
        }).encode())


class HostStrictHandler(BaseHTTPRequestHandler):
    """Requires an exact Host on health/models; optional forced /health status."""

    protocol_version = "HTTP/1.1"
    REQUIRE_HOST = "localhost"
    HEALTH_STATUS = 200

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if self.path == "/health":
            code = self.HEALTH_STATUS if host == self.REQUIRE_HOST else 403
            self._send(code, json.dumps({"host": host, "status": code}).encode())
        elif self.path == "/v1/models":
            if host != self.REQUIRE_HOST:
                self._send(403, json.dumps({"detail": "bad Host"}).encode())
            else:
                self._send(200, json.dumps({
                    "object": "list", "data": [{"id": "host-model", "object": "model"}],
                }).encode())
        else:
            self._send(404, b'{"detail":"Not Found"}')


@pytest.fixture
def host_strict_upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), HostStrictHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def fixed_health_upstream_factory():
    servers = []

    def make(status: int) -> str:
        class Handler(HostStrictHandler):
            def do_GET(self):
                if self.path == "/health":
                    self._send(status, json.dumps({"status": status}).encode())
                else:
                    super().do_GET()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_port}"

    try:
        yield make
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


@pytest.fixture(scope="session")
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture(scope="session")
def error_upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), ErrorUpstreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture(scope="session")
def slow_upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowUpstreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def dead_upstream():
    """An ephemeral port that is closed immediately (guaranteed connect error)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    port = server.server_port
    server.server_close()
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    return f"http://127.0.0.1:{port}"


ADMIN_USERNAME = "operator"


def _isolated_app(tmp_path, monkeypatch, upstream, *, config_path=None, db_name="isolated.db", **env):
    """Create a fresh app with explicit env/config overrides (no shared state)."""
    monkeypatch.setenv("AI_GATEWAY_DB_PATH", str(tmp_path / db_name))
    monkeypatch.setenv("AI_GATEWAY_CONFIG", str(config_path or (ROOT / "config.yaml")))
    monkeypatch.setenv("AI_GATEWAY_WWW_DIR", str(ROOT / "www"))
    monkeypatch.setenv("AI_GATEWAY_ADMIN_PASSWORD_HASH", hash_password(ADMIN_PASSWORD, iterations=1000))
    monkeypatch.setenv("AI_GATEWAY_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("OPENVINO_ENABLED", "true")
    monkeypatch.setenv("OPENVINO_UPSTREAM_URL", upstream)
    monkeypatch.setenv("AI_GATEWAY_IP_RPM", "1000")
    monkeypatch.setenv("AI_GATEWAY_IP_BURST", "1000")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return create_app()


@pytest.fixture
def gw(tmp_path, monkeypatch, upstream):
    monkeypatch.setenv("AI_GATEWAY_DB_PATH", str(tmp_path / "ai_gateway.db"))
    monkeypatch.setenv("AI_GATEWAY_CONFIG", str(ROOT / "config.yaml"))
    monkeypatch.setenv("AI_GATEWAY_WWW_DIR", str(ROOT / "www"))
    monkeypatch.setenv("AI_GATEWAY_ADMIN_PASSWORD_HASH", hash_password(ADMIN_PASSWORD, iterations=1000))
    monkeypatch.setenv("AI_GATEWAY_ADMIN_USERNAME", ADMIN_USERNAME)
    monkeypatch.setenv("AI_GATEWAY_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("AI_GATEWAY_LOCKOUT_ENABLED", "false")
    monkeypatch.setenv("OPENVINO_ENABLED", "true")
    monkeypatch.setenv("OPENVINO_UPSTREAM_URL", upstream)
    monkeypatch.setenv("COLIBRI_ENABLED", "true")
    monkeypatch.setenv("COLIBRI_UPSTREAM_URL", upstream)
    monkeypatch.setenv("QMD_ENABLED", "true")
    monkeypatch.setenv("QMD_UPSTREAM_URL", upstream)
    monkeypatch.setenv("AI_GATEWAY_IP_RPM", "1000")
    monkeypatch.setenv("AI_GATEWAY_IP_BURST", "1000")
    monkeypatch.setenv("AI_GATEWAY_TOKEN_RPM", "1000")
    monkeypatch.setenv("AI_GATEWAY_TOKEN_BURST", "1000")
    monkeypatch.setenv("AI_GATEWAY_MAX_CONCURRENCY", "8")

    app = create_app()
    # https:// base_url ensures Secure admin cookies are sent back by httpx.
    with TestClient(app, base_url="https://testserver") as client:
        yield SimpleNamespace(client=client, app=app, gw=app.state.gw, db=app.state.gw.db)


def login(client: TestClient, ip: str = "10.0.0.1", password: str = ADMIN_PASSWORD, username: str = ADMIN_USERNAME):
    resp = client.post(
        "/api/admin/login",
        json={"username": username, "password": password},
        headers={"X-Forwarded-For": ip},
    )
    assert resp.status_code == 200, resp.text
    return {"X-CSRF-Token": resp.json()["csrf"], "X-Forwarded-For": ip}


def create_user(client: TestClient, headers: dict, name: str = "agent", **extra):
    resp = client.post("/api/admin/users", json={"name": name, **extra}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_token(client: TestClient, headers: dict, user_id: int, **extra):
    payload = {"user_id": user_id, "label": "test-token", "scopes": ["*"], **extra}
    resp = client.post("/api/admin/tokens", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def auth_header(raw_token: str) -> dict:
    return {"Authorization": f"Bearer {raw_token}", "X-Forwarded-For": "203.0.113.1"}


# -------------------------------------------------------------- core schema

def test_zero_default_tokens_and_schema(gw):
    client = gw.client
    assert client.get("/health").json() == {"status": "ok"}
    ready = client.get("/ready").json()
    assert ready["status"] == "ready"
    assert ready["admin_configured"] is True

    with gw.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"users", "tokens", "audit_logs", "settings"} <= tables
        cols = {
            "users": {"id", "name", "note", "status", "rpm_limit", "burst_limit", "concurrency_limit", "created_at"},
            "tokens": {"id", "user_id", "label", "prefix", "token_hash", "scopes_json", "allowed_models_json",
                       "rpm_override", "burst_override", "expires_at", "status", "last_used_at", "request_count", "created_at"},
            "audit_logs": {"id", "ts", "client_ip", "user_id", "user_name", "token_prefix", "backend",
                           "model", "method", "path", "status", "latency_ms", "error"},
            "settings": {"key", "value"},
        }
        for table, expected in cols.items():
            actual = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert expected <= actual

    # No usable credentials on a fresh database.
    assert client.get("/services", headers=auth_header("anything")).status_code == 401
    assert client.get("/openvino/v1/models", headers=auth_header("anything")).status_code == 401
    assert client.get("/api/admin/me").status_code == 401


def test_password_hash_cli_and_verify(gw):
    h = hash_password("s3cret-pass", iterations=1000)
    assert h.startswith("pbkdf2_sha256:1000:")
    assert "$" not in h
    assert len(h.split(":")) == 4
    assert verify_password("s3cret-pass", h)
    assert not verify_password("wrong", h)
    assert not verify_password("s3cret-pass", "")

    # Legacy '$' pbkdf2_sha256 hashes remain accepted.
    legacy = h.replace(":", "$")
    assert "$" in legacy
    assert verify_password("s3cret-pass", legacy)
    assert not verify_password("wrong", legacy)

    # scrypt format compatibility (both ':' and legacy '$')
    import hashlib
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(b"scrypt-pass", salt=salt, n=1024, r=8, p=1, dklen=32)
    scrypt_hash = f"scrypt$1024$8$1${salt.hex()}${digest.hex()}"
    assert verify_password("scrypt-pass", scrypt_hash)
    assert verify_password("scrypt-pass", scrypt_hash.replace("$", ":"))
    assert not verify_password("nope", scrypt_hash)

    assert verify_username(ADMIN_USERNAME, ADMIN_USERNAME)
    assert not verify_username("admin", ADMIN_USERNAME)
    assert not verify_username("ünicode", ADMIN_USERNAME)

    proc = subprocess.run(
        [sys.executable, "-m", "app.hash_password", "cli-pass"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    cli_hash = proc.stdout.strip()
    assert cli_hash.startswith("pbkdf2_sha256:600000:")
    assert "$" not in cli_hash
    assert verify_password("cli-pass", cli_hash)
    assert not verify_password("other", cli_hash)


# ----------------------------------------------------- admin auth / CSRF

def test_admin_login_and_csrf(gw):
    client = gw.client
    for path in ("/api/admin/me", "/api/admin/overview", "/api/admin/users",
                 "/api/admin/tokens", "/api/admin/logs", "/api/admin/settings"):
        assert client.get(path).status_code == 401

    resp = client.post(
        "/api/admin/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        headers={"X-Forwarded-For": "198.51.100.11"},
    )
    assert resp.status_code == 200, resp.text
    csrf = resp.json()["csrf"]
    assert resp.json()["ok"] is True
    assert "ag_session" in resp.cookies
    assert "ag_csrf" in resp.cookies

    me = client.get("/api/admin/me", headers={"X-Forwarded-For": "198.51.100.11"})
    assert me.status_code == 200
    assert me.json()["csrf"] == csrf

    base_headers = {"X-Forwarded-For": "198.51.100.11"}
    # Missing or wrong CSRF on state-changing admin call -> 403.
    assert client.post("/api/admin/users", json={"name": "no-csrf"}, headers=base_headers).status_code == 403
    assert client.post(
        "/api/admin/users", json={"name": "bad-csrf"},
        headers={**base_headers, "X-CSRF-Token": "deadbeef"},
    ).status_code == 403
    saved_csrf_cookie = client.cookies.get("ag_csrf")
    client.cookies.set("ag_csrf", "wrong")
    try:
        assert client.post(
            "/api/admin/users", json={"name": "bad-cookie"},
            headers={**base_headers, "X-CSRF-Token": csrf},
        ).status_code == 403
    finally:
        client.cookies.set("ag_csrf", saved_csrf_cookie)

    ok_headers = {**base_headers, "X-CSRF-Token": csrf}
    created = client.post("/api/admin/users", json={"name": "csrf-ok"}, headers=ok_headers)
    assert created.status_code == 201, created.text
    assert client.post("/api/admin/logout", headers=ok_headers).status_code == 200
    assert client.get("/api/admin/me", headers=base_headers).status_code == 401

    # Verify signed cookie flags on a fresh login response via Set-Cookie headers.
    raw = client.post(
        "/api/admin/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        headers=base_headers,
    )
    assert raw.status_code == 200
    cookies = raw.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith("ag_session="))
    assert "httponly" in session_cookie.lower()
    assert "secure" in session_cookie.lower()
    assert "samesite=strict" in session_cookie.lower()
    assert "ag_csrf=" in "\n".join(cookies)


def test_username_honeypot_rejects_admin_and_accepts_configured(gw):
    client = gw.client
    ip = "198.51.100.20"
    # The UI pre-fills 'admin' as a honeypot: even with the right password it fails.
    for payload in (
        {"username": "admin", "password": ADMIN_PASSWORD},
        {"username": "", "password": ADMIN_PASSWORD},
        {"password": ADMIN_PASSWORD},
        {"username": ADMIN_USERNAME, "password": "wrong"},
    ):
        r = client.post("/api/admin/login", json=payload, headers={"X-Forwarded-For": ip})
        assert r.status_code == 401, r.text

    ok = client.post(
        "/api/admin/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        headers={"X-Forwarded-For": ip},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True


def test_admin_username_env_default_and_override(tmp_path, monkeypatch, upstream):
    monkeypatch.delenv("AI_GATEWAY_ADMIN_USERNAME", raising=False)
    default_app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="default-user.db",
        AI_GATEWAY_LOCKOUT_ENABLED="false",
    )
    assert default_app.state.gw.admin_username == "operator"

    custom_app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="custom-user.db",
        AI_GATEWAY_ADMIN_USERNAME="custom-operator",
        AI_GATEWAY_LOCKOUT_ENABLED="false",
    )
    assert custom_app.state.gw.admin_username == "custom-operator"
    with TestClient(custom_app, base_url="https://testserver") as client:
        for uname in ("admin", "operator", ""):
            r = client.post(
                "/api/admin/login",
                json={"username": uname, "password": ADMIN_PASSWORD},
                headers={"X-Forwarded-For": "198.51.100.22"},
            )
            assert r.status_code == 401, r.text
        ok = client.post(
            "/api/admin/login",
            json={"username": "custom-operator", "password": ADMIN_PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.22"},
        )
        assert ok.status_code == 200, ok.text


def test_lockout_disabled_by_default(gw):
    assert gw.gw.login_guard.enabled is False
    client = gw.client
    ip = "198.51.100.10"
    for _ in range(8):
        r = client.post(
            "/api/admin/login",
            json={"username": ADMIN_USERNAME, "password": "bad"},
            headers={"X-Forwarded-For": ip},
        )
        assert r.status_code == 401, r.text
    assert gw.gw.login_guard.lock_remaining(ip) == 0
    ok = client.post(
        "/api/admin/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        headers={"X-Forwarded-For": ip},
    )
    assert ok.status_code == 200, ok.text


def test_lockout_enabled_via_env(tmp_path, monkeypatch, upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="lockout-env.db",
        AI_GATEWAY_LOCKOUT_ENABLED="true",
        AI_GATEWAY_LOCKOUT_SECONDS="60",
        AI_GATEWAY_LOCKOUT_MAX_ATTEMPTS="3",
    )
    assert app.state.gw.login_guard.enabled is True
    with TestClient(app, base_url="https://testserver") as client:
        ip = "198.51.100.30"
        for i in range(3):
            r = client.post(
                "/api/admin/login",
                json={"username": ADMIN_USERNAME, "password": "bad"},
                headers={"X-Forwarded-For": ip},
            )
            assert r.status_code == (429 if i == 2 else 401), r.text
        locked = client.post(
            "/api/admin/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
            headers={"X-Forwarded-For": ip},
        )
        assert locked.status_code == 429
        assert int(locked.headers["Retry-After"]) >= 59
        # Lockout is per IP; another IP can still log in.
        other = client.post(
            "/api/admin/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.31"},
        )
        assert other.status_code == 200, other.text


def test_lockout_enabled_via_config_yaml(tmp_path, monkeypatch, upstream):
    cfg = tmp_path / "auth-config.yaml"
    cfg.write_text(
        "auth:\n"
        "  lockout_enabled: true\n"
        "  lockout_seconds: 42\n"
        "  lockout_max_attempts: 2\n"
        "limits:\n"
        "  ip_rpm: 1000\n"
        "  ip_burst: 1000\n",
        encoding="utf-8",
    )
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, config_path=cfg, db_name="lockout-cfg.db",
        AI_GATEWAY_LOCKOUT_ENABLED="false",
    )
    assert app.state.gw.login_guard.enabled is True
    assert app.state.gw.login_guard.lockout_sec == 42
    assert app.state.gw.login_guard.max_fails == 2
    with TestClient(app, base_url="https://testserver") as client:
        ip = "198.51.100.40"
        r = client.post(
            "/api/admin/login",
            json={"username": ADMIN_USERNAME, "password": "bad"},
            headers={"X-Forwarded-For": ip},
        )
        assert r.status_code == 401
        r = client.post(
            "/api/admin/login",
            json={"username": ADMIN_USERNAME, "password": "bad"},
            headers={"X-Forwarded-For": ip},
        )
        assert r.status_code == 429
        assert int(r.headers["Retry-After"]) >= 41


def test_ui_logo_favicon_and_canonical_login_wiring(gw):
    idx = (ROOT / "www" / "index.html").read_text(encoding="utf-8")
    assert 'rel="icon"' in idx and 'href="/static/logo.png"' in idx
    assert 'href="/static/login.css"' in idx
    js = (ROOT / "www" / "app.js").read_text(encoding="utf-8")
    assert "value: 'admin'" in js
    assert "body: { username: user.value, password: pass.value }" in js
    assert js.count("src: '/static/logo.png'") >= 1
    assert "class: 'k-login-theme-btn'" in js
    assert "class: 'k-login-footer', text: 'KπX'" in js
    assert "text: 'Username'" in js and "text: 'Password'" in js
    assert "Admin username" not in js and "Admin password" not in js
    login_css = (ROOT / "www" / "login.css").read_text(encoding="utf-8")
    assert ".k-login-theme-btn" in login_css and "top: 18px" in login_css and "right: 18px" in login_css
    assert ".k-login-footer" in login_css and "text-align: center" in login_css
    css = (ROOT / "www" / "style.css").read_text(encoding="utf-8")
    assert ".brand-mark" in css and "object-fit: contain" in css


# ------------------------------------------------ user/token lifecycle

def test_user_token_creation_and_one_time_reveal(gw):
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "service-a", note="agent", rpm_limit=100, burst_limit=50)
    assert user["status"] == "active"
    assert user["rpm_limit"] == 100

    tok = create_token(client, headers, user["id"], label="agent-key", allowed_models=["model-a"])
    raw = tok["token"]
    assert raw.startswith("sk-ai-")
    assert tok["one_time"] is True
    assert tok["prefix"] == raw[:12]
    assert "token_hash" not in tok

    # Plaintext never persisted; only SHA-256 hash + prefix.
    with gw.db.connect() as conn:
        row = conn.execute("SELECT token_hash, prefix FROM tokens WHERE id = ?", (tok["id"],)).fetchone()
    assert row["token_hash"] == hashlib.sha256(raw.encode()).hexdigest()
    assert row["token_hash"] != raw
    assert row["prefix"] == raw[:12]

    listed = client.get("/api/admin/tokens", headers=headers).json()["items"]
    row = next(r for r in listed if r["id"] == tok["id"])
    assert "token" not in row and "token_hash" not in row
    assert row["label"] == "agent-key"
    assert row["allowed_models"] == ["model-a"]

    assert client.get("/services", headers=auth_header(raw)).status_code == 200
    proxied = client.get("/openvino/v1/models", headers=auth_header(raw))
    assert proxied.status_code == 200, proxied.text
    assert proxied.json()["path"] == "/v1/models"

    # X-API-Key also accepted and usage counters updated.
    assert client.get("/openvino/v1/models", headers={"X-API-Key": raw, "X-Forwarded-For": "203.0.113.2"}).status_code == 200
    stored = gw.db.get_token(tok["id"])
    assert stored["request_count"] == 2
    assert stored["last_used_at"]

    logs = client.get("/api/admin/logs", headers=headers).json()
    assert logs["total"] >= 2
    assert any(l["user_name"] == "service-a" and l["status"] == 200 for l in logs["items"])


def test_block_revoke_expiry_and_user_status(gw):
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "lifecycle")
    tok = create_token(client, headers, user["id"], label="k1")
    raw = tok["token"]
    assert client.get("/openvino/v1/models", headers=auth_header(raw)).status_code == 200

    # Block / unblock token
    assert client.post(f"/api/admin/tokens/{tok['id']}/status", json={"status": "blocked"}, headers=headers).status_code == 200
    r = client.get("/openvino/v1/models", headers=auth_header(raw))
    assert r.status_code == 403 and "blocked" in r.json()["detail"].lower()
    assert client.post(f"/api/admin/tokens/{tok['id']}/status", json={"status": "active"}, headers=headers).status_code == 200
    assert client.get("/openvino/v1/models", headers=auth_header(raw)).status_code == 200

    # Revoke token (permanent)
    assert client.post(f"/api/admin/tokens/{tok['id']}/status", json={"status": "revoked"}, headers=headers).status_code == 200
    r = client.get("/openvino/v1/models", headers=auth_header(raw))
    assert r.status_code == 403 and "revoked" in r.json()["detail"].lower()

    # Blocking a user blocks all their active tokens
    tok2 = create_token(client, headers, user["id"], label="k2")
    raw2 = tok2["token"]
    assert client.get("/openvino/v1/models", headers=auth_header(raw2)).status_code == 200
    assert client.post(f"/api/admin/users/{user['id']}/status", json={"status": "blocked"}, headers=headers).status_code == 200
    r = client.get("/openvino/v1/models", headers=auth_header(raw2))
    assert r.status_code == 403 and "user" in r.json()["detail"].lower()
    assert client.post(f"/api/admin/users/{user['id']}/status", json={"status": "active"}, headers=headers).status_code == 200
    assert client.get("/openvino/v1/models", headers=auth_header(raw2)).status_code == 200

    # Expired token
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    expired = create_token(client, headers, user["id"], label="expired", expires_at=past)
    r = client.get("/openvino/v1/models", headers=auth_header(expired["token"]))
    assert r.status_code == 403 and "expired" in r.json()["detail"].lower()

    # Deleting the user cascades to tokens
    assert client.delete(f"/api/admin/users/{user['id']}", headers=headers).status_code == 200
    with gw.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tokens WHERE user_id = ?", (user["id"],)).fetchone()[0] == 0


# ----------------------------------------------- scope & model enforcement

def test_scope_and_model_enforcement(gw):
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "scoped")
    tok = create_token(
        client, headers, user["id"], label="narrow",
        scopes=["openvino"], allowed_models=["model-a"],
    )
    raw = tok["token"]

    assert client.get("/openvino/v1/models", headers=auth_header(raw)).status_code == 200
    r = client.get("/colibri/v1/models", headers=auth_header(raw))
    assert r.status_code == 403 and "scope" in r.json()["detail"].lower()

    ok_post = client.post(
        "/openvino/v1/chat/completions",
        json={"model": "model-a", "stream": True},
        headers=auth_header(raw),
    )
    assert ok_post.status_code == 200, ok_post.text
    assert ok_post.json()["model"] == "model-a"

    bad_post = client.post(
        "/openvino/v1/chat/completions",
        json={"model": "model-b"},
        headers=auth_header(raw),
    )
    assert bad_post.status_code == 403 and "model" in bad_post.json()["detail"].lower()

    # GET without a model field is allowed by the model allowlist.
    assert client.get("/openvino/v1/models", headers=auth_header(raw)).status_code == 200

    # Live update of scopes / allowlist via PUT.
    updated = client.put(
        f"/api/admin/tokens/{tok['id']}",
        json={"scopes": ["*"], "allowed_models": []},
        headers=headers,
    )
    assert updated.status_code == 200
    assert client.get("/colibri/v1/models", headers=auth_header(raw)).status_code == 200
    assert client.post(
        "/openvino/v1/chat/completions", json={"model": "model-b"}, headers=auth_header(raw)
    ).status_code == 200


# ------------------------------------------------------------ rate limiting

def test_rate_limits_settings_and_payload_cap(gw):
    client = gw.client
    headers = login(client)
    settings = client.get("/api/admin/settings", headers=headers).json()["settings"]
    assert settings["ip_rpm"] >= 1 and settings["max_body_bytes"] >= 1024

    assert client.put("/api/admin/settings", json={
        "ip_rpm": 100, "ip_burst": 100,
        "default_token_rpm": 2, "default_token_burst": 2,
        "max_body_bytes": 4096,
    }, headers=headers).status_code == 200

    user = create_user(client, headers, "limited")
    tok = create_token(client, headers, user["id"])
    raw = tok["token"]
    ip_headers = {"Authorization": f"Bearer {raw}", "X-Forwarded-For": "203.0.113.50"}
    assert client.get("/openvino/v1/models", headers=ip_headers).status_code == 200
    assert client.get("/openvino/v1/models", headers=ip_headers).status_code == 200
    r = client.get("/openvino/v1/models", headers=ip_headers)
    assert r.status_code == 429 and "token" in r.json()["detail"].lower()
    assert int(r.headers["Retry-After"]) >= 1

    # Per-IP limit (1 req/min, burst 1) on a separate token.
    tok_ip = create_token(client, headers, user["id"], label="ip-limited", rpm_override=100, burst_override=100)
    ip_headers2 = {"Authorization": f"Bearer {tok_ip['token']}", "X-Forwarded-For": "203.0.113.51"}
    assert client.put("/api/admin/settings", json={"ip_rpm": 1, "ip_burst": 1}, headers=headers).status_code == 200
    assert client.get("/openvino/v1/models", headers=ip_headers2).status_code == 200
    r = client.get("/openvino/v1/models", headers=ip_headers2)
    assert r.status_code == 429 and "ip" in r.json()["detail"].lower()

    # Per-user bucket enforced in addition to default token bucket.
    assert client.put("/api/admin/settings", json={"ip_rpm": 100, "ip_burst": 100}, headers=headers).status_code == 200
    assert client.put(f"/api/admin/users/{user['id']}", json={"rpm_limit": 1, "burst_limit": 1}, headers=headers).status_code == 200
    tok_u = create_token(client, headers, user["id"], label="user-limited", rpm_override=100, burst_override=100)
    uh = {"Authorization": f"Bearer {tok_u['token']}", "X-Forwarded-For": "203.0.113.52"}
    assert client.get("/openvino/v1/models", headers=uh).status_code == 200
    r = client.get("/openvino/v1/models", headers=uh)
    assert r.status_code == 429 and "user" in r.json()["detail"].lower()

    # max_body_bytes cap
    r = client.post(
        "/openvino/v1/chat/completions",
        content=b"x" * 5000,
        headers={"Authorization": f"Bearer {tok['token']}", "X-Forwarded-For": "203.0.113.53", "Content-Type": "application/json"},
    )
    assert r.status_code == 413

    # Token-level overrides take precedence over the low global default.
    assert client.put(f"/api/admin/users/{user['id']}", json={"rpm_limit": None, "burst_limit": None}, headers=headers).status_code == 200
    tok_ov = create_token(client, headers, user["id"], label="override", rpm_override=4, burst_override=4)
    ov_h = {"Authorization": f"Bearer {tok_ov['token']}", "X-Forwarded-For": "203.0.113.55"}
    for _ in range(4):
        assert client.get("/openvino/v1/models", headers=ov_h).status_code == 200
    assert client.get("/openvino/v1/models", headers=ov_h).status_code == 429

    # Live settings raise limits again.
    assert client.put("/api/admin/settings", json={"ip_rpm": 1000, "ip_burst": 1000, "max_body_bytes": 10485760}, headers=headers).status_code == 200
    tok_fresh = create_token(client, headers, user["id"], label="fresh", rpm_override=100, burst_override=100)
    assert client.put(f"/api/admin/users/{user['id']}", json={"rpm_limit": None, "burst_limit": None}, headers=headers).status_code == 200
    assert client.get("/openvino/v1/models", headers={"Authorization": f"Bearer {tok_fresh['token']}", "X-Forwarded-For": "203.0.113.54"}).status_code == 200


# ------------------------------------------------- audit filters & SSE

def test_audit_filters_and_streaming_sse(gw):
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "streamer")
    tok = create_token(client, headers, user["id"], scopes=["openvino", "colibri"])
    raw = tok["token"]

    # Zero-buffering SSE passthrough
    with client.stream("GET", "/openvino/sse", headers=auth_header(raw)) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        body = "".join(resp.iter_text())
    assert [f"data: chunk-{i}" for i in range(3)] == [
        line.strip() for line in body.splitlines() if line.startswith("data: chunk-")
    ]

    # Denied request generates an audited error entry
    denied = client.get("/qmd/v1/models", headers=auth_header(raw))
    assert denied.status_code == 403

    logs = client.get("/api/admin/logs", headers=headers).json()
    assert logs["total"] >= 2
    filtered = client.get("/api/admin/logs?backend=openvino&status=200", headers=headers).json()
    assert filtered["total"] >= 1
    assert all(i["backend"] == "openvino" and i["status"] == 200 for i in filtered["items"])
    errors = client.get("/api/admin/logs?status=0&search=scope", headers=headers).json()
    assert errors["total"] >= 1
    assert all(i["status"] >= 400 for i in errors["items"])

    # Backend health probe + overview KPIs
    overview = client.get("/api/admin/overview", headers=headers).json()
    assert overview["metrics"]["total_tokens"] == 1
    assert any(b["name"] == "openvino" and b["status"] == "up" for b in overview["backends"])


def test_admin_sse_stream_receives_live_request_event(gw):
    import asyncio
    import httpx
    import uvicorn

    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "sse-user")
    tok = create_token(client, headers, user["id"])
    raw = tok["token"]
    cookie_header = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    headers = {**headers, "Cookie": cookie_header}

    # Real uvicorn socket: httpx 0.28's TestClient/ASGITransport buffer SSE bodies.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(gw.app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started

    async def run():
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10.0) as ac:
            async with ac.stream("GET", "/api/admin/stream", headers=headers) as resp:
                assert resp.status_code == 200
                assert "text/event-stream" in resp.headers["content-type"]
                lines = resp.aiter_lines()
                # First event is the initial snapshot.
                assert await lines.__anext__() == "event: snapshot"
                data = json.loads((await lines.__anext__()).removeprefix("data: "))
                assert "metrics" in data

                # Trigger a proxy request while the admin stream is open.
                proxied = await ac.get("/openvino/v1/models", headers=auth_header(raw))
                assert proxied.status_code == 200

                # Read until the live request event arrives.
                event_type = ""
                async for line in lines:
                    if line.startswith("event: "):
                        event_type = line.removeprefix("event: ")
                    elif line.startswith("data: ") and event_type == "request":
                        record = json.loads(line.removeprefix("data: "))
                        assert record["status"] == 200
                        assert record["user_name"] == "sse-user"
                        assert record["token_prefix"] == tok["prefix"]
                        assert record["backend"] == "openvino"
                        return
                pytest.fail("No live request event received on admin SSE stream")

    try:
        asyncio.run(run())
    finally:
        server.should_exit = True
        thread.join(timeout=3)


# ------------------------------------------------ multi-upstream failover (v2.2)

def test_multi_upstream_failover_from_down_primary(tmp_path, monkeypatch, upstream, dead_upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="failover-connect.db",
        OLLAYA_ENABLED="true",
        OLLAYA_UPSTREAMS=f"{dead_upstream},{upstream}",
    )
    assert app.state.gw.backends["ollaya"]["upstreams"] == [dead_upstream, upstream]
    assert app.state.gw.backends["ollaya"]["upstream_url"] == dead_upstream

    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        user = create_user(client, headers, "failover-agent")
        tok = create_token(client, headers, user["id"], scopes=["ollaya"])
        r = client.get("/ollaya/v1/models", headers=auth_header(tok["token"]))
        assert r.status_code == 200, r.text
        assert r.json()["path"] == "/v1/models"
        assert r.headers["x-gateway-upstream"] == "1"
        assert r.headers["x-gateway-failover"] == "1"

        # Per-upstream health & latency exposed in overview.
        overview = client.get("/api/admin/overview", headers=headers).json()
        ollaya = next(b for b in overview["backends"] if b["name"] == "ollaya")
        assert ollaya["status"] == "up"
        assert ollaya["upstreams_count"] == 2
        assert ollaya["healthy_upstreams"] == 1
        assert ollaya["upstreams"][0]["status"] == "down"
        assert ollaya["upstreams"][1]["status"] == "up"
        assert ollaya["upstreams"][1]["latency_ms"] is not None

        logs = client.get("/api/admin/logs", headers=headers).json()
        assert any(l["backend"] == "ollaya" and l["status"] == 200 for l in logs["items"])


def test_multi_upstream_failover_on_503_and_all_down(tmp_path, monkeypatch, upstream, error_upstream, dead_upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="failover-status.db",
        QMD_ENABLED="true", QMD_UPSTREAMS=f"{error_upstream},{upstream}",
        HEX_ENABLED="true", HEX_UPSTREAMS=f"{dead_upstream},{error_upstream}",
    )
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        user = create_user(client, headers, "failover-status")
        tok = create_token(client, headers, user["id"])

        # Primary returns 503 -> gateway fails over to healthy secondary.
        r = client.get("/qmd/v1/models", headers=auth_header(tok["token"]))
        assert r.status_code == 200, r.text
        assert r.headers["x-gateway-upstream"] == "1"
        assert r.headers["x-gateway-failover"] == "1"

        # All upstreams failing -> single audited error entry with last status.
        failed = client.get("/hex/v1/models", headers=auth_header(tok["token"]))
        assert failed.status_code == 503
        logs = client.get("/api/admin/logs?backend=hex", headers=headers).json()
        assert logs["total"] == 1
        assert logs["items"][0]["status"] == 503


def test_upstreams_yaml_list(tmp_path, monkeypatch, upstream, dead_upstream):
    cfg = tmp_path / "upstreams.yaml"
    cfg.write_text(
        "limits:\n"
        "  ip_rpm: 1000\n"
        "  ip_burst: 1000\n"
        "backends:\n"
        "  ollaya:\n"
        "    enabled: true\n"
        "    upstreams:\n"
        f"      - {dead_upstream}\n"
        f"      - {upstream}\n",
        encoding="utf-8",
    )
    app = _isolated_app(tmp_path, monkeypatch, upstream, config_path=cfg, db_name="failover-yaml.db")
    assert app.state.gw.backends["ollaya"]["upstreams"] == [dead_upstream, upstream]
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        user = create_user(client, headers, "yaml-agent")
        tok = create_token(client, headers, user["id"], scopes=["ollaya"])
        r = client.get("/ollaya/v1/models", headers=auth_header(tok["token"]))
        assert r.status_code == 200
        assert r.headers["x-gateway-upstream"] == "1"


# ---------------------------------------------------- dynamic catalog (v2.2)

def test_multi_upstream_failover_on_timeout(tmp_path, monkeypatch, upstream, slow_upstream):
    cfg = tmp_path / "timeout.yaml"
    cfg.write_text(
        "limits:\n"
        "  ip_rpm: 1000\n"
        "  ip_burst: 1000\n"
        "  stream_timeout_sec: 1\n"
        "backends:\n"
        "  qmd:\n"
        "    enabled: true\n"
        "    upstreams:\n"
        f"      - {slow_upstream}\n"
        f"      - {upstream}\n"
        "    timeout_sec: 1\n",
        encoding="utf-8",
    )
    app = _isolated_app(tmp_path, monkeypatch, upstream, config_path=cfg, db_name="failover-timeout.db")
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        user = create_user(client, headers, "timeout-agent")
        tok = create_token(client, headers, user["id"], scopes=["qmd"])
        r = client.get("/qmd/v1/models", headers=auth_header(tok["token"]))
        assert r.status_code == 200, r.text
        assert r.headers["x-gateway-upstream"] == "1"
        assert r.headers["x-gateway-failover"] == "1"


def test_admin_catalog_and_refresh(tmp_path, monkeypatch, upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="catalog.db",
        COLIBRI_ENABLED="true", COLIBRI_UPSTREAMS=upstream,
        OLLAYA_ENABLED="true", OLLAYA_UPSTREAMS=upstream,
        K_AIS_ENABLED="true", K_AIS_UPSTREAMS=upstream,
    )
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/admin/catalog").status_code == 401
        headers = login(client)
        data = client.get("/api/admin/catalog", headers=headers)
        assert data.status_code == 200, data.text
        payload = data.json()
        by_name = {b["name"]: b for b in payload["backends"]}
        assert set(payload["scopes"]) == set(by_name)
        assert "k-ais" in by_name
        assert by_name["openvino"]["status"] == "up"
        assert by_name["openvino"]["kind"] == "models"
        assert by_name["openvino"]["models"] == ["model-alpha", "model-beta"]
        assert by_name["colibri"]["items"] == ["model-alpha", "model-beta"]
        assert by_name["k-ais"]["discovery_path"] == "/capabilities"
        assert by_name["k-ais"]["kind"] == "capabilities"
        assert by_name["k-ais"]["capabilities"] == ["chat", "vision"]
        assert by_name["k-ais"]["items"] == ["chat", "vision"]

        # Brief cache: ?refresh=1 bypasses it and picks up newly advertised models.
        original = UpstreamHandler.MODELS
        try:
            UpstreamHandler.MODELS = ["model-gamma"]
            cached = client.get("/api/admin/catalog", headers=headers).json()
            assert cached["cached"] is True
            assert cached["refreshed"] is False
            assert next(b for b in cached["backends"] if b["name"] == "openvino")["models"] == original

            refreshed = client.get("/api/admin/catalog?refresh=1", headers=headers).json()
            assert refreshed["refreshed"] is True
            assert refreshed["cached"] is False
            assert next(b for b in refreshed["backends"] if b["name"] == "openvino")["models"] == ["model-gamma"]
        finally:
            UpstreamHandler.MODELS = original

        # Hyphenated backend name (k-ais) survives live settings toggles.
        toggled = client.put("/api/admin/settings", json={"backends_enabled": {"k-ais": False}}, headers=headers)
        assert toggled.status_code == 200
        assert toggled.json()["settings"]["backends_enabled"]["k-ais"] is False
        k_ais = next(b for b in client.get("/api/admin/catalog", headers=headers).json()["backends"] if b["name"] == "k-ais")
        assert k_ais["status"] == "disabled" and k_ais["enabled"] is False


def test_v22_ui_wiring():
    js = (ROOT / "www" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "www" / "style.css").read_text(encoding="utf-8")
    html = (ROOT / "www" / "index.html").read_text(encoding="utf-8")
    assert "/api/admin/catalog" in js and "?refresh=1" in js
    assert "quickTestModal" in js
    assert "All (*)" in js and "Any model (*)" in js
    assert ".chip-group" in css and ".badge-ok" in css and ".upstream-row" in css
    assert "v2.2" in html


# ----------------------------------------------------- unified /v1/* router (v2.3)

@pytest.fixture
def unified_app(tmp_path, monkeypatch):
    """Three distinct OpenAI-compatible backends with known model ownership."""
    servers = []
    try:
        for name, models, info in (
            ("openvino", ["ov-chat"], [{"model_name": "ov-chat", "model_info": {"backend": "openvino"}}]),
            ("colibri", ["col-chat"], None),
            ("ollaya", ["oll-embed"], None),
        ):
            handler = type(f"Handler_{name}", (TaggedUpstreamHandler,), {
                "BACKEND": name, "MODELS": models, "MODEL_INFO": info,
            })
            srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append((name, srv, f"http://127.0.0.1:{srv.server_port}"))
        env = {}
        for name, _srv, url in servers:
            env[f"{name.upper()}_ENABLED"] = "true"
            env[f"{name.upper()}_UPSTREAM_URL"] = url
        app = _isolated_app(tmp_path, monkeypatch, servers[0][2], db_name="unified.db", **env)
        with TestClient(app, base_url="https://testserver") as client:
            yield SimpleNamespace(client=client, app=app, gw=app.state.gw)
    finally:
        for _name, srv, _url in servers:
            srv.shutdown()
            srv.server_close()


def test_unified_v1_models_and_model_info(unified_app):
    client = unified_app.client
    headers = login(client)
    user = create_user(client, headers, "v1-agent")
    tok = create_token(client, headers, user["id"], scopes=["*"])
    auth = auth_header(tok["token"])

    models = client.get("/v1/models", headers=auth)
    assert models.status_code == 200, models.text
    by_id = {m["id"]: m for m in models.json()["data"]}
    assert set(by_id) == {"ov-chat", "col-chat", "oll-embed"}
    assert by_id["ov-chat"]["owned_by"] == "openvino"
    assert by_id["col-chat"]["owned_by"] == "colibri"
    assert by_id["oll-embed"]["owned_by"] == "ollaya"
    assert models.json()["object"] == "list"

    # LiteLLM /v1/model/info: only backends exposing it are aggregated.
    info = client.get("/v1/model/info", headers=auth)
    assert info.status_code == 200, info.text
    assert [d["model_name"] for d in info.json()["data"]] == ["ov-chat"]
    assert info.json()["data"][0]["owned_by"] == "openvino"

    # Scope + allowed_models filtering on both discovery endpoints.
    narrow = create_token(
        client, headers, user["id"], label="narrow-v1",
        scopes=["colibri"], allowed_models=["col-chat"],
    )
    auth_n = auth_header(narrow["token"])
    assert [m["id"] for m in client.get("/v1/models", headers=auth_n).json()["data"]] == ["col-chat"]
    assert client.get("/v1/model/info", headers=auth_n).json()["data"] == []

    # Unauthenticated is rejected.
    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/model/info").status_code == 401

    # Audit logs record the unified route cleanly (no 'Unknown backend v1' 404s).
    logs = client.get("/api/admin/logs?backend=v1", headers=headers).json()
    assert logs["total"] >= 4
    assert sum(1 for l in logs["items"] if l["status"] == 200) >= 4
    assert not any("Unknown backend" in (l["error"] or "") for l in logs["items"])


def test_unified_v1_auto_routing_and_explicit_routes(unified_app):
    client = unified_app.client
    headers = login(client)
    user = create_user(client, headers, "route-agent")
    tok = create_token(client, headers, user["id"], scopes=["*"])
    auth = auth_header(tok["token"])

    for path, model, expected_backend in (
        ("/v1/chat/completions", "ov-chat", "openvino"),
        ("/v1/chat/completions", "col-chat", "colibri"),
        ("/v1/completions", "col-chat", "colibri"),
        ("/v1/embeddings", "oll-embed", "ollaya"),
    ):
        r = client.post(path, json={"model": model, "stream": False}, headers=auth)
        assert r.status_code == 200, (path, model, r.text)
        assert r.json()["backend"] == expected_backend
        assert r.json()["path"] == path
        assert r.json()["model"] == model

    # Unknown model / missing model return clean errors, never 'Unknown backend v1'.
    unknown = client.post("/v1/chat/completions", json={"model": "no-such-model"}, headers=auth)
    assert unknown.status_code == 404 and "Unknown model" in unknown.json()["detail"]
    missing = client.post("/v1/chat/completions", json={}, headers=auth)
    assert missing.status_code == 400 and "model" in missing.json()["detail"].lower()

    # Token scope & allowed_models enforcement on unified POST.
    narrow = create_token(
        client, headers, user["id"], label="route-narrow",
        scopes=["colibri"], allowed_models=["col-chat"],
    )
    auth_n = auth_header(narrow["token"])
    assert client.post("/v1/chat/completions", json={"model": "col-chat"}, headers=auth_n).status_code == 200
    denied_model = client.post("/v1/chat/completions", json={"model": "ov-chat"}, headers=auth_n)
    assert denied_model.status_code == 403 and "model" in denied_model.json()["detail"].lower()
    # With no allowed_models restriction, out-of-scope backend models are not candidates.
    scoped_only = create_token(client, headers, user["id"], label="scope-only", scopes=["colibri"])
    denied_scope = client.post("/v1/embeddings", json={"model": "oll-embed"}, headers=auth_header(scoped_only["token"]))
    assert denied_scope.status_code == 404 and "Unknown model" in denied_scope.json()["detail"]

    # Explicit /<backend>/v1/... routes remain 100% intact.
    explicit = client.get("/openvino/v1/models", headers=auth)
    assert explicit.status_code == 200 and explicit.json()["object"] == "list"
    assert [m["id"] for m in explicit.json()["data"]] == ["ov-chat"]
    explicit_post = client.post("/ollaya/v1/chat/completions", json={"model": "col-chat"}, headers=auth)
    assert explicit_post.status_code == 200 and explicit_post.json()["backend"] == "ollaya"


# --------------------------------------------------- host_header + strict probes

def test_host_header_propagates_to_probe_and_proxy(tmp_path, monkeypatch, host_strict_upstream):
    from app.main import _load_config
    shipped = _load_config(ROOT / "config.yaml")["backends"]
    assert shipped["colibri"]["host_header"] == "localhost"
    assert shipped["ollaya"]["host_header"] == "localhost"
    cfg = tmp_path / "host-header.yaml"
    cfg.write_text(
        "limits:\n  ip_rpm: 1000\n  ip_burst: 1000\n"
        "backends:\n  colibri:\n    enabled: true\n"
        f"    upstream_url: {host_strict_upstream}\n"
        "    host_header: localhost\n",
        encoding="utf-8",
    )
    app = _isolated_app(tmp_path, monkeypatch, host_strict_upstream, config_path=cfg, db_name="host-hdr.db")
    assert app.state.gw.backends["colibri"]["host_header"] == "localhost"
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        probe = next(b for b in client.get("/api/admin/overview", headers=headers).json()["backends"] if b["name"] == "colibri")
        assert probe["status"] == "up", probe
        user = create_user(client, headers, "host-user")
        tok = create_token(client, headers, user["id"], scopes=["colibri"])
        r = client.get("/colibri/v1/models", headers=auth_header(tok["token"]))
        assert r.status_code == 200, r.text
        assert r.json()["data"][0]["id"] == "host-model"
        models = client.get("/v1/models", headers=auth_header(tok["token"]))
        assert models.status_code == 200, models.text
        assert [m["id"] for m in models.json()["data"]] == ["host-model"]


@pytest.mark.parametrize("status", [403, 404, 503])
def test_health_probe_only_2xx_is_up(tmp_path, monkeypatch, fixed_health_upstream_factory, status):
    upstream = fixed_health_upstream_factory(status)
    _run_strict_probe_case(tmp_path, monkeypatch, upstream, status)


def _run_strict_probe_case(tmp_path, monkeypatch, upstream, status):
    cfg = tmp_path / f"probe-{status}.yaml"
    cfg.write_text(
        "limits:\n  ip_rpm: 1000\n  ip_burst: 1000\n"
        "backends:\n  colibri:\n    enabled: true\n"
        f"    upstream_url: {upstream}\n"
        "    host_header: localhost\n",
        encoding="utf-8",
    )
    app = _isolated_app(tmp_path, monkeypatch, upstream, config_path=cfg, db_name=f"probe-{status}.db")
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        probe = next(b for b in client.get("/api/admin/overview", headers=headers).json()["backends"] if b["name"] == "colibri")
        assert probe["status"] == "down", probe
        assert f"HTTP {status}" in probe["error"]


def test_qmd_env_wiring_ready_count(tmp_path, monkeypatch, upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="qmd-ready.db",
        OPENVINO_ENABLED="true", OPENVINO_UPSTREAM_URL=upstream,
        COLIBRI_ENABLED="true", COLIBRI_UPSTREAM_URL=upstream,
        OLLAYA_ENABLED="true", OLLAYA_UPSTREAM_URL=upstream,
        K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=upstream,
        QMD_ENABLED="true", QMD_UPSTREAM_URL=upstream,
    )
    assert app.state.gw.backend_enabled("qmd") is True
    with TestClient(app, base_url="https://testserver") as client:
        ready = client.get("/ready").json()
        assert ready["status"] == "ready"
        assert ready["backends_enabled"] == 5


# --------------------------------- health_path + web backend (v2.4)

class OllayaLikeHandler(BaseHTTPRequestHandler):
    """404 on /health, 200 on /v1/models (like Ollaya), 200 on POST chat."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        if self.path == "/health":
            self._send(404, b'{"detail":"Not Found"}')
        elif self.path == "/v1/models":
            self._send(200, b'{"object":"list","data":[{"id":"oll-embed"}]}')
        else:
            self._send(200, b'{"status":"ok"}')

    def do_POST(self):
        self._send(200, b'{"ok":true,"path":"/v1/chat/completions"}')


@pytest.fixture
def ollaya_like_upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), OllayaLikeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_shipped_health_path_and_web_backend_config():
    from app.main import _load_config
    shipped = _load_config(ROOT / "config.yaml")["backends"]
    assert shipped["ollaya"]["health_path"] == "/v1/models"
    assert shipped["web"]["health_path"] == "/health"
    assert shipped["web"]["scope"] == "web"
    assert shipped["web"]["rate_limit_rpm"] == 60
    assert shipped["web"]["rate_limit_burst"] == 30

    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "WEB_ENABLED=false" in example and "WEB_UPSTREAMS=" in example
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "WEB_ENABLED=${WEB_ENABLED:-false}" in compose
    assert "WEB_UPSTREAMS=${WEB_UPSTREAMS:-}" in compose


def test_custom_health_path_probe_uses_configured_route(tmp_path, monkeypatch, ollaya_like_upstream):
    cfg = tmp_path / "health-path.yaml"
    cfg.write_text(
        "limits:\n  ip_rpm: 1000\n  ip_burst: 1000\n"
        "backends:\n"
        "  ollaya:\n"
        "    enabled: true\n"
        f"    upstream_url: {ollaya_like_upstream}\n"
        "    health_path: /v1/models\n"
        "  web:\n"
        "    enabled: true\n"
        f"    upstream_url: {ollaya_like_upstream}\n"
        "    health_path: /health\n",
        encoding="utf-8",
    )
    app = _isolated_app(tmp_path, monkeypatch, ollaya_like_upstream, config_path=cfg, db_name="health-path.db")
    assert app.state.gw.backends["ollaya"]["health_path"] == "/v1/models"
    assert app.state.gw.backends["web"]["health_path"] == "/health"
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        probes = {b["name"]: b for b in client.get("/api/admin/overview", headers=headers).json()["backends"]}
        assert probes["ollaya"]["status"] == "up", probes["ollaya"]
        assert probes["ollaya"]["health_path"] == "/v1/models"
        assert probes["ollaya"]["error"] == ""
        assert probes["web"]["status"] == "down", probes["web"]
        assert "HTTP 404" in probes["web"]["error"]
        assert probes["web"]["health_path"] == "/health"


def test_web_sixth_backend_scope_rate_limit_and_ui(tmp_path, monkeypatch, upstream, dead_upstream):
    app = _isolated_app(
        tmp_path, monkeypatch, upstream, db_name="web-sixth.db",
        COLIBRI_ENABLED="true", COLIBRI_UPSTREAM_URL=upstream,
        OLLAYA_ENABLED="true", OLLAYA_UPSTREAM_URL=upstream,
        K_AIS_ENABLED="true", K_AIS_UPSTREAM_URL=upstream,
        QMD_ENABLED="true", QMD_UPSTREAM_URL=upstream,
        WEB_ENABLED="true", WEB_UPSTREAMS=f"{dead_upstream},{upstream}",
    )
    assert app.state.gw.backend_scope("web") == "web"
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        ready = client.get("/ready").json()
        assert ready["status"] == "ready"
        assert ready["backends_enabled"] == 6

        catalog = client.get("/api/admin/catalog", headers=headers).json()
        assert "web" in catalog["scopes"]
        web = next(b for b in catalog["backends"] if b["name"] == "web")
        assert web["scope"] == "web"
        assert web["health_path"] == "/health"
        assert web["test_path"] == "/v1/chat/completions"
        assert web["rate_limit_rpm"] == 60
        assert len(web["upstreams"]) == 2
        assert web["status"] == "up"

        user = create_user(client, headers, "web-agent")
        scoped = create_token(client, headers, user["id"], scopes=["web"])
        services = client.get("/services", headers=auth_header(scoped["token"]))
        assert services.status_code == 200
        assert services.json()["services"] == ["web"]

        ok = client.post("/web/v1/chat/completions", json={"stream": False}, headers=auth_header(scoped["token"]))
        assert ok.status_code == 200
        assert ok.headers["x-gateway-upstream"] == "1"
        denied = client.get("/web/health", headers=auth_header(create_token(client, headers, user["id"], scopes=["openvino"])["token"]))
        assert denied.status_code == 403 and "scope" in denied.json()["detail"].lower()

        # Rate limit: web ships 60 rpm / burst 30 (1 token/sec refill).
        codes = [
            client.post("/web/v1/chat/completions", json={}, headers=auth_header(scoped["token"])).status_code
            for _ in range(32)
        ]
        assert 429 in codes
        limited = client.get("/api/admin/logs?backend=web&status=429", headers=headers).json()
        assert limited["total"] >= 1

    js = (ROOT / "www" / "app.js").read_text(encoding="utf-8")
    assert "b.health_path" in js and "b.scope" in js and "b.rate_limit_rpm" in js
    assert "quickTestModal" in js and "b.test_path" in js


def test_proxy_strips_browser_origin_referer_cookie_and_sec_headers(gw):
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "browser-origin-user")
    tok = create_token(client, headers, user["id"], scopes=["openvino"])
    resp = client.post(
        "/openvino/v1/chat/completions",
        json={"model": "model-a", "messages": [{"role": "user", "content": "hi"}], "stream": False},
        headers={
            **auth_header(tok["token"]),
            "Origin": "https://gateway.example.test",
            "Referer": "https://gateway.example.test/studio",
            "Cookie": "ag_session=secret-cookie",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-CH-UA": '"Chromium";v="120"',
        },
    )
    assert resp.status_code == 200, resp.text
    sent = resp.json()["received_headers"]
    for forbidden in ("origin", "referer", "cookie", "authorization", "sec-fetch-site", "sec-fetch-mode", "sec-ch-ua"):
        assert forbidden not in sent, f"header {forbidden} leaked to upstream"


def test_token_rotate_and_logs_token_prefix_filter(gw):
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "rotate-user")
    tok = create_token(client, headers, user["id"], label="rot-key", scopes=["openvino"], allowed_models=["model-a"])
    r1 = client.post(
        "/openvino/v1/chat/completions",
        json={"model": "model-a", "messages": [{"role": "user", "content": "ping"}], "stream": False},
        headers=auth_header(tok["token"]),
    )
    assert r1.status_code == 200

    # Filter audit logs by token_prefix
    logs = client.get(f"/api/admin/logs?token_prefix={tok['prefix']}", headers=headers)
    assert logs.status_code == 200
    assert logs.json()["total"] >= 1
    assert all(item["token_prefix"] == tok["prefix"] for item in logs.json()["items"])

    # Rotate revokes old token and issues a new active token preserving scopes/models
    rot = client.post(f"/api/admin/tokens/{tok['id']}/rotate", headers=headers)
    assert rot.status_code == 201, rot.text
    new_tok = rot.json()
    assert new_tok["token"] != tok["token"]
    assert new_tok["scopes"] == ["openvino"]
    assert new_tok["allowed_models"] == ["model-a"]
    assert new_tok["status"] == "active"

    # Old token is immediately rejected (403 revoked), new token succeeds
    old_try = client.get("/services", headers=auth_header(tok["token"]))
    assert old_try.status_code == 403
    new_try = client.get("/services", headers=auth_header(new_tok["token"]))
    assert new_try.status_code == 200
    assert new_try.json()["services"] == ["openvino"]


def test_touch_token_deduplication_preserves_exact_count(gw):
    db = gw.db
    user = db.create_user(name="touch-dedup-user")
    tok = db.create_token(
        user_id=user["id"],
        label="dedup-key",
        prefix="sk-ai-dedup0",
        token_hash="hash-dedup-0001",
        scopes=["*"],
    )
    # 1st touch flushes immediately (last_flush=0), next 4 buffer in RAM for 30s
    for _ in range(5):
        db.touch_token(tok["id"])
    assert tok["id"] in db._pending_touches
    assert db._pending_touches[tok["id"]][0] == 4
    # Reading get_token/list_tokens flushes atomically and exposes exact count=5
    fetched = db.get_token(tok["id"])
    assert fetched is not None
    assert fetched["request_count"] == 5
    assert fetched["last_used_at"] is not None
    assert tok["id"] not in db._pending_touches


def test_v1_auto_model_cross_backend_failover_on_502(tmp_path, monkeypatch, upstream, error_upstream):
    cfg = tmp_path / "failover-v1.yaml"
    cfg.write_text(
        "limits:\n"
        "  ip_rpm: 1000\n"
        "  ip_burst: 1000\n"
        "backends:\n"
        "  openvino:\n"
        "    enabled: true\n"
        f"    upstream_url: {error_upstream}\n"
        "    openai_compatible: true\n"
        "    models:\n"
        "      - broken-model\n"
        "  colibri:\n"
        "    enabled: true\n"
        f"    upstream_url: {upstream}\n"
        "    openai_compatible: true\n"
        "    models:\n"
        "      - healthy-model\n",
        encoding="utf-8",
    )
    app = _isolated_app(tmp_path, monkeypatch, upstream, config_path=cfg, db_name="v1-failover.db")
    with TestClient(app, base_url="https://testserver") as client:
        headers = login(client)
        user = create_user(client, headers, "failover-user")
        tok = create_token(client, headers, user["id"], scopes=["*"])
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "broken-model", "messages": [{"role": "user", "content": "hi"}], "stream": False},
            headers={**auth_header(tok["token"]), "X-Gateway-Auto-Model": "1"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("x-gateway-fallback-from") == "openvino"
        assert resp.headers.get("x-gateway-fallback-model") == "healthy-model"
        assert resp.json()["model"] == "healthy-model"




