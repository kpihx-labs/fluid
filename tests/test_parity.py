#!/usr/bin/env python3
"""Blocking CI parity test: CLI groups <-> fluid.ops.registry <-> /api/v1 OpenAPI."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fluid import cli
from fluid.api import v1 as api_v1
from fluid.ops import registry


class TestUnifiedParity(unittest.TestCase):
    def test_every_cli_group_has_registered_operation(self) -> None:
        reg_groups = {spec.group for spec in registry.OPERATIONS.values()}
        for group in registry.CLI_GROUPS:
            self.assertIn(
                group,
                reg_groups,
                f"CLI group {group!r} has no operation in fluid.ops.registry",
            )
            self.assertIn(
                group,
                cli.HELP_TEXT,
                f"CLI group {group!r} missing from cli.HELP_TEXT",
            )

    def test_every_operation_has_handler_and_openapi_route(self) -> None:
        spec = api_v1.build_openapi_spec()
        paths = spec["paths"]
        self.assertGreater(len(registry.OPERATIONS), 15)
        for name, op in registry.OPERATIONS.items():
            self.assertIsNotNone(op.handler, f"Operation {name!r} missing handler")
            self.assertIn(op.danger, ("safe", "confirm", "destructive"))
            self.assertIn(op.kind, ("sync", "job"))
            route = f"/api/v1/ops/{name}"
            self.assertIn(route, paths, f"Operation {name!r} missing from OpenAPI paths")

    def test_move_dry_run_operation(self) -> None:
        res = registry.run_operation(
            "move",
            {"stack": "sample-stack", "from_peer": "node-a", "dry_run": True},
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertGreaterEqual(len(res["plan"]), 3)


if __name__ == "__main__":
    unittest.main()
