#!/usr/bin/env python3
"""Regression tests for the AdGuard split-DNS template and sync script (2026-12-31)."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "assets" / "compose" / "adguard" / "sync-adguard-config.py"
TEMPLATE = ROOT / "assets" / "compose" / "adguard" / "AdGuardHome.yaml.template"

spec = importlib.util.spec_from_file_location("sync_adguard_config", SCRIPT)
assert spec is not None and spec.loader is not None
sync = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sync
spec.loader.exec_module(sync)

LIVE_SAMPLE = """\
http:
  address: 0.0.0.0:80
users:
  - name: user
    password: $2y$05$not-a-real-hash-kept-verbatim
dns:
  bootstrap_dns:
    - 100.100.100.100
  upstream_dns:
    - 100.100.100.100
  rewrites:
    - domain: '*.example.com'
      answer: 100.64.0.2
      enabled: true
  rewrites_enabled: true
filters:
  - enabled: true
    url: https://adguardteam.github.io/HostlistsRegistry/assets/filter_1.txt
"""


class TestAdguardSplitDns(unittest.TestCase):
    def test_template_declares_explicit_rewrites_and_loop_fix(self) -> None:
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertNotIn("- domain: '*.example.com'", text)
        self.assertEqual(len(sync.FLUID_SERVICES), 16)
        for svc in sync.FLUID_SERVICES:
            self.assertIn(f"- domain: {svc}.${{FLUID_DOMAIN}}", text)
        self.assertIn("- domain: '*.homelab'", text)
        self.assertIn(sync.MAGICDNS_ROUTED, text)
        for doh in sync.DOH_UPSTREAMS:
            self.assertIn(doh, text)
        self.assertNotIn("    - 100.100.100.100\n", text)

    def test_render_template_uses_deploy_time_values(self) -> None:
        blocks = sync.render_template(target="100.64.0.1", fallback_dns="129.104.201.51")
        self.assertIn("answer: 100.64.0.1", blocks["rewrites"])
        self.assertIn("- 129.104.201.51", blocks["fallback_dns"])
        self.assertNotIn("- 129.104.201.51", blocks["upstream_dns"])
        self.assertNotIn("${", "\n".join(blocks.values()))
        self.assertIn("- 100.100.100.100", blocks["bootstrap_dns"])

    def test_bootstrap_dns_is_magicdns_only_without_public_udp53(self) -> None:
        """Campus firewall drops UDP/53 to public IPs; bootstrap must be MagicDNS only."""
        blocks = sync.render_template(target="100.64.0.1", fallback_dns="129.104.201.51")
        bootstrap = blocks["bootstrap_dns"]
        entries = [
            line.strip().lstrip("- ").strip()
            for line in bootstrap.splitlines()
            if line.startswith("    - ")
        ]
        self.assertEqual(entries, ["100.100.100.100"])
        for line in entries:
            self.assertNotRegex(line, r"\b(?!(?:100\.100\.100\.100)\b)\d+(?:\.\d+){3}(?::53)?\b")
        self.assertNotIn("1.1.1.1", bootstrap)
        self.assertNotIn("9.9.9.9", bootstrap)

        converged, _ = sync.converge(
            LIVE_SAMPLE, target="100.64.0.1", fallback_dns="129.104.201.51"
        )
        live_bootstrap = sync.extract_block(converged, "bootstrap_dns")
        live_entries = [
            line.strip().lstrip("- ").strip()
            for line in live_bootstrap.splitlines()
            if line.startswith("    - ")
        ]
        self.assertEqual(live_entries, ["100.100.100.100"])

    def test_converge_removes_wildcard_and_preserves_users_filters(self) -> None:
        new, changed = sync.converge(
            LIVE_SAMPLE, target="100.64.0.1", fallback_dns="129.104.201.51"
        )
        self.assertTrue(changed)
        self.assertIn("password: $2y$05$not-a-real-hash-kept-verbatim", new)
        self.assertIn("url: https://adguardteam.github.io/HostlistsRegistry/assets/filter_1.txt", new)
        rewrites = sync.extract_block(new, "rewrites")
        self.assertNotIn("*.example.com", rewrites)
        for svc in sync.FLUID_SERVICES:
            self.assertIn(f"- domain: {svc}.example.com", rewrites)
            self.assertIn("answer: 100.64.0.1", rewrites)
        self.assertIn("- domain: '*.homelab'", rewrites)
        upstream = sync.extract_block(new, "upstream_dns")
        self.assertIn(sync.MAGICDNS_ROUTED, upstream)
        for doh in sync.DOH_UPSTREAMS:
            self.assertIn(doh, upstream)
        self.assertNotIn("- 129.104.201.51", upstream)
        self.assertIn("- 129.104.201.51", sync.extract_block(new, "fallback_dns"))
        self.assertNotIn("\n    - 100.100.100.100\n", upstream)
        self.assertIn("  ratelimit: 0\n", new)
        self.assertIn("  upstream_mode: parallel\n", new)
        self.assertIn("  cache_optimistic: true\n", new)
        self.assertIn("  cache_size: 8388608\n", new)

    def test_converge_is_idempotent(self) -> None:
        first, _ = sync.converge(
            LIVE_SAMPLE, target="100.64.0.1", fallback_dns="129.104.201.51"
        )
        second, changed = sync.converge(
            first, target="100.64.0.1", fallback_dns="129.104.201.51"
        )
        self.assertFalse(changed)
        self.assertEqual(first, second)

    def test_purges_stale_campus_fallback_without_cli_override(self) -> None:
        with_fallback = LIVE_SAMPLE.replace(
            "    - 100.100.100.100\n  rewrites:",
            "    - 100.100.100.100\n    - 129.104.201.51\n  rewrites:",
        )
        new, _ = sync.converge(with_fallback, target="100.64.0.1")
        self.assertNotIn("129.104.201.51", new)
        self.assertIn("  fallback_dns: []\n", new)

    def test_cli_check_and_write_on_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "AdGuardHome.yaml"
            path.write_text(LIVE_SAMPLE, encoding="utf-8")
            proc = sync.subprocess.run(
                [sys.executable, str(SCRIPT), "--file", str(path),
                 "--target", "100.64.0.1", "--fallback-dns", "129.104.201.51", "--check"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("DRIFT", proc.stdout)

            proc = sync.subprocess.run(
                [sys.executable, str(SCRIPT), "--file", str(path),
                 "--target", "100.64.0.1", "--fallback-dns", "129.104.201.51"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(path.with_name("AdGuardHome.yaml.bak-sync").is_file())

            proc = sync.subprocess.run(
                [sys.executable, str(SCRIPT), "--file", str(path),
                 "--target", "100.64.0.1", "--fallback-dns", "129.104.201.51", "--check"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("OK AdGuard config converged", proc.stdout)

    def test_invalid_target_rejected(self) -> None:
        with self.assertRaises(ValueError):
            sync.render_template(target="100.64.0.1\n    - evil")


if __name__ == "__main__":
    unittest.main()
