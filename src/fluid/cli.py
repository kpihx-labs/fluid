"""Fluid CLI — 8 orthogonal git-style groups, zero aliases, 100% parity with ops.registry."""

from __future__ import annotations

import sys

from fluid import __version__
from fluid.core import logging as fluidlog
from fluid.core.compose import tailscale_ready
from fluid.ops import placement
from fluid.replication.bundle import cmd_bundle_sync
from fluid.replication.snapshot import snapshot_push

HELP_TEXT = """Fluid — P2P meta-placement & multi-infra control plane

Usage:
  fluid [--version | -v] [--help | -h]
  fluid <group> [action|args]

Groups (8 orthogonal domains):
  status [overview|peers|leases|all|<stack>]   Inspect mesh, leases, or stack health
  status where <stack>                         Show active lease holder for <stack>
  status ready                                 Check Tailscale connectivity

  place <stack|all> [--soft|--force] [--yes]   Place stack(s) on this infra [--from <peer>]
  place adopt <stack>                          Adopt an already-running local compose stack
  place hold <stack>                           Acquire lease without running docker compose
  place release <stack|all>                    Stop stack(s) locally and release lease(s)
  place failback [stack]                       Sync and return held stack(s) to primary carrier

  sync snapshot <stack> [--dry-run] [-f]       Snapshot volumes and POST to K successors
  sync continuous [status|apply|list|render]   Manage Syncthing continuous replication
  sync bundle [stack] [--force|-f]             Push/pull external app bundles (SHA-256)
  sync prepull [stack]                         Pre-pull Docker images for standby stacks

  backup [stack|all]                           Run GPG-encrypted off-site backup(s)
  watch [--daemon]                             Reconcile leases, edges, bundles, failback

  config auto [on|off|status]                  Toggle or inspect auto-failover
  config reload                                Trigger mesh config reload
  config ci [validate|list|render]             Validate or inspect external CI contracts
  config notify test [msg]                     Send a test Telegram notification

  setup [install|status]                       Install or inspect systemd --user timers + Syncthing
  deploy [stack]                               Trigger remote/local deploy via Fluid API
"""


def _usage_error(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    print("Try 'fluid --help'.", file=sys.stderr)
    return 2


def _parse_place_flags(args: list[str]) -> tuple[str, bool, bool, bool, str] | None:
    stack = ""
    soft = False
    force = False
    yes = False
    from_peer = ""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("--force", "-f"):
            force = True
            i += 1
        elif tok == "--soft":
            soft = True
            i += 1
        elif tok in ("--yes", "-y"):
            yes = True
            i += 1
        elif tok == "--from":
            if i + 1 >= len(args):
                return None
            from_peer = args[i + 1]
            i += 2
        elif tok.startswith("-"):
            return None
        else:
            if stack:
                return None
            stack = tok
            i += 1
    return stack, soft, force, yes, from_peer


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if not args or args[0] in ("-h", "--help", "help"):
        print(HELP_TEXT.rstrip())
        return 0

    if args[0] in ("-v", "--version", "version"):
        print(f"fluid {__version__}")
        return 0

    group = args[0]
    rest = args[1:]

    if rest and rest[0] in ("-h", "--help"):
        print(HELP_TEXT.rstrip())
        return 0

    fluidlog.session_start("fluid", [group, *rest])

    if group == "status":
        sub = rest[0] if rest else "overview"
        if sub == "ready":
            return tailscale_ready()
        if sub == "where":
            if len(rest) < 2:
                return _usage_error("status where requires <stack>")
            return placement.cmd_where(rest[1])
        if sub in ("", "overview"):
            return placement.cmd_status_overview()
        if sub == "peers":
            return placement.cmd_peers()
        if sub == "leases":
            return placement.cmd_leases()
        if sub == "auto":
            return placement.cmd_auto("status")
        if sub == "all":
            return placement.cmd_check_all()
        return placement.cmd_check(sub)

    if group == "place":
        if not rest:
            return _usage_error("place requires <stack>|all|adopt|hold|release|failback")
        sub = rest[0]
        if sub == "all":
            parsed = _parse_place_flags(rest[1:])
            if parsed is None:
                return _usage_error("invalid flags for place all")
            _, soft, force, yes, _ = parsed
            return placement.cmd_place_all(soft=soft, force=force, yes=yes)
        if sub == "adopt":
            if len(rest) < 2:
                return _usage_error("place adopt requires <stack>")
            return placement.cmd_adopt(rest[1])
        if sub == "hold":
            if len(rest) < 2:
                return _usage_error("place hold requires <stack>")
            return placement.cmd_hold_only(rest[1])
        if sub == "release":
            if len(rest) < 2:
                return _usage_error("place release requires <stack>|all")
            return placement.cmd_release_all() if rest[1] == "all" else placement.cmd_release(rest[1])
        if sub == "failback":
            return placement.cmd_failback(rest[1] if len(rest) > 1 else "")
        parsed = _parse_place_flags(rest)
        if parsed is None or not parsed[0]:
            return _usage_error("usage: fluid place <stack> [--soft|--force] [--from <peer>] [--yes]")
        stack, soft, force, yes, from_peer = parsed
        return placement.cmd_place(stack, soft=soft, force=force, yes=yes, from_peer=from_peer)

    if group == "sync":
        if not rest:
            return _usage_error("sync requires snapshot|continuous|bundle|prepull")
        sub = rest[0]
        sub_rest = rest[1:]
        if sub == "snapshot":
            if not sub_rest or sub_rest[0].startswith("-"):
                return _usage_error("sync snapshot requires <stack>")
            flags = sub_rest[1:]
            unknown = [tok for tok in flags if tok not in ("--dry-run", "--force", "-f")]
            if unknown:
                return _usage_error("invalid flags for sync snapshot (expected [--dry-run] [--force|-f])")
            return snapshot_push(
                sub_rest[0],
                dry_run="--dry-run" in flags,
                force="--force" in flags or "-f" in flags,
            )
        if sub == "continuous":
            action = sub_rest[0] if sub_rest else "status"
            return placement.cmd_continuous(action, sub_rest[1:])
        if sub == "bundle":
            force = "--force" in sub_rest or "-f" in sub_rest
            positional = [tok for tok in sub_rest if tok not in ("--force", "-f")]
            if len(positional) > 1:
                return _usage_error("usage: fluid sync bundle [stack] [--force|-f]")
            return cmd_bundle_sync(positional[0] if positional else "", force=force)
        if sub == "prepull":
            return placement.cmd_prepull(sub_rest[0] if sub_rest else "")
        if sub == "prune-volumes":
            dry_run = "--dry-run" in sub_rest or "-n" in sub_rest
            unknown = [tok for tok in sub_rest if tok not in ("--dry-run", "-n")]
            if unknown:
                return _usage_error("usage: fluid sync prune-volumes [--dry-run|-n]")
            return placement.cmd_prune_volumes(dry_run=dry_run)
        return _usage_error("sync actions: snapshot|continuous|bundle|prepull|prune-volumes")

    if group == "backup":
        target = rest[0] if rest else "all"
        return placement.cmd_backup(target, rest[1:])

    if group == "watch":
        unknown = [tok for tok in rest if tok != "--daemon"]
        if unknown:
            return _usage_error("invalid flags for watch (expected [--daemon])")
        return placement.cmd_watch_daemon() if "--daemon" in rest else placement.cmd_watch()

    if group == "config":
        if not rest:
            return _usage_error("config requires auto|reload|ci|notify")
        sub = rest[0]
        sub_rest = rest[1:]
        if sub == "auto":
            return placement.cmd_auto(sub_rest[0] if sub_rest else "status")
        if sub == "reload":
            return placement.cmd_reload()
        if sub == "ci":
            if not sub_rest:
                return placement.cmd_ci("validate")
            if sub_rest[0] in ("validate", "list", "render"):
                return placement.cmd_ci(sub_rest[0], sub_rest[1:])
            return _usage_error("config ci actions: validate|list|render")
        if sub == "notify":
            from fluid.ops.registry import run_operation

            action = sub_rest[0] if sub_rest else "test"
            if action != "test":
                return _usage_error("config notify actions: test [message]")
            body = " ".join(sub_rest[1:]).strip() or "Test notification from fluid CLI."
            res = run_operation("notify.test", {"body": body})
            if res.get("ok"):
                print(f"OK: telegram notification sent ({res.get('sent_chunks', 1)} chunk(s))")
                return 0
            print(f"FAIL: {res.get('error') or res.get('reason') or 'notify failed'}", file=sys.stderr)
            return 1
        return _usage_error("config actions: auto|reload|ci|notify")

    if group == "setup":
        if not rest:
            return placement.cmd_setup("install")
        if rest[0] in ("install", "status"):
            return placement.cmd_setup(rest[0], rest[1:])
        if rest[0].startswith("--"):
            return placement.cmd_setup("install", rest)
        return _usage_error("setup actions: install|status")

    if group == "deploy":
        return placement.cmd_deploy(rest[0] if rest else "")

    return _usage_error(f"unknown group '{group}'")


if __name__ == "__main__":
    raise SystemExit(main())
