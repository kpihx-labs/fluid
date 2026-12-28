#!/usr/bin/env python3
"""Global snapshot.keep cap across declared and external stacks (fail-closed)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.api import v1  # noqa: E402
from fluid.ops.window import global_snapshot_keep, replication_of  # noqa: E402
from fluid.replication import snapshot  # noqa: E402


CFG = {"snapshot": {"interval_sec": 300, "keep": 2, "root": "/unused"}}


def _handler(headers: dict[str, str], body: bytes) -> SimpleNamespace:
    msg = Message()
    for key, value in headers.items():
        msg[key] = value
    h = SimpleNamespace(headers=msg, rfile=io.BytesIO(body), status=0, payload=None)

    def _send(code: int, data: dict) -> None:
        h.status, h.payload = code, data

    h._send = _send  # type: ignore[attr-defined]
    return h


class TestGlobalKeepCapWindow(unittest.TestCase):
    def test_stack_keep_above_global_is_capped(self) -> None:
        stack = {"replication": {"mode": "snapshot", "interval_sec": 300, "keep": 3}}
        rep = replication_of(stack, CFG)
        self.assertEqual(rep["keep"], 2)
        self.assertEqual(rep["interval_sec"], 300)

    def test_pure_unit_defaults_preserved(self) -> None:
        rep = replication_of(None, None)
        self.assertEqual((rep["keep"], rep["interval_sec"]), (2, 300))

    def test_continuous_declared_keep_is_capped(self) -> None:
        stack = {
            "replication": {
                "mode": "continuous",
                "interval_sec": 30,
                "data_path": "/data",
                "keep": 5,
            }
        }
        self.assertEqual(replication_of(stack, CFG)["keep"], 2)
        stack["replication"].pop("keep")
        self.assertIsNone(replication_of(stack, CFG)["keep"])

    def test_missing_or_invalid_global_keep_fails_closed(self) -> None:
        stack = {"replication": {"mode": "snapshot", "interval_sec": 300, "keep": 3}}
        for bad_cfg in ({}, {"snapshot": {}}, {"snapshot": {"keep": 0}},
                        {"snapshot": {"keep": -1}}, {"snapshot": {"keep": "x"}}):
            with self.subTest(cfg=bad_cfg):
                with self.assertRaises(ValueError):
                    global_snapshot_keep(bad_cfg)
                with self.assertRaises(ValueError):
                    replication_of(stack, bad_cfg)


class TestGlobalKeepCapSnapshotPush(unittest.TestCase):
    def test_push_caps_manifest_header_rotation_and_notification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "snapshots"
            stack_dir = root / "demo-stack" / "node-a"
            for name in ("20200101T000000Z", "20200102T000000Z", "20200103T000000Z"):
                (stack_dir / name).mkdir(parents=True)
            cfg = {
                "snapshot": {"interval_sec": 300, "keep": 2, "root": str(root)},
                "sync": {"successor_window_k": 1},
            }
            st = {
                "carriers": ["node-a", "node-b"],
                "replication": {"mode": "snapshot", "interval_sec": 300, "keep": 3},
            }
            sent_headers: list[dict[str, str]] = []

            def fake_upload(_host, _port, _token, headers, _path, _timeout):
                sent_headers.append(dict(headers))
                return 200, {"ok": True, "restic": {"status": "ok"}}

            env = {"FLUID_SNAPSHOT_ROOT": str(root), "FLUID_SNAPSHOT_HTTP_TIMEOUT_SEC": "2"}
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(snapshot, "load_root_env"),
                mock.patch.object(snapshot, "load_fluid_config", return_value=cfg),
                mock.patch.object(snapshot, "stack_meta", return_value=st),
                mock.patch.object(snapshot, "current_infra", return_value="node-a"),
                mock.patch.object(snapshot, "compose_is_up", return_value=True),
                mock.patch.object(snapshot, "api_token", return_value="token"),
                mock.patch.object(
                    snapshot,
                    "load_infras",
                    return_value={"infras": {
                        "node-a": {"os": "linux"},
                        "node-b": {"os": "linux", "magicdns": "node-b.local"},
                    }},
                ),
                mock.patch.object(snapshot, "_discover_volumes", return_value=[]),
                mock.patch.object(snapshot, "_upload_file", side_effect=fake_upload),
                mock.patch.object(snapshot, "_notify") as notify_mock,
            ):
                self.assertEqual(snapshot.snapshot_push("demo-stack"), 0)

            self.assertEqual(sent_headers[0]["X-Fluid-Keep"], "2")
            kept = sorted(p.name for p in stack_dir.iterdir() if p.is_dir())
            self.assertEqual(len(kept), 2)
            manifest = json.loads((stack_dir / kept[-1] / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["keep"], 2)
            self.assertIn("keep=2", notify_mock.call_args.args[1])

    def test_push_fails_closed_on_invalid_global_keep(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = {"snapshot": {"interval_sec": 300, "keep": 0, "root": td}}
            st = {"replication": {"mode": "snapshot", "interval_sec": 300, "keep": 3}}
            with (
                mock.patch.dict(os.environ, {"FLUID_SNAPSHOT_ROOT": td}, clear=False),
                mock.patch.object(snapshot, "load_root_env"),
                mock.patch.object(snapshot, "load_fluid_config", return_value=cfg),
                mock.patch.object(snapshot, "stack_meta", return_value=st),
                mock.patch.object(snapshot, "compose_is_up", return_value=True),
            ):
                with self.assertRaises(ValueError):
                    snapshot.snapshot_push("demo-stack")


class TestGlobalKeepCapReceiver(unittest.TestCase):
    def _upload(self, state: SimpleNamespace, keep_header: str = "3") -> SimpleNamespace:
        body = b"compressed-bytes"
        headers = {
            "X-Fluid-Source": "node-a",
            "X-Fluid-Stack": "demo-stack",
            "X-Fluid-Snapshot-Id": "20261228T040000Z",
            "X-Fluid-File": "manifest.json",
            "X-Fluid-Keep": keep_header,
            "Content-Length": str(len(body)),
        }
        return _handler(headers, body)

    def test_receiver_caps_rotation_and_restic_keep(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "snapshots"
            stack_dir = root / "demo-stack" / "node-a"
            for name in ("20200101T000000Z", "20200102T000000Z", "20200103T000000Z"):
                (stack_dir / name).mkdir(parents=True)
            state = SimpleNamespace(identity="node-b", cfg=CFG)
            h = self._upload(state, "3")
            with (
                mock.patch.dict(os.environ, {"FLUID_SNAPSHOTS_DIR": str(root)}, clear=False),
                mock.patch.object(v1, "_restic_backup", return_value={"status": "ok"}) as restic,
                mock.patch.object(v1.fluid_notify, "send_event", return_value={"ok": True}),
            ):
                self.assertTrue(v1.handle_snapshot_upload(h, state, v1.SNAPSHOT_UPLOAD_PATH, auth_checker=lambda _h: True))
            self.assertEqual(h.status, 200)
            self.assertEqual(restic.call_args.args[-1], 2)
            kept = sorted(p.name for p in stack_dir.iterdir() if p.is_dir())
            self.assertEqual(len(kept), 2)

    def test_receiver_fails_closed_when_global_keep_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = SimpleNamespace(identity="node-b", cfg={"snapshot": {}})
            h = self._upload(state)
            with mock.patch.dict(os.environ, {"FLUID_SNAPSHOTS_DIR": td}, clear=False):
                self.assertTrue(v1.handle_snapshot_upload(h, state, v1.SNAPSHOT_UPLOAD_PATH, auth_checker=lambda _h: True))
            self.assertEqual(h.status, 500)
            self.assertEqual(list(Path(td).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
