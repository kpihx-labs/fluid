"""External app-bundle replication (push on deploy + SHA-256 pull reconciliation).

Replicates deployment manifests (`docker-compose.yml`, `.env`, config files) under
`~/.config/fluid/apps/<stack>/` to the K successors over Tailscale HTTP so standby
carriers can adopt external stacks with zero manual copy and zero idle RAM.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fluid.core import logging as fluidlog
from fluid.core.paths import (
    expand_path,
    load_all_stacks,
    load_fluid_config,
    load_infras,
    load_root_env,
)
from fluid.core.peer_url import peer_host_candidates
from fluid.ops.window import in_successor_window, successor_window_k, successors_of

BUNDLE_UPLOAD_PATH = "/api/v1/app-bundle/upload"
BUNDLE_LIST_PATH = "/api/v1/app-bundles"
BUNDLE_DOWNLOAD_PREFIX = "/api/v1/app-bundle/"

BUNDLE_MAX_BYTES = int(os.environ.get("FLUID_BUNDLE_MAX_BYTES") or 16 * 1024 * 1024)
BUNDLE_MAX_DEPTH = 3
_SAFE_STACK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", "data", "tmp"})
_SKIP_SUFFIXES = (".partial", ".tmp", ".bak", ".swp")

_RECONCILE_LOCK = threading.Lock()
_LAST_RECONCILE_MONO: float = 0.0
_RECONCILE_MIN_INTERVAL_SEC = 60.0


def apps_root() -> Path:
    """Resolve the local external app bundles directory (host or container)."""
    env_root = (os.environ.get("FLUID_APPS_ROOT") or "").strip()
    if env_root:
        return expand_path(env_root)
    ext_env = (os.environ.get("FLUID_EXTERNAL_STACKS") or "").strip()
    if ext_env:
        return expand_path(ext_env).parent / "apps"
    if Path("/config-ext").is_dir():
        return Path("/config-ext/apps")
    return Path.home() / ".config" / "fluid" / "apps"


def is_safe_stack_name(name: str) -> bool:
    return bool(name and _SAFE_STACK_RE.match(name))


def collect_bundle_files(app_dir: Path) -> list[tuple[str, Path]]:
    """Return sorted (posix_rel_path, abs_path) pairs eligible for bundle replication."""
    if not app_dir.is_dir():
        return []
    root_resolved = app_dir.resolve()
    items: list[tuple[str, Path]] = []
    total_bytes = 0
    for cur_root, dirs, files in os.walk(root_resolved):
        cur_path = Path(cur_root)
        rel_dir = cur_path.relative_to(root_resolved)
        depth = len(rel_dir.parts)
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in _SKIP_DIRS and not d.startswith(".tmp-") and depth < BUNDLE_MAX_DEPTH
        )
        for fname in sorted(files):
            if fname.endswith(_SKIP_SUFFIXES) or fname == ".bundle.sha256":
                continue
            fpath = cur_path / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            try:
                resolved = fpath.resolve()
                resolved.relative_to(root_resolved)
                size = resolved.stat().st_size
            except (OSError, ValueError):
                continue
            if total_bytes + size > BUNDLE_MAX_BYTES:
                fluidlog.warning(
                    "bundle skip oversized file=%s dir=%s", fpath.name, app_dir.name
                )
                continue
            total_bytes += size
            rel_posix = resolved.relative_to(root_resolved).as_posix()
            items.append((rel_posix, resolved))
    items.sort(key=lambda pair: pair[0])
    return items


def bundle_sha256(app_dir: Path) -> str:
    """Deterministic SHA-256 over all replicated files in `app_dir` (empty if absent)."""
    files = collect_bundle_files(app_dir)
    if not files:
        return ""
    h = hashlib.sha256()
    for rel_posix, fpath in files:
        h.update(rel_posix.encode("utf-8"))
        h.update(b"\x00")
        try:
            h.update(fpath.read_bytes())
        except OSError:
            continue
        h.update(b"\x00")
    return h.hexdigest()


def _align_host_ownership(target_dir: Path, ref_dir: Path) -> None:
    """Ensure extracted bundle dirs are readable by host user (0755 + parent uid:gid when root)."""
    try:
        os.chmod(target_dir, 0o755)
    except OSError:
        pass
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    try:
        ref = ref_dir if ref_dir.exists() else target_dir.parent
        st = ref.stat()
        uid, gid = st.st_uid, st.st_gid
        if uid == 0 and gid == 0:
            return
        os.chown(target_dir, uid, gid)
        for cur_root, dirs, files in os.walk(target_dir):
            cur = Path(cur_root)
            for d in dirs:
                dp = cur / d
                try:
                    os.chmod(dp, 0o755)
                    os.chown(dp, uid, gid)
                except OSError:
                    pass
            for f in files:
                fp = cur / f
                try:
                    os.chown(fp, uid, gid)
                except OSError:
                    pass
    except OSError:
        pass


def list_local_bundles(root: Path | None = None) -> dict[str, str]:
    """Return {stack_name: sha256} for all non-empty app bundles under `root`."""
    base = root or apps_root()
    if not base.is_dir():
        return {}
    out: dict[str, str] = {}
    for entry in sorted(base.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or not is_safe_stack_name(entry.name):
            continue
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            _align_host_ownership(entry, base.parent)
        sha = bundle_sha256(entry)
        if sha:
            out[entry.name] = sha
    return out


def pack_bundle_tar_gz(app_dir: Path) -> tuple[bytes, str]:
    """Pack `app_dir` into a deterministic tar.gz archive and return (bytes, sha256)."""
    files = collect_bundle_files(app_dir)
    if not files:
        raise FileNotFoundError(f"no bundle files found in {app_dir}")
    sha = bundle_sha256(app_dir)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        for rel_posix, fpath in files:
            data = fpath.read_bytes()
            info = tarfile.TarInfo(name=rel_posix)
            info.size = len(data)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o600 if Path(rel_posix).name == ".env" else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue(), sha


def extract_bundle_tar_gz(data: bytes, dest_dir: Path) -> str:
    """Safely extract a bundle tar.gz atomically into `dest_dir` and return its SHA-256."""
    if len(data) > BUNDLE_MAX_BYTES:
        raise ValueError(f"bundle exceeds {BUNDLE_MAX_BYTES} bytes")
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{dest_dir.name}-", dir=dest_dir.parent))
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            members = tf.getmembers()
            if not members:
                raise ValueError("empty bundle archive")
            total = 0
            for m in members:
                if m.issym() or m.islnk() or m.isdev():
                    raise ValueError(f"unsupported archive member type: {m.name}")
                rel = Path(m.name)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"unsafe archive member path: {m.name}")
                target = (tmp_dir / rel).resolve()
                target.relative_to(tmp_dir.resolve())
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not m.isfile():
                    continue
                total += m.size
                if total > BUNDLE_MAX_BYTES:
                    raise ValueError(f"extracted bundle exceeds {BUNDLE_MAX_BYTES} bytes")
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(m)
                if extracted is None:
                    continue
                target.write_bytes(extracted.read())
                if target.name == ".env" or target.name.endswith(".env"):
                    os.chmod(target, 0o600)
                else:
                    os.chmod(target, 0o644)

        sha = bundle_sha256(tmp_dir)
        if not sha:
            raise ValueError("bundle archive contained no valid files")

        _align_host_ownership(tmp_dir, dest_dir.parent.parent)
        if hasattr(os, "geteuid") and os.geteuid() == 0 and dest_dir.parent.exists():
            try:
                pst = dest_dir.parent.parent.stat()
                if pst.st_uid != 0 or pst.st_gid != 0:
                    os.chmod(dest_dir.parent, 0o755)
                    os.chown(dest_dir.parent, pst.st_uid, pst.st_gid)
            except OSError:
                pass

        backup_dir: Path | None = None
        if dest_dir.exists():
            backup_dir = dest_dir.parent / f".old-{dest_dir.name}-{int(time.time() * 1000)}"
            os.replace(dest_dir, backup_dir)
        try:
            os.replace(tmp_dir, dest_dir)
        except OSError:
            if backup_dir is not None and backup_dir.exists() and not dest_dir.exists():
                os.replace(backup_dir, dest_dir)
            raise
        if backup_dir is not None:
            shutil.rmtree(backup_dir, ignore_errors=True)
        return sha
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def _auth_headers(token: str) -> dict[str, str]:
    if not token:
        return {}
    return {
        "Authorization": f"Bearer {token}",
        "X-Fluid-Token": token,
    }


def _fetch_peer_bundles_and_meta(
    bases: list[str], *, timeout: float = 3.0
) -> tuple[str | None, dict[str, str] | None, dict[str, Any] | None]:
    for base in bases:
        req = urllib.request.Request(f"{base}{BUNDLE_LIST_PATH}", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    bundles = payload.get("bundles")
                    ext_stacks = payload.get("external_stacks")
                    if isinstance(bundles, dict):
                        return (
                            base,
                            {str(k): str(v) for k, v in bundles.items()},
                            ext_stacks if isinstance(ext_stacks, dict) else None,
                        )
        except Exception:
            continue
    return None, None, None


def _fetch_peer_bundles(
    bases: list[str], *, timeout: float = 3.0
) -> tuple[str | None, dict[str, str] | None]:
    base, bundles, _ext = _fetch_peer_bundles_and_meta(bases, timeout=timeout)
    return base, bundles


def _upload_bundle_to_peer(
    bases: list[str],
    *,
    stack: str,
    source: str,
    sha256: str,
    archive: bytes,
    token: str,
    timeout: float = 15.0,
) -> tuple[bool, str]:
    headers = {
        **_auth_headers(token),
        "Content-Type": "application/gzip",
        "Content-Length": str(len(archive)),
        "X-Fluid-Stack": stack,
        "X-Fluid-Source": source,
        "X-Fluid-Bundle-Sha256": sha256,
    }
    last_err = "peer unreachable"
    for base in bases:
        req = urllib.request.Request(
            f"{base}{BUNDLE_UPLOAD_PATH}",
            data=archive,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return True, base
                last_err = f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:120]}"
        except Exception as exc:
            last_err = str(exc)
    return False, last_err


def _download_bundle_from_peer(
    base: str,
    *,
    stack: str,
    token: str,
    timeout: float = 15.0,
) -> tuple[bytes | None, str]:
    url = f"{base}{BUNDLE_DOWNLOAD_PREFIX}{urllib.parse.quote(stack, safe='')}"
    req = urllib.request.Request(url, headers=_auth_headers(token), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read(), str(resp.headers.get("X-Fluid-Bundle-Sha256") or "")
    except Exception as exc:
        fluidlog.warning("bundle download failed stack=%s base=%s err=%s", stack, base, exc)
    return None, ""


def _prepull_stack_async(stack: str, cdir: Path, cfile: str) -> None:
    def _runner() -> None:
        if not (cdir / cfile).is_file():
            return
        try:
            fluidlog.info("bundle prepull stack=%s dir=%s", stack, cdir)
            subprocess.run(
                ["docker", "compose", "-f", cfile, "pull", "--ignore-pull-failures", "--quiet"],
                cwd=str(cdir),
                check=False,
                capture_output=True,
                timeout=300,
            )
        except Exception as exc:  # noqa: BLE001 — best-effort warm cache
            fluidlog.debug("bundle prepull skipped stack=%s err=%s", stack, exc)

    threading.Thread(target=_runner, name=f"fluid-bprepull-{stack}", daemon=True).start()


def is_external_bundle_stack(stack_name: str, st: dict[str, Any]) -> bool:
    """True when `st` is an external stack backed by a dir under `apps_root()`."""
    if st.get("external"):
        return True
    cdir = str(st.get("compose_dir") or "")
    return "/.config/fluid/apps/" in cdir or "/config-ext/apps/" in cdir


def push_bundle(
    stack: str,
    *,
    force: bool = False,
    identity: str = "",
    cfg: dict[str, Any] | None = None,
    stacks_data: dict[str, Any] | None = None,
    infras_data: dict[str, Any] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Push `apps_root()/<stack>` to all online K successors when SHA-256 differs."""
    from fluid.core.compose import current_infra
    from fluid.ops.tailscale import is_peer_known_offline, tailscale_status

    load_root_env()
    me = identity or current_infra()
    cfg_eff = cfg if cfg is not None else load_fluid_config()
    all_stacks = (stacks_data if stacks_data is not None else load_all_stacks()).get("stacks") or {}
    infras = infras_data if infras_data is not None else load_infras()

    st = all_stacks.get(stack)
    if not isinstance(st, dict):
        return {"ok": False, "stack": stack, "reason": "unknown_stack"}
    if not is_external_bundle_stack(stack, st):
        return {"ok": True, "stack": stack, "skipped": True, "reason": "not_external_bundle"}

    app_dir = (root or apps_root()) / stack
    if not app_dir.is_dir():
        return {"ok": False, "stack": stack, "reason": f"missing_app_dir:{app_dir}"}

    carriers = list(st.get("carriers") or [])
    k = successor_window_k(cfg_eff)
    succs = successors_of(carriers, me, k)
    if not succs:
        return {"ok": True, "stack": stack, "pushed": [], "skipped_peers": []}

    archive, local_sha = pack_bundle_tar_gz(app_dir)
    token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
    ts_data = tailscale_status()
    port = int((cfg_eff.get("api") or {}).get("listen_port") or 7676)
    infras_map = infras.get("infras") or {}

    pushed: list[str] = []
    unchanged: list[str] = []
    deferred: list[str] = []
    failed: dict[str, str] = {}

    for peer in succs:
        if ts_data is not None and is_peer_known_offline(peer, infras, status_data=ts_data):
            fluidlog.info("bundle push deferred (peer offline) stack=%s peer=%s", stack, peer)
            deferred.append(peer)
            continue
        pmeta = infras_map.get(peer)
        if not isinstance(pmeta, dict):
            failed[peer] = "unknown_peer"
            continue
        bases = [f"http://{h}:{port}" for h in peer_host_candidates(pmeta)]
        if not bases:
            failed[peer] = "no_peer_base"
            continue
        if not force:
            _, remote_bundles = _fetch_peer_bundles(bases, timeout=2.5)
            if remote_bundles is not None and remote_bundles.get(stack) == local_sha:
                unchanged.append(peer)
                continue
        ok, detail = _upload_bundle_to_peer(
            bases,
            stack=stack,
            source=me,
            sha256=local_sha,
            archive=archive,
            token=token,
        )
        if ok:
            fluidlog.notice("bundle pushed stack=%s peer=%s sha=%s", stack, peer, local_sha[:12])
            pushed.append(peer)
        else:
            fluidlog.warning("bundle push failed stack=%s peer=%s err=%s", stack, peer, detail)
            failed[peer] = detail

    return {
        "ok": not failed,
        "stack": stack,
        "sha256": local_sha,
        "pushed": pushed,
        "unchanged": unchanged,
        "deferred": deferred,
        "failed": failed,
    }


def _should_adopt_remote_external_meta(
    local_entry: dict[str, Any] | None,
    remote_entry: dict[str, Any],
    *,
    bundle_just_synced: bool = False,
) -> bool:
    """Decide whether a peer's external-stacks.jsonc entry should replace our local entry."""
    if not isinstance(remote_entry, dict):
        return False
    if local_entry is None:
        return True
    if local_entry == remote_entry:
        return False
    if bundle_just_synced:
        return True
    rem_ts = str(remote_entry.get("updated_at") or "").strip()
    loc_ts = str(local_entry.get("updated_at") or "").strip()
    if rem_ts and loc_ts:
        return rem_ts > loc_ts
    if rem_ts and not loc_ts:
        return True
    if (
        not loc_ts
        and local_entry.get("placement") == "replicated"
        and remote_entry.get("placement") == "single-writer"
    ):
        return True
    return False


def _sync_external_stacks_meta(
    identity: str,
    peer_ext_maps: dict[str, dict[str, Any]],
    synced_bundles: set[str],
    *,
    external_path: Path | None = None,
) -> list[str]:
    """Merge newer/missing external-stacks.jsonc entries discovered on online peers."""
    from fluid.core.paths import external_stacks_path, load_jsonc, write_external_stacks

    ep = external_path or external_stacks_path()
    data: dict[str, Any] = {"version": 1, "stacks": {}}
    if ep.is_file():
        try:
            loaded = load_jsonc(ep)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    local_stacks = data.setdefault("stacks", {})
    changed: list[str] = []

    for peer, remote_stacks in peer_ext_maps.items():
        if peer == identity or not isinstance(remote_stacks, dict):
            continue
        for name, remote_entry in remote_stacks.items():
            if not is_safe_stack_name(name) or not isinstance(remote_entry, dict):
                continue
            carriers = list(remote_entry.get("carriers") or [])
            if identity not in carriers:
                continue
            local_entry = local_stacks.get(name) if isinstance(local_stacks.get(name), dict) else None
            if _should_adopt_remote_external_meta(
                local_entry,
                remote_entry,
                bundle_just_synced=(name in synced_bundles),
            ):
                local_stacks[name] = remote_entry
                changed.append(name)
                fluidlog.notice(
                    "external-stacks synced stack=%s from=%s placement=%s",
                    name,
                    peer,
                    remote_entry.get("placement"),
                )

    if changed:
        write_external_stacks(ep, data)
    return changed


def reconcile_bundles_from_peers(
    *,
    identity: str,
    cfg: dict[str, Any],
    stacks: dict[str, Any],
    infras_data: dict[str, Any] | None = None,
    root: Path | None = None,
    force: bool = False,
    prepull_on_update: bool = True,
) -> list[str]:
    """Pull missing or updated external app bundles and metadata from online peers.

    Throttled to once per `_RECONCILE_MIN_INTERVAL_SEC` unless `force=True` or a
    declared external stack is missing its local `apps/<stack>/` dir completely.
    """
    global _LAST_RECONCILE_MONO
    from fluid.ops.tailscale import is_peer_known_offline, tailscale_status

    base_root = root or apps_root()
    ext_candidates: list[tuple[str, dict[str, Any]]] = []
    any_missing = False
    for name, st in stacks.items():
        if not isinstance(st, dict) or not is_external_bundle_stack(name, st):
            continue
        carriers = list(st.get("carriers") or [])
        if identity not in carriers or len(carriers) <= 1:
            continue
        ext_candidates.append((name, st))
        if not (base_root / name).is_dir():
            any_missing = True

    if not ext_candidates:
        return []

    now_mono = time.monotonic()
    with _RECONCILE_LOCK:
        if not force and not any_missing and (now_mono - _LAST_RECONCILE_MONO) < _RECONCILE_MIN_INTERVAL_SEC:
            return []
        _LAST_RECONCILE_MONO = now_mono

    load_root_env()
    infras = infras_data if infras_data is not None else load_infras()
    infras_map = infras.get("infras") or {}
    port = int((cfg.get("api") or {}).get("listen_port") or 7676)
    k = successor_window_k(cfg)
    token = os.environ.get("FLUID_DEPLOY_TOKEN", "").strip()
    ts_data = tailscale_status()
    local_shas = list_local_bundles(base_root)

    # Cache GET /api/v1/app-bundles per unique online peer (1 tiny HTTP call per peer)
    peer_cache: dict[str, tuple[str | None, dict[str, str] | None, dict[str, Any] | None]] = {}

    def _get_peer_map(peer: str) -> tuple[str | None, dict[str, str] | None, dict[str, Any] | None]:
        if peer in peer_cache:
            return peer_cache[peer]
        if ts_data is not None and is_peer_known_offline(peer, infras, status_data=ts_data):
            peer_cache[peer] = (None, None, None)
            return None, None, None
        pmeta = infras_map.get(peer)
        if not isinstance(pmeta, dict):
            peer_cache[peer] = (None, None, None)
            return None, None, None
        bases = [f"http://{h}:{port}" for h in peer_host_candidates(pmeta)]
        res = _fetch_peer_bundles_and_meta(bases, timeout=2.5) if bases else (None, None, None)
        peer_cache[peer] = res
        return res

    updated: list[str] = []
    peer_ext_maps: dict[str, dict[str, Any]] = {}
    for name, st in ext_candidates:
        carriers = list(st.get("carriers") or [])
        local_sha = local_shas.get(name, "")
        # Look for an online peer whose K-window includes us (preferring earlier carriers)
        for peer in carriers:
            if peer == identity:
                continue
            if not in_successor_window(carriers, peer, identity, k):
                continue
            base, remote_map, remote_ext = _get_peer_map(peer)
            if remote_ext:
                peer_ext_maps[peer] = remote_ext
            if not base or not remote_map:
                continue
            remote_sha = remote_map.get(name, "")
            if not remote_sha or remote_sha == local_sha:
                continue
            raw, hdr_sha = _download_bundle_from_peer(base, stack=name, token=token)
            if not raw:
                continue
            try:
                new_sha = extract_bundle_tar_gz(raw, base_root / name)
            except Exception as exc:
                fluidlog.warning("bundle extract failed stack=%s peer=%s err=%s", name, peer, exc)
                continue
            if hdr_sha and new_sha != hdr_sha:
                fluidlog.warning(
                    "bundle sha mismatch stack=%s expected=%s got=%s",
                    name,
                    hdr_sha[:12],
                    new_sha[:12],
                )
            fluidlog.notice(
                "bundle synced stack=%s from=%s sha=%s", name, peer, new_sha[:12]
            )
            updated.append(name)
            if prepull_on_update:
                cfile = str(st.get("compose_file") or "docker-compose.yml")
                _prepull_stack_async(name, base_root / name, cfile)
            break

    if peer_ext_maps:
        ext_path = (base_root.parent / "external-stacks.jsonc") if root is not None else None
        _sync_external_stacks_meta(
            identity,
            peer_ext_maps,
            set(updated),
            external_path=ext_path,
        )

    return updated


def cmd_bundle_sync(target: str = "", *, force: bool = False) -> int:
    """CLI entrypoint: push local external bundle(s) to K successors and pull missing ones."""
    from fluid.core.compose import current_infra

    infra = current_infra()
    cfg = load_fluid_config()
    all_stacks = load_all_stacks()
    stacks = all_stacks.get("stacks") or {}
    infras = load_infras()

    rc = 0
    targets = [target] if target else [n for n, st in stacks.items() if is_external_bundle_stack(n, st)]
    for name in targets:
        st = stacks.get(name)
        if not isinstance(st, dict) or not is_external_bundle_stack(name, st):
            if target:
                print(f"FAIL: {name} is not an external bundle stack")
                return 1
            continue
        if (apps_root() / name).is_dir():
            res = push_bundle(
                name,
                force=force,
                identity=infra,
                cfg=cfg,
                stacks_data=all_stacks,
                infras_data=infras,
            )
            print(json.dumps(res))
            if not res.get("ok"):
                rc = 1

    if not target:
        pulled = reconcile_bundles_from_peers(
            identity=infra,
            cfg=cfg,
            stacks=stacks,
            infras_data=infras,
            force=True,
            prepull_on_update=True,
        )
        if pulled:
            print(json.dumps({"pulled": pulled}))
    return rc
