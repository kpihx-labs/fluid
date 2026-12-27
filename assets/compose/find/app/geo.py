"""Ordered resolution. Only the opt-in Wi-Fi resolver makes network requests."""

from dataclasses import dataclass
from ipaddress import ip_address
import json
import logging
import math
from pathlib import Path
import threading
import time

import httpx
from pydantic import TypeAdapter

from app.models import Accuracy, Latitude, Longitude

LOG = logging.getLogger(__name__)
DERP = {}
for ident, code, lat, lon in json.loads(Path(__file__).with_name("derp.json").read_text()):
    DERP[str(ident)] = DERP[code] = (lat, lon, code)
COORDINATES = TypeAdapter(tuple[Latitude, Longitude, Accuracy | None])


@dataclass(frozen=True)
class Fix:
    lat: float
    lon: float
    accuracy_m: float | None
    source: str
    attribution: dict | None = None


def checked_fix(lat, lon, accuracy, source, attribution=None):
    return Fix(*COORDINATES.validate_python((lat, lon, accuracy)), source, attribution)


class Resolver:
    def __init__(self, settings, http, ip_lookup=None):
        self.settings = settings
        self.http = http
        self.ip_lookup = ip_lookup
        self.wifi_slots = threading.BoundedSemaphore(4)

    def primary(self, report, channel):
        if report.lat is not None:
            source = channel if channel in ("fmd", "fmdn") else "gps"
            return Fix(report.lat, report.lon, report.accuracy_m, source)
        if not (report.bssids and self.settings.beacondb_enabled and self.wifi_slots.acquire(False)):
            return None
        try:
            aps = {ap.mac.lower(): ap.rssi for ap in report.bssids}
            body = {
                "wifiAccessPoints": [
                    {"macAddress": mac, "signalStrength": signal} for mac, signal in aps.items()
                ],
                "considerIp": False,
            }
            deadline = time.monotonic() + self.settings.beacondb_timeout_s
            with self.http.stream(
                "POST", str(self.settings.beacondb_url), json=body, headers={"Accept-Encoding": "identity"},
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 16384 or time.monotonic() > deadline:
                        return None
            data = json.loads(raw)
            loc = data["location"]
            return checked_fix(loc["lat"], loc["lng"], data["accuracy"], "beacondb")
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            return None
        finally:
            self.wifi_slots.release()

    def anchor(self, conn, report, ts=None):
        macs = {ap.mac.lower() for ap in report.bssids}
        gw = report.gateway_mac.lower() if report.gateway_mac else None
        pub_ip = str(report.public_ip) if report.public_ip and report.public_ip.is_global else None
        if not (macs or gw or pub_ip):
            return None
        rows = conn.execute(
            "SELECT * FROM anchors ORDER BY auto_learned ASC, updated_at DESC"
        ).fetchall()
        best = None
        for row in rows:
            if row["auto_learned"] and ts is not None and ts < row["updated_at"] - 600:
                continue
            a_bssids = {m.lower() for m in json.loads(row["bssids"])}
            a_gws = {m.lower() for m in json.loads(row["gateway_macs"])}
            a_ips = set(json.loads(row["public_ips"]))
            shared_b = macs.intersection(a_bssids)
            min_b = 2 if row["auto_learned"] else 1
            if len(shared_b) >= min_b:
                return Fix(row["lat"], row["lon"], row["accuracy_m"], "anchor", {
                    "anchor_id": row["id"], "anchor_name": row["name"],
                    "matched_by": "bssid", "shared_bssids": len(shared_b),
                    "auto_learned": bool(row["auto_learned"]),
                })
            if gw and gw in a_gws and best is None:
                best = Fix(row["lat"], row["lon"], row["accuracy_m"], "anchor", {
                    "anchor_id": row["id"], "anchor_name": row["name"],
                    "matched_by": "gateway_mac",
                    "auto_learned": bool(row["auto_learned"]),
                })
            elif pub_ip and pub_ip in a_ips and best is None:
                best = Fix(row["lat"], row["lon"], max(row["accuracy_m"], 100), "anchor", {
                    "anchor_id": row["id"], "anchor_name": row["name"],
                    "matched_by": "public_ip",
                    "auto_learned": bool(row["auto_learned"]),
                })
        return best

    def witness(self, conn, device_id, ts, report):
        macs = {ap.mac.lower() for ap in report.bssids}
        pub_ip = str(report.public_ip) if report.public_ip and report.public_ip.is_global else None
        if len(macs) < 2 and not report.ssid and not pub_ip:
            return None
        rows = conn.execute(
            """SELECT r.*, d.name FROM reports r JOIN devices d ON d.id=r.device_id
               WHERE r.source='gps' AND r.device_id!=?
               AND d.category IN ('phone','tablet') AND r.ts BETWEEN ? AND ?
               ORDER BY ABS(r.ts - ?), r.id DESC""",
            (device_id, ts - 600, ts + 600, ts),
        )
        for row in rows:
            if fix := witness_fix(row, macs, report.ssid, report.network_type, pub_ip):
                return fix
        return None

    def coarse(self, report):
        if report.public_ip and report.public_ip.is_global and self.ip_lookup:
            try:
                location = self.ip_lookup(ip_address(report.public_ip))
                if location:
                    return checked_fix(
                        location["latitude"], location["longitude"],
                        max(1000, (location.get("accuracy_radius") or 25) * 1000), "ip",
                    )
            except (OSError, ValueError, KeyError, TypeError):
                LOG.warning("Local IP geolocation lookup failed")
        if report.derp_region is not None and self.settings.derp_enabled:
            region = DERP.get(str(report.derp_region).lower())
            if region:
                lat, lon, code = region
                return Fix(lat, lon, 500_000, "derp", {"region": code})
        return None


def witness_fix(phone, macs, ssid, network_type, public_ip=None):
    data = json.loads(phone["telemetry"])
    shared = macs.intersection(ap["mac"].lower() for ap in data.get("bssids", []))
    phone_ssid = data.get("ssid")
    same_ssid = bool(ssid and phone_ssid and ssid == phone_ssid)
    hotspot = same_ssid and (
        network_type == "hotspot" or data.get("network_type") == "hotspot"
    )
    phone_ip = data.get("public_ip")
    same_ip = bool(public_ip and phone_ip and str(public_ip) == str(phone_ip))
    if len(shared) >= 2 or hotspot or same_ssid or same_ip:
        matched_by = (
            "bssids" if len(shared) >= 2
            else "hotspot" if hotspot
            else "ssid" if same_ssid
            else "public_ip"
        )
        acc_floor = 30 if matched_by in ("bssids", "hotspot") else 150
        return Fix(phone["lat"], phone["lon"], max(acc_floor, phone["accuracy_m"] or 0), "phone-witness", {
            "device_id": phone["device_id"], "device_name": phone["name"], "ts": phone["ts"],
            "matched_by": matched_by,
            "shared_bssids": len(shared),
        })
    return None


def ble_fix(observer, name, fix, rssi):
    # Log-distance estimate using -59 dBm at one metre and path-loss exponent 2.
    distance = round(math.pow(10, (-59 - rssi) / 20), 1)
    return Fix(fix.lat, fix.lon, max(10, fix.accuracy_m or 0) + distance, "ble-witness", {
        "device_id": observer, "device_name": name, "observer_source": fix.source,
        "rssi": rssi, "distance_hint_m": distance,
        "observer_attribution": fix.attribution,
    })
