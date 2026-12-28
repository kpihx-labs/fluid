#!/usr/bin/env python3
"""Unit tests for centralized Telegram notification module (fluid.core.notify)."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fluid.core import notify


class TestNotify(unittest.TestCase):
    def test_escape_html(self) -> None:
        self.assertEqual(
            notify.escape_html("a < b & c > d"),
            "a &lt; b &amp; c &gt; d",
        )

    def test_chunk_short_message_untouched(self) -> None:
        msg = "hello world"
        self.assertEqual(notify.chunk_message(msg), [msg])

    def test_chunk_long_message_never_truncates(self) -> None:
        lines = [f"line-{i:04d} " + ("x" * 60) for i in range(120)]
        msg = "\n".join(lines)
        chunks = notify.chunk_message(msg)
        self.assertGreater(len(chunks), 1)
        for idx, ch in enumerate(chunks, 1):
            self.assertLessEqual(len(ch), notify.MAX_TELEGRAM_CHARS)
            self.assertIn(f"({idx}/{len(chunks)})", ch)
        # Ensure first and last lines survived intact
        self.assertIn("line-0000", chunks[0])
        self.assertIn("line-0119", chunks[-1])

    def test_redact_token(self) -> None:
        secret = "123456:SECRET_BOT_TOKEN_XYZ"
        err = f"POST https://api.telegram.org/bot{secret}/sendMessage failed"
        redacted = notify._redact(err, secret)
        self.assertNotIn(secret, redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_unconfigured_skips_cleanly(self) -> None:
        with mock.patch.dict(os.environ, {"TELEGRAM_FLUID_TOKEN": "", "TELEGRAM_CHAT_ID": ""}, clear=False):
            with mock.patch.object(notify, "load_root_env"):
                with mock.patch.object(notify, "notify_ui", return_value=True):
                    res = notify.send_event(title="Test", body="body")
                self.assertFalse(res["ok"])
                self.assertTrue(res["skipped"])
                st = notify.notify_status()
                self.assertFalse(st["configured"])

    def test_send_event_formats_and_dispatches(self) -> None:
        calls: list[tuple[str, str, str]] = []

        def fake_post(tok: str, cid: str, html: str, **_kw: object) -> tuple[bool, str]:
            calls.append((tok, cid, html))
            return True, ""

        with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": ""}, clear=False):
            with mock.patch.object(notify, "_post_chunk", side_effect=fake_post):
                with mock.patch.object(notify, "notify_ui", return_value=True):
                    res = notify.send_event(
                        title="Stack <traefik> moved",
                        body="a & b",
                        severity="warn",
                        infra="node-a",
                        op="move",
                        token="tok-1",
                        chat_id="99999",
                    )
        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 1)
        self.assertIn("[FLUID · WARN]", calls[0][2])
        self.assertIn("Stack &lt;traefik&gt; moved", calls[0][2])
        self.assertIn("a &amp; b", calls[0][2])

    def test_no_notify_guard_blocks_all_dispatch(self) -> None:
        def forbidden(*_a: object, **_kw: object) -> object:
            raise AssertionError("notification side effect must not run")

        env = {
            "FLUID_NO_NOTIFY": "1",
            "TELEGRAM_FLUID_TOKEN": "123456:REAL_LOOKING_BOT_TOKEN_XYZ",
            "TELEGRAM_CHAT_ID": "-1001234567890",
        }
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
            notify, "_throttle_allows", side_effect=forbidden
        ), mock.patch.object(notify, "format_event", side_effect=forbidden), mock.patch.object(
            notify, "notify_ui", side_effect=forbidden
        ), mock.patch.object(notify, "_resolve_credentials", side_effect=forbidden), mock.patch.object(
            notify, "_post_chunk", side_effect=forbidden
        ), mock.patch("urllib.request.urlopen", side_effect=forbidden):
            expected = {"ok": False, "skipped": True, "reason": "disabled"}
            self.assertEqual(notify.send_event(title="Backup failure", severity="error"), expected)
            self.assertEqual(notify.send_html("<b>hello</b>"), expected)
            st = notify.notify_status()
            self.assertTrue(st["disabled"])
            self.assertFalse(st["configured"])
            self.assertFalse(st["token_present"])
            self.assertFalse(st["chat_id_present"])
            self.assertEqual(st["chat_id_hint"], "")

    def test_no_notify_truthy_variants(self) -> None:
        for value in ("1", " TRUE ", "yes", "YeS"):
            with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": value}, clear=False):
                self.assertTrue(notify.notify_status()["disabled"])
        for value in ("", "0", "false", "no"):
            with mock.patch.dict(os.environ, {"FLUID_NO_NOTIFY": value}, clear=False):
                self.assertFalse(notify.notify_status()["disabled"])


if __name__ == "__main__":
    unittest.main()
