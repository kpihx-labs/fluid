"""Unified History Explorer: exact-range queries, downsampling and format exports.

All timestamps are UNIX seconds (UTC). ``from_ts`` / ``to_ts`` accept either a
numeric epoch or an ISO-8601 string; naive ISO strings are interpreted as UTC.

Accuracy filtering (``max_accuracy_m``) is strict: when set, only fixes with
``accuracy_m IS NOT NULL AND accuracy_m <= max_accuracy_m`` are returned.
"""

from datetime import datetime, timezone
import csv
import io
import json
import math
import re
import time
from xml.sax.saxutils import escape as xml_escape

from fastapi import HTTPException

EXPORT_FORMATS = ("gpx", "geojson", "csv", "json")
TRAIL_COLORS = (
    "#73e5c7", "#f0bf6a", "#7cb7ff", "#ff8fa3", "#c39bff", "#9be870",
    "#ff9f68", "#5ce1e6", "#f7d774", "#ff7ec9", "#8fa8ff", "#b4f07a",
)
EXTENSIONS = {
    "gpx": ("gpx", "application/gpx+xml"),
    "geojson": ("geojson", "application/geo+json"),
    "csv": ("csv", "text/csv; charset=utf-8"),
    "json": ("json", "application/json"),
}


def parse_timestamp(value):
    """Parse an epoch number or ISO-8601 string into float UNIX seconds."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise HTTPException(422, "Invalid timestamp")
    if isinstance(value, (int, float)):
        ts = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            ts = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.removesuffix("Z").removesuffix("z"))
            except ValueError:
                raise HTTPException(422, "Invalid timestamp") from None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            ts = parsed.timestamp()
    if not math.isfinite(ts) or ts < 0:
        raise HTTPException(422, "Invalid timestamp")
    return ts


def parse_list(value):
    """Parse a comma-separated query parameter into a deduplicated list."""
    if not value:
        return []
    seen = set()
    out = []
    for item in str(value).split(","):
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def resolve_range(from_ts=None, to_ts=None, hours=None):
    """Resolve exact float bounds; ``hours`` is a fallback when no bound is given."""
    start = parse_timestamp(from_ts)
    end = parse_timestamp(to_ts)
    if start is None and end is None and hours is not None:
        end = time.time()
        start = end - hours * 3600
    if start is not None and end is not None and end < start:
        raise HTTPException(422, "to_ts must not be before from_ts")
    return start, end


def iso_utc(ts):
    """ISO-8601 UTC string with second precision and a trailing Z."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact_utc(ts):
    """Compact UTC label for download filenames."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in kilometres between two WGS84 coordinates."""
    radius = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def downsample(points, max_points):
    """Uniformly sample per-device ordered points, always keeping first and last."""
    limit = int(max_points or 0)
    total = len(points)
    if limit <= 0 or total <= limit:
        return list(points)
    if limit == 1:
        return [points[0]]
    indices = {round(i * (total - 1) / (limit - 1)) for i in range(limit)}
    return [points[i] for i in sorted(indices)]


def query_reports(
    conn, *, device_ids=None, from_ts=None, to_ts=None, sources=None,
    max_accuracy_m=None, include_no_fix=False, legacy_source_only=False,
):
    """Return ordered report rows with device metadata for the active filters."""
    clauses, params = [], []
    if device_ids:
        marks = ",".join("?" for _ in device_ids)
        clauses.append(f"r.device_id IN ({marks})")
        params.extend(device_ids)
    if from_ts is not None:
        clauses.append("r.ts >= ?")
        params.append(from_ts)
    if to_ts is not None:
        clauses.append("r.ts <= ?")
        params.append(to_ts)
    if legacy_source_only:
        clauses.append("r.source IS NOT NULL")
    elif not include_no_fix:
        clauses.append("r.lat IS NOT NULL AND r.lon IS NOT NULL AND r.source IS NOT NULL")
    if sources:
        marks = ",".join("?" for _ in sources)
        clauses.append(f"r.source IN ({marks})")
        params.extend(sources)
    if max_accuracy_m is not None:
        # Strict accuracy filter: unknown accuracy is excluded when a cap is set.
        clauses.append("r.accuracy_m IS NOT NULL AND r.accuracy_m <= ?")
        params.append(max_accuracy_m)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return conn.execute(
        f"""SELECT r.device_id, d.name AS device_name, d.category,
                   r.ts, r.received_at, r.lat, r.lon, r.accuracy_m,
                   r.source, r.telemetry, r.attribution
            FROM reports r JOIN devices d ON d.id = r.device_id{where}
            ORDER BY r.device_id, r.ts, r.id""",
        params,
    ).fetchall()


def point_from_row(row, legacy=False):
    telemetry = {}
    if row["telemetry"]:
        try:
            telemetry = json.loads(row["telemetry"]) or {}
        except (ValueError, TypeError):
            telemetry = {}
    battery = telemetry.get("battery_pct")
    attribution = row["attribution"]
    if isinstance(attribution, str):
        try:
            attribution = json.loads(attribution)
        except (ValueError, TypeError):
            attribution = None
    if legacy:
        return {
            "ts": row["ts"], "lat": row["lat"], "lon": row["lon"],
            "accuracy_m": row["accuracy_m"], "source": row["source"],
            "attribution": attribution,
        }
    return {
        "ts": row["ts"], "received_at": row["received_at"],
        "lat": row["lat"], "lon": row["lon"], "accuracy_m": row["accuracy_m"],
        "source": row["source"], "battery": None if battery is None else round(float(battery)),
        "attribution": attribution,
    }


def trail_distance_km(points):
    """Sum Haversine distances across consecutive points with valid coordinates."""
    total = 0.0
    previous = None
    for point in points:
        if point["lat"] is None or point["lon"] is None:
            previous = None
            continue
        if previous is not None:
            total += haversine_km(previous[0], previous[1], point["lat"], point["lon"])
        previous = (point["lat"], point["lon"])
    return round(total, 6)


def build_history(
    conn, *, device_ids=None, from_ts=None, to_ts=None, sources=None,
    max_accuracy_m=None, include_no_fix=False, max_points=5000,
    legacy_source_only=False,
):
    """Build the unified structured history payload."""
    rows = query_reports(
        conn, device_ids=device_ids, from_ts=from_ts, to_ts=to_ts,
        sources=sources, max_accuracy_m=max_accuracy_m,
        include_no_fix=include_no_fix, legacy_source_only=legacy_source_only,
    )
    grouped = {}
    for row in rows:
        grouped.setdefault(row["device_id"], []).append(row)

    devices = []
    total_points = 0
    for device_id, device_rows in grouped.items():
        legacy = legacy_source_only
        raw_points = [point_from_row(row, legacy=legacy) for row in device_rows]
        points = downsample(raw_points, max_points)
        source_counts = {}
        for point in points:
            name = point["source"] or "unknown"
            source_counts[name] = source_counts.get(name, 0) + 1
        devices.append({
            "id": device_id,
            "name": device_rows[0]["device_name"],
            "category": device_rows[0]["category"],
            "count": len(points),
            "raw_count": len(raw_points),
            "distance_km": trail_distance_km(points),
            "first_ts": raw_points[0]["ts"] if raw_points else None,
            "last_ts": raw_points[-1]["ts"] if raw_points else None,
            "sources": source_counts,
            "points": points,
        })
        total_points += len(points)
    devices.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    return {
        "from_ts": from_ts,
        "to_ts": to_ts,
        "total_points": total_points,
        "devices": devices,
    }


def export_filename(payload, export_format, device_ids=None):
    """Build a safe Content-Disposition filename for the active scope."""
    ext = EXTENSIONS[export_format][0]
    if device_ids:
        scope = re.sub(r"[^A-Za-z0-9._-]+", "-", "-".join(device_ids)).strip("-")[:64] or "devices"
    else:
        scope = "all"
    start = compact_utc(payload["from_ts"]) if payload["from_ts"] is not None else "start"
    end = compact_utc(payload["to_ts"]) if payload["to_ts"] is not None else "end"
    return f"find-history_{scope}_{start}_{end}.{ext}"


def _gpx(payload):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="Find History Explorer" '
        'xmlns="http://www.topografix.com/GPX/1/1">',
        f"  <metadata><time>{iso_utc(time.time())}</time></metadata>",
    ]
    for device in payload["devices"]:
        lines.append(f'  <trk><name>{xml_escape(device["name"])}</name><trkseg>')
        for point in device["points"]:
            if point["lat"] is None or point["lon"] is None:
                continue
            comment = point["source"] or "unknown"
            if point["accuracy_m"] is not None:
                comment += f" · ±{point['accuracy_m']:g} m"
            lines.append(
                f'    <trkpt lat="{point["lat"]}" lon="{point["lon"]}">'
                f"<time>{iso_utc(point['ts'])}</time>"
                f"<cmt>{xml_escape(comment)}</cmt></trkpt>"
            )
        lines.append("  </trkseg></trk>")
    lines.append("</gpx>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _geojson(payload):
    features = []
    for device in payload["devices"]:
        coords = [
            [point["lon"], point["lat"]] for point in device["points"]
            if point["lat"] is not None and point["lon"] is not None
        ]
        if len(coords) >= 2:
            features.append({
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": coords},
                "properties": {
                    "device_id": device["id"], "device_name": device["name"],
                    "category": device["category"], "count": device["count"],
                    "distance_km": device["distance_km"],
                },
            })
        for point in device["points"]:
            if point["lat"] is None or point["lon"] is None:
                continue
            features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [point["lon"], point["lat"]]},
                "properties": {
                    "device_id": device["id"], "device_name": device["name"],
                    "ts": point["ts"], "iso_time": iso_utc(point["ts"]),
                    "source": point["source"], "accuracy_m": point["accuracy_m"],
                    "battery": point["battery"],
                },
            })
    collection = {"type": "FeatureCollection", "features": features}
    return json.dumps(collection, ensure_ascii=False).encode("utf-8")


def _csv(payload):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([
        "device_id", "device_name", "ts", "iso_time",
        "lat", "lon", "accuracy_m", "source", "battery",
    ])
    for device in payload["devices"]:
        for point in device["points"]:
            writer.writerow([
                device["id"], device["name"], point["ts"], iso_utc(point["ts"]),
                "" if point["lat"] is None else point["lat"],
                "" if point["lon"] is None else point["lon"],
                "" if point["accuracy_m"] is None else point["accuracy_m"],
                point["source"] or "",
                "" if point["battery"] is None else point["battery"],
            ])
    return out.getvalue().encode("utf-8")


def render_export(payload, export_format):
    """Return (content_bytes, media_type) for the requested format."""
    if export_format == "gpx":
        return _gpx(payload), EXTENSIONS["gpx"][1]
    if export_format == "geojson":
        return _geojson(payload), EXTENSIONS["geojson"][1]
    if export_format == "csv":
        return _csv(payload), EXTENSIONS["csv"][1]
    if export_format == "json":
        return json.dumps(payload, ensure_ascii=False).encode("utf-8"), EXTENSIONS["json"][1]
    raise HTTPException(422, "Unsupported export format")
