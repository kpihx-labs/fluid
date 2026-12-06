#!/usr/bin/env python3
"""Fluid P2P client helpers for bash (pull / hold / release / successor push)."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FULL_LINE_COMMENT = re.compile(r"^[ \t]*//")
ROOT = Path(__file__).resolve().parents[1]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_jsonc(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not FULL_LINE_COMMENT.match(ln)]
    return json.loads("\n".join(lines))


def load_cfg() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_CONFIG", ROOT / "assets" / "fluid.jsonc"))
    return parse_jsonc(p) if p.exists() else {}


def load_stacks() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_STACKS", ROOT / "assets" / "stacks.jsonc"))
    return parse_jsonc(p)


def load_infra() -> dict[str, Any]:
    p = Path(os.environ.get("FLUID_INFRA", ROOT / "assets" / "infra.json"))
    if p.suffix == ".jsonc":
        return parse_jsonc(p)
    return json.loads(p.read_text(encoding="utf-8"))


def api_port(cfg: dict[str, Any]) -> int:
    return int(os.environ.get("FLUID_LISTEN_PORT") or (cfg.get("api") or {}).get("listen_port") or 7676)


def http_timeout(cfg: dict[str, Any]) -> float:
    return float(
        os.environ.get("FLUID_HTTP_TIMEOUT_SEC")
        or (cfg.get("api") or {}).get("http_timeout_sec")
        or 2.0
    )


def ttl_sec(cfg: dict[str, Any]) -> float:
    return float(os.environ.get("FLUID_TTL_SEC") or (cfg.get("sync") or {}).get("ttl_sec") or 45)


def peer_base(infra: dict[str, Any], cfg: dict[str, Any], name: str) -> str | None:
    meta = (infra.get("infras") or {}).get(name) or {}
    host = meta.get("magicdns") or ((meta.get("tailscale_ips") or [None])[0])
    if not host:
        return None
    return f"http://{host}:{api_port(cfg)}"


def http_json(url: str, method: str = "GET", body: dict | None = None, timeout: float = 2.0) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def try_get(url: str, timeout: float) -> dict[str, Any] | None:
    try:
        return http_json(url, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def cmd_pull_upstream(args: argparse.Namespace) -> int:
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    st = (stacks.get("stacks") or {}).get(args.service) or {}
    carriers = list(st.get("carriers") or [])
    placement = st.get("placement") or "single-writer"
    if placement == "replicated":
        print(json.dumps({"action": "allow", "reason": "replicated"}))
        return 0
    try:
        idx = carriers.index(args.identity)
    except ValueError:
        print(json.dumps({"action": "refuse", "reason": "not_in_carriers"}))
        return 2
    timeout = http_timeout(cfg)
    for pred in carriers[:idx]:
        base = peer_base(infra, cfg, pred)
        if not base:
            continue
        st_resp = try_get(f"{base}/status/{args.service}", timeout)
        if not st_resp:
            continue
        holder = st_resp.get("holder")
        status = st_resp.get("status")
        if holder and status in ("running", "starting") and holder != args.identity:
            print(
                json.dumps(
                    {
                        "action": "skip",
                        "holder": holder,
                        "epoch": st_resp.get("epoch"),
                        "peer": pred,
                    }
                )
            )
            return 10
    print(json.dumps({"action": "start", "reason": "no_upstream_holder"}))
    return 0


def cmd_confirm_orphan(args: argparse.Namespace) -> int:
    """One pull confirm before relay. exit 0 = orphan confirmed (may take), 1 = still alive."""
    cfg, infra = load_cfg(), load_infra()
    timeout = float(
        os.environ.get("FLUID_PULL_CONFIRM_TIMEOUT_SEC")
        or (cfg.get("api") or {}).get("pull_confirm_timeout_sec")
        or http_timeout(cfg)
    )
    base = peer_base(infra, cfg, args.holder)
    if not base:
        print(json.dumps({"orphan": True, "reason": "no_peer_base"}))
        return 0
    st = try_get(f"{base}/status/{args.service}", timeout)
    if st and st.get("holder") == args.holder and st.get("status") in ("running", "starting"):
        print(json.dumps({"orphan": False, "status": st}))
        return 1
    print(json.dumps({"orphan": True, "probe": st}))
    return 0


def cmd_hold(args: argparse.Namespace) -> int:
    cfg, infra = load_cfg(), load_infra()
    base = peer_base(infra, cfg, args.identity) or f"http://127.0.0.1:{api_port(cfg)}"
    # Prefer localhost for self
    local = f"http://127.0.0.1:{api_port(cfg)}"
    body = {
        "service": args.service,
        "holder": args.identity,
        "status": args.status,
    }
    if args.epoch is not None:
        body["epoch"] = args.epoch
    try:
        out = http_json(f"{local}/hold", method="POST", body=body, timeout=http_timeout(cfg))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        # fallback magicdns self
        try:
            out = http_json(f"{base}/hold", method="POST", body=body, timeout=http_timeout(cfg))
        except Exception as e2:
            print(json.dumps({"error": str(e), "fallback": str(e2)}), file=sys.stderr)
            return 1
    print(json.dumps(out))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    cfg = load_cfg()
    local = f"http://127.0.0.1:{api_port(cfg)}"
    body = {"service": args.service, "holder": args.identity}
    try:
        out = http_json(f"{local}/release", method="POST", body=body, timeout=http_timeout(cfg))
        print(json.dumps(out))
        return 0
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1


def cmd_status(args: argparse.Namespace) -> int:
    cfg, infra = load_cfg(), load_infra()
    target = args.peer or args.identity
    if args.local or target == args.identity:
        base = f"http://127.0.0.1:{api_port(cfg)}"
    else:
        base = peer_base(infra, cfg, target)
    if not base:
        print(json.dumps({"error": "no_peer_base"}))
        return 1
    st = try_get(f"{base}/status/{args.service}", http_timeout(cfg))
    print(json.dumps(st or {"error": "unreachable", "peer": target}))
    return 0 if st else 1


def cmd_watch_successor(args: argparse.Namespace) -> int:
    """If we are successor and push TTL expired → one confirm pull → print take|wait."""
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    st = (stacks.get("stacks") or {}).get(args.service) or {}
    if (st.get("placement") or "single-writer") == "replicated":
        print(json.dumps({"action": "noop", "reason": "replicated"}))
        return 0
    carriers = list(st.get("carriers") or [])
    try:
        idx = carriers.index(args.identity)
    except ValueError:
        print(json.dumps({"action": "noop", "reason": "not_carrier"}))
        return 0
    if idx == 0:
        print(json.dumps({"action": "noop", "reason": "no_predecessor"}))
        return 0
    pred = carriers[idx - 1]
    local = f"http://127.0.0.1:{api_port(cfg)}"
    sig = try_get(f"{local}/status/{args.service}", http_timeout(cfg))
    if not sig:
        print(json.dumps({"action": "probe", "predecessor": pred}))
        # treat as silence → confirm
        args.holder = pred
        return cmd_confirm_orphan(args)  # type: ignore[arg-type]

    # If signal says predecessor holds and fresh → wait
    if sig.get("holder") == pred and sig.get("fresh") is True:
        print(json.dumps({"action": "wait", "holder": pred, "epoch": sig.get("epoch")}))
        return 0
    if sig.get("holder") == pred and sig.get("fresh") is False:
        args.holder = pred
        rc = cmd_confirm_orphan(args)
        # remap: orphan True (rc0) → take
        if rc == 0:
            print(json.dumps({"action": "take", "from": pred}))
            return 0
        print(json.dumps({"action": "wait", "holder": pred}))
        return 0
    # No useful signal: probe predecessor once
    args.holder = pred
    rc = cmd_confirm_orphan(args)
    if rc == 0:
        print(json.dumps({"action": "take", "from": pred}))
        return 0
    print(json.dumps({"action": "wait", "holder": pred}))
    return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="p2p.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("pull-upstream")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.set_defaults(func=cmd_pull_upstream)

    s = sub.add_parser("confirm-orphan")
    s.add_argument("--service", required=True)
    s.add_argument("--holder", required=True)
    s.set_defaults(func=cmd_confirm_orphan)

    s = sub.add_parser("hold")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--status", default="running")
    s.add_argument("--epoch", type=int, default=None)
    s.set_defaults(func=cmd_hold)

    s = sub.add_parser("release")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.set_defaults(func=cmd_release)

    s = sub.add_parser("status")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--peer", default=None)
    s.add_argument("--local", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("watch-successor")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.set_defaults(func=cmd_watch_successor)

    args = p.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
