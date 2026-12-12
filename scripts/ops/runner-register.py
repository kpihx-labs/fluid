#!/usr/bin/env python3
"""Register GitLab Runner with --tag-list = local infras.json key.

Called by fluid setup (sole installer). Idempotent: skip if config already
lists the infra tag. Token: FLUID_GITLAB_RUNNER_TOKEN in assets/.env, else
prompt once on TTY (optional write-back to .env).
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, ensure_import_path  # noqa: E402

ensure_import_path()

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ENV_FILE = ROOT / "assets" / ".env"
INFRAS_FILE = ROOT / "assets" / "infras.json"
STACKS_FILE = ROOT / "assets" / "stacks.jsonc"
TOKEN_KEY = "FLUID_GITLAB_RUNNER_TOKEN"
URL_KEY = "FLUID_GITLAB_URL"
DEFAULT_URL = "https://gitlab.com/"

try:
    import fluid_logging as fluidlog
except ImportError:  # pragma: no cover
    fluidlog = None  # type: ignore


def _log(level: str, msg: str) -> None:
    if fluidlog is None:
        stream = sys.stderr if level in ("error", "warning") else sys.stdout
        print(msg, file=stream)
        return
    getattr(fluidlog, level, fluidlog.info)(msg)


def load_jsonc(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(f"FAIL: missing config {path}")
    text = re.sub(r"(?m)^[ \t]*//.*\n?", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def env_get(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    if not ENV_FILE.is_file():
        return ""
    for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip() == key:
            return v.strip().strip("'").strip('"')
    return ""


def env_set_key(key: str, value: str) -> None:
    """Append or replace KEY=value in assets/.env (never log value)."""
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if ENV_FILE.is_file():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    found = False
    for line in lines:
        if line.strip().startswith("#") or "=" not in line:
            out.append(line)
            continue
        k, _, _ = line.partition("=")
        if k.strip() == key:
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        if out and out[-1].strip():
            out.append("")
        out.append(f"# GitLab runner registration token (group/project runner)")
        out.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")


def resolve_identity(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    env_id = os.environ.get("FLUID_IDENTITY", "").strip()
    if env_id:
        return env_id
    # Match hostname against infras.json (same heuristics as fluid_current_infra)
    import socket

    h = socket.gethostname().split(".")[0].lower().replace("_", "-")
    infra = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    items = list((infra.get("infras") or {}).items())
    for name, meta in items:
        hn = str(meta.get("hostname") or name).lower().replace("_", "-")
        if h == hn or h == name.lower() or name.lower() in h or hn in h:
            return name
    for name, _meta in items:
        n = name.lower()
        if "pve-debian" in h and "pve-debian" in n:
            return name
        if "ubuntu" in h and "ubuntu" in n:
            return name
        if "s25" in h and "s25" in n:
            return name
    raise SystemExit(
        f"FAIL: cannot resolve local identity from hostname {h!r} — "
        f"set FLUID_IDENTITY to an infras.json key"
    )


def infras_keys() -> set[str]:
    data = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    return set((data.get("infras") or {}).keys())


def infras_os(tag: str) -> str:
    data = json.loads(INFRAS_FILE.read_text(encoding="utf-8"))
    meta = (data.get("infras") or {}).get(tag) or {}
    return str(meta.get("os") or "linux").lower()


def gitlab_runner_carriers() -> list[str]:
    stacks = load_jsonc(STACKS_FILE)
    st = (stacks.get("stacks") or {}).get("gitlab-runner") or {}
    carriers = st.get("carriers") or []
    if not isinstance(carriers, list) or not carriers:
        raise SystemExit("FAIL: stacks.jsonc stacks.gitlab-runner.carriers required")
    return [str(c) for c in carriers]


def docker_runner_running() -> bool:
    r = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", "gitlab-runner"],
        check=False,
        capture_output=True,
        text=True,
    )
    return r.returncode == 0 and (r.stdout or "").strip().lower() == "true"


def host_runner_bin() -> str | None:
    return shutil.which("gitlab-runner")


def runner_exec_prefix() -> list[str] | None:
    """Return argv prefix to run gitlab-runner CLI, or None if unavailable."""
    if docker_runner_running():
        return ["docker", "exec", "gitlab-runner", "gitlab-runner"]
    bin_path = host_runner_bin()
    if bin_path:
        return [bin_path]
    return None


def config_has_tag(prefix: list[str], tag: str) -> bool:
    """Best-effort: list / verify already registered with this tag."""
    r = subprocess.run(
        [*prefix, "list"],
        check=False,
        capture_output=True,
        text=True,
    )
    text = (r.stdout or "") + (r.stderr or "")
    # Descriptions / tags often appear as the infra name
    if tag in text:
        return True
    # Peek config.toml when docker volume / host path readable
    for candidate in (
        Path("/etc/gitlab-runner/config.toml"),
        Path.home() / ".gitlab-runner" / "config.toml",
    ):
        if candidate.is_file():
            body = candidate.read_text(encoding="utf-8", errors="replace")
            if f'tag_list = "{tag}"' in body or f"tag_list = '{tag}'" in body:
                return True
            if f'tags = "{tag}"' in body:
                return True
    return False


def build_register_argv(
    *,
    prefix: list[str],
    url: str,
    token: str,
    tag: str,
    executor: str,
) -> list[str]:
    argv = [
        *prefix,
        "register",
        "--non-interactive",
        "--url",
        url,
        "--token",
        token,
        "--executor",
        executor,
        "--tag-list",
        tag,
        "--description",
        tag,
    ]
    if executor == "docker":
        argv.extend(
            [
                "--docker-image",
                "docker:24",
                "--docker-network-mode",
                "proxy",
                "--docker-volumes",
                "/var/run/docker.sock:/var/run/docker.sock",
            ]
        )
    return argv


def prompt_token() -> str:
    if not sys.stdin.isatty():
        return ""
    try:
        import getpass

        raw = getpass.getpass(
            f"{TOKEN_KEY} missing — paste GitLab runner auth token (empty=skip): "
        )
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return ""
    return (raw or "").strip()


def cmd_status(*, identity: str | None) -> int:
    tag = resolve_identity(identity)
    keys = infras_keys()
    if tag not in keys:
        print(json.dumps({"ok": False, "error": f"tag {tag!r} not in infras.json"}, indent=2))
        return 1
    prefix = runner_exec_prefix()
    registered = bool(prefix and config_has_tag(prefix, tag))
    print(
        json.dumps(
            {
                "ok": True,
                "identity": tag,
                "in_gitlab_runner_carriers": tag in gitlab_runner_carriers(),
                "runner_cli": " ".join(prefix) if prefix else None,
                "registered_hint": registered,
                "token_present": bool(env_get(TOKEN_KEY)),
                "url": env_get(URL_KEY) or DEFAULT_URL,
            },
            indent=2,
        )
    )
    return 0


def cmd_register(
    *,
    identity: str | None,
    dry_run: bool,
    force: bool,
    skip_if_missing: bool,
) -> int:
    tag = resolve_identity(identity)
    keys = infras_keys()
    if tag not in keys:
        raise SystemExit(
            f"FAIL: identity {tag!r} not in infras.json keys: {sorted(keys)}"
        )

    carriers = gitlab_runner_carriers()
    if tag not in carriers:
        msg = f"SKIP runner register: {tag} not in gitlab-runner carriers {carriers}"
        _log("info", msg)
        print(json.dumps({"ok": True, "skipped": True, "reason": msg}, indent=2))
        return 0

    token = env_get(TOKEN_KEY)
    if not token:
        token = prompt_token()
        if token and sys.stdin.isatty():
            ans = input(f"Write {TOKEN_KEY} to assets/.env for next runs? [y/N] ").strip().lower()
            if ans in ("y", "yes"):
                env_set_key(TOKEN_KEY, token)
                _log("notice", f"{TOKEN_KEY} saved to assets/.env")
    if not token:
        msg = f"SKIP runner register: {TOKEN_KEY} absent (set in assets/.env or env)"
        if skip_if_missing:
            _log("warning", msg)
            print(json.dumps({"ok": True, "skipped": True, "reason": msg}, indent=2))
            return 0
        raise SystemExit(f"FAIL: {TOKEN_KEY} required for runner register")

    url = env_get(URL_KEY) or DEFAULT_URL
    os_kind = infras_os(tag)
    executor = "shell" if os_kind == "android" else "docker"

    prefix = runner_exec_prefix()
    if prefix is None:
        # Dry-run still shows the intended register argv (docker exec path assumed on linux)
        if dry_run:
            prefix = ["docker", "exec", "gitlab-runner", "gitlab-runner"]
        else:
            msg = (
                "SKIP runner register: neither docker container 'gitlab-runner' "
                "nor host gitlab-runner binary available — place gitlab-runner first"
            )
            _log("warning", msg)
            print(json.dumps({"ok": True, "skipped": True, "reason": msg}, indent=2))
            return 0

    if not force and not dry_run and config_has_tag(prefix, tag):
        msg = f"SKIP runner register: tag {tag} already present (idempotent)"
        _log("info", msg)
        print(json.dumps({"ok": True, "skipped": True, "reason": msg, "tag": tag}, indent=2))
        return 0

    argv = build_register_argv(
        prefix=prefix, url=url, token=token, tag=tag, executor=executor
    )
    redacted = [
        "<TOKEN>" if i > 0 and argv[i - 1] == "--token" else a for i, a in enumerate(argv)
    ]
    plan: dict[str, Any] = {
        "tag": tag,
        "url": url,
        "executor": executor,
        "argv_redacted": redacted,
        "dry_run": dry_run,
    }
    print(json.dumps({"plan": plan}, indent=2))

    if dry_run:
        _log("info", f"DRY-RUN runner register tag={tag}")
        print(json.dumps({"ok": True, "dry_run": True, "tag": tag}, indent=2))
        return 0

    r = subprocess.run(argv, check=False, capture_output=True, text=True)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    # Never echo token; strip if runner reprints it
    safe = out.replace(token, "<TOKEN>") if token else out
    if r.returncode != 0:
        _log("error", f"runner register failed rc={r.returncode} {safe[:400]}")
        print(json.dumps({"ok": False, "rc": r.returncode, "output": safe[:800]}, indent=2))
        return 1
    _log("notice", f"runner registered tag={tag}")
    print(json.dumps({"ok": True, "tag": tag, "output": safe[:400]}, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="runner-register.py")
    ap.add_argument(
        "action",
        nargs="?",
        default="register",
        choices=["register", "status"],
    )
    ap.add_argument("--identity", default=None, help="Override FLUID_IDENTITY / autodetection")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="Register even if tag already listed")
    ap.add_argument(
        "--require-token",
        action="store_true",
        help="Fail if FLUID_GITLAB_RUNNER_TOKEN missing (default: soft-skip)",
    )
    args = ap.parse_args()

    if fluidlog:
        fluidlog.session_start("runner-register.py", sys.argv[1:])

    if args.action == "status":
        rc = cmd_status(identity=args.identity)
    else:
        rc = cmd_register(
            identity=args.identity,
            dry_run=args.dry_run,
            force=args.force,
            skip_if_missing=not args.require_token,
        )

    if fluidlog:
        fluidlog.session_end(rc)
    return rc


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: runner-register unhandled: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
