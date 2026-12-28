"""Device enrollment, scoped ingest, fleet views and wake-up command delivery."""

import asyncio
import base64
import binascii
from contextlib import aclosing
import json
import re
import secrets
import time
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
import httpx
from starlette.concurrency import run_in_threadpool

from app.auth import COOKIE, digest
from app.db import event, row_json
from app.geo import ble_fix, witness_fix
from app.history import (
    build_history, export_filename, parse_list, render_export, resolve_range,
)
from app.ingest import normalize, wire_data
from app.models import Ack, Anchor, Command, Connector, Device, Report, Token, TokenLabel

COMMAND_TTL = 7 * 86400
DELIVERY_LEASE = 180
STREAM_KEEPALIVE = 25
TOKEN_COLUMNS = "id, label, prefix, device_id, connector_id, created_at, revoked_at"
DEVICE_SQL = """
    SELECT d.*, r.ts AS last_seen, r.telemetry, f.ts AS fix_ts, f.lat, f.lon,
           f.accuracy_m, f.source, f.attribution,
           (SELECT count(*) FROM commands c
            WHERE c.device_id=d.id AND c.status='pending' AND c.expires_at>?) AS pending_commands
    FROM devices d
    LEFT JOIN reports r ON r.id=(
        SELECT id FROM reports WHERE device_id=d.id ORDER BY ts DESC, id DESC LIMIT 1
    )
    LEFT JOIN reports f ON f.id=(
        SELECT id FROM reports WHERE device_id=d.id AND source IS NOT NULL ORDER BY ts DESC, id DESC LIMIT 1
    )
"""


class DeviceEventStream(StreamingResponse):
    async def __call__(self, scope, receive, send):
        async with aclosing(self.body_iterator):
            await super().__call__(scope, receive, send)


def device_capabilities(category, fmd_upstream, live_connected):
    recovery = ["lost_mode", "lock_notice"]
    if category in {"phone", "tablet"} and fmd_upstream:
        return ["ring_fmd", "locate_fmd", *recovery, *(["ring_native"] if live_connected else [])]
    if category in {"laptop", "desktop", "workstation", "phone", "tablet"}:
        return ["ring_native", "locate", *recovery]
    if category in {"server", "router", "iot", "other"}:
        return ["locate", *recovery]
    return ["locate"]


def device_json(row, now, settings, bus):
    data = row_json(row, "telemetry", "attribution")
    for field in ("last_seen", "fix_ts"):
        age = max(0, now - data[field]) if data[field] is not None else None
        name = "freshness" if field == "last_seen" else "fix_freshness"
        data[name] = (
            "unknown" if age is None else "fresh" if age < settings.fresh_max_seconds
            else "stale" if age < settings.stale_max_seconds else "old"
        )
    live = bus.is_connected(data["id"])
    data["live_connected"] = live
    data["capabilities"] = device_capabilities(data["category"], settings.fmd_upstream, live)
    data["battery_pct"] = (data["telemetry"] or {}).get("battery_pct")
    return data


def required(row, message="Resource not found"):
    if row is None:
        raise HTTPException(404, message)
    return row


def credentials(request, *, basic=False):
    scheme, _, secret = request.headers.get("Authorization", "").partition(" ")
    if basic and scheme.lower() == "basic":
        try:
            user, colon, secret = base64.b64decode(secret, validate=True).decode("ascii").partition(":")
        except (ValueError, binascii.Error):
            secret = ""
        else:
            if not (user and colon):
                secret = ""
    elif scheme.lower() != "bearer":
        secret = ""
    if not secret.startswith("find_") or len(secret) != 48:
        raise HTTPException(401, "Device or connector token required", headers={"WWW-Authenticate": "Bearer"})
    return digest(secret)


def authorized(conn, hashed, channel, external=None):
    token = conn.execute(
        """SELECT t.device_id, c.device_id AS connector_device_id, c.protocol, c.external_id, c.enabled
           FROM tokens t LEFT JOIN connectors c ON c.id=t.connector_id
           WHERE t.digest=? AND t.revoked_at IS NULL""",
        (hashed,),
    ).fetchone()
    if token is None:
        raise HTTPException(401, "Invalid or revoked token", headers={"WWW-Authenticate": "Bearer"})
    if token["device_id"] and channel in {"checkin", "commands", "owntracks", "osmand"}:
        return token["device_id"]
    if token["enabled"] and token["protocol"] == channel:
        if token["external_id"] is None or token["external_id"] == external:
            return token["connector_device_id"]
    raise HTTPException(403, "Token scope does not permit this report")


def fix_values(fix):
    return (fix.lat, fix.lon, fix.accuracy_m, fix.source, json.dumps(fix.attribution)) if fix else (None,) * 5


def save_report(conn, target, ts, now, channel, telemetry, fix):
    return conn.execute(
        """INSERT INTO reports
           (device_id, ts, received_at, channel, telemetry, lat, lon, accuracy_m, source, attribution)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id, ts, channel) DO NOTHING""",
        (target, ts, now, channel, json.dumps(telemetry), *fix_values(fix)),
    ).rowcount == 1


def propagate_ble(conn, observer, ts, now, beacons, fix):
    if not beacons:
        return
    strongest = {}
    for beacon in beacons:
        ident = beacon["id"].casefold()
        strongest[ident] = max(beacon["rssi"], strongest.get(ident, -127))
    tags = conn.execute(
        """SELECT id, beacon_id FROM devices
           WHERE category='ble_tag' AND id!=? AND beacon_id IN (SELECT value FROM json_each(?))""",
        (observer["id"], json.dumps(list(strongest))),
    )
    channel = f"ble:{observer['id']}"
    for tag in tags:
        fix_for_tag = ble_fix(observer["id"], observer["name"], fix, strongest[tag["beacon_id"]])
        inserted = save_report(conn, tag["id"], ts, now, channel, {}, fix_for_tag)
        if not inserted:
            conn.execute(
                """UPDATE reports SET lat=?,lon=?,accuracy_m=?,source=?,attribution=?
                   WHERE device_id=? AND ts=? AND channel=?""",
                (*fix_values(fix_for_tag), tag["id"], ts, channel),
            )


def backfill_witnesses(conn, observer, ts, now, telemetry, fix):
    if not (telemetry.get("bssids") or telemetry.get("ssid") or telemetry.get("public_ip")):
        return
    phone = {
        "device_id": observer["id"], "name": observer["name"], "ts": ts,
        "lat": fix.lat, "lon": fix.lon, "accuracy_m": fix.accuracy_m, "telemetry": json.dumps(telemetry),
    }
    candidates = conn.execute(
        """SELECT r.id, r.device_id, r.ts, r.telemetry, d.name
           FROM reports r JOIN devices d ON d.id=r.device_id
           WHERE r.device_id!=? AND r.channel='checkin' AND (r.source IS NULL OR r.source IN ('ip','derp'))
           AND r.ts BETWEEN ? AND ?""", (observer["id"], ts - 600, ts + 600),
    ).fetchall()
    for candidate in candidates:
        data = json.loads(candidate["telemetry"])
        macs = {ap["mac"].casefold() for ap in data.get("bssids", [])}
        if inherited := witness_fix(phone, macs, data.get("ssid"), data.get("network_type"), data.get("public_ip")):
            conn.execute("UPDATE reports SET lat=?,lon=?,accuracy_m=?,source=?,attribution=? WHERE id=?",
                         (*fix_values(inherited), candidate["id"]))
            propagate_ble(
                conn, {"id": candidate["device_id"], "name": candidate["name"]},
                candidate["ts"], now, data.get("ble_beacons"), inherited,
            )


def learn_anchor_from_gps(conn, observer, now, telemetry, fix):
    if fix.accuracy_m is not None and fix.accuracy_m > 150:
        return
    bssids = sorted({ap["mac"].lower() for ap in telemetry.get("bssids", []) if ap.get("mac")})
    gws = [telemetry["gateway_mac"].lower()] if telemetry.get("gateway_mac") else []
    ips = [str(telemetry["public_ip"])] if telemetry.get("public_ip") else []
    ssids = [telemetry["ssid"]] if telemetry.get("ssid") else []
    if not (bssids or gws or ips):
        return
    aid = f"auto_{observer['id'][:12]}"
    conn.execute(
        """INSERT INTO anchors(id,name,lat,lon,accuracy_m,bssids,ssids,gateway_macs,public_ips,auto_learned,updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
           ON CONFLICT(id) DO UPDATE SET
             lat=excluded.lat, lon=excluded.lon, accuracy_m=excluded.accuracy_m,
             bssids=excluded.bssids, ssids=excluded.ssids,
             gateway_macs=excluded.gateway_macs, public_ips=excluded.public_ips,
             updated_at=excluded.updated_at""",
        (aid, f"Auto · {observer['name']}", fix.lat, fix.lon, max(25.0, float(fix.accuracy_m or 30.0)),
         json.dumps(bssids), json.dumps(ssids), json.dumps(gws), json.dumps(ips), now),
    )


def apply_report(request, db, hashed, channel, report, external=None, extra=None):
    with db.connect() as conn:
        target = authorized(conn, hashed, channel, external)
    if report is None:
        with db.connect(write=True) as conn:
            target = authorized(conn, hashed, channel, external)
            event(conn, f"owntracks_{extra['kind']}", target)
        return {}

    if report.device_id and report.device_id != target:
        raise HTTPException(403, "Token is scoped to a different device")
    settings = request.app.state.settings
    now = time.time()
    ts = report.ts.timestamp() if report.ts is not None else now
    if settings.history_days > 0 and ts < now - settings.history_days * 86400:
        raise HTTPException(422, "Report is older than the retention window")
    if report.public_ip is None:
        raw_ip = (
            request.headers.get("cf-connecting-ip")
            or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        )
        if raw_ip:
            try:
                from ipaddress import ip_address
                parsed = ip_address(raw_ip)
                if parsed.is_global:
                    report = report.model_copy(update={"public_ip": parsed})
            except ValueError:
                pass
    telemetry = report.model_dump(
        mode="json", exclude={"device_id", "ts", "lat", "lon", "accuracy_m"}, exclude_none=True,
    )
    telemetry.update(extra or {})
    resolver = request.app.state.resolver
    primary = resolver.primary(report, channel)
    with db.connect(write=True) as conn:
        # Revocations or connector changes during the lookup take effect before writes.
        if authorized(conn, hashed, channel, external) != target:
            raise HTTPException(403, "Connector routing changed")
        fix = primary or resolver.witness(conn, target, ts, report) or resolver.anchor(conn, report, ts) or resolver.coarse(report)
        inserted = save_report(conn, target, ts, now, channel, telemetry, fix)
        if inserted and fix:
            observer = conn.execute("SELECT id,name,category FROM devices WHERE id=?", (target,)).fetchone()
            propagate_ble(conn, observer, ts, now, telemetry.get("ble_beacons"), fix)
            if fix.source == "gps" and observer["category"] in {"phone", "tablet"}:
                backfill_witnesses(conn, observer, ts, now, telemetry, fix)
                learn_anchor_from_gps(conn, observer, now, telemetry, fix)
        if not inserted:
            saved = conn.execute(
                "SELECT source FROM reports WHERE device_id=? AND ts=? AND channel=?", (target, ts, channel)
            ).fetchone()
        source = (fix.source if fix else None) if inserted else saved["source"]
    return {"device_id": target, "ts": ts, "source": source, "duplicate": not inserted}


def register_routes(app, DB, Admin):
    def device_rows(db, now, device_id=None):
        with db.connect() as conn:
            if device_id is not None:
                return [required(conn.execute(DEVICE_SQL + " WHERE d.id=?", (now, device_id)).fetchone())]
            return conn.execute(DEVICE_SQL + " ORDER BY d.name COLLATE NOCASE, d.id", (now,)).fetchall()

    async def device_views(db, device_id=None):
        now = time.time()
        rows = await run_in_threadpool(device_rows, db, now, device_id)
        return [device_json(row, now, app.state.settings, app.state.command_bus) for row in rows]

    @app.get("/api/admin/meta")
    def meta(admin: Admin):
        settings = app.state.settings
        return {
            "freshness_thresholds": {
                "fresh_max_seconds": settings.fresh_max_seconds,
                "stale_max_seconds": settings.stale_max_seconds,
            },
            "carrier_host": app.state.carrier_host,
        }

    @app.get("/api/admin/devices")
    async def devices(admin: Admin, db: DB):
        return await device_views(db)

    @app.get("/api/admin/devices/{device_id}")
    async def device_detail(device_id: str, admin: Admin, db: DB):
        return (await device_views(db, device_id))[0]

    @app.post("/api/admin/devices", status_code=201)
    @app.put("/api/admin/devices/{device_id}")
    def write_device(data: Device, request: Request, admin: Admin, db: DB):
        device_id = request.path_params.get("device_id")
        values = (data.name, data.category, data.expected_interval_s, data.notes, data.beacon_id)
        with db.connect(write=True) as conn:
            if device_id is None:
                device_id = uuid4().hex
                conn.execute(
                    "INSERT INTO devices(id,name,category,expected_interval_s,notes,beacon_id,created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", (device_id, *values, time.time()),
                )
                event(conn, "device_created", device_id)
            else:
                changed = conn.execute(
                    "UPDATE devices SET name=?,category=?,expected_interval_s=?,notes=?,beacon_id=? WHERE id=?",
                    (*values, device_id),
                ).rowcount
                if not changed:
                    raise HTTPException(404, "Device not found")
                event(conn, "device_updated", device_id)
        return {"id": device_id, **data.model_dump()}

    @app.delete("/api/admin/devices/{device_id}", status_code=204)
    def delete_device(device_id: str, admin: Admin, db: DB):
        with db.connect(write=True) as conn:
            if not conn.execute("DELETE FROM devices WHERE id=?", (device_id,)).rowcount:
                raise HTTPException(404, "Device not found")
            event(conn, "device_deleted", device_id)
        return Response(status_code=204)

    @app.get("/api/admin/history")
    def history_explorer(
        admin: Admin, db: DB,
        from_ts: str | None = None, to_ts: str | None = None,
        hours: Annotated[int | None, Query(ge=1)] = None,
        device_ids: str | None = None, sources: str | None = None,
        max_accuracy_m: Annotated[float | None, Query(ge=0)] = None,
        include_no_fix: bool = False,
        max_points: Annotated[int, Query(ge=0)] = 5000,
    ):
        """Unified multi-device history with exact second-level time bounds."""
        start, end = resolve_range(from_ts, to_ts, hours)
        with db.connect() as conn:
            return build_history(
                conn, device_ids=parse_list(device_ids), from_ts=start, to_ts=end,
                sources=parse_list(sources), max_accuracy_m=max_accuracy_m,
                include_no_fix=include_no_fix, max_points=max_points,
            )

    @app.get("/api/admin/history/export")
    def history_export(
        admin: Admin, db: DB,
        format: Literal["gpx", "geojson", "csv", "json"] = "geojson",
        raw: bool = True,
        from_ts: str | None = None, to_ts: str | None = None,
        hours: Annotated[int | None, Query(ge=1)] = None,
        device_ids: str | None = None, sources: str | None = None,
        max_accuracy_m: Annotated[float | None, Query(ge=0)] = None,
        include_no_fix: bool = False,
        max_points: Annotated[int | None, Query(ge=0)] = None,
    ):
        """Export filtered history as GPX 1.1, GeoJSON, CSV or JSON."""
        start, end = resolve_range(from_ts, to_ts, hours)
        selected = parse_list(device_ids)
        limit = 0 if raw else (5000 if max_points is None else max_points)
        with db.connect() as conn:
            payload = build_history(
                conn, device_ids=selected, from_ts=start, to_ts=end,
                sources=parse_list(sources), max_accuracy_m=max_accuracy_m,
                include_no_fix=include_no_fix, max_points=limit,
            )
        content, media_type = render_export(payload, format)
        filename = export_filename(payload, format, selected)
        return Response(
            content=content, media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/admin/devices/{device_id}/history")
    def history(
        device_id: str, admin: Admin, db: DB,
        hours: Annotated[int | None, Query(ge=1)] = None,
        from_ts: str | None = None, to_ts: str | None = None,
        sources: str | None = None,
        max_accuracy_m: Annotated[float | None, Query(ge=0)] = None,
        include_no_fix: bool = False,
        max_points: Annotated[int, Query(ge=0)] = 5000,
    ):
        """Backward-compatible per-device list[dict] history with optional unified filters."""
        legacy_only = (
            from_ts is None and to_ts is None and sources is None
            and max_accuracy_m is None and not include_no_fix and max_points == 5000
        )
        start, end = resolve_range(
            from_ts, to_ts, hours if (from_ts is None and to_ts is None) else None
        )
        if legacy_only and start is None and end is None:
            end = time.time()
            start = end - 24 * 3600
        with db.connect() as conn:
            required(conn.execute("SELECT 1 FROM devices WHERE id=?", (device_id,)).fetchone())
            payload = build_history(
                conn, device_ids=[device_id], from_ts=start, to_ts=end,
                sources=parse_list(sources), max_accuracy_m=max_accuracy_m,
                include_no_fix=include_no_fix, max_points=max_points,
                legacy_source_only=legacy_only,
            )
        return payload["devices"][0]["points"] if payload["devices"] else []

    @app.get("/api/admin/connectors")
    def connectors(admin: Admin, db: DB):
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM connectors ORDER BY name,id")
            return [dict(row) for row in rows]

    @app.post("/api/admin/connectors", status_code=201)
    @app.put("/api/admin/connectors/{connector_id}")
    def write_connector(data: Connector, request: Request, admin: Admin, db: DB):
        connector_id = request.path_params.get("connector_id")
        values = (data.name, data.protocol, data.device_id, data.external_id, data.enabled)
        with db.connect(write=True) as conn:
            if connector_id is None:
                connector_id = uuid4().hex
                conn.execute("INSERT INTO connectors VALUES (?, ?, ?, ?, ?, ?)", (connector_id, *values))
                event(conn, "connector_created", connector_id)
            else:
                previous = required(conn.execute(
                    "SELECT protocol, device_id, external_id FROM connectors WHERE id=?", (connector_id,)
                ).fetchone())
                conn.execute(
                    "UPDATE connectors SET name=?,protocol=?,device_id=?,external_id=?,enabled=? WHERE id=?",
                    (*values, connector_id),
                )
                if tuple(previous) != (data.protocol, data.device_id, data.external_id):
                    conn.execute(
                        "UPDATE tokens SET revoked_at=? WHERE connector_id=? AND revoked_at IS NULL",
                        (time.time(), connector_id),
                    )
                event(conn, "connector_updated", connector_id)
        return {"id": connector_id, **data.model_dump()}

    @app.delete("/api/admin/connectors/{connector_id}", status_code=204)
    def delete_connector(connector_id: str, admin: Admin, db: DB):
        with db.connect(write=True) as conn:
            if not conn.execute("DELETE FROM connectors WHERE id=?", (connector_id,)).rowcount:
                raise HTTPException(404, "Connector not found")
            event(conn, "connector_deleted", connector_id)
        return Response(status_code=204)

    @app.get("/api/admin/tokens")
    def tokens(admin: Admin, db: DB):
        with db.connect() as conn:
            return [dict(row) for row in conn.execute(
                f"SELECT {TOKEN_COLUMNS} FROM tokens ORDER BY created_at DESC"
            )]

    @app.post("/api/admin/tokens", status_code=201)
    def create_token(data: Token, admin: Admin, db: DB):
        ident, secret = uuid4().hex, "find_" + secrets.token_urlsafe(32)
        with db.connect(write=True) as conn:
            conn.execute(
                """INSERT INTO tokens(id,label,digest,prefix,device_id,connector_id,created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (ident, data.label, digest(secret), secret[:12], data.device_id, data.connector_id, time.time()),
            )
            event(conn, "token_created", ident)
        return {"id": ident, "token": secret, "prefix": secret[:12]}

    @app.patch("/api/admin/tokens/{token_id}")
    def rename_token(token_id: str, data: TokenLabel, admin: Admin, db: DB):
        with db.connect(write=True) as conn:
            if not conn.execute("UPDATE tokens SET label=? WHERE id=?", (data.label, token_id)).rowcount:
                raise HTTPException(404, "Token not found")
            event(conn, "token_renamed", token_id)
        return {"id": token_id, "label": data.label}

    @app.delete("/api/admin/tokens/{token_id}", status_code=204)
    def revoke_token(token_id: str, admin: Admin, db: DB):
        with db.connect(write=True) as conn:
            required(conn.execute("SELECT 1 FROM tokens WHERE id=?", (token_id,)).fetchone())
            if conn.execute(
                "UPDATE tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (time.time(), token_id)
            ).rowcount:
                event(conn, "token_revoked", token_id)
        return Response(status_code=204)

    @app.get("/api/admin/events")
    def events(admin: Admin, db: DB, limit: Annotated[int, Query(ge=1, le=500)] = 100):
        with db.connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))]

    @app.post("/api/v1/checkin")
    def checkin(data: Report, request: Request, db: DB):
        return apply_report(request, db, credentials(request), "checkin", data)

    def stream_target(db, hashed):
        with db.connect() as conn:
            return authorized(conn, hashed, "commands")

    def stream_backlog(db, hashed):
        with db.connect() as conn:
            target = authorized(conn, hashed, "commands")
            rows = conn.execute(
                """SELECT id, type, status, payload FROM commands
                   WHERE device_id=? AND status='pending' AND expires_at>?
                   ORDER BY created_at, rowid""", (target, time.time()),
            ).fetchall()
        return [row_json(row, "payload") for row in rows]

    @app.get("/api/device/stream")
    async def device_stream(request: Request, db: DB):
        hashed = credentials(request)
        target = await run_in_threadpool(stream_target, db, hashed)

        async def events():
            with app.state.command_bus.subscribe(target) as queue:
                try:
                    backlog = await run_in_threadpool(stream_backlog, db, hashed)
                except HTTPException:
                    return
                replayed = {command["id"] for command in backlog}
                if not backlog:
                    yield ": connected\n\n"
                for command in backlog:
                    yield f"event: command\ndata: {json.dumps(command)}\n\n"
                while True:
                    try:
                        command = await asyncio.wait_for(queue.get(), STREAM_KEEPALIVE)
                    except TimeoutError:
                        command = None
                        keepalive = True
                    else:
                        keepalive = False
                        if command is None:
                            return
                    try:
                        await run_in_threadpool(stream_target, db, hashed)
                    except HTTPException:
                        return
                    if keepalive:
                        yield ": keepalive\n\n"
                    elif command["id"] in replayed:
                        replayed.discard(command["id"])
                    else:
                        yield f"event: command\ndata: {json.dumps(command)}\n\n"

        return DeviceEventStream(
            events(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"},
        )

    @app.post("/ingest/{protocol}")
    @app.get("/ingest/{protocol}")
    def ingest(
        protocol: Literal["owntracks", "osmand", "fmdn", "fmd"], request: Request,
        db: DB, data: Annotated[dict, Depends(wire_data)],
    ):
        if request.method == "GET" and protocol != "osmand":
            raise HTTPException(405, "Use POST", headers={"Allow": "POST"})
        hashed = credentials(request, basic=protocol in ("owntracks", "osmand"))
        if protocol == "owntracks" and "tid" not in data and request.headers.get("X-Limit-D"):
            data["tid"] = request.headers["X-Limit-D"]
        external, report, extra = normalize(protocol, data)
        result = apply_report(request, db, hashed, protocol, report, external, extra)
        return [] if protocol == "owntracks" else result

    @app.get("/api/admin/devices/{device_id}/commands")
    def command_history(device_id: str, admin: Admin, db: DB):
        now = time.time()
        with db.connect() as conn:
            required(conn.execute("SELECT 1 FROM devices WHERE id=?", (device_id,)).fetchone())
            rows = conn.execute(
                "SELECT * FROM commands WHERE device_id=? ORDER BY created_at DESC, rowid DESC LIMIT 50", (device_id,)
            ).fetchall()
        result = []
        for row in rows:
            command = row_json(row, "payload")
            if command["status"] == "pending" and command["expires_at"] <= now:
                command["status"] = "expired"
            result.append(command)
        return result

    def store_command(device_id, data, db):
        ident, now = uuid4().hex, time.time()
        payload = data.payload.model_dump(exclude_none=True)
        allowed = {
            "ring": {"duration_s"}, "locate_now": set(), "lost_mode": {"enabled", "message"},
            "lock_notice": {"message"}, "cancel": set(),
        }[data.type]
        if payload.keys() - allowed:
            raise HTTPException(422, "Unsupported payload for this command")
        with db.connect(write=True) as conn:
            required(conn.execute("SELECT 1 FROM devices WHERE id=?", (device_id,)).fetchone())
            if data.type == "cancel":
                conn.execute(
                    "UPDATE commands SET status='cancelled',finished_at=? "
                    "WHERE device_id=? AND status='pending' AND expires_at>?", (now, device_id, now),
                )
            if data.type == "lost_mode":
                payload.setdefault("enabled", True)
                conn.execute("UPDATE devices SET lost_mode=? WHERE id=?", (payload["enabled"], device_id))
            conn.execute(
                "INSERT INTO commands(id,device_id,type,payload,created_at,expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (ident, device_id, data.type, json.dumps(payload), now, now + COMMAND_TTL),
            )
            event(conn, "command_queued", device_id, data.type)
        return {"id": ident, "status": "pending", "type": data.type, "payload": payload}

    @app.post("/api/admin/devices/{device_id}/command", status_code=201)
    async def send_command(device_id: str, data: Command, admin: Admin, db: DB):
        command = await run_in_threadpool(store_command, device_id, data, db)
        app.state.command_bus.publish(device_id, command)
        return command

    @app.get("/api/v1/commands/next")
    def next_command(request: Request, db: DB):
        hashed, now = credentials(request), time.time()
        with db.connect(write=True) as conn:
            target = authorized(conn, hashed, "commands")
            row = conn.execute(
                """SELECT * FROM commands WHERE device_id=? AND status='pending' AND expires_at>?
                   ORDER BY created_at, rowid LIMIT 1""", (target, now),
            ).fetchone()
            if row is None or (row["delivery_until"] or 0) > now:
                return Response(status_code=204)
            conn.execute(
                "UPDATE commands SET delivered_at=COALESCE(delivered_at,?), delivery_until=? WHERE id=?",
                (now, now + DELIVERY_LEASE, row["id"]),
            )
        command = row_json(row, "payload")
        return {key: command[key] for key in ("id", "type", "payload", "expires_at")}

    @app.post("/api/v1/commands/{cmd_id}/ack")
    def acknowledge(cmd_id: str, data: Ack, request: Request, db: DB):
        hashed, now = credentials(request), time.time()
        with db.connect(write=True) as conn:
            target = authorized(conn, hashed, "commands")
            row = required(conn.execute(
                "SELECT * FROM commands WHERE id=? AND device_id=?", (cmd_id, target),
            ).fetchone(), "Command not found")
            if row["status"] == data.status and row["detail"] == data.detail:
                return {"id": cmd_id, "status": data.status}
            if row["status"] != "pending" or row["delivered_at"] is None:
                raise HTTPException(409, "Command is already closed or has not been delivered")
            conn.execute(
                "UPDATE commands SET status=?,detail=?,finished_at=? WHERE id=?",
                (data.status, data.detail, now, cmd_id),
            )
            event(conn, "command_" + data.status, target, row["type"])
        return {"id": cmd_id, "status": data.status}

    @app.get("/api/admin/anchors")
    def list_anchors(admin: Admin, db: DB):
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM anchors ORDER BY auto_learned ASC, updated_at DESC").fetchall()
        return [row_json(r, "bssids", "ssids", "gateway_macs", "public_ips") for r in rows]

    @app.post("/api/admin/anchors", status_code=201)
    def create_anchor(data: Anchor, admin: Admin, db: DB):
        ident, now = uuid4().hex, time.time()
        bssids = {m.lower() for m in data.bssids if m}
        ssids = {s for s in data.ssids if s}
        gws = {m.lower() for m in data.gateway_macs if m}
        ips = {ip for ip in data.public_ips if ip}
        with db.connect(write=True) as conn:
            if data.from_device_id:
                row = conn.execute(
                    "SELECT telemetry FROM reports WHERE device_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                    (data.from_device_id,),
                ).fetchone()
                if row:
                    tel = json.loads(row["telemetry"])
                    bssids.update(ap["mac"].lower() for ap in tel.get("bssids", []) if ap.get("mac"))
                    if tel.get("ssid"):
                        ssids.add(tel["ssid"])
                    if tel.get("gateway_mac"):
                        gws.add(tel["gateway_mac"].lower())
                    if tel.get("public_ip"):
                        ips.add(str(tel["public_ip"]))
            conn.execute(
                """INSERT INTO anchors(id,name,lat,lon,accuracy_m,bssids,ssids,gateway_macs,public_ips,auto_learned,updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (ident, data.name, data.lat, data.lon, data.accuracy_m,
                 json.dumps(sorted(bssids)), json.dumps(sorted(ssids)),
                 json.dumps(sorted(gws)), json.dumps(sorted(ips)), now),
            )
            event(conn, "anchor_created", ident, data.name)
            row = conn.execute("SELECT * FROM anchors WHERE id=?", (ident,)).fetchone()
        return row_json(row, "bssids", "ssids", "gateway_macs", "public_ips")

    @app.delete("/api/admin/anchors/{anchor_id}", status_code=204)
    def delete_anchor(anchor_id: str, admin: Admin, db: DB):
        with db.connect(write=True) as conn:
            cur = conn.execute("DELETE FROM anchors WHERE id=?", (anchor_id,))
            if cur.rowcount == 0:
                raise HTTPException(404, "Anchor not found")
            event(conn, "anchor_deleted", anchor_id)

    @app.get("/api/admin/bridges")
    def bridge_status(admin: Admin, request: Request):
        settings = request.app.state.settings
        out = {}
        for key, upstream, mount in (
            ("fmd", settings.fmd_upstream, "/fmd/"),
            ("fmdn", settings.fmdn_upstream, "/api/admin/bridges/fmdn/"),
        ):
            up = False
            if upstream:
                try:
                    r = httpx.get(upstream.rstrip("/") + "/", timeout=1.5)
                    up = r.status_code < 500
                except httpx.HTTPError:
                    up = False
            out[key] = {"configured": bool(upstream), "up": up, "url": mount}
        return out

    async def _proxy_to(request: Request, upstream: str, subpath: str, rewrite_prefix: str = ""):
        if not upstream:
            raise HTTPException(503, "Bridge not configured")
        target_url = upstream.rstrip("/") + "/" + subpath.lstrip("/")
        if request.url.query:
            target_url += "?" + request.url.query
        body = await request.body()
        hop = {"host", "connection", "content-length", "transfer-encoding", "keep-alive", "cookie"}
        fwd_headers = {k: v for k, v in request.headers.items() if k.lower() not in hop}
        if rewrite_prefix:
            fwd_headers["X-Forwarded-Prefix"] = rewrite_prefix
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            try:
                resp = await client.request(request.method, target_url, content=body, headers=fwd_headers)
            except httpx.HTTPError:
                raise HTTPException(502, "Bridge unreachable") from None
        resp_headers = {
            k: v for k, v in resp.headers.items()
            if k.lower() not in {"content-encoding", "transfer-encoding", "connection", "content-length"}
        }
        content = resp.content
        if rewrite_prefix:
            loc_key = next((k for k in resp_headers if k.lower() == "location"), None)
            if loc_key and resp_headers[loc_key].startswith("/") and not resp_headers[loc_key].startswith(rewrite_prefix):
                resp_headers[loc_key] = rewrite_prefix + resp_headers[loc_key]
            ctype = resp.headers.get("content-type", "").lower()
            if "text/html" in ctype:
                text = content.decode("utf-8", errors="replace")
                text = re.sub(
                    r"""(\b(?:href|src|action|hx-get|hx-post|hx-put|hx-delete|hx-patch|hx-boost|data-url)\s*=\s*["'])(/(?!/)[^"']*)""",
                    lambda m: m.group(1) + (m.group(2) if m.group(2).startswith(rewrite_prefix) else rewrite_prefix + m.group(2)),
                    text,
                )
                content = text.encode("utf-8")
            elif "javascript" in ctype or "text/css" in ctype:
                text = content.decode("utf-8", errors="replace")
                text = re.sub(
                    r"""(["'`])(/(?:api|static|devices|settings|forwarding|firmware|tools|logs|config|auth|ws)\b)""",
                    lambda m: m.group(1) + rewrite_prefix + m.group(2),
                    text,
                )
                content = text.encode("utf-8")
        return Response(content=content, status_code=resp.status_code, headers=resp_headers)

    @app.api_route("/fmd", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])
    @app.api_route("/fmd/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])
    async def proxy_fmd(request: Request, path: str = ""):
        return await _proxy_to(request, request.app.state.settings.fmd_upstream, path)

    # FMD Server 0.16 web UI hardcodes root-relative /api/v1/command (missing ./ prefix)
    # when mounted under /fmd/. Proxy non-conflicting FMD v1 endpoints transparently.
    for _fmd_path in ("command", "commandLogs", "picture", "pictures", "locations", "location", "push"):
        def _make_fmd_compat(ep: str):
            async def _handler(request: Request):
                return await _proxy_to(request, request.app.state.settings.fmd_upstream, f"api/v1/{ep}")
            return _handler

        app.add_api_route(
            f"/api/v1/{_fmd_path}",
            _make_fmd_compat(_fmd_path),
            methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        )

    @app.api_route("/api/admin/bridges/fmdn", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    @app.api_route("/api/admin/bridges/fmdn/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    async def proxy_fmdn(request: Request, admin: Admin, path: str = ""):
        return await _proxy_to(
            request,
            request.app.state.settings.fmdn_upstream,
            path,
            rewrite_prefix="/api/admin/bridges/fmdn",
        )

    @app.api_route("/vnc/{path:path}", methods=["GET", "HEAD"])
    async def proxy_fmdn_vnc(request: Request, admin: Admin, path: str):
        return await _proxy_to(request, request.app.state.settings.fmdn_upstream, f"vnc/{path}")

    async def _proxy_fmdn_ws(ws: WebSocket, upstream_path: str):
        cookie = ws.cookies.get(COOKIE, "")
        if not cookie or len(cookie) > 100:
            await ws.close(code=1008)
            return
        with ws.app.state.db.connect() as conn:
            current = conn.execute(
                "SELECT 1 FROM sessions WHERE digest=? AND expires_at>? AND credential_version=?",
                (digest(cookie), time.time(), ws.app.state.credential_version),
            ).fetchone()
        if current is None:
            await ws.close(code=1008)
            return
        upstream = ws.app.state.settings.fmdn_upstream
        if not upstream:
            await ws.close(code=1011)
            return
        import websockets as ws_lib

        ws_url = upstream.replace("http://", "ws://").replace("https://", "wss://").rstrip("/") + "/" + upstream_path.lstrip("/")
        subprotos = [p.strip() for p in ws.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
        try:
            async with ws_lib.connect(ws_url, subprotocols=subprotos or None, max_size=None) as up:
                await ws.accept(subprotocol=up.subprotocol)

                async def c2u():
                    try:
                        while True:
                            msg = await ws.receive()
                            if msg["type"] == "websocket.disconnect":
                                break
                            if msg.get("bytes") is not None:
                                await up.send(msg["bytes"])
                            elif msg.get("text") is not None:
                                await up.send(msg["text"])
                    except WebSocketDisconnect:
                        pass

                async def u2c():
                    try:
                        async for data in up:
                            if isinstance(data, bytes):
                                await ws.send_bytes(data)
                            else:
                                await ws.send_text(data)
                    except Exception:
                        pass

                t1 = asyncio.create_task(c2u())
                t2 = asyncio.create_task(u2c())
                done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                for p in pending:
                    p.cancel()
        except Exception:
            try:
                await ws.close(code=1011)
            except Exception:
                pass

    @app.websocket("/websockify")
    @app.websocket("/vnc/websockify")
    @app.websocket("/api/admin/bridges/fmdn/websockify")
    async def proxy_fmdn_websockify(ws: WebSocket):
        await _proxy_fmdn_ws(ws, "vnc/websockify")

    @app.websocket("/ws/{path:path}")
    @app.websocket("/api/admin/bridges/fmdn/ws/{path:path}")
    async def proxy_fmdn_ws_events(ws: WebSocket, path: str):
        await _proxy_fmdn_ws(ws, f"ws/{path}")
