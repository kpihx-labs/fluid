# Deploy on node-a

Canonical steps: **`deploy-on-infra.md`**.

Before any carry on this host:

1. Tailscale up as `node-a` (see `assets/infra.json`).
2. `fluid.sh ready` must pass (MagicDNS + identity).
3. Publish Fluid API port **7676** on Tailscale (compose maps host:7676).
4. Carry `fluid` first, then other stacks in `order`.

**Do not run until KπX says go.**
