"""SQLite WAL persistence for the AI Gateway.

The database is the sole source of truth for users, hashed API tokens,
settings and audit logs.  No usage tokens are seeded by default: the gateway
boots with zero usable credentials until an administrator creates one.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = "/data/ai_gateway.db"

NUMERIC_SETTINGS: dict[str, tuple[int, int]] = {
    "ip_rpm": (1, 1_000_000),
    "ip_burst": (1, 100_000),
    "default_token_rpm": (1, 1_000_000),
    "default_token_burst": (1, 100_000),
    "max_body_bytes": (1024, 107_374_182_400),
    "max_concurrency_per_backend": (1, 10_000),
    "stream_timeout_sec": (1, 7200),
}

DEFAULT_SETTINGS: dict[str, str] = {
    "ip_rpm": "30",
    "ip_burst": "15",
    "default_token_rpm": "60",
    "default_token_burst": "20",
    "max_body_bytes": str(10 * 1024 * 1024),
    "max_concurrency_per_backend": "8",
    "stream_timeout_sec": "600",
    "backends_enabled": "{}",
}

# Declarative Studio v5 meta-configuration registry.
# Every scope exposes direct limit fields and a nested parameter map; each field
# declares its type, min, max, step and default for live validation and UI schema.
# Backend scopes are added dynamically from gateway config without hardcoded hosts.
META_CONFIG_DEFAULTS: dict[str, dict[str, dict[str, dict[str, Any]]]] = {
    "global": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 10, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 600, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {},
    },
    "chat": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 10, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 600, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "temperature": {"type": "number", "min": 0, "max": 2, "step": 0.05, "default": 0.7},
            "max_tokens": {"type": "int", "min": 32, "max": 8192, "step": 32, "default": 512},
        },
    },
    "systemone": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 10, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 120, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {},
    },
    "audio-id": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 50, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 120, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "record_duration_sec": {"type": "int", "min": 3, "max": 30, "step": 1, "default": 12, "unit": "s"},
            "offset_sec": {"type": "int", "min": 0, "max": 600, "step": 1, "default": 0, "unit": "s"},
            "duration_sec": {"type": "int", "min": 3, "max": 30, "step": 1, "default": 12, "unit": "s"},
        },
    },
    "voice": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 50, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 600, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "stt_record_duration_sec": {"type": "int", "min": 3, "max": 60, "step": 1, "default": 15, "unit": "s"},
        },
    },
    "vision": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 25, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 600, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "image_steps": {"type": "int", "min": 1, "max": 50, "step": 1, "default": 20},
            "image_cfg": {"type": "number", "min": 1, "max": 20, "step": 0.5, "default": 7},
        },
    },
    "documents": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 250, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 600, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "pdf_max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 50, "unit": "MB"},
            "video_max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 250, "unit": "MB"},
        },
    },
    "detectors": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 25, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 300, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {},
    },
    "research": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 10, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 120, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "search_pages": {"type": "int", "min": 1, "max": 10, "step": 1, "default": 1},
            "search_limit": {"type": "int", "min": 1, "max": 50, "step": 1, "default": 10},
        },
    },
    "qmd": {
        "limits": {
            "max_upload_mb": {"type": "number", "min": 1, "max": 1024, "step": 1, "default": 10, "unit": "MB"},
            "timeout_sec": {"type": "int", "min": 1, "max": 7200, "step": 1, "default": 120, "unit": "s"},
            "max_concurrency": {"type": "int", "min": 1, "max": 1000, "step": 1, "default": 8},
        },
        "parameters": {
            "limit": {"type": "int", "min": 1, "max": 50, "step": 1, "default": 5},
            "min_score": {"type": "number", "min": 0, "max": 1, "step": 0.05, "default": 0},
        },
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'blocked')),
    rpm_limit INTEGER,
    burst_limit INTEGER,
    concurrency_limit INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL DEFAULT '[]',
    allowed_models_json TEXT NOT NULL DEFAULT '[]',
    rpm_override INTEGER,
    burst_override INTEGER,
    expires_at TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'blocked', 'revoked')),
    last_used_at TEXT,
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tokens_prefix ON tokens(prefix);
CREATE INDEX IF NOT EXISTS idx_tokens_user ON tokens(user_id);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    client_ip TEXT NOT NULL DEFAULT '',
    user_id INTEGER,
    user_name TEXT NOT NULL DEFAULT '',
    token_prefix TEXT NOT NULL DEFAULT '',
    backend TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    status INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_logs_ts ON audit_logs(ts DESC);
CREATE INDEX IF NOT EXISTS idx_logs_status ON audit_logs(status);
CREATE INDEX IF NOT EXISTS idx_logs_backend ON audit_logs(backend);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta_config_overrides (
    scope TEXT PRIMARY KEY,
    limits_json TEXT NOT NULL DEFAULT '{}',
    parameters_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return fallback


def _validate_status(value: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"status must be one of {', '.join(allowed)}")
    return value


def _optional_positive(value: Any, field: str, maximum: int = 1_000_000) -> int | None:
    if value is None or value == "":
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be an integer or null") from None
    if num < 0 or num > maximum:
        raise ValueError(f"{field} must be between 0 and {maximum}")
    return num


def _iso_or_none(value: Any, field: str) -> str | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def meta_config_defaults(registry: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Return the plain default values map for a declarative registry."""
    return {
        scope: {
            section: {key: spec["default"] for key, spec in entry.get(section, {}).items()}
            for section in ("limits", "parameters")
        }
        for scope, entry in registry.items()
    }


def meta_config_schema(registry: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Return public field metadata (type/min/max/step/default) for every scope."""
    return {
        scope: {
            section: {key: dict(spec) for key, spec in entry.get(section, {}).items()}
            for section in ("limits", "parameters")
        }
        for scope, entry in registry.items()
    }


def meta_config_merged(
    registry: dict[str, Any],
    overrides: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Merge global defaults, scope defaults, global overrides and scope overrides.

    Each scope exposes direct limit values, a nested ``limits`` map, effective
    scalar parameter values under ``limits``, and a ``parameters`` map of live
    ``min``/``max``/``step``/``default`` bound descriptors for UI sliders.
    """
    defaults = meta_config_defaults(registry)
    global_override = overrides.get("global") or {}
    out: dict[str, dict[str, Any]] = {}
    for scope, values in defaults.items():
        merged: dict[str, dict[str, Any]] = {"limits": {}, "parameters": {}}
        for section in ("limits", "parameters"):
            row = dict(values.get(section) or {})
            # A global override applies to any scope exposing that field.
            for key, val in (global_override.get(section) or {}).items():
                if key in row:
                    row[key] = val
            for key, val in ((overrides.get(scope) or {}).get(section) or {}).items():
                if key in row:
                    row[key] = val
            merged[section] = row
        param_specs: dict[str, dict[str, Any]] = {}
        for key, spec in (registry.get(scope, {}).get("parameters") or {}).items():
            item = dict(spec)
            if key in merged["parameters"]:
                item["default"] = merged["parameters"][key]
                item["value"] = merged["parameters"][key]
            param_specs[key] = item
        # Direct limits at scope level plus parameter values under limits keep
        # the scope object usable both as a flat limit map and a scalar reader.
        limits = dict(merged["limits"])
        for key, spec in param_specs.items():
            limits[key] = spec.get("default")
        merged["limits"] = limits
        merged["parameters"] = param_specs
        for key, val in limits.items():
            merged[key] = val
        out[scope] = merged
    return out


def _validate_meta_value(value: Any, spec: dict[str, Any], field: str) -> int | float:
    """Validate one numeric meta-config field against its declarative spec."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field} must be a number")
    if isinstance(value, (int, float)):
        num = value
    elif isinstance(value, str) and value.strip():
        try:
            num = float(value.strip())
        except ValueError:
            raise ValueError(f"{field} must be a number") from None
    else:
        raise ValueError(f"{field} must be a number")
    if isinstance(num, float) and (num != num or num in (float("inf"), float("-inf"))):
        raise ValueError(f"{field} must be finite")
    low, high = float(spec["min"]), float(spec["max"])
    if float(num) < low or float(num) > high:
        raise ValueError(f"{field} must be between {spec['min']} and {spec['max']}")
    if spec.get("type") == "int":
        if float(num) != int(num):
            raise ValueError(f"{field} must be an integer")
        return int(num)
    return int(num) if isinstance(num, int) else float(num)


def _normalize_meta_patch(
    scope: str,
    payload: Any,
    registry: dict[str, Any],
    existing: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Normalize and validate a partial scope object into limits/parameters maps."""
    if not isinstance(payload, dict):
        raise ValueError("meta-config payload must be an object")
    entry = registry.get(scope)
    if entry is None:
        raise ValueError(f"Unknown meta-config scope: {scope}")
    specs = {section: entry.get(section) or {} for section in ("limits", "parameters")}
    clean: dict[str, dict[str, Any]] = {"limits": {}, "parameters": {}}

    def put(key: str, val: Any, section: str | None = None) -> None:
        if section is None:
            section = "limits" if key in specs["limits"] else (
                "parameters" if key in specs["parameters"] else None
            )
        if section is None or key not in specs[section]:
            raise ValueError(f"Unknown meta-config field: {scope}.{key}")
        clean[section][key] = _validate_meta_value(val, specs[section][key], f"{scope}.{section}.{key}")

    direct: dict[str, Any] = {}
    for key, val in payload.items():
        if key == "limits":
            if not isinstance(val, dict):
                raise ValueError("limits must be an object")
        elif key == "parameters":
            if not isinstance(val, dict):
                raise ValueError("parameters must be an object")
        else:
            direct[key] = val
    for key, val in direct.items():
        put(key, val)
    for key, val in (payload.get("limits") or {}).items():
        put(key, val, "limits")
    for key, val in (payload.get("parameters") or {}).items():
        put(key, val, "parameters")
    if existing:
        for section in ("limits", "parameters"):
            merged_section = dict((existing.get(section) or {}), **clean[section])
            clean[section] = merged_section
    return clean


class Database:
    """Small, short-lived-connection SQLite wrapper safe for async handlers."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path or os.getenv("AI_GATEWAY_DB_PATH", DEFAULT_DB_PATH))
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._touch_lock = threading.Lock()
        self._pending_touches: dict[int, tuple[int, str]] = {}
        self._last_touch_flush: dict[int, float] = {}
        self.touch_flush_interval_sec = 30.0

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def init(self, initial: dict[str, Any] | None = None) -> None:
        """Create schema; seed sane defaults once on an empty DB (never tokens)."""
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            seeded = conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
            if seeded == 0:
                defaults = dict(DEFAULT_SETTINGS)
                if isinstance(initial, dict):
                    for key in NUMERIC_SETTINGS:
                        if key in initial and initial[key] is not None and initial[key] != "":
                            defaults[key] = str(int(initial[key]))
                conn.executemany(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    list(defaults.items()),
                )

    # ------------------------------------------------------------------ settings

    def get_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        merged = dict(DEFAULT_SETTINGS)
        merged.update({r["key"]: r["value"] for r in rows})
        out: dict[str, Any] = {}
        for key, raw in merged.items():
            if key in NUMERIC_SETTINGS:
                out[key] = int(raw)
            else:
                out[key] = _json_loads(raw, {})
        return out

    def set_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise ValueError("settings payload must be an object")
        updates: dict[str, str] = {}
        for key, val in values.items():
            if key in NUMERIC_SETTINGS:
                low, high = NUMERIC_SETTINGS[key]
                try:
                    num = int(val)
                except (TypeError, ValueError):
                    raise ValueError(f"{key} must be an integer") from None
                if num < low or num > high:
                    raise ValueError(f"{key} must be between {low} and {high}")
                updates[key] = str(num)
            elif key == "backends_enabled":
                if not isinstance(val, dict):
                    raise ValueError("backends_enabled must be an object")
                clean = {
                    str(k): bool(v)
                    for k, v in val.items()
                    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", str(k))
                }
                updates[key] = json.dumps(clean, separators=(",", ":"))
            else:
                raise ValueError(f"Unknown setting: {key}")
        if updates:
            with self.connect() as conn:
                conn.executemany(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    list(updates.items()),
                )
        return self.get_settings()

    # ------------------------------------------------------------ meta-config

    def get_meta_config_overrides(self) -> dict[str, dict[str, Any]]:
        """Return stored per-scope overrides (only explicitly set fields)."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT scope, limits_json, parameters_json FROM meta_config_overrides"
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            out[row["scope"]] = {
                "limits": _json_loads(row["limits_json"], {}),
                "parameters": _json_loads(row["parameters_json"], {}),
            }
        return out

    def get_meta_config_bundle(self, registry: dict[str, Any]) -> dict[str, Any]:
        """Return the full GET /api/admin/meta-config contract payload."""
        overrides = self.get_meta_config_overrides()
        return {
            "meta_config": meta_config_merged(registry, overrides),
            "overrides": overrides,
            "defaults": meta_config_merged(registry, {}),
            "schema": meta_config_schema(registry),
            "scopes": sorted(registry),
        }

    def patch_meta_config(
        self,
        scope: str,
        payload: Any,
        registry: dict[str, Any],
    ) -> dict[str, Any]:
        """Validate and atomically apply a partial scope override, returning the full bundle."""
        if scope not in registry:
            raise ValueError(f"Unknown meta-config scope: {scope}")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT limits_json, parameters_json FROM meta_config_overrides WHERE scope = ?",
                    (scope,),
                ).fetchone()
                existing = {
                    "limits": _json_loads(row["limits_json"], {}),
                    "parameters": _json_loads(row["parameters_json"], {}),
                } if row else None
                clean = _normalize_meta_patch(scope, payload, registry, existing)
                conn.execute(
                    "INSERT INTO meta_config_overrides (scope, limits_json, parameters_json, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(scope) DO UPDATE SET "
                    "limits_json=excluded.limits_json, parameters_json=excluded.parameters_json, "
                    "updated_at=excluded.updated_at",
                    (
                        scope,
                        json.dumps(clean["limits"], separators=(",", ":")),
                        json.dumps(clean["parameters"], separators=(",", ":")),
                        utc_now(),
                    ),
                )
            except Exception:
                conn.rollback()
                raise
        return self.get_meta_config_bundle(registry)

    def reset_meta_config(self, scope: str, registry: dict[str, Any]) -> dict[str, Any]:
        """Atomically delete all overrides for one scope, returning the full bundle."""
        if scope not in registry:
            raise ValueError(f"Unknown meta-config scope: {scope}")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM meta_config_overrides WHERE scope = ?", (scope,))
            except Exception:
                conn.rollback()
                raise
        return self.get_meta_config_bundle(registry)

    # --------------------------------------------------------------------- users

    @staticmethod
    def _user_dict(row: sqlite3.Row) -> dict[str, Any]:
        return dict(row)

    def list_users(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT u.*, "
                "  (SELECT COUNT(*) FROM tokens t WHERE t.user_id = u.id) AS token_count, "
                "  (SELECT COUNT(*) FROM tokens t WHERE t.user_id = u.id AND t.status = 'active') AS active_token_count "
                "FROM users u ORDER BY u.id DESC"
            ).fetchall()
        return [self._user_dict(r) for r in rows]

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._user_dict(row) if row else None

    def create_user(
        self,
        name: str,
        note: str = "",
        status: str = "active",
        rpm_limit: Any = None,
        burst_limit: Any = None,
        concurrency_limit: Any = None,
    ) -> dict[str, Any]:
        name = str(name or "").strip()
        if not name or len(name) > 128:
            raise ValueError("name is required (max 128 characters)")
        _validate_status(status, ("active", "blocked"))
        limits = (
            _optional_positive(rpm_limit, "rpm_limit"),
            _optional_positive(burst_limit, "burst_limit"),
            _optional_positive(concurrency_limit, "concurrency_limit"),
        )
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO users (name, note, status, rpm_limit, burst_limit, concurrency_limit, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, str(note or "")[:1000], status, *limits, utc_now()),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._user_dict(row)

    def update_user(self, user_id: int, values: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(values, dict):
            raise ValueError("payload must be an object")
        allowed = {"name", "note", "status", "rpm_limit", "burst_limit", "concurrency_limit"}
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"Unknown user fields: {', '.join(sorted(unknown))}")
        sets: list[str] = []
        params: list[Any] = []
        for key, val in values.items():
            if key == "name":
                val = str(val or "").strip()
                if not val or len(val) > 128:
                    raise ValueError("name is required (max 128 characters)")
            elif key == "note":
                val = str(val or "")[:1000]
            elif key == "status":
                val = _validate_status(str(val), ("active", "blocked"))
            else:
                val = _optional_positive(val, key)
            sets.append(f"{key} = ?")
            params.append(val)
        if not sets:
            return self.get_user(user_id)
        params.append(user_id)
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", params)
            if not cur.rowcount:
                return None
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._user_dict(row)

    def delete_user(self, user_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            return bool(cur.rowcount)

    # -------------------------------------------------------------------- tokens

    @staticmethod
    def _token_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["scopes"] = _json_loads(data.pop("scopes_json"), [])
        data["allowed_models"] = _json_loads(data.pop("allowed_models_json"), [])
        return data

    def list_tokens(self) -> list[dict[str, Any]]:
        self.flush_touches()
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.*, u.name AS user_name FROM tokens t "
                "LEFT JOIN users u ON u.id = t.user_id ORDER BY t.id DESC"
            ).fetchall()
        return [self._token_dict(r) for r in rows]

    def get_token(self, token_id: int) -> dict[str, Any] | None:
        self.flush_touches(token_id)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT t.*, u.name AS user_name FROM tokens t "
                "LEFT JOIN users u ON u.id = t.user_id WHERE t.id = ?",
                (token_id,),
            ).fetchone()
        return self._token_dict(row) if row else None

    def find_token_by_prefix(self, prefix: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM tokens WHERE prefix = ?", (prefix,)).fetchall()
        return [self._token_dict(r) for r in rows]

    def create_token(
        self,
        *,
        user_id: int,
        label: str,
        prefix: str,
        token_hash: str,
        scopes: list[str],
        allowed_models: list[str] | None = None,
        rpm_override: Any = None,
        burst_override: Any = None,
        expires_at: Any = None,
    ) -> dict[str, Any]:
        label = str(label or "").strip()
        if not label or len(label) > 128:
            raise ValueError("label is required (max 128 characters)")
        if not isinstance(scopes, list) or not scopes:
            raise ValueError("scopes must be a non-empty list")
        clean_scopes = sorted({str(s).strip().lower() for s in scopes if str(s).strip()})
        if not clean_scopes:
            raise ValueError("scopes must contain at least one backend or '*'")
        if len(clean_scopes) > 64:
            raise ValueError("too many scopes")
        models = allowed_models or []
        if not isinstance(models, list):
            raise ValueError("allowed_models must be a list")
        clean_models = sorted({str(m).strip() for m in models if str(m).strip()})
        with self.connect() as conn:
            user = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
            if not user:
                raise ValueError("user not found")
            cur = conn.execute(
                "INSERT INTO tokens (user_id, label, prefix, token_hash, scopes_json, allowed_models_json, "
                "rpm_override, burst_override, expires_at, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                (
                    user_id,
                    label,
                    prefix,
                    token_hash,
                    json.dumps(clean_scopes, separators=(",", ":")),
                    json.dumps(clean_models, separators=(",", ":")),
                    _optional_positive(rpm_override, "rpm_override"),
                    _optional_positive(burst_override, "burst_override"),
                    _iso_or_none(expires_at, "expires_at"),
                    utc_now(),
                ),
            )
            row = conn.execute(
                "SELECT t.*, u.name AS user_name FROM tokens t "
                "LEFT JOIN users u ON u.id = t.user_id WHERE t.id = ?",
                (cur.lastrowid,),
            ).fetchone()
        return self._token_dict(row)

    def update_token(self, token_id: int, values: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(values, dict):
            raise ValueError("payload must be an object")
        allowed = {
            "label", "scopes", "allowed_models", "rpm_override",
            "burst_override", "expires_at", "status",
        }
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"Unknown token fields: {', '.join(sorted(unknown))}")
        sets: list[str] = []
        params: list[Any] = []
        for key, val in values.items():
            if key == "label":
                val = str(val or "").strip()
                if not val or len(val) > 128:
                    raise ValueError("label is required (max 128 characters)")
            elif key == "status":
                val = _validate_status(str(val), ("active", "blocked", "revoked"))
            elif key == "scopes":
                if not isinstance(val, list) or not val:
                    raise ValueError("scopes must be a non-empty list")
                clean = sorted({str(s).strip().lower() for s in val if str(s).strip()})
                if not clean:
                    raise ValueError("scopes must not be empty")
                val = json.dumps(clean, separators=(",", ":"))
                key = "scopes_json"
            elif key == "allowed_models":
                if not isinstance(val, list):
                    raise ValueError("allowed_models must be a list")
                clean = sorted({str(m).strip() for m in val if str(m).strip()})
                val = json.dumps(clean, separators=(",", ":"))
                key = "allowed_models_json"
            elif key in ("rpm_override", "burst_override"):
                val = _optional_positive(val, key)
            elif key == "expires_at":
                val = _iso_or_none(val, "expires_at")
            sets.append(f"{key} = ?")
            params.append(val)
        if not sets:
            return self.get_token(token_id)
        params.append(token_id)
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE tokens SET {', '.join(sets)} WHERE id = ?", params)
            if not cur.rowcount:
                return None
        return self.get_token(token_id)

    def set_token_status(self, token_id: int, status: str) -> dict[str, Any] | None:
        return self.update_token(token_id, {"status": status})

    def delete_token(self, token_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM tokens WHERE id = ?", (token_id,))
            return bool(cur.rowcount)

    def touch_token(self, token_id: int) -> None:
        """Buffer request_count/last_used_at in memory and flush at most once per 30s per token."""
        now_mono = time.monotonic()
        now_iso = utc_now()
        should_flush = False
        with self._touch_lock:
            prev_count, _ = self._pending_touches.get(token_id, (0, now_iso))
            self._pending_touches[token_id] = (prev_count + 1, now_iso)
            last_flush = self._last_touch_flush.get(token_id, 0.0)
            if now_mono - last_flush >= self.touch_flush_interval_sec:
                should_flush = True
        if should_flush:
            self.flush_touches(token_id)

    def flush_touches(self, token_id: int | None = None) -> int:
        """Persist buffered token touches to SQLite atomically."""
        now_mono = time.monotonic()
        with self._touch_lock:
            if token_id is not None:
                entry = self._pending_touches.pop(token_id, None)
                if entry is None:
                    return 0
                batch = [(entry[1], entry[0], token_id)]
                self._last_touch_flush[token_id] = now_mono
            else:
                if not self._pending_touches:
                    return 0
                batch = [(ts, cnt, tid) for tid, (cnt, ts) in self._pending_touches.items()]
                for tid in self._pending_touches:
                    self._last_touch_flush[tid] = now_mono
                self._pending_touches.clear()
        with self.connect() as conn:
            conn.executemany(
                "UPDATE tokens SET last_used_at = ?, request_count = request_count + ? WHERE id = ?",
                batch,
            )
        return len(batch)

    # --------------------------------------------------------------------- logs

    def insert_log(
        self,
        *,
        client_ip: str = "",
        user_id: int | None = None,
        user_name: str = "",
        token_prefix: str = "",
        backend: str = "",
        model: str = "",
        method: str = "",
        path: str = "",
        status: int = 0,
        latency_ms: float = 0.0,
        error: str = "",
    ) -> dict[str, Any]:
        record = {
            "ts": utc_now(),
            "client_ip": str(client_ip or "")[:128],
            "user_id": user_id,
            "user_name": str(user_name or "")[:128],
            "token_prefix": str(token_prefix or "")[:32],
            "backend": str(backend or "")[:64],
            "model": str(model or "")[:256],
            "method": str(method or "")[:16],
            "path": str(path or "")[:512],
            "status": int(status),
            "latency_ms": round(float(latency_ms), 1),
            "error": str(error or "")[:500],
        }
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO audit_logs (ts, client_ip, user_id, user_name, token_prefix, backend, "
                "model, method, path, status, latency_ms, error) "
                "VALUES (:ts, :client_ip, :user_id, :user_name, :token_prefix, :backend, "
                ":model, :method, :path, :status, :latency_ms, :error)",
                record,
            )
            record["id"] = cur.lastrowid
        return record

    def rotate_token(
        self,
        *,
        token_id: int,
        prefix: str,
        token_hash: str,
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            old = conn.execute(
                "SELECT * FROM tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
            if not old:
                return None
            conn.execute(
                "UPDATE tokens SET status = 'revoked' WHERE id = ?",
                (token_id,),
            )
            cur = conn.execute(
                """
                INSERT INTO tokens (
                    user_id, label, prefix, token_hash, scopes_json,
                    allowed_models_json, rpm_override, burst_override,
                    expires_at, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (
                    old["user_id"],
                    old["label"],
                    prefix,
                    token_hash,
                    old["scopes_json"],
                    old["allowed_models_json"],
                    old["rpm_override"],
                    old["burst_override"],
                    old["expires_at"],
                    utc_now(),
                ),
            )
            new_row = conn.execute(
                """
                SELECT t.*, u.name AS user_name
                FROM tokens t LEFT JOIN users u ON u.id = t.user_id
                WHERE t.id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()
        return self._token_dict(new_row) if new_row else None

    def list_logs(
        self,
        *,
        user: str | None = None,
        token_prefix: str | None = None,
        backend: str | None = None,
        status: int | str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if user:
            clauses.append("(user_name LIKE ? OR CAST(user_id AS TEXT) = ?)")
            params.extend([f"%{user}%", str(user)])
        if token_prefix:
            clauses.append("token_prefix LIKE ?")
            params.append(f"%{token_prefix.strip()}%")
        if backend:
            clauses.append("backend = ?")
            params.append(backend)
        if status is not None and str(status) != "":
            try:
                code = int(status)
            except ValueError:
                raise ValueError("status filter must be an integer") from None
            if 100 <= code <= 599:
                clauses.append("status = ?")
                params.append(code)
            elif code == 0:
                clauses.append("status >= 400")
        if search:
            like = f"%{search}%"
            clauses.append(
                "(path LIKE ? OR error LIKE ? OR user_name LIKE ? OR token_prefix LIKE ? "
                "OR model LIKE ? OR client_ip LIKE ?)"
            )
            params.extend([like] * 6)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        with self.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM audit_logs {where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM audit_logs {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}

    def metrics(self, window_sec: int = 86400) -> dict[str, Any]:
        since = (datetime.now(timezone.utc) - timedelta(seconds=window_sec)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS requests, "
                "SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END) AS errors, "
                "AVG(latency_ms) AS avg_latency_ms "
                "FROM audit_logs WHERE ts >= ?",
                (since,),
            ).fetchone()
            users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            active_users = conn.execute(
                "SELECT COUNT(*) FROM users WHERE status = 'active'"
            ).fetchone()[0]
            tokens = conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0]
            active_tokens = conn.execute(
                "SELECT COUNT(*) FROM tokens t JOIN users u ON u.id = t.user_id "
                "WHERE t.status = 'active' AND u.status = 'active' "
                "AND (t.expires_at IS NULL OR t.expires_at > ?)",
                (utc_now(),),
            ).fetchone()[0]
        return {
            "requests": int(row["requests"] or 0),
            "errors": int(row["errors"] or 0),
            "avg_latency_ms": round(float(row["avg_latency_ms"] or 0.0), 1),
            "total_users": int(users),
            "active_users": int(active_users),
            "total_tokens": int(tokens),
            "active_tokens": int(active_tokens),
            "window_sec": window_sec,
        }
