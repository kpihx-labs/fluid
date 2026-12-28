#!/usr/bin/env python3
"""Ensure Syncthing is available for Fluid continuous replication.

Order:
  1. Host `syncthing` binary + user systemd unit (if already installed)
  2. Else Docker Compose service assets/compose/fluid/syncthing (preferred deploy path)

Does not apt-install packages (no root assumption). Writes device keys via
`syncthing generate` or the container entrypoint on first start.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from fluid.core import logging as fluidlog
from fluid.core.paths import ROOT, load_all_stacks

COMPOSE_DIR = ROOT / "assets" / "compose" / "fluid" / "syncthing"
HELPER_IMAGE_ENV = "FLUID_MARKER_HELPER_IMAGE"
DEFAULT_HELPER_IMAGE = "alpine:latest"


def _log(level: str, msg: str, *args: object) -> None:
    text = msg % args if args else msg
    if fluidlog is None:
        print(text, file=sys.stderr if level in ("error", "warning") else sys.stdout)
        return
    getattr(fluidlog, level, fluidlog.info)(text)


def load_jsonc(path: Path) -> dict:
    text = re.sub(r"(?m)^[ \t]*//.*\n", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def expand(s: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(s)))).resolve()


def config_home(cfg: dict) -> Path:
    cont = cfg.get("continuous") or {}
    raw = os.environ.get("FLUID_SYNCTHING_HOME") or cont.get("config_dir")
    if not raw:
        raise SystemExit(
            "FAIL: continuous.config_dir missing in fluid.jsonc "
            "(or set FLUID_SYNCTHING_HOME) — no invented default"
        )
    return expand(str(raw))


def gui_addr(cfg: dict) -> str:
    cont = cfg.get("continuous") or {}
    if not cont.get("gui_addr"):
        raise SystemExit(
            "FAIL: continuous.gui_addr missing in fluid.jsonc — no invented default"
        )
    return str(cont["gui_addr"])


def data_root(cfg: dict) -> Path:
    cont = cfg.get("continuous") or {}
    raw = cont.get("data_root")
    if not raw:
        raise SystemExit(
            "FAIL: continuous.data_root missing in fluid.jsonc — no invented default"
        )
    return expand(str(raw))


def continuous_needed(stacks: dict) -> bool:
    for st in (stacks.get("stacks") or {}).values():
        rep = st.get("replication") or {}
        if str(rep.get("mode") or "") == "continuous":
            return True
    return False


def _helper_exec(path: Path, script: str) -> tuple[bool, str]:
    """Run a minimal root helper container against one directory (Fluid state or root only)."""
    image = (os.environ.get(HELPER_IMAGE_ENV) or "").strip() or DEFAULT_HELPER_IMAGE
    cmd = [
        "docker",
        "run",
        "--rm",
        "--label",
        "fluid.helper=true",
        "--user",
        "0:0",
        "-v",
        f"{path}:/data",
        image,
        "sh",
        "-c",
        script,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker run helper: {exc}"
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "").strip() or f"rc={r.returncode}"
    return True, ""


def ensure_syncthing_home_access(home: Path, uid: int, gid: int) -> None:
    """Align the Fluid-owned Syncthing home so daemon and host user can both manage state.

    Never touches user data: only continuous.config_dir (keys, DB, shared home).
    Syncthing itself re-secures `config/` to 0700 on startup — that directory is
    excluded from mode enforcement (no tug-of-war); config.xml writes go through
    the generic root helper container in `fluid.replication.continuous`.
    """
    config_dir = home / "config"

    def needs_repair() -> bool:
        if not home.is_dir():
            return True
        for root, dirs, files in os.walk(home):
            root_path = Path(root)
            if root_path == config_dir:
                dirs[:] = []
                files[:] = []
                continue
            dirs[:] = [d for d in dirs if root_path / d != config_dir]
            for name in dirs:
                st = os.lstat(root_path / name)
                if (st.st_uid, st.st_gid) != (uid, gid) or (st.st_mode & 0o770) != 0o770:
                    return True
            for name in files:
                st = os.lstat(root_path / name)
                if (st.st_uid, st.st_gid) != (uid, gid) or (st.st_mode & 0o660) != 0o660:
                    return True
        return False

    if not needs_repair():
        return
    ok, reason = _helper_exec(
        home,
        f"chown -R {uid}:{gid} /data "
        "&& find /data -path /data/config -prune -o -type d -exec chmod 2770 {} + "
        "&& find /data -path /data/config -prune -o -type f -exec chmod 660 {} +",
    )
    if not ok or needs_repair():
        raise RuntimeError(
            f"cannot align Syncthing home {home} to {uid}:{gid}: "
            f"{reason or 'verification failed'}"
        )


def ensure_data_paths_writable(paths: list[Path], uid: int) -> None:
    """Ensure declared data_path roots are owner-rwx for the daemon UID (root only, never recursive)."""
    for path in paths:
        try:
            st = path.stat()
        except OSError as exc:
            raise RuntimeError(f"cannot stat declared data_path {path} for syncthing uid {uid}: {exc}") from exc
        if (st.st_mode & 0o700) != 0o700:
            ok, reason = _helper_exec(path, "chmod u+rwx /data")
            if not ok:
                raise RuntimeError(f"cannot make data_path {path} owner-writable: {reason}")
            st = path.stat()
        if st.st_uid != uid or (st.st_mode & 0o700) != 0o700:
            raise RuntimeError(
                f"data_path {path} (owner {st.st_uid}:{st.st_gid}, "
                f"mode {oct(st.st_mode & 0o777)}) is not writable by Syncthing uid {uid}; "
                "align data_path ownership or declare a consistent owner"
            )


def desired_daemon_identity(cfg: dict) -> tuple[int, int, list[Path]]:
    """Derive daemon PUID from declared continuous data_path owners (no hardcoded UID)."""
    from fluid.replication.continuous import (
        continuous_stacks,
        desired_syncthing_identity,
        resolve_data_path,
    )

    cont = continuous_stacks(load_all_stacks(), cfg)
    required = desired_syncthing_identity(cont)
    paths = []
    for name, info in cont.items():
        try:
            path = resolve_data_path(name, info["stack"], info["replication"])
        except ValueError:
            continue
        if path.exists():
            paths.append(path)
    if required is None:
        return os.getuid(), os.getgid(), paths
    return required[0], required[1], paths


def syncthing_reachable(addr: str, timeout: float = 2.0, apikey: str = "") -> bool:
    base = addr if "://" in addr else f"http://{addr}"
    headers = {"X-API-Key": apikey} if apikey else {}
    try:
        urllib.request.urlopen(urllib.request.Request(base + "/", headers=headers), timeout=timeout)
        return True
    except Exception:
        return False


def ensure_host_keys(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    key = home / "key.pem"
    cert = home / "cert.pem"
    if key.is_file() and cert.is_file():
        return
    syncthing = shutil.which("syncthing")
    if not syncthing:
        # Docker image generates keys on first start into the bind-mounted home
        _log("info", "syncthing keys absent — will be generated by container on first start")
        return
    _log("step", "syncthing generate home=%s", home)
    subprocess.run(
        [syncthing, "generate", f"--home={home}"],
        check=False,
        capture_output=True,
        text=True,
    )


def start_host_syncthing(home: Path, gui: str) -> bool:
    syncthing = shutil.which("syncthing")
    if not syncthing:
        return False
    # Prefer user systemd if present
    if shutil.which("systemctl"):
        r = subprocess.run(
            ["systemctl", "--user", "is-enabled", "syncthing.service"],
            check=False,
            capture_output=True,
            text=True,
        )
        if r.returncode == 0:
            subprocess.run(
                ["systemctl", "--user", "start", "syncthing.service"],
                check=False,
                capture_output=True,
                text=True,
            )
            return True
    # No unit — leave host binary unused; docker path preferred for Fluid
    _log(
        "info",
        "host syncthing found but no syncthing.service — using Docker compose sidecar",
    )
    return False


def start_docker_syncthing(home: Path, *, root: Path, gui: str, cfg: dict | None = None) -> bool:
    if shutil.which("docker") is None:
        _log("error", "docker not available — cannot start fluid-syncthing")
        return False
    compose = COMPOSE_DIR / "compose.yaml"
    if not compose.is_file():
        _log("error", "missing %s", compose)
        return False
    home.mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["FLUID_SYNCTHING_HOME"] = str(home)
    env["FLUID_DATA_ROOT"] = str(root)
    env["STGUIADDRESS"] = gui if "://" not in gui else gui.split("://", 1)[-1]
    env["HOME"] = str(Path.home())
    puid, _data_gid, paths = desired_daemon_identity(cfg or load_jsonc(ROOT / "assets" / "fluid.jsonc"))
    # Data owner UID for writes; host GID + UMASK=0002 keep the shared home writable by the host.
    pgid = os.getgid()
    ensure_data_paths_writable(paths, puid)
    ensure_syncthing_home_access(home, puid, pgid)
    env["PUID"] = str(puid)
    env["PGID"] = str(pgid)
    env["UMASK"] = "0002"
    _log("step", "docker compose up fluid-syncthing home=%s data_root=%s puid=%s pgid=%s", home, root, puid, pgid)
    r = subprocess.run(
        ["docker", "compose", "-p", "fluid-syncthing", "-f", str(compose), "up", "-d"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(COMPOSE_DIR),
    )
    if r.returncode != 0:
        _log(
            "error",
            "fluid-syncthing compose up failed: %s",
            (r.stderr or r.stdout or "").strip()[-400:],
        )
        return False
    return True


def wait_gui(addr: str, seconds: float = 25.0, apikey: str = "") -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if syncthing_reachable(addr, apikey=apikey):
            return True
        time.sleep(1.0)
    return False


def ensure(*, force_docker: bool = False) -> int:
    # load_all_stacks imported at module level

    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    stacks = load_all_stacks()
    if not continuous_needed(stacks):
        print(json.dumps({"ok": True, "skipped": True, "reason": "no continuous stacks"}))
        return 0

    home = config_home(cfg)
    gui = gui_addr(cfg)
    droot = data_root(cfg)
    ensure_host_keys(home)

    # Keep the local GUI API key usable and every configured folder marker present,
    # even if the continuous apply timer is late or config.xml was rewritten with an empty key.
    from fluid.replication.continuous import (
        active_config_path,
        config_apikey,
        continuous_stacks,
        ensure_apikey,
        ensure_folder_markers,
        syncthing_daemon_uid,
    )

    puid, _data_gid, paths = desired_daemon_identity(cfg)
    ensure_data_paths_writable(paths, puid)

    ensure_apikey(active_config_path(home))
    apikey = config_apikey(home) or ""
    ensure_folder_markers(continuous_stacks(load_all_stacks(), cfg), cfg, home)

    live_uid = syncthing_daemon_uid()
    if live_uid is not None and live_uid != puid:
        _log(
            "step",
            "syncthing daemon uid=%s differs from data_path owner uid=%s — realigning",
            live_uid,
            puid,
        )
        started = start_docker_syncthing(home, root=droot, gui=gui, cfg=cfg)
        up = wait_gui(gui, apikey=apikey) if started else False
        print(json.dumps({"ok": up, "realigned": True, "puid": puid, "gui": gui, "home": str(home)}, indent=2))
        return 0 if up else 1

    if syncthing_reachable(gui, apikey=apikey):
        print(json.dumps({"ok": True, "already_up": True, "gui": gui, "home": str(home)}))
        return 0

    started = False
    mode = "docker"
    if not force_docker:
        started = start_host_syncthing(home, gui)
        if started:
            mode = "host"
    if not started:
        started = start_docker_syncthing(home, root=droot, gui=gui, cfg=cfg)
        mode = "docker"

    if started and mode == "host" and puid != os.getuid():
        _log(
            "error",
            "host syncthing uid=%s cannot write data_path owner uid=%s; "
            "use --force-docker or align data_path ownership",
            os.getuid(),
            puid,
        )
        return 1

    if not started:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "could not start Syncthing (no host unit / docker failed)",
                    "home": str(home),
                    "hint": "install syncthing or ensure docker works; see deploy-on-infra.md",
                }
            )
        )
        return 1

    up = wait_gui(gui, apikey=apikey)
    out = {
        "ok": up,
        "mode": mode,
        "gui": gui,
        "home": str(home),
        "reachable": up,
    }
    if not up:
        out["warning"] = "started but GUI not reachable yet — continuous apply still wrote config"
    print(json.dumps(out, indent=2))
    return 0 if up or started else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="ensure-syncthing.py")
    ap.add_argument(
        "--force-docker",
        action="store_true",
        help="Skip host syncthing.service; use compose sidecar",
    )
    args = ap.parse_args()
    if fluidlog:
        fluidlog.session_start("ensure-syncthing.py", sys.argv[1:])
    try:
        rc = ensure(force_docker=args.force_docker)
    except RuntimeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        if fluidlog:
            fluidlog.session_end(1)
        return 1
    if fluidlog:
        fluidlog.session_end(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
