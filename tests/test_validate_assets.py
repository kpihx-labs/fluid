#!/usr/bin/env python3
"""Asset validation guard against hardcoded FLUID_IDENTITY= in systemd units."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.validate.assets import assert_no_hardcoded_identity  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
