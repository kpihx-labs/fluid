#!/usr/bin/env python3
"""Tests for MagicDNS → Tailscale IP peer URL resolution and mesh-align policy."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "core"))
from paths import ensure_import_path  # noqa: E402

ensure_import_path()

from peer_url import (  # noqa: E402
    evaluate_mesh_alignment,
    peer_base_candidates,
    peer_host_candidates,
    peer_primary_base,
)

INFRA = {
    "infras": {
        "both": {
            "magicdns": "both.tailnet.ts.net",
            "tailscale_ips": ["100.1.1.1", "100.1.1.2"],
        },
        "magic_only": {"magicdns": "magic.tailnet.ts.net"},
        "ip_only": {"tailscale_ips": ["100.2.2.2"]},
        "empty": {"hostname": "empty"},
        "dup": {
            "magicdns": "100.3.3.3",
            "tailscale_ips": ["100.3.3.3", "100.3.3.4"],
        },
    }
}


def test_hosts_magicdns_then_ips() -> None:
    hosts = peer_host_candidates(INFRA["infras"]["both"])
    assert hosts == ["both.tailnet.ts.net", "100.1.1.1", "100.1.1.2"]


def test_hosts_magicdns_only() -> None:
    assert peer_host_candidates(INFRA["infras"]["magic_only"]) == [
        "magic.tailnet.ts.net"
    ]


def test_hosts_ip_only() -> None:
    assert peer_host_candidates(INFRA["infras"]["ip_only"]) == ["100.2.2.2"]


def test_hosts_neither() -> None:
    assert peer_host_candidates(INFRA["infras"]["empty"]) == []
    assert peer_primary_base(INFRA, "empty", 7676) is None
    assert peer_base_candidates(INFRA, "empty", 7676) == []


def test_hosts_dedupe_when_magicdns_is_ip() -> None:
    assert peer_host_candidates(INFRA["infras"]["dup"]) == ["100.3.3.3", "100.3.3.4"]


def test_primary_prefers_magicdns() -> None:
    assert (
        peer_primary_base(INFRA, "both", 7676)
        == "http://both.tailnet.ts.net:7676"
    )


def test_candidates_order() -> None:
    assert peer_base_candidates(INFRA, "both", 7676) == [
        "http://both.tailnet.ts.net:7676",
        "http://100.1.1.1:7676",
        "http://100.1.1.2:7676",
    ]


def test_place_scope_local_ok_even_if_remotes_listed_unreachable() -> None:
    """place must not fail when other carriers are offline."""
    decision = evaluate_mesh_alignment(
        expect="node-a",
        locals_found=[
            {"holder": "node-a", "peer": "node-a"},
        ],
        unreachable=["kpihx-s25", "node-b"],
        scope="local",
    )
    assert decision["aligned"] is True
    assert decision["unknown_dirty"] is False
    assert decision["warnings"] == []  # local scope: remotes irrelevant


def test_place_scope_local_unexpected_holder_fails() -> None:
    decision = evaluate_mesh_alignment(
        expect="node-a",
        locals_found=[{"holder": "node-b", "peer": "node-b"}],
        unreachable=[],
        scope="local",
    )
    assert decision["aligned"] is False
    assert decision["unexpected_holder"] is True


def test_mesh_scope_unreachable_warns_only() -> None:
    decision = evaluate_mesh_alignment(
        expect="node-a",
        locals_found=[
            {"holder": "node-a", "peer": "node-a"},
        ],
        unreachable=["kpihx-s25"],
        scope="mesh",
    )
    assert decision["aligned"] is True
    assert decision["unknown_dirty"] is False
    assert "unreachable:kpihx-s25" in decision["warnings"]


def test_mesh_scope_dual_writer_fails() -> None:
    decision = evaluate_mesh_alignment(
        expect="node-a",
        locals_found=[
            {"holder": "node-a", "peer": "node-a"},
            {"holder": "node-b", "peer": "node-b"},
        ],
        unreachable=[],
        scope="mesh",
    )
    assert decision["aligned"] is False
    assert decision["dual_writer"] is True


def test_try_get_peer_falls_back_to_ip() -> None:
    """MagicDNS URL fails; Tailscale IP succeeds."""
    sys.path.insert(0, str(ROOT / "scripts" / "ops"))
    import p2p  # noqa: E402

    cfg = {"api": {"listen_port": 7676, "http_timeout_sec": 0.5}}
    calls: list[str] = []

    def fake_try_get(url: str, timeout: float):
        calls.append(url)
        if "both.tailnet.ts.net" in url:
            return None
        if "100.1.1.1" in url and url.endswith("/status/adguard"):
            return {
                "holder": "both",
                "status": "running",
                "source": "local",
                "epoch": 1,
            }
        return None

    with mock.patch.object(p2p, "try_get", side_effect=fake_try_get):
        rem, base = p2p.try_get_peer(
            INFRA, cfg, "both", ["/status/adguard"], timeout=0.5
        )
    assert rem is not None
    assert rem["holder"] == "both"
    assert base == "http://100.1.1.1:7676"
    assert any("both.tailnet.ts.net" in u for u in calls)
    assert any("100.1.1.1" in u for u in calls)


def test_try_get_peer_magicdns_success_skips_ip() -> None:
    sys.path.insert(0, str(ROOT / "scripts" / "ops"))
    import p2p  # noqa: E402

    cfg = {"api": {"listen_port": 7676}}
    calls: list[str] = []

    def fake_try_get(url: str, timeout: float):
        calls.append(url)
        if "both.tailnet.ts.net" in url:
            return {"holder": "both", "status": "running", "source": "local"}
        raise AssertionError(f"should not probe IP after MagicDNS success: {url}")

    with mock.patch.object(p2p, "try_get", side_effect=fake_try_get):
        rem, base = p2p.try_get_peer(INFRA, cfg, "both", ["/status/x"], timeout=0.5)
    assert base == "http://both.tailnet.ts.net:7676"
    assert rem is not None
    assert len(calls) == 1


def main() -> None:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"OK  {fn.__name__}")
        except Exception as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
    if failed:
        raise SystemExit(1)
    print(f"all {len(tests)} peer_url / mesh probe tests passed")


if __name__ == "__main__":
    main()
