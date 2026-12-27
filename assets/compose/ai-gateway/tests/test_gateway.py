"""AI Gateway v2 test suite.

Covers zero default tokens, admin login/CSRF/lockout, user & token creation with
one-time reveal, block/revoke enforcement, scope & model enforcement, rate
limiting, audit logs and zero-buffering SSE proxying.
"""

from __future__ import annotations

import hashlib
import json
import os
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

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, content_type: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, b'{"status":"ok"}')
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
        }).encode())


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


def test_ui_logo_favicon_and_honeypot_wiring(gw):
    idx = (ROOT / "www" / "index.html").read_text(encoding="utf-8")
    assert 'rel="icon"' in idx and 'href="/static/logo.png"' in idx
    js = (ROOT / "www" / "app.js").read_text(encoding="utf-8")
    assert "value: 'admin'" in js
    assert "body: { username: user.value, password: pass.value }" in js
    assert js.count("src: '/static/logo.png'") >= 2
    css = (ROOT / "www" / "style.css").read_text(encoding="utf-8")
    assert ".login-mark" in css and ".brand-mark" in css and "object-fit: contain" in css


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
    client = gw.client
    headers = login(client)
    user = create_user(client, headers, "sse-user")
    tok = create_token(client, headers, user["id"])
    raw = tok["token"]

    with client.stream("GET", "/api/admin/stream", headers=headers) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]
        lines = resp.iter_lines()
        # First event is the initial snapshot.
        assert next(lines) == "event: snapshot"
        data = json.loads(next(lines).removeprefix("data: "))
        assert "metrics" in data

        # Trigger a proxy request while the admin stream is open.
        proxied = client.get("/openvino/v1/models", headers=auth_header(raw))
        assert proxied.status_code == 200

        # Read until the live request event arrives.
        event_type = ""
        for _ in range(30):
            line = next(lines)
            if line.startswith("event: "):
                event_type = line.removeprefix("event: ")
            elif line.startswith("data: ") and event_type == "request":
                record = json.loads(line.removeprefix("data: "))
                assert record["status"] == 200
                assert record["user_name"] == "sse-user"
                assert record["token_prefix"] == tok["prefix"]
                assert record["backend"] == "openvino"
                break
        else:
            pytest.fail("No live request event received on admin SSE stream")
