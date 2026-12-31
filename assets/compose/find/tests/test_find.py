"""Device recovery contracts exercised over real HTTP route boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
import asyncio
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parents[2] / "src"))

from app.auth import COOKIE, digest, hash_password  # noqa: E402
from app.command_bus import CommandBus  # noqa: E402
from app.main import create_app  # noqa: E402
from app.settings import Settings  # noqa: E402
from fluid.replication.sqlite_archive import COPY_AND_TAR  # noqa: E402

ORIGIN = "https://find.example.test"
PASSWORD = "example-test-password"
USER = "operator-example"
MACS = ["02:00:00:00:00:01", "02:00:00:00:00:02"]
FIX = {"lat": 10.25, "lon": -20.5, "accuracy_m": 12}


@pytest.fixture(scope="session")
def password_hash():
    return hash_password(PASSWORD)


@pytest.fixture
def factory(tmp_path, password_hash):
    @contextmanager
    def open_client(*, configured=True, transport=None, ip_lookup=None, **options):
        settings = Settings.load().model_copy(update={
            "db_path": tmp_path / "find.db",
            "admin_username": USER if configured else "",
            "admin_password_hash": password_hash if configured else "",
            "lockout_attempts": 2,
            "beacondb_enabled": False,
            **options,
        })
        app = create_app(settings, transport=transport, ip_lookup=ip_lookup)
        with TestClient(app, base_url=ORIGIN) as client:
            yield client
    return open_client


def login(client, username=USER, password=PASSWORD):
    return client.post("/api/admin/login", json={"username": username, "password": password})


class Admin:
    def __init__(self, client):
        self.client = client
        response = login(client)
        assert response.status_code == 200
        self.csrf = response.json()["csrf"]

    def call(self, method, path, data=None, expected=200):
        response = self.client.request(
            method, "/api/admin/" + path, json=data, headers={"X-CSRF-Token": self.csrf}
        )
        assert response.status_code == expected, response.text
        return response.json() if response.content else None

    def device(self, category="other", name="Test device", **kwargs):
        return self.call("POST", "devices", {"name": name, "category": category, **kwargs}, 201)["id"]

    def token(self, owner, *, connector=False):
        scope = "connector_id" if connector else "device_id"
        return self.call("POST", "tokens", {"label": "Collector", scope: owner}, 201)

    def enroll(self, category="other", **kwargs):
        device = self.device(category, **kwargs)
        return device, self.token(device)

    def connector(self, device, protocol, external="tracker-1"):
        return self.call("POST", "connectors", {
            "name": "Test connector", "protocol": protocol, "device_id": device, "external_id": external,
        }, 201)["id"]

    def state(self, ident):
        return next(device for device in self.call("GET", "devices") if device["id"] == ident)


def bearer(token):
    return {"Authorization": f"Bearer {token['token']}"}


def checkin(client, token, body, expected=200):
    response = client.post("/api/v1/checkin", json=body, headers=bearer(token))
    assert response.status_code == expected, response.text
    return response.json()


def nearby():
    return [{"mac": mac, "rssi": -63} for mac in MACS]


def test_health_and_fail_closed(factory):
    with factory(configured=False) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/ready").status_code == 503
        assert login(client).status_code == 503
        assert client.get("/api/admin/devices").status_code == 401
        assert client.post("/api/v1/checkin", json={}).status_code == 401


def test_auth_cookie_csrf_logout_and_zero_default_tokens(factory):
    with factory() as client:
        assert client.get("/ready").status_code == 200
        assert 'value="admin"' in client.get("/").text
        assert login(client, username="admin").status_code == 401
        response = login(client)
        assert response.status_code == 200
        cookie_header = response.headers["Set-Cookie"]
        assert all(flag in cookie_header for flag in (COOKIE, "HttpOnly", "Secure", "SameSite=strict", "Path=/"))
        csrf = response.json()["csrf"]
        assert client.get("/api/admin/tokens").json() == []
        assert client.get("/api/admin/session").headers["cache-control"] == "no-store"
        assert client.post("/api/admin/devices", json={"name": "Test"}).status_code == 403
        assert client.post("/api/admin/devices", json={"name": "Test"}, headers={
            "X-CSRF-Token": csrf, "Sec-Fetch-Site": "cross-site",
        }).status_code == 403
        cookie = client.cookies.get(COOKIE)
        assert client.post("/api/admin/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
        assert client.get("/api/admin/session", headers={"Cookie": f"{COOKIE}={cookie}"}).status_code == 401


@pytest.mark.parametrize("enabled", [True, False])
def test_configurable_lockout_and_untrusted_forwarded_ip(factory, enabled):
    with factory(lockout_enabled=enabled) as client:
        for _ in range(2):
            assert login(client, password="wrong").status_code == 401
        response = client.post("/api/admin/login", json={"username": USER, "password": PASSWORD},
                               headers={"X-Forwarded-For": "192.0.2.10"})
        assert response.status_code == (429 if enabled else 200)
        if enabled:
            assert int(response.headers["retry-after"]) > 0
            with client.app.state.db.connect(write=True) as conn:
                conn.execute("UPDATE login_attempts SET until=?", (time.time() - 1,))
            assert login(client).status_code == 200


def test_token_hash_scope_revoke_and_device_crud(factory):
    with factory() as client:
        admin = Admin(client)
        device, token = admin.enroll("laptop", name="Test laptop")
        other = admin.device()
        with client.app.state.db.connect() as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            row = conn.execute("SELECT digest FROM tokens").fetchone()
            assert row["digest"] == digest(token["token"])
        assert "token" not in admin.call("GET", "tokens")[0]
        assert admin.call("PATCH", f"tokens/{token['id']}", {"label": "Updated collector"})["label"] == "Updated collector"
        checkin(client, token, {"device_id": other}, 403)
        checkin(client, token, {"device_id": device}, 200)
        admin.call("PUT", f"devices/{device}", {"name": "Updated", "category": "server", "notes": "Test"})
        assert admin.state(device)["name"] == "Updated"
        admin.call("DELETE", f"tokens/{token['id']}", expected=204)
        checkin(client, token, FIX, 401)
        admin.call("DELETE", f"devices/{device}", expected=204)
        assert [row["id"] for row in admin.call("GET", "devices")] == [other]
        assert "device_deleted" in {item["action"] for item in admin.call("GET", "events")}


def test_native_history_dedup_validation_and_fix_age(factory):
    with factory() as client:
        admin = Admin(client)
        device, token = admin.enroll("phone")
        recent = time.time() - 1300
        assert checkin(client, token, FIX | {"ts": recent})["source"] == "gps"
        assert checkin(client, token, FIX | {"ts": recent, "lat": 9})["duplicate"]
        checkin(client, token, FIX | {"ts": recent - 600, "lat": 8})
        checkin(client, token, {"battery_pct": 71, "charging": True, "ssid": "recovery-lab"})
        for invalid in [{"lat": 10}, {"lat": 91, "lon": 0}, {"ts": time.time() + 300},
                        {"battery_pct": 101}, {"bssids": [{"mac": "invalid", "rssi": -50}]},
                        {"ts": time.time() - 400 * 86400}]:
            checkin(client, token, invalid, 422)
        assert client.post("/api/v1/checkin", content=b" " * 65537, headers=bearer(token)).status_code == 413
        state = admin.state(device)
        assert (state["freshness"], state["fix_freshness"]) == ("fresh", "stale")
        assert state["lat"] == FIX["lat"] and state["battery_pct"] == 71
        result = admin.call("GET", f"devices/{device}/history?hours=24")
        assert [row["lat"] for row in result] == [8, FIX["lat"]]


def test_configurable_freshness_and_carrier(factory, monkeypatch):
    monkeypatch.setenv("FIND_FRESH_MAX_SECONDS", "60")
    monkeypatch.setenv("FIND_STALE_MAX_SECONDS", "200")
    monkeypatch.setenv("FIND_CARRIER_HOST", "test-carrier")
    with factory() as client:
        admin = Admin(client)
        assert admin.call("GET", "meta") == {
            "freshness_thresholds": {"fresh_max_seconds": 60, "stale_max_seconds": 200},
            "carrier_host": "test-carrier",
        }
        device, token = admin.enroll()
        path = f"devices/{device}"
        assert admin.call("GET", path)["freshness"] == "unknown"
        now = time.time()
        checkin(client, token, FIX | {"ts": now - 240})
        checkin(client, token, {"ts": now - 120})
        state = admin.call("GET", path)
        assert (state["freshness"], state["fix_freshness"]) == ("stale", "old")
        checkin(client, token, FIX | {"ts": now - 10})
        state = admin.state(device)
        assert (state["freshness"], state["fix_freshness"]) == ("fresh", "fresh")


def test_carrier_falls_back_to_hostname(factory, monkeypatch):
    monkeypatch.setattr("app.main.socket.gethostname", lambda: "local-carrier")
    with factory(carrier_host="") as client:
        assert Admin(client).call("GET", "meta")["carrier_host"] == "local-carrier"


@pytest.mark.parametrize(("category", "fmd", "expected"), [
    ("laptop", True, ["ring_native", "locate", "lost_mode", "lock_notice"]),
    ("desktop", False, ["ring_native", "locate", "lost_mode", "lock_notice"]),
    ("workstation", False, ["ring_native", "locate", "lost_mode", "lock_notice"]),
    ("phone", False, ["ring_native", "locate", "lost_mode", "lock_notice"]),
    ("phone", True, ["ring_fmd", "locate_fmd", "lost_mode", "lock_notice"]),
    ("tablet", True, ["ring_fmd", "locate_fmd", "lost_mode", "lock_notice"]),
    ("server", True, ["locate", "lost_mode", "lock_notice"]),
    ("router", False, ["locate", "lost_mode", "lock_notice"]),
    ("iot", False, ["locate", "lost_mode", "lock_notice"]),
    ("tracker", True, ["locate"]),
    ("tag", False, ["locate"]),
    ("ble_tag", False, ["locate"]),
    ("fmdn_tag", False, ["locate"]),
])
def test_device_capabilities(factory, category, fmd, expected):
    with factory(fmd_upstream=ORIGIN if fmd else "") as client:
        admin = Admin(client)
        device = admin.device(category)
        state = admin.state(device)
        assert state["capabilities"] == expected
        assert state["live_connected"] is False


def test_command_bus_wakes_subscribers():
    async def exercise():
        bus = CommandBus()
        command = {"id": "test-command", "type": "locate_now"}
        with bus.subscribe("target") as queue, bus.subscribe("other") as other:
            with bus.subscribe("target") as second:
                waiting = asyncio.create_task(queue.get())
                await asyncio.sleep(0)
                assert bus.is_connected("target")
                bus.publish("target", command)
                assert await asyncio.wait_for(waiting, 0.5) == command
                assert second.get_nowait() == command
                assert other.empty()
            assert bus.is_connected("target")
        assert not bus.is_connected("target")

    asyncio.run(exercise())


def test_linux_agent_reads_client_env_and_command_events(tmp_path, monkeypatch):
    config = tmp_path / "client.env"
    config.write_text(
        f"export FIND_URL='{ORIGIN}/'\nFIND_TOKEN='find_{'Z' * 43}'\n"
        "FIND_HEARTBEAT_S=30 # seconds\nFIND_FULL_CHECKIN_S=90\n"
    )
    monkeypatch.setenv("FIND_CLIENT_ENV", str(config))
    agent = runpy.run_path(str(ROOT / "clients/find-agent.py"))
    endpoint, token, heartbeat, full_interval, env = agent["load_config"]()
    assert endpoint.hostname == httpx.URL(ORIGIN).host
    assert token == env["FIND_TOKEN"]
    assert (heartbeat, full_interval) == (30, 90)
    stream = io.BytesIO(
        b": connected\n\n: keepalive\n\nevent: command\r\ndata: {\r\n"
        b'data: "type":"locate_now"}\r\n\r\n'
        b'event: command\ndata: {"type":"ring"}\n\n'
    )
    assert list(agent["command_events"](stream)) == ["locate_now", "ring"]


def test_authenticated_device_stream_replays_delivers_and_disconnects(factory, monkeypatch):
    monkeypatch.setattr("app.routes.STREAM_KEEPALIVE", 0.1)
    with factory(fmd_upstream=ORIGIN) as client:
        admin = Admin(client)
        device, token = admin.enroll("phone")
        connector = admin.token(admin.connector(device, "fmd"), connector=True)
        stream_path = "/api/device/stream"
        assert client.get(stream_path).status_code == 401
        assert client.get(stream_path, headers=bearer(connector)).status_code == 403
        command_path = f"devices/{device}/command"
        backlog = admin.call("POST", command_path, {"type": "locate_now"}, 201)
        messages, disconnected = asyncio.Queue(), asyncio.Event()
        scope = {
            "type": "http", "asgi": {"spec_version": "2.3"}, "method": "GET",
            "path": stream_path, "query_string": b"", "headers": [
                (b"authorization", bearer(token)["Authorization"].encode()),
            ],
        }

        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def next_message():
            return await asyncio.wait_for(messages.get(), 0.9)

        def next_chunk():
            return client.portal.call(next_message)["body"]

        def event_body(chunk):
            assert chunk.startswith(b"event: command\ndata: ")
            assert chunk.endswith(b"\n\n")
            return json.loads(chunk.splitlines()[1].removeprefix(b"data: "))

        stream = client.portal.start_task_soon(client.app, scope, receive, messages.put)
        try:
            started = client.portal.call(next_message)
            assert started["status"] == 200
            assert (b"content-type", b"text/event-stream; charset=utf-8") in started["headers"]
            assert event_body(next_chunk()) == backlog
            state = admin.call("GET", f"devices/{device}")
            assert state["live_connected"] is True
            assert state["capabilities"] == ["ring_fmd", "locate_fmd", "lost_mode", "lock_notice", "ring_native"]
            assert admin.state(device)["live_connected"] is True
            assert next_chunk() == b": keepalive\n\n"
            sent_at = time.monotonic()
            live = admin.call("POST", command_path, {"type": "ring", "payload": {"duration_s": 15}}, 201)
            chunk = next_chunk()
            while chunk == b": keepalive\n\n" and time.monotonic() - sent_at < 1:
                chunk = next_chunk()
            assert event_body(chunk) == live
            assert time.monotonic() - sent_at < 1
        finally:
            client.portal.call(disconnected.set)
            stream.result(timeout=2)
        assert admin.state(device)["live_connected"] is False
        assert "ring_native" not in admin.state(device)["capabilities"]
        assert client.get("/api/v1/commands/next", headers=bearer(token)).json()["id"] == backlog["id"]


def test_beacondb_minimal_payload_priority_and_timeout_fallback(factory):
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) > 1:
            raise httpx.ReadTimeout("mock timeout")
        return httpx.Response(200, json={"location": {"lat": 12.5, "lng": 16.25}, "accuracy": 45})

    with factory(beacondb_enabled=True, beacondb_url="https://geo.example.test/v1/geolocate",
                 transport=httpx.MockTransport(respond)) as client:
        admin = Admin(client)
        device, token = admin.enroll()
        assert checkin(client, token, FIX | {"bssids": nearby()})["source"] == "gps"
        assert not requests
        assert checkin(client, token, {"bssids": nearby(), "ssid": "example"})["source"] == "beacondb"
        assert json.loads(requests[0].content) == {
            "considerIp": False,
            "wifiAccessPoints": [{"macAddress": mac, "signalStrength": -63} for mac in MACS],
        }
        assert admin.state(device)["accuracy_m"] == 45
        assert checkin(client, token, {"bssids": nearby(), "derp_region": "fra"})["source"] == "derp"


def test_phone_witness_two_distinct_bssids_or_hotspot_within_window(factory):
    with factory() as client:
        admin = Admin(client)
        phone, phone_token = admin.enroll("phone", name="Witness phone")
        laptop, laptop_token = admin.enroll("laptop")
        now = time.time()
        checkin(client, phone_token, FIX | {"ts": now - 60, "bssids": nearby(), "ssid": "lab-hotspot",
                                           "network_type": "hotspot"})
        assert checkin(client, laptop_token, {"bssids": nearby()})["source"] == "phone-witness"
        witness = admin.state(laptop)["attribution"]
        assert witness["device_id"] == phone and witness["shared_bssids"] == 2
        assert checkin(client, laptop_token, {"ssid": "lab-hotspot"})["source"] == "phone-witness"
        assert checkin(client, laptop_token, {"bssids": [nearby()[0]] * 2})["source"] is None
        assert checkin(client, laptop_token, {"ts": now - 700, "bssids": nearby()})["source"] is None
        assert checkin(client, laptop_token, {"ssid": "another-network"})["source"] is None


def test_late_phone_fix_backfills_coarse_observer_and_ble_tag(factory):
    with factory() as client:
        admin = Admin(client)
        _, phone_token = admin.enroll("phone")
        laptop, laptop_token = admin.enroll("laptop")
        tag = admin.device("ble_tag", beacon_id="tag-example")
        assert checkin(client, laptop_token, {
            "bssids": nearby(), "derp_region": "fra", "ble_beacons": [{"id": "tag-example", "rssi": -59}],
        })["source"] == "derp"
        assert admin.state(tag)["attribution"]["observer_source"] == "derp"
        checkin(client, phone_token, FIX | {"bssids": nearby()})
        assert admin.state(laptop)["source"] == "phone-witness"
        assert admin.state(tag)["attribution"]["observer_source"] == "phone-witness"
        assert len(admin.call("GET", f"devices/{tag}/history")) == 1


def test_ble_proximity_uses_only_registered_tag_and_strongest_rssi(factory):
    with factory() as client:
        admin = Admin(client)
        observer, token = admin.enroll("phone")
        tag = admin.device("ble_tag", beacon_id="02:00:00:00:00:AB")
        checkin(client, token, FIX | {"ble_beacons": [
            {"id": "02:00:00:00:00:ab", "rssi": -68},
            {"id": "02:00:00:00:00:AB", "rssi": -59},
            {"id": "unknown", "rssi": -51},
        ]})
        state = admin.state(tag)
        assert state["source"] == "ble-witness"
        assert state["attribution"]["device_id"] == observer
        assert state["attribution"]["distance_hint_m"] == 1
        assert state["accuracy_m"] == 13
        assert len(admin.call("GET", "devices")) == 2


def test_ip_precedes_derp_without_resolving_private_addresses(factory):
    probes = []

    def lookup(address):
        probes.append(address)
        return {"latitude": 7, "longitude": -8, "accuracy_radius": 4}

    with factory(ip_lookup=lookup) as client:
        admin = Admin(client)
        device, token = admin.enroll()
        # A public, IANA-assigned resolver address exercises is_global without a lookup.
        assert checkin(client, token, {"public_ip": "8.8.8.8", "derp_region": 18})["source"] == "ip"
        assert admin.state(device)["accuracy_m"] == 4000
        assert checkin(client, token, {"public_ip": "192.0.2.8", "derp_region": 18})["source"] == "derp"
        assert len(probes) == 1


def test_owntracks_location_and_optional_events(factory):
    with factory() as client:
        admin = Admin(client)
        device, token = admin.enroll("phone")
        auth = ("find", token["token"])
        location = {"_type": "location", "lat": 5, "lon": 6, "tst": int(time.time()) - 1, "batt": 49, "bs": 2}
        res = client.post("/ingest/owntracks", json=location, auth=auth)
        assert res.status_code == 200 and res.json() == []
        for kind in ("beacon", "transition"):
            assert client.post("/ingest/owntracks", json={"_type": kind}, auth=auth).json() == []
        assert admin.state(device)["battery_pct"] == 49
        assert admin.state(device)["telemetry"]["charging"] is True
        assert {item["action"] for item in admin.call("GET", "events")} >= {"owntracks_beacon", "owntracks_transition"}


@pytest.mark.parametrize("method,field", [("GET", "params"), ("POST", "data")])
def test_osmand_get_and_post(factory, method, field):
    with factory() as client:
        admin = Admin(client)
        device, token = admin.enroll("vehicle")
        data = {"id": "tracker-1", "lat": 13, "lon": 24, "timestamp": int(time.time() * 1000) - 1000,
                "hdop": 0.9, "speed": 3, "batt": 82}
        res = client.request(method, "/ingest/osmand", headers=bearer(token), **{field: data})
        assert res.status_code == 200, res.text
        assert res.json()["source"] == "gps"
        state = admin.state(device)
        assert state["battery_pct"] == 82 and state["telemetry"]["hdop"] == "0.9"
        assert state["accuracy_m"] is None


@pytest.mark.parametrize("protocol", ["fmdn", "fmd"])
def test_connector_ingest_scope_disable_and_delete(factory, protocol):
    with factory() as client:
        admin = Admin(client)
        device, ordinary = admin.enroll("fmdn_tag" if protocol == "fmdn" else "phone")
        connector = admin.connector(device, protocol)
        token = admin.token(connector, connector=True)
        data = {"tracker_id": "tracker-1", "device_name": "Reported name", "latitude": 3.25,
                "longitude": 10.75, "accuracy": 20, "google_timestamp": int(time.time()) - 1,
                "battery_pct": "65", "status": "CROWDSOURCED"}
        assert client.post(f"/ingest/{protocol}", json=data, headers=bearer(ordinary)).status_code == 403
        assert client.post(f"/ingest/{protocol}", json=data | {"tracker_id": "other"},
                           headers=bearer(token)).status_code == 403
        checkin(client, token, FIX, 403)
        assert client.get("/api/v1/commands/next", headers=bearer(token)).status_code == 403
        res = client.post(f"/ingest/{protocol}", json=data, headers=bearer(token))
        assert res.status_code == 200, res.text
        assert admin.state(device)["source"] == protocol
        assert admin.state(device)["telemetry"]["reported_name"] == "Reported name"
        replacement = {"name": "Updated", "protocol": protocol, "device_id": device,
                       "external_id": "tracker-1", "enabled": False}
        admin.call("PUT", f"connectors/{connector}", replacement)
        assert client.post(f"/ingest/{protocol}", json=data, headers=bearer(token)).status_code == 403
        admin.call("PUT", f"connectors/{connector}", replacement | {"enabled": True, "external_id": "other"})
        assert client.post(f"/ingest/{protocol}", json=data, headers=bearer(token)).status_code == 401
        admin.call("DELETE", f"connectors/{connector}", expected=204)
        assert admin.call("GET", "connectors") == []


def test_commands_poll_claim_retry_and_idempotent_ack(factory):
    with factory() as client:
        admin = Admin(client)
        device, token = admin.enroll("laptop")
        _, other = admin.enroll("phone")
        command = admin.call("POST", f"devices/{device}/command",
                             {"type": "ring", "payload": {"duration_s": 15}}, 201)
        assert admin.state(device)["pending_commands"] == 1
        path = f"/api/v1/commands/{command['id']}/ack"
        assert client.post(path, headers=bearer(token), json={"status": "executed"}).status_code == 409
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: client.get("/api/v1/commands/next", headers=bearer(token)), range(2)))
        assert sorted(res.status_code for res in outcomes) == [200, 204]
        assert next(res for res in outcomes if res.status_code == 200).json()["payload"] == {"duration_s": 15}
        with client.app.state.db.connect(write=True) as conn:
            conn.execute("UPDATE commands SET delivery_until=0")
        assert client.get("/api/v1/commands/next", headers=bearer(token)).json()["id"] == command["id"]
        assert client.post(path, headers=bearer(other), json={"status": "executed"}).status_code == 404
        for _ in range(2):
            res = client.post(path, headers=bearer(token), json={"status": "executed", "detail": "Rang"})
            assert res.status_code == 200
        assert admin.state(device)["pending_commands"] == 0
        assert admin.call("GET", f"devices/{device}/commands")[0]["detail"] == "Rang"
        assert client.get("/api/v1/commands/next", headers=bearer(token)).status_code == 204


def test_lost_mode_and_cancel(factory):
    with factory() as client:
        admin = Admin(client)
        device, token = admin.enroll()
        path = f"devices/{device}/command"
        admin.call("POST", path, {"type": "ring"}, 201)
        admin.call("POST", path, {"type": "cancel"}, 201)
        assert client.get("/api/v1/commands/next", headers=bearer(token)).json()["type"] == "cancel"
        assert "cancelled" in {row["status"] for row in admin.call("GET", f"devices/{device}/commands")}
        admin.call("POST", path, {"type": "lost_mode", "payload": {"message": "Test recovery message"}}, 201)
        assert admin.state(device)["lost_mode"]
        admin.call("POST", path, {"type": "lost_mode", "payload": {"enabled": False}}, 201)
        assert not admin.state(device)["lost_mode"]


def test_sqlite_archive_includes_committed_wal_and_excludes_sidecars(tmp_path):
    live = tmp_path / "find.db"
    with closing(sqlite3.connect(live)) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("CREATE TABLE state (value TEXT)")
        writer.execute("INSERT INTO state VALUES ('committed')")
        writer.commit()
        assert live.with_suffix(".db-wal").stat().st_size
        with writer:
            writer.execute("INSERT INTO state VALUES ('uncommitted')")
            result = subprocess.run(
                [sys.executable, "-c", COPY_AND_TAR, str(live)], check=True, capture_output=True, timeout=10,
            )
    saved = tmp_path / "restored.db"
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        assert archive.getnames() == ["find.db"]
        saved.write_bytes(archive.extractfile("find.db").read())
    with closing(sqlite3.connect(saved)) as conn:
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert conn.execute("SELECT value FROM state").fetchall() == [("committed",)]


def test_javascript_syntax():
    subprocess.run(["node", "--check", str(ROOT / "www" / "app.js")], check=True, timeout=10)


@pytest.mark.parametrize("script", ["common.sh", "linux-checkin.sh", "termux-checkin.sh"])
def test_shell_syntax(script):
    subprocess.run(["bash", "-n", str(ROOT / "clients" / script)], check=True, timeout=10)


@pytest.mark.parametrize("client", ["linux", "termux"])
@pytest.mark.skipif(any(not shutil.which(tool) for tool in ("jq", "flock", "timeout")), reason="collector tools required")
def test_collector_posts_telemetry_and_acknowledges_command(client, tmp_path):
    """Run each Bash entry point with mocked platform tools and HTTPS transport."""
    fake = tmp_path / "bin"
    fake.mkdir()
    events = tmp_path / "events.jsonl"

    def install(name, script):
        executable = fake / name
        executable.write_text(script)
        executable.chmod(0o700)

    install("curl", f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
path = args[-1]
response = Path(args[args.index("--output") + 1])
assert sys.stdin.read().startswith('header = "Authorization: Bearer find_')
report = json.loads(args[args.index("--data-binary") + 1]) if "--data-binary" in args else None
with open(os.environ["COLLECTOR_TEST_EVENTS"], "a") as out:
    out.write(json.dumps([path.split(".test")[1], report]) + "\\n")
if path.endswith("/checkin"):
    response.write_text('{{"source":"gps"}}')
elif path.endswith("/next"):
    seen = Path(os.environ["FIND_STATE_DIR"]) / "poll-seen"
    if seen.exists():
        print(204, end="")
        raise SystemExit
    seen.touch()
    response.write_text(json.dumps({{"id": "1" * 32, "type": "locate_now", "payload": {{}}}}))
else:
    response.write_text('{{}}')
print(200, end="")
""")
    commands = {
        "nmcli": '''
case "$*" in
    *ACTIVE,SSID*) printf 'yes:%s\\n' "$COLLECTOR_TEST_SSID" ;;
    *BSSID,SIGNAL*)
        printf 'scan\\n' >> "$FIND_STATE_DIR/scan-log"
        printf '02:00:00:00:00:01:74\\n'
        ;;
    *TYPE,STATE*) printf 'wifi:connected\\n' ;;
esac
''',
        "tailscale": """printf '%s' '{"Self":{"Relay":"fra"}}'""",
        "termux-location": """printf '%s' '{"latitude":12,"longitude":34,"accuracy":10}'""",
        "termux-battery-status": """printf '%s' '{"percentage":55,"status":"DISCHARGING"}'""",
        "termux-wifi-connectioninfo": """printf '%s' '{"ssid":"example-network"}'""",
        "termux-wifi-scaninfo": """printf '%s' '[{"bssid":"02:00:00:00:00:01","level":-63}]'""",
    }
    for name, script in commands.items():
        install(name, "#!/bin/sh\n" + script + "\n")
    env = os.environ | {
        "PATH": f"{fake}:{os.environ['PATH']}", "FIND_URL": ORIGIN, "FIND_TOKEN": "find_" + "Z" * 43,
        "FIND_STATE_DIR": str(tmp_path / "state"), "FIND_CLIENT_ENV": str(tmp_path / "missing"),
        "COLLECTOR_TEST_EVENTS": str(events),
        "COLLECTOR_TEST_SSID": "example-network",
    }
    result = subprocess.run(
        ["bash", str(ROOT / "clients" / f"{client}-checkin.sh")],
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    requests = [json.loads(line) for line in events.read_text().splitlines()]
    path, telemetry = requests[0]
    assert path == "/api/v1/checkin"
    assert telemetry["ssid"] == "example-network" and telemetry["bssids"][0]["rssi"] == -63
    if client == "termux":
        assert telemetry["battery_pct"] == 55 and telemetry["lat"] == 12
    else:
        assert telemetry["derp_region"] == "fra" and telemetry["network_type"] == "wifi"
    assert requests[2][0] == "/api/v1/checkin"
    assert requests[3][0].endswith("/ack") and requests[3][1]["status"] == "executed"
    if client == "linux":
        state = Path(env["FIND_STATE_DIR"])
        scans = state / "scan-log"
        assert scans.read_text().splitlines() == ["scan", "scan"]

        def linux_checkin(*args, **overrides):
            subprocess.run(
                ["bash", str(ROOT / "clients/linux-checkin.sh"), *args],
                env=env | {"FIND_LIGHTWEIGHT": "1"} | overrides,
                check=True, capture_output=True, timeout=20,
            )

        linux_checkin()
        requests = [json.loads(line) for line in events.read_text().splitlines()]
        assert requests[-2][0] == "/api/v1/checkin"
        assert requests[-2][1]["bssids"] == telemetry["bssids"]
        assert len(scans.read_text().splitlines()) == 2
        linux_checkin(COLLECTOR_TEST_SSID="changed-network")
        assert len(scans.read_text().splitlines()) == 3
        cached = state / "wifi.json"
        cached.write_text(json.dumps(json.loads(cached.read_text()) | {"ts": 0}))
        linux_checkin(COLLECTOR_TEST_SSID="changed-network")
        assert len(scans.read_text().splitlines()) == 4
        (state / "poll-seen").unlink()
        events.write_text("")
        linux_checkin("--wake", COLLECTOR_TEST_SSID="changed-network")
        requests = [json.loads(line) for line in events.read_text().splitlines()]
        assert [path for path, _ in requests[:2]] == ["/api/v1/commands/next", "/api/v1/checkin"]
        assert requests[2][0].endswith("/ack")
        assert len(scans.read_text().splitlines()) == 5


def test_canonical_pi_ui_login_contract():
    html = (ROOT / "www" / "index.html").read_text(encoding="utf-8")
    assert 'href="/static/login.css"' in html
    assert 'class="k-login-theme-btn"' in html
    assert 'class="k-login-footer"' in html and ">KπX</footer>" in html
    assert "<label for=\"username\">Username</label>" in html
    assert "<label for=\"password\">Password</label>" in html
    assert 'name="username" type="text" value="admin"' in html
    assert "Admin username" not in html and "Admin password" not in html
    css = (ROOT / "www" / "login.css").read_text(encoding="utf-8")
    assert ".k-login-theme-btn" in css and "top: 18px" in css and "right: 18px" in css
    assert ".k-login-footer" in css and "text-align: center" in css
    main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    assert '("/static/login.css", "login.css", "text/css")' in main_py
