"""Host identity, Docker Compose lifecycle, and stack health checks."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, NoReturn

from fluid.core import logging as fluidlog
from fluid.core.db_provision import ensure_mongo_db, ensure_postgres_db
from fluid.core.paths import (
    ROOT,
    expand_path,
    load_all_stacks,
    load_fluid_config,
    load_infras,
    load_root_env,
)


def current_infra() -> str:
    """Resolve node identity to a declared key in assets/infras.json (fail closed).

    Order: FLUID_IDENTITY > Tailscale Self (DNSName, TailscaleIPs, HostName) > hostname.
    Never returns an unknown identity: a short OS hostname that differs from its
    infra key (e.g. `node-short` vs `node-a`) would compare unequal to
    lease holders and trigger zombie compose stops.
    """
    infras = (load_infras().get("infras") or {})
    declared = sorted(infras)

    def _fail(candidate: str) -> NoReturn:
        keys = ", ".join(declared) if declared else "none declared"
        raise RuntimeError(
            f"cannot resolve a known Fluid identity (got '{candidate}'); "
            f"set FLUID_IDENTITY to a key declared in assets/infras.json ({keys})"
        )

    def _match_name(candidate: str) -> str | None:
        c = candidate.strip().rstrip(".").lower()
        if not c:
            return None
        for name, meta in infras.items():
            m = meta if isinstance(meta, dict) else {}
            fields = (name, str(m.get("hostname") or ""), str(m.get("magicdns") or ""))
            if any(c == f.strip().rstrip(".").lower() for f in fields if f):
                return name
        return None

    env_identity = (os.environ.get("FLUID_IDENTITY") or "").strip()
    if env_identity:
        if env_identity in infras:
            return env_identity
        _fail(env_identity)

    if shutil.which("tailscale"):
        r = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            try:
                import json

                st = json.loads(r.stdout)
                self_node = st.get("Self") or {}
                dns_name = (self_node.get("DNSName") or "").strip()
                host_name = (self_node.get("HostName") or "").strip()
                ips = set(self_node.get("TailscaleIPs") or [])
                for name, meta in infras.items():
                    m = meta if isinstance(meta, dict) else {}
                    if dns_name and (m.get("magicdns") or "").rstrip(".").lower() == dns_name.rstrip(".").lower():
                        return name
                    if ips and ips.intersection(m.get("tailscale_ips") or []):
                        return name
                for candidate in (dns_name, host_name):
                    matched = _match_name(candidate)
                    if matched:
                        return matched
            except Exception:
                pass

    hn = socket.gethostname()
    for candidate in (hn, hn.split(".")[0]):
        matched = _match_name(candidate)
        if matched:
            return matched

    if os.environ.get("TERMUX_VERSION") or Path("/data/data/com.termux/files/usr").is_dir():
        android_nodes = [
            name
            for name, meta in infras.items()
            if isinstance(meta, dict) and (meta.get("os") or "").lower() == "android"
        ]
        if len(android_nodes) == 1:
            return android_nodes[0]

    return _fail(hn.split(".")[0])


def tailnet_ip_for(infra: str) -> str:
    if os.environ.get("TAILNET_IP"):
        return os.environ["TAILNET_IP"].strip()
    infras = load_infras().get("infras") or {}
    ips = (infras.get(infra) or {}).get("tailscale_ips") or []
    if ips:
        return str(ips[0])
    if shutil.which("tailscale"):
        r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, check=False)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip().splitlines()[0]
    return ""


def tailscale_ready() -> int:
    if not shutil.which("tailscale"):
        print("FAIL: tailscale CLI not found")
        return 1
    r = subprocess.run(["tailscale", "status"], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        print("FAIL: tailscale not ready")
        return 1
    ip = tailnet_ip_for(current_infra())
    print(f"OK: tailscale ready ({current_infra()} {ip})")
    try:
        socket.getaddrinfo("registry-1.docker.io", 443, type=socket.SOCK_STREAM)
        print("OK: host DNS resolver working")
    except OSError as exc:
        print(f"FAIL: host DNS resolver broken ({exc})")
        return 1
    return 0


def api_port() -> int:
    cfg = load_fluid_config()
    return int(os.environ.get("FLUID_LISTEN_PORT") or (cfg.get("api") or {}).get("listen_port") or 7676)


def stack_meta(stack: str) -> dict[str, Any]:
    stacks = (load_all_stacks().get("stacks") or {})
    if stack not in stacks:
        raise KeyError(f"unknown stack: {stack}")
    return dict(stacks[stack])


def stack_order() -> list[str]:
    data = load_all_stacks()
    order = list(data.get("order") or [])
    for k in (data.get("stacks") or {}):
        if k not in order:
            order.append(k)
    return order


def stack_compose_paths(stack: str) -> tuple[Path, str, str]:
    st = stack_meta(stack)
    raw_dir = str(st.get("compose_dir") or f"assets/compose/{stack}")
    if raw_dir.startswith(("$", "~", "/")):
        cdir = expand_path(raw_dir)
    else:
        cdir = ROOT / raw_dir
    cfile = str(st.get("compose_file") or "compose.yaml")
    proj = str(st.get("project_name") or f"fluid-{stack}")
    return cdir, cfile, proj


def require_carrier(stack: str, infra: str) -> None:
    st = stack_meta(stack)
    carriers = list(st.get("carriers") or [])
    if carriers and infra not in carriers:
        raise PermissionError(f"infra '{infra}' is not a carrier for stack '{stack}' (carriers: {carriers})")


def compose_up(stack: str) -> int:
    load_root_env()
    cdir, cfile, proj = stack_compose_paths(stack)
    fluidlog.step("compose up stack=%s project=%s", stack, proj)
    if not cdir.is_dir():
        msg = f"missing compose_dir: {cdir}"
        print(msg)
        fluidlog.fail(msg, rc=1)
        return 1
    if not shutil.which("docker"):
        print("docker not available")
        fluidlog.fail("docker not available", rc=1)
        return 1

    # Ensure shared proxy network exists
    net = subprocess.run(["docker", "network", "inspect", "proxy"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if net.returncode != 0:
        subprocess.run(["docker", "network", "create", "proxy"], check=False)

    infra = current_infra()
    tip = tailnet_ip_for(infra)
    try:
        ensure_postgres_db(stack, cdir)
        ensure_mongo_db(stack, cdir)
    except Exception as exc:
        print(f"FAIL: {exc}")
        fluidlog.fail(str(exc), rc=1)
        return 1

    env = dict(os.environ)
    env["TAILNET_IP"] = tip
    cmd = ["docker", "compose", "-p", proj, "-f", cfile, "up", "-d", "--remove-orphans"]
    if stack == "fluid":
        env["FLUID_IDENTITY"] = infra
        env["FLUID_ASSETS_DIR"] = str(ROOT / "assets")
        env["FLUID_ROOT"] = str(ROOT)
        env["HOSTNAME"] = socket.gethostname().split(".")[0]
        cmd.append("--build")

    r = subprocess.run(cmd, cwd=str(cdir), env=env, check=False)
    if r.returncode != 0:
        fluidlog.fail(f"compose up failed stack={stack}", rc=r.returncode)
        return r.returncode
    fluidlog.info("compose up ok stack=%s", stack)
    return 0


def compose_down(stack: str) -> int:
    cdir, cfile, proj = stack_compose_paths(stack)
    fluidlog.step("compose down stack=%s project=%s", stack, proj)
    if not cdir.is_dir() or not shutil.which("docker"):
        return 0
    env = dict(os.environ)
    env["TAILNET_IP"] = tailnet_ip_for(current_infra())
    r = subprocess.run(
        ["docker", "compose", "-p", proj, "-f", cfile, "down"],
        cwd=str(cdir),
        env=env,
        check=False,
    )
    if r.returncode != 0:
        fluidlog.fail(f"compose down failed stack={stack}", rc=r.returncode)
        return r.returncode
    fluidlog.info("compose down ok stack=%s", stack)
    return 0


def running_compose_projects() -> set[str] | None:
    """Return set of running compose project names via a single `docker ps` call."""
    if not shutil.which("docker"):
        return None
    r = subprocess.run(
        ["docker", "ps", "--format", '{{.Label "com.docker.compose.project"}}'],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        return None
    return {ln.strip() for ln in r.stdout.splitlines() if ln.strip()}


def compose_is_up(stack: str, running_projects: set[str] | None = None) -> bool:
    cdir, cfile, proj = stack_compose_paths(stack)
    if running_projects is not None:
        return proj in running_projects
    if not cdir.is_dir() or not shutil.which("docker"):
        return False
    env = dict(os.environ)
    env["TAILNET_IP"] = tailnet_ip_for(current_infra())
    r = subprocess.run(
        ["docker", "compose", "-p", proj, "-f", cfile, "ps", "-q", "--status", "running"],
        cwd=str(cdir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return r.returncode == 0 and bool(r.stdout.strip())


def _tcp_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_stack(stack: str, *, wait_sec: float = 0.0) -> int:
    st = stack_meta(stack)
    health = st.get("health") or {}
    htype = str(health.get("type") or "docker")
    infra = current_infra()
    deadline = time.monotonic() + max(0.0, float(wait_sec))

    if htype == "tcp":
        port = int(health["port"])
        host = str(health.get("host") or "127.0.0.1")
        tip = tailnet_ip_for(infra)
        candidates = [tip or "127.0.0.1"] if host == "TAILNET_IP" else ([host, tip] if tip and tip != host else [host])
        while True:
            for h in candidates:
                if _tcp_open(h, port):
                    suffix = f" ({h})" if h != "127.0.0.1" else ""
                    print(f"OK: {stack} tcp/{port}{suffix}")
                    return 0
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        print(f"FAIL: {stack} tcp/{port} closed")
        return 1

    if htype == "http":
        url = str(health["url"])
        while True:
            try:
                with urllib.request.urlopen(url, timeout=3.0) as resp:
                    if 200 <= resp.status < 400:
                        print(f"OK: {stack} http {resp.status}")
                        return 0
            except Exception:
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        print(f"FAIL: {stack} http unreachable ({url})")
        return 1

    container = str(health.get("container") or stack)
    while True:
        r = subprocess.run(
            ["docker", "ps", "--filter", f"name=^{container}$", "--format", "{{.Names}}\t{{.Status}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        out = r.stdout.strip()
        if out:
            print(out)
            print(f"OK: {stack} running")
            return 0
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    print(f"FAIL: {stack} not running ({container})")
    return 1


def check_all() -> int:
    rc = 0
    data = load_all_stacks()
    internal_order = list(data.get("order") or [])
    for stack in internal_order:
        if check_stack(stack) != 0:
            rc = 1
    return rc
