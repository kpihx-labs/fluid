from datetime import datetime, timezone
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal[
    "phone", "tablet", "laptop", "desktop", "workstation", "server", "router", "iot",
    "tracker", "tag", "ble_tag", "fmdn_tag", "vehicle", "other",
]
Protocol = Literal["owntracks", "osmand", "fmdn", "fmd"]
Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$")]
SSID = Annotated[str, Field(min_length=1, max_length=64)]
RSSI = Annotated[int, Field(ge=-127, le=0)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]
Accuracy = Annotated[float, Field(ge=0, le=20_000_000)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Login(Input):
    username: str = Field(max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class Device(Input):
    name: str = Field(min_length=1, max_length=100)
    category: Category = "other"
    expected_interval_s: int = Field(default=900, ge=15, le=604800)
    notes: str = Field(default="", max_length=2000)
    beacon_id: Identifier | None = None

    @model_validator(mode="after")
    def check_beacon(self):
        if self.beacon_id and self.category != "ble_tag":
            raise ValueError("Beacon IDs require the BLE tag category")
        if self.beacon_id:
            self.beacon_id = self.beacon_id.casefold()
        return self


class Connector(Input):
    name: str = Field(min_length=1, max_length=100)
    protocol: Protocol
    device_id: Identifier
    external_id: str | None = Field(default=None, min_length=1, max_length=256)
    enabled: bool = True


class TokenLabel(Input):
    label: str = Field(min_length=1, max_length=100)


class Token(TokenLabel):
    device_id: Identifier | None = None
    connector_id: Identifier | None = None

    @model_validator(mode="after")
    def scope(self):
        if bool(self.device_id) == bool(self.connector_id):
            raise ValueError("Select exactly one device or connector")
        return self


class WiFi(Input):
    mac: str = Field(pattern=r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
    rssi: RSSI


class Beacon(Input):
    id: Identifier
    name: str | None = Field(default=None, max_length=128)
    rssi: RSSI


class Report(Input):
    device_id: Identifier | None = None
    ts: datetime | None = None
    lat: Latitude | None = None
    lon: Longitude | None = None
    accuracy_m: Accuracy | None = None
    battery_pct: float | None = Field(default=None, ge=0, le=100)
    charging: bool | None = None
    ssid: SSID | None = None
    bssids: list[WiFi] = Field(default_factory=list, max_length=64)
    ble_beacons: list[Beacon] = Field(default_factory=list, max_length=64)
    gateway_mac: str | None = Field(default=None, pattern=r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
    public_ip: IPv4Address | IPv6Address | None = None
    derp_region: Identifier | int | None = None
    lid_state: Literal["open", "closed", "unknown"] | None = None
    uptime_s: int | None = Field(default=None, ge=0, le=10**10)
    network_type: str | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def valid_fix(self):
        if (self.lat is None) != (self.lon is None):
            raise ValueError("Latitude and longitude are required together")
        if self.ts is not None:
            if self.ts.tzinfo is None:
                self.ts = self.ts.replace(tzinfo=timezone.utc)
            if not 0 <= self.ts.timestamp() <= datetime.now(timezone.utc).timestamp() + 60:
                raise ValueError("Report time is outside the accepted range")
        return self


class CommandPayload(Input):
    duration_s: int | None = Field(default=None, ge=1, le=120)
    message: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class Command(Input):
    type: Literal["ring", "locate_now", "lost_mode", "lock_notice", "cancel"]
    payload: CommandPayload = Field(default_factory=CommandPayload)


class Ack(Input):
    status: Literal["executed", "failed"]
    detail: str = Field(default="", max_length=500)


class Anchor(Input):
    name: str = Field(min_length=1, max_length=100)
    lat: Latitude
    lon: Longitude
    accuracy_m: Accuracy = 30.0
    bssids: list[str] = Field(default_factory=list, max_length=128)
    ssids: list[str] = Field(default_factory=list, max_length=32)
    gateway_macs: list[str] = Field(default_factory=list, max_length=32)
    public_ips: list[str] = Field(default_factory=list, max_length=32)
    from_device_id: Identifier | None = None
