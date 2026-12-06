# Fluid multi-device

## Model

Devices are peers on Tailscale. A stack runs where its own `carriers` list says so. Nothing else ranks a device.

```
  node-a     node-b     kpihx-s25
         │                  │               │
         └──────── Tailscale underlay ──────┘
                         │
              assets/stacks.jsonc
              (order + per-stack carriers)
```

Source of truth: `assets/stacks.jsonc` only.

| Field | Meaning |
|-------|---------|
| `order` | Deploy / carry priority of stacks (first = highest). Sole service ranking. |
| `stacks.<name>.carriers` | Devices allowed to run **that** stack. List order = try this device first, then the next. Defined **per stack**, not globally. |

Nothing else names or ranks a device.

Forbidden carrier: `kpihx-dockerhost` (homelab LXC).

## Devices (runtime only — not ranks)

| Device | How a stack usually runs there |
|--------|--------------------------------|
| `node-a` | Docker Compose |
| `node-b` | Docker Compose |
| `kpihx-s25` | Termux (and/or Docker if present) |

If a device is in a stack’s `carriers`, it may carry that stack. Full stop.

## Carriers today

Do not memorize a global hierarchy. Open `stacks.jsonc`.

Examples (must match the file):

- Stacks that list `["node-a", "node-b", "kpihx-s25"]` — e.g. traefik, cloudflared, adguard, vaultwarden, postgres, nextcloud, n8n, gitlab-runner, watchtower, fluid-board.
- Stacks that list `["node-a", "node-b"]` — e.g. kpihx-labs, kpihx-labs-assets, stock-api, sentinel, portainer.

Change a stack’s placement by editing **that** stack’s `carriers` (and `order` if priority among stacks changes). Never by inventing a device label.

## When a listed carrier is down

1. Peer missing on Tailscale and/or `fluid.sh check` fails for that host.
2. On the **next** entry in **that stack’s** `carriers`: restore data if needed, then `fluid.sh carry <stack>`.
3. Stateful stacks (vault, postgres, n8n, nextcloud, …): **one writer**. Stop on the previous host before start on the next.
4. cloudflared: a connector per device that lists it is fine; Cloudflare uses healthy ones.
5. gitlab-runner: a runner per device that lists it is fine; GitLab uses online runners.

## Sync

| What | How |
|------|-----|
| Compose / stack defs | git skill `fluid` |
| Secrets | vault / `.env` per device (not git) |
| Volume data | `scripts/backup/backup-critical.sh` then restore on the target before carry |

## Termux (kpihx-s25)

When `kpihx-s25` is in a stack’s `carriers` and Docker Compose is not usable there:

- `cloudflared` → binary `tunnel run --token …` (see `deploy-on-infra.md` §7)
- `gitlab-runner` → Termux binary / shell executor (see `deploy-on-infra.md` §6)
- Other listed stacks stay blocked until a concrete Termux/Docker path exists for that stack — do not invent a special device class; just leave them uncarried on that device.

## Out of scope

- Swarm / KEDA
- Dual-active writers for stateful volumes

## Pointers

- `references/inventory-dockerhost.md`
- `references/deploy-on-infra.md`
