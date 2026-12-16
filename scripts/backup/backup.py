#!/usr/bin/env python3
"""Fluid backup — driven by stacks.jsonc backup/backup_spec + fluid.jsonc backup.*."""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, SCRIPTS, ensure_import_path  # noqa: E402

ensure_import_path()


import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import fluid_logging as fluidlog

ENV_FILE = ROOT / ".env"


def load_jsonc(path: Path) -> dict:
    text = re.sub(r"(?m)^[ \t]*//.*\n", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def load_dotenv(path: Path = ENV_FILE) -> None:
    """Load KEY=VAL from assets/.env into os.environ (no override of existing)."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = val


def expand(s: str) -> str:
    return os.path.expandvars(os.path.expanduser(str(s)))


def cfg_backup(cfg: dict) -> dict:
    b = cfg.get("backup") or {}
    if not b:
        raise SystemExit("fluid.jsonc missing backup section")
    return b


def backup_stacks(stacks: dict) -> list[tuple[str, dict, dict]]:
    out: list[tuple[str, dict, dict]] = []
    order = stacks.get("order") or list((stacks.get("stacks") or {}).keys())
    for name in order:
        st = (stacks.get("stacks") or {}).get(name) or {}
        if st.get("backup") is not True:
            continue
        spec = st.get("backup_spec") or {}
        if not spec.get("method"):
            raise SystemExit(f"{name}: backup=true requires backup_spec.method")
        out.append((name, st, spec))
    return out


def vol_mount(name: str) -> Path | None:
    try:
        r = subprocess.run(
            ["docker", "volume", "inspect", name, "--format", "{{.Mountpoint}}"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    if r.returncode != 0:
        return None
    p = r.stdout.strip()
    return Path(p) if p else None


def first_volume(names: list[str]) -> tuple[str, Path]:
    for n in names:
        mp = vol_mount(n)
        if mp and mp.is_dir():
            return n, mp
    raise FileNotFoundError(f"no docker volume among {names}")


def rotate_keep(dest: Path, prefix: str, keep: int) -> None:
    files = sorted(dest.glob(f"{prefix}_*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink(missing_ok=True)


def maybe_encrypt(archive: Path, bcfg: dict) -> Path:
    gpg = bcfg.get("gpg") or {}
    if not gpg.get("enabled"):
        return archive
    fluidlog.step("backup encrypt archive=%s (passphrase never logged)", archive.name)
    passphrase = (os.environ.get("FLUID_VAULT_PASSPHRASE") or "").strip()
    if not passphrase:
        fluidlog.error("backup.gpg.enabled but FLUID_VAULT_PASSPHRASE empty")
        raise SystemExit(
            "backup.gpg.enabled=true but FLUID_VAULT_PASSPHRASE is empty — "
            "set it in assets/.env (or run: fluid.sh deploy to be prompted)"
        )
    gpg_bin = bcfg.get("gpg_bin") or "gpg"
    out = Path(str(archive) + ".gpg")
    # Passphrase only on argv to gpg — never pass that argv through fluidlog.
    subprocess.run(
        [
            gpg_bin,
            "--batch",
            "--yes",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            passphrase,
            "-c",
            "-o",
            str(out),
            str(archive),
        ],
        check=True,
    )
    archive.unlink(missing_ok=True)
    fluidlog.info("backup encrypt ok → %s", out.name)
    return out


def maybe_rclone(archive: Path, bcfg: dict, subdir: str) -> None:
    rc = bcfg.get("rclone") or {}
    if not rc.get("enabled"):
        return
    conf = expand(rc.get("config") or "")
    remote = rc.get("remote") or ""
    if not conf or not Path(conf).is_file() or not remote:
        print("warn: rclone enabled but config/remote incomplete — skip upload")
        fluidlog.warning("rclone enabled but config/remote incomplete — skip")
        return
    dest = f"{remote.rstrip('/')}/{subdir.strip('/')}/"
    fluidlog.step("backup rclone upload archive=%s dest=%s", archive.name, dest)
    subprocess.run(
        ["rclone", "--config", conf, "copy", str(archive), dest, "--stats-one-line"],
        check=False,
    )


def tar_dir(src: Path, archive: Path) -> None:
    with tarfile.open(archive, "w:gz") as tf:
        tf.add(src, arcname=".")


def tar_docker_volume(vol: str, archive: Path) -> None:
    with archive.open("wb") as out:
        r = subprocess.run(
            ["docker", "run", "--rm", "-v", f"{vol}:/src:ro", "alpine:latest", "tar", "-C", "/src", "-czf", "-", "."],
            stdout=out,
            stderr=subprocess.PIPE,
            check=False,
        )
        if r.returncode != 0:
            raise RuntimeError(f"docker volume tar failed for {vol}: {r.stderr.decode(errors='replace').strip()}")


def backup_sqlite_volume(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    vol, mp = first_volume(list(spec.get("volume_names") or []))
    archive = dest / f"{name}_{stamp}.tar.gz"
    if not os.access(mp, os.R_OK | os.X_OK):
        tar_docker_volume(vol, archive)
    else:
        tmp = Path(tempfile.mkdtemp(prefix=f"fluid-bak-{name}-"))
        try:
            sqlite_db = spec.get("sqlite_db") or "db.sqlite3"
            db = mp / sqlite_db
            sqlite3_bin = bcfg.get("sqlite3_bin") or "sqlite3"
            if shutil.which(sqlite3_bin) and db.is_file():
                subprocess.run(
                    [sqlite3_bin, str(db), f".backup '{tmp / sqlite_db}'"],
                    check=True,
                )
            else:
                for item in mp.iterdir():
                    target = tmp / item.name
                    if item.is_dir():
                        shutil.copytree(item, target, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, target)
            for rel in spec.get("extra_files") or []:
                src = mp / rel
                if src.is_file():
                    shutil.copy2(src, tmp / Path(rel).name)
            for rel in spec.get("extra_dirs") or []:
                src = mp / rel
                if src.is_dir():
                    shutil.copytree(src, tmp / Path(rel).name, dirs_exist_ok=True)
            tar_dir(tmp, archive)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    maybe_rclone(archive, bcfg, spec.get("rclone_subdir") or name)
    return archive


def backup_pg_dump(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    container = spec.get("container") or name
    user = spec.get("pg_user") or "fluid"
    archive = dest / f"{name}_{stamp}.sql.gz"
    with archive.open("wb") as out:
        dump = subprocess.Popen(
            ["docker", "exec", container, "pg_dumpall", "-U", user],
            stdout=subprocess.PIPE,
        )
        assert dump.stdout is not None
        gz = subprocess.Popen(["gzip", "-c"], stdin=dump.stdout, stdout=out)
        dump.stdout.close()
        if gz.wait() != 0 or dump.wait() != 0:
            raise RuntimeError(f"{name}: pg_dumpall failed")
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    maybe_rclone(archive, bcfg, spec.get("rclone_subdir") or name)
    return archive


def backup_docker_volume(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    vol, mp = first_volume(list(spec.get("volume_names") or []))
    archive = dest / f"{name}_{stamp}.tar.gz"
    if not os.access(mp, os.R_OK | os.X_OK):
        tar_docker_volume(vol, archive)
    else:
        tar_dir(mp, archive)
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    maybe_rclone(archive, bcfg, spec.get("rclone_subdir") or name)
    return archive


def backup_paths(name: str, st: dict, spec: dict, dest: Path, stamp: str, bcfg: dict) -> Path:
    base_mode = spec.get("base") or "absolute"
    if base_mode == "compose_dir":
        base = Path(expand(st.get("compose_dir") or ""))
    else:
        base = Path(expand(spec.get("base_path") or "."))
    paths = list(spec.get("paths") or [])
    if not paths:
        raise ValueError(f"{name}: backup_spec.paths required")
    tmp = Path(tempfile.mkdtemp(prefix=f"fluid-bak-{name}-"))
    try:
        for rel in paths:
            src = base / rel
            if not src.exists():
                continue
            dst = tmp / Path(rel).name
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
        archive = dest / f"{name}_{stamp}.tar.gz"
        tar_dir(tmp, archive)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if spec.get("encrypt"):
        archive = maybe_encrypt(archive, bcfg)
    maybe_rclone(archive, bcfg, spec.get("rclone_subdir") or name)
    return archive


METHODS = {
    "sqlite-volume": backup_sqlite_volume,
    "pg-dump": backup_pg_dump,
    "docker-volume": backup_docker_volume,
    "paths": backup_paths,
}


def run_backup(target: str) -> int:
    load_dotenv()
    fluidlog.step("backup run target=%s", target)
    fluidlog.debug("config: loaded stacks.jsonc + fluid.jsonc (secrets from .env, not logged)")
    from paths import load_all_stacks

    stacks = load_all_stacks()
    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    bcfg = cfg_backup(cfg)
    if "enabled" not in bcfg:
        raise SystemExit("FAIL: fluid.jsonc backup.enabled required")
    if not bcfg.get("enabled") and target != "force":
        print("backup.enabled=false in fluid.jsonc — skip (use: fluid.sh backup force)")
        fluidlog.notice("backup skipped: enabled=false (use force)")
        return 0
    if not bcfg.get("dir"):
        raise SystemExit("FAIL: fluid.jsonc backup.dir required (no invented default)")
    if "keep" not in bcfg:
        raise SystemExit("FAIL: fluid.jsonc backup.keep required (no invented default)")
    if "interval_sec" not in bcfg:
        raise SystemExit("FAIL: fluid.jsonc backup.interval_sec required")
    dest = Path(expand(str(bcfg["dir"])))
    dest.mkdir(parents=True, exist_ok=True)
    keep = int(bcfg["keep"])
    if keep < 1:
        raise SystemExit("FAIL: fluid.jsonc backup.keep must be >= 1")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    selected = backup_stacks(stacks)
    if target not in ("all", "force", ""):
        selected = [(n, st, sp) for n, st, sp in selected if n == target]
        if not selected:
            print(f"no backupable stack matching {target!r} (backup=true?)", file=sys.stderr)
            fluidlog.error("no backupable stack matching %r", target)
            return 2
    rc = 0
    for name, st, spec in selected:
        method = spec.get("method")
        fn = METHODS.get(method)
        if not fn:
            print(f"{name}: unknown method {method!r}", file=sys.stderr)
            fluidlog.error("%s: unknown backup method %r", name, method)
            rc = 1
            continue
        fluidlog.step("backup stack=%s method=%s", name, method)
        try:
            archive = fn(name, st, spec, dest, stamp, bcfg)
            rotate_keep(dest, name, keep)
            print(f"OK {name} -> {archive}")
            fluidlog.info("backup ok stack=%s archive=%s", name, archive.name)
        except Exception as e:
            print(f"FAIL {name}: {e}", file=sys.stderr)
            fluidlog.fail(f"backup stack={name}: {e}", rc=1)
            rc = 1
    fluidlog.notice("backup run done target=%s rc=%s", target, rc)
    return rc


def install_schedule() -> int:
    """Redirect to setup.py — sole installer for all timers including backup."""
    print(
        "NOTE: backup schedule → setup.py (sole installer for timers + Syncthing)",
        file=sys.stderr,
    )
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ops" / "setup.py"), "install"],
        check=False,
    )
    return r.returncode


def main() -> int:
    ap = argparse.ArgumentParser(prog="backup.py")
    ap.add_argument(
        "action",
        nargs="?",
        default="all",
        help="all | <stack> | schedule | force",
    )
    args = ap.parse_args()
    fluidlog.session_start("backup.py", [args.action])
    try:
        if args.action == "schedule":
            fluidlog.step("backup install schedule")
            rc = install_schedule()
        else:
            rc = run_backup(args.action)
    except Exception as exc:  # noqa: BLE001
        fluidlog.fail(f"unhandled: {exc}", rc=1)
        fluidlog.session_end(1)
        raise
    fluidlog.session_end(rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
