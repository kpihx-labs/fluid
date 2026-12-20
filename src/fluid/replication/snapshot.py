"""Push stack volume snapshots to the K successor window via Tailscale/rsync."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from fluid.core import logging as fluidlog
from fluid.core.compose import compose_is_up, current_infra, stack_meta
from fluid.core.paths import expand_path, load_fluid_config, load_infras
from fluid.ops.window import replication_of, successors_of


def _is_linux(infras: dict, peer: str) -> bool:
    osname = str((infras.get(peer) or {}).get("os") or "linux").lower()
    return osname not in ("android", "ios", "termux")


def _peer_ssh_host(infras: dict, peer: str) -> str:
    meta = infras.get(peer) or {}
    return str(meta.get("ssh_host") or meta.get("magicdns") or (meta.get("tailscale_ips") or [peer])[0])


def _discover_volumes(project: str, st: dict) -> list[str]:
    if not shutil.which("docker"):
        return []
    r = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"],
        capture_output=True,
        text=True,
        check=False,
    )
    vols = [v.strip() for v in r.stdout.splitlines() if v.strip()]
    if not vols:
        r2 = subprocess.run(["docker", "volume", "ls", "-q"], capture_output=True, text=True, check=False)
        vols = [v.strip() for v in r2.stdout.splitlines() if v.strip().startswith(f"{project}_")]
    if not vols:
        rep = st.get("replication") or {}
        for key in ("volumes", "volume_names", "data_volumes"):
            if isinstance(rep.get(key), list):
                vols.extend(str(x) for x in rep[key])
        bs = st.get("backup_spec") or {}
        if bs.get("method") == "docker-volume":
            vols.extend(str(x) for x in (bs.get("volume_names") or []))
    return vols


def _tar_volume(vol: str, dest_tar: Path) -> bool:
    r = subprocess.run(
        ["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", vol],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0 or not r.stdout.strip():
        return False
    mp = Path(r.stdout.strip())
    if os.access(mp, os.R_OK | os.X_OK):
        res = subprocess.run(["tar", "-C", str(mp), "-czf", str(dest_tar), "."], check=False)
        return res.returncode == 0
    with dest_tar.open("wb") as out:
        res = subprocess.run(
            ["docker", "run", "--rm", "-v", f"{vol}:/src:ro", "alpine:latest", "tar", "-C", "/src", "-czf", "-", "."],
            stdout=out,
            stderr=subprocess.PIPE,
            check=False,
        )
        return res.returncode == 0


def snapshot_push(stack: str, dry_run: bool = False) -> int:
    fluidlog.step("snapshot-push stack=%s dry=%s", stack, dry_run)
    cfg = load_fluid_config()
    st = stack_meta(stack)
    identity = current_infra()
    k = int(os.environ.get("FLUID_SUCCESSOR_WINDOW_K") or (cfg.get("sync") or {}).get("successor_window_k") or 1)

    snap_root_raw = os.environ.get("FLUID_SNAPSHOT_ROOT") or (cfg.get("snapshot") or {}).get("root")
    if not snap_root_raw:
        print("FAIL: snapshot.root missing in fluid.jsonc", file=sys.stderr)
        return 1
    snap_root = expand_path(str(snap_root_raw))
    snap_root.mkdir(parents=True, exist_ok=True)

    placement = str(st.get("placement") or "single-writer")
    if placement == "replicated":
        print(f"skip {stack}: replicated (no snapshot push)")
        return 0
    if not compose_is_up(stack):
        print(f"skip {stack}: not running locally on {identity}")
        return 0

    rep = replication_of(st, cfg)
    mode = rep.get("mode")
    if mode in ("native", "continuous"):
        print(f"skip {stack}: replication.mode={mode}")
        return 0

    keep = int(rep.get("keep") or (cfg.get("snapshot") or {}).get("keep") or 2)
    carriers = list(st.get("carriers") or [])
    infras = load_infras().get("infras") or {}

    window = successors_of(carriers, identity, k)
    dests = [p for p in window if _is_linux(infras, p)]
    if not dests:
        dests = [c for c in carriers if c != identity and _is_linux(infras, c)]
    if not dests:
        print(f"skip {stack}: no Linux snapshot targets for {identity} (K={k})")
        return 0

    project = str(st.get("project_name") or f"fluid-{stack}")
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    stack_dir = snap_root / stack / identity
    partial_dir = stack_dir / f"{ts}.partial"
    final_dir = stack_dir / ts
    partial_dir.mkdir(parents=True, exist_ok=True)

    print(f"snapshot {stack}@{identity} → {dests} keep={keep}")
    vols = _discover_volumes(project, st)
    for v in vols:
        if dry_run:
            print(f"DRY tar volume {v} → {partial_dir / f'{v}.tar.gz'}")
            continue
        if not _tar_volume(v, partial_dir / f"{v}.tar.gz"):
            fluidlog.warning("snapshot volume skipped/failed stack=%s vol=%s", stack, v)

    if dry_run:
        shutil.rmtree(partial_dir, ignore_errors=True)
        return 0

    partial_dir.rename(final_dir)
    # Rotate local snapshots
    snaps = sorted([p for p in stack_dir.iterdir() if p.is_dir() and not p.name.endswith(".partial")], reverse=True)
    for old in snaps[keep:]:
        shutil.rmtree(old, ignore_errors=True)

    if not shutil.which("rsync"):
        print("warn: rsync not installed — local snapshot kept only", file=sys.stderr)
        return 0

    fluid_key = Path.home() / ".ssh" / "id_ed25519_fluid"
    ssh_cmd = (
        f"ssh -i {fluid_key} -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10"
        if fluid_key.is_file()
        else "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10"
    )

    failed_peers: list[str] = []
    for peer in dests:
        host = _peer_ssh_host(infras, peer)
        remote_dir = f"~/.local/share/fluid/snapshots/{stack}/{identity}/"
        r = subprocess.run(
            [
                "rsync",
                "-az",
                "--delete",
                "-e",
                ssh_cmd,
                "--rsync-path",
                f"mkdir -p {remote_dir} && rsync",
                f"{stack_dir}/",
                f"{host}:{remote_dir}",
            ],
            check=False,
        )
        if r.returncode != 0:
            failed_peers.append(f"{peer}(rc={r.returncode})")
            fluidlog.error("snapshot rsync failed stack=%s peer=%s rc=%s", stack, peer, r.returncode)

    if failed_peers:
        try:
            from fluid.core import notify as fluid_notify

            fluid_notify.send_event(
                title=f"Snapshot push failed: {stack}",
                body=f"rsync from {identity} failed for: {', '.join(failed_peers)}",
                severity="error",
                infra=identity,
                op="snapshot.push",
            )
        except Exception:
            pass
        return 1

    fluidlog.info("snapshot ok stack=%s dests=%s", stack, ",".join(dests))
    return 0
