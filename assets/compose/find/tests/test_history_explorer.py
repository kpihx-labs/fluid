"""Unified History Explorer: exact ranges, filters, exports, retention and UI contracts."""

from contextlib import contextmanager
import csv
from itertools import count
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import sys
import time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parents[2] / "src"))

from app.auth import hash_password  # noqa: E402
from app.history import (  # noqa: E402
    compact_utc, downsample, export_filename, haversine_km, iso_utc, parse_list,
    parse_timestamp, resolve_range,
)
from app.main import create_app  # noqa: E402
from app.settings import Settings  # noqa: E402

ORIGIN = "https://find.example.test"
USER = "operator-example"
PASSWORD = "example-test-password"
BASE_TS = int(time.time()) - 3600


@pytest.fixture(scope="module")
def password_hash():
    return hash_password(PASSWORD)


@pytest.fixture
def factory(tmp_path, password_hash):
    databases = count()

    @contextmanager
    def open_client(**options):
        settings = Settings.load().model_copy(update={
            "db_path": tmp_path / f"explorer-{next(databases)}.db",
            "admin_username": USER,
            "admin_password_hash": password_hash,
            "beacondb_enabled": False,
            **options,
        })
        with TestClient(create_app(settings), base_url=ORIGIN) as client:
            yield client
    return open_client


class Admin:
    def __init__(self, client):
        self.client = client
        login = client.post("/api/admin/login", json={"username": USER, "password": PASSWORD})
        assert login.status_code == 200, login.text
        self.csrf = login.json()["csrf"]

    def call(self, method, path, data=None, expected=200, **kwargs):
        response = self.client.request(
            method, "/api/admin/" + path, json=data,
            headers={"X-CSRF-Token": self.csrf}, **kwargs,
        )
        assert response.status_code == expected, response.text
        return response.json() if response.content else None

    def device(self, name, category="other"):
        return self.call("POST", "devices", {
            "name": name, "category": category, "expected_interval_s": 900, "notes": "",
        }, 201)["id"]


def seed(db, device_id, ts, lat=10.0, lon=20.0, source="gps", accuracy_m=10.0,
         battery=75, channel="checkin", telemetry=None, attribution=None, received_at=None):
    payload = {} if telemetry is None else telemetry
    if battery is not None:
        payload["battery_pct"] = battery
    with db.connect(write=True) as conn:
        conn.execute(
            """INSERT INTO reports
               (device_id, ts, received_at, channel, telemetry, lat, lon, accuracy_m, source, attribution)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (device_id, ts, received_at if received_at is not None else ts + 0.25,
             f"{channel}:{ts}:{len(payload)}", json.dumps(payload),
             lat, lon, accuracy_m, source,
             json.dumps(attribution) if attribution is not None else None),
        )


def test_retention_defaults_and_settings_validation(monkeypatch):
    config = Settings.load()
    assert config.history_days == 365
    assert (ROOT / "config.yaml").read_text().split("history_days:")[1].splitlines()[0].strip() == "365"
    assert re.search(r"^FIND_HISTORY_DAYS=365$", (ROOT / ".env.example").read_text(), re.M)
    monkeypatch.setenv("FIND_HISTORY_DAYS", "0")
    assert Settings.load().history_days == 0
    monkeypatch.setenv("FIND_HISTORY_DAYS", "-1")
    with pytest.raises(ValidationError):
        Settings.load()


def test_prune_zero_never_deletes_reports_and_365_prunes_old_reports(factory):
    with factory(history_days=0) as client:
        admin = Admin(client)
        a, b = admin.device("Device A"), admin.device("Device B")
        now = time.time()
        db = client.app.state.db
        seed(db, a, now - 400 * 86400)
        seed(db, b, now - 100 * 86400)
        seed(db, a, now - 10)
        with db.connect(write=True) as conn:
            conn.execute("INSERT INTO login_attempts VALUES ('example-peer', 1, ?)", (now - 10,))
            conn.execute("INSERT INTO sessions VALUES ('example-digest', 'csrf', ?, 'version')", (now - 10,))
            conn.execute("INSERT INTO events(ts, action) VALUES (?, 'example')", (now - 400 * 86400,))
        db.prune(0)
        with db.connect() as conn:
            assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 3
            assert conn.execute("SELECT count(*) FROM events WHERE action='example'").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM login_attempts").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM sessions WHERE digest='example-digest'").fetchone()[0] == 0
        # Unlimited retention accepts arbitrarily old reports on ingest.
        token = admin.call("POST", "tokens", {"label": "Collector", "device_id": a}, 201)
        response = client.post("/api/v1/checkin", headers={"Authorization": f"Bearer {token['token']}"},
                               json={"lat": 10.0, "lon": 20.0, "ts": now - 200 * 86400})
        assert response.status_code == 200, response.text
        db.prune(365)
        with db.connect() as conn:
            remaining = [row[0] for row in conn.execute("SELECT ts FROM reports ORDER BY ts")]
        assert len(remaining) == 3
        assert min(remaining) > now - 365 * 86400

    with factory(history_days=365) as client:
        admin = Admin(client)
        device = admin.device("Device C")
        now = time.time()
        seed(client.app.state.db, device, now - 366 * 86400)
        seed(client.app.state.db, device, now - 364 * 86400)
        client.app.state.db.prune(365)
        with client.app.state.db.connect() as conn:
            rows = conn.execute("SELECT ts FROM reports").fetchall()
        assert len(rows) == 1
        assert rows[0]["ts"] > now - 365 * 86400
        token = admin.call("POST", "tokens", {"label": "Collector", "device_id": device}, 201)
        assert client.post("/api/v1/checkin", headers={"Authorization": f"Bearer {token['token']}"},
                           json={"lat": 10.0, "lon": 20.0, "ts": now - 400 * 86400}).status_code == 422


def test_exact_second_boundaries_epoch_and_iso8601(factory):
    with factory() as client:
        admin = Admin(client)
        device = admin.device("Device A")
        db = client.app.state.db
        for offset in range(4):
            seed(db, device, BASE_TS + offset, lat=10.0 + offset * 0.001)
        # Numerical epoch bounds are inclusive down to the second.
        result = admin.call("GET", f"history?from_ts={BASE_TS + 1}&to_ts={BASE_TS + 2}")
        assert [point["ts"] for point in result["devices"][0]["points"]] == [BASE_TS + 1, BASE_TS + 2]
        assert result["from_ts"] == BASE_TS + 1
        assert result["to_ts"] == BASE_TS + 2
        assert result["total_points"] == 2
        # Naive ISO strings are UTC; explicit offsets are respected.
        naive = admin.call("GET", "history", params={
            "from_ts": iso_utc(BASE_TS + 1).removesuffix("Z"),
            "to_ts": iso_utc(BASE_TS + 2).removesuffix("Z"),
        })
        assert [point["ts"] for point in naive["devices"][0]["points"]] == [BASE_TS + 1, BASE_TS + 2]
        plus_two = lambda ts: (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=2)).strftime(
            "%Y-%m-%dT%H:%M:%S+02:00"
        )
        zoned = admin.call("GET", "history", params={
            "from_ts": plus_two(BASE_TS + 1), "to_ts": plus_two(BASE_TS + 2),
        })
        assert [point["ts"] for point in zoned["devices"][0]["points"]] == [BASE_TS + 1, BASE_TS + 2]
        assert admin.call("GET", "history?from_ts=not-a-timestamp", expected=422)
        assert admin.call("GET", f"history?from_ts={BASE_TS + 3}&to_ts={BASE_TS}", expected=422)
        # hours fallback applies only when explicit bounds are absent.
        hours = admin.call("GET", "history?hours=24")
        assert hours["to_ts"] - hours["from_ts"] == 24 * 3600
        assert hours["total_points"] == 4
        assert admin.call("GET", "history?hours=87600&from_ts=0", expected=200)["total_points"] == 4


def test_multi_device_source_accuracy_and_no_fix_filters(factory):
    with factory() as client:
        admin = Admin(client)
        a, b = admin.device("Device A", "phone"), admin.device("Device B", "laptop")
        db = client.app.state.db
        seed(db, a, BASE_TS, source="gps", accuracy_m=8, battery=88)
        seed(db, a, BASE_TS + 1, source="anchor", accuracy_m=25, battery=None)
        seed(db, a, BASE_TS + 2, source="gps", accuracy_m=150)
        seed(db, b, BASE_TS + 3, source="beacondb", accuracy_m=30, battery=40)
        seed(db, b, BASE_TS + 4, source=None, lat=None, lon=None, accuracy_m=None)
        # Default hides no-fix reports and includes every device.
        result = admin.call("GET", "history")
        assert result["total_points"] == 4
        assert {item["id"] for item in result["devices"]} == {a, b}
        # Device + source filters.
        filtered = admin.call("GET", f"history?device_ids={a},{b}&sources=gps,anchor")
        assert [item["id"] for item in filtered["devices"]] == [a]
        assert [point["source"] for point in filtered["devices"][0]["points"]] == ["gps", "anchor", "gps"]
        # Strict accuracy filter excludes NULL accuracy even when include_no_fix is set.
        capped = admin.call("GET", "history?max_accuracy_m=30&include_no_fix=true")
        assert capped["total_points"] == 3
        assert all(point["accuracy_m"] <= 30 and point["lat"] is not None
                   for device in capped["devices"] for point in device["points"])
        # include_no_fix reveals reports without coordinates.
        raw = admin.call("GET", "history?include_no_fix=true")
        assert raw["total_points"] == 5
        no_fix = [point for device in raw["devices"] for point in device["points"] if point["lat"] is None]
        assert len(no_fix) == 1 and no_fix[0]["source"] is None
        assert raw["devices"][0]["points"][0]["battery"] == 88
        assert raw["devices"][0]["points"][0]["received_at"] == BASE_TS + 0.25


def test_haversine_distance_and_per_source_summary(factory):
    with factory() as client:
        admin = Admin(client)
        device = admin.device("Device A")
        db = client.app.state.db
        # 0.01 degrees latitude ~= 1.11195 km; 0.01 degrees longitude at equator ~= 1.11195 km.
        seed(db, device, BASE_TS, lat=0.0, lon=0.0, source="gps", accuracy_m=5)
        seed(db, device, BASE_TS + 1, lat=0.01, lon=0.0, source="gps", accuracy_m=5)
        seed(db, device, BASE_TS + 2, lat=0.01, lon=0.01, source="anchor", accuracy_m=25)
        result = admin.call("GET", "history")
        assert result["from_ts"] is None and result["to_ts"] is None
        summary = result["devices"][0]
        assert summary["name"] == "Device A" and summary["category"] == "other"
        assert summary["count"] == summary["raw_count"] == 3
        assert (summary["first_ts"], summary["last_ts"]) == (BASE_TS, BASE_TS + 2)
        assert summary["sources"] == {"gps": 2, "anchor": 1}
        assert summary["distance_km"] == pytest.approx(haversine_km(0, 0, 0.01, 0) * 2, rel=1e-6)
        assert summary["distance_km"] == pytest.approx(2.2239, abs=0.002)
        assert set(summary["points"][0]) == {
            "ts", "received_at", "lat", "lon", "accuracy_m", "source", "battery", "attribution",
        }
        assert haversine_km(0, 0, 0, 0) == 0.0
        assert haversine_km(0, 179.9, 0, -179.9) == pytest.approx(22.238, abs=0.01)


def test_downsampling_keeps_endpoints_and_export_can_be_raw(factory):
    with factory() as client:
        admin = Admin(client)
        device = admin.device("Device A")
        for index in range(120):
            seed(client.app.state.db, device, BASE_TS + index, lat=10.0 + index * 0.001)
        sampled = admin.call("GET", "history?max_points=10")["devices"][0]
        assert sampled["count"] == 10 and sampled["raw_count"] == 120
        assert [point["ts"] for point in sampled["points"][:2]] == [BASE_TS, BASE_TS + 13]
        assert sampled["points"][-1]["ts"] == BASE_TS + 119
        raw = admin.call("GET", "history?max_points=0")["devices"][0]
        assert raw["count"] == raw["raw_count"] == 120
        exported_raw = admin.call("GET", "history/export?format=json&raw=true")
        assert exported_raw["devices"][0]["count"] == 120
        exported_sampled = admin.call("GET", "history/export?format=json&raw=false&max_points=5")
        assert exported_sampled["devices"][0]["count"] == 5
        assert exported_sampled["devices"][0]["points"][0]["ts"] == BASE_TS
        assert exported_sampled["devices"][0]["points"][-1]["ts"] == BASE_TS + 119


@pytest.mark.parametrize("fmt,ext,media_type", [
    ("gpx", "gpx", "application/gpx+xml"),
    ("geojson", "geojson", "application/geo+json"),
    ("csv", "csv", "text/csv; charset=utf-8"),
    ("json", "json", "application/json"),
])
def test_all_export_formats_and_content_headers(factory, fmt, ext, media_type):
    with factory() as client:
        admin = Admin(client)
        a, b = admin.device("Device A"), admin.device("Device B")
        db = client.app.state.db
        seed(db, a, BASE_TS, lat=10.0, lon=20.0, source="gps", accuracy_m=12.5, battery=91)
        seed(db, a, BASE_TS + 1, lat=10.01, lon=20.01, source="anchor", accuracy_m=25, battery=88)
        seed(db, b, BASE_TS + 2, lat=11.0, lon=21.0, source="gps", accuracy_m=5, battery=60)
        response = client.get(
            "/api/admin/history/export",
            params={
                "format": fmt, "from_ts": BASE_TS, "to_ts": BASE_TS + 1,
                "device_ids": a, "raw": "true",
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(media_type)
        disposition = response.headers["content-disposition"]
        assert disposition.startswith('attachment; filename="find-history_')
        assert disposition.endswith(f'.{ext}"')
        assert compact_utc(BASE_TS) in disposition and compact_utc(BASE_TS + 1) in disposition
        assert a[:16] in disposition
        if fmt == "gpx":
            root = ET.fromstring(response.content)
            ns = {"g": "http://www.topografix.com/GPX/1/1"}
            assert root.tag == "{http://www.topografix.com/GPX/1/1}gpx"
            assert root.attrib["version"] == "1.1"
            tracks = root.findall("g:trk", ns)
            assert len(tracks) == 1
            points = tracks[0].findall("g:trkseg/g:trkpt", ns)
            assert len(points) == 2
            assert (points[0].attrib["lat"], points[0].attrib["lon"]) == ("10.0", "20.0")
            assert points[0].findtext("g:time", namespaces=ns) == iso_utc(BASE_TS)
            assert points[0].findtext("g:cmt", namespaces=ns) == "gps · ±12.5 m"
        elif fmt == "geojson":
            data = response.json()
            assert data["type"] == "FeatureCollection"
            lines = [f for f in data["features"] if f["geometry"]["type"] == "LineString"]
            points = [f for f in data["features"] if f["geometry"]["type"] == "Point"]
            assert len(lines) == 1 and len(points) == 2
            assert lines[0]["properties"]["device_id"] == a
            assert points[0]["geometry"]["coordinates"] == [20.0, 10.0]
            assert points[0]["properties"]["iso_time"] == iso_utc(BASE_TS)
            assert points[0]["properties"]["battery"] == 91
            assert points[0]["properties"]["accuracy_m"] == 12.5
            assert points[0]["properties"]["device_name"] == "Device A"
        elif fmt == "csv":
            rows = list(csv.DictReader(io.StringIO(response.text)))
            assert list(rows[0]) == [
                "device_id", "device_name", "ts", "iso_time",
                "lat", "lon", "accuracy_m", "source", "battery",
            ]
            assert len(rows) == 2
            assert float(rows[0]["ts"]) == BASE_TS
            assert rows[0]["iso_time"] == iso_utc(BASE_TS)
            assert rows[0]["battery"] == "91" and rows[0]["source"] == "gps"
        else:
            data = response.json()
            assert set(data) == {"from_ts", "to_ts", "total_points", "devices"}
            assert data["total_points"] == 2
            assert data["devices"][0]["id"] == a
            assert [p["ts"] for p in data["devices"][0]["points"]] == [BASE_TS, BASE_TS + 1]
        # Unfiltered export defaults to geojson and raw=True.
    with factory() as client:
        admin = Admin(client)
        device = admin.device("Device A")
        for index in range(20):
            seed(client.app.state.db, device, BASE_TS + index)
        default = client.get("/api/admin/history/export")
        assert default.status_code == 200
        assert default.json()["type"] == "FeatureCollection"
        assert len([f for f in default.json()["features"] if f["geometry"]["type"] == "Point"]) == 20


def test_backward_compatible_device_history(factory):
    with factory() as client:
        admin = Admin(client)
        a, b = admin.device("Device A"), admin.device("Device B")
        db = client.app.state.db
        seed(db, a, BASE_TS, lat=10.0, source="gps", attribution={"region": "example"})
        seed(db, a, BASE_TS + 1, lat=11.0, source="anchor")
        seed(db, b, BASE_TS + 2, lat=12.0, source="gps")
        legacy = admin.call("GET", f"devices/{a}/history?hours=24")
        assert isinstance(legacy, list)
        assert [point["lat"] for point in legacy] == [10.0, 11.0]
        assert set(legacy[0]) == {"ts", "lat", "lon", "accuracy_m", "source", "attribution"}
        assert legacy[0]["attribution"] == {"region": "example"}
        assert admin.call("GET", "devices/a-missing/history", expected=404)
        # Extended filters on the legacy endpoint preserve the list[dict] shape.
        narrowed = admin.call("GET", f"devices/{a}/history?sources=gps&max_accuracy_m=10")
        assert len(narrowed) == 1 and narrowed[0]["lat"] == 10.0
        assert admin.call("GET", "history?hours=87600")["total_points"] == 3
        assert admin.call("GET", f"devices/{a}/history?hours=1000&max_points=1")
        assert len(admin.call("GET", f"devices/{a}/history?hours=1000&max_points=1")) == 1
        client.cookies.clear()
        assert client.get(f"/api/admin/devices/{a}/history").status_code == 401


def test_helper_units():
    assert parse_timestamp(None) is None and parse_timestamp("") is None
    assert parse_timestamp(BASE_TS) == BASE_TS
    assert parse_timestamp(str(BASE_TS)) == BASE_TS
    assert parse_timestamp(iso_utc(BASE_TS).removesuffix("Z")) == BASE_TS
    assert parse_timestamp(iso_utc(BASE_TS)) == BASE_TS
    offset = (datetime.fromtimestamp(BASE_TS, timezone.utc) + timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%S+02:00"
    )
    assert parse_timestamp(offset) == BASE_TS
    with pytest.raises(Exception):
        parse_timestamp("bad")
    assert parse_list("gps, anchor, ,gps") == ["gps", "anchor"]
    assert resolve_range(None, None, 2)[1] - resolve_range(None, None, 2)[0] == pytest.approx(7200)
    assert resolve_range(BASE_TS, BASE_TS + 1, 24) == (BASE_TS, BASE_TS + 1)
    assert downsample(list(range(10)), 4) == [0, 3, 6, 9]
    assert downsample(list(range(10)), 0) == list(range(10))
    assert export_filename({"from_ts": BASE_TS, "to_ts": BASE_TS + 1}, "gpx", ["bad/ id"]) == (
        f"find-history_bad-id_{compact_utc(BASE_TS)}_{compact_utc(BASE_TS + 1)}.gpx"
    )
    assert export_filename({"from_ts": None, "to_ts": None}, "csv") == (
        "find-history_all_start_end.csv"
    )
    assert iso_utc(BASE_TS) == datetime.fromtimestamp(BASE_TS, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_ui_contract_and_strict_csp(factory):
    with factory() as client:
        index = client.get("/")
        assert index.status_code == 200
        csp = index.headers["content-security-policy"]
        assert "script-src 'self' https://cdn.jsdelivr.net;" in csp
        assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
        assert "object-src 'none'" in csp
        html = index.text
        for marker in (
            'id="history-open"', 'id="history-panel"', 'id="history-from"',
            'id="history-to"', 'id="history-devices"', 'id="history-sources"',
            'id="history-load"', 'id="history-clear"', 'id="history-play"',
            'id="history-scrubber"', 'id="history-speed"', 'id="history-exports"',
            'type="datetime-local" step="1"',
        ):
            assert marker in html
        assert not re.search(r"\son[a-z]+\s*=", html, re.I)
        assert "javascript:" not in html.lower()
        script = client.get("/static/app.js").text
        for marker in (
            "history/export", "history?", "localInputValue", "rangePresets",
            "togglePlayback", "pointPopup", "exportHistory",
        ):
            assert marker in script
        assert client.get("/static/style.css").text.find(".explorer {") >= 0


def test_history_explorer_range_presets_are_human_readable():
    """Preset chips show clean human labels; raw seconds stay in config / data attributes."""
    html = (ROOT / "www/index.html").read_text()
    script = (ROOT / "www/app.js").read_text()
    assert 'id="range-presets"' in html
    assert 'id="history-range-hint"' in html
    block = re.search(r"const rangePresets = \[(.*?)\];", script, re.S)
    assert block, "rangePresets definition missing"
    entries = re.findall(r"\[\s*'([^']*)'\s*,\s*(\d+|null)\s*\]", block.group(1))
    assert [label for label, _ in entries] == ["1h", "6h", "24h", "7d", "30d", "90d", "All"]
    assert [seconds for _, seconds in entries] == [
        "3600", "21600", "86400", "604800", "2592000", "7776000", "null",
    ]
    assert all(label.strip() for label, _ in entries), "no empty preset label"
    render = re.search(
        r"\$\('range-presets'\)\.replaceChildren\(\.\.\.rangePresets\.map"
        r"\(\(\[\s*label\s*,\s*seconds\s*\]\)(.*?)\}\)\);",
        script, re.S,
    )
    assert render, "preset chip renderer missing"
    assert "button(label, () => applyPreset(label)" in render.group(1)
    assert "chip.dataset.seconds = String(seconds)" in render.group(1)
    assert "button(seconds" not in script
    for raw in ("3600", "21600", "86400", "604800", "2592000", "7776000"):
        assert f"'{raw}'" not in script and f'"{raw}"' not in script
        assert raw not in html
    assert "All recorded history" in script and "Custom range" in script
    # Other visible History Explorer surfaces also use human formatting.
    assert "All sources" in html
    assert "sourceName(point.source)" in script
    assert "`±${point.accuracy_m} m`" in script
    assert "[86400, 'd'], [3600, 'h'], [60, 'm'], [1, 's']" in script
