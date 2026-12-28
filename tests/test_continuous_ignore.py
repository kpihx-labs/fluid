#!/usr/bin/env python3
"""Generic automatic `.stignore` for daemon-inaccessible paths + config-driven helper timeout."""

from __future__ import annotations

import argparse
import builtins
import io
import json
import os
import subprocess
import sys
import tempfile
import types
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication import continuous  # noqa: E402


def _stat(uid: int, gid: int, mode: int) -> types.SimpleNamespace:
    return types.SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=mode)


def test_scan_detects_inaccessible_entries_via_mocked_lstat() -> None:
    """Generic POSIX uid/gid/mode detection — no hardcoded names or UIDs."""
    daemon_uid, daemon_gid = os.getuid() + 1000, os.getgid() + 1000
    other_uid, other_gid = 0, 0
    with tempfile.TemporaryDirectory() as td:
        data = Path(td)
        lock = data / "app.lock"
        state = data / "state"
        cache = data / "cache"
        owned = data / "owned"
        group_w = data / "group-writable"
        world_w = data / "world-writable"
        # Real os.walk prunes `dirnames` in-place, so inaccessible subtrees are never yielded.
        tree = [
            (str(data), ["state", "cache", ".stfolder"], [lock.name, owned.name, group_w.name, world_w.name, ".stignore"]),
        ]
        stats = {
            lock: _stat(other_uid, other_gid, 0o100644),
            state: _stat(other_uid, other_gid, 0o40700),
            cache: _stat(other_uid, daemon_gid, 0o40755),
            owned: _stat(daemon_uid, daemon_gid, 0o100644),
            group_w: _stat(other_uid, daemon_gid, 0o100664),
            world_w: _stat(other_uid, other_gid, 0o100666),
            data / ".stfolder": _stat(other_uid, other_gid, 0o40700),
            data / ".stignore": _stat(other_uid, other_gid, 0o100644),
            state / "nested.db": _stat(other_uid, other_gid, 0o100600),
            cache / "blob": _stat(other_uid, other_gid, 0o100644),
        }
        with mock.patch.object(continuous.os, "walk", return_value=iter(tree)), mock.patch.object(
            continuous.os, "lstat", side_effect=lambda p: stats[Path(p)]
        ):
            found = continuous.scan_inaccessible_entries(data, daemon_uid, daemon_gid)
        assert found == sorted(
            [("app.lock", False), ("state", True), ("state/**", True), ("cache/**", True)]
        ), found
        assert all("nested.db" not in p and "blob" not in p for p, _ in found)


def test_merge_stignore_idempotent_preserves_user_and_declared() -> None:
    existing = (
        "# my rules\n*.bak\n!keep.bak\n"
        f"{continuous.GENERATED_IGNORE_BEGIN}\nstale-pattern\n{continuous.GENERATED_IGNORE_END}\n"
    )
    declared = ["declared/*.tmp", "*.bak"]
    generated = ["root-owned.lock", "state/**"]
    merged = continuous.merge_stignore_text(existing, declared, generated)
    assert merged.startswith("# my rules\n*.bak\n!keep.bak\n")
    assert "stale-pattern" not in merged
    assert merged.count(continuous.GENERATED_IGNORE_BEGIN) == 1
    assert merged.count(continuous.GENERATED_IGNORE_END) == 1
    assert "declared/*.tmp" in merged
    assert "root-owned.lock" in merged and "state/**" in merged
    assert merged.count("*.bak") == 1
    assert continuous.merge_stignore_text(merged, declared, generated) == merged


def test_helper_timeout_is_config_driven_and_fail_closed() -> None:
    cfg = {"continuous": {"helper_timeout_sec": 45}}
    assert continuous.helper_timeout_sec(cfg) == 45.0
    for bad in ({}, {"continuous": {}}, {"continuous": {"helper_timeout_sec": 0}}, {"continuous": {"helper_timeout_sec": "x"}}):
        try:
            continuous.helper_timeout_sec(bad)
        except SystemExit:
            continue
        raise AssertionError(f"expected fail-closed SystemExit for {bad}")
    with mock.patch.object(continuous, "load_cfg", return_value=cfg), mock.patch.object(
        continuous.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")
    ) as run:
        ok, _ = continuous._helper_config_exec(Path("/tmp/unused"), "true")
    assert ok is True
    assert run.call_args.kwargs["timeout"] == 45.0


def _helper_env(data: Path, daemon_uid: int, daemon_gid: int, *, helper_ok: bool = True):
    """Build shared mocks for helper-mediated `.stignore` writes + rescan."""
    target = data / "app-owned.lock"
    stats = {
        data: _stat(daemon_uid, daemon_gid, 0o40775),
        target: _stat(0, 0, 0o100644),
    }
    written: dict[str, str] = {}
    calls: list[list[str]] = []
    requests: list = []
    helper = types.SimpleNamespace(st_uid=daemon_uid, st_gid=daemon_gid, st_mode=0o40775)
    orig_read_text, orig_write_text = Path.read_text, Path.write_text

    def deny_stignore(self: Path, *a, **kw):
        if self.name == continuous.STIGNORE_NAME:
            raise PermissionError(f"permission denied: {self}")
        return orig_read_text(self, *a, **kw)

    def deny_stignore_write(self: Path, *a, **kw):
        if self.name == continuous.STIGNORE_NAME:
            raise PermissionError(f"permission denied: {self}")
        return orig_write_text(self, *a, **kw)

    def fake_run(cmd: list[str], **kw):
        calls.append(cmd)
        assert kw.get("timeout") == 45.0
        assert cmd[cmd.index("--label") + 1] == "fluid.helper=true"
        assert cmd[cmd.index("--user") + 1] == "0:0"
        if not helper_ok:
            return subprocess.CompletedProcess(cmd, 1, "", "helper failed")
        script = cmd[cmd.index("sh") + 2]
        if script == 'cat "/data/$1"':
            name = cmd[cmd.index("sh") + 4]
            return subprocess.CompletedProcess(
                cmd, 0, builtins.open(data / name, encoding="utf-8").read(), ""
            )
        staged = Path(cmd[cmd.index("-v") + 1].split(":", 1)[0])
        assert staged.is_file()
        written[cmd[cmd.index("sh") + 4]] = builtins.open(staged, encoding="utf-8").read()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_urlopen(req, timeout=None):
        requests.append(req)
        return mock.MagicMock(status=200, __enter__=lambda self: self, __exit__=lambda *a: False)

    real_lstat = os.lstat

    def scoped_lstat(p):
        key = Path(p)
        return stats[key] if key in stats else real_lstat(p)

    return {
        "target": target,
        "stats": stats,
        "written": written,
        "calls": calls,
        "requests": requests,
        "helper": helper,
        "real_stat": os.stat,
        "real_lstat": real_lstat,
        "scoped_lstat": scoped_lstat,
        "deny_stignore": deny_stignore,
        "deny_stignore_write": deny_stignore_write,
        "fake_run": fake_run,
        "fake_urlopen": fake_urlopen,
    }


def _common_ignore_patches(env: dict, daemon_uid: int, daemon_gid: int):
    return (
        mock.patch.object(
            continuous.os, "walk", return_value=iter([(str(env["target"].parent), [], [env["target"].name])])
        ),
        mock.patch.object(continuous.os, "lstat", side_effect=env["scoped_lstat"]),
        mock.patch.object(
            continuous.os,
            "stat",
            side_effect=lambda p, **kw: env["helper"]
            if Path(p) == env["target"].parent
            else env["real_stat"](p, **kw),
        ),
        mock.patch.object(continuous, "desired_syncthing_identity", return_value=(daemon_uid, daemon_gid)),
        mock.patch.object(continuous, "load_cfg", return_value={"continuous": {"helper_timeout_sec": 45}}),
        mock.patch.object(Path, "read_text", autospec=True, side_effect=env["deny_stignore"]),
        mock.patch.object(Path, "write_text", autospec=True, side_effect=env["deny_stignore_write"]),
        mock.patch.object(continuous.subprocess, "run", side_effect=env["fake_run"]),
        mock.patch.object(continuous.urllib.request, "urlopen", side_effect=env["fake_urlopen"]),
    )


def test_ensure_ignore_writes_via_helper_on_eacces_and_rescans() -> None:
    daemon_uid, daemon_gid = os.getuid() + 1000, os.getgid() + 1000
    with tempfile.TemporaryDirectory() as td:
        data = Path(td) / "data"
        data.mkdir()
        (data / continuous.STIGNORE_NAME).write_text("*.bak\n", encoding="utf-8")
        env = _helper_env(data, daemon_uid, daemon_gid)
        patches = _common_ignore_patches(env, daemon_uid, daemon_gid)
        key = "test-api-key-not-logged"
        with __import__("contextlib").ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                changed = continuous.ensure_ignore_file(
                    data,
                    declared=["declared/*.log"],
                    folder="fluid-alpha",
                    gui_addr="127.0.0.1:8384",
                    apikey=key,
                    stack_name="alpha",
                    timeout=45.0,
                )
        assert changed is True
        assert any(c[:2] == ["docker", "run"] for c in env["calls"])
        content = env["written"][continuous.STIGNORE_NAME]
        assert "*.bak" in content and "declared/*.log" in content
        assert "app-owned.lock" in content
        assert content.startswith(continuous.GENERATED_IGNORE_BEGIN) is False
        assert (data / continuous.STIGNORE_NAME).read_text(encoding="utf-8") == "*.bak\n"
        assert len(env["requests"]) == 1
        req = env["requests"][0]
        assert req.get_method() == "POST"
        assert req.full_url.endswith("/rest/db/scan?folder=fluid-alpha")
        assert req.get_header("X-api-key") == key
        assert key not in (out.getvalue() + err.getvalue())


def test_ensure_ignore_fails_closed_on_helper_failure() -> None:
    daemon_uid, daemon_gid = os.getuid() + 1000, os.getgid() + 1000
    with tempfile.TemporaryDirectory() as td:
        data = Path(td) / "data"
        data.mkdir()
        (data / continuous.STIGNORE_NAME).write_text("*.bak\n", encoding="utf-8")
        env = _helper_env(data, daemon_uid, daemon_gid, helper_ok=False)
        patches = _common_ignore_patches(env, daemon_uid, daemon_gid)
        with __import__("contextlib").ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            try:
                continuous.ensure_ignore_file(
                    data,
                    folder="fluid-alpha",
                    gui_addr="127.0.0.1:8384",
                    apikey="key",
                    timeout=45.0,
                )
            except RuntimeError as exc:
                assert "via root helper" in str(exc) and "helper failed" in str(exc)
            else:
                raise AssertionError("expected fail-closed RuntimeError")
        assert env["requests"] == []


def test_cmd_apply_generates_ignore_and_rescans() -> None:
    daemon_uid, daemon_gid = os.getuid() + 1000, os.getgid() + 1000
    with tempfile.TemporaryDirectory() as td:
        home, data = Path(td) / "syncthing", Path(td) / "data"
        home.mkdir()
        data.mkdir()
        (home / "config.xml").write_text(
            "<configuration><gui><apikey>persisted-key</apikey></gui></configuration>",
            encoding="utf-8",
        )
        env = _helper_env(data, daemon_uid, daemon_gid)
        cfg = {
            "sync": {"successor_window_k": 1},
            "continuous": {
                "resync_interval_sec": 30,
                "config_dir": str(home),
                "status_dir": str(Path(td) / "continuous"),
                "data_root": str(Path(td) / "data"),
                "listen_addr": "tcp://0.0.0.0:22000",
                "gui_addr": "127.0.0.1:8384",
                "helper_timeout_sec": 45,
            }
        }
        stacks = {
            "stacks": {
                "alpha": {
                    "carriers": ["node-a", "node-b"],
                    "placement": "single-writer",
                    "replication": {
                        "mode": "continuous",
                        "data_path": str(data),
                        "ignore": ["declared/*.log"],
                    },
                }
            }
        }
        args = argparse.Namespace(identity="node-a", holder=None, keep_stale=False)
        with mock.patch.object(continuous, "load_cfg", return_value=cfg), mock.patch.object(
            continuous, "load_stacks", return_value=stacks
        ), mock.patch.object(continuous, "resolve_data_path", return_value=data), mock.patch.object(
            continuous, "check_syncthing_identity", return_value=(daemon_uid, daemon_gid)
        ), mock.patch.object(
            continuous, "ensure_folder_markers"
        ), mock.patch.object(
            continuous, "ensure_folder_marker"
        ), mock.patch.object(
            continuous, "read_config_text", return_value=""
        ), mock.patch.object(
            continuous, "write_config_text"
        ), mock.patch.object(
            continuous, "ensure_apikey", return_value="persisted-key"
        ), mock.patch.object(
            continuous, "local_device_id_from_home", return_value="DEVLOCAL123"
        ), mock.patch.object(
            continuous, "discover_peer_device_ids", return_value={}
        ), mock.patch.object(
            continuous, "probe_db_status", return_value=None
        ), mock.patch.object(
            continuous, "probe_connections", return_value=None
        ), mock.patch.object(
            continuous.os, "walk", return_value=iter([(str(data), [], [env["target"].name])])
        ), mock.patch.object(
            continuous.os, "lstat", side_effect=env["scoped_lstat"]
        ), mock.patch.object(
            continuous.urllib.request, "urlopen", side_effect=env["fake_urlopen"]
        ), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = continuous.cmd_apply(args)
        assert rc == 0
        content = (data / continuous.STIGNORE_NAME).read_text(encoding="utf-8")
        assert "declared/*.log" in content and "app-owned.lock" in content
        posts = [r for r in env["requests"] if getattr(r, "get_method", lambda: "")() == "POST"]
        assert len(posts) == 1
        assert posts[0].full_url.endswith("/rest/db/scan?folder=fluid-alpha")


def test_folder_health_still_surfaces_genuine_pull_errors() -> None:
    db = {"state": "idle", "pullErrors": 2, "globalBytes": 100, "localBytes": 100, "needBytes": 0}
    health = continuous.folder_health(db, {"connections": {}})
    assert health["healthy"] is False and health["status"] == "ERROR"
    assert "pullErrors=2" in health["error"]


def test_production_code_has_no_hardcoded_paths_uids_or_stack_names() -> None:
    source = (ROOT / "src" / "fluid" / "replication" / "continuous.py").read_text(encoding="utf-8")
    assert "desired_syncthing_identity" in source
    for forbidden in ("nextcloud", "vdirsyncer", "google_token", "/home/", "root:root", "33:33"):
        assert forbidden not in source, forbidden
    assert "timeout=15" not in source


def main() -> int:
    tests = [
        test_scan_detects_inaccessible_entries_via_mocked_lstat,
        test_merge_stignore_idempotent_preserves_user_and_declared,
        test_helper_timeout_is_config_driven_and_fail_closed,
        test_ensure_ignore_writes_via_helper_on_eacces_and_rescans,
        test_ensure_ignore_fails_closed_on_helper_failure,
        test_cmd_apply_generates_ignore_and_rescans,
        test_folder_health_still_surfaces_genuine_pull_errors,
        test_production_code_has_no_hardcoded_paths_uids_or_stack_names,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(json.dumps({"ok": True, "n": len(tests)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
