#!/usr/bin/env python3
"""Public-edge resilience: Traefik replica death → successor path stays alive."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "core"))
from paths import ensure_import_path  # noqa: E402

ensure_import_path()

from edge_resilience import (  # noqa: E402
    EDGE_STACKS,
    public_path_alive,
    scenario_traefik_holder_falls_successor_keeps_edge,
    should_ensure_local_edge,
)
from zombie_guard import should_stop_local_compose  # noqa: E402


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
    assert "kpihx-s25" in st["carriers"], "kpihx-s25 must stay in traefik carriers"
    assert int((st.get("health") or {}).get("port") or 0) == 443
    assert stacks["stacks"]["cloudflared"]["placement"] == "replicated"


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
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
