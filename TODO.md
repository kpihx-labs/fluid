# TODO — Public hostname migration (kpihx-labs → fluid-pve-debian)

Pending cutovers from the old Cloudflare Tunnel **`kpihx-labs`** (legacy infrastructure / 4PI Agile Lab) to the new tunnel **`fluid-pve-debian`** (PVE).

**Rule:** migrate **one hostname at a time**. Create or confirm the Published application route on `fluid-pve-debian` → `https://traefik:443`, switch DNS (CNAME / Tunnel target to `c73ec72d-9239-4d8b-9e8c-988ff34d481f.cfargotunnel.com`) **only after** the corresponding app is **deployed and verified on PVE**, then smoke the public URL before the next hostname. Do not batch-move routes.

Canonical tunnel inventory (old): see live Zero Trust routes on `kpihx-labs` and `k-cloudflare/references/tunnel-ingress-traefik.md`. Narrative of edge work so far: `references/CHANGELOG.md`.

---

## First candidate

| Hostname | Route on `fluid-pve-debian` | DNS today | Blocker / next |
|----------|----------------------------|-----------|----------------|
| **`www.kpihx-labs.com`** | **Done** (Published application → `https://traefik:443`) | Still Tunnel **`kpihx-labs`** (`db6721cb-….cfargotunnel.com`, Proxied) | **First DNS cutover** once Traefik on PVE is confirmed serving www (portal / matching router + healthy origin). Then point www DNS at `fluid-pve-debian`. |

---

## Remaining hostnames on old tunnel `kpihx-labs` (13 published apps)

Full set currently published on the legacy infrastructure tunnel (all service `https://traefik:443`). Migrate only when each backend exists and is verified on PVE.

| # | Hostname | Notes |
|---|----------|--------|
| 1 | `sentinel.kpihx-labs.com` | Wait for sentinel on PVE |
| 2 | `whoami.kpihx-labs.com` | Optional smoke host |
| 3 | `kpihx-labs.com` (apex) | Route already on `fluid-pve-debian`; DNS still on old tunnel — cut over after portal/site verified on PVE (same pattern as www) |
| 4 | `www.kpihx-labs.com` | See **First candidate** above |
| 5 | `tick.kpihx-labs.com` | Access-protected on old setup |
| 6 | `whats.kpihx-labs.com` | Access-protected on old setup |
| 7 | `mail.kpihx-labs.com` | Access-protected on old setup |
| 8 | `live.kpihx-labs.com` | Access-protected on old setup |
| 9 | `ai.kpihx-labs.com` | Access-protected on old setup |
| 10 | `stock-api.kpihx-labs.com` | Wait for stock-api (+ postgres) on PVE |
| 11 | `n8n.kpihx-labs.com` | Wait for n8n on PVE |
| 12 | `sapient-ai.kpihx-labs.com` | Wait for sapient on PVE |
| 13 | `sapient-api.kpihx-labs.com` | Wait for sapient on PVE |

**Exact DNS change when ready (example www):** edit the Proxied Tunnel/CNAME for that name from `db6721cb-6bfe-4750-b55a-124e6dc74388.cfargotunnel.com` → `c73ec72d-9239-4d8b-9e8c-988ff34d481f.cfargotunnel.com`. Proxied records flip at the Cloudflare edge nearly immediately — the old tunnel stops receiving that hostname as soon as DNS is updated.

---

## Post-migration DNS cleanup (not yet applied — 2026-12-12)

> **Superseded 2026-12-31:** `upstream_dns` no longer uses bare `100.100.100.100` —
> see `docs/insights.md` § « AdGuard split-DNS overhaul (2026-12-31) » for the
> `'[/ts.net/]100.100.100.100'` + DoH + injected-fallback fix, persisted via
> `assets/compose/adguard/sync-adguard-config.py`.

> Values below are illustrative examples, not authoritative config; inject real values at deploy time.

These are follow-ups from the AdGuard role investigation. Do NOT execute before the stated preconditions.

1. **Retirer `e.g. <legacy-dns>` de `upstream_dns` / `bootstrap_dns` d'AdGuard** (config live sur PVE Debian, `/opt/adguardhome/conf/AdGuardHome.yaml`) **après retrait effectif du LXC legacy infrastructure `e.g. <legacy-dns>`** — il sert encore aujourd'hui. Valeurs cibles : `e.g. <campus-dns-a>`, `e.g. <campus-dns-b>` uniquement.
2. **Finir la bascule DNS publique** du tunnel legacy `db6721cb-6bfe-4750-b55a-124e6dc74388.cfargotunnel.com` vers `fluid-pve-debian` (`c73ec72d-9239-4d8b-9e8c-988ff34d481f.cfargotunnel.com`) — voir la section « First candidate » / « Exact DNS change when ready » ci-dessus. Un hostname à la fois, une fois le backend vérifié sur PVE.

Note: le Split DNS Tailscale pour `kpihx-labs.com` passe à `e.g. <node-tailnet-ip>` (action séparée). Le domaine `e.g. <private-domain>` reste volontairement sur `e.g. <legacy-dns>` tant que le LXC est actif.

---

## Future AI Gateway (`ai.kpihx-labs.com`)
- [x] Créer le stack `ai-gateway` dans Fluid (`assets/compose/ai-gateway/`, `single-writer`, `carriers: ["node-a", "node-b", "node-c"]`) avec sécurité durcie (tokens Bearer SHA-256 scopés, rate-limit, concurrence, SSE streaming) et premier backend **OpenVINO** via `tailscale serve --bg --https=11437`.
- [ ] Étendre `ai-gateway` aux autres services IA : Colibri (`node-b`), Ollaya (`node-b`, `node-a`), Piper/Edge-TTS (`node-b`, `node-a`), Hex, QMD, Remove-bg, OCR (`node-b`).

## Final migration step — Docker teardown then Split DNS cutover (2026-12-15)

> All IPs below are illustrative examples (`e.g. <legacy-dns>`, `e.g. <node-tailnet-ip>`), not authoritative values. Inject real values at deploy time. This section is the LAST step of the current migration work.

This is the final step of the legacy infrastructure → PVE Debian migration. Do NOT execute it before everything else is finished and verified.

1. **Fully disconnect / remove Docker from the stack** — tear down the legacy legacy infrastructure services only once every moved service is deployed and verified on PVE Debian. Keep the legacy resolver reachable until the very end so clients keep resolving during the teardown.
2. **After the Docker teardown, switch the Tailscale Split DNS entries** for both `<private-domain>` (private-domain) and `kpihx-labs.com` from the legacy resolver (`e.g. <legacy-dns>`) to the PVE Debian AdGuard resolver (`e.g. <node-tailnet-ip>`, port 53 UDP/TCP), **and remove `e.g. <legacy-dns>` from the `kpihx-labs.com` Split DNS list** (currently both `e.g. <legacy-dns>` and `e.g. <node-tailnet-ip>` are present during the transition). This is the FINAL action — do not do it earlier. The `fluid` split entry already targets the PVE resolver.
3. **Verification after the switch:**
   - `tailscale dns status` on representative clients — confirm both split entries show the new resolver.
   - `tailscale dns query sentinel.<private-domain>` and `tailscale dns query www.kpihx-labs.com`.
   - Plain `dig sentinel.<private-domain>` / `dig www.kpihx-labs.com` from a client (no `@server`) — proves the split is active in the client resolver.
   - `dig @e.g. <node-tailnet-ip> sentinel.<private-domain>` directly against the PVE resolver (UDP and `+tcp`).
   - Smoke-test the affected service URLs.
4. **Rollback plan:** if anything breaks, revert BOTH split entries in the Tailscale console to the legacy resolver (`e.g. <legacy-dns>`), re-run the verification commands, and undo any post-switch file edits. The legacy resolver must still be reachable for rollback to help — otherwise restore it first.

Keep Markdown docs generic: hosting-network IPs appear only as `e.g. <placeholder>` examples, never as truth values. Public resolvers (`1.1.1.1`, `8.8.8.8`) and public hostnames (`*.kpihx-labs.com`) may be hardcoded.

---

## Architecture & Migration Notes (2026-12-16)

- **Fluid standalone project**: moved to `~/Labs/KpihX-Labs/fluid` (`kpihx-labs/fluid` on GitHub & GitLab); lightweight pointer skill `k-fluid` in `~/.agents/skills/k-fluid`.
- **Fundamental internal stacks remaining to deploy on `node-a`**: `portainer` (`portainer.kpihx-labs.com`), `proxmox` (`proxmox.kpihx-labs.com` via Traefik dynamic route), and `watchtower`.
- **External app stacks to migrate later** (via `include: kpihx-labs/fluid /assets/ci-templates/docker-compose.yml` → `~/.config/fluid/external-stacks.jsonc`):
  - `stock-api`
  - `kpihx-labs` (portal)
- **`sentinel`**: removed from `stacks.jsonc`; will be permanently deleted in favor of **`fluid-board`** (git submodule `~/Labs/KpihX-Labs/fluid/fluid-board/`, `kpihx-labs/fluid-board`, `https://fluid.kpihx-labs.com`).
