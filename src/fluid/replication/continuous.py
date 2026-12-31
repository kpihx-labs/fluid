#!/usr/bin/env python3
"""Continuous replication via Syncthing — config render / apply / status.

Doctrine (documented choice):
- single-writer process + P2P failover unchanged
- holder folder type = sendonly; successors = receiveonly
- one shared Syncthing home for all continuous stacks
- devices addressed over Tailscale MagicDNS :22000
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat as stat_module
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.dom import minidom

from fluid.core import logging as fluidlog
from fluid.core.paths import ROOT, fluid_config_path, infras_path, stacks_manifest_path
from fluid.ops.window import replication_of, successor_window_k, successors_of

FULL_LINE_COMMENT = re.compile(r"^[ \t]*//")


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_jsonc(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not FULL_LINE_COMMENT.match(ln)]
    return json.loads("\n".join(lines))


def expand_path(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p))).resolve()


def load_cfg() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_CONFIG", fluid_config_path()))
    return parse_jsonc(p) if p.exists() else {}


def load_stacks() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_STACKS", stacks_manifest_path()))
    return parse_jsonc(p)


def load_infra() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_INFRA", infras_path()))
    if p.suffix == ".jsonc":
        return parse_jsonc(p)
    return json.loads(p.read_text(encoding="utf-8"))


def continuous_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    c = cfg.get("continuous")
    if not isinstance(c, dict):
        raise SystemExit("FAIL: fluid.jsonc missing continuous section")
    required = (
        "resync_interval_sec",
        "config_dir",
        "status_dir",
        "data_root",
        "listen_addr",
        "gui_addr",
    )
    for key in required:
        if key not in c or c[key] in (None, ""):
            raise SystemExit(
                f"FAIL: fluid.jsonc continuous.{key} required (no invented default)"
            )
    return {
        "resync_interval_sec": int(c["resync_interval_sec"]),
        "config_dir": str(c["config_dir"]),
        "status_dir": str(c["status_dir"]),
        "data_root": str(c["data_root"]),
        "listen_addr": str(c["listen_addr"]),
        "gui_addr": str(c["gui_addr"]),
    }


def helper_timeout_sec(cfg: dict[str, Any] | None = None) -> float:
    """Generic root helper timeout from fluid.jsonc (fail closed, no invented default)."""
    c = (cfg if cfg is not None else load_cfg()).get("continuous") or {}
    raw = c.get("helper_timeout_sec")
    if raw in (None, ""):
        raise SystemExit(
            "FAIL: fluid.jsonc continuous.helper_timeout_sec required (no invented default)"
        )
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SystemExit("FAIL: fluid.jsonc continuous.helper_timeout_sec must be > 0") from exc
    if value <= 0:
        raise SystemExit("FAIL: fluid.jsonc continuous.helper_timeout_sec must be > 0")
    return value


def continuous_stacks(
    stacks: dict[str, Any],
    fluid_cfg: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, st in (stacks.get("stacks") or {}).items():
        rep = replication_of(st, fluid_cfg)
        if rep["mode"] != "continuous":
            continue
        out[name] = {"stack": st, "replication": rep}
    return out


def device_id_for(name: str) -> str:
    """Deterministic placeholder device ID (Syncthing-shaped base32).

    Local identity prefers the real ID from an existing config.xml / cert when present.
    Format: 56 chars of Crockford base32-ish from sha256 (valid XML length).
    """
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    raw = hashlib.sha256(f"fluid-device:{name}".encode()).digest()
    chars = []
    for b in raw:
        chars.append(alphabet[b % 32])
        if len(chars) >= 56:
            break
    return "".join(chars[:56])


def local_device_id_from_home(home: Path) -> str | None:
    """Read this peer's real Syncthing device ID (container CLI first, then config.xml)."""
    try:
        out = subprocess.check_output(
            ["docker", "exec", "fluid-syncthing", "syncthing", "--device-id", "--home", "/var/syncthing/config"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        if out and len(out.replace("-", "")) >= 40:
            return out
    except Exception:
        pass
    for cfg_path in (home / "config" / "config.xml", home / "config.xml"):
        if not cfg_path.is_file():
            continue
        try:
            root = ET.parse(cfg_path).getroot()
        except ET.ParseError:
            continue
        for dev in root.findall("device"):
            did = (dev.get("id") or "").strip()
            if did and len(did.replace("-", "")) >= 40:
                name = (dev.get("name") or "").strip()
                if name:
                    return did
    return None


def _api_port(cfg: dict[str, Any]) -> int:
    return int(os.environ.get("FLUID_LISTEN_PORT") or (cfg.get("api") or {}).get("listen_port") or 7676)


def discover_holder(stack: str, cfg: dict[str, Any], carriers: list[str], fallback: str) -> str:
    """Query local Fluid API /status/<stack> for authoritative holder."""
    url = f"http://127.0.0.1:{_api_port(cfg)}/status/{stack}"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            holder = (data.get("holder") or "").strip()
            if holder and (not carriers or holder in carriers):
                return holder
    except Exception:
        pass
    return carriers[0] if carriers else fallback


def discover_peer_device_ids(
    *,
    identity: str,
    peers: set[str],
    infra: dict[str, Any],
    cfg: dict[str, Any],
    status_dir: Path,
) -> dict[str, str]:
    """Fetch real Syncthing device IDs from peer Fluid APIs (/api/v1/replication), cached on disk."""
    cache_path = status_dir / "peer-devices.json"
    cached: dict[str, str] = {}
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cached = {}
    port = _api_port(cfg)
    changed = False
    for peer in sorted(peers):
        if peer == identity:
            continue
        meta = (infra.get("infras") or {}).get(peer) or {}
        hosts = [h for h in [meta.get("magicdns"), *((meta.get("tailscale_ips") or []))] if h]
        for h in hosts:
            try:
                with urllib.request.urlopen(f"http://{h}:{port}/api/v1/replication", timeout=2.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    did = (data.get("syncthing_device_id") or "").strip()
                    if did and len(did.replace("-", "")) >= 40:
                        if cached.get(peer) != did:
                            cached[peer] = did
                            changed = True
                        break
            except Exception:
                continue
    if changed:
        status_dir.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cached, indent=2) + "\n", encoding="utf-8")
    return cached


def peer_host(infra: dict[str, Any], name: str) -> str | None:
    meta = (infra.get("infras") or {}).get(name) or {}
    return meta.get("magicdns") or ((meta.get("tailscale_ips") or [None])[0])


def resolve_data_path(stack_name: str, st: dict[str, Any], rep: dict[str, Any]) -> Path:
    raw = rep.get("data_path") or ""
    if not raw:
        raise ValueError(f"{stack_name}: continuous requires data_path")
    path = expand_path(str(raw))
    if path.exists():
        return path
    # Optional: docker volume name via data_volume
    vol = rep.get("data_volume") or st.get("project_name")
    if vol:
        try:
            out = subprocess.check_output(
                ["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", str(vol)],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                return Path(out)
        except (subprocess.CalledProcessError, FileNotFoundError, OSError):
            pass
    return path


def folder_id(stack: str) -> str:
    return f"fluid-{stack}"


DEFAULT_MARKER_NAME = ".stfolder"
DEFAULT_MARKER_HELPER_IMAGE = "alpine:latest"
MARKER_HELPER_IMAGE_ENV = "FLUID_MARKER_HELPER_IMAGE"
MARKER_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def active_config_path(config_dir: Path) -> Path:
    """Locate the Syncthing config.xml actually consumed by the local daemon."""
    return (
        config_dir / "config" / "config.xml"
        if (config_dir / "config").is_dir()
        else config_dir / "config.xml"
    )


def parse_config_xml(path: Path) -> ET.Element | None:
    if not path.is_file():
        return None
    try:
        return ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None


def _parse_config_text(text: str) -> ET.Element | None:
    if not text:
        return None
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


def _apikey_from_xml_text(text: str) -> str:
    root = _parse_config_text(text)
    return ((root.findtext("gui/apikey") or "").strip() if root is not None else "")


def _helper_config_exec(
    config_dir: Path,
    script: str,
    *args: str,
    staged: Path | None = None,
    timeout: float | None = None,
) -> tuple[bool, str]:
    """Run a minimal root helper container against the Fluid-owned Syncthing config dir.

    Respects Syncthing's 0700 `config/` — never chmod/chowns the directory or user
    data, only reads or copies `config.xml` inside it. Timeout comes from
    `continuous.helper_timeout_sec` (no hardcoded magic in call sites).
    """
    image = (os.environ.get(MARKER_HELPER_IMAGE_ENV) or "").strip() or DEFAULT_MARKER_HELPER_IMAGE
    effective_timeout = helper_timeout_sec() if timeout is None else timeout
    cmd = [
        "docker",
        "run",
        "--rm",
        "--label",
        "fluid.helper=true",
        "--user",
        "0:0",
        *(["-v", f"{staged}:/src/config.xml:ro"] if staged is not None else []),
        "-v",
        f"{config_dir}:/config",
        image,
        "sh",
        "-c",
        script,
        "sh",
        *args,
    ]
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=effective_timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker run helper: {exc}"
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "").strip() or f"rc={r.returncode}"
    return True, r.stdout


def read_config_text(path: Path, *, timeout: float | None = None) -> str:
    """Read a Fluid-owned Syncthing config file; fall back to a root helper on EACCES."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except PermissionError as exc:
        ok, out = _helper_config_exec(path.parent, 'cat "/config/$1"', path.name, timeout=timeout)
        if not ok:
            raise RuntimeError(
                f"cannot read Syncthing config {path} as host uid {os.getuid()} "
                f"or via root helper: {out}. Run `fluid setup` / check docker helper."
            ) from exc
        return out


def write_config_text(path: Path, text: str, *, timeout: float | None = None) -> None:
    """Stage-and-copy config.xml via the minimal root helper container (always).

    Syncthing re-secures its `config/` directory to 0700 on startup. Host-side
    direct writes would fight that mode and fail with EACCES; staging the XML
    outside `config/` and copying it in as root preserves the existing file's
    ownership/mode (new files get daemon uid + host gid, 0660) and its apikey.
    """
    config_dir = path.parent
    try:
        daemon_uid = config_dir.stat().st_uid
    except OSError as exc:
        raise RuntimeError(f"cannot stat Syncthing config dir {config_dir}: {exc}") from exc
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix="fluid-config-", suffix=".xml", delete=False
    ) as staged:
        staged.write(text)
        staged_path = Path(staged.name)
    try:
        ok, reason = _helper_config_exec(
            config_dir,
            'dest="/config/$1"; '
            'if [ -f "$dest" ]; then cat /src/config.xml > "$dest"; '
            'else cat /src/config.xml > "$dest" && chown "$2:$3" "$dest" && chmod 660 "$dest"; fi',
            path.name,
            str(daemon_uid),
            str(os.getgid()),
            staged=staged_path,
            timeout=timeout,
        )
    finally:
        staged_path.unlink(missing_ok=True)
    if not ok:
        raise RuntimeError(
            f"cannot write Syncthing config {path} via root helper: {reason}. "
            "Run `fluid setup` / check docker helper."
        )


# --- Generic automatic .stignore for daemon-inaccessible paths -----------------

STIGNORE_NAME = ".stignore"
GENERATED_IGNORE_BEGIN = "# >>> fluid-generated: unwritable paths"
GENERATED_IGNORE_END = "# <<< fluid-generated"
IGNORE_SCAN_MAX_ENTRIES = 100_000
IGNORE_SCAN_MAX_DEPTH = 32
IGNORE_SCAN_MAX_SECONDS = 10.0
IGNORE_MAX_PATTERNS = 5000
_IGNORE_SPECIAL_RE = re.compile(r"([\\*?\[\]#!])")


def daemon_can_access(st: os.stat_result, uid: int, gid: int) -> bool:
    """POSIX check: can the daemon UID chmod/write this entry?

    Root bypasses permissions. Otherwise chmod requires ownership; write access
    requires group write for the daemon's group or world write.
    """
    if uid == 0:
        return True
    mode = st.st_mode
    return (
        st.st_uid == uid
        or (st.st_gid == gid and bool(mode & 0o020))
        or bool(mode & 0o002)
    )


def daemon_can_traverse(st: os.stat_result, uid: int, gid: int) -> bool:
    """Can the daemon read and traverse this directory?"""
    if daemon_can_access(st, uid, gid):
        return True
    mode = st.st_mode
    return (
        (st.st_gid == gid and (mode & 0o050) == 0o050)
        or (mode & 0o005) == 0o005
    )


def _escape_ignore_pattern(rel: str) -> str:
    """Escape gitignore metacharacters in a relative path (no leading slash)."""
    escaped = _IGNORE_SPECIAL_RE.sub(r"\\\1", rel)
    if escaped and escaped[0] in ("#", "!"):
        escaped = "\\" + escaped
    return escaped


def scan_inaccessible_entries(
    path: Path, uid: int, gid: int
) -> list[tuple[str, bool]]:
    """Bounded read-only scan of `path` for entries the daemon cannot chmod/write.

    Returns `(pattern, is_dir)` pairs with patterns relative to `path`. Symlinks
    are never followed; an inaccessible subtree is recorded without descending.
    Entries whose ownership/mode cannot be stat'ed are never ignored (no guessing).
    """
    entries: list[tuple[str, bool]] = []
    seen = 0
    truncated = False
    deadline = time.monotonic() + IGNORE_SCAN_MAX_SECONDS
    skip_names = {DEFAULT_MARKER_NAME, STIGNORE_NAME}

    for dirpath, dirnames, filenames in os.walk(path, topdown=True, followlinks=False):
        if time.monotonic() > deadline or seen >= IGNORE_SCAN_MAX_ENTRIES:
            truncated = True
            dirnames[:] = []
            break
        cur = Path(dirpath)
        try:
            rel_dir = cur.relative_to(path)
        except ValueError:
            dirnames[:] = []
            continue
        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
        if depth >= IGNORE_SCAN_MAX_DEPTH:
            truncated = True
            dirnames[:] = []
            continue

        keep_dirs: list[str] = []
        for name in [*dirnames, *filenames]:
            if seen >= IGNORE_SCAN_MAX_ENTRIES:
                truncated = True
                break
            if name in skip_names:
                if name in dirnames:
                    keep_dirs.append(name)
                continue
            child = cur / name
            try:
                st = os.lstat(child)
            except OSError:
                if name in dirnames:
                    keep_dirs.append(name)
                continue
            seen += 1
            rel = (rel_dir / name).as_posix() if str(rel_dir) != "." else name
            is_dir = stat_module.S_ISDIR(st.st_mode)
            if daemon_can_access(st, uid, gid):
                if is_dir:
                    keep_dirs.append(name)
                continue
            escaped = _escape_ignore_pattern(rel)
            if is_dir:
                entries.append((f"{escaped}/**", True))
                if not daemon_can_traverse(st, uid, gid):
                    entries.append((escaped, True))
            else:
                entries.append((escaped, False))
        dirnames[:] = keep_dirs

    if truncated:
        fluidlog.warning(
            "syncthing ignore scan bound reached path=%s entries=%d", path, seen
        )
    entries.sort(key=lambda item: item[0])
    return entries[:IGNORE_MAX_PATTERNS]


def _clean_ignore_patterns(patterns: list[str] | tuple[str, ...] | str | None) -> list[str]:
    raw = [patterns] if isinstance(patterns, str) else list(patterns or [])
    out: list[str] = []
    for item in raw:
        line = str(item).strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("/") or ".." in Path(line).parts:
            continue
        out.append(line)
    return out


def declared_ignore_patterns(
    st: dict[str, Any] | None,
    rep: dict[str, Any],
    cfg: dict[str, Any],
) -> list[str]:
    """Collect declarative ignore patterns from replication.ignore / continuous.ignore."""
    sources: list[Any] = [
        (cfg.get("continuous") or {}).get("ignore"),
        ((st or {}).get("replication") or {}).get("ignore"),
        rep.get("ignore"),
    ]
    out: list[str] = []
    for source in sources:
        out.extend(_clean_ignore_patterns(source))
    return list(dict.fromkeys(out))


def _strip_generated_block(text: str) -> list[str]:
    """Remove every delimited fluid-generated block, preserving all other lines verbatim."""
    lines: list[str] = []
    in_block = False
    for line in text.splitlines():
        if line.strip() == GENERATED_IGNORE_BEGIN:
            in_block = True
            continue
        if in_block:
            if line.strip() == GENERATED_IGNORE_END:
                in_block = False
            continue
        lines.append(line)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def merge_stignore_text(
    existing: str, declared: list[str], generated: list[str]
) -> str:
    """Idempotently merge user patterns, declared patterns and the generated block."""
    user_lines = _strip_generated_block(existing)
    user_set = set(user_lines)
    patterns = list(
        dict.fromkeys(
            [
                *(p for p in _clean_ignore_patterns(declared) if p not in user_set),
                *_clean_ignore_patterns(generated),
            ]
        )
    )
    if not patterns:
        return ("\n".join(user_lines) + "\n") if user_lines else ""
    block = [GENERATED_IGNORE_BEGIN, *patterns, GENERATED_IGNORE_END]
    return "\n".join([*user_lines, *([""] if user_lines else []), *block]) + "\n"


def _helper_root_exec(
    data_path: Path,
    script: str,
    *args: str,
    staged: Path | None = None,
    timeout: float | None = None,
) -> tuple[bool, str]:
    """Run a minimal root helper container against a declared data_path.

    Mirrors `_helper_config_exec`: stages a payload outside the mounted directory,
    never chmod/chowns user data recursively, and fails closed with a clear reason.
    """
    image = (os.environ.get(MARKER_HELPER_IMAGE_ENV) or "").strip() or DEFAULT_MARKER_HELPER_IMAGE
    effective_timeout = helper_timeout_sec() if timeout is None else timeout
    cmd = [
        "docker",
        "run",
        "--rm",
        "--label",
        "fluid.helper=true",
        "--user",
        "0:0",
        *(["-v", f"{staged}:/src/payload:ro"] if staged is not None else []),
        "-v",
        f"{data_path}:/data",
        image,
        "sh",
        "-c",
        script,
        "sh",
        *args,
    ]
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=effective_timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker run helper: {exc}"
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "").strip() or f"rc={r.returncode}"
    return True, r.stdout


def read_stignore_text(path: Path, *, timeout: float | None = None) -> str:
    """Read `.stignore` directly, falling back to the generic root helper on EACCES."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except PermissionError as exc:
        ok, out = _helper_root_exec(path.parent, 'cat "/data/$1"', path.name, timeout=timeout)
        if not ok:
            raise RuntimeError(
                f"cannot read Syncthing ignore file {path} as host uid {os.getuid()} "
                f"or via root helper: {out}"
            ) from exc
        return out


def write_stignore_text(
    path: Path, text: str, *, timeout: float | None = None
) -> None:
    """Write `.stignore` directly when permitted, else via the generic root helper.

    Preserves an existing file's ownership/mode (in-place truncate); a new file is
    owned by the declared data_path owner. Fails closed if the helper cannot write.
    """
    try:
        path.write_text(text, encoding="utf-8")
        return
    except PermissionError as exc:
        try:
            st = path.parent.stat()
        except OSError as stat_exc:
            raise RuntimeError(
                f"cannot stat data_path {path.parent} for ignore write: {stat_exc}"
            ) from stat_exc
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="fluid-ignore-", suffix=".stignore", delete=False
        ) as staged:
            staged.write(text)
            staged_path = Path(staged.name)
        try:
            ok, reason = _helper_root_exec(
                path.parent,
                'dest="/data/$1"; '
                'if [ -f "$dest" ]; then cat /src/payload > "$dest"; '
                'else cat /src/payload > "$dest" && chown "$2:$3" "$dest" && chmod 644 "$dest"; fi',
                path.name,
                str(st.st_uid),
                str(st.st_gid),
                staged=staged_path,
                timeout=timeout,
            )
        finally:
            staged_path.unlink(missing_ok=True)
        if not ok:
            raise RuntimeError(
                f"cannot write Syncthing ignore file {path} via root helper: {reason}. "
                "Run `fluid setup` / check docker helper."
            ) from exc


def _post_rest(gui_addr: str, apikey: str, path: str, timeout: float = 2.0) -> bool:
    base = gui_addr if "://" in gui_addr else f"http://{gui_addr}"
    req = urllib.request.Request(
        base + path, data=b"", headers={"X-API-Key": apikey}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def trigger_folder_rescan(gui_addr: str, apikey: str, folder: str) -> bool:
    """Ask Syncthing to rescan one folder after `.stignore` changes (API key never logged)."""
    if not apikey:
        return False
    return _post_rest(
        gui_addr,
        apikey,
        f"/rest/db/scan?folder={urllib.parse.quote(folder, safe='')}",
    )


def ensure_ignore_file(
    path: Path,
    *,
    daemon_identity: tuple[int, int] | None = None,
    cont: dict[str, dict[str, Any]] | None = None,
    declared: list[str] | None = None,
    folder: str = "",
    gui_addr: str = "",
    apikey: str = "",
    stack_name: str = "",
    timeout: float | None = None,
) -> bool:
    """Regenerate the delimited `.stignore` block for daemon-inaccessible paths.

    Only entries the daemon provably cannot chmod/write are ignored, so genuine
    pull errors still surface in `folder_health`. Returns True when changed.
    """
    if daemon_identity is None:
        daemon_identity = desired_syncthing_identity(cont)
    if daemon_identity is None:
        return False
    ignore_path = path / STIGNORE_NAME
    existing = read_stignore_text(ignore_path, timeout=timeout)
    declared_list = declared or []
    detected = scan_inaccessible_entries(path, daemon_identity[0], daemon_identity[1])
    generated = [pattern for pattern, _is_dir in detected]
    if not declared_list and not generated and GENERATED_IGNORE_BEGIN not in existing:
        return False
    merged = merge_stignore_text(existing, declared_list, generated)
    if merged == existing:
        return False
    write_stignore_text(ignore_path, merged, timeout=timeout)
    fluidlog.info(
        "syncthing ignore regenerated stack=%s path=%s patterns=%d",
        stack_name,
        path,
        len(generated),
    )
    if folder and gui_addr and apikey:
        if not trigger_folder_rescan(gui_addr, apikey, folder):
            fluidlog.warning(
                "syncthing rescan request failed stack=%s folder=%s (retry on next status)",
                stack_name,
                folder,
            )
    return True


def config_apikey(config_dir: Path) -> str | None:
    """Read the local GUI API key from config.xml; None if absent or empty."""
    for path in dict.fromkeys(
        (active_config_path(config_dir), config_dir / "config" / "config.xml", config_dir / "config.xml")
    ):
        key = _apikey_from_xml_text(read_config_text(path))
        if key:
            return key
    return None


def ensure_apikey(config_path: Path, *, timeout: float | None = None) -> str:
    """Persist a non-empty random GUI API key in config.xml (idempotent, value never logged).

    An empty `gui.apikey` makes Syncthing reject every `/rest/*` call with 403.
    """
    root = _parse_config_text(read_config_text(config_path))
    if root is None:
        return ""
    gui = root.find("gui")
    if gui is None:
        gui = ET.SubElement(root, "gui", enabled="true", tls="false", debugging="false")
    elem = gui.find("apikey")
    key = (elem.text or "").strip() if elem is not None else ""
    if key:
        return key
    key = secrets.token_hex(16)
    if elem is None:
        elem = ET.SubElement(gui, "apikey")
    elem.text = key
    config_path.parent.mkdir(parents=True, exist_ok=True)
    write_config_text(config_path, pretty_xml(root), timeout=timeout)
    return key


def marker_name_for(config_path: Path | None, folder: str = "") -> str:
    """Resolve the Syncthing folder marker name from config.xml, default `.stfolder`."""
    root = parse_config_xml(config_path) if config_path is not None else None
    if root is not None:
        for elem in root.findall("folder"):
            if folder and elem.get("id") != folder:
                continue
            name = (elem.findtext("markerName") or "").strip()
            if name:
                return name
        name = (root.findtext("defaults/folder/markerName") or "").strip()
        if name:
            return name
    return DEFAULT_MARKER_NAME


def declared_container(st: dict[str, Any] | None) -> str:
    """Return the container declared in stack metadata (never guess a container name)."""
    if not isinstance(st, dict):
        return ""
    for source in (st.get("health"), st.get("backup_spec"), st):
        if isinstance(source, dict):
            name = str(source.get("container") or "").strip()
            if name:
                return name
    return ""


def _container_mounts(container: str) -> list[dict[str, Any]]:
    """Inspect the declared container's mounts to map host data_path -> container path."""
    try:
        r = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Mounts}}", container],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    try:
        data = json.loads(r.stdout.strip())
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def _container_marker_target(path: Path, marker: str, container: str) -> str:
    """Resolve the marker path inside the declared container via its mounts."""
    best: tuple[int, str] | None = None
    for mount in _container_mounts(container):
        if not isinstance(mount, dict):
            continue
        src, dst = mount.get("Source"), mount.get("Destination")
        if not src or not dst:
            continue
        try:
            src_path = Path(str(src)).resolve()
            rel = path.relative_to(src_path)
        except ValueError:
            continue
        score = len(src_path.parts)
        dst_path = Path(str(dst))
        mapped = dst_path / rel if str(rel) != "." else dst_path
        if best is None or score > best[0]:
            best = (score, str(mapped / marker))
    # Identical bind mount or inspect unavailable: try the same path inside the container.
    return best[1] if best is not None else str(path / marker)


def _create_marker_in_container(
    path: Path, marker: str, st: dict[str, Any] | None
) -> tuple[bool, str]:
    """Create the marker through the stack's declared container when host write is denied."""
    container = declared_container(st)
    if not container:
        return False, "no container declared in stack metadata"
    target = _container_marker_target(path, marker, container)
    try:
        r = subprocess.run(
            ["docker", "exec", container, "sh", "-c", 'mkdir -p "$1"', "sh", target],
            capture_output=True,
            text=True,
            check=False,
            timeout=helper_timeout_sec(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker exec {container}: {exc}"
    if r.returncode != 0:
        return False, f"docker exec {container}: {(r.stderr or r.stdout or '').strip()}"
    marker_path = path / marker
    if marker_path.exists() or marker_path.is_symlink():
        return True, ""
    return False, f"marker still missing at {marker_path} after docker exec {container}"


def _valid_marker(marker: str) -> bool:
    """Reject empty, traversal, separator or shell-unsafe marker names."""
    return bool(marker) and marker not in (".", "..") and bool(MARKER_SAFE_NAME_RE.fullmatch(marker))


def _create_marker_in_helper(path: Path, marker: str) -> tuple[bool, str]:
    """Create the marker via a minimal helper container running as the directory owner.

    Universal fallback when the host user cannot write a container-owned data_path
    and the stack's declared application container is not present on this peer
    (e.g. a receiveonly successor). Never deletes or modifies existing user data.
    """
    if not _valid_marker(marker):
        return False, "invalid marker name"
    try:
        stat = os.stat(path)
    except OSError as exc:
        return False, f"stat {path}: {exc}"
    image = (os.environ.get(MARKER_HELPER_IMAGE_ENV) or "").strip() or DEFAULT_MARKER_HELPER_IMAGE
    cmd = [
        "docker",
        "run",
        "--rm",
        "--label",
        "fluid.helper=true",
        "--user",
        f"{stat.st_uid}:{stat.st_gid}",
        "-v",
        f"{path}:/data",
        image,
        "sh",
        "-c",
        f'mkdir -p "/data/{marker}"',
    ]
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=helper_timeout_sec(),
        )
        reason = (r.stderr or r.stdout or "").strip()
        if r.returncode != 0:
            return False, f"docker run helper: {reason or f'rc={r.returncode}'}"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker run helper: {exc}"
    marker_path = path / marker
    if marker_path.exists() or marker_path.is_symlink():
        return True, ""
    return False, f"marker still missing at {marker_path} after docker run helper"


def ensure_folder_marker(
    path: Path,
    marker: str = DEFAULT_MARKER_NAME,
    *,
    stack: dict[str, Any] | None = None,
    stack_name: str = "",
) -> bool:
    """Idempotently create the Syncthing folder marker; never removes user data.

    Fallback order when the host user cannot write a container-owned data_path:
    1. the stack's declared container (generic mount mapping — preserves app ownership),
    2. a minimal helper container running with the directory's uid/gid.
    Fail closed with RuntimeError if all paths fail (no silent zero-file sync).
    """
    if not _valid_marker(marker):
        return False
    target = path / marker
    try:
        path.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            return True
        target.mkdir(parents=True, exist_ok=True)
        return True
    except OSError as direct_exc:
        fluidlog.warning(
            "syncthing folder marker host creation failed stack=%s path=%s marker=%s err=%s",
            stack_name,
            path,
            marker,
            direct_exc,
        )
    reasons: list[str] = []
    ok, reason = _create_marker_in_container(path, marker, stack)
    if ok:
        fluidlog.info(
            "syncthing folder marker created via declared container stack=%s path=%s marker=%s",
            stack_name,
            path,
            marker,
        )
        return True
    reasons.append(reason)
    ok, reason = _create_marker_in_helper(path, marker)
    if ok:
        fluidlog.info(
            "syncthing folder marker created via helper container stack=%s path=%s marker=%s",
            stack_name,
            path,
            marker,
        )
        return True
    reasons.append(reason)
    raise RuntimeError(
        f"{stack_name or 'unknown stack'}: cannot create Syncthing folder marker "
        f"{marker} at {path}: {'; '.join(reasons)}"
    )


def ensure_folder_markers(
    cont: dict[str, dict[str, Any]], cfg: dict[str, Any], config_dir: Path
) -> list[str]:
    """Ensure the configured marker exists in every configured continuous data_path."""
    config_path = active_config_path(config_dir)
    ensured: list[str] = []
    for name, info in cont.items():
        try:
            path = resolve_data_path(name, info["stack"], info["replication"])
        except ValueError as exc:
            fluidlog.warning("syncthing marker skip stack=%s: %s", name, exc)
            continue
        if ensure_folder_marker(
            path,
            marker_name_for(config_path, folder_id(name)),
            stack=info["stack"],
            stack_name=name,
        ):
            ensured.append(name)
    return ensured


def pretty_xml(elem: ET.Element) -> str:
    rough = ET.tostring(elem, encoding="utf-8")
    parsed = minidom.parseString(rough)
    return parsed.toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")


def build_config_xml(
    *,
    identity: str,
    cfg: dict[str, Any],
    stacks: dict[str, Any],
    infra: dict[str, Any],
    holder_of: dict[str, str | None],
    peer_device_ids: dict[str, str] | None = None,
    require_real_ids: bool = False,
    apikey: str | None = None,
) -> tuple[ET.Element, dict[str, Any]]:
    """Build Syncthing configuration element + meta for status."""
    cc = continuous_cfg(cfg)
    k = successor_window_k(cfg)
    cont = continuous_stacks(stacks, cfg)
    default_interval = cc["resync_interval_sec"]

    # Devices: self + every peer that appears as holder or in any K window
    needed: set[str] = {identity}
    meta_folders: list[dict[str, Any]] = []

    for name, info in cont.items():
        st = info["stack"]
        rep = info["replication"]
        carriers = list(st.get("carriers") or [])
        holder = holder_of.get(name) or identity
        if holder not in carriers and identity in carriers:
            holder = identity
        window = successors_of(carriers, holder, k) if holder in carriers else []
        needed.add(holder)
        needed.update(window)
        meta_folders.append(
            {
                "stack": name,
                "folder_id": folder_id(name),
                "holder": holder,
                "window": window,
                "interval_sec": rep.get("interval_sec") or default_interval,
                "data_path": str(rep.get("data_path") or ""),
            }
        )

    for name in infra.get("infras") or {}:
        if name in needed:
            needed.add(name)

    configuration = ET.Element("configuration", version="37")
    home = expand_path(cc["config_dir"])
    real_local = local_device_id_from_home(home)

    # Devices
    known_ids = peer_device_ids or {}

    def _dev_id(peer_name: str) -> str | None:
        if peer_name == identity and real_local:
            return real_local
        if known_ids.get(peer_name):
            return known_ids[peer_name]
        if require_real_ids:
            return None
        return device_id_for(peer_name)

    for peer in sorted(needed):
        did = _dev_id(peer)
        if not did:
            continue
        host = peer_host(infra, peer)
        dev = ET.SubElement(
            configuration,
            "device",
            id=did,
            name=peer,
            compression="metadata",
            introducer="false",
            skipIntroductionRemovals="false",
            introducedBy="",
        )
        if peer == identity:
            ET.SubElement(dev, "address").text = "dynamic"
        elif host:
            ET.SubElement(dev, "address").text = f"tcp://{host}:22000"
        else:
            ET.SubElement(dev, "address").text = "dynamic"
        ET.SubElement(dev, "paused").text = "false"
        ET.SubElement(dev, "autoAcceptFolders").text = "false"

    my_id = real_local or device_id_for(identity)

    # Folders
    for name, info in cont.items():
        st = info["stack"]
        rep = info["replication"]
        carriers = list(st.get("carriers") or [])
        holder = holder_of.get(name)
        if not holder or holder not in carriers:
            # Local peer only manages folder if it is holder or in window of preferred
            preferred = carriers[0] if carriers else identity
            holder = preferred
        window = successors_of(carriers, holder, k) if holder in carriers else []
        i_am_holder = identity == holder
        i_am_in_window = identity in window
        if not i_am_holder and not i_am_in_window:
            continue

        interval = int(rep.get("interval_sec") or default_interval)
        try:
            path = resolve_data_path(name, st, rep)
        except ValueError as exc:
            raise SystemExit(f"FAIL: {exc}") from exc

        ftype = "sendonly" if i_am_holder else "receiveonly"
        shared_with = [holder, *window]
        # Ensure path exists marker for dry render
        folder = ET.SubElement(
            configuration,
            "folder",
            id=folder_id(name),
            label=f"fluid/{name}",
            path=str(path),
            type=ftype,
            rescanIntervalS=str(max(10, interval)),
            fsWatcherEnabled="true",
            fsWatcherDelayS="10",
            ignorePerms="false",
            autoNormalize="true",
        )
        ET.SubElement(folder, "filesystemType").text = "basic"
        ET.SubElement(folder, "minDiskFree", unit="%").text = "1"
        ET.SubElement(folder, "versioning", type="").text = ""
        ET.SubElement(folder, "copiers").text = "0"
        ET.SubElement(folder, "pullerMaxPendingKiB").text = "0"
        ET.SubElement(folder, "hashers").text = "0"
        ET.SubElement(folder, "order").text = "random"
        ET.SubElement(folder, "ignoreDelete").text = "false"
        ET.SubElement(folder, "scanProgressIntervalS").text = "0"
        ET.SubElement(folder, "pullerPauseS").text = "0"
        # 0 on mirrors: do not keep .sync-conflict copies (cluster/sendonly wins)
        ET.SubElement(folder, "maxConflicts").text = (
            "0" if ftype == "receiveonly" else "10"
        )
        ET.SubElement(folder, "disableSparseFiles").text = "false"
        ET.SubElement(folder, "disableTempIndexes").text = "false"
        ET.SubElement(folder, "paused").text = "false"
        ET.SubElement(folder, "weakHashThresholdPct").text = "25"
        ET.SubElement(folder, "markerName").text = ".stfolder"
        ET.SubElement(folder, "copyOwnershipFromParent").text = "false"
        ET.SubElement(folder, "modTimeWindowS").text = "0"
        ET.SubElement(folder, "maxConcurrentWrites").text = "2"
        ET.SubElement(folder, "disableFsync").text = "false"
        ET.SubElement(folder, "blockPullOrder").text = "standard"
        ET.SubElement(folder, "copyRangeMethod").text = "standard"
        ET.SubElement(folder, "caseSensitiveFS").text = "false"
        ET.SubElement(folder, "junctionsAsDirs").text = "false"
        ET.SubElement(folder, "syncOwnership").text = "false"
        ET.SubElement(folder, "sendOwnership").text = "false"
        ET.SubElement(folder, "syncXattrs").text = "false"
        ET.SubElement(folder, "sendXattrs").text = "false"

        for peer in shared_with:
            if peer == identity:
                continue
            pdid = _dev_id(peer)
            if not pdid:
                continue
            ET.SubElement(
                folder,
                "device",
                id=pdid,
                introducedBy="",
            )

    gui = ET.SubElement(
        configuration,
        "gui",
        enabled="true",
        tls="false",
        debugging="false",
    )
    ET.SubElement(gui, "address").text = cc["gui_addr"]
    # Preserve an existing persisted GUI key so config regeneration never invalidates /rest/*.
    ET.SubElement(gui, "apikey").text = (
        apikey.strip()
        if apikey and apikey.strip()
        else hashlib.sha256(f"fluid-gui:{identity}".encode()).hexdigest()[:32]
    )
    ET.SubElement(gui, "theme").text = "default"

    options = ET.SubElement(configuration, "options")
    ET.SubElement(options, "listenAddress").text = cc["listen_addr"]
    ET.SubElement(options, "globalAnnounceEnabled").text = "false"
    ET.SubElement(options, "localAnnounceEnabled").text = "false"
    ET.SubElement(options, "relaysEnabled").text = "false"
    ET.SubElement(options, "startBrowser").text = "false"
    ET.SubElement(options, "natEnabled").text = "false"
    ET.SubElement(options, "urAccepted").text = "-1"
    ET.SubElement(options, "crashReportingEnabled").text = "false"
    ET.SubElement(options, "setLowPriority").text = "true"

    defaults = ET.SubElement(configuration, "defaults")
    ET.SubElement(defaults, "folder", id="", label="", path="~")

    meta = {
        "identity": identity,
        "device_id": my_id,
        "k": k,
        "folders": meta_folders,
        "gui_addr": cc["gui_addr"],
        "listen_addr": cc["listen_addr"],
        "generated_at": utc_now(),
    }
    return configuration, meta


def write_status(
    status_dir: Path,
    stack: str,
    payload: dict[str, Any],
) -> Path:
    status_dir.mkdir(parents=True, exist_ok=True)
    path = status_dir / f"{stack}.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _get_rest(
    gui_addr: str, apikey: str, path: str, timeout: float = 2.0
) -> dict[str, Any] | None:
    base = gui_addr if "://" in gui_addr else f"http://{gui_addr}"
    req = urllib.request.Request(
        base + path, headers={"X-API-Key": apikey, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        OSError,
    ):
        return None


def probe_syncthing(
    gui_addr: str, apikey: str, folder: str, timeout: float = 2.0
) -> dict[str, Any] | None:
    return _get_rest(
        gui_addr,
        apikey,
        f"/rest/db/completion?folder={urllib.parse.quote(folder, safe='')}",
        timeout,
    )


def probe_db_status(
    gui_addr: str, apikey: str, folder: str, timeout: float = 2.0
) -> dict[str, Any] | None:
    """Authoritative Syncthing DB status for one folder."""
    return _get_rest(
        gui_addr,
        apikey,
        f"/rest/db/status?folder={urllib.parse.quote(folder, safe='')}",
        timeout,
    )


def probe_connections(
    gui_addr: str, apikey: str, timeout: float = 2.0
) -> dict[str, Any] | None:
    return _get_rest(gui_addr, apikey, "/rest/system/connections", timeout)


def desired_syncthing_identity(
    cont: dict[str, dict[str, Any]] | None = None,
) -> tuple[int, int] | None:
    """Return the (uid, gid) required by the Syncthing daemon from declared data paths.

    A single shared daemon can only write user data when every local continuous
    `data_path` has the same owner UID (chmod requires euid == file owner).
    Fail closed with an actionable error on conflicting owners or missing paths.
    """
    if cont is None:
        cont = continuous_stacks(load_stacks(), load_cfg())
    owners: dict[tuple[int, int], list[str]] = {}
    for name, info in cont.items():
        try:
            path = resolve_data_path(name, info["stack"], info["replication"])
        except ValueError as exc:
            raise RuntimeError(f"{name}: {exc}") from exc
        try:
            st = os.stat(path)
        except FileNotFoundError:
            continue  # stack not materialised on this peer
        except OSError as exc:
            raise RuntimeError(f"{name}: stat {path}: {exc}") from exc
        owners.setdefault((st.st_uid, st.st_gid), []).append(f"{name} ({path})")
    if not owners:
        return None
    if len(owners) > 1:
        detail = "; ".join(
            f"{uid}:{gid} <- {', '.join(paths)}" for (uid, gid), paths in owners.items()
        )
        raise RuntimeError(
            "continuous data_path owners differ — one Syncthing daemon cannot write all: "
            + detail
        )
    return next(iter(owners))


def syncthing_daemon_uid(container: str = "fluid-syncthing") -> int | None:
    """Read the live Syncthing process UID inside the container (not docker exec's root)."""
    script = (
        'for p in /proc/[0-9]*; do '
        '[ "$(cat "$p/comm" 2>/dev/null)" = syncthing ] && '
        'awk \'$1=="Uid:"{print $2; exit}\' "$p/status"; done; true'
    )
    try:
        r = subprocess.run(
            ["docker", "exec", container, "sh", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            return int(line)
    return None


def syncthing_identity_error(
    cont: dict[str, dict[str, Any]] | None = None,
    *,
    container: str = "fluid-syncthing",
) -> str:
    """Return a truthful diagnostic when the live Syncthing UID cannot write data paths."""
    try:
        required = desired_syncthing_identity(cont)
    except RuntimeError as exc:
        return str(exc)
    if required is None:
        return ""
    live_uid = syncthing_daemon_uid(container)
    if live_uid is not None and live_uid != required[0]:
        return (
            f"Syncthing daemon runs as uid {live_uid} but declared continuous data_path "
            f"requires uid {required[0]}:{required[1]} (files cannot be written or chmod'ed). "
            "Run `fluid setup` to realign the daemon identity, or align data_path ownership."
        )
    return ""


def check_syncthing_identity(
    cont: dict[str, dict[str, Any]] | None = None,
    *,
    container: str = "fluid-syncthing",
) -> tuple[int, int] | None:
    """Fail closed when the live Syncthing UID cannot write declared data paths."""
    problem = syncthing_identity_error(cont, container=container)
    if problem:
        raise RuntimeError(problem)
    return desired_syncthing_identity(cont)


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def folder_health(
    db: dict[str, Any] | None,
    connections: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive truthful folder health from `/rest/db/status` (never from completion alone)."""
    if not isinstance(db, dict):
        return {
            "state": "unknown",
            "error": "",
            "pull_errors": 0,
            "watch_error": "",
            "invalid": "",
            "global_files": 0,
            "local_files": 0,
            "global_bytes": 0,
            "local_bytes": 0,
            "need_bytes": 0,
            "need_files": 0,
            "healthy": False,
            "completion_pct": 0,
            "status": "UNKNOWN",
        }
    state = str(db.get("state") or "unknown")
    pull_errors = _as_int(db.get("pullErrors"))
    errors = _as_int(db.get("errors")) or pull_errors
    watch_error = str(db.get("watchError") or "").strip()
    invalid = str(db.get("invalid") or "").strip()
    details = [str(db.get("error") or "").strip()]
    if errors:
        details.append(f"pullErrors={errors}")
    if watch_error:
        details.append(f"watchError={watch_error}")
    if invalid:
        details.append(f"invalid={invalid}")
    error = "; ".join(part for part in details if part)
    global_files = _as_int(db.get("globalFiles"))
    local_files = _as_int(db.get("localFiles"))
    global_bytes = _as_int(db.get("globalBytes"))
    local_bytes = _as_int(db.get("localBytes"))
    need_bytes = _as_int(db.get("needBytes"))
    need_files = _as_int(db.get("needFiles"))

    peer_connected = False
    if isinstance(connections, dict) and isinstance(connections.get("connections"), dict):
        peer_connected = any(
            bool(entry.get("connected"))
            for entry in connections["connections"].values()
            if isinstance(entry, dict)
        )
    need_unresolved = need_bytes > 0 and peer_connected
    runtime_error = bool(error) or state == "error"
    healthy = (
        state not in ("error", "unknown", "")
        and not runtime_error
        and not need_unresolved
    )
    if runtime_error:
        status = "ERROR"
    elif not healthy:
        status = "UNKNOWN" if state in ("unknown", "") else "DEGRADED"
    else:
        status = "OK"

    if error or state in ("error", "unknown", "") or (global_bytes == 0 and global_files == 0):
        completion_pct: float | int = 0
    elif global_bytes > 0:
        completion_pct = round(
            max(0.0, min(100.0, 100.0 * (global_bytes - need_bytes) / global_bytes)), 2
        )
    else:
        completion_pct = round(
            max(0.0, min(100.0, 100.0 * (global_files - need_files) / global_files)), 2
        )
    return {
        "state": state,
        "error": error,
        "pull_errors": errors,
        "watch_error": watch_error,
        "invalid": invalid,
        "global_files": global_files,
        "local_files": local_files,
        "global_bytes": global_bytes,
        "local_bytes": local_bytes,
        "need_bytes": need_bytes,
        "need_files": need_files,
        "healthy": healthy,
        "completion_pct": completion_pct,
        "status": status,
    }


def cmd_render(args: argparse.Namespace) -> int:
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    holder_of: dict[str, str | None] = {}
    for name in continuous_stacks(stacks, cfg):
        holder_of[name] = args.holder or args.identity
    root, meta = build_config_xml(
        identity=args.identity,
        cfg=cfg,
        stacks=stacks,
        infra=infra,
        holder_of=holder_of,
    )
    xml_text = pretty_xml(root)
    # Validate parse
    ET.fromstring(xml_text)
    out = Path(args.output) if args.output else None
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(xml_text, encoding="utf-8")
        meta_path = out.with_suffix(".meta.json")
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "config": str(out), "meta": str(meta_path)}))
    else:
        sys.stdout.write(xml_text)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    cc = continuous_cfg(cfg)
    config_dir = expand_path(cc["config_dir"])
    status_dir = expand_path(cc["status_dir"])
    config_dir.mkdir(parents=True, exist_ok=True)
    status_dir.mkdir(parents=True, exist_ok=True)

    cont = continuous_stacks(stacks, cfg)
    if not cont:
        print(json.dumps({"ok": True, "stacks": [], "note": "no continuous stacks"}))
        return 0

    holder_of: dict[str, str | None] = {}
    all_peers: set[str] = set()
    for name, info in cont.items():
        carriers = list(info["stack"].get("carriers") or [])
        holder_of[name] = args.holder or discover_holder(name, cfg, carriers, args.identity)
        all_peers.update(carriers)

    # Fail closed before writing markers/config when the daemon cannot write data_path:
    # a created .stfolder alone cannot unblock pulls owned by another UID.
    local_cont = {
        name: info for name, info in cont.items()
        if args.identity in (info["stack"].get("carriers") or [])
    }
    daemon_identity = check_syncthing_identity(local_cont)
    helper_timeout = helper_timeout_sec(cfg)

    # Persist our real Syncthing device ID so peer carriers can discover it via /api/v1/replication
    real_local = local_device_id_from_home(config_dir)
    if real_local:
        (status_dir / "device-id.txt").write_text(real_local + "\n", encoding="utf-8")

    peer_ids = discover_peer_device_ids(
        identity=args.identity,
        peers=all_peers,
        infra=infra,
        cfg=cfg,
        status_dir=status_dir,
    )

    # Ensure folder markers BEFORE Syncthing (re)starts so no folder hits
    # `folder marker missing (this indicates potential data loss)`.
    ensure_folder_markers(cont, cfg, config_dir)
    config_path = active_config_path(config_dir)
    old_xml = read_config_text(config_path, timeout=helper_timeout)
    existing_apikey = _apikey_from_xml_text(old_xml)
    root, meta = build_config_xml(
        identity=args.identity,
        cfg=cfg,
        stacks=stacks,
        infra=infra,
        holder_of=holder_of,
        peer_device_ids=peer_ids,
        require_real_ids=True,
        apikey=existing_apikey or secrets.token_hex(16),
    )
    xml_text = pretty_xml(root)
    ET.fromstring(xml_text)  # syntax check

    # Write into Syncthing's active config dir (/var/syncthing/config/config.xml for Docker container)
    config_changed = old_xml != xml_text
    if config_changed:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        write_config_text(config_path, xml_text, timeout=helper_timeout)
        if config_path != config_dir / "config.xml":
            write_config_text(config_dir / "config.xml", xml_text, timeout=helper_timeout)
        # Reload fluid-syncthing container so it picks up updated devices/folders/apikey
        subprocess.run(
            ["docker", "restart", "fluid-syncthing"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    # Final safety net: never leave an empty GUI apikey (403 on every /rest/* call).
    apikey = (
        ensure_apikey(config_path, timeout=helper_timeout)
        or existing_apikey
        or secrets.token_hex(16)
    )
    ensure_folder_markers(cont, cfg, config_dir)
    (config_dir / "fluid-meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )

    # Ensure data paths + markers for local folders, and report real DB status
    gui = cc["gui_addr"]
    for name, info in cont.items():
        st, rep = info["stack"], info["replication"]
        carriers = list(st.get("carriers") or [])
        holder = holder_of[name] or args.identity
        window = (
            successors_of(carriers, holder, successor_window_k(cfg))
            if holder in carriers
            else []
        )
        if args.identity != holder and args.identity not in window:
            # Remove stale status if we left the window
            stale = status_dir / f"{name}.json"
            if stale.exists() and not args.keep_stale:
                stale.unlink()
            continue
        try:
            path = resolve_data_path(name, st, rep)
        except ValueError as e:
            print(json.dumps({"ok": False, "stack": name, "error": str(e)}))
            return 1
        ensure_folder_marker(
            path,
            marker_name_for(config_path, folder_id(name)),
            stack=st,
            stack_name=name,
        )
        ftype = "sendonly" if args.identity == holder else "receiveonly"
        peers = [p for p in [holder, *window] if p != args.identity]
        fid = folder_id(name)
        ensure_ignore_file(
            path,
            daemon_identity=daemon_identity,
            declared=declared_ignore_patterns(st, rep, cfg),
            folder=fid,
            gui_addr=gui,
            apikey=apikey,
            stack_name=name,
            timeout=helper_timeout,
        )
        db = probe_db_status(gui, apikey, fid)
        health = folder_health(db, probe_connections(gui, apikey) if db is not None else None)
        latencies: dict[str, Any] = {
            p: (0.0 if health["healthy"] and health["need_bytes"] == 0 else None)
            for p in peers
        }
        write_status(
            status_dir,
            name,
            {
                "stack": name,
                "mode": "continuous",
                "folder_id": fid,
                "data_path": str(path),
                "folder_type": ftype,
                "holder": holder,
                "successors": window,
                "peers": peers,
                "interval_sec": rep.get("interval_sec"),
                "latency_sec": latencies,
                "completion_pct": health["completion_pct"],
                "healthy": health["healthy"],
                "status": health["status"],
                "state": health["state"],
                "error": health["error"],
                "global_files": health["global_files"],
                "local_files": health["local_files"],
                "global_bytes": health["global_bytes"],
                "local_bytes": health["local_bytes"],
                "need_bytes": health["need_bytes"],
                "syncthing_reachable": db is not None,
                "updated_at": utc_now(),
            },
        )

    # Remove status files for stacks that left continuous mode
    active = set(cont)
    for f in status_dir.glob("*.json"):
        if f.stem not in active:
            f.unlink()

    print(
        json.dumps(
            {
                "ok": True,
                "config": str(config_path),
                "status_dir": str(status_dir),
                "stacks": list(cont),
                "identity": args.identity,
            },
            indent=2,
        )
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg, stacks = load_cfg(), load_stacks()
    cc = continuous_cfg(cfg)
    status_dir = expand_path(cc["status_dir"])
    config_dir = expand_path(cc["config_dir"])
    gui = cc["gui_addr"]
    apikey = config_apikey(config_dir) or hashlib.sha256(
        f"fluid-gui:{args.identity}".encode()
    ).hexdigest()[:32]

    names = [args.stack] if args.stack else list(continuous_stacks(stacks, cfg))
    report = []
    unhealthy: list[str] = []
    for name in names:
        path = status_dir / f"{name}.json"
        base = (
            json.loads(path.read_text(encoding="utf-8"))
            if path.exists()
            else {
                "stack": name,
                "mode": "continuous",
                "latency_sec": {},
                "missing_status_file": True,
            }
        )
        fid = base.get("folder_id") or folder_id(name)
        db = probe_db_status(gui, apikey, fid)
        health = folder_health(db, probe_connections(gui, apikey) if db is not None else None)
        local_cont = {
            n: i for n, i in continuous_stacks(stacks, cfg).items()
            if args.identity in (i["stack"].get("carriers") or [])
        }
        identity_problem = syncthing_identity_error(local_cont)
        if identity_problem:
            health["error"] = "; ".join(p for p in (health["error"], identity_problem) if p)
            health["status"] = "ERROR"
            health["healthy"] = False
        peers = base.get("peers") or base.get("successors") or []
        latencies = {
            p: (0.0 if health["healthy"] and health["need_bytes"] == 0 else None)
            for p in peers
        }
        base.update(health)
        base["latency_sec"] = latencies
        base["updated_at"] = utc_now()
        base["syncthing_reachable"] = db is not None
        write_status(status_dir, name, base)
        report.append(base)
        if not health["healthy"]:
            unhealthy.append(f"{name}({health['status']}: {health['state']} {health['error']})".strip())

    if args.stack and len(report) == 1:
        print(json.dumps(report[0], indent=2))
    else:
        print(json.dumps({"identity": args.identity, "stacks": report}, indent=2))
    if unhealthy:
        print(f"continuous status DEGRADED: {', '.join(unhealthy)}", file=sys.stderr)
        return 1
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    stacks = load_stacks()
    cfg = load_cfg()
    cont = continuous_stacks(stacks, cfg)
    rows = []
    for name, info in cont.items():
        rep = info["replication"]
        rows.append(
            {
                "stack": name,
                "data_path": rep.get("data_path"),
                "interval_sec": rep.get("interval_sec"),
                "carriers": (info["stack"].get("carriers") or []),
                "k": successor_window_k(cfg),
            }
        )
    print(json.dumps(rows, indent=2))
    return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="continuous.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("list")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("render")
    s.add_argument("--identity", required=True)
    s.add_argument("--holder", default=None)
    s.add_argument("--output", default="")
    s.set_defaults(func=cmd_render)

    s = sub.add_parser("apply")
    s.add_argument("--identity", required=True)
    s.add_argument("--holder", default=None, help="override holder for all stacks")
    s.add_argument("--keep-stale", action="store_true")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("status")
    s.add_argument("--identity", required=True)
    s.add_argument("--stack", default="")
    s.set_defaults(func=cmd_status)

    args = p.parse_args()
    argv = [args.cmd] + [a for a in sys.argv[2:]]
    fluidlog.session_start("continuous.py", argv)
    fluidlog.step("continuous cmd=%s", args.cmd)
    try:
        rc = int(args.func(args))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        fluidlog.session_end(code)
        raise
    except RuntimeError as exc:
        fluidlog.fail(str(exc), rc=1)
        fluidlog.session_end(1)
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except Exception as exc:  # noqa: BLE001
        fluidlog.fail(f"unhandled: {exc}", rc=1)
        fluidlog.session_end(1)
        raise
    fluidlog.session_end(rc)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
