"""Fluid CLI — 100% Python entrypoint (git-style groups, zero Bash indirection)."""

from __future__ import annotations

import sys

from fluid import __version__
from fluid.core import logging as fluidlog
from fluid.core.compose import tailscale_ready
from fluid.ops import placement
from fluid.replication.snapshot import snapshot_push

HELP_TEXT = """Fluid — P2P meta-placement & multi-infra control plane

Usage:
  fluid [--version | -v] [--help | -h]
  fluid <group> [action|args]

Groups:
  ready                  Check Tailscale connectivity
  status [sub]           overview (default) | peers | leases | auto | all | <stack>
  where <stack>          Show active lease holder for <stack>
  place <stack|all>      Place stack(s) on this infra [--soft|--force] [--from <peer>] [--yes]
  place adopt <stack>    Adopt an already-running local compose stack
  place hold <stack>     Acquire lease without running docker compose
  release <stack|all>    Stop stack(s) locally and release lease(s)
  failback [stack]       Sync and return held stack(s) to higher-priority primary carrier
  prepull [stack]        Pre-pull Docker images for standby stacks on this carrier
  bundle-sync [stack]    Push/pull external app bundles to/from K successors (SHA-256)
  watch [--daemon]       Zombie sweep + edge ensure + auto-adopt scan (--daemon: resident loop)
  auto [on|off|status]   Toggle or inspect auto-failover
  deploy [stack]         Trigger remote/local deploy via Fluid API
  setup [install|status] Install or inspect systemd --user timers + Syncthing
  ci [validate|list|render] Validate or inspect external CI contracts
  reload                 Trigger mesh config reload
  snapshot <stack>       Snapshot volumes and POST to K successors [--dry-run] [--force|-f]
  continuous [action]    Manage Syncthing continuous replication (status|apply|list|render)
  backup [stack|all]     Run GPG-encrypted backup(s) (see fluid.jsonc)
  notify test [msg]      Send a test notification via centralized Telegram notifier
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

    if group == "ready":
        return tailscale_ready()

    if group == "status":
        sub = rest[0] if rest else "overview"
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

    if group == "where":
        if not rest:
            return _usage_error("where requires <stack>")
        return placement.cmd_where(rest[0])

    if group == "place":
        if not rest:
            return _usage_error("place requires <stack>|all|adopt|hold")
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
        parsed = _parse_place_flags(rest)
        if parsed is None or not parsed[0]:
            return _usage_error("usage: fluid place <stack> [--soft|--force] [--from <peer>] [--yes]")
        stack, soft, force, yes, from_peer = parsed
        return placement.cmd_place(stack, soft=soft, force=force, yes=yes, from_peer=from_peer)

    if group == "release":
        if not rest:
            return _usage_error("release requires <stack>|all")
        if rest[0] == "all":
            return placement.cmd_release_all()
        return placement.cmd_release(rest[0])

    if group == "failback":
        return placement.cmd_failback(rest[0] if rest else "")

    if group == "prepull":
        return placement.cmd_prepull(rest[0] if rest else "")

    if group == "bundle-sync":
        from fluid.replication.bundle import cmd_bundle_sync

        force = "--force" in rest or "-f" in rest
        positional = [tok for tok in rest if tok not in ("--force", "-f")]
        if len(positional) > 1:
            return _usage_error("usage: fluid bundle-sync [stack] [--force|-f]")
        return cmd_bundle_sync(positional[0] if positional else "", force=force)

    if group == "watch":
        unknown = [tok for tok in rest if tok != "--daemon"]
        if unknown:
            return _usage_error("invalid flags for watch (expected [--daemon])")
        return placement.cmd_watch_daemon() if "--daemon" in rest else placement.cmd_watch()

    if group == "auto":
        return placement.cmd_auto(rest[0] if rest else "status")

    if group == "deploy":
        return placement.cmd_deploy(rest[0] if rest else "")

    if group == "setup":
        if not rest:
            return placement.cmd_setup("install")
        if rest[0] in ("install", "status"):
            return placement.cmd_setup(rest[0], rest[1:])
        if rest[0].startswith("--"):
            return placement.cmd_setup("install", rest)
        return _usage_error("setup actions: install|status")

    if group == "ci":
        if not rest:
            return placement.cmd_ci("validate")
        if rest[0] in ("validate", "list", "render"):
            return placement.cmd_ci(rest[0], rest[1:])
        return _usage_error("ci actions: validate|list|render")

    if group == "reload":
        return placement.cmd_reload()

    if group == "snapshot":
        if not rest or rest[0].startswith("-"):
            return _usage_error("snapshot requires <stack>")
        flags = rest[1:]
        unknown = [tok for tok in flags if tok not in ("--dry-run", "--force", "-f")]
        if unknown:
            return _usage_error("invalid flags for snapshot (expected [--dry-run] [--force|-f])")
        dry = "--dry-run" in flags
        force = "--force" in flags or "-f" in flags
        return snapshot_push(rest[0], dry_run=dry, force=force)

    if group == "continuous":
        action = rest[0] if rest else "status"
        return placement.cmd_continuous(action, rest[1:])

    if group == "backup":
        target = rest[0] if rest else "all"
        return placement.cmd_backup(target, rest[1:])

    if group == "notify":
        from fluid.ops.registry import run_operation

        action = rest[0] if rest else "test"
        if action != "test":
            return _usage_error("notify actions: test [message]")
        body = " ".join(rest[1:]).strip() or "Test notification from fluid CLI."
        res = run_operation("notify.test", {"body": body})
        if res.get("ok"):
            print(f"OK: telegram notification sent ({res.get('sent_chunks', 1)} chunk(s))")
            return 0
        print(f"FAIL: {res.get('error') or res.get('reason') or 'notify failed'}", file=sys.stderr)
        return 1

    return _usage_error(f"unknown group '{group}'")


if __name__ == "__main__":
    raise SystemExit(main())
