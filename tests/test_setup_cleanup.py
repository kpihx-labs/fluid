#!/usr/bin/env python3
"""Tests for setup.py stale fluid-snapshot@ unit cleanup (no live systemd)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops.setup import (  # noqa: E402
    build_plan,
    load_jsonc,
    snapshot_instances,
    snapshot_stacks,
    stale_snapshot_instances,
    timer_body,
    timer_has_next,
)


def test_snapshot_instances_ignores_templates() -> None:
    timers = snapshot_instances(
        "fluid-snapshot@.timer       indirect enabled\n"
        "fluid-snapshot@postgres.timer enabled  enabled\n"
        "fluid-snapshot@n8n.timer      enabled  enabled\n",
        suffix="timer",
    )
    assert timers == {"postgres", "n8n"}, timers
    services = snapshot_instances(
        "fluid-snapshot@.service        static   -\n"
        "fluid-snapshot@postgres.service loaded   active\n"
        "fluid-snapshot@stock-api.service loaded  failed\n",
        suffix="service",
    )
    assert services == {"postgres", "stock-api"}, services


def test_stale_units_from_listings_and_on_disk() -> None:
    unit_dir = Path(tempfile.mkdtemp(prefix="fluid-setup-test-"))
    try:
        # Templates must never be considered stale instances.
        (unit_dir / "fluid-snapshot@.timer").write_text("[Timer]\n")
        (unit_dir / "fluid-snapshot@.service").write_text("[Service]\n")
        (unit_dir / "fluid-snapshot@n8n.timer").write_text("[Timer]\n")
        (unit_dir / "fluid-snapshot@stock-api.service").write_text("[Service]\n")

        stale_timers, stale_services = stale_snapshot_instances(
            {"postgres", "vaultwarden"},
            timer_outputs=(
                "fluid-snapshot@postgres.timer enabled enabled\n"
                "fluid-snapshot@n8n.timer enabled enabled\n"
                "fluid-snapshot@old.timer disabled disabled\n",
            ),
            service_outputs=(
                "fluid-snapshot@postgres.service loaded active\n"
                "fluid-snapshot@stock-api.service loaded failed\n",
            ),
            unit_dir=unit_dir,
        )
        assert stale_timers == ["n8n", "old"], stale_timers
        assert stale_services == ["stock-api"], stale_services
    finally:
        shutil.rmtree(unit_dir, ignore_errors=True)


def test_no_stale_when_all_wanted() -> None:
    unit_dir = Path(tempfile.mkdtemp(prefix="fluid-setup-test-"))
    try:
        (unit_dir / "fluid-snapshot@postgres.timer").write_text("[Timer]\n")
        (unit_dir / "fluid-snapshot@postgres.service").write_text("[Service]\n")
        stale_timers, stale_services = stale_snapshot_instances(
            {"postgres"},
            timer_outputs=("fluid-snapshot@postgres.timer enabled enabled\n",),
            service_outputs=("fluid-snapshot@postgres.service loaded active\n",),
            unit_dir=unit_dir,
        )
        assert stale_timers == [] and stale_services == []
    finally:
        shutil.rmtree(unit_dir, ignore_errors=True)


def test_snapshot_stacks_includes_external_manifest() -> None:
    stacks = {
        "order": ["traefik", "postgres", "portainer"],
        "stacks": {
            "traefik": {"placement": "replicated", "replication": {"mode": "native"}},
            "postgres": {"placement": "single-writer", "replication": {"mode": "snapshot"}},
            "portainer": {"placement": "single-writer"},
            "sapient": {"placement": "single-writer", "replication": {"mode": "snapshot"}},
            "fluid-board": {"placement": "replicated"},
            "nextcloud": {"placement": "single-writer", "replication": {"mode": "continuous"}},
        },
    }
    assert snapshot_stacks(stacks) == ["postgres", "portainer", "sapient"]


def test_timer_body_rearms_from_inactive() -> None:
    body = timer_body(
        description="Test",
        on_boot="30s",
        on_active="15s",
        accuracy="1s",
        unit="fluid-watch.service",
    )
    assert "OnUnitInactiveSec=15s" in body, body
    assert "OnUnitActiveSec=" not in body, body


def test_snapshot_timer_spreads_over_full_interval() -> None:
    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc.example")
    stacks = load_jsonc(ROOT / "assets" / "stacks.jsonc.example")
    infra = load_jsonc(ROOT / "assets" / "infras.json.example")
    plan = build_plan(cfg, stacks, infra)
    delay = plan["snapshot_random_delay"]
    assert delay == f"{plan['snapshot_sec']}s", (delay, plan["snapshot_sec"])
    body = timer_body(
        description="Test snapshot",
        on_boot=plan["snapshot_on_boot"],
        on_active=f"{plan['snapshot_sec']}s",
        accuracy=plan["snapshot_accuracy"],
        unit="fluid-snapshot@%i.service",
        randomized_delay=delay,
    )
    assert f"RandomizedDelaySec={delay}" in body, body
    assert "Persistent=true" not in body, body


def test_timer_has_next_accepts_monotonic() -> None:
    assert timer_has_next({"NextElapseUSecRealtime": "", "NextElapseUSecMonotonic": "1h"})
    assert timer_has_next({"NextElapseUSecRealtime": "Wed 2026-12-23", "NextElapseUSecMonotonic": ""})
    assert not timer_has_next({"NextElapseUSecRealtime": "", "NextElapseUSecMonotonic": ""})


def main() -> int:
    tests = [
        test_snapshot_instances_ignores_templates,
        test_stale_units_from_listings_and_on_disk,
        test_no_stale_when_all_wanted,
        test_snapshot_stacks_includes_external_manifest,
        test_timer_body_rearms_from_inactive,
        test_snapshot_timer_spreads_over_full_interval,
        test_timer_has_next_accepts_monotonic,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
