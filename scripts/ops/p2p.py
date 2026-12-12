#!/usr/bin/env python3
"""Fluid P2P client helpers for bash (pull / hold / release / K-window successor)."""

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
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import fluid_logging as fluidlog
from window import (
    closer_successors,
    decide_relay,
    in_successor_window,
    replication_of,
    successor_window_k,
    successors_of,
)

FULL_LINE_COMMENT = re.compile(r"^[ \t]*//")


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    p = Path(os.environ.get("FLUID_INFRA", ROOT / "assets" / "infras.json"))
    if p.suffix == ".jsonc":
        return parse_jsonc(p)
    return json.loads(p.read_text(encoding="utf-8"))


def api_port(cfg: dict[str, Any]) -> int:
    return int(
        os.environ.get("FLUID_LISTEN_PORT")
        or (cfg.get("api") or {}).get("listen_port")
        or 7676
    )


def http_timeout(cfg: dict[str, Any]) -> float:
    return float(
        os.environ.get("FLUID_HTTP_TIMEOUT_SEC")
        or (cfg.get("api") or {}).get("http_timeout_sec")
        or 2.0
    )


def ttl_sec(cfg: dict[str, Any]) -> float:
    return float(
        os.environ.get("FLUID_TTL_SEC") or (cfg.get("sync") or {}).get("ttl_sec") or 45
    )


def peer_base(infra: dict[str, Any], cfg: dict[str, Any], name: str) -> str | None:
    meta = (infra.get("infras") or {}).get(name) or {}
    host = meta.get("magicdns") or ((meta.get("tailscale_ips") or [None])[0])
    if not host:
        return None
    return f"http://{host}:{api_port(cfg)}"


def api_token() -> str:
    """FLUID_DEPLOY_TOKEN from env (assets/.env) only — never fluid.jsonc."""
    return (os.environ.get("FLUID_DEPLOY_TOKEN") or "").strip()


def http_json(
    url: str, method: str = "GET", body: dict | None = None, timeout: float = 2.0
) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    token = api_token()
    if token:
        headers["X-Fluid-Token"] = token
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    # Never log token / body secrets — URL path + method only.
    # Probe noise stays at DEBUG; cmd_* steps log NOTICE for hold/release/deploy.
    safe_url = fluidlog.redact(url)
    fluidlog.debug("api %s %s", method, safe_url)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            fluidlog.debug("api %s %s ok", method, safe_url)
            return json.loads(raw) if raw else {}
    except Exception as exc:
        fluidlog.debug("api %s %s failed: %s", method, safe_url, exc)
        raise


def try_get(url: str, timeout: float) -> dict[str, Any] | None:
    try:
        return http_json(url, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def fetch_lease(service: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """GET /leases/{service} from local Fluid API (authoritative for this node)."""
    local = f"http://127.0.0.1:{api_port(cfg)}"
    timeout = http_timeout(cfg)
    lease = try_get(f"{local}/leases/{service}", timeout)
    if lease:
        return lease
    st = try_get(f"{local}/status/{service}", timeout)
    return st or {"service": service, "holder": None, "epoch": 0, "max_epoch": 0}


def mesh_max_epoch(
    service: str,
    identity: str,
    cfg: dict[str, Any],
    infra: dict[str, Any],
    stacks: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """High-water epoch across local API + all carriers (for fencing)."""
    local = fetch_lease(service, cfg)
    max_ep = int(local.get("max_epoch") or local.get("epoch") or 0)
    st = (stacks.get("stacks") or {}).get(service) or {}
    carriers = list(st.get("carriers") or [])
    timeout = http_timeout(cfg)
    probes = {"local": local}
    for peer in carriers:
        if peer == identity:
            continue
        base = peer_base(infra, cfg, peer)
        if not base:
            continue
        rem = try_get(f"{base}/leases/{service}", timeout) or try_get(
            f"{base}/status/{service}", timeout
        )
        if not rem:
            continue
        probes[peer] = rem
        ep = int(rem.get("max_epoch") or rem.get("epoch") or 0)
        max_ep = max(max_ep, ep)
    return max_ep, {
        "max_epoch": max_ep,
        "probes": {
            k: {
                "epoch": v.get("epoch"),
                "max_epoch": v.get("max_epoch"),
                "holder": v.get("holder"),
                "source": v.get("source"),
            }
            for k, v in probes.items()
        },
    }


def next_fence_epoch(max_ep: int) -> int:
    """Acquire epoch must be exactly server/mesh max_epoch + 1."""
    return int(max_ep) + 1


def cmd_pull_upstream(args: argparse.Namespace) -> int:
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    st = (stacks.get("stacks") or {}).get(args.service) or {}
    carriers = list(st.get("carriers") or [])
    placement = st.get("placement") or "single-writer"
    if placement == "replicated":
        print(json.dumps({"action": "allow", "reason": "replicated"}))
        return 0
    if args.identity not in carriers:
        print(json.dumps({"action": "refuse", "reason": "not_in_carriers"}))
        return 2
    timeout = http_timeout(cfg)
    # Probe ALL carriers (not only upstream) — preferred node must see a live successor
    for peer in carriers:
        if peer == args.identity:
            continue
        base = peer_base(infra, cfg, peer)
        if not base:
            continue
        st_resp = try_get(f"{base}/status/{args.service}", timeout)
        if not st_resp:
            continue
        holder = st_resp.get("holder")
        status = st_resp.get("status")
        source = st_resp.get("source")
        if (
            holder
            and holder != args.identity
            and status in ("running", "starting")
            and source == "local"
        ):
            print(
                json.dumps(
                    {
                        "action": "skip",
                        "holder": holder,
                        "epoch": st_resp.get("epoch"),
                        "peer": peer,
                    }
                )
            )
            return 10
    print(json.dumps({"action": "start", "reason": "no_remote_local_holder"}))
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
    if (
        st
        and st.get("holder") == args.holder
        and st.get("status") in ("running", "starting")
    ):
        print(json.dumps({"orphan": False, "status": st}))
        return 1
    print(json.dumps({"orphan": True, "probe": st}))
    return 0


def cmd_hold(args: argparse.Namespace) -> int:
    fluidlog.step(
        "hold service=%s identity=%s status=%s",
        args.service,
        args.identity,
        args.status,
    )
    """Acquire via Fluid API only — fencing epoch = mesh max_epoch + 1."""
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    base = peer_base(infra, cfg, args.identity) or f"http://127.0.0.1:{api_port(cfg)}"
    local = f"http://127.0.0.1:{api_port(cfg)}"
    # Always ask the API (never invent epoch from a client-side state file)
    lease = fetch_lease(args.service, cfg)
    max_ep, mesh_meta = mesh_max_epoch(args.service, args.identity, cfg, infra, stacks)
    server_holder = lease.get("holder")
    server_epoch = int(lease.get("epoch") or 0)

    if args.epoch is not None:
        fence_epoch = int(args.epoch)
    elif (
        server_holder == args.identity
        and lease.get("source") == "local"
        and server_epoch > 0
    ):
        # Same-holder status refresh (starting→running)
        fence_epoch = server_epoch
    else:
        fence_epoch = next_fence_epoch(max_ep)

    is_refresh = (
        server_holder == args.identity
        and lease.get("source") == "local"
        and fence_epoch == server_epoch
        and server_epoch > 0
    )
    if not is_refresh and fence_epoch <= max_ep:
        print(
            json.dumps(
                {
                    "error": "fencing_refused",
                    "reason": "epoch must be > mesh max_epoch",
                    "max_epoch": max_ep,
                    "proposed": fence_epoch,
                    "mesh": mesh_meta,
                }
            ),
            file=sys.stderr,
        )
        return 409

    body: dict[str, Any] = {
        "service": args.service,
        "holder": args.identity,
        "status": args.status,
        "epoch": fence_epoch,
    }
    try:
        out = http_json(
            f"{local}/hold", method="POST", body=body, timeout=http_timeout(cfg)
        )
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:500]
        print(json.dumps({"error": detail, "http_code": e.code}), file=sys.stderr)
        return e.code if e.code else 1
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        try:
            out = http_json(
                f"{base}/hold", method="POST", body=body, timeout=http_timeout(cfg)
            )
        except urllib.error.HTTPError as e2:
            detail = e2.read().decode("utf-8", errors="replace")[:500]
            print(json.dumps({"error": detail, "http_code": e2.code}), file=sys.stderr)
            return e2.code if e2.code else 1
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            OSError,
        ) as e2:
            print(json.dumps({"error": str(e), "fallback": str(e2)}), file=sys.stderr)
            return 1
    print(json.dumps(out))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    fluidlog.step(
        "release service=%s identity=%s force=%s",
        args.service,
        args.identity,
        bool(getattr(args, "force", False)),
    )
    cfg = load_cfg()
    local = f"http://127.0.0.1:{api_port(cfg)}"
    body: dict[str, Any] = {"service": args.service, "holder": args.identity}
    if getattr(args, "force", False):
        body["force"] = True
    try:
        out = http_json(
            f"{local}/release", method="POST", body=body, timeout=http_timeout(cfg)
        )
        print(json.dumps(out))
        return 0
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1


def cmd_remote_release(args: argparse.Namespace) -> int:
    """Ask peer to fully step down (lease + compose) via POST /step-down.

    Falls back to force /release (lease only) if peer has no /step-down yet.
    """
    fluidlog.step(
        "remote-release service=%s peer=%s identity=%s",
        args.service,
        args.peer,
        args.identity,
    )
    cfg, infra = load_cfg(), load_infra()
    base = peer_base(infra, cfg, args.peer)
    if not base:
        print(json.dumps({"error": "no_peer_base", "peer": args.peer}), file=sys.stderr)
        return 1
    # Compose down can take minutes — do not use the short probe timeout
    timeout = max(120.0, http_timeout(cfg) * 10)
    body = {
        "service": args.service,
        "reason": "remote_migrate",
        "requester": args.identity,
    }
    try:
        out = http_json(
            f"{base}/step-down", method="POST", body=body, timeout=timeout
        )
        print(json.dumps(out))
        if out.get("ok") is False:
            return 1
        return 0
    except urllib.error.HTTPError as e:
        if e.code != 404:
            detail = e.read().decode("utf-8", errors="replace")[:500]
            print(
                json.dumps(
                    {"error": detail, "http_code": e.code, "peer": args.peer}
                ),
                file=sys.stderr,
            )
            return e.code if e.code else 1
        # Legacy peer: lease-only force release (compose may remain — caller verifies)
        fluidlog.warning(
            "remote-release: peer %s has no /step-down — fallback force /release",
            args.peer,
        )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e), "peer": args.peer}), file=sys.stderr)
        return 1

    try:
        out = http_json(
            f"{base}/release",
            method="POST",
            body={
                "service": args.service,
                "holder": args.identity,
                "force": True,
            },
            timeout=timeout,
        )
        out["warning"] = "lease_only_fallback_no_step_down"
        print(json.dumps(out))
        return 0
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e), "peer": args.peer}), file=sys.stderr)
        return 1


def cmd_mesh_align(args: argparse.Namespace) -> int:
    """Report local holders across carriers; exit 1 if dual-writer or unexpected.

    --expect HOLDER: that peer (or none) should be the sole source=local holder.
    """
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    st = (stacks.get("stacks") or {}).get(args.service) or {}
    carriers = list(st.get("carriers") or [])
    timeout = http_timeout(cfg)
    locals_found: list[dict[str, Any]] = []
    probes: list[dict[str, Any]] = []
    for peer in carriers:
        base = peer_base(infra, cfg, peer)
        if not base:
            probes.append({"peer": peer, "reachable": False, "error": "no_base"})
            continue
        rem = try_get(f"{base}/status/{args.service}", timeout) or try_get(
            f"{base}/leases/{args.service}", timeout
        )
        if not rem:
            probes.append({"peer": peer, "reachable": False})
            continue
        row = {
            "peer": peer,
            "reachable": True,
            "holder": rem.get("holder"),
            "status": rem.get("status"),
            "source": rem.get("source"),
            "epoch": rem.get("epoch"),
        }
        probes.append(row)
        if rem.get("source") == "local" and rem.get("holder") and rem.get(
            "status"
        ) in ("running", "starting"):
            locals_found.append(row)

    expect = (args.expect or "").strip() or None
    dual = len(locals_found) > 1
    unexpected = False
    if expect == "none":
        unexpected = len(locals_found) > 0
    elif expect:
        unexpected = not (
            len(locals_found) == 1 and locals_found[0].get("holder") == expect
        )
    else:
        # Default: at most one local holder
        unexpected = dual

    # Doctrine: unreachable peer = unknown = dirty (never treat as clean).
    # Escape hatch only: FLUID_MESH_ALLOW_UNREACHABLE=1 (logged in report).
    unreachable = [p for p in probes if not p.get("reachable")]
    allow_unreach = (os.environ.get("FLUID_MESH_ALLOW_UNREACHABLE") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    unknown_dirty = len(unreachable) > 0 and not allow_unreach

    report = {
        "service": args.service,
        "expect": expect,
        "local_holders": locals_found,
        "probes": probes,
        "unreachable": [p.get("peer") for p in unreachable],
        "dual_writer": dual,
        "unknown_dirty": unknown_dirty,
        "allow_unreachable": allow_unreach,
        "aligned": (not dual) and (not unexpected) and (not unknown_dirty),
    }
    print(json.dumps(report, indent=2))
    return 0 if report["aligned"] else 1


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


def cmd_where(args: argparse.Namespace) -> int:
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    carriers = list(
        ((stacks.get("stacks") or {}).get(args.service) or {}).get("carriers") or []
    )
    peers = carriers or list((infra.get("infras") or {}).keys())
    timeout = http_timeout(cfg)
    found: list[dict[str, Any]] = []
    for name in peers:
        base = peer_base(infra, cfg, name)
        if not base:
            found.append({"peer": name, "error": "no_base"})
            continue
        st = try_get(f"{base}/status/{args.service}", timeout)
        if not st:
            found.append({"peer": name, "reachable": False})
            continue
        found.append(
            {
                "peer": name,
                "reachable": True,
                "holder": st.get("holder"),
                "status": st.get("status"),
                "epoch": st.get("epoch"),
                "source": st.get("source"),
            }
        )
    holder = None
    for row in found:
        if row.get("holder") and row.get("status") in ("running", "starting"):
            holder = row["holder"]
            break
    if args.holder_only:
        print(holder or "none")
        return 0 if holder else 1
    print(
        json.dumps(
            {"service": args.service, "holder": holder, "probes": found}, indent=2
        )
    )
    return 0


def cmd_watch_successor(args: argparse.Namespace) -> int:
    """K-window: if holder silent and no closer living successor → take|wait."""
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    st = (stacks.get("stacks") or {}).get(args.service) or {}
    if (st.get("placement") or "single-writer") == "replicated":
        print(json.dumps({"action": "noop", "reason": "replicated"}))
        return 0
    carriers = list(st.get("carriers") or [])
    if args.identity not in carriers:
        print(json.dumps({"action": "noop", "reason": "not_carrier"}))
        return 0

    k = successor_window_k(cfg)
    timeout = http_timeout(cfg)
    local = f"http://127.0.0.1:{api_port(cfg)}"
    sig = try_get(f"{local}/status/{args.service}", timeout) or {}
    holder = sig.get("holder")
    if not holder:
        # No local signal — assume preferred upstream (first carrier before us)
        try:
            idx = carriers.index(args.identity)
        except ValueError:
            print(json.dumps({"action": "noop", "reason": "not_carrier"}))
            return 0
        if idx == 0:
            print(json.dumps({"action": "noop", "reason": "no_predecessor"}))
            return 0
        # Prefer last known window: any prior carrier that should have been signaling us
        holder = carriers[max(0, idx - k)]

    if holder == args.identity:
        print(json.dumps({"action": "noop", "reason": "am_holder", "k": k}))
        return 0

    if not in_successor_window(carriers, holder, args.identity, k):
        print(
            json.dumps(
                {
                    "action": "noop",
                    "reason": "outside_window",
                    "holder": holder,
                    "k": k,
                    "window": successors_of(carriers, holder, k),
                }
            )
        )
        return 0

    # Probe holder
    holder_alive = False
    base = peer_base(infra, cfg, holder)
    if base:
        remote = try_get(f"{base}/status/{args.service}", timeout)
        if (
            remote
            and remote.get("holder") == holder
            and remote.get("source") == "local"
        ):
            holder_alive = True
        elif remote and remote.get("holder") == holder and remote.get("fresh") is True:
            holder_alive = True

    # Fresh local signal from holder also means alive path recently
    if (
        not holder_alive
        and sig.get("holder") == holder
        and sig.get("fresh") is True
        and sig.get("source") == "signal"
    ):
        holder_alive = True

    alive_between: dict[str, bool] = {}
    for peer in closer_successors(carriers, holder, args.identity):
        pbase = peer_base(infra, cfg, peer)
        alive = False
        if pbase:
            rem = try_get(f"{pbase}/status/{args.service}", timeout)
            if rem and rem.get("source") == "local" and rem.get("holder") == peer:
                alive = True
            elif rem and rem.get("holder") == peer and rem.get("fresh") is True:
                alive = True
        alive_between[peer] = alive

    decision = decide_relay(
        carriers=carriers,
        identity=args.identity,
        holder=holder,
        k=k,
        holder_alive=holder_alive,
        alive_between=alive_between,
    )
    decision["replication"] = replication_of(st, cfg)

    if decision.get("action") != "take":
        print(json.dumps(decision))
        return 0

    # Confirm orphan across peers before take
    args.holder = holder
    rc = cmd_confirm_orphan(args)
    if rc == 0:
        # Also ensure closer successors still look dead
        for peer, is_alive in alive_between.items():
            if is_alive:
                print(
                    json.dumps(
                        {
                            "action": "wait",
                            "holder": peer,
                            "reason": "closer_successor_alive",
                        }
                    )
                )
                return 0
        print(json.dumps({**decision, "confirmed": True}))
        return 0
    print(json.dumps({"action": "wait", "holder": holder, "reason": "confirm_failed"}))
    return 0


def cmd_signal_push(args: argparse.Namespace) -> int:
    """Push heartbeat to K successors (or explicit --to list) via local /signal fanout."""
    cfg, stacks, _infra = load_cfg(), load_stacks(), load_infra()
    st = (stacks.get("stacks") or {}).get(args.service) or {}
    carriers = list(st.get("carriers") or [])
    k = successor_window_k(cfg)
    recipients = [x for x in (args.to or "").split(",") if x] or successors_of(
        carriers, args.identity, k
    )
    local = f"http://127.0.0.1:{api_port(cfg)}"
    body = {
        "service": args.service,
        "holder": args.identity,
        "epoch": args.epoch,
        "timestamp": utc_now(),
        "status": args.status,
        "recipients": recipients,
        "fanout": True,
    }
    try:
        out = http_json(
            f"{local}/signal", method="POST", body=body, timeout=http_timeout(cfg)
        )
        print(json.dumps({"recipients": recipients, "k": k, "result": out}, indent=2))
        return 0
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1


def cmd_reload(args: argparse.Namespace) -> int:
    cfg = load_cfg()
    local = f"http://127.0.0.1:{api_port(cfg)}"
    body = {"notify": not args.no_notify}
    try:
        out = http_json(
            f"{local}/reload", method="POST", body=body, timeout=http_timeout(cfg)
        )
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok", True) else 1
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1


def cmd_deploy_broadcast(args: argparse.Namespace) -> int:
    """POST /deploy to every peer in infras.json (and optionally self)."""
    cfg, infra = load_cfg(), load_infra()
    timeout = float(
        os.environ.get("FLUID_DEPLOY_TIMEOUT_SEC")
        or (cfg.get("deploy") or {}).get("timeout_sec")
        or 180
    )
    stacks = [s for s in (args.stacks or "").split(",") if s] or list(
        (cfg.get("deploy") or {}).get("default_stacks") or ["fluid"]
    )
    body = {
        "stacks": stacks,
        "git_sync": not args.no_git,
        "carry": not args.no_carry,
    }
    results = []
    peers = list((infra.get("infras") or {}).keys())
    for name in peers:
        if name == args.identity and args.skip_self:
            continue
        if name == args.identity:
            base = f"http://127.0.0.1:{api_port(cfg)}"
        else:
            base = peer_base(infra, cfg, name)
        if not base:
            results.append({"peer": name, "ok": False, "error": "no_base"})
            continue
        try:
            out = http_json(f"{base}/deploy", method="POST", body=body, timeout=timeout)
            results.append(
                {"peer": name, "ok": bool(out.get("ok", True)), "result": out}
            )
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:500]
            results.append(
                {
                    "peer": name,
                    "ok": False,
                    "error": detail or str(e),
                    "http_code": e.code,
                }
            )
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            OSError,
        ) as e:
            results.append({"peer": name, "ok": False, "error": str(e)})
    print(json.dumps({"stacks": stacks, "results": results}, indent=2))
    return 0 if all(r.get("ok") for r in results) else 1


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
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_release)

    s = sub.add_parser("remote-release")
    s.add_argument("--service", required=True)
    s.add_argument("--peer", required=True)
    s.add_argument("--identity", required=True)
    s.set_defaults(func=cmd_remote_release)

    s = sub.add_parser("mesh-align")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument(
        "--expect",
        default="",
        help="Expected sole local holder, or 'none' for fully released",
    )
    s.set_defaults(func=cmd_mesh_align)

    s = sub.add_parser("status")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--peer", default=None)
    s.add_argument("--local", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("where")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--holder-only", action="store_true")
    s.set_defaults(func=cmd_where)

    s = sub.add_parser("watch-successor")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.set_defaults(func=cmd_watch_successor)

    s = sub.add_parser("signal-push")
    s.add_argument("--service", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--to", default="", help="comma peers (default: K successors)")
    s.add_argument("--epoch", type=int, default=1)
    s.add_argument("--status", default="running")
    s.set_defaults(func=cmd_signal_push)

    s = sub.add_parser("reload")
    s.add_argument("--no-notify", action="store_true")
    s.set_defaults(func=cmd_reload)

    s = sub.add_parser("deploy-broadcast")
    s.add_argument("--identity", required=True)
    s.add_argument("--stacks", default="")
    s.add_argument("--skip-self", action="store_true")
    s.add_argument("--no-git", action="store_true")
    s.add_argument("--no-carry", action="store_true")
    s.set_defaults(func=cmd_deploy_broadcast)

    args = p.parse_args()
    argv = [args.cmd] + [a for a in sys.argv[2:]]
    fluidlog.session_start("p2p.py", argv)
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
