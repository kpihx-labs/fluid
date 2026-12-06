# Deploy Fluid stacks on node-a (after Ubuntu push)

Do **not** auto-run until KπX says go. Homelab LXC stays up until cutover is proven.

## Prerequisites on pve-debian

```bash
# docker + compose plugin, user in docker group
sudo apt-get install -y docker.io docker-compose-plugin
sudo usermod -aG docker kpihx
# re-login
docker network create proxy || true
```

## Pull skill

```bash
cd ~/.agents
git pull gitlab main   # or github
git submodule update --init skills/fluid
~/.agents/skills/fluid/scripts/fluid.sh status
```

## Order (carry high → low)

```bash
F=~/.agents/skills/fluid/scripts/fluid.sh
# copy .env.example → .env and fill secrets first for each stack
$F carry traefik
$F carry cloudflared
$F carry adguard
$F carry vaultwarden   # after volume restore from LXC
$F carry postgres
$F carry nextcloud
$F carry n8n
$F carry portainer     # inspect only
$F carry fluid-board
```

## Cutover DNS / URLs

Keep `*.kpihx-labs.com` via Traefik + Cloudflare tunnel. Point LAN resolvers at AdGuard on VM101 when ready.
