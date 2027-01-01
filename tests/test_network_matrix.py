#!/usr/bin/env python3
"""Live 6-scenario network matrix verifier for Fluid (CI/CD post-deploy gate).

Simulates all 6 scenarios deterministically from any network:
  - S2/S4/S6 (OFF Tailscale: Eduroam / 4G / Other Wi-Fi):
      * Public DoH (1.1.1.1): status=0 for pages + public-tunnel, NXDOMAIN (status=3) for tailscale-only
      * HTTPS via Cloudflare Edge IP (--resolve): valid TLS + expected HTTP status
  - S1/S3/S5 (ON Tailscale: Eduroam / 4G / Other Wi-Fi):
      * Direct HTTPS on EVERY active carrier (--resolve to PVE & Ubuntu): proves symmetric Traefik mesh-fallback

Usage:
  FLUID_DOMAIN=example.com FLUID_CARRIER_IPS="100.117.171.4,100.82.95.70" python3 tests/test_network_matrix.py --live
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import ssl
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MATRIX_PATH = Path.home() / ".config" / "fluid" / "routing-matrix.jsonc"
CONTAINER_MATRIX_PATH = Path("/config/routing-matrix.jsonc")
FALLBACK_MATRIX_PATH = ROOT / "assets" / "routing-matrix.example.jsonc"


def load_matrix(domain: str, matrix_path: Path | None = None) -> dict:
    env_p = Path(os.environ["FLUID_ROUTING_MATRIX"]) if os.environ.get("FLUID_ROUTING_MATRIX") else None
    if matrix_path:
        path = matrix_path
    elif env_p and env_p.is_file():
        path = env_p
    elif CONTAINER_MATRIX_PATH.is_file():
        path = CONTAINER_MATRIX_PATH
    elif DEFAULT_MATRIX_PATH.is_file():
        path = DEFAULT_MATRIX_PATH
    else:
        path = FALLBACK_MATRIX_PATH
    raw = path.read_text(encoding="utf-8")
    cleaned = "\n".join(
        line for line in raw.splitlines() if not line.lstrip().startswith("//")
    ).replace("${FLUID_DOMAIN}", domain)
    data = json.loads(cleaned)
    # Dynamically merge external-stacks.jsonc so any newly CI-registered app is verified automatically
    ext_path = Path(os.environ.get("FLUID_EXTERNAL_STACKS", str(Path.home() / ".config" / "fluid" / "external-stacks.jsonc")))
    if ext_path.is_file():
        try:
            ext_raw = "\n".join(
                line for line in ext_path.read_text(encoding="utf-8").splitlines()
                if not line.lstrip().startswith("//")
            )
            ext_stacks = (json.loads(ext_raw) or {}).get("stacks") or {}
            known = {item["host"] for tier in data["tiers"].values() for item in tier}
            for name, meta in ext_stacks.items():
                if not isinstance(meta, dict) or meta.get("deleted"):
                    continue
                host = meta.get("host")
                if not host or host in known:
                    continue
                tier_key = meta.get("exposure") or "public-tunnel"
                if tier_key not in data["tiers"]:
                    tier_key = "public-tunnel"
                data["tiers"][tier_key].append({
                    "service": name,
                    "host": host,
                    "path": meta.get("verify_path") or "/",
                    "expect": [200, 301, 302, 401],
                })
                known.add(host)
        except Exception:
            pass
    return data


def doh_query(host: str) -> tuple[int, list[str]]:
    endpoints = (
        f"https://1.1.1.1/dns-query?name={host}&type=A",
        f"https://dns.google/resolve?name={host}&type=A",
        f"https://cloudflare-dns.com/dns-query?name={host}&type=A",
    )
    last_err: Exception | None = None
    for url in endpoints:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
            with urllib.request.urlopen(req, timeout=6) as r:
                data = json.loads(r.read())
                ips = [a["data"] for a in data.get("Answer", []) if a.get("type") == 1]
                return int(data.get("Status", -1)), ips
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"all DoH endpoints failed for {host}: {last_err}")


def http_probe(host: str, path: str, resolve_ip: str | None = None) -> int:
    target = resolve_ip or host
    try:
        ctx = ssl.create_default_context()
        raw_sock = socket.create_connection((target, 443), timeout=6)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        conn = http.client.HTTPSConnection(host, 443, timeout=6, context=ctx)
        conn.sock = tls_sock
        conn.request("GET", path, headers={"Host": host, "User-Agent": "fluid-matrix-verify/1.0"})
        resp = conn.getresponse()
        code = int(resp.status)
        conn.close()
        return code
    except Exception:
        return 0


def run_live(domain: str, carriers: list[str]) -> int:
    matrix = load_matrix(domain)
    tiers = matrix["tiers"]
    failures: list[str] = []

    # Resolve Cloudflare Edge IP dynamically from apex domain
    apex_status, apex_ips = doh_query(domain)
    if apex_status != 0 or not apex_ips:
        print(f"FAIL: apex {domain} public DoH failed (status={apex_status})")
        return 1
    cf_ip = apex_ips[0]

    # 1. Pages tier (must work OFF-TS via CF Edge and via default DNS)
    for item in tiers["pages"]:
        host, path, expect = item["host"], item["path"], set(item["expect"])
        st, _ = doh_query(host)
        if st != 0:
            failures.append(f"[S2/S4/S6 DNS] pages {host}: expected NOERROR(0), got {st}")
        code_cf = http_probe(host, path, cf_ip)
        if code_cf not in expect:
            failures.append(f"[S2/S4/S6 HTTP] pages {host}{path} via CF({cf_ip}): got {code_cf}, expected {sorted(expect)}")
        code_def = http_probe(host, path)
        if code_def not in expect:
            failures.append(f"[S1/S3/S5 HTTP] pages {host}{path} via default DNS: got {code_def}, expected {sorted(expect)}")

    # 2. Public-tunnel tier (must work OFF-TS via CF Edge AND ON-TS on EVERY carrier)
    for item in tiers["public-tunnel"]:
        host, path, expect = item["host"], item["path"], set(item["expect"])
        st, _ = doh_query(host)
        if st != 0:
            failures.append(f"[S2/S4/S6 DNS] public-tunnel {host}: expected NOERROR(0), got {st}")
        code_cf = http_probe(host, path, cf_ip)
        if code_cf not in expect:
            failures.append(f"[S2/S4/S6 HTTP] public-tunnel {host}{path} via CF({cf_ip}): got {code_cf}, expected {sorted(expect)}")
        for ip in carriers:
            code_ts = http_probe(host, path, ip)
            if code_ts not in expect:
                failures.append(f"[S1/S3/S5 HTTP] public-tunnel {host}{path} via carrier({ip}): got {code_ts}, expected {sorted(expect)}")

    # 3. Tailscale-only tier (MUST be NXDOMAIN off-TS, MUST work ON-TS on EVERY carrier)
    for item in tiers["tailscale-only"]:
        host, path, expect = item["host"], item["path"], set(item["expect"])
        st, _ = doh_query(host)
        if st != 3:
            failures.append(f"[S2/S4/S6 DNS] tailscale-only {host}: expected NXDOMAIN(3), got {st}")
        for ip in carriers:
            code_ts = http_probe(host, path, ip)
            if code_ts not in expect:
                failures.append(f"[S1/S3/S5 HTTP] tailscale-only {host}{path} via carrier({ip}): got {code_ts}, expected {sorted(expect)}")

    total = sum(len(v) for v in tiers.values())
    if failures:
        print(f"FAIL: {len(failures)} assertion(s) failed across {total} services:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"PASS: all 6 network scenarios verified across {total} services and {len(carriers)} carriers.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Run live 6-scenario verification")
    parser.add_argument("--domain", default=os.environ.get("FLUID_DOMAIN", ""))
    parser.add_argument("--carriers", default=os.environ.get("FLUID_CARRIER_IPS", ""))
    args = parser.parse_args()
    if not args.live:
        print("Use --live with FLUID_DOMAIN and FLUID_CARRIER_IPS to execute live probes.")
        return 0
    if not args.domain:
        print("FAIL: FLUID_DOMAIN required for --live", file=sys.stderr)
        return 2
    carriers = [c.strip() for c in args.carriers.split(",") if c.strip()]
    return run_live(args.domain, carriers)


if __name__ == "__main__":
    raise SystemExit(main())
