#!/usr/bin/env python3
"""A1: Syncthing folder marker, GUI apikey and truthful DB-status health."""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import continuous  # noqa: E402


def test_marker_creation_is_idempotent_and_preserves_data() -> None:
    with tempfile.TemporaryDirectory() as td:
        data = Path(td) / "nested" / "data"
        data.mkdir(parents=True)
        (data / "user-file.txt").write_text("keep", encoding="utf-8")
        assert continuous.ensure_folder_marker(data, ".stfolder") is True
        assert (data / ".stfolder").is_dir()
        assert (data / "user-file.txt").read_text(encoding="utf-8") == "keep"
        assert continuous.ensure_folder_marker(data, ".stfolder") is True
        assert not continuous.ensure_folder_marker(data, "../escape")


def test_marker_name_from_config() -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg = Path(td) / "config.xml"
        cfg.write_text(
            "<configuration><folder id='fluid-alpha'><markerName>.custom-marker</markerName></folder></configuration>",
            encoding="utf-8",
        )
        assert continuous.marker_name_for(cfg, "fluid-alpha") == ".custom-marker"
        assert continuous.marker_name_for(cfg, "fluid-beta") == ".stfolder"
        assert continuous.marker_name_for(None, "fluid-alpha") == ".stfolder"


def test_apikey_generation_persists_and_is_idempotent() -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg = Path(td) / "config" / "config.xml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(
            "<configuration><gui enabled='true'><address>127.0.0.1:8384</address><apikey></apikey></gui></configuration>",
            encoding="utf-8",
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            key = continuous.ensure_apikey(cfg)
        assert key and len(key) >= 16
        assert key not in (out.getvalue() + err.getvalue())
        assert continuous.config_apikey(Path(td)) == key
        assert continuous.ensure_apikey(cfg) == key
        root = ET.parse(cfg).getroot()
        assert root.findtext("gui/apikey") == key


def test_build_config_xml_preserves_existing_apikey() -> None:
    cfg = {
        "sync": {"successor_window_k": 1},
        "continuous": {
            "resync_interval_sec": 30,
            "config_dir": "/tmp/unused-config",
            "status_dir": "/tmp/unused-status",
            "data_root": "/tmp/unused-data",
            "listen_addr": "tcp://0.0.0.0:22000",
            "gui_addr": "127.0.0.1:8384",
        }
    }
    stacks = {
        "stacks": {
            "alpha": {
                "carriers": ["node-a", "node-b"],
                "placement": "single-writer",
                "replication": {"mode": "continuous", "data_path": "/tmp/unused-data/alpha"},
            }
        }
    }
    infra = {"infras": {"node-a": {"magicdns": "node-a"}, "node-b": {"magicdns": "node-b"}}}
    root, _ = continuous.build_config_xml(
        identity="node-a",
        cfg=cfg,
        stacks=stacks,
        infra=infra,
        holder_of={"alpha": "node-a"},
        apikey="persisted-key-1234567890",
    )
    assert root.findtext("gui/apikey") == "persisted-key-1234567890"


def test_folder_health_maps_error_to_unhealthy_and_zero_completion() -> None:
    db = {
        "state": "error",
        "error": "folder marker missing (this indicates potential data loss, etc.)",
        "globalFiles": 0,
        "localFiles": 0,
        "globalBytes": 0,
        "localBytes": 0,
        "needBytes": 0,
    }
    h = continuous.folder_health(db, {"connections": {"dev1": {"connected": True}}})
    assert h["healthy"] is False
    assert h["status"] == "ERROR"
    assert h["state"] == "error"
    assert h["error"]
    assert h["completion_pct"] == 0
    assert h["global_files"] == 0 and h["local_bytes"] == 0

    unknown = continuous.folder_health(None, None)
    assert unknown["healthy"] is False
    assert unknown["state"] == "unknown"
    assert unknown["status"] == "UNKNOWN"
    assert unknown["completion_pct"] == 0

    ok = continuous.folder_health(
        {
            "state": "idle",
            "error": "",
            "globalFiles": 10,
            "localFiles": 10,
            "globalBytes": 1000,
            "localBytes": 1000,
            "needBytes": 0,
            "needFiles": 0,
        },
        {"connections": {"dev1": {"connected": True}}},
    )
    assert ok["healthy"] is True and ok["status"] == "OK" and ok["completion_pct"] == 100

    degraded = continuous.folder_health(
        {"state": "syncing", "error": "", "globalBytes": 1000, "needBytes": 500},
        {"connections": {"dev1": {"connected": True}}},
    )
    assert degraded["healthy"] is False and degraded["status"] == "DEGRADED"
    assert degraded["completion_pct"] == 50.0

    offline_peer = continuous.folder_health(
        {"state": "idle", "error": "", "globalBytes": 1000, "needBytes": 500},
        {"connections": {"dev1": {"connected": False}}},
    )
    assert offline_peer["healthy"] is True


def test_cmd_status_fails_closed_on_error_folder() -> None:
    with tempfile.TemporaryDirectory() as td:
        status_dir = Path(td) / "continuous"
        config_dir = Path(td) / "syncthing"
        config_dir.mkdir(parents=True)
        cfg_path = config_dir / "config.xml"
        cfg_path.write_text("<configuration><gui><apikey>abc123</apikey></gui></configuration>", encoding="utf-8")
        cfg = {
            "continuous": {
                "resync_interval_sec": 30,
                "config_dir": str(config_dir),
                "status_dir": str(status_dir),
                "data_root": str(Path(td) / "data"),
                "listen_addr": "tcp://0.0.0.0:22000",
                "gui_addr": "127.0.0.1:8384",
            }
        }
        stacks = {
            "stacks": {
                "alpha": {
                    "carriers": ["node-a", "node-b"],
                    "placement": "single-writer",
                    "replication": {"mode": "continuous", "data_path": str(Path(td) / "data" / "alpha")},
                }
            }
        }
        args = argparse.Namespace(identity="node-a", stack="alpha")
        db = {"state": "error", "error": "folder marker missing", "globalFiles": 0, "globalBytes": 0, "localBytes": 0}
        with mock.patch.object(continuous, "load_cfg", return_value=cfg), mock.patch.object(
            continuous, "load_stacks", return_value=stacks
        ), mock.patch.object(continuous, "probe_db_status", return_value=db), mock.patch.object(
            continuous, "probe_connections", return_value={"connections": {}}
        ):
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                rc = continuous.cmd_status(args)
        assert rc == 1
        report = json.loads(buf.getvalue())
        assert report["healthy"] is False
        assert report["state"] == "error"
        assert "marker missing" in report["error"]
        assert report["completion_pct"] == 0
        written = json.loads((status_dir / "alpha.json").read_text(encoding="utf-8"))
        assert written["healthy"] is False and written["completion_pct"] == 0


def main() -> int:
    tests = [
        test_marker_creation_is_idempotent_and_preserves_data,
        test_marker_name_from_config,
        test_apikey_generation_persists_and_is_idempotent,
        test_build_config_xml_preserves_existing_apikey,
        test_folder_health_maps_error_to_unhealthy_and_zero_completion,
        test_cmd_status_fails_closed_on_error_folder,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
