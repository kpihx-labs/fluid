#!/usr/bin/env python3
"""Unit tests for Fluid peer telemetry collector (scripts/api/metrics.py)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fluid.api import metrics  # noqa: E402


class TestMetrics(unittest.TestCase):
    def test_collect_metrics_shape(self) -> None:
        data = metrics.collect_metrics("test-node", force=True)
        self.assertEqual(data["identity"], "test-node")
        self.assertGreaterEqual(data["cpu"]["cores"], 1)
        self.assertGreaterEqual(data["cpu"]["usage_pct"], 0.0)
        self.assertLessEqual(data["cpu"]["usage_pct"], 100.0)
        self.assertEqual(len(data["cpu"]["load_avg"]), 3)
        self.assertGreater(data["memory"]["total_mb"], 0.0)
        self.assertGreater(data["disk"]["total_gb"], 0.0)
        self.assertGreaterEqual(data["uptime_sec"], 0)
        self.assertIn("items", data["containers"])
        self.assertIsInstance(data["alerts"], list)

    def test_compute_alerts_thresholds(self) -> None:
        ok = metrics.compute_alerts(20.0, 40.0, 50.0, [{"name": "a", "state": "running", "health": "healthy"}])
        self.assertEqual(ok, [])

        warn = metrics.compute_alerts(85.0, 82.0, 81.0, [])
        self.assertEqual(len(warn), 3)
        self.assertTrue(all(a["level"] == "warn" for a in warn))

        crit = metrics.compute_alerts(
            97.0,
            95.0,
            92.0,
            [
                {"name": "db", "state": "running", "health": "unhealthy"},
                {"name": "api", "state": "restarting", "health": "none"},
            ],
        )
        self.assertEqual(len(crit), 5)
        self.assertTrue(all(a["level"] == "crit" for a in crit))


if __name__ == "__main__":
    unittest.main()
