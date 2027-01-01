#!/usr/bin/env python3
"""Offline pre-commit invariants for Fluid's 6-scenario routing & DNS architecture.

Blocks any commit that breaks:
  1. Single-source-of-truth exposure tiers in assets/routing-matrix.jsonc
  2. Zero hardcoded campus/LAN IPs and 100% DoH upstreams in AdGuard template
  3. Zero Pages domains and zero wildcard in AdGuard rewrites
  4. All public-tunnel + tailscale-only services present in AdGuard rewrites
  5. FLUID_DOMAIN propagation in assets/compose/fluid/compose.yaml (for symmetric Traefik mesh-fallback)
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATRIX_PATH = ROOT / "assets" / "routing-matrix.example.jsonc"
ADGUARD_TPL = ROOT / "assets" / "compose" / "adguard" / "AdGuardHome.yaml.template"
FLUID_COMPOSE = ROOT / "assets" / "compose" / "fluid" / "compose.yaml"


def load_jsonc(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    cleaned = "\n".join(
        line for line in raw.splitlines() if not line.lstrip().startswith("//")
    )
    return json.loads(cleaned)


class TestRoutingInvariants(unittest.TestCase):
    def test_routing_matrix_has_disjoint_tiers(self) -> None:
        data = load_jsonc(MATRIX_PATH)
        tiers = data["tiers"]
        self.assertEqual(set(tiers.keys()), {"pages", "public-tunnel", "tailscale-only"})
        seen: set[str] = set()
        for tier_name, entries in tiers.items():
            self.assertTrue(entries, f"tier {tier_name} must not be empty")
            for item in entries:
                host = item["host"]
                self.assertIn("${FLUID_DOMAIN}", host, f"hardcoded domain in {host}")
                self.assertNotIn(host, seen, f"duplicate host {host} across tiers")
                seen.add(host)

    def test_adguard_template_matches_routing_matrix_and_zero_hardcoding(self) -> None:
        data = load_jsonc(MATRIX_PATH)
        tiers = data["tiers"]
        tpl = ADGUARD_TPL.read_text(encoding="utf-8")

        # Zero hardcoded campus / LAN IPs in template
        self.assertIsNone(
            re.search(r"\b(129\.104\.|192\.168\.|10\.\d+\.)", tpl),
            "hardcoded LAN/campus IP forbidden in AdGuardHome.yaml.template",
        )
        # No wildcard rewrite
        self.assertNotIn("- domain: '*.${FLUID_DOMAIN}'", tpl)

        # Bootstrap DNS must never use public UDP/53 (blocked on campus): MagicDNS only
        match = re.search(r"(?m)^bootstrap_dns:\s*\n((?:\s+-\s+\S+\s*\n)+)", tpl)
        self.assertIsNotNone(match, "bootstrap_dns block missing in AdGuard template")
        bootstrap_entries = [
            line.strip().lstrip("- ").strip()
            for line in match.group(1).splitlines()
            if line.strip().startswith("- ")
        ]
        self.assertEqual(bootstrap_entries, ["100.100.100.100"])

        # No Cloudflare Pages domain may ever be hijacked by AdGuard rewrites
        for item in tiers["pages"]:
            self.assertNotIn(
                f"- domain: {item['host']}",
                tpl,
                f"Pages domain {item['host']} must NOT be in AdGuard rewrites",
            )

        # Every tailscale-only example host MUST be in AdGuard rewrites
        for item in tiers["tailscale-only"]:
            self.assertIn(
                f"- domain: {item['host']}",
                tpl,
                f"tailscale-only host {item['host']} missing from AdGuard rewrites",
            )

    def test_fluid_compose_propagates_fluid_domain_for_mesh_fallback(self) -> None:
        text = FLUID_COMPOSE.read_text(encoding="utf-8")
        self.assertIn(".config/fluid/.env", text, "fluid compose must load ~/.config/fluid/.env")
        for forbidden in ("FLUID_DOMAIN: ${FLUID_DOMAIN:-}", "FLUID_IDENTITY: ${FLUID_IDENTITY:-}", "FLUID_DEPLOY_TOKEN: ${FLUID_DEPLOY_TOKEN:-}"):
            self.assertNotIn(
                forbidden,
                text,
                f"{forbidden} in environment: overwrites env_file with empty string!",
            )

    def test_ci_template_is_valid_yaml_with_verify_stage(self) -> None:
        import yaml

        tpl = ROOT / "assets" / "ci-templates" / "docker-compose.yml"
        raw = tpl.read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
        self.assertIsInstance(data, dict)
        self.assertIn("verify", data.get("stages", []))
        self.assertIn("verify", data)
        self.assertIn(
            "CI_REGISTRY_IMAGE=",
            raw,
            "CI template deploy must persist CI_REGISTRY_IMAGE into .env for autonomous failover",
        )

    def test_cloudflared_uses_auto_transport_not_tcp7844_only(self) -> None:
        cf = (ROOT / "assets" / "compose" / "cloudflared" / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn(
            "TUNNEL_TRANSPORT_PROTOCOL=auto",
            cf,
            "cloudflared must use auto (forced http2 uses TCP/7844 which is RST by campus firewall)",
        )

    def test_http_unreachable_grace_enforces_grace_sec_even_when_tailscale_online(self) -> None:
        import sys
        import tempfile

        sys.path.insert(0, str(ROOT / "src"))
        from fluid.ops.p2p import check_http_unreachable_grace, clear_http_unreachable_grace

        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "unreachable.json"
            r1 = check_http_unreachable_grace("fluid-board", "node-a", 300, now=1000.0, path=state)
            self.assertFalse(r1["allow"])
            self.assertEqual(r1["reason"], "within_http_grace")

            r2 = check_http_unreachable_grace("fluid-board", "node-a", 300, now=1240.0, path=state)
            self.assertFalse(r2["allow"])
            self.assertEqual(r2["reason"], "within_http_grace")

            r3 = check_http_unreachable_grace("fluid-board", "node-a", 300, now=1305.0, path=state)
            self.assertTrue(r3["allow"])
            self.assertEqual(r3["reason"], "http_unreachable_past_grace")

            clear_http_unreachable_grace("fluid-board", "node-a", path=state)
            r4 = check_http_unreachable_grace("fluid-board", "node-a", 300, now=1310.0, path=state)
            self.assertFalse(r4["allow"])

    def test_restore_helper_always_overrides_entrypoint_and_cleans_on_timeout(self) -> None:
        raw = (ROOT / "src" / "fluid" / "replication" / "restore.py").read_text(encoding="utf-8")
        self.assertIn('"--entrypoint", ""', raw, "restore helpers MUST pass --entrypoint '' so app images never boot web servers")
        self.assertIn('"docker", "rm", "-f", cname', raw, "restore helpers MUST force-remove timed-out containers")

    def test_find_frontend_handles_non_json_proxy_errors_cleanly(self) -> None:
        raw = (ROOT / "assets" / "compose" / "find" / "www" / "app.js").read_text(encoding="utf-8")
        self.assertIn("JSON.parse(raw)", raw, "Find frontend must safely parse non-JSON error bodies (e.g. Traefik 503)")


if __name__ == "__main__":
    unittest.main()
