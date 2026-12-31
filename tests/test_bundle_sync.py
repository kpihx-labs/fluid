"""Tests for stateless replication.mode=none and external app-bundle sync."""

from __future__ import annotations

import io
import os
import stat
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fluid.ops.setup import snapshot_stacks
from fluid.ops.window import replication_of
from fluid.replication import bundle


class TestReplicationModeNone(unittest.TestCase):
    def test_replication_of_none_requires_no_interval_or_keep(self) -> None:
        st = {"placement": "single-writer", "replication": {"mode": "none"}}
        rep = replication_of(st, {"snapshot": {"interval_sec": 300, "keep": 2}})
        self.assertEqual(rep["mode"], "none")
        self.assertEqual(rep["interval_sec"], 0)
        self.assertEqual(rep["keep"], 0)

    def test_snapshot_stacks_excludes_mode_none(self) -> None:
        manifest = {
            "order": ["app-stateful", "app-stateless", "edge"],
            "stacks": {
                "app-stateful": {
                    "placement": "single-writer",
                    "replication": {"mode": "snapshot", "interval_sec": 300, "keep": 2},
                },
                "app-stateless": {
                    "placement": "single-writer",
                    "replication": {"mode": "none"},
                },
                "edge": {
                    "placement": "replicated",
                    "replication": {"mode": "native"},
                },
            },
        }
        self.assertEqual(snapshot_stacks(manifest), ["app-stateful"])


class TestAppBundlePackExtract(unittest.TestCase):
    def test_pack_and_extract_roundtrip_preserves_env_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src" / "demo"
            dst = Path(tmp) / "dst" / "demo"
            src.mkdir(parents=True)
            (src / "docker-compose.yml").write_text("services:\n  web:\n    image: nginx:alpine\n", encoding="utf-8")
            (src / ".env").write_text("SECRET_KEY=demo123\n", encoding="utf-8")
            (src / ".git").mkdir()
            (src / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

            archive, sha1 = bundle.pack_bundle_tar_gz(src)
            self.assertTrue(sha1)
            sha2 = bundle.extract_bundle_tar_gz(archive, dst)
            self.assertEqual(sha1, sha2)
            self.assertTrue((dst / "docker-compose.yml").is_file())
            self.assertTrue((dst / ".env").is_file())
            self.assertFalse((dst / ".git").exists())
            env_mode = stat.S_IMODE((dst / ".env").stat().st_mode)
            self.assertEqual(env_mode, 0o600)

    def test_extract_rejects_path_traversal(self) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="../escape.txt")
            data = b"bad"
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                bundle.extract_bundle_tar_gz(buf.getvalue(), Path(tmp) / "demo")

    def test_push_bundle_skips_unchanged_and_offline_peers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "apps"
            app = root / "web"
            app.mkdir(parents=True)
            (app / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            sha = bundle.bundle_sha256(app)

            cfg = {"sync": {"successor_window_k": 2}, "api": {"listen_port": 7676}}
            stacks_data = {
                "stacks": {
                    "web": {
                        "external": True,
                        "placement": "single-writer",
                        "carriers": ["node-a", "node-b", "node-c"],
                        "compose_dir": "$HOME/.config/fluid/apps/web",
                    }
                }
            }
            infras_data = {
                "infras": {
                    "node-a": {"tailscale_ips": ["100.64.0.1"]},
                    "node-b": {"tailscale_ips": ["100.64.0.2"]},
                    "node-c": {"tailscale_ips": ["100.64.0.3"]},
                }
            }

            def fake_offline(peer: str, *_args, **_kwargs) -> bool:
                return peer == "node-c"

            with (
                mock.patch("fluid.ops.tailscale.tailscale_status", return_value={}),
                mock.patch("fluid.ops.tailscale.is_peer_known_offline", side_effect=fake_offline),
                mock.patch.object(
                    bundle, "_fetch_peer_bundles", return_value=("http://100.64.0.2:7676", {"web": sha})
                ),
                mock.patch.object(bundle, "_upload_bundle_to_peer") as upload_mock,
            ):
                res = bundle.push_bundle(
                    "web",
                    identity="node-a",
                    cfg=cfg,
                    stacks_data=stacks_data,
                    infras_data=infras_data,
                    root=root,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["unchanged"], ["node-b"])
            self.assertEqual(res["deferred"], ["node-c"])
            upload_mock.assert_not_called()

    def test_reconcile_pulls_missing_bundle_from_online_peer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "src"
            dst_root = Path(tmp) / "dst"
            app = src_root / "web"
            app.mkdir(parents=True)
            (app / "docker-compose.yml").write_text("services:\n  web:\n    image: nginx:alpine\n", encoding="utf-8")
            archive, sha = bundle.pack_bundle_tar_gz(app)

            cfg = {"sync": {"successor_window_k": 1}, "api": {"listen_port": 7676}}
            stacks = {
                "web": {
                    "external": True,
                    "placement": "single-writer",
                    "carriers": ["node-a", "node-b"],
                    "compose_dir": "$HOME/.config/fluid/apps/web",
                    "compose_file": "docker-compose.yml",
                }
            }
            infras_data = {
                "infras": {
                    "node-a": {"tailscale_ips": ["100.64.0.1"]},
                    "node-b": {"tailscale_ips": ["100.64.0.2"]},
                }
            }

            with (
                mock.patch("fluid.ops.tailscale.tailscale_status", return_value={}),
                mock.patch("fluid.ops.tailscale.is_peer_known_offline", return_value=False),
                mock.patch.object(
                    bundle, "_fetch_peer_bundles_and_meta", return_value=("http://100.64.0.1:7676", {"web": sha}, {})
                ),
                mock.patch.object(bundle, "_download_bundle_from_peer", return_value=(archive, sha)),
            ):
                updated = bundle.reconcile_bundles_from_peers(
                    identity="node-b",
                    cfg=cfg,
                    stacks=stacks,
                    infras_data=infras_data,
                    root=dst_root,
                    force=True,
                    prepull_on_update=False,
                )

            self.assertEqual(updated, ["web"])
            self.assertEqual(bundle.bundle_sha256(dst_root / "web"), sha)


if __name__ == "__main__":
    unittest.main()
