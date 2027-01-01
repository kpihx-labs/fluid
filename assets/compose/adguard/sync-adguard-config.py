#!/usr/bin/env python3
"""Converge the Fluid-managed blocks of a live AdGuardHome.yaml (2026-12-31 overhaul).

Only `upstream_dns`, `bootstrap_dns` and `rewrites` are managed. Admin `users:`
(bcrypt hashes), filter lists, querylog/statistics and TLS state are preserved
verbatim — never overwrite the root:0600 live config with a bare template.

Migration guarded here:
  * remove the blunt `*.${FLUID_DOMAIN}` wildcard rewrite so Cloudflare Pages
    domains (apex, ui, science, tech, homelab.example.com, stock-ai,
    sapient-ai) resolve
    directly to Cloudflare Edge instead of local Traefik 404;
  * install the 15 explicit self-hosted Fluid service rewrites + `*.homelab`;
  * break the `upstream_dns: 100.100.100.100` loop with AdGuard domain-routed
    `'[/ts.net/]100.100.100.100'` + DoH upstreams + deploy-time fallback.

Usage:
  python3 sync-adguard-config.py --container adguard --restart   # live carrier
  python3 sync-adguard-config.py --file conf/AdGuardHome.yaml     # host file
  python3 sync-adguard-config.py --container adguard --check      # drift check
  python3 sync-adguard-config.py --target 100.64.0.1 --fallback-dns 129.104.201.51 --check
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
try:
    import yaml
except ImportError:
    yaml = None
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]  # ~/fluid
TEMPLATE = HERE / "AdGuardHome.yaml.template"
CONF_PATH = "/opt/adguardhome/conf/AdGuardHome.yaml"
MANAGED_KEYS = ("upstream_dns", "fallback_dns", "bootstrap_dns", "rewrites")
MANAGED_SCALARS = (
    ("ratelimit", "0"),
    ("upstream_mode", "parallel"),
    ("cache_optimistic", "true"),
    ("cache_size", "8388608"),
)
PRIMARY_CARRIER = os.environ.get("FLUID_PRIMARY_CARRIER", "")
FLUID_DOMAIN = os.environ.get("FLUID_DOMAIN", "example.com")

# 15 explicit self-hosted Fluid services (never a *.${FLUID_DOMAIN} wildcard).
FLUID_SERVICES = (
    "adminer",
    "ai",
    "cloud",
    "cursor-go",
    "dns",
    "find",
    "fluid",
    "mongo",
    "n8n",
    "n8n-hooks",
    "play",
    "portainer",
    "sapient-api",
    "stock-api",
    "traefik",
    "vault",
)
EXTRA_REWRITES = ("*.homelab",)
MAGICDNS_ROUTED = "'[/ts.net/]100.100.100.100'"
DOH_UPSTREAMS = (
    "https://1.1.1.1/dns-query",
    "https://dns.quad9.net/dns-query",
    "https://dns.google/dns-query",
)


def default_target() -> str:
    """Resolve the active Fluid service carrier IP from assets/infras.json."""
    infras = json.loads((ROOT / "assets" / "infras.json").read_text(encoding="utf-8"))
    carrier = (infras.get("infras") or {}).get(PRIMARY_CARRIER) or {}
    ips = carrier.get("tailscale_ips") or []
    if not ips:
        raise RuntimeError(f"no tailscale_ips for {PRIMARY_CARRIER} in assets/infras.json")
    return ips[0]


def _safe_value(value: str, label: str) -> str:
    value = value.strip()
    if not value or any(c in value for c in "\r\n# \t:") or "${" in value:
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def extract_block(text: str, key: str) -> str:
    """Return a managed block normalized to live AdGuard indentation (2 spaces)."""
    lines = text.splitlines()
    start = next(
        (
            i
            for i, line in enumerate(lines)
            if line in (f"  {key}:", f"{key}:")
            or line.startswith((f"  {key}: ", f"{key}: "))
        ),
        None,
    )
    if start is None:
        return ""
    header = lines[start]
    child_indent = len(header) - len(header.lstrip(" ")) + 2
    children = []
    for line in lines[start + 1 :]:
        if line.startswith(" " * child_indent):
            children.append(line)
        else:
            break
    pad = "    "
    if not children:
        return f"  {header.strip()}\n"
    return "\n".join([f"  {key}:"] + [pad + c[child_indent:] for c in children]) + "\n"


def render_template(
    template_text: str | None = None,
    target: str | None = None,
    fallback_dns: str | None = None,
) -> dict[str, str]:
    """Substitute deploy-time placeholders and return the three managed blocks."""
    text = template_text or TEMPLATE.read_text(encoding="utf-8")
    target = _safe_value(target or default_target(), "ADGUARD_REWRITE_TARGET")
    if fallback_dns is not None:
        fallback_dns = _safe_value(fallback_dns, "ADGUARD_FALLBACK_DNS")

    lines = []
    for line in text.splitlines():
        if "${FLUID_DOMAIN}" in line:
            line = line.replace("${FLUID_DOMAIN}", FLUID_DOMAIN)
        if "${ADGUARD_REWRITE_TARGET}" in line:
            lines.append(line.replace("${ADGUARD_REWRITE_TARGET}", target))
        elif "${ADGUARD_FALLBACK_DNS}" in line:
            if fallback_dns:
                lines.append(line.replace("${ADGUARD_FALLBACK_DNS}", fallback_dns))
        elif line.startswith("#") or not line.strip():
            continue
        else:
            lines.append(line)
    rendered = "\n".join(lines) + "\n"
    if "${" in rendered:
        raise ValueError("unresolved placeholder in AdGuard template")
    blocks = {key: extract_block(rendered, key) for key in MANAGED_KEYS}
    for key in MANAGED_KEYS:
        if not blocks[key] and key != "fallback_dns":
            raise ValueError(f"missing `{key}:` block in {TEMPLATE}")
    if not blocks["fallback_dns"] or blocks["fallback_dns"].strip() == "fallback_dns:":
        blocks["fallback_dns"] = "  fallback_dns: []\n"
    return blocks


def replace_block(text: str, key: str, new_block: str) -> str:
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line == f"  {key}:" or line.startswith(f"  {key}: ")),
        None,
    )
    replacement = new_block.rstrip("\n").split("\n")
    if start is None:
        dns_idx = next((i for i, line in enumerate(lines) if line == "dns:"), None)
        if dns_idx is not None:
            return "\n".join(lines[: dns_idx + 1] + replacement + lines[dns_idx + 1 :]) + "\n"
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(replacement)
        return "\n".join(lines) + "\n"
    end = start + 1
    while end < len(lines) and lines[end].startswith("    "):
        end += 1
    return "\n".join(lines[:start] + replacement + lines[end:]) + "\n"


def replace_scalar(text: str, key: str, value: str) -> str:
    """Set or insert a 2-space-indented scalar key inside the `dns:` section."""
    lines = text.splitlines()
    target_line = f"  {key}: {value}"
    for i, line in enumerate(lines):
        if line.startswith(f"  {key}:"):
            lines[i] = target_line
            return "\n".join(lines) + "\n"
    dns_idx = next((i for i, line in enumerate(lines) if line == "dns:"), None)
    if dns_idx is not None:
        lines.insert(dns_idx + 1, target_line)
    else:
        lines.append(target_line)
    return "\n".join(lines) + "\n"


def assert_converged(text: str, expected: dict[str, str], domain: str = FLUID_DOMAIN) -> None:
    """Fail closed on wildcard rewrites, upstream loops or template drift."""
    for key in MANAGED_KEYS:
        actual = extract_block(text, key)
        assert actual == expected[key], f"`{key}:` drift — run sync-adguard-config.py"

    rewrites = expected["rewrites"]
    assert f"- domain: '*.{domain}'" not in rewrites, "wildcard rewrite forbidden"
    for svc in FLUID_SERVICES:
        assert f"- domain: {svc}.{domain}" in rewrites, svc
    assert "- domain: '*.homelab'" in rewrites, "*.homelab rewrite missing"

    upstream = expected["upstream_dns"]
    assert MAGICDNS_ROUTED in upstream, "domain-routed MagicDNS upstream missing"
    assert "- 100.100.100.100" not in upstream, "bare MagicDNS upstream loops back to AdGuard"
    for doh in DOH_UPSTREAMS:
        assert doh in upstream, doh


def converge(
    raw: str,
    target: str | None = None,
    fallback_dns: str | None = None,
    template_text: str | None = None,
) -> tuple[str, bool]:
    """Return (converged_text, changed) while preserving all non-managed sections."""
    # Never auto-inherit stale campus/LAN fallback IPs; only include fallback_dns if explicitly passed.
    expected = render_template(template_text, target, fallback_dns)
    assert_converged("\n".join(expected[k].rstrip("\n") for k in MANAGED_KEYS) + "\n", expected)
    out = raw
    for key in MANAGED_KEYS:
        out = replace_block(out, key, expected[key])
    for key, value in MANAGED_SCALARS:
        out = replace_scalar(out, key, value)
    if yaml is not None:
        yaml.safe_load(out)
    assert_converged(out, expected)
    domain = FLUID_DOMAIN
    assert f"*.{domain}" not in extract_block(out, "rewrites"), (
        f"wildcard *.{domain} rewrite survived convergence"
    )
    return out, out != raw


def _live_fallback(raw: str) -> str | None:
    candidates = [
        line.strip().lstrip("- ").strip()
        for line in extract_block(raw, "upstream_dns").splitlines()
        if line.startswith("    - ")
    ]
    return next(
        (
            c
            for c in reversed(candidates)
            if c and not c.startswith(("http", MAGICDNS_ROUTED, "100.100.100.100"))
        ),
        None,
    )


def read_config(container: str | None, file: Path | None) -> str:
    if container:
        return subprocess.check_output(
            ["docker", "exec", container, "cat", CONF_PATH], text=True
        )
    assert file is not None
    return file.read_text(encoding="utf-8")


def write_config(container: str | None, file: Path | None, text: str) -> None:
    if container:
        subprocess.run(
            ["docker", "exec", container, "cp", CONF_PATH, CONF_PATH + ".bak-sync"],
            check=True,
        )
        cmd = (
            f"cat > {CONF_PATH}.new && "
            f"mv {CONF_PATH}.new {CONF_PATH}"
        )
        proc = subprocess.Popen(
            ["docker", "exec", "-i", container, "sh", "-c", cmd],
            stdin=subprocess.PIPE,
            text=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(text)
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError(f"docker exec write failed in {container}")
        return
    assert file is not None
    shutil.copy2(file, file.with_name(file.name + ".bak-sync"))
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=".AdGuardHome.yaml.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, file)
    except BaseException:
        os.unlink(tmp)
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--container", help="Docker container running AdGuard Home")
    src.add_argument("--file", type=Path, help="Path to AdGuardHome.yaml on host")
    ap.add_argument("--target", help="Rewrite answer IP (default: primary carrier from infras.json)")
    ap.add_argument("--fallback-dns", help="Hosting-network fallback upstream (default: preserve live)")
    ap.add_argument("--check", action="store_true", help="Read-only drift check")
    ap.add_argument("--restart", action="store_true", help="Restart container after a change")
    args = ap.parse_args()

    target = args.target or os.environ.get("ADGUARD_REWRITE_TARGET") or os.environ.get("TAILNET_IP")
    fallback = args.fallback_dns or os.environ.get("ADGUARD_FALLBACK_DNS")
    try:
        raw = read_config(args.container, args.file)
        new, changed = converge(raw, target, fallback)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, AssertionError) as exc:
        print(f"FAIL AdGuard config: {exc}", file=sys.stderr)
        return 1

    if args.check:
        if changed:
            print("DRIFT AdGuard config: run sync-adguard-config.py (wildcard or upstream loop)")
            return 1
        print("OK AdGuard config converged: 15 explicit rewrites + *.homelab, no wildcard, no upstream loop")
        return 0

    if not changed:
        print("OK AdGuard config already converged (idempotent)")
        return 0

    try:
        write_config(args.container, args.file, new)
    except (OSError, RuntimeError) as exc:
        print(f"FAIL AdGuard write (root:0600? use --container adguard): {exc}", file=sys.stderr)
        return 1
    print("OK AdGuard config converged; backup written to AdGuardHome.yaml.bak-sync")

    if args.restart:
        if not args.container:
            print("FAIL --restart requires --container", file=sys.stderr)
            return 1
        subprocess.run(["docker", "restart", args.container], check=True)
        print(f"OK restarted {args.container}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
