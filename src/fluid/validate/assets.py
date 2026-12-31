#!/usr/bin/env python3
"""Validate Fluid asset manifests parse."""

from __future__ import annotations

import json
import pathlib
import re
import sys

from fluid.core.paths import ENV_FILE, ROOT


BACKUP_METHODS = frozenset({"sqlite-volume", "pg-dump", "docker-volume", "paths"})
# Keys that .env.example must declare (documentation). Values may be empty.
ENV_EXAMPLE_KEYS = (
    "FLUID_DEPLOY_TOKEN",
    "FLUID_VAULT_PASSPHRASE",
    "TELEGRAM_FLUID_TOKEN",
    "TELEGRAM_CHAT_ID",
)


def load_jsonc(path: pathlib.Path) -> dict:
    text = re.sub(r"(?m)^[ \t]*//.*\n", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def _env_file_value(path: pathlib.Path, key: str) -> str | None:
    """Return value for KEY= in dotenv file, or None if file/key missing."""
    if not path.is_file():
        return None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip() == key:
            return v.strip().strip("'").strip('"')
    return None


def assert_sqlite_timeout_sec(cfg: dict) -> int:
    """Return snapshot.sqlite_timeout_sec (> 0 int); fail closed on missing or invalid."""
    snap = cfg.get("snapshot") or {}
    if not isinstance(snap, dict) or "sqlite_timeout_sec" not in snap:
        raise AssertionError("snapshot.sqlite_timeout_sec required (> 0 int)")
    raw = snap["sqlite_timeout_sec"]
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise AssertionError("snapshot.sqlite_timeout_sec must be an int > 0")
    return raw


def assert_failover_sync(cfg: dict) -> dict:
    """Validate sync failover knobs; fail closed on missing or invalid values."""
    sync = cfg.get("sync") or {}
    if not isinstance(sync, dict):
        raise AssertionError("sync section required")

    grace = sync.get("failover_grace_sec")
    if isinstance(grace, bool) or not isinstance(grace, (int, float)) or grace <= 0:
        raise AssertionError("sync.failover_grace_sec required (number > 0)")

    mode = sync.get("failback_mode")
    if not isinstance(mode, str) or mode not in ("auto", "manual", "off"):
        raise AssertionError(
            "sync.failback_mode required (one of 'auto', 'manual', 'off')"
        )

    stable = sync.get("failback_stable_sec")
    if isinstance(stable, bool) or not isinstance(stable, (int, float)) or stable < 0:
        raise AssertionError("sync.failback_stable_sec required (number >= 0)")

    return {
        "failover_grace_sec": grace,
        "failback_mode": mode,
        "failback_stable_sec": stable,
    }


def assert_no_hardcoded_identity(systemd_dir: pathlib.Path) -> None:
    """Forbid FLUID_IDENTITY= in systemd units; identity.conf + current_infra() only."""
    for unit in sorted(systemd_dir.glob("*.service")):
        text = unit.read_text(encoding="utf-8")
        assert "FLUID_IDENTITY=" not in text, (
            f"{unit.name}: FLUID_IDENTITY= hardcoded forbidden — use "
            "EnvironmentFile=-%h/.config/fluid/identity.conf with current_infra() fail-closed"
        )


def main() -> int:
    stacks = load_jsonc(ROOT / "assets" / "stacks.jsonc")
    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    infra = json.loads((ROOT / "assets" / "infras.json").read_text(encoding="utf-8"))
    assert "fluid" in stacks.get("stacks", {}), "missing stack fluid"
    assert stacks["order"][0] == "fluid", "fluid must be first in order"
    assert cfg.get("ui", {}).get("enabled") is True, "ui.enabled should be true"
    sync = cfg.get("sync") or {}
    assert "auto_enabled" in sync, "sync.auto_enabled required"
    if "auto_adopt" in sync:
        assert sync.get("auto_adopt") in (True, False), "auto_adopt bool"
    assert "reload_poll_sec" in sync, "sync.reload_poll_sec required"
    assert int(sync.get("successor_window_k", 1)) >= 1, "successor_window_k >= 1"
    if "failover_grace_sec" in sync:
        assert int(sync["failover_grace_sec"]) >= 0, "failover_grace_sec >= 0"
    if "failback_mode" in sync:
        assert sync["failback_mode"] in ("auto", "manual"), "failback_mode must be auto|manual"
    if "failback_stable_sec" in sync:
        assert int(sync["failback_stable_sec"]) >= 0, "failback_stable_sec >= 0"
    snap_keep = (cfg.get("snapshot") or {}).get("keep")
    assert snap_keep is not None and int(snap_keep) >= 1, "snapshot.keep required and >= 1"
    assert_sqlite_timeout_sec(cfg)
    assert_failover_sync(cfg)
    assert "node-b" in (infra.get("infras") or {}), "infras.json incomplete"

    deploy = cfg.get("deploy") or {}
    assert isinstance(deploy, dict), "deploy section required"
    assert "token" not in deploy, (
        "deploy.token must not exist in fluid.jsonc — use FLUID_DEPLOY_TOKEN in assets/.env only"
    )

    env_example = ROOT / ".env.example"
    assert env_example.is_file(), ".env.example required at repo root"
    example_text = env_example.read_text(encoding="utf-8")
    for key in ENV_EXAMPLE_KEYS:
        assert re.search(rf"(?m)^{re.escape(key)}=", example_text), (
            f".env.example must declare {key}"
        )

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore, ".gitignore must cover .env"

    env_path = ENV_FILE
    assert env_path.is_file(), (
        f"{env_path} missing — copy .env.example to ~/.config/fluid/.env and set FLUID_DEPLOY_TOKEN"
    )
    token_val = _env_file_value(env_path, "FLUID_DEPLOY_TOKEN")
    assert token_val is not None and token_val != "", (
        f"FLUID_DEPLOY_TOKEN absent or empty in {env_path} — set a non-empty fleet token"
    )

    bak = cfg.get("backup")
    assert isinstance(bak, dict), "fluid.jsonc backup section required"
    assert "enabled" in bak and bak["enabled"] in (True, False), "backup.enabled bool"
    assert int(bak.get("interval_sec") or 0) >= 60, "backup.interval_sec >= 60"
    assert int(bak.get("keep") or 0) >= 1, "backup.keep >= 1"
    assert bak.get("dir"), "backup.dir required"
    gpg = bak.get("gpg") or {}
    assert "enabled" in gpg and gpg["enabled"] in (True, False), "backup.gpg.enabled bool"
    assert "passphrase_file" not in gpg, (
        "backup.gpg.passphrase_file removed — use FLUID_VAULT_PASSPHRASE in assets/.env"
    )
    assert bak.get("sqlite3_bin"), "backup.sqlite3_bin required"
    assert bak.get("gpg_bin"), "backup.gpg_bin required"
    rc = bak.get("rclone") or {}
    assert "enabled" in rc and rc["enabled"] in (True, False), "backup.rclone.enabled bool"

    for name, st in stacks["stacks"].items():
        assert st.get("placement") in ("single-writer", "replicated"), name
        assert st.get("carriers"), name
        if "auto_adopt" in st:
            assert isinstance(st["auto_adopt"], bool), f"{name}: auto_adopt must be boolean"
        assert "backup" in st and st["backup"] in (True, False), f"{name}: backup bool required"
        if st.get("backup") is True:
            spec = st.get("backup_spec") or {}
            method = spec.get("method")
            assert method in BACKUP_METHODS, f"{name}: backup_spec.method in {sorted(BACKUP_METHODS)}"
            if method == "sqlite-volume":
                assert spec.get("volume_names"), f"{name}: volume_names required"
                assert spec.get("sqlite_db"), f"{name}: sqlite_db required"
                if source := spec.get("sqlite_live_path"):
                    assert source.startswith("/") and pathlib.Path(source).name == spec["sqlite_db"], name
                    assert len(spec["volume_names"]) == 1, f"{name}: live SQLite requires one volume"
                    assert (st.get("health") or {}).get("container"), f"{name}: container required"
                    assert spec.get("encrypt") is True, f"{name}: live SQLite backup requires encryption"
            elif method == "pg-dump":
                assert spec.get("container"), f"{name}: container required"
            elif method == "docker-volume":
                assert spec.get("volume_names"), f"{name}: volume_names required"
            elif method == "paths":
                assert spec.get("paths"), f"{name}: paths required"
        if st.get("placement") == "single-writer":
            rep = st.get("replication") or {"mode": "snapshot"}
            assert rep.get("mode") in ("none", "native", "snapshot", "continuous"), name
            if rep.get("mode") == "continuous":
                assert rep.get("data_path"), f"{name}: continuous requires data_path"

    # Public edge: Traefik + cloudflared replicated (multi-connector). Origin = live CF tunnel
    # (k-cloudflare: https://traefik:443) — do not invent :80 in validators.
    tr = stacks["stacks"]["traefik"]
    assert tr.get("placement") == "replicated", "traefik must be placement=replicated"
    assert tr.get("carriers") == ["node-a", "node-b"], (
        "traefik carriers must be Linux Docker peers (node-a, node-b)"
    )
    assert int((tr.get("health") or {}).get("port") or 0) == 443, "traefik health.port=443"
    cf = stacks["stacks"]["cloudflared"]
    assert cf.get("placement") == "replicated", "cloudflared must stay replicated"
    cf_compose = (ROOT / "assets" / "compose" / "cloudflared" / "compose.yaml").read_text(
        encoding="utf-8"
    )
    assert "healthcheck:" in cf_compose, "cloudflared compose needs healthcheck"
    assert "restart: unless-stopped" in cf_compose, "cloudflared compose needs restart policy"
    traefik_compose = (ROOT / "assets" / "compose" / "traefik" / "compose.yaml").read_text(
        encoding="utf-8"
    )
    assert "healthcheck:" in traefik_compose, "traefik compose needs healthcheck (additive)"
    assert "wildcard-certs" in traefik_compose, "traefik wildcard-certs labels must remain"
    assert "redirections.entryPoint.to=websecure" in traefik_compose, "HTTPS redirect must remain"
    assert (ROOT / "src" / "fluid" / "ops" / "edge_resilience.py").is_file()

    # AdGuard split-DNS (2026-12-31): explicit self-hosted rewrites + loop fix.
    adguard_dir = ROOT / "assets" / "compose" / "adguard"
    adguard_tmpl = adguard_dir / "AdGuardHome.yaml.template"
    adguard_sync = adguard_dir / "sync-adguard-config.py"
    assert adguard_tmpl.is_file() and adguard_sync.is_file(), (
        "AdGuard template + sync script required to survive redeployments"
    )
    tmpl_body = adguard_tmpl.read_text(encoding="utf-8")
    assert "- domain: '*.kpihx-labs.com'" not in tmpl_body, (
        "blunt *.kpihx-labs.com wildcard rewrite must stay removed"
    )
    for svc in (
        "adminer", "ai", "cloud", "cursor-go", "dns", "find", "fluid", "mongo",
        "n8n", "n8n-hooks", "portainer", "sapient-api", "stock-api", "traefik", "vault",
    ):
        assert f"- domain: {svc}.kpihx-labs.com" in tmpl_body, f"AdGuard template missing {svc}"
    assert "- domain: '*.homelab'" in tmpl_body, "AdGuard template missing *.homelab"
    assert "'[/ts.net/]100.100.100.100'" in tmpl_body, "AdGuard template missing domain-routed MagicDNS"
    assert "https://1.1.1.1/dns-query" in tmpl_body, "AdGuard template missing Cloudflare DoH"
    assert "https://dns.quad9.net/dns-query" in tmpl_body, "AdGuard template missing Quad9 DoH"
    assert "    - 100.100.100.100\n" not in tmpl_body, "bare MagicDNS upstream loops back to AdGuard"

    # Forbidden legacy names (migration): no shared CI pool / old host labels in skill tree
    # Tokens built at runtime so this file does not contain the banned spellings as literals.
    banned = (
        "home" + "lab",
        "docker" + "host",
        "docker" + "-host",
    )
    # Allowed exact AdGuard split-DNS tokens (the rewrite domain `*.homelab` and
    # the Cloudflare Pages hostname `homelab.kpihx-labs.com` are NOT legacy host labels).
    allowed = (
        "*." + "home" + "lab",
        "home" + "lab" + ".kpihx-labs.com",
    )
    skip_parts = {".git", "__pycache__", "node_modules", ".venv"}
    skip_files = {"validate-assets.py"}  # self; tokens only appear as concatenations above
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if path.name in skip_files:
            continue
        if any(p in skip_parts for p in path.parts):
            continue
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".gpg"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        low = text.lower()
        for ok in allowed:
            low = low.replace(ok, "")
        for bad in banned:
            assert bad not in low, f"forbidden token {bad!r} in {path.relative_to(ROOT)}"

    for key in ("node-a", "node-b", "node-c"):
        assert key in (infra.get("infras") or {}), f"infras.json missing {key}"

    # CI template + ops tools (GitLab Runner × Fluid)
    ci_tmpl = ROOT / "assets" / "ci-templates" / "docker-compose.yml"
    assert ci_tmpl.is_file(), "missing assets/ci-templates/docker-compose.yml"
    ci_body = ci_tmpl.read_text(encoding="utf-8")
    assert "FLUID_CARRIERS" in ci_body, "CI template must declare FLUID_CARRIERS"
    assert re.search(r"(?m)^fluid:\s*$", ci_body), "CI template must define job 'fluid'"
    assert (ROOT / "src" / "fluid" / "ops" / "ci_tool.py").is_file()
    env_ex = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "FLUID_GITLAB_RUNNER_TOKEN" not in env_ex

    infra_keys = set((infra.get("infras") or {}).keys())
    assert not (ROOT / "assets" / "external-stacks.jsonc").exists(), (
        "external-stacks.jsonc must live in ~/.config/fluid/, not inside git repo"
    )
    for name, st in (stacks.get("stacks") or {}).items():
        assert "ci" not in st, f"{name}: remove ci block from stacks.jsonc"

    cont = cfg.get("continuous") or {}
    for key in (
        "resync_interval_sec",
        "config_dir",
        "status_dir",
        "data_root",
        "listen_addr",
        "gui_addr",
    ):
        assert key in cont and cont[key] not in (None, ""), f"continuous.{key} required"
    assert int(cont["resync_interval_sec"]) >= 10
    assert float(cont["helper_timeout_sec"]) > 0, "continuous.helper_timeout_sec > 0 required"
    assert int(sync.get("watch_sec") or 0) >= 1, "sync.watch_sec >= 1"
    snap = cfg.get("snapshot") or {}
    for key in ("interval_sec", "keep", "root"):
        assert key in snap and snap[key] not in (None, ""), f"snapshot.{key} required"

    setup = cfg.get("setup") or {}
    for key in (
        "watch_on_boot",
        "watch_accuracy",
        "continuous_on_boot",
        "continuous_accuracy",
        "snapshot_on_boot",
        "snapshot_accuracy",
        "snapshot_random_delay",
        "backup_on_boot",
        "backup_accuracy",
    ):
        assert key in setup and setup[key], f"setup.{key} required in fluid.jsonc"

    assert (ROOT / "assets" / "compose" / "fluid" / "syncthing" / "compose.yaml").is_file(), (
        "missing assets/compose/fluid/syncthing/compose.yaml"
    )
    assert (ROOT / "src" / "fluid" / "ops" / "syncthing.py").is_file(), (
        "missing src/fluid/ops/syncthing.py"
    )
    assert (ROOT / "src" / "fluid" / "ops" / "setup.py").is_file(), (
        "missing src/fluid/ops/setup.py (sole installer)"
    )
    assert (ROOT / "src" / "fluid" / "cli.py").is_file(), "missing src/fluid/cli.py"
    assert (ROOT / "src" / "fluid" / "api" / "app.py").is_file(), "missing src/fluid/api/app.py"
    assert (ROOT / "src" / "fluid" / "ops" / "placement.py").is_file(), "missing src/fluid/ops/placement.py"
    assert (ROOT / "src" / "fluid" / "core" / "paths.py").is_file(), "missing src/fluid/core/paths.py"

    systemd = ROOT / "assets" / "systemd"
    for unit in (
        "fluid-watch.service",
        "fluid-watch.timer",
        "fluid-continuous.service",
        "fluid-continuous.timer",
        "fluid-snapshot@.service",
        "fluid-snapshot@.timer",
        "fluid-backup.service",
        "fluid-backup.timer",
    ):
        assert (systemd / unit).is_file(), f"missing assets/systemd/{unit}"
    assert_no_hardcoded_identity(systemd)

    print("stacks.jsonc + fluid.jsonc + infras.json + assets/.env.example OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
