#!/usr/bin/env python3
"""Unit tests for Fluid CI contracts (ci_tool + stacks.jsonc ci{})."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI_TOOL = ROOT / "scripts" / "ops" / "ci_tool.py"
TEMPLATE = ROOT / "assets" / "ci-templates" / "docker-compose.yml"


class TestCiTool(unittest.TestCase):
    def test_template_exists_and_uses_variable_tag(self) -> None:
        self.assertTrue(TEMPLATE.is_file())
        body = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("CI_RUNNER_TAG", body)
        self.assertIn("$CI_RUNNER_TAG", body)
        self.assertRegex(body, r"(?m)^fluid:\s*$")
        self.assertIn("stages:", body)
        for stage in ("build", "test", "deploy", "place"):
            self.assertIn(f"- {stage}", body)

    def test_validate_stock_api(self) -> None:
        r = subprocess.run(
            [sys.executable, str(CI_TOOL), "validate", "stock-api"],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_validate_sapient(self) -> None:
        r = subprocess.run(
            [sys.executable, str(CI_TOOL), "validate", "sapient"],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_validate_all_ci_stacks(self) -> None:
        r = subprocess.run(
            [sys.executable, str(CI_TOOL), "validate"],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_render_contains_include(self) -> None:
        r = subprocess.run(
            [sys.executable, str(CI_TOOL), "render", "stock-api"],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("include:", r.stdout)
        self.assertIn("CI_RUNNER_TAG", r.stdout)
        self.assertIn("node-a", r.stdout)
        self.assertIn("stock-api", r.stdout)


class TestRunnerRegisterDry(unittest.TestCase):
    def test_dry_run_exits_zero_or_skip(self) -> None:
        script = ROOT / "scripts" / "ops" / "runner-register.py"
        r = subprocess.run(
            [
                sys.executable,
                str(script),
                "register",
                "--dry-run",
                "--identity",
                "node-b",
            ],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            env={**dict(**__import__("os").environ), "FLUID_GITLAB_RUNNER_TOKEN": ""},
        )
        # Soft-skip without token is OK (rc 0); dry-run with skip also 0
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue("skipped" in r.stdout or "dry_run" in r.stdout or "plan" in r.stdout)


if __name__ == "__main__":
    unittest.main()
