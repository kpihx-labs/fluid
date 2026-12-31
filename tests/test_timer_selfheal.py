#!/usr/bin/env python3
"""A2: monotonic timer generation + generic elapsed-timer self-heal in watch."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops import placement, setup  # noqa: E402


def _res(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["systemctl"], rc, stdout, "")


class FakeSystemctl:
    def __init__(
        self,
        timers: dict[str, dict[str, str]],
        enabled: dict[str, bool] | None = None,
        services: dict[str, dict[str, str]] | None = None,
    ):
        self.timers = timers
        self.services = services or {}
        self.enabled = enabled or {}
        self.calls: list[tuple[str, ...]] = []
        self.restarted: set[str] = set()
        self.failed_restart: set[str] = set()

    def __call__(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        op = args[0]
        if op == "list-unit-files":
            return _res("\n".join(f"{name} enabled enabled" for name in sorted(self.timers)))
        if op == "list-units":
            names = self.services if "service" in (args[1] if len(args) > 1 else "") else self.timers
            return _res("\n".join(name for name in sorted(names)))
        if op == "is-enabled":
            name = args[1]
            enabled = self.enabled.get(name, True)
            return _res("enabled" if enabled else "disabled", 0 if enabled else 1)
        if op == "show":
            name = args[1]
            fields = dict(self.timers.get(name) or self.services.get(name) or {})
            return _res("\n".join(f"{k}={v}" for k, v in fields.items()))
        if op == "restart":
            name = args[1]
            if name in self.failed_restart:
                return _res("", 1)
            self.restarted.add(name)
            # Simulate a monotonic timer re-armed with a next elapse.
            self.timers[name] = {**self.timers[name], "SubState": "waiting", "NextElapseUSecMonotonic": "15s"}
            return _res("", 0)
        if op == "reset-failed":
            for name in args[1:]:
                if name in self.services:
                    self.services[name] = {**self.services[name], "Result": "success"}
            return _res("", 0)
        return _res("", 0)


def test_timer_body_has_no_persistent_for_monotonic() -> None:
    body = setup.timer_body(
        description="Test",
        on_boot="30s",
        on_active="15s",
        accuracy="1s",
        unit="fluid-watch.service",
    )
    assert "OnUnitInactiveSec=15s" in body
    assert "Persistent=" not in body
    assert "Unit=fluid-watch.service" in body
    cal = setup.timer_body(
        description="Test",
        on_boot="30s",
        on_active="15s",
        accuracy="1s",
        unit="fluid-watch.service",
        persistent=True,
    )
    assert "Persistent=true" in cal


def test_service_restart_policy_is_additive_and_idempotent() -> None:
    base = "[Unit]\nDescription=Test\n\n[Service]\nType=oneshot\nExecStart=/bin/true\n"
    patched = setup.with_restart_policy(base)
    assert "Restart=on-failure" in patched
    assert "RestartSec=5s" in patched
    assert "ExecStart=/bin/true" in patched
    assert setup.with_restart_policy(patched) == patched
    expected_restart = {
        "fluid-watch.service": "Restart=always",
    }
    for unit in (ROOT / "assets" / "systemd").glob("*.service"):
        assert expected_restart.get(unit.name, "Restart=on-failure") in unit.read_text(
            encoding="utf-8"
        ), unit.name
    for unit in (ROOT / "assets" / "systemd").glob("*.timer"):
        assert "Persistent=" not in unit.read_text(encoding="utf-8"), unit.name


def test_discover_fluid_timers_excludes_templates() -> None:
    with tempfile.TemporaryDirectory() as td:
        unit_dir = Path(td)
        (unit_dir / "fluid-watch.timer").write_text("[Timer]\n", encoding="utf-8")
        (unit_dir / "fluid-snapshot@.timer").write_text("[Timer]\n", encoding="utf-8")
        (unit_dir / "fluid-snapshot@alpha.timer").write_text("[Timer]\n", encoding="utf-8")
        (unit_dir / "unrelated.timer").write_text("[Timer]\n", encoding="utf-8")
        sysctl = FakeSystemctl({"fluid-backup.timer": {}, "fluid-snapshot@beta.timer": {}})
        found = placement.discover_fluid_timers(unit_dir, sysctl)
        assert found == [
            "fluid-backup.timer",
            "fluid-snapshot@alpha.timer",
            "fluid-snapshot@beta.timer",
            "fluid-watch.timer",
        ], found


def test_is_elapsed_without_next() -> None:
    assert placement.is_elapsed_without_next(
        {"SubState": "elapsed", "NextElapseUSecRealtime": "", "NextElapseUSecMonotonic": ""}
    )
    assert not placement.is_elapsed_without_next(
        {"SubState": "elapsed", "NextElapseUSecMonotonic": "15s"}
    )
    assert not placement.is_elapsed_without_next(
        {"SubState": "waiting", "NextElapseUSecRealtime": "", "NextElapseUSecMonotonic": ""}
    )


def test_timer_has_next_rejects_systemd_sentinels() -> None:
    sentinels = ("", "0", "0s", "infinity", "INFINITY", "n/a", "none", "-1", "NaN")
    for value in sentinels:
        assert not setup.timer_has_next(
            {"NextElapseUSecRealtime": "", "NextElapseUSecMonotonic": value}
        ), value
        assert not setup.timer_has_next(
            {"NextElapseUSecRealtime": value, "NextElapseUSecMonotonic": ""}
        ), value
    assert not setup.timer_has_next(
        {"NextElapseUSecRealtime": "infinity", "NextElapseUSecMonotonic": "infinity"}
    )
    assert placement.is_elapsed_without_next(
        {
            "SubState": "elapsed",
            "NextElapseUSecRealtime": "infinity",
            "NextElapseUSecMonotonic": "infinity",
        }
    ) is True


def test_timer_has_next_accepts_finite_monotonic_and_realtime() -> None:
    for value in ("15s", "1min 30s", "15000000", "0.5s"):
        assert setup.timer_has_next(
            {"NextElapseUSecRealtime": "", "NextElapseUSecMonotonic": value}
        ), value
    for value in ("Wed 2026-12-23 12:00:00 UTC", "1766476800000000"):
        assert setup.timer_has_next(
            {"NextElapseUSecRealtime": value, "NextElapseUSecMonotonic": "infinity"}
        ), value


def test_timer_needs_rearm_with_elapsed_and_infinity() -> None:
    out = (
        "SubState=elapsed\n"
        "NextElapseUSecRealtime=infinity\n"
        "NextElapseUSecMonotonic=infinity\n"
    )
    with mock.patch.object(setup, "user_systemd_ok", return_value=True), mock.patch.object(
        setup, "systemctl_user", return_value=_res(out)
    ):
        assert setup.timer_needs_rearm("fluid-watch.timer") is True
    waiting = (
        "SubState=waiting\n"
        "NextElapseUSecRealtime=infinity\n"
        "NextElapseUSecMonotonic=15s\n"
    )
    with mock.patch.object(setup, "user_systemd_ok", return_value=True), mock.patch.object(
        setup, "systemctl_user", return_value=_res(waiting)
    ):
        assert setup.timer_needs_rearm("fluid-watch.timer") is False


def test_service_unit_bounds_restart_storms() -> None:
    base = "[Unit]\nDescription=Test\n\n[Service]\nType=oneshot\nExecStart=/bin/true\n"
    patched = setup.with_restart_policy(base)
    burst = setup.require(setup.load_jsonc(setup.ROOT / "assets" / "fluid.jsonc.example"), "setup.restart_burst")
    interval = setup.require(setup.load_jsonc(setup.ROOT / "assets" / "fluid.jsonc.example"), "setup.restart_interval_sec")
    assert f"StartLimitBurst={burst}" in patched.split("[Service]")[0]
    assert f"StartLimitIntervalSec={interval}" in patched.split("[Service]")[0]
    assert "Restart=on-failure" in patched
    assert "RestartSec=5s" in patched
    assert setup.with_restart_policy(patched) == patched
    for unit in (ROOT / "assets" / "systemd").glob("*.service"):
        body = setup.with_restart_policy(unit.read_text(encoding="utf-8"))
        assert "StartLimitBurst=" in body.split("[Service]")[0], unit.name
        assert "StartLimitIntervalSec=" in body.split("[Service]")[0], unit.name


def test_rearm_elapsed_timers_rearms_only_enabled_stuck_units() -> None:
    with tempfile.TemporaryDirectory() as td:
        unit_dir = Path(td)
        (unit_dir / "fluid-watch.timer").write_text("[Timer]\n", encoding="utf-8")
        sysctl = FakeSystemctl(
            {
                "fluid-watch.timer": {"SubState": "elapsed", "NextElapseUSecMonotonic": "", "Unit": "fluid-watch.service"},
                "fluid-continuous.timer": {"SubState": "elapsed", "NextElapseUSecMonotonic": "", "Unit": "fluid-continuous.service"},
                "fluid-backup.timer": {"SubState": "waiting", "NextElapseUSecMonotonic": "1h", "Unit": "fluid-backup.service"},
                "fluid-snapshot@alpha.timer": {"SubState": "elapsed", "NextElapseUSecMonotonic": "", "Unit": "fluid-snapshot@alpha.service"},
                "fluid-snapshot@beta.timer": {"SubState": "elapsed", "NextElapseUSecMonotonic": "", "Unit": "fluid-snapshot@beta.service"},
            },
            enabled={"fluid-continuous.timer": False, "fluid-snapshot@beta.timer": False},
        )
        sysctl.failed_restart.add("fluid-snapshot@alpha.timer")
        with mock.patch.object(placement.fluidlog, "notice"), mock.patch.object(placement.fluidlog, "warning"):
            rearmed = placement.rearm_elapsed_timers(unit_dir=unit_dir, systemctl=sysctl)
        assert rearmed == ["fluid-watch.timer"], rearmed
        assert ("reset-failed", "fluid-watch.timer", "fluid-watch.service") in sysctl.calls
        assert ("restart", "fluid-watch.timer") in sysctl.calls
        assert ("restart", "fluid-continuous.timer") not in sysctl.calls
        assert ("restart", "fluid-backup.timer") not in sysctl.calls
        assert ("restart", "fluid-snapshot@beta.timer") not in sysctl.calls


def test_start_limit_burst_derived_from_configured_timer_interval() -> None:
    cfg = setup.load_jsonc(ROOT / "assets" / "fluid.jsonc.example")
    watch_sec = int(setup.require(cfg, "sync.watch_sec"))
    window = int(setup.require(cfg, "setup.restart_interval_sec"))
    margin = int(setup.require(cfg, "setup.restart_burst_margin"))
    floor = int(setup.require(cfg, "setup.restart_burst"))
    expected_watch = max(floor, math.ceil(window / watch_sec) + margin)

    base = "[Unit]\nDescription=Test\n\n[Service]\nType=oneshot\nExecStart=/bin/true\n"
    patched = setup.with_restart_policy(base, cfg=cfg, trigger_interval_sec=watch_sec)
    assert f"StartLimitBurst={expected_watch}" in patched.split("[Service]")[0]
    assert f"StartLimitIntervalSec={window}" in patched.split("[Service]")[0]
    assert "Restart=on-failure" in patched and "RestartSec=5s" in patched
    assert setup.with_restart_policy(patched, cfg=cfg, trigger_interval_sec=watch_sec) == patched

    # Slower timer intervals keep the small configured floor/margin burst.
    for slow_sec in (
        int(setup.require(cfg, "continuous.resync_interval_sec")),
        int(setup.require(cfg, "snapshot.interval_sec")),
        int(setup.require(cfg, "backup.interval_sec")),
    ):
        slow = setup.with_restart_policy(base, cfg=cfg, trigger_interval_sec=slow_sec)
        assert f"StartLimitBurst={max(floor, math.ceil(window / slow_sec) + margin)}" in slow
        assert int(slow.split("StartLimitBurst=")[1].splitlines()[0]) <= expected_watch

    # Installed unit templates get their static burst replaced, not duplicated.
    for name, trigger in (
        ("fluid-watch.service", watch_sec),
        ("fluid-continuous.service", int(setup.require(cfg, "continuous.resync_interval_sec"))),
        ("fluid-snapshot@.service", int(setup.require(cfg, "snapshot.interval_sec"))),
        ("fluid-backup.service", int(setup.require(cfg, "backup.interval_sec"))),
    ):
        body = setup.with_restart_policy(
            (ROOT / "assets" / "systemd" / name).read_text(encoding="utf-8"),
            cfg=cfg,
            trigger_interval_sec=trigger,
        )
        unit_section = body.split("[Service]")[0]
        assert unit_section.count("StartLimitBurst=") == 1, name
        assert unit_section.count("StartLimitIntervalSec=") == 1, name
        expected = max(floor, math.ceil(window / trigger) + margin)
        assert f"StartLimitBurst={expected}" in unit_section, name


def test_reset_start_limit_hit_services_generic_and_bounded() -> None:
    with tempfile.TemporaryDirectory() as td:
        unit_dir = Path(td)
        (unit_dir / "fluid-watch.service").write_text("[Service]\n", encoding="utf-8")
        (unit_dir / "fluid-snapshot@.service").write_text("[Service]\n", encoding="utf-8")
        sysctl = FakeSystemctl(
            {},
            services={
                "fluid-watch.service": {"Result": "start-limit-hit", "ActiveState": "failed"},
                "fluid-continuous.service": {"Result": "success", "ActiveState": "inactive"},
                "fluid-snapshot@alpha.service": {"Result": "start-limit-hit", "ActiveState": "failed"},
                "fluid-backup.service": {"Result": "timeout", "ActiveState": "failed"},
            },
        )
        with mock.patch.object(placement.fluidlog, "notice"), mock.patch.object(placement.fluidlog, "warning"):
            reset = placement.reset_start_limit_hit_services(unit_dir=unit_dir, systemctl=sysctl)
        assert reset == ["fluid-snapshot@alpha.service", "fluid-watch.service"], reset
        assert ("reset-failed", "fluid-watch.service") in sysctl.calls
        assert ("reset-failed", "fluid-snapshot@alpha.service") in sysctl.calls
        assert ("reset-failed", "fluid-continuous.service") not in sysctl.calls
        assert ("reset-failed", "fluid-backup.service") not in sysctl.calls
        assert sysctl.services["fluid-watch.service"]["Result"] == "success"


def test_failed_service_reset_eligibility_predicate() -> None:
    assert placement.is_failed_service_reset_eligible(
        {"ActiveState": "failed", "SubState": "failed", "Result": "start-limit-hit", "NRestarts": "0"}
    )
    assert placement.is_failed_service_reset_eligible(
        {
            "ActiveState": "failed",
            "SubState": "failed",
            "Result": "exit-code",
            "NRestarts": "4",
            "TriggeredBy": "fluid-continuous.timer",
        }
    )
    assert placement.is_failed_service_reset_eligible(
        {
            "ActiveState": "failed",
            "SubState": "failed",
            "Result": "exit-code",
            "NRestarts": "0",
            "TriggeredBy": "fluid-continuous.timer",
        }
    )
    assert not placement.is_failed_service_reset_eligible(
        {"ActiveState": "failed", "SubState": "failed", "Result": "exit-code", "NRestarts": "0"}
    )
    assert not placement.is_failed_service_reset_eligible(
        {"ActiveState": "failed", "SubState": "failed", "Result": "timeout", "NRestarts": "0"}
    )
    assert not placement.is_failed_service_reset_eligible(
        {"ActiveState": "failed", "SubState": "failed", "Result": "exit-code", "NRestarts": "nan"}
    )
    assert not placement.is_failed_service_reset_eligible(
        {"ActiveState": "active", "SubState": "running", "Result": "success", "NRestarts": "4"}
    )


def test_reset_failed_services_clears_exit_code_restarts_preserves_unrelated() -> None:
    with tempfile.TemporaryDirectory() as td:
        unit_dir = Path(td)
        (unit_dir / "fluid-continuous.service").write_text("[Service]\n", encoding="utf-8")
        sysctl = FakeSystemctl(
            {},
            services={
                "fluid-continuous.service": {
                    "ActiveState": "failed",
                    "SubState": "failed",
                    "Result": "exit-code",
                    "NRestarts": "4",
                    "TriggeredBy": "fluid-continuous.timer",
                },
                "fluid-watch.service": {
                    "ActiveState": "failed",
                    "SubState": "failed",
                    "Result": "start-limit-hit",
                    "NRestarts": "0",
                },
                "fluid-backup.service": {
                    "ActiveState": "failed",
                    "SubState": "failed",
                    "Result": "exit-code",
                    "NRestarts": "0",
                },
                "fluid-snapshot@.service": {
                    "ActiveState": "failed",
                    "SubState": "failed",
                    "Result": "exit-code",
                    "NRestarts": "4",
                },
                "unrelated-app.service": {
                    "ActiveState": "failed",
                    "SubState": "failed",
                    "Result": "exit-code",
                    "NRestarts": "4",
                },
            },
        )
        with mock.patch.object(placement.fluidlog, "notice"), mock.patch.object(placement.fluidlog, "warning"):
            reset = placement.reset_failed_services(unit_dir=unit_dir, systemctl=sysctl)
        assert reset == ["fluid-continuous.service", "fluid-watch.service"], reset
        assert ("reset-failed", "fluid-continuous.service") in sysctl.calls
        assert ("reset-failed", "fluid-watch.service") in sysctl.calls
        assert ("reset-failed", "fluid-backup.service") not in sysctl.calls
        assert ("reset-failed", "fluid-snapshot@.service") not in sysctl.calls
        assert ("reset-failed", "unrelated-app.service") not in sysctl.calls
        assert (
            "show",
            "fluid-continuous.service",
            "-p", "Result",
            "-p", "ActiveState",
            "-p", "SubState",
            "-p", "NRestarts",
            "-p", "TriggeredBy",
        ) in sysctl.calls
        assert sysctl.services["fluid-continuous.service"]["Result"] == "success"


def main() -> int:
    tests = [
        test_timer_body_has_no_persistent_for_monotonic,
        test_service_restart_policy_is_additive_and_idempotent,
        test_discover_fluid_timers_excludes_templates,
        test_is_elapsed_without_next,
        test_timer_has_next_rejects_systemd_sentinels,
        test_timer_has_next_accepts_finite_monotonic_and_realtime,
        test_timer_needs_rearm_with_elapsed_and_infinity,
        test_service_unit_bounds_restart_storms,
        test_start_limit_burst_derived_from_configured_timer_interval,
        test_rearm_elapsed_timers_rearms_only_enabled_stuck_units,
        test_reset_start_limit_hit_services_generic_and_bounded,
        test_failed_service_reset_eligibility_predicate,
        test_reset_failed_services_clears_exit_code_restarts_preserves_unrelated,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
