#!/usr/bin/env python3
"""Contract tests for HTTP snapshot push/ingest and notifier-style events."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.api import v1  # noqa: E402
from fluid.core import notify  # noqa: E402
from fluid.replication import snapshot  # noqa: E402


class FakeResponse:
    def __init__(self, status: int, payload: dict) -> None:
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self, _n: int = 0) -> bytes:
        return self._raw


class FakeConnection:
    instances: list["FakeConnection"] = []

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.host = args[0]
        self.port = args[1]
        self.headers: dict[str, str] = {}
        self.sent = b""
        self.method = ""
        self.path = ""
        self.response = (200, {"ok": True, "restic": {"status": "ok"}})
        FakeConnection.instances.append(self)

    def putrequest(self, method: str, path: str, **_kw: object) -> None:
        self.method, self.path = method, path

    def putheader(self, key: str, value: str) -> None:
        self.headers[key] = value

    def endheaders(self) -> None:
        pass

    def send(self, chunk: bytes) -> None:
        self.sent += chunk

    def getresponse(self) -> FakeResponse:
        return FakeResponse(*self.response)

    def close(self) -> None:
        pass


def _handler(headers: dict[str, str], body: bytes) -> SimpleNamespace:
    msg = Message()
    for key, value in headers.items():
        msg[key] = value
    h = SimpleNamespace(headers=msg, rfile=io.BytesIO(body), status=0, payload=None)

    def _send(code: int, data: dict) -> None:
        h.status, h.payload = code, data

    h._send = _send  # type: ignore[attr-defined]
    return h


class TestSnapshotHttp(unittest.TestCase):
    def test_no_ssh_or_rsync_remains(self) -> None:
        source = (ROOT / "src" / "fluid" / "replication" / "snapshot.py").read_text(encoding="utf-8")
        self.assertNotIn("id_ed25519_fluid", source)
        self.assertNotIn("rsync", source)
        self.assertIn("Authorization", source)
        self.assertIn("/api/v1/snapshot/upload", source)

    def test_upload_uses_bearer_and_streams_body(self) -> None:
        FakeConnection.instances = []
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "vol.tar.zst"
            path.write_bytes(b"zstd" * 100)
            with mock.patch.object(snapshot.http.client, "HTTPConnection", FakeConnection):
                code, payload = snapshot._upload_file(
                    "100.64.0.1",
                    7676,
                    "fleet-token",
                    {"X-Fluid-Stack": "postgres"},
                    path,
                    5.0,
                )
        self.assertEqual((code, payload["ok"]), (200, True))
        conn = FakeConnection.instances[0]
        self.assertEqual(conn.method, "POST")
        self.assertEqual(conn.headers["Authorization"], "Bearer fleet-token")
        self.assertEqual(conn.headers["X-Fluid-Token"], "fleet-token")
        self.assertEqual(conn.headers["Content-Length"], str(400))
        self.assertEqual(len(conn.sent), 400)

    def test_receive_endpoint_stores_rotates_and_responds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = SimpleNamespace(identity="receiver", cfg={})
            root = Path(td) / "snapshots"
            env = {
                "FLUID_SNAPSHOTS_DIR": str(root),
                "FLUID_DEPLOY_TOKEN": "fleet-token",
            }
            body = b"compressed-bytes"
            headers = {
                "X-Fluid-Source": "node-b",
                "X-Fluid-Stack": "postgres",
                "X-Fluid-Snapshot-Id": "20261222T040000Z",
                "X-Fluid-File": "vol.tar.zst",
                "X-Fluid-Keep": "2",
                "Content-Length": str(len(body)),
            }
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                v1, "_restic_exe", return_value=None
            ), mock.patch.object(notify, "send_event", return_value={"ok": True}):
                h = _handler(headers, body)
                self.assertTrue(v1.handle_snapshot_upload(h, state, v1.SNAPSHOT_UPLOAD_PATH, auth_checker=lambda _h: True))
                self.assertEqual(h.status, 200)
                self.assertTrue(h.payload["ok"])
                self.assertTrue((root / "postgres" / "node-b" / "20261222T040000Z" / "vol.tar.zst").is_file())
                self.assertEqual(h.payload["restic"]["status"], "unavailable")

    def test_receive_endpoint_rejects_unauthenticated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = SimpleNamespace(identity="receiver", cfg={})
            with mock.patch.dict(os.environ, {"FLUID_SNAPSHOTS_DIR": td}):
                h = _handler({}, b"x")
                self.assertTrue(v1.handle_snapshot_upload(h, state, v1.SNAPSHOT_UPLOAD_PATH, auth_checker=lambda _h: False))
                self.assertEqual(h.status, 401)
                self.assertEqual(list(Path(td).iterdir()), [])

    def test_snapshots_listing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "snapshots"
            d = root / "mongo" / "node-b" / "20261222T030000Z"
            d.mkdir(parents=True)
            (d / "manifest.json").write_text("{}", encoding="utf-8")
            state = SimpleNamespace(identity="receiver", cfg={})
            with mock.patch.dict(os.environ, {"FLUID_SNAPSHOTS_DIR": str(root)}), mock.patch.object(
                v1, "_restic_exe", return_value=None
            ):
                data = v1._list_snapshots(state)
            self.assertEqual(data["count"], 1)
            self.assertEqual(data["snapshots"][0]["stack"], "mongo")
            self.assertEqual(data["snapshots"][0]["files"][0]["name"], "manifest.json")


class TestNotifyStyle(unittest.TestCase):
    def test_emoji_map_and_clean_header(self) -> None:
        self.assertEqual(notify.emoji_for("OK"), "✅")
        self.assertEqual(notify.emoji_for("ERROR"), "❌")
        self.assertEqual(notify.emoji_for("WARN"), "⚠️")
        self.assertEqual(notify.emoji_for("INFO"), "ℹ️")
        html, level = notify.format_event(title="Snapshot <postgres>", body="a & b", severity="error")
        self.assertEqual(level, "ERR")
        self.assertTrue(html.startswith("❌ <b>[FLUID · ERR]</b>"))
        self.assertIn("Snapshot &lt;postgres&gt;", html)
        self.assertIn("a &amp; b", html)

    def test_success_throttled_and_error_bypasses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {
                "FLUID_NOTIFY_DIR": td,
                "FLUID_NOTIFY_SUCCESS_TTL_SEC": "600",
                "TELEGRAM_FLUID_TOKEN": "tok",
                "TELEGRAM_CHAT_ID": "42",
            }
            sent: list[str] = []

            def fake_post(_tok: str, _cid: str, html: str, **_kw: object) -> tuple[bool, str]:
                sent.append(html)
                return True, ""

            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                notify, "_post_chunk", side_effect=fake_post
            ), mock.patch.object(notify, "notify_ui", return_value=False):
                first = notify.send_event(title="Snapshot pushed: postgres", severity="ok", op="snapshot.push")
                second = notify.send_event(title="Snapshot pushed: postgres", severity="ok", op="snapshot.push")
                err = notify.send_event(title="Snapshot push failed: postgres", severity="error", op="snapshot.push")
                third = notify.send_event(title="Snapshot pushed: postgres", severity="ok", op="snapshot.push")
                feed = notify.notify_feed()
            self.assertTrue(first.get("ok"))
            self.assertTrue(second.get("throttled"))
            self.assertTrue(err.get("ok"))
            self.assertTrue(third.get("ok"))
            self.assertEqual(len(sent), 3)  # success, error, recovery success
            self.assertGreaterEqual(len(feed), 4)
            self.assertTrue(all(e.get("id") for e in feed))
            self.assertTrue(any(e["status"] == "throttled" for e in feed))

    def test_ui_only_still_records_event(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(
                os.environ,
                {"FLUID_NOTIFY_DIR": td, "TELEGRAM_FLUID_TOKEN": "", "TELEGRAM_CHAT_ID": ""},
                clear=False,
            ), mock.patch.object(notify, "notify_ui", return_value=True), mock.patch.object(
                notify, "load_root_env"
            ):
                res = notify.send_event(title="UI only", severity="warn", body="body", op="test")
                self.assertFalse(res["ok"])
                self.assertTrue(res["ui"])
                self.assertEqual(notify.notify_feed()[0]["status"], "skipped")


class TestSnapshotGuards(unittest.TestCase):
    def test_unknown_stack_skips_cleanly(self) -> None:
        with (
            mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False),
            mock.patch.object(snapshot, "stack_meta", side_effect=KeyError("unknown stack: sentinel")),
        ):
            self.assertEqual(snapshot.snapshot_push("sentinel"), 0)

    def test_no_notify_guard_blocks_real_http_on_snapshot_push_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            st = {"carriers": ["node-a", "node-b"], "placement": "single-writer"}
            cfg = {
                "sync": {"successor_window_k": 1},
                "snapshot": {"interval_sec": 300, "root": str(root / "snaps"), "keep": 2},
            }
            with (
                mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": "1"}, clear=False),
                mock.patch.object(snapshot, "stack_meta", return_value=st),
                mock.patch.object(snapshot, "current_infra", return_value="node-a"),
                mock.patch.object(snapshot, "load_fluid_config", return_value=cfg),
                mock.patch.object(snapshot, "compose_is_up", return_value=True),
                mock.patch.object(snapshot, "api_token", return_value="token"),
                mock.patch.object(
                    snapshot,
                    "load_infras",
                    return_value={"infras": {"node-b": {"os": "linux", "magicdns": "node-b"}}},
                ),
                mock.patch.object(snapshot, "_discover_volumes", return_value=[]),
                mock.patch.object(
                    snapshot, "_upload_file", return_value=(0, {"error": "connection refused"})
                ),
                mock.patch.object(snapshot, "load_root_env"),
                mock.patch.object(
                    notify.urllib.request,
                    "urlopen",
                    side_effect=AssertionError("real HTTP request forbidden"),
                ) as urlopen,
                mock.patch.object(snapshot, "_notify", wraps=snapshot._notify) as notify_spy,
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                rc = snapshot.snapshot_push("alpha")
            self.assertEqual(rc, 1)
            urlopen.assert_not_called()
            notify_spy.assert_called_once()
            title, body, severity, infra, op = notify_spy.call_args.args
            self.assertEqual(
                (title, severity, infra, op),
                ("Snapshot push failed: alpha", "error", "node-a", "snapshot.push"),
            )
            self.assertIn("HTTP upload from node-a failed for: node-b", body)
            html, level = notify.format_event(
                title=title, body=body, severity=severity, infra=infra, op=op
            )
            self.assertEqual(level, "ERR")
            self.assertIn("[FLUID · ERR]", html)
            self.assertIn("Snapshot push failed: alpha", html)

    def test_error_classification(self) -> None:
        self.assertEqual(snapshot._classify_error("Temporary failure in name resolution"), "dns")
        self.assertEqual(snapshot._classify_error("[Errno 111] Connection refused"), "refused")
        self.assertEqual(snapshot._classify_error("timed out"), "timeout")
        self.assertEqual(snapshot._classify_error("Remote end closed"), "disconnect")


if __name__ == "__main__":
    unittest.main()
