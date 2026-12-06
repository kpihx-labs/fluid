#!/usr/bin/env python3
"""Validate Fluid asset manifests parse."""

from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_jsonc(path: pathlib.Path) -> dict:
    text = re.sub(r"(?m)^[ \t]*//.*\n", "", path.read_text(encoding="utf-8"))
    return json.loads(text)


def main() -> int:
    stacks = load_jsonc(ROOT / "assets" / "stacks.jsonc")
    cfg = load_jsonc(ROOT / "assets" / "fluid.jsonc")
    infra = json.loads((ROOT / "assets" / "infra.json").read_text(encoding="utf-8"))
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
    token = str((cfg.get("deploy") or {}).get("token") or "").strip()
    assert token, "deploy.token must be non-empty (shared mutation secret)"
    assert "node-b" in (infra.get("infras") or {}), "infra.json incomplete"
    for name, st in stacks["stacks"].items():
        assert st.get("placement") in ("single-writer", "replicated"), name
        assert st.get("carriers"), name
        if st.get("placement") == "single-writer":
            rep = st.get("replication") or {"mode": "snapshot"}
            assert rep.get("mode") in ("native", "snapshot", "continuous"), name
            if rep.get("mode") == "continuous":
                assert rep.get("data_path"), f"{name}: continuous requires data_path"
    cont = cfg.get("continuous") or {}
    assert int(cont.get("resync_interval_sec", 30)) >= 10
    print("stacks.jsonc + fluid.jsonc + infra.json OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
