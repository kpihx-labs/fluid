#!/usr/bin/env python3
"""Public-edge resilience: Traefik replica death → successor path stays alive."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.api import app as api_app  # noqa: E402
from fluid.core import compose as compose_mod  # noqa: E402
from fluid.core import paths as paths_mod  # noqa: E402
from fluid.ops import edge_resilience  # noqa: E402
from fluid.ops import p2p  # noqa: E402
from fluid.ops.edge_resilience import (  # noqa: E402
    EDGE_STACKS,
    MESH_HOP_HEADER,
    _acme_has_certs,
    public_path_alive,
    render_traefik_mesh_fallback,
    scenario_traefik_holder_falls_successor_keeps_edge,
    should_ensure_local_edge,
    sync_traefik_acme_from_peer,
    traefik_mesh_peers,
    write_traefik_mesh_fallback,
)
from fluid.ops.zombie_guard import should_stop_local_compose  # noqa: E402


def test_edge_stacks_declared() -> None:
    assert "traefik" in EDGE_STACKS and "cloudflared" in EDGE_STACKS


def test_zombie_never_stops_replicated_traefik() -> None:
    assert not should_stop_local_compose(
        placement="replicated",
        identity="node-b",
        lease=None,
        compose_up=True,
    )


def test_ensure_when_local_traefik_down() -> None:
    assert should_ensure_local_edge(
        stack="traefik",
        placement="replicated",
        is_carrier=True,
        compose_up=False,
    )


def test_no_ensure_when_already_up() -> None:
    assert not should_ensure_local_edge(
        stack="traefik",
        placement="replicated",
        is_carrier=True,
        compose_up=True,
    )


def test_no_ensure_non_carrier() -> None:
    assert not should_ensure_local_edge(
        stack="traefik",
        placement="replicated",
        is_carrier=False,
        compose_up=False,
    )


def test_no_ensure_single_writer() -> None:
    assert not should_ensure_local_edge(
        stack="traefik",
        placement="single-writer",
        is_carrier=True,
        compose_up=False,
    )


def test_public_path_needs_one_traefik() -> None:
    assert public_path_alive(
        replica_traefik_up={"node-a": False, "node-b": True}
    )
    assert not public_path_alive(
        replica_traefik_up={"node-a": False, "node-b": False}
    )


def test_scenario_traefik_falls_successor_keeps_edge() -> None:
    r = scenario_traefik_holder_falls_successor_keeps_edge()
    assert r["ok"] is True, r
    assert r["zombie_stops_ubuntu"] is False
    assert r["ensure_pve"] is True
    assert r["ensure_ubuntu"] is False
    assert r["public_path_alive"] is True
    print(json.dumps({"ok": True, "scenario": "traefik_falls_successor_keeps_edge", **r}, indent=2))


def test_stacks_jsonc_traefik_replicated() -> None:
    import json
    import re

    text = re.sub(
        r"(?m)^[ \t]*//.*\n",
        "",
        (ROOT / "assets" / "stacks.jsonc").read_text(encoding="utf-8"),
    )
    stacks = json.loads(text)
    st = stacks["stacks"]["traefik"]
    assert st["placement"] == "replicated", st["placement"]
    assert "node-c" in st["carriers"], "node-c must stay in traefik carriers"
    assert int((st.get("health") or {}).get("port") or 0) == 443
    assert stacks["stacks"]["cloudflared"]["placement"] == "replicated"


def test_traefik_mesh_peers_excludes_self_and_android() -> None:
    infras = {
        "node-a": {"os": "linux", "tailscale_ips": ["100.64.0.1"]},
        "node-b": {"os": "linux", "tailscale_ips": ["100.64.0.2"]},
        "node-c": {"os": "android", "tailscale_ips": ["100.64.0.3"]},
    }
    stacks = {"traefik": {"carriers": ["node-a", "node-b", "node-c"]}}
    peers = traefik_mesh_peers(identity="node-b", infras=infras, stacks=stacks)
    assert peers == [{"name": "node-a", "ip": "100.64.0.1"}], peers


def test_render_mesh_fallback_anti_loop_and_sftp_routing() -> None:
    remote_yml = render_traefik_mesh_fallback(
        identity="node-b",
        peer_ips=["100.64.0.1"],
        nextcloud_local=False,
    )
    assert f"!Header(`{MESH_HOP_HEADER}`, `1`)" in remote_yml
    assert f'{MESH_HOP_HEADER}: "1"' in remote_yml
    assert "priority: 5" in remote_yml
    assert 'url: "https://100.64.0.1:443"' in remote_yml
    assert 'address: "100.64.0.1:2223"' in remote_yml
    assert "nextcloud-sftp:22" not in remote_yml

    local_yml = render_traefik_mesh_fallback(
        identity="node-a",
        peer_ips=["100.64.0.2"],
        nextcloud_local=True,
    )
    assert 'url: "https://100.64.0.2:443"' in local_yml
    assert 'address: "nextcloud-sftp:22"' in local_yml
    assert "100.64.0.2:2223" not in local_yml
    try:
        import yaml  # type: ignore[import-untyped]

        parsed_remote = yaml.safe_load(remote_yml)
        parsed_local = yaml.safe_load(local_yml)
        assert parsed_remote["http"]["routers"]["mesh-fallback"]["priority"] == 5
        assert parsed_local["tcp"]["services"]["nextcloud-sftp"]["loadBalancer"]["servers"][0]["address"] == "nextcloud-sftp:22"
    except ImportError:
        pass


def test_write_mesh_fallback_idempotent() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p1 = write_traefik_mesh_fallback(root=root, identity="node-b", nextcloud_local=False)
        assert p1.exists()
        mtime1 = p1.stat().st_mtime_ns
        p2 = write_traefik_mesh_fallback(root=root, identity="node-b", nextcloud_local=False)
        assert p2 == p1
        assert p2.stat().st_mtime_ns == mtime1


def test_acme_has_certs_detection() -> None:
    assert not _acme_has_certs(b"")
    assert not _acme_has_certs(b'{"myresolver": {"Certificates": null}}')
    assert _acme_has_certs(b'{"myresolver": {"Certificates": [{"domain": {"main": "kpihx-labs.com"}}]}}')


def test_acme_sync_uses_http_only_no_ssh() -> None:
    src = (ROOT / "src" / "fluid" / "ops" / "edge_resilience.py").read_text(encoding="utf-8")
    assert '"ssh"' not in src, "edge_resilience.py must never call ssh"
    assert "try_get_peer" in src

    acme_payload = json.dumps(
        {"myresolver": {"Certificates": [{"domain": {"main": "kpihx-labs.com"}}]}}
    ).encode("utf-8")
    infra = {
        "infras": {
            "node-a": {
                "os": "linux",
                "magicdns": "node-a.tailnet.ts.net",
                "tailscale_ips": ["100.64.0.1"],
            },
            "node-b": {
                "os": "linux",
                "magicdns": "node-b.tailnet.ts.net",
                "tailscale_ips": ["100.64.0.2"],
            },
        }
    }
    stacks = {"stacks": {"traefik": {"carriers": ["node-a", "node-b"]}}}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        with (
            mock.patch.object(compose_mod, "current_infra", return_value="node-b"),
            mock.patch.object(paths_mod, "load_infras", return_value=infra),
            mock.patch.object(paths_mod, "load_all_stacks", return_value=stacks),
            mock.patch.object(
                paths_mod, "load_fluid_config", return_value={"api": {"listen_port": 7676}}
            ),
            mock.patch.object(
                p2p,
                "try_get_peer",
                return_value=(
                    {
                        "identity": "node-a",
                        "has_certs": True,
                        "acme_b64": base64.b64encode(acme_payload).decode("ascii"),
                    },
                    "http://node-a.tailnet.ts.net:7676",
                ),
            ) as probe,
            mock.patch.object(edge_resilience.subprocess, "run") as sub_run,
        ):
            assert sync_traefik_acme_from_peer(root=root, identity="node-b") is True
        probe.assert_called_once()
        assert probe.call_args.args[0] == infra
        assert probe.call_args.args[1]["api"]["listen_port"] == 7676
        assert probe.call_args.args[2] == "node-a"
        assert probe.call_args.args[3] == ["/acme"]
        sub_run.assert_not_called()
        acme_path = root / edge_resilience.ACME_JSON_REL
        assert acme_path.read_bytes() == acme_payload
        assert (acme_path.stat().st_mode & 0o777) == 0o600


def test_acme_sync_fail_closed_when_peer_unreachable() -> None:
    infra = {
        "infras": {
            "node-a": {"os": "linux", "tailscale_ips": ["100.64.0.1"]},
            "node-b": {"os": "linux", "tailscale_ips": ["100.64.0.2"]},
        }
    }
    stacks = {"stacks": {"traefik": {"carriers": ["node-a", "node-b"]}}}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        with (
            mock.patch.object(paths_mod, "load_infras", return_value=infra),
            mock.patch.object(paths_mod, "load_all_stacks", return_value=stacks),
            mock.patch.object(
                paths_mod, "load_fluid_config", return_value={"api": {"listen_port": 7676}}
            ),
            mock.patch.object(p2p, "try_get_peer", return_value=(None, None)),
            mock.patch.object(edge_resilience.subprocess, "run") as sub_run,
        ):
            assert sync_traefik_acme_from_peer(root=root, identity="node-b") is False
        sub_run.assert_not_called()
        assert not (root / edge_resilience.ACME_JSON_REL).exists()


def test_acme_http_endpoint_reports_state_without_ssh() -> None:
    acme_payload = json.dumps(
        {"myresolver": {"Certificates": [{"domain": {"main": "kpihx-labs.com"}}]}}
    ).encode("utf-8")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p = root / api_app.ACME_JSON_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(acme_payload)

        class _Handler:
            def __init__(self, token: str = "") -> None:
                self.path = "/acme"
                self.headers = {"X-Fluid-Token": token} if token else {}
                self.status = 0
                self.payload = None

            def _send(self, code: int, data) -> None:
                self.status = code
                self.payload = data

        with (
            mock.patch.object(api_app, "ROOT", root),
            mock.patch.object(api_app, "STATE", mock.Mock(identity="node-b")),
            mock.patch.dict("os.environ", {"FLUID_DEPLOY_TOKEN": "test-token"}),
        ):
            h = _Handler()
            api_app.Handler.do_GET(h)
            assert h.status == 401
            h2 = _Handler("test-token")
            api_app.Handler.do_GET(h2)
            assert h2.status == 200
            assert h2.payload["identity"] == "node-b"
            assert h2.payload["has_certs"] is True
            assert base64.b64decode(h2.payload["acme_b64"]) == acme_payload


def main() -> int:
    tests = [
        test_edge_stacks_declared,
        test_zombie_never_stops_replicated_traefik,
        test_ensure_when_local_traefik_down,
        test_no_ensure_when_already_up,
        test_no_ensure_non_carrier,
        test_no_ensure_single_writer,
        test_public_path_needs_one_traefik,
        test_scenario_traefik_falls_successor_keeps_edge,
        test_stacks_jsonc_traefik_replicated,
        test_traefik_mesh_peers_excludes_self_and_android,
        test_render_mesh_fallback_anti_loop_and_sftp_routing,
        test_write_mesh_fallback_idempotent,
        test_acme_has_certs_detection,
        test_acme_sync_uses_http_only_no_ssh,
        test_acme_sync_fail_closed_when_peer_unreachable,
        test_acme_http_endpoint_reports_state_without_ssh,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
