from pathlib import Path
import os

from pydantic import BaseModel, Field, HttpUrl, model_validator
import yaml

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    admin_username: str = Field("", max_length=128)
    admin_password_hash: str = Field("", max_length=512)
    db_path: Path = Path("/data/find.db")
    lockout_enabled: bool
    lockout_attempts: int = Field(ge=1, le=50)
    lockout_seconds: int = Field(ge=10, le=86400)
    session_seconds: int = Field(ge=60, le=86400)
    beacondb_enabled: bool
    beacondb_url: HttpUrl
    beacondb_timeout_s: float = Field(gt=0, le=5)
    mmdb_path: str
    derp_enabled: bool
    history_days: int = Field(ge=30, le=3650)
    fmd_upstream: str = ""
    fmdn_upstream: str = ""
    fresh_max_seconds: int = Field(default=1200, gt=0)
    stale_max_seconds: int = Field(default=7200, gt=0)
    carrier_host: str = ""

    @model_validator(mode="after")
    def freshness_order(self):
        if self.stale_max_seconds <= self.fresh_max_seconds:
            raise ValueError("stale_max_seconds must exceed fresh_max_seconds")
        return self

    @classmethod
    def load(cls):
        path = Path(os.environ.get("FIND_CONFIG", ROOT / "config.yaml"))
        values = yaml.safe_load(path.read_text())
        for key in cls.model_fields:
            env = f"FIND_{key.upper()}"
            if env in os.environ:
                values[key] = os.environ[env]
        return cls(**values)
