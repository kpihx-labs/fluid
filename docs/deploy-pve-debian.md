# Deploy on node-a (machine addendum)

**Full procedure:** [`deploy-on-infra.md`](deploy-on-infra.md) (canonical playbook).  
This file is **host-only**: tools to have ready + gates for `node-a`. Do **not** repeat place/cutover steps here.

**Do not run until KπX says go.**

## Prerequisites — host tools

Install / verify on this machine before following `deploy-on-infra.md`:

| Tool | Why |
|------|-----|
| **Docker** + **compose plugin** | Runs every Fluid stack (`compose up` / `fluid place`) |
| **git** | Skill submodule sync; `fluid deploy` pushes; peer `POST /deploy` pulls |
| **Tailscale** | P2P underlay (API :7676, MagicDNS, peer discovery via `infras.json`) |
| **python3** | `fluid` CLI + `src/fluid/` (`src/fluid/ops/p2p.py`, `src/fluid/backup/backup.py`, `src/fluid/validate/assets.py`) |
| **GPG** | Symmetric encrypt of backup archives (`gpg -c`, `FLUID_VAULT_PASSPHRASE`) |
| **SQLite3** | Online-safe dump for stacks with `backup_spec.method=sqlite-volume`; DB-bearing Docker volume selected generically from the live DB path (`sqlite_live_path`/`sqlite_db`) via `docker inspect`, tolerating extra volumes |
| **rclone** | Upload encrypted backups to the remote in `fluid.jsonc` → `backup.rclone`; `backup.keep=2`, 2-copy retention cap per backup on local + colocated `.Trash-*`/`.rclone-trash`/configured `backup_dir` + remote live/trashed with direct `--drive-use-trash=false` deletion, never emptying general user trash |
| **systemd --user** | Timers `fluid-watch` / `fluid-continuous` / `fluid-snapshot@` / `fluid-backup` (installed by `fluid setup` via `place fluid` / `deploy` — see `deploy-on-infra.md` § timers); `Restart=on-failure` / `RestartSec=5s`, elapsed-timer self-heal by `fluid watch` (`reset-failed` + `restart`), no `Persistent=true` on monotonic timers |

```bash
docker version && docker compose version
git --version && python3 --version
tailscale status
command -v gpg sqlite3 rclone
systemctl --user status 2>/dev/null | head -1 || echo "WARN: enable lingering if needed (loginctl enable-linger)"
```

## This host only

1. Tailscale identity / MagicDNS must match **`node-a`** in `assets/infras.json`.
2. Then execute **only** [`deploy-on-infra.md`](deploy-on-infra.md) (from-zero: secrets → compose pull/place → go-live). No parallel checklist here.
