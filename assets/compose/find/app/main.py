from contextlib import asynccontextmanager
import asyncio
import hmac
import json
import logging
import secrets
import socket
import sqlite3
import threading
import time

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from typing import Annotated
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders

from app.auth import COOKIE, digest, password_parts, verify_password
from app.command_bus import CommandBus
from app.db import Database, event
from app.geo import Resolver
from app.models import Login
from app.settings import ROOT, Settings

MAX_BODY = 65536
LOG = logging.getLogger(__name__)

CSP = (
    "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://cdn.jsdelivr.net https://*.basemaps.cartocdn.com "
    "https://tile.openstreetmap.org https://*.tile.openstreetmap.org https://server.arcgisonline.com; "
    "connect-src 'self' wss:; frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'; object-src 'none'"
)


class Boundaries:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def secured(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                req_path = scope.get("path", "")
                if req_path.startswith("/vnc/") or req_path.startswith("/api/admin/bridges/fmdn"):
                    headers["Content-Security-Policy"] = (
                        "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
                        "style-src 'self' 'unsafe-inline'; "
                        "img-src 'self' data: blob: https://tile.openstreetmap.org https://*.tile.openstreetmap.org https://server.arcgisonline.com; "
                        "connect-src 'self' wss:; frame-src 'self'; frame-ancestors 'self'"
                    )
                else:
                    headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                headers["X-Frame-Options"] = "SAMEORIGIN"
            await send(message)

        request_headers = Headers(scope=scope)
        if scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}:
            if scope["path"].startswith("/api/admin/") and request_headers.get("sec-fetch-site") == "cross-site":
                return await JSONResponse({"detail": "Cross-site request rejected"}, 403)(scope, receive, secured)
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > MAX_BODY:
                    return await JSONResponse({"detail": "Request too large"}, 413)(scope, receive, secured)
                body.extend(chunk)
                if not message.get("more_body"):
                    break

            async def buffered():
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            return await self.app(scope, buffered, secured)
        return await self.app(scope, receive, secured)


def create_app(settings=None, *, transport=None, ip_lookup=None):
    @asynccontextmanager
    async def lifespan(app):
        config = settings or Settings.load()
        if bool(config.admin_username) != bool(config.admin_password_hash):
            raise ValueError("Configure both admin credentials")
        if config.admin_password_hash:
            password_parts(config.admin_password_hash)
        db = Database(config.db_path)
        lookup = ip_lookup
        mmdb = None
        if config.mmdb_path:
            import maxminddb

            mmdb = maxminddb.open_database(config.mmdb_path)

            def lookup(addr):
                return (mmdb.get(addr) or {}).get("location")

        async def maintenance():
            while True:
                try:
                    await run_in_threadpool(db.prune, config.history_days)
                except sqlite3.Error:
                    LOG.exception("Database maintenance failed")
                await asyncio.sleep(3600)

        try:
            await run_in_threadpool(db.initialize)
            with httpx.Client(
                transport=transport, timeout=config.beacondb_timeout_s, trust_env=False,
                headers={"User-Agent": "Fluid-Find/1.0"}, follow_redirects=False,
            ) as http:
                app.state.db = db
                app.state.settings = config
                app.state.carrier_host = config.carrier_host.strip() or socket.gethostname()
                app.state.command_bus = CommandBus()
                app.state.resolver = Resolver(config, http, lookup)
                app.state.credential_version = digest(f"{config.admin_username}\0{config.admin_password_hash}")
                app.state.login_slot = threading.Lock()
                task = asyncio.create_task(maintenance())
                try:
                    yield
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        finally:
            if mmdb is not None:
                mmdb.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Boundaries)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def invalid_input(request, exc):
        # Never echo credential or telemetry values in validation responses.
        errors = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse({"detail": "Invalid request", "errors": errors}, status_code=422)

    @app.exception_handler(sqlite3.IntegrityError)
    async def conflict(request, exc):
        return JSONResponse({"detail": "Duplicate identifier or missing device/connector"}, status_code=409)

    def store(request: Request):
        return request.app.state.db

    DB = Annotated[Database, Depends(store)]

    def session(request: Request, db: DB):
        cookie = request.cookies.get(COOKIE, "")
        if not cookie or len(cookie) > 100:
            raise HTTPException(401, "Sign in required")
        with db.connect() as conn:
            current = conn.execute(
                "SELECT * FROM sessions WHERE digest=? AND expires_at>? AND credential_version=?",
                (digest(cookie), time.time(), app.state.credential_version),
            ).fetchone()
        if current is None:
            raise HTTPException(401, "Sign in required")
        if request.method not in {"GET", "HEAD"}:
            if request.url.path.startswith("/api/admin/bridges/fmdn"):
                sec_site = request.headers.get("Sec-Fetch-Site", "").lower()
                origin = request.headers.get("Origin", "")
                referer = request.headers.get("Referer", "")
                host = request.headers.get("Host", "")
                expected_https = f"https://{host}" if host else ""
                expected_http = f"http://{host}" if host else ""
                same_origin = (
                    sec_site == "same-origin"
                    or (origin and origin in {expected_https, expected_http})
                    or (referer and (referer.startswith(expected_https + "/") or referer.startswith(expected_http + "/")))
                )
                if not same_origin:
                    raise HTTPException(403, "Same-origin request required")
            elif not hmac.compare_digest(
                request.headers.get("X-CSRF-Token", "").encode(), current["csrf"].encode()
            ):
                raise HTTPException(403, "CSRF token required")
        return current

    Admin = Annotated[sqlite3.Row, Depends(session)]

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def ready(db: DB):
        try:
            with db.connect() as conn:
                conn.execute("SELECT id FROM devices LIMIT 1").fetchone()
        except sqlite3.Error:
            raise HTTPException(503, "Database unavailable") from None
        if not app.state.settings.admin_username:
            raise HTTPException(503, "Admin credentials are required")
        return {"status": "ready"}

    @app.post("/api/admin/login")
    def login(data: Login, request: Request, response: Response, db: DB):
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected application/json")
        config = app.state.settings
        if not config.admin_username:
            raise HTTPException(503, "Admin credentials are required")
        # Never trust a client-supplied forwarding header. This is the TCP peer.
        peer = request.client.host if request.client else "unknown"
        if not app.state.login_slot.acquire(blocking=False):
            raise HTTPException(429, "Login busy, retry shortly", headers={"Retry-After": "1"})
        try:
            now = time.time()
            attempts = 0
            if config.lockout_enabled:
                with db.connect() as conn:
                    row = conn.execute(
                        "SELECT failures, until FROM login_attempts WHERE peer=? AND until>?", (peer, now)
                    ).fetchone()
                if row:
                    attempts = row["failures"]
                    if attempts >= config.lockout_attempts:
                        raise HTTPException(429, "Too many login attempts", headers={
                            "Retry-After": str(max(1, int(row["until"] - now + 1))),
                        })
            valid_password = verify_password(data.password, config.admin_password_hash)
            valid_username = hmac.compare_digest(data.username.encode(), config.admin_username.encode())
            if not (valid_password and valid_username):
                with db.connect(write=True) as conn:
                    if config.lockout_enabled:
                        conn.execute(
                            "INSERT OR REPLACE INTO login_attempts VALUES (?, ?, ?)",
                            (peer, attempts + 1, now + config.lockout_seconds),
                        )
                    event(conn, "login_failed")
                raise HTTPException(401, "Invalid credentials")
            cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with db.connect(write=True) as conn:
                conn.execute("DELETE FROM login_attempts WHERE peer=?", (peer,))
                if old := request.cookies.get(COOKIE):
                    conn.execute("DELETE FROM sessions WHERE digest=?", (digest(old),))
                conn.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (
                    digest(cookie), csrf, now + config.session_seconds, app.state.credential_version,
                ))
                event(conn, "login")
            response.set_cookie(
                COOKIE, cookie, max_age=config.session_seconds, secure=True, httponly=True, samesite="strict",
            )
            return {"csrf": csrf}
        finally:
            app.state.login_slot.release()

    @app.get("/api/admin/session")
    def current_session(admin: Admin):
        return {"csrf": admin["csrf"]}

    @app.post("/api/admin/logout", status_code=204)
    def logout(admin: Admin, db: DB):
        with db.connect(write=True) as conn:
            conn.execute("DELETE FROM sessions WHERE digest=?", (admin["digest"],))
            event(conn, "logout")
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return response

    from app.routes import register_routes

    register_routes(app, DB, Admin)
    def serve_asset(filename, media_type):
        body = (ROOT / "www" / filename).read_bytes()

        async def asset():
            return Response(body, media_type=media_type)

        return asset

    for path, filename, media_type in (
        ("/", "index.html", "text/html"),
        ("/static/app.js", "app.js", "text/javascript"),
        ("/static/style.css", "style.css", "text/css"),
        ("/static/login.css", "login.css", "text/css"),
    ):
        app.add_api_route(path, serve_asset(filename, media_type), methods=["GET", "HEAD"])

    return app


app = create_app()
