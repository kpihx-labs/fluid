# Fluid multi-device — P2P sync

## Model

Every peer runs its own **`fluid`** HTTP API (Tailscale). No central board.
Stack name is **`fluid`** (former `fluid-board` removed). Human UI at
`fluid.kpihx-labs.com` is **on by default** (`assets/fluid.jsonc` → `ui.enabled`)
and detachable (drop `fluid-ui` service).

Source of truth:

| File | Role |
|------|------|
| `assets/stacks.jsonc` | `order`, per-stack `carriers`, `placement` |
| `assets/infra.json` | Tailscale MagicDNS / IPs per infra |
| `assets/fluid.jsonc` | timings & API bind (`heartbeat_sec`, `ttl_sec`, …) |

Underlay = **Tailscale**. Cloudflare = public edge only.

## Placement

- `placement: single-writer` — one holder (postgres, vaultwarden, traefik, n8n, …)
- `placement: replicated` — parallel members (cloudflared, gitlab-runner, fluid, watchtower)

`carriers` list order = P2P chain (upstream preference).

## Protocol

1. **Pull** before `compose up` (`fluid_carry`): query upstream carriers’
   `GET /status/{service}` ; if one holds → **skip** ; if none → **start**.
2. **Push** every `sync.heartbeat_sec` (default **15s**) from holder to **direct
   successor only** (`POST /signal`).
3. **TTL** `sync.ttl_sec` (default **45s**): silence ⇒ **one** confirm pull, then relay.
4. **Epoch** increments on each take-over ; returning node must not overwrite a higher epoch.

Stack `fluid` itself is always started locally (mesh bootstrap) — replicated.

## Commands

```bash
fluid.sh ready          # Tailscale + infra.json identity
fluid.sh carry fluid    # API (+ UI) on this peer
fluid.sh carry postgres # P2P-gated
fluid.sh peers
fluid.sh watch          # successor TTL scan (one-shot)
```

## Out of scope

- Swarm / etcd / Redis bus
- Auto data restore (still backup runbook before orphan start)
