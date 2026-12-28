"""Short-lived SQLite connections and explicit single-writer transactions."""

from contextlib import contextmanager, closing
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
    expected_interval_s INTEGER NOT NULL, notes TEXT NOT NULL, beacon_id TEXT UNIQUE,
    lost_mode INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS connectors (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, protocol TEXT NOT NULL,
    device_id TEXT NOT NULL REFERENCES devices ON DELETE CASCADE,
    external_id TEXT, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS tokens (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL, device_id TEXT REFERENCES devices ON DELETE CASCADE,
    connector_id TEXT REFERENCES connectors ON DELETE CASCADE,
    created_at REAL NOT NULL, revoked_at REAL,
    CHECK ((device_id IS NULL) != (connector_id IS NULL))
);
CREATE TABLE IF NOT EXISTS sessions (
    digest TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires_at REAL NOT NULL,
    credential_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (
    peer TEXT PRIMARY KEY, failures INTEGER NOT NULL, until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices ON DELETE CASCADE,
    ts REAL NOT NULL, received_at REAL NOT NULL, channel TEXT NOT NULL, telemetry TEXT NOT NULL,
    lat REAL, lon REAL, accuracy_m REAL, source TEXT, attribution TEXT,
    UNIQUE (device_id, ts, channel)
);
CREATE INDEX IF NOT EXISTS reports_fix ON reports(device_id, ts DESC) WHERE source IS NOT NULL;
CREATE INDEX IF NOT EXISTS reports_witness ON reports(ts) WHERE channel = 'checkin' AND source = 'gps';
CREATE INDEX IF NOT EXISTS reports_retention ON reports(ts);
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices ON DELETE CASCADE,
    type TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', delivered_at REAL, delivery_until REAL,
    finished_at REAL, detail TEXT
);
CREATE INDEX IF NOT EXISTS command_queue ON commands(device_id, status, created_at);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS anchors (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
    accuracy_m REAL NOT NULL DEFAULT 30, bssids TEXT NOT NULL DEFAULT '[]',
    ssids TEXT NOT NULL DEFAULT '[]', gateway_macs TEXT NOT NULL DEFAULT '[]',
    public_ips TEXT NOT NULL DEFAULT '[]', auto_learned INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
"""


class Database:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 15000")
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                yield conn

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)

    def prune(self, days):
        """Prune expired auth state always; prune history only for finite retention.

        days <= 0 means unlimited retention: reports, events and queued commands are
        never deleted by the retention sweep.
        """
        now = time.time()
        with self.connect(write=True) as conn:
            conn.execute("DELETE FROM login_attempts WHERE until <= ?", (now,))
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            if days > 0:
                cutoff = now - days * 86400
                conn.execute("DELETE FROM reports WHERE ts < ?", (cutoff,))
                conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
                conn.execute("DELETE FROM commands WHERE expires_at < ?", (cutoff,))


def event(conn, action, target=None, detail=None):
    conn.execute(
        "INSERT INTO events(ts, action, target, detail) VALUES (?, ?, ?, ?)",
        (time.time(), action, target, detail),
    )


def row_json(row, *fields):
    result = dict(row)
    for name in fields:
        if result.get(name) is not None:
            result[name] = json.loads(result[name])
    return result
