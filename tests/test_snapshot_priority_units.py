#!/usr/bin/env python3
"""Low-priority scheduling units and persistent watch daemon (setup.py)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.ops import setup  # noqa: E402

LOW_PRIORITY = {
    "fluid-snapshot@.service": [
        "Nice=19",
        "IOSchedulingClass=idle",
        "CPUWeight=10",
        "IOWeight=10",
    ],
    "fluid-backup.service": [
        "Nice=19",
        "IOSchedulingClass=idle",
        "CPUWeight=10",
        "IOWeight=10",
    ],
    "fluid-watch.service": [
        "Nice=10",
        "CPUWeight=20",
        "IOWeight=20",
    ],
}


def _res(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["systemctl"], rc, stdout, "")


def _section(body: str, name: str) -> list[str]:
    lines = body.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == f"[{name}]")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")),
        len(lines),
    )
    return lines[start + 1 : end]


def test_static_units_have_required_priority_directives() -> None:
    for unit, expected in LOW_PRIORITY.items():
        body = (setup.SYSTEMD_SRC / unit).read_text(encoding="utf-8")
        service = _section(body, "Service")
        for directive in expected:
            assert service.count(directive) == 1, (unit, directive, service)


def test_watch_unit_is_persistent_daemon_with_generic_identity() -> None:
    body = (setup.SYSTEMD_SRC / "fluid-watch.service").read_text(encoding="utf-8")
    service = _section(body, "Service")
    install = _section(body, "Install")
    assert "Type=simple" in service
    assert "ExecStart=%h/.local/bin/fluid watch --daemon" in service
    assert "Restart=always" in service
    assert "RestartSec=5s" in service
    assert "EnvironmentFile=-%h/.config/fluid/identity.conf" in service
    assert any(ln.startswith("Environment=FLUID_ROOT=") for ln in service)
    assert "WantedBy=default.target" in install
    unit = _section(body, "Unit")
    assert any(line.startswith("StartLimitBurst=") for line in unit)
    assert any(line.startswith("StartLimitIntervalSec=") for line in unit)


def test_copy_service_injects_low_priority_idempotently() -> None:
    cfg = setup.load_jsonc(setup.ROOT / "assets" / "fluid.jsonc.example")
    with tempfile.TemporaryDirectory() as td:
        src_dir = Path(td) / "src"
        dst_dir = Path(td) / "dst"
        src_dir.mkdir()
        dst_dir.mkdir()
        for name in ("fluid-snapshot@.service", "fluid-backup.service"):
            src = (setup.SYSTEMD_SRC / name).read_text(encoding="utf-8")
            legacy = "\n".join(
                ln
                for ln in src.splitlines()
                if not ln.startswith(("Nice=", "IOSchedulingClass=", "CPUWeight=", "IOWeight="))
            ) + "\n"
            (src_dir / name).write_text(legacy, encoding="utf-8")
        with (
            mock.patch.object(setup, "SYSTEMD_SRC", src_dir),
            mock.patch.object(setup, "UNIT_DIR", dst_dir),
        ):
            for name in ("fluid-snapshot@.service", "fluid-backup.service"):
                dst = setup.copy_service(name, cfg=cfg, trigger_interval_sec=300)
                rendered = dst.read_text(encoding="utf-8")
                for directive in LOW_PRIORITY[name]:
                    assert rendered.splitlines().count(directive) == 1, (name, directive)
                first = dst.read_bytes()
                setup.copy_service(name, cfg=cfg, trigger_interval_sec=300)
                assert dst.read_bytes() == first

    # Watch template already ships the settings: copy_service stays verbatim.
    with tempfile.TemporaryDirectory() as td:
        with mock.patch.object(setup, "UNIT_DIR", Path(td)):
            watch_src = setup.SYSTEMD_SRC / "fluid-watch.service"
            dst = setup.copy_service("fluid-watch.service")
            assert dst.read_bytes() == watch_src.read_bytes()


def test_apply_plan_installs_watch_daemon_and_retires_legacy_timer() -> None:
    cfg = setup.load_jsonc(setup.ROOT / "assets" / "fluid.jsonc.example")
    stacks = setup.load_jsonc(setup.ROOT / "assets" / "stacks.jsonc.example")
    infra = setup.load_jsonc(setup.ROOT / "assets" / "infras.json.example")
    plan = setup.build_plan(cfg, stacks, infra)
    sysctl = mock.Mock(return_value=_res(""))
    with tempfile.TemporaryDirectory() as td:
        unit_dir = Path(td)
        with (
            mock.patch.object(setup, "UNIT_DIR", unit_dir),
            mock.patch.object(setup, "user_systemd_ok", return_value=True),
            mock.patch.object(setup, "systemctl_user", sysctl),
        ):
            setup.apply_plan(
                cfg,
                plan,
                dry_run=False,
                skip_syncthing=True,
                skip_backup=False,
            )

        watch = (unit_dir / "fluid-watch.service").read_text(encoding="utf-8")
        assert "Type=simple" in watch
        assert "ExecStart=%h/.local/bin/fluid watch --daemon" in watch
        assert f"Environment=FLUID_ROOT={setup.ROOT}" in watch, watch
        assert "Environment=FLUID_ROOT=%h/fluid" not in watch, watch
        assert "Restart=always" in watch
        assert "WantedBy=default.target" in watch
        for directive in LOW_PRIORITY["fluid-watch.service"]:
            assert directive in watch
        assert not (unit_dir / "fluid-watch.timer").exists()

        for name in ("fluid-snapshot@.service", "fluid-backup.service"):
            rendered = (unit_dir / name).read_text(encoding="utf-8")
            for directive in LOW_PRIORITY[name]:
                assert directive in rendered, (name, directive)

        calls = [c.args for c in sysctl.call_args_list]
        assert ("disable", "--now", "fluid-watch.timer") in calls
        assert ("reset-failed", "fluid-watch.timer", "fluid-watch.service") in calls
        assert ("enable", "--now", "fluid-watch.service") in calls
        assert ("restart", "fluid-watch.service") in calls
        assert ("enable", "--now", "fluid-watch.timer") not in calls
        assert ("restart", "fluid-watch.timer") not in calls
        assert ("daemon-reload",) in calls


def main() -> int:
    tests = [
        test_static_units_have_required_priority_directives,
        test_watch_unit_is_persistent_daemon_with_generic_identity,
        test_copy_service_injects_low_priority_idempotently,
        test_apply_plan_installs_watch_daemon_and_retires_legacy_timer,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
