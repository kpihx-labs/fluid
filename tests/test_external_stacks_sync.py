#!/usr/bin/env python3
"""External-stacks real-time propagation via the existing __config__ channel."""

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

from fluid.api import app, v1  # noqa: E402
from fluid.core.paths import parse_jsonc_text  # noqa: E402


MANIFEST = {
    "version": 1,
    "stacks": {
        "alpha": {
            "kind": "container",
            "placement": "single-writer",
            "carriers": ["node-a", "node-b"],
            "compose_dir": "$HOME/.config/fluid/apps/alpha",
            "health": {"type": "docker", "container": "alpha"},
        },
        "beta": {
            "kind": "container",
            "placement": "single-writer",
            "carriers": ["node-a"],
            "compose_dir": "$HOME/.config/fluid/apps/beta",
            "health": {"type": "docker", "container": "beta"},
        },
    },
}


def make_state(tmp: Path, identity: str = "node-b") -> app.FluidState:
    cfg_path = tmp / "fluid.jsonc"
    stacks_path = tmp / "stacks.jsonc"
    infra_path = tmp / "infras.json"
    cfg_path.write_text("{}", encoding="utf-8")
    stacks_path.write_text(json.dumps({"version": 1, "order": [], "stacks": {}}), encoding="utf-8")
    infra_path.write_text(
        json.dumps(
            {
                "infras": {
                    "node-a": {"peer": True},
                    "node-b": {"peer": True},
                    "node-c": {"peer": True},
                }
            }
        ),
        encoding="utf-8",
    )
    return app.FluidState(
        {},
        {"version": 1, "order": [], "stacks": {}},
        {"infras": {"node-a": {}, "node-b": {}, "node-c": {}}},
        cfg_path=cfg_path,
        stacks_path=stacks_path,
        infra_path=infra_path,
    )


class TestExternalStacksSync(unittest.TestCase):
    def setUp(self) -> None:
        self._env = {
            k: os.environ.get(k)
            for k in ("FLUID_IDENTITY", "FLUID_STATE_DIR", "FLUID_EXTERNAL_STACKS")
        }
        self._state = app.STATE

    def tearDown(self) -> None:
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        app.STATE = self._state

    def _setup_state(self, tmp: Path, identity: str = "node-b") -> app.FluidState:
        os.environ["FLUID_IDENTITY"] = identity
        os.environ["FLUID_STATE_DIR"] = str(tmp / "state")
        os.environ["FLUID_EXTERNAL_STACKS"] = str(tmp / "external-stacks.jsonc")
        st = make_state(tmp, identity)
        app.STATE = st
        return st

    def test_propagates_content_to_all_peers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp, "node-a")
            st.external_stacks_path.write_text(json.dumps(MANIFEST), encoding="utf-8")
            sent: list[dict] = []

            def fake_http_json(url: str, *, method: str, body: dict, **kw: object) -> dict:
                sent.append({"url": url, "method": method, "body": body})
                return {}

            with (
                mock.patch.object(
                    app.FluidState, "peer_bases", return_value=["http://127.0.0.1:7676"]
                ),
                mock.patch.object(app, "http_json", side_effect=fake_http_json),
            ):
                app.notify_external_stacks(origin=st.identity)
            self.assertEqual(len(sent), 2)
            for item in sent:
                self.assertEqual(item["method"], "POST")
                self.assertEqual(item["body"]["service"], app.CONFIG_RELOAD_SERVICE)
                self.assertEqual(item["body"]["external_stacks"], json.dumps(MANIFEST))

    def test_reconcile_filters_carriers_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp)
            res1 = st.reconcile_external_stacks(json.dumps(MANIFEST))
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["added"], ["alpha"])
            data = parse_jsonc_text(st.external_stacks_path.read_text(encoding="utf-8"))
            self.assertEqual(set(data["stacks"]), {"alpha"})
            self.assertEqual(os.stat(st.external_stacks_path).st_mode & 0o777, 0o600)
            mtime = st.external_stacks_path.stat().st_mtime_ns
            res2 = st.reconcile_external_stacks(json.dumps(MANIFEST))
            self.assertFalse(res2["changed"])
            self.assertEqual(st.external_stacks_path.stat().st_mtime_ns, mtime)

    def test_reconcile_removal_releases_and_marks_grace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp)
            st.reconcile_external_stacks(json.dumps(MANIFEST))
            reduced = {"version": 1, "stacks": {"beta": MANIFEST["stacks"]["beta"]}}
            with mock.patch.object(app, "run_step_down", return_value={"ok": True}) as sd:
                res = st.reconcile_external_stacks(json.dumps(reduced))
            self.assertTrue(res["ok"])
            self.assertEqual(res["removed"], ["alpha"])
            sd.assert_called_once_with(
                "alpha",
                reason="external_stacks_carrier_removed",
                force_actuation=True,
            )
            marker = st.external_stacks_path.parent / "external-prune" / "alpha.json"
            self.assertTrue(marker.is_file())
            data = parse_jsonc_text(st.external_stacks_path.read_text(encoding="utf-8"))
            self.assertEqual(data["stacks"], {})

    def test_apply_signal_reconciles_without_rebroadcast(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp)
            signal = {
                "service": app.CONFIG_RELOAD_SERVICE,
                "status": "config_reload",
                "epoch": 999999,
                "holder": "node-a",
                "external_stacks": json.dumps(MANIFEST),
            }
            with mock.patch.object(app, "notify_successor_reload") as nr:
                out = st.apply_signal(signal)
            self.assertEqual(out["status"], "reconciled")
            self.assertTrue(out["ok"])
            nr.assert_not_called()
            data = parse_jsonc_text(st.external_stacks_path.read_text(encoding="utf-8"))
            self.assertEqual(set(data["stacks"]), {"alpha"})

    def test_v1_config_missing_external_is_tolerant(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp)

            class _H:
                status = 0
                payload: object = None

                def _send(self, code: int, data: object) -> None:
                    self.status, self.payload = code, data

            h = _H()
            self.assertTrue(v1.handle_get(h, st, "/api/v1/config/external-stacks.jsonc"))
            self.assertEqual(h.status, 200)
            self.assertEqual(h.payload["exists"], False)

    def test_dry_run_reports_removal_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp)
            st.reconcile_external_stacks(json.dumps(MANIFEST))
            mtime = st.external_stacks_path.stat().st_mtime_ns
            reduced = {"version": 1, "stacks": {"beta": MANIFEST["stacks"]["beta"]}}
            with mock.patch.dict(os.environ, {"FLUID_EXTERNAL_SYNC_DRY_RUN": "1"}):
                res = st.reconcile_external_stacks(json.dumps(reduced))
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["removed"], ["alpha"])
            self.assertEqual(st.external_stacks_path.stat().st_mtime_ns, mtime)

    def test_prune_external_stacks_removes_expired_app_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            st = self._setup_state(tmp)
            apps = tmp / "apps" / "alpha"
            apps.mkdir(parents=True)
            pdir = st.external_stacks_path.parent / "external-prune"
            pdir.mkdir(parents=True)
            (pdir / "alpha.json").write_text(
                json.dumps({"stack": "alpha", "remove_after": 1}), encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {"FLUID_APPS_ROOT": str(tmp / "apps")}):
                from fluid.ops.placement import prune_external_stacks

                self.assertEqual(prune_external_stacks(), ["alpha"])
            self.assertFalse(apps.exists())

    def test_compose_mounts_external_dir_writable(self) -> None:
        compose = (ROOT / "assets" / "compose" / "fluid" / "compose.yaml").read_text(
            encoding="utf-8"
        )
        self.assertIn("${HOME}/.config/fluid:/config-ext:rw", compose)

    def test_ci_template_has_no_carrier_defaults(self) -> None:
        text = (ROOT / "assets" / "ci-templates" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn('FLUID_RUNNER_TAG: "fluid"', text)
        self.assertIn('FLUID_CARRIERS: ""', text)
        self.assertNotIn('CI_RUNNER_TAG: "node-a"', text)
        self.assertNotIn('FLUID_CARRIERS: "node-a,node-b"', text)


if __name__ == "__main__":
    unittest.main()
