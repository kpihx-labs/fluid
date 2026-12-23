#!/usr/bin/env python3
"""Cross-project prerequisite: nextcloud requires postgres running locally."""

from __future__ import annotations

import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops import placement  # noqa: E402


class TestPlacePrereq(unittest.TestCase):
    def _run_cmd_place(self, postgres_up: bool) -> tuple[int, MagicMock]:
        acquire = MagicMock(return_value=0)
        p2p = MagicMock(return_value=MagicMock(returncode=0, stdout="node-a"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(placement, "current_infra", return_value="node-a"))
            stack.enter_context(patch.object(placement, "require_carrier", return_value=None))
            stack.enter_context(patch.object(placement, "stack_meta", return_value={"placement": "single-writer"}))
            stack.enter_context(patch.object(placement, "_ensure_api", return_value=True))
            stack.enter_context(patch.object(placement, "running_compose_projects", return_value={}))
            stack.enter_context(patch.object(placement, "compose_is_up", return_value=postgres_up))
            stack.enter_context(patch.object(placement, "_acquire_transactional", acquire))
            stack.enter_context(patch.object(placement, "_run_p2p", p2p))
            stack.enter_context(patch.object(placement, "write_traefik_mesh_fallback", return_value=None))
            rc = placement.cmd_place("nextcloud")
        return rc, acquire

    def test_nextcloud_aborts_when_postgres_down(self) -> None:
        rc, acquire = self._run_cmd_place(False)
        self.assertEqual(rc, 1)
        acquire.assert_not_called()

    def test_nextcloud_proceeds_when_postgres_up(self) -> None:
        rc, acquire = self._run_cmd_place(True)
        self.assertEqual(rc, 0)
        acquire.assert_called_once_with("nextcloud", "node-a")


if __name__ == "__main__":
    unittest.main()
