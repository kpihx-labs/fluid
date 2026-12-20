#!/usr/bin/env python3
"""Contract tests between real Fluid /api/v1 handlers and fluid-board frontend."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.api import v1  # noqa: E402
from fluid.ops.registry import list_operations  # noqa: E402


class _FakeHandler:
    def __init__(self) -> None:
        self.status: int = 0
        self.payload: Any = None

    def _send(self, code: int, data: Any) -> None:
        self.status = code
        self.payload = data


class _FakeState:
    def __init__(self, tmp_dir: Path) -> None:
        self.identity = "kpihx-test"
        self._auto = True
        self._cont_dir = tmp_dir / "continuous"
        self._cont_dir.mkdir(parents=True, exist_ok=True)
        (self._cont_dir / "device-id.txt").write_text("TEST-DEV-ID-12345\n", encoding="utf-8")
        self.cfg = {
            "sync": {"auto_enabled": True},
            "continuous": {"resync_interval_sec": 30},
            "snapshot": {"interval_sec": 300, "keep": 2},
            "backup": {
                "enabled": True,
                "interval_sec": 86400,
                "keep": 1,
                "dir": str(tmp_dir / "unused-default"),
                "gpg": {"enabled": True},
                "rclone": {"enabled": True},
            },
        }
        self.stacks = {
            "stacks": {
                "nextcloud": {
                    "placement": "single-writer",
                    "carriers": ["kpihx-test"],
                    "replication": {"mode": "continuous", "data_path": "/tmp/nc"},
                }
            }
        }
        self.infra = {"infras": {"kpihx-test": {"tailscale_ips": ["100.64.0.1"]}}}
        self.external_stacks_path = tmp_dir / "external-stacks.jsonc"

    def auto_enabled(self) -> bool:
        return self._auto

    def leases_view(self) -> dict[str, Any]:
        return {"identity": self.identity, "held": {}, "signals": {}, "max_epoch": {}}

    def continuous_status_dir(self) -> Path:
        return self._cont_dir

    def continuous_status(self, name: str) -> dict[str, Any]:
        return {"stack": name, "mode": "continuous", "syncthing_reachable": True}


class TestApiContract(unittest.TestCase):
    def test_leases_includes_auto_enabled_and_tracks_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            st = _FakeState(Path(td))
            h = _FakeHandler()
            assert v1.handle_get(h, st, "/api/v1/leases") is True
            self.assertEqual(h.status, 200)
            self.assertIn("auto_enabled", h.payload)
            self.assertTrue(h.payload["auto_enabled"])

            st._auto = False
            h2 = _FakeHandler()
            assert v1.handle_get(h2, st, "/api/v1/leases") is True
            self.assertFalse(h2.payload["auto_enabled"])

    def test_backups_respects_fluid_backups_dir_env(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bak_dir = Path(td) / "host-backups"
            bak_dir.mkdir()
            (bak_dir / "postgres_20261221.sql.gz.gpg").write_bytes(b"x" * 2048)
            st = _FakeState(Path(td))
            old = os.environ.get("FLUID_BACKUPS_DIR")
            os.environ["FLUID_BACKUPS_DIR"] = str(bak_dir)
            try:
                h = _FakeHandler()
                assert v1.handle_get(h, st, "/api/v1/backups") is True
                self.assertEqual(h.status, 200)
                self.assertEqual(len(h.payload["files"]), 1)
                self.assertEqual(h.payload["files"][0]["name"], "postgres_20261221.sql.gz.gpg")
            finally:
                if old is None:
                    os.environ.pop("FLUID_BACKUPS_DIR", None)
                else:
                    os.environ["FLUID_BACKUPS_DIR"] = old

    def test_replication_exposes_syncthing_device_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            st = _FakeState(Path(td))
            h = _FakeHandler()
            assert v1.handle_get(h, st, "/api/v1/replication") is True
            self.assertEqual(h.status, 200)
            self.assertEqual(h.payload["syncthing_device_id"], "TEST-DEV-ID-12345")
            self.assertEqual(len(h.payload["continuous"]), 1)

    def test_every_board_runop_exists_in_registry(self) -> None:
        app_js = ROOT / "fluid-board" / "www" / "app.js"
        if not app_js.is_file():
            return
        text = app_js.read_text(encoding="utf-8")
        called = set(re.findall(r'runOp\("([a-z0-9._-]+)"', text))
        registered = {op["name"] for op in list_operations()}
        missing = called - registered
        self.assertEqual(missing, set(), f"fluid-board calls unregistered ops: {missing}")


if __name__ == "__main__":
    unittest.main()
