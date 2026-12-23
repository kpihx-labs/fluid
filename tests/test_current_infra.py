#!/usr/bin/env python3
"""Identity resolution must match assets/infras.json and fail closed otherwise."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.core import compose  # noqa: E402
from fluid.ops import placement, setup  # noqa: E402

FAKE_INFRAS = {
    "infras": {
        "node-a": {
            "hostname": "node-a",
            "magicdns": "node-a.tailnet.ts.net",
            "tailscale_ips": ["100.64.0.1"],
        },
        "node-b": {
            "hostname": "node-b",
            "magicdns": "node-b.tailnet.ts.net",
            "tailscale_ips": ["100.64.0.2"],
        },
    }
}


class TestCurrentInfra(unittest.TestCase):
    def setUp(self) -> None:
        self._identity = os.environ.get("FLUID_IDENTITY")

    def tearDown(self) -> None:
        if self._identity is None:
            os.environ.pop("FLUID_IDENTITY", None)
        else:
            os.environ["FLUID_IDENTITY"] = self._identity

    def _no_tailscale(self):
        return mock.patch.object(compose.shutil, "which", return_value=None)

    def _tailscale_self(self, self_node: dict):
        proc = mock.Mock(returncode=0, stdout=json.dumps({"Self": self_node}))
        return (
            mock.patch.object(compose.shutil, "which", return_value="/usr/bin/tailscale"),
            mock.patch.object(compose.subprocess, "run", return_value=proc),
        )

    def test_identity_env_wins_when_declared(self) -> None:
        with (
            mock.patch.dict(os.environ, {"FLUID_IDENTITY": "node-a"}),
            mock.patch.object(compose, "load_infras", return_value=FAKE_INFRAS),
            self._no_tailscale(),
            mock.patch.object(compose.socket, "gethostname", return_value="pve-debian"),
        ):
            self.assertEqual(compose.current_infra(), "node-a")

    def test_identity_env_unknown_fails_closed(self) -> None:
        with (
            mock.patch.dict(os.environ, {"FLUID_IDENTITY": "pve-debian"}),
            mock.patch.object(compose, "load_infras", return_value=FAKE_INFRAS),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                compose.current_infra()
        self.assertIn("FLUID_IDENTITY", str(ctx.exception))
        self.assertIn("assets/infras.json", str(ctx.exception))

    def test_tailscale_dnsname_matches_infras(self) -> None:
        w, run = self._tailscale_self(
            {
                "DNSName": "node-b.tailnet.ts.net.",
                "HostName": "pve-debian",
                "TailscaleIPs": [],
            }
        )
        with (
            mock.patch.object(compose, "load_infras", return_value=FAKE_INFRAS),
            w,
            run,
        ):
            os.environ.pop("FLUID_IDENTITY", None)
            self.assertEqual(compose.current_infra(), "node-b")

    def test_tailscale_ip_matches_infras(self) -> None:
        w, run = self._tailscale_self(
            {
                "DNSName": "",
                "HostName": "pve-debian",
                "TailscaleIPs": ["100.64.0.1"],
            }
        )
        with (
            mock.patch.object(compose, "load_infras", return_value=FAKE_INFRAS),
            w,
            run,
        ):
            os.environ.pop("FLUID_IDENTITY", None)
            self.assertEqual(compose.current_infra(), "node-a")

    def test_tailscale_short_hostname_never_returned(self) -> None:
        """Exact incident: Tailscale HostName=pve-debian with no matching infra entry."""
        w, run = self._tailscale_self(
            {"DNSName": "", "HostName": "pve-debian", "TailscaleIPs": []}
        )
        with (
            mock.patch.object(compose, "load_infras", return_value=FAKE_INFRAS),
            w,
            run,
            mock.patch.object(compose.socket, "gethostname", return_value="pve-debian"),
        ):
            os.environ.pop("FLUID_IDENTITY", None)
            with self.assertRaises(RuntimeError) as ctx:
                compose.current_infra()
        self.assertIn("set FLUID_IDENTITY", str(ctx.exception))
        self.assertIn("assets/infras.json", str(ctx.exception))

    def test_local_hostname_matches_infras(self) -> None:
        with (
            mock.patch.object(compose, "load_infras", return_value=FAKE_INFRAS),
            self._no_tailscale(),
            mock.patch.object(compose.socket, "gethostname", return_value="node-b"),
        ):
            os.environ.pop("FLUID_IDENTITY", None)
            self.assertEqual(compose.current_infra(), "node-b")

    def test_watch_fails_closed_before_zombie_sweep(self) -> None:
        with (
            mock.patch.object(
                placement,
                "current_infra",
                side_effect=RuntimeError("set FLUID_IDENTITY"),
            ),
            mock.patch.object(placement, "_api_request") as api,
            mock.patch.object(placement, "compose_down") as down,
        ):
            with self.assertRaises(RuntimeError):
                placement.cmd_watch()
        api.assert_not_called()
        down.assert_not_called()

    def test_watch_unit_has_no_hardcoded_identity_and_copy_service_is_verbatim(self) -> None:
        src = setup.SYSTEMD_SRC / "fluid-watch.service"
        unit = src.read_text(encoding="utf-8")
        self.assertIn("EnvironmentFile=-%h/.config/fluid/identity.conf\n", unit)
        self.assertNotIn("FLUID_IDENTITY=", unit)
        for infra in json.loads((ROOT / "assets" / "infras.json").read_text(encoding="utf-8"))["infras"]:
            self.assertNotIn(infra, unit)
        for required in (
            "Environment=PATH=",
            "Environment=FLUID_ROOT=%h/Labs/KpihX-Labs/fluid",
            "ExecStart=%h/.local/bin/fluid watch",
        ):
            self.assertIn(required, unit)
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(setup, "UNIT_DIR", Path(td)):
                dst = setup.copy_service("fluid-watch.service")
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertIn("EnvironmentFile=-%h/.config/fluid/identity.conf", dst.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
