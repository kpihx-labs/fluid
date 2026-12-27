"""Device recovery contracts exercised over real HTTP route boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
import io
import json
import os
from pathlib import Path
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
                        {"ts": time.time() - 100 * 86400}]:
            checkin(client, token, invalid, 422)
        assert client.post("/api/v1/checkin", content=b" " * 65537, headers=bearer(token)).status_code == 413
        state = admin.state(device)
        assert (state["freshness"], state["fix_freshness"]) == ("fresh", "stale")
        assert state["lat"] == FIX["lat"] and state["battery_pct"] == 71
        result = admin.call("GET", f"devices/{device}/history?hours=24")
        assert [row["lat"] for row in result] == [8, FIX["lat"]]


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
    *ACTIVE,SSID*) printf 'yes:example-network\\n' ;;
    *BSSID,SIGNAL*) printf '02:00:00:00:00:01:74\\n' ;;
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
