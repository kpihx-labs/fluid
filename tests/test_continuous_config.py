#!/usr/bin/env python3
"""Validate Syncthing config XML generated for continuous stacks."""

from __future__ import annotations

import json
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fluid.replication.continuous import (  # noqa: E402
    build_config_xml,
    continuous_stacks,
    load_cfg,
    load_infra,
    load_stacks,
    pretty_xml,
)
from fluid.ops.window import replication_of  # noqa: E402


def main() -> int:
    cfg, stacks, infra = load_cfg(), load_stacks(), load_infra()
    cont = continuous_stacks(stacks, cfg)
    assert "nextcloud" in cont, f"expected nextcloud continuous, got {list(cont)}"
    rep = replication_of((stacks.get("stacks") or {})["nextcloud"], cfg)
    assert rep["mode"] == "continuous"
    assert rep["data_path"]
    assert rep["interval_sec"] == 30

    carriers = (stacks.get("stacks") or {})["nextcloud"]["carriers"]
    identity = carriers[0]
    root, meta = build_config_xml(
        identity=identity,
        cfg=cfg,
        stacks=stacks,
        infra=infra,
        holder_of={"nextcloud": identity},
    )
    xml_text = pretty_xml(root)
    # Syntax: ElementTree + ensure folders/devices present
    parsed = ET.fromstring(xml_text)
    assert parsed.tag == "configuration"
    folders = parsed.findall("folder")
    devices = parsed.findall("device")
    assert any(f.get("id") == "fluid-nextcloud" for f in folders), folders
    nc = next(f for f in folders if f.get("id") == "fluid-nextcloud")
    assert nc.get("type") == "sendonly"
    assert int(nc.get("rescanIntervalS") or 0) == 30
    assert len(devices) >= 2

    # Successor view: receiveonly
    root2, _ = build_config_xml(
        identity=carriers[1],
        cfg=cfg,
        stacks=stacks,
        infra=infra,
        holder_of={"nextcloud": identity},
    )
    xml2 = pretty_xml(root2)
    ET.fromstring(xml2)
    f2 = next(
        f
        for f in ET.fromstring(xml2).findall("folder")
        if f.get("id") == "fluid-nextcloud"
    )
    assert f2.get("type") == "receiveonly", f2.get("type")

    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "config.xml"
        out.write_text(xml_text, encoding="utf-8")
        ET.parse(out)

    print(
        json.dumps(
            {
                "ok": True,
                "continuous_stacks": list(cont),
                "folders": [f.get("id") for f in folders],
                "devices": [d.get("name") for d in devices],
                "meta_folders": meta.get("folders"),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as e:
        print(json.dumps({"ok": False, "error": str(e)}), file=sys.stderr)
        raise SystemExit(1)
