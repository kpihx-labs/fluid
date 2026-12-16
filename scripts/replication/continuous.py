#!/usr/bin/env python3
"""Continuous replication via Syncthing — config render / apply / status.

Doctrine (documented choice):
- single-writer process + P2P failover unchanged
- holder folder type = sendonly; successors = receiveonly
- one shared Syncthing home for all continuous stacks
- devices addressed over Tailscale MagicDNS :22000
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, SCRIPTS, ensure_import_path  # noqa: E402

ensure_import_path()


import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.dom import minidom

import fluid_logging as fluidlog
from window import replication_of, successor_window_k, successors_of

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
    p = Path(os.environ.get("FLUID_CONFIG", ROOT / "assets" / "fluid.jsonc"))
    return parse_jsonc(p) if p.exists() else {}


def load_stacks() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_STACKS", ROOT / "assets" / "stacks.jsonc"))
    return parse_jsonc(p)


def load_infra() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_INFRA", ROOT / "assets" / "infras.json"))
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
    """Read this peer's Syncthing device ID from an existing config if any."""
    cfg_path = home / "config.xml"
    if not cfg_path.is_file():
        return None
    try:
        root = ET.parse(cfg_path).getroot()
    except ET.ParseError:
        return None
    # Prefer <device> that matches folder introducer / first device with name
    for dev in root.findall("device"):
        did = (dev.get("id") or "").strip()
        if did and len(did.replace("-", "")) >= 40:
            # Syncthing local device is usually listed; use first long id as fallback
            name = (dev.get("name") or "").strip()
            if name:
                return did.replace("-", "")[:56] if "-" in did else did
    return None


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
    for peer in sorted(needed):
        if peer == identity and real_local:
            did = real_local
        else:
            did = device_id_for(peer)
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
            ET.SubElement(
                folder,
                "device",
                id=device_id_for(peer),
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
    ET.SubElement(gui, "apikey").text = hashlib.sha256(
        f"fluid-gui:{identity}".encode()
    ).hexdigest()[:32]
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


def probe_syncthing(
    gui_addr: str, apikey: str, folder: str, timeout: float = 2.0
) -> dict[str, Any] | None:
    base = gui_addr if "://" in gui_addr else f"http://{gui_addr}"
    url = f"{base}/rest/db/completion?folder={folder}"
    req = urllib.request.Request(
        url, headers={"X-API-Key": apikey, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        OSError,
    ):
        return None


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
    for name in cont:
        holder_of[name] = args.holder or args.identity

    root, meta = build_config_xml(
        identity=args.identity,
        cfg=cfg,
        stacks=stacks,
        infra=infra,
        holder_of=holder_of,
    )
    xml_text = pretty_xml(root)
    ET.fromstring(xml_text)  # syntax check

    config_path = config_dir / "config.xml"
    # Reconcile: write new config; drop status for stacks no longer continuous
    config_path.write_text(xml_text, encoding="utf-8")
    (config_dir / "fluid-meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )

    # Ensure data paths + .stfolder markers for local folders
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
        path.mkdir(parents=True, exist_ok=True)
        try:
            (path / ".stfolder").mkdir(exist_ok=True)
        except PermissionError:
            pass
        ftype = "sendonly" if args.identity == holder else "receiveonly"
        peers = [p for p in [holder, *window] if p != args.identity]
        write_status(
            status_dir,
            name,
            {
                "stack": name,
                "mode": "continuous",
                "folder_id": folder_id(name),
                "data_path": str(path),
                "folder_type": ftype,
                "holder": holder,
                "successors": window,
                "peers": peers,
                "interval_sec": rep.get("interval_sec"),
                "latency_sec": {p: None for p in peers},
                "completion_pct": {p: None for p in peers},
                "updated_at": utc_now(),
                "note": "latencies filled by `continuous-sync.sh status` when Syncthing GUI is up",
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
    gui = cc["gui_addr"]
    apikey = hashlib.sha256(f"fluid-gui:{args.identity}".encode()).hexdigest()[:32]

    names = [args.stack] if args.stack else list(continuous_stacks(stacks, cfg))
    report = []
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
        # Per-device completion from Syncthing if up
        latencies = dict(base.get("latency_sec") or {})
        completion = dict(base.get("completion_pct") or {})
        for peer in base.get("peers") or base.get("successors") or []:
            # global folder completion (no per-device without device param)
            comp = probe_syncthing(gui, apikey, fid)
            if comp is not None:
                completion[peer] = comp.get("completion")
                # Syncthing does not expose RTT here; use needBytes as lag proxy
                need = float(comp.get("needBytes") or 0)
                # heuristic: 0 need ⇒ synced (latency ~0); else unknown
                latencies[peer] = 0.0 if need == 0 else None
            else:
                latencies.setdefault(peer, None)
                completion.setdefault(peer, None)
        base["latency_sec"] = latencies
        base["completion_pct"] = completion
        base["updated_at"] = utc_now()
        base["syncthing_reachable"] = any(
            v is not None for v in completion.values()
        ) or (probe_syncthing(gui, apikey, fid) is not None)
        write_status(status_dir, name, base)
        report.append(base)

    if args.stack and len(report) == 1:
        print(json.dumps(report[0], indent=2))
    else:
        print(json.dumps({"identity": args.identity, "stacks": report}, indent=2))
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
    except Exception as exc:  # noqa: BLE001
        fluidlog.fail(f"unhandled: {exc}", rc=1)
        fluidlog.session_end(1)
        raise
    fluidlog.session_end(rc)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
