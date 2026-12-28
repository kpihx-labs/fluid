#!/usr/bin/env python3
"""Asset validation guard against hardcoded FLUID_IDENTITY= in systemd units."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.validate.assets import (  # noqa: E402
    assert_no_hardcoded_identity,
    assert_sqlite_timeout_sec,
)


class TestValidateAssets(unittest.TestCase):
    def test_shipped_systemd_units_pass(self) -> None:
        assert_no_hardcoded_identity(ROOT / "assets" / "systemd")

    def test_identity_conf_unit_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "fluid-watch.service").write_text(
                "EnvironmentFile=-%h/.config/fluid/identity.conf\n", encoding="utf-8"
            )
            assert_no_hardcoded_identity(d)

    def test_hardcoded_identity_fails_with_clear_message(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "fluid-watch.service").write_text(
                "Environment=FLUID_IDENTITY=node-b\n", encoding="utf-8"
            )
            with self.assertRaises(AssertionError) as ctx:
                assert_no_hardcoded_identity(d)
            msg = str(ctx.exception)
            self.assertIn("fluid-watch.service", msg)
            self.assertIn("FLUID_IDENTITY=", msg)
            self.assertIn("EnvironmentFile=-%h/.config/fluid/identity.conf", msg)
            self.assertIn("current_infra()", msg)

    def test_shipped_sqlite_timeout_sec_validated(self) -> None:
        from fluid.core.paths import load_fluid_config

        cfg = load_fluid_config()
        assert assert_sqlite_timeout_sec(cfg) == 300

    def test_sqlite_timeout_sec_fails_closed(self) -> None:
        for bad in ({"snapshot": {}}, {}, {"snapshot": {"sqlite_timeout_sec": 0}},
                    {"snapshot": {"sqlite_timeout_sec": -5}},
                    {"snapshot": {"sqlite_timeout_sec": "300"}},
                    {"snapshot": {"sqlite_timeout_sec": True}}):
            with self.subTest(cfg=bad), self.assertRaises(AssertionError):
                assert_sqlite_timeout_sec(bad)
        assert assert_sqlite_timeout_sec({"snapshot": {"sqlite_timeout_sec": 600}}) == 600


if __name__ == "__main__":
    unittest.main()
