"""Adapters for wire formats. Scope and device routing live in the API."""

import json
from urllib.parse import parse_qsl

from fastapi import HTTPException, Request

from app.models import Report


async def wire_data(request: Request) -> dict:
    query = dict(request.query_params)
    raw = await request.body() if request.method == "POST" else b""
    if not raw:
        return query
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    try:
        osmand = request.path_params.get("protocol") == "osmand"
        if media == "application/x-www-form-urlencoded" and osmand:
            body = dict(parse_qsl(raw.decode(), max_num_fields=100))
        elif media == "application/json" or raw.startswith(b"{"):
            body = json.loads(raw)
        else:
            raise HTTPException(415, "Expected JSON or OsmAnd form data")
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid ingest body") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Expected an object")
    return query | body if osmand else body


def first(data, *keys):
    for key in keys:
        value = data.get(key)
        if value is not None and value != "":
            return value
    return None


def adapt(protocol, data):
    if protocol == "owntracks":
        kind = data.get("_type")
        external = data.get("tid")
        if kind in ("beacon", "transition", "status", "waypoints", "waypoint", "lwt", "card", "cmd"):
            return external, None, {"kind": kind}
        if kind != "location":
            raise HTTPException(422, "Unsupported OwnTracks message type")
        return external, Report(
            lat=data.get("lat"), lon=data.get("lon"), ts=data.get("tst"),
            accuracy_m=data.get("acc"), battery_pct=data.get("batt"),
            ssid=data.get("SSID") or data.get("ssid"),
            charging={1: False, 2: True, 3: True}.get(data.get("bs")) if isinstance(data.get("bs"), int) else None,
        ), {}
    if protocol == "osmand":
        external = first(data, "id", "deviceid")
        if external is None:
            raise HTTPException(422, "OsmAnd id is required")
        if str(data.get("valid", "true")).lower() in ("false", "0"):
            raise HTTPException(422, "OsmAnd fix is invalid")
        report = Report(
            lat=data.get("lat"), lon=data.get("lon"), ts=data.get("timestamp"),
            accuracy_m=data.get("accuracy"), battery_pct=data.get("batt"),
        )
        return external, report, {key: data[key] for key in ("hdop", "speed") if key in data}

    external = first(data, "device_id", "tag_id", "tracker_id", "id", "deviceId")
    if external is None:
        raise HTTPException(422, "Tracker ID is required")
    report = Report(
        lat=first(data, "lat", "latitude"),
        lon=first(data, "lon", "lng", "longitude"),
        ts=first(data, "ts", "timestamp", "time", "fix_time", "google_timestamp"),
        accuracy_m=first(data, "accuracy_m", "accuracy", "gps_accuracy"),
        battery_pct=first(data, "battery_pct", "battery", "battery_level", "batteryLevel"),
        ssid=first(data, "ssid", "wifi_ssid"),
    )
    return external, report, {
        "reported_name": first(data, "name", "device_name"),
        "status": data.get("status"),
    }


def normalize(protocol, data):
    external, report, extra = adapt(protocol, data)
    if report is not None and report.lat is None:
        raise HTTPException(422, "Ingest reports require a complete fix")
    if external is not None and (
        not isinstance(external, (str, int)) or not 1 <= len(str(external)) <= 256
    ):
        raise HTTPException(422, "Invalid external device ID")
    # Keep adapter metadata scalar and bounded.
    extra = {key: str(value)[:256] for key, value in extra.items() if isinstance(value, (str, int, float))}
    return str(external) if external is not None else None, report, extra
