# Fluid

P2P meta-placement orchestrator for Docker Compose stacks across Tailscale nodes.

## Layout
- `assets/stacks.jsonc` — Fundamental internal stacks (ordered).
- `assets/fluid.jsonc` — Global runtime, sync, backup, and timer settings.
- `assets/infras.json` — Carrier node inventory.
- `assets/ci-templates/docker-compose.yml` — Shared GitLab CI template for external app stacks.
- `fluid-board/` — Git submodule for the Fluid P2P dashboard UI.
- `scripts/` — CLI (`fluid.sh`), P2P API (`api/app.py`), replication, backup, and ops helpers.
- `docs/` — Architecture, failover, and deployment guides.
- `tests/` — Unit and contract test suite (`make check`).

## Runtime State (outside git)
- `~/.config/fluid/external-stacks.jsonc` — External app stacks auto-registered by CI/CD.
- `~/.config/fluid/apps/<stack>/` — External app `docker-compose.yml` and `.env`.
- `~/.local/share/fluid/` — Snapshots, encrypted backups, continuous data, and Syncthing home.

## Quickstart
```bash
cp .env.example .env   # fill FLUID_DEPLOY_TOKEN and FLUID_VAULT_PASSPHRASE
make install           # installs `fluid` CLI via uv tool (non-editable)
fluid --version
fluid status
fluid place <stack>
```
