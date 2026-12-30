#!/usr/bin/env python3
"""Axe A: resident watch daemon and CLI flag parsing (--daemon, --force)."""

from __future__ import annotations

import signal
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid import cli  # noqa: E402
from fluid.core import logging as fluidlog  # noqa: E402
from fluid.ops import placement, registry  # noqa: E402


class _EventDouble:
    """Deterministic threading.Event replacement: no real sleeping."""

    def __init__(self, on_wait=None):
        self._set = False
        self.waits: list[float] = []
        self._on_wait = on_wait

    def set(self) -> None:
        self._set = True

    def is_set(self) -> bool:
        return self._set

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        if self._on_wait is not None:
            self._on_wait(len(self.waits))
        return self._set


class _SignalRecorder:
    """Capture installed handlers and restored previous handlers without real signals."""

    def __init__(self):
        self.handlers: dict[int, object] = {}
        self.restored: list[int] = []
        self._previous = {
            signal.SIGTERM: object(),
            signal.SIGINT: object(),
        }

    def __call__(self, sig, handler):
        if callable(handler):
            self.handlers[sig] = handler
            return self._previous.get(sig, object())
        self.restored.append(sig)
        return self._previous.get(sig, object())

    def trigger(self, sig: int) -> None:
        self.handlers[sig](sig, None)


def _no_sleep():
    return mock.patch.object(
        placement.time, "sleep", side_effect=AssertionError("time.sleep must not be used")
    )


def test_daemon_runs_repeated_scans_with_configured_interval() -> None:
    recorder = _SignalRecorder()
    event = _EventDouble(on_wait=lambda n: recorder.trigger(signal.SIGTERM) if n >= 3 else None)
    cfg = mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"watch_sec": 7}})

    with (
        mock.patch.object(placement.threading, "Event", return_value=event),
        mock.patch.object(placement.signal, "signal", side_effect=recorder),
        cfg,
        mock.patch.object(placement, "cmd_watch", return_value=0) as scans,
        _no_sleep(),
        mock.patch.object(fluidlog, "notice") as notice,
    ):
        rc = placement.cmd_watch_daemon()

    assert rc == 0
    assert scans.call_count == 3  # immediate scan + 2 post-wait scans, then SIGTERM during wait
    assert event.waits == [7.0, 7.0, 7.0]
    assert set(recorder.handlers) == {signal.SIGTERM, signal.SIGINT}
    assert recorder.restored == [signal.SIGTERM, signal.SIGINT]
    assert mock.call("watch daemon start") in notice.call_args_list
    assert mock.call("watch daemon stop") in notice.call_args_list


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_daemon_exits_cleanly_on_signal(sig: int) -> None:
    recorder = _SignalRecorder()
    event = _EventDouble(on_wait=lambda _n: recorder.trigger(sig))
    cfg = mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"watch_sec": 7}})

    with (
        mock.patch.object(placement.threading, "Event", return_value=event),
        mock.patch.object(placement.signal, "signal", side_effect=recorder),
        cfg,
        mock.patch.object(placement, "cmd_watch", return_value=0) as scans,
        _no_sleep(),
    ):
        assert placement.cmd_watch_daemon() == 0

    assert scans.call_count == 1
    assert event.waits == [7.0]
    assert recorder.restored == [signal.SIGTERM, signal.SIGINT]


def test_daemon_signal_during_scan_exits_after_that_scan() -> None:
    recorder = _SignalRecorder()
    event = _EventDouble()
    cfg = mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"watch_sec": 7}})

    with (
        mock.patch.object(placement.threading, "Event", return_value=event),
        mock.patch.object(placement.signal, "signal", side_effect=recorder),
        cfg,
        mock.patch.object(
            placement,
            "cmd_watch",
            side_effect=lambda: (recorder.trigger(signal.SIGTERM), 0)[1],
        ) as scans,
    ):
        assert placement.cmd_watch_daemon() == 0

    assert scans.call_count == 1
    assert event.waits == []
    assert recorder.restored == [signal.SIGTERM, signal.SIGINT]


def test_daemon_stays_resident_when_one_scan_raises() -> None:
    recorder = _SignalRecorder()
    event = _EventDouble(on_wait=lambda n: recorder.trigger(signal.SIGINT) if n >= 2 else None)
    cfg = mock.patch.object(placement, "load_fluid_config", return_value={"sync": {"watch_sec": 7}})

    with (
        mock.patch.object(placement.threading, "Event", return_value=event),
        mock.patch.object(placement.signal, "signal", side_effect=recorder),
        cfg,
        mock.patch.object(
            placement, "cmd_watch", side_effect=[RuntimeError("transient failure"), 0]
        ) as scans,
        mock.patch.object(fluidlog, "warning") as warning,
    ):
        assert placement.cmd_watch_daemon() == 0

    assert scans.call_count == 2
    assert event.waits == [7.0, 7.0]
    assert any("watch daemon scan failed" in str(c) for c in warning.call_args_list)


def test_daemon_config_error_falls_back_to_safe_interval() -> None:
    for cfg_value, load_error in (
        ({}, None),
        ({"sync": {"watch_sec": "invalid"}}, None),
        (None, OSError("config unreadable")),
    ):
        recorder = _SignalRecorder()
        event = _EventDouble(on_wait=lambda _n: recorder.trigger(signal.SIGTERM))
        cfg = mock.patch.object(
            placement, "load_fluid_config", side_effect=load_error, return_value=cfg_value
        )

        with (
            mock.patch.object(placement.threading, "Event", return_value=event),
            mock.patch.object(placement.signal, "signal", side_effect=recorder),
            cfg,
            mock.patch.object(placement, "cmd_watch", return_value=0) as scans,
            _no_sleep(),
            mock.patch.object(fluidlog, "warning") as warning,
        ):
            assert placement.cmd_watch_daemon() == 0

        assert scans.call_count == 1
        assert event.waits == [placement.WATCH_DAEMON_FALLBACK_SEC]
        assert any("interval fallback" in str(c) for c in warning.call_args_list)


def test_cli_watch_dispatch() -> None:
    with (
        mock.patch.object(cli.placement, "cmd_watch_daemon", return_value=0) as daemon,
        mock.patch.object(cli.placement, "cmd_watch", return_value=0) as once,
    ):
        assert cli.main(["watch", "--daemon"]) == 0
        daemon.assert_called_once_with()
        once.assert_not_called()
        daemon.reset_mock()

        assert cli.main(["watch"]) == 0
        once.assert_called_once_with()
        daemon.assert_not_called()

        assert cli.main(["watch", "--unknown"]) == 2
        assert cli.main(["watch", "--daemon", "--unknown"]) == 2


def test_cli_snapshot_force_dispatch() -> None:
    with mock.patch.object(cli, "snapshot_push", return_value=0) as push:
        assert cli.main(["sync", "snapshot", "demo-stack", "--force"]) == 0
        push.assert_called_once_with("demo-stack", dry_run=False, force=True)
        push.reset_mock()

        assert cli.main(["sync", "snapshot", "demo-stack", "--dry-run", "-f"]) == 0
        push.assert_called_once_with("demo-stack", dry_run=True, force=True)
        push.reset_mock()

        assert cli.main(["sync", "snapshot", "demo-stack"]) == 0
        push.assert_called_once_with("demo-stack", dry_run=False, force=False)
        push.reset_mock()

        assert cli.main(["sync", "snapshot", "demo-stack", "--bogus"]) == 2
        push.assert_not_called()


def test_cli_help_and_registry_force() -> None:
    assert "--daemon" in cli.HELP_TEXT
    assert "--force|-f" in cli.HELP_TEXT
    with mock.patch.object(registry, "snapshot_push", return_value=0) as push:
        res = registry.run_operation("snapshot", {"stack": "demo-stack", "force": True})
        assert res["ok"] is True
        push.assert_called_once_with("demo-stack", dry_run=False, force=True)
