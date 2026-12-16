#!/usr/bin/env python3
"""Validate Fluid asset manifests parse."""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_CORE = _Path(__file__).resolve().parents[1] / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))
from paths import ROOT, SCRIPTS, ensure_import_path  # noqa: E402

ensure_import_path()


import json
import pathlib
import re
import sys


BACKUP_METHODS = frozenset({"sqlite-volume", "pg-dump", "docker-volume", "paths"})
# Keys that .env.example must declare (documentation). Values may be empty.
ENV_EXAMPLE_KEYS = (
    "FLUID_DEPLOY_TOKEN",
    "FLUID_VAULT_PASSPHRASE",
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


def main() -> int:
    stacks = load_jsonc(ROOT / "assets" / "stacks.jsonc")
    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    infra = json.loads((ROOT / "assets" / "infras.json").read_text(encoding="utf-8"))
    assert "fluid" in stacks.get("stacks", {}), "missing stack fluid"
    assert stacks["order"][0] == "fluid", "fluid must be first in order"
    assert cfg.get("ui", {}).get("enabled") is True, "ui.enabled should be true"
    sync = cfg.get("sync") or {}
    assert "auto_enabled" in sync, "sync.auto_enabled required"
    assert "auto_adopt" in sync, "sync.auto_adopt required"
    assert sync.get("auto_adopt") in (True, False), "auto_adopt bool"
    assert "reload_poll_sec" in sync, "sync.reload_poll_sec required"
    assert int(sync.get("successor_window_k", 1)) >= 1, "successor_window_k >= 1"
    assert (cfg.get("snapshot") or {}).get("keep", 3) >= 1, "snapshot.keep"
    assert "node-b" in (infra.get("infras") or {}), "infras.json incomplete"

    deploy = cfg.get("deploy") or {}
    assert isinstance(deploy, dict), "deploy section required"
    assert "token" not in deploy, (
        "deploy.token must not exist in fluid.jsonc — use FLUID_DEPLOY_TOKEN in assets/.env only"
    )

    env_example = ROOT / "assets" / ".env.example"
    assert env_example.is_file(), "assets/.env.example required"
    example_text = env_example.read_text(encoding="utf-8")
    for key in ENV_EXAMPLE_KEYS:
        assert re.search(rf"(?m)^{re.escape(key)}=", example_text), (
            f"assets/.env.example must declare {key}"
        )

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "assets/.env" in gitignore or "**/.env" in gitignore, (
        ".gitignore must cover assets/.env"
    )
    assert "assets/.env" in gitignore, (
        ".gitignore must explicitly list assets/.env"
    )

    env_path = ROOT / "assets" / ".env"
    assert env_path.is_file(), (
        "assets/.env missing — copy assets/.env.example and set FLUID_DEPLOY_TOKEN"
    )
    token_val = _env_file_value(env_path, "FLUID_DEPLOY_TOKEN")
    assert token_val is not None and token_val != "", (
        "FLUID_DEPLOY_TOKEN absent or empty in assets/.env — set a non-empty fleet token"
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
        assert "backup" in st and st["backup"] in (True, False), f"{name}: backup bool required"
        if st.get("backup") is True:
            spec = st.get("backup_spec") or {}
            method = spec.get("method")
            assert method in BACKUP_METHODS, f"{name}: backup_spec.method in {sorted(BACKUP_METHODS)}"
            if method == "sqlite-volume":
                assert spec.get("volume_names"), f"{name}: volume_names required"
                assert spec.get("sqlite_db"), f"{name}: sqlite_db required"
            elif method == "pg-dump":
                assert spec.get("container"), f"{name}: container required"
            elif method == "docker-volume":
                assert spec.get("volume_names"), f"{name}: volume_names required"
            elif method == "paths":
                assert spec.get("paths"), f"{name}: paths required"
        if st.get("placement") == "single-writer":
            rep = st.get("replication") or {"mode": "snapshot"}
            assert rep.get("mode") in ("native", "snapshot", "continuous"), name
            if rep.get("mode") == "continuous":
                assert rep.get("data_path"), f"{name}: continuous requires data_path"

    # Public edge: Traefik + cloudflared replicated (multi-connector). Origin = live CF tunnel
    # (k-cloudflare: https://traefik:443) — do not invent :80 in validators.
    tr = stacks["stacks"]["traefik"]
    assert tr.get("placement") == "replicated", "traefik must be placement=replicated"
    assert "kpihx-s25" in (tr.get("carriers") or []), "traefik carriers must keep kpihx-s25"
    assert int((tr.get("health") or {}).get("port") or 0) == 443, "traefik health.port=443"
    cf = stacks["stacks"]["cloudflared"]
    assert cf.get("placement") == "replicated", "cloudflared must stay replicated"
    traefik_compose = (ROOT / "assets" / "compose" / "traefik" / "compose.yaml").read_text(
        encoding="utf-8"
    )
    assert "healthcheck:" in traefik_compose, "traefik compose needs healthcheck (additive)"
    assert "wildcard-certs" in traefik_compose, "traefik wildcard-certs labels must remain"
    assert "redirections.entryPoint.to=websecure" in traefik_compose, "HTTPS redirect must remain"
    assert (ROOT / "scripts" / "ops" / "edge_resilience.py").is_file()

    # Forbidden legacy names (migration): no shared CI pool / old host labels in skill tree
    # Tokens built at runtime so this file does not contain the banned spellings as literals.
    banned = (
        "home" + "lab",
        "docker" + "host",
        "docker" + "-host",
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
        for bad in banned:
            assert bad not in low, f"forbidden token {bad!r} in {path.relative_to(ROOT)}"

    gr = ROOT / "assets" / "compose" / "gitlab-runner"
    assert (gr / "compose.yaml").is_file()
    assert (gr / "register.example.sh").is_file()
    gr_compose = (gr / "compose.yaml").read_text(encoding="utf-8")
    assert "FLUID_RUNNER_TAG" in gr_compose or "infras.json" in gr_compose.lower()
    for key in ("node-a", "node-b", "kpihx-s25"):
        assert key in (infra.get("infras") or {}), f"infras.json missing {key}"

    # CI template + ops tools (GitLab Runner × Fluid)
    ci_tmpl = ROOT / "assets" / "ci-templates" / "docker-compose.yml"
    assert ci_tmpl.is_file(), "missing assets/ci-templates/docker-compose.yml"
    ci_body = ci_tmpl.read_text(encoding="utf-8")
    assert "CI_RUNNER_TAG" in ci_body, "CI template must use CI_RUNNER_TAG"
    assert re.search(r"(?m)^fluid:\s*$", ci_body), "CI template must define job 'fluid'"
    assert "$CI_RUNNER_TAG" in ci_body, "CI tags must reference $CI_RUNNER_TAG"
    assert not (ROOT / "scripts" / "ops" / "runner-register.py").is_file(), (
        "runner-register.py removed — register is manual (deploy-on-infra.md §6)"
    )
    assert (ROOT / "scripts" / "ops" / "ci_tool.py").is_file()
    env_ex = (ROOT / "assets" / ".env.example").read_text(encoding="utf-8")
    assert "FLUID_GITLAB_RUNNER_TOKEN" not in env_ex

    infra_keys = set((infra.get("infras") or {}).keys())
    ext_path = ROOT / "assets" / "external-stacks.jsonc"
    assert ext_path.is_file(), "missing assets/external-stacks.jsonc"
    ext_stacks = load_jsonc(ext_path)
    assert "order" not in ext_stacks, "external-stacks.jsonc must not define 'order'"
    for name, st in (ext_stacks.get("stacks") or {}).items():
        assert "ci" not in st, f"{name}: no ci block — provenance is external-stacks.jsonc"
        assert st.get("placement") in ("single-writer", "replicated"), name
        carriers = st.get("carriers") or []
        assert carriers, f"{name}: carriers required"
        for c in carriers:
            assert c in infra_keys, f"{name}: carrier {c!r} not in infras.json"
        assert "backup" in st and st["backup"] in (True, False), f"{name}: backup bool required"
        assert st.get("compose_dir"), f"{name}: compose_dir required"
        assert st.get("project_name"), f"{name}: project_name required"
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
        "backup_on_boot",
        "backup_accuracy",
    ):
        assert key in setup and setup[key], f"setup.{key} required in fluid.jsonc"

    assert (ROOT / "assets" / "compose" / "fluid" / "syncthing" / "compose.yaml").is_file(), (
        "missing assets/compose/fluid/syncthing/compose.yaml"
    )
    assert (ROOT / "scripts" / "ops" / "ensure-syncthing.py").is_file(), (
        "missing scripts/ops/ensure-syncthing.py"
    )
    assert (ROOT / "scripts" / "ops" / "setup.py").is_file(), (
        "missing scripts/ops/setup.py (sole installer)"
    )
    assert (ROOT / "scripts" / "fluid.sh").is_file(), "missing scripts/fluid.sh"
    assert (ROOT / "scripts" / "api" / "app.py").is_file(), "missing scripts/api/app.py"
    assert (ROOT / "scripts" / "core" / "lib.sh").is_file(), "missing scripts/core/lib.sh"
    assert (ROOT / "scripts" / "core" / "paths.py").is_file(), "missing scripts/core/paths.py"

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

    print("stacks.jsonc + fluid.jsonc + infras.json + assets/.env.example OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
