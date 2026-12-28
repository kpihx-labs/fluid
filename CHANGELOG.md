# Changelog — Traefik / Fluid on node-a

Narrative of what was **actually done** in this deployment thread (Ubuntu workstation + SSH/tmux to `kpihx@pve-debian`, Browser Proxy, SCP/rsync). Difficulties and fixes are kept. Nothing here is copied from obsolete deploy docs.

## 1. Skill on the PVE host

Fluid was brought onto `kpihx@pve-debian` under  
`~/Labs/KpihX-Labs/.agents/skills/fluid` (pivot `~/.agents` → that tree).  
Later syncs used **SCP/rsync from Ubuntu → PVE** (user-authorized exception when git-only sync was blocked or insufficient).

## 2. GitLab Runner — automation built, then abandoned; manual create

### Attempted automation (then purged)

The skill briefly gained `scripts/ops/runner-register.py`, wired into `fluid.sh setup` / `fluid.sh setup runner` (with `--skip-runner`), reading `FLUID_GITLAB_RUNNER_TOKEN` from `assets/.env`. Research also covered modern create via `glab api POST user/runners` (`glrt-…`) then `gitlab-runner register --non-interactive`.

That path was **abandoned**. On Ubuntu the skill was cleaned:

- **Deleted** `scripts/ops/runner-register.py`
- **Removed** `FLUID_GITLAB_RUNNER_TOKEN` / related wiring from `.env.example`, `setup.py`, `fluid.sh`, `lib.sh`, tests
- **Removed** `fluid.sh setup runner` and `--skip-runner`

**Policy that remained:** **one runner per infra**, created **manually** in the GitLab UI — no Fluid automation script.

### What was done in the browser (Browser Proxy)

On group **kpihx-labs** (not a single app project as the long-term home):

1. Navigate from project runners up to the **group** runners page  
   (`https://gitlab.com/groups/kpihx-labs/-/runners` / Settings → CI/CD → Runners).
2. Open **Create group runner**.
3. Fill **description/name** = `pve-debian`, **tags** = `pve-debian` (Browser Proxy filled the fields; final **Create runner** was left for Ivann).
4. After create, the authentication token (`glrt-…`) was used on the host for register.

Legacy group runner **#51055873** tagged **`legacy-shared-runner`** was still online; the new PVE runner is **#61313225** named **`pve-debian`**.

### Install + register on PVE

- Host package from packages.gitlab.com → **`gitlab-runner` 19.6.2**.
- Interactive / register prompts used **executor `docker`**, default image **`docker:24`**, URL `https://gitlab.com`, description `pve-debian`.

### Difficulty — Offline because register wrote the user config

Register had been run **without writing the system config** systemd uses:

| File | Role | Outcome |
|---|---|---|
| `~/.gitlab-runner/config.toml` | user register | Had `[[runners]]` `pve-debian`, id `61313225`, executor docker, image `docker:24` |
| `/etc/gitlab-runner/config.toml` | **systemd** `gitlab-runner.service` | Empty of runners → no heartbeat → GitLab **Offline** |

**Fix applied on PVE:** copy user config into the system path, fix ownership/mode, restart the service:

```bash
sudo cp /home/user/.gitlab-runner/config.toml /etc/gitlab-runner/config.toml
sudo chown root:root /etc/gitlab-runner/config.toml
sudo chmod 600 /etc/gitlab-runner/config.toml
# then restart gitlab-runner.service
```

After that, system-mode `gitlab-runner list` showed **`pve-debian`** with config under `/etc/gitlab-runner/config.toml`.

### Tag / identity mismatch

Note recorded: runner tag / name **`pve-debian`** ≠ Fluid infra key **`node-a`** (`FLUID_IDENTITY` / `CI_RUNNER_TAG`).  
Ivann reported the alignment fixed (`j'ai fixe`); pipelines must use a tag that matches the runner actually registered.

## 3. Broken git submodule after SCP — repair from Ubuntu

After SCP of the skill to PVE, the **git submodule / module worktree** for Fluid was broken.  
**Repair from Ubuntu** (not a blind PVE-only fix): rsync of the module store and worktree, e.g. sources under  
`/home/user/Labs/KpihX-Labs/.agents/.git/modules/skills/fluid/` and  
`.../skills/fluid/` → matching paths on `pve-debian`, restoring a coherent HEAD (noted around `b64cec9` in status checks).

## 4. Fluid host setup and place

On PVE (tmux Fluid pane / SSH), in order:

```bash
docker network create proxy          # was missing; recreated when absent
cd ~/Labs/KpihX-Labs/.agents/skills/fluid
bash scripts/cli/fluid.sh setup      # systemd timers + Syncthing (runner register no longer part of setup)
bash scripts/cli/fluid.sh place fluid
bash scripts/cli/fluid.sh place --soft traefik
bash scripts/cli/fluid.sh place --soft cloudflared
```

**Results observed:** `proxy` network present; Fluid timers active; Traefik brought up healthy; **cloudflared kept Restarting** — missing tunnel id / **`CF_TUNNEL_TOKEN`**.

## 5. Cloudflare credentials — API token ≠ tunnel token

### Wrong first API token (`fluid-pve-debian`)

Browser Proxy opened `https://dash.cloudflare.com/profile/api-tokens` and filled a **custom** token **`fluid-pve-debian`**:

- Account: **Tunnel Write**, **Account Settings Read**
- Zone: **Zone Read** only — **no DNS Edit**

Unsuited for Traefik DNS-01 (needs DNS Edit) and **not** a substitute for cloudflared’s connector token.

### Correct DNS API token (`fluid-pve-debian-dns`)

Browser Proxy filled Create Token (custom / start from scratch), name **`fluid-pve-debian-dns`**:

- Account: Include All accounts → **Account Settings Read** only  
- Zone: Include All zones → **Zone Read** + **DNS Edit**  
- Expiration left default (No expiration)  
- Stopped before **Continue to summary** / **Create Token** (Ivann completed create)

Paste target on PVE (compose sibling `.env`, not inventing a second tree):

`~/Labs/KpihX-Labs/.agents/skills/fluid/assets/compose/traefik/.env`  
variable **`CF_DNS_API_TOKEN=`** (same name as `assets/compose/traefik/.env.example` line 1).  
Traefik compose injects it for Cloudflare **DNS-01 ACME**.

### Two secrets — still incomplete for the edge

| Variable | Used by | What it is |
|---|---|---|
| **`CF_DNS_API_TOKEN`** | Traefik (lego DNS-01) | Cloudflare **API** token (Zone Read + DNS Edit) |
| **`CF_TUNNEL_TOKEN`** | cloudflared (`TUNNEL_TOKEN`) | **Zero Trust tunnel** connector token — **not** created under Profile → API Tokens |

cloudflared on PVE still needs the tunnel token in `assets/compose/cloudflared/.env` and a restart; that step remains **pending**.

## 7. ACME env rename — `CF_DNS_API_TOKEN` → `CLOUDFLARE_DNS_API_TOKEN`

PVE Traefik logs showed ACME failing because lego expected **`CLOUDFLARE_DNS_API_TOKEN`**, while compose injected only **`CF_DNS_API_TOKEN`**.  
**Fix:** Ivann renamed the key in `compose/traefik/.env` on PVE; `compose.yaml` and `.env.example` were updated to match (`CLOUDFLARE_DNS_API_TOKEN`). Traefik was restarted to pick up the new name.

## 8. Tunnel connector + first public hostname (after DNS API token)

Once ACME env naming was fixed, the edge work continued on the **Zero Trust tunnel** side (separate from the DNS API token).

**(a) Tunnel JWT on PVE.** Ivann pasted the Cloudflare tunnel connector JWT into `assets/compose/cloudflared/.env`. Compose wires it as container `TUNNEL_TOKEN` via `TUNNEL_TOKEN=${CF_TUNNEL_TOKEN}` (the `.env` key used on PVE was `CF_TUNNEL_TOKEN`).

**(b) cloudflared healthy.** After `docker compose up -d` / place of cloudflared, the container stayed **Up** (no longer Restarting). Logs showed **four** `Registered tunnel connection` lines (quic to cdg edges). Zero Trust UI for tunnel **`fluid-pve-debian`** (`c73ec72d-9239-4d8b-9e8c-988ff34d481f`) moved to **Healthy** with one active replica.

**(c) Apex public hostname.** On Zero Trust → tunnel **fluid-pve-debian** → **Routes** → **Add route** → **Published application**: subdomain left empty, domain **`kpihx-labs.com`**, service **`https://traefik:443`**. Route is listed as Published application with that service (defaults). Overview shows **Routes 1**.

**(d) www still optional.** **`www.kpihx-labs.com`** is **not** on this tunnel yet. Add it the same way (subdomain `www`, same domain and `https://traefik:443`) if www should hit this connector.

**(e) `--soft` on replicated edge stacks.** Tracing `fluid_place` showed **`--soft` is a no-op for `placement: replicated`** stacks (`traefik`, `cloudflared`): they return after `compose up` before any holder / soft-skip logic. Prefer plain `place traefik` / `place cloudflared` going forward; `--soft` only matters for single-writer steal refusal.

**(f) Rename already logged.** The **`CF_DNS_API_TOKEN` → `CLOUDFLARE_DNS_API_TOKEN`** fix remains in §7 above; no change to that story.

## 9. www public hostname on fluid-pve-debian

**`www.kpihx-labs.com`** was added on tunnel **`fluid-pve-debian`** the same way as apex: Routes → Add route → Published application, subdomain **`www`**, domain **`kpihx-labs.com`**, service **`https://traefik:443`**. The routes list now shows both apex (#1) and www (#2), both Using defaults.

This matches the old legacy infrastructure tunnel **`kpihx-labs`**, which already had both apex and www (among 14 published apps), all pointing at **`https://traefik:443`**.

Cloudflare reported: route added successfully, but **DNS could not be created automatically** (www CNAME likely still owned by the old tunnel). Manual CNAME / DNS cutover may still be needed before public www traffic hits PVE.

**Caution — further hostname migration.** Moving the remaining public hostnames from old **`kpihx-labs`** (14 apps) onto **`fluid-pve-debian`** must be done carefully: **one route at a time**, verify each (DNS + tunnel route + live response) before the next, to avoid downtime. No other routes were migrated in this step.

## 2026-12-12 → 2026-12-15 — Migration DNS / agnosticisme réseau

> Les IP du réseau d'hébergement ci-dessus sont des faits historiques, pas des valeurs de configuration à copier.

Section narrative des actions réellement menées sur le thème DNS / agnosticisme réseau. Les valeurs du réseau d'hébergement sont citées **à titre historique** (`e.g. <lan-dns>`, `e.g. <legacy-dns>`, `e.g. <node-tailnet-ip>`) : ce ne sont pas des valeurs à recopier en configuration. Les résolveurs publics (`1.1.1.1`, `8.8.8.8`) et les hostnames publics (`*.kpihx-labs.com`) restent hardcodables.

1. **Règle d'agnosticisme réseau ajoutée** — GRAVÉ le 12/12, révisée le 12/12 — dans `fluid/AGENTS.md` (§ « Network agnosticism ») et `fluid/SKILL.md` (§ identique). Base autorisée = Tailscale : MagicDNS `100.100.100.100`, IPs `100.x`, suffixes tailnet (`*.tail<id>.ts.net`). Valeurs publiques (`1.1.1.1`, `8.8.8.8`, `*.kpihx-labs.com`) autorisées en dur. Valeurs du réseau d'hébergement (campus/LAN, `e.g. <lan-dns>`, IP d'un autre nœud) interdites comme configuration autoritaire : injection via variables/secrets (`${TAILNET_IP}`) ou noms MagicDNS ; DNS propre à chaque infra (une instance AdGuard par infra).

2. **Audit lecture seule** — 38 lignes de violation active recensées dans la config fluid (compose/templates/configs/docs), dont la ligne 39 de `assets/compose/traefik/compose.yaml` : `--certificatesresolvers.myresolver.acme.dnschallenge.resolvers=e.g. <legacy-dns>:53,1.1.1.1:53,8.8.8.8:53`. Environ 40 lignes de documentation concernées. Audit strictement lecture seule ; le rapport complet est dans la conversation. Un second agent travaillait en parallèle via tmux sur une comparaison DNS lecture seule — aucun panneau tmux n'a été touché.

3. **Correction appliquée** — `assets/compose/traefik/compose.yaml` ligne 39 : `e.g. <legacy-dns>:53` → `e.g. <node-tailnet-ip>:53` (résolveur PVE Debian, `100.64.0.1:53` historiquement), avec `1.1.1.1:53` et `8.8.8.8:53` conservés. Vérifié dans le diff git : une seule ligne du `dnschallenge.resolvers` modifiée, le reste du `command:` / des labels intact.

4. **AdGuard rendu agnostique** — la proposition `/tmp/adguard-compose-proposed.yaml` (fichier temporaire, non présent au moment de la rédaction) prévoyait : bootstrap/upstream = `100.100.100.100` (MagicDNS) uniquement ; réécritures `*.kpihx-labs.com` / `*.private-domain` / `dns.kpihx-labs.com` → `${TAILNET_IP}` ; suppression de références à stock-ai, `e.g. <campus-dns-a>` et `e.g. <legacy-dns>`. Le compose live `assets/compose/adguard/compose.yaml` lie le DNS à `${TAILNET_IP:?set this node tailnet IP at deploy}:53` (tcp+udp), admin `3000:80`, MagicDNS conservé dans `conf/`. Stack `adguard` passée en `placement: replicated` + `replication.mode: native` dans `assets/stacks.jsonc` (lignes 122-152), ajoutée au heal edge (`AGENTS.md` ligne 139, `scripts/core/lib.sh` `fluid_ensure_edge_replicas` ligne 1346). AdGuard = **une instance par infra**, jamais de dépendance au résolveur d'une autre infra.

5. **Split DNS Tailscale** — `fluid` → `e.g. <node-tailnet-ip>` (déjà en place) ; `private-domain` et `kpihx-labs.com` → `e.g. <legacy-dns>` (revert manuel d'Ivann pour garder les services actifs tant que Docker tourne). Bascule finale vers le résolveur PVE Debian prévue après démontage Docker (voir point 7). Vérifié le 14/12 dans la console Tailscale via browser-proxy : `fluid | Split DNS | 100.64.0.1`, `private-domain | Split DNS | 10.10.10.10`, `kpihx-labs.com | Split DNS | 10.10.10.10`, MagicDNS on, global nameservers vides, override off, search `tailnet.ts.net`, HTTPS certs on.

6. **Règle de généricisation des `.md`** — les IP du réseau d'hébergement n'apparaissent dans les documents que comme exemples étiquetés (`e.g. <placeholder>`), jamais comme valeurs de vérité ; les résolveurs publics `1.1.1.1`/`8.8.8.8` et les hostnames publics restent hardcodables. Appliqué à environ 13 fichiers `.md` dans `fluid/`, `k-tailscale/`, `k-pve-debian/` ; tag runner `private-domain` → `legacy-shared-runner` ; correction des lignes obsolètes `accept-dns=false` dans `k-pve-debian/references/insights.md`.

7. **Section ajoutée à `fluid/references/TODO.md`** — « Final migration step — Docker teardown then Split DNS cutover (2026-12-15) » : démontage Docker complet, puis bascule des deux entrées Split DNS vers le résolveur PVE Debian ; vérifications (`tailscale dns status`, `dig` client, `dig @<résolveur> <nom> UDP/+tcp`) ; rollback en remettant les deux entrées à l'ancien résolveur. IPs en exemples uniquement (`e.g. <legacy-dns>`, `e.g. <node-tailnet-ip>`).
8. **Déploiement effectif de l'AdGuard agnostique sur PVE Debian (15/12)** — configuration active `AdGuardHome.yaml` éditée en place sur le nœud (sauvegarde `.bak-pre-agnostic` conservée) : `bootstrap_dns` et `upstream_dns` réduits à `100.100.100.100` (MagicDNS) uniquement ; réécriture `stock-ai.kpihx-labs.com` supprimée ; réécritures `*.kpihx-labs.com` / `*.private-domain` / `dns.kpihx-labs.com` → `e.g. <node-tailnet-ip>` (IP locale du nœud, injectée au déploiement) ; DNSSEC actif, filtrage/cache actifs, interface web sur `0.0.0.0:80` (mapping hôte `3000:80`), port 53 publié. Conteneur redémarré doucement (disponible en 1 s, statut `healthy`), sans coupure pour `private-domain` / `kpihx-labs.com` dont le Split DNS pointe encore sur `e.g. <legacy-dns>` tant que Docker tourne. Validation : configuration active sans aucune IP de campus/LAN ni trace de stock-ai (scan `CLEAN`) ; requêtes DNS brutes UDP et TCP vers l'IP tailnet du nœud pour `www.kpihx-labs.com`, `sentinel.private-domain` et `dns.kpihx-labs.com` → `rcode 0`, une réponse chacune ; interface web interne `HTTP/1.1 200 OK`. Le compose versionné `assets/compose/adguard/compose.yaml` reste la source de vérité (`${TAILNET_IP:?...}:53` tcp+udp), le fichier `/tmp/adguard-compose-proposed.yaml` n'existant plus.
9. **Résolution du conflit port 53 & injection dynamique de `TAILNET_IP` (15/12)** — sur PVE Debian, `getent hosts registry-1.docker.io` et `docker pull` timeoutaient (`RC=124`) alors que `resolvectl query` réussissait : l'ancien conteneur `adguard` écoutait encore en wildcard `0.0.0.0:53`, empêchant `systemd-resolved` d'écouter sur `127.0.0.53:53`. Recréation d'`adguard` via `fluid.sh place adguard` sur `e.g. <node-tailnet-ip>:53`, suppression du drop-in `/etc/systemd/resolved.conf.d/10-fluid-fallback.conf` et redémarrage de `systemd-resolved` → `127.0.0.53%lo:53` libéré et `getent` débloqué. Dans `scripts/core/lib.sh`, `fluid_compose_up()` injecte désormais `TAILNET_IP` dynamiquement depuis `infras.json` (fallback `tailscale ip -4`), `adguard/compose.yaml` et `traefik/compose.yaml` exigent `${TAILNET_IP:?...}` (zéro IP de nœud en dur), et `fluid_check()` sonde `TAILNET_IP` si `127.0.0.1` est fermé (`OK: adguard tcp/53`, `OK: traefik tcp/443`).
10. **Migration Vaultwarden & fusion CLI `scripts/fluid.sh` (15/12)** — `fluid.sh place vaultwarden` a réussi après le déblocage DNS, mais la connexion échouait (`Invalid refresh token` / `Username or password is incorrect`) : la restauration précédente avait écrit dans `vaultwarden_vaultwarden_data` au lieu de `fluid-vaultwarden_vaultwarden_data` (monté par `fluid-vaultwarden`). Backup à chaud cohérent réalisé sur l'ancien hôte (`sqlite3 .backup` + `rsa_key.pem` + `attachments` → `tar -czf /tmp/vault-backup.tgz`), transféré via serveur HTTP temporaire vers Ubuntu puis `scp` vers PVE Debian, et restauré dans `fluid-vaultwarden_vaultwarden_data` (`fluid.sh release vaultwarden` → `tar -xzf` → `fluid.sh place vaultwarden`) → `vaultwarden` `Up (healthy)` et `HTTPS -> 200`. Split DNS `kpihx-labs.com` étendu avec `e.g. <node-tailnet-ip>` en second résolveur (en plus de `e.g. <legacy-dns>`), et `scripts/cli/fluid.sh` fusionné dans `scripts/fluid.sh` (`scripts/cli/` supprimé).
11. **Authentification Traefik (`basicauth`) & AdGuard (`AdGuardHome.yaml`) (15/12 → 16/12)** — sur PVE Debian, le middleware `auth` de Traefik et l'UI AdGuard (`dns.kpihx-labs.com`) demandaient des identifiants non encore configurés. Pour Traefik : `ACME_EMAIL=contact@kpihx-labs.com` (alias dédié infra) et hash bcrypt `TRAEFIK_BASICAUTH_USERS` (avec `$` doublés en `$$` pour Docker Compose via `htpasswd -nB ... | sed 's/\$/\$\$/g'`) renseignés dans `compose/traefik/.env` sur PVE Debian ; `.env.example` et `compose.yaml` mis à jour sur Ubuntu puis transférés par `scp` et `fluid.sh place traefik` relancé (`OK: traefik tcp/443`). Pour AdGuard : `AdGuardHome.yaml` appartenait à `root:root` (apparaissait vide sans `sudo`) ; hash bcrypt généré via `docker run --rm httpd:2.4-alpine htpasswd -nbB` et ajouté sous `users:` (`name:` + `password:` sans doubler `$`) avec `sudo`, puis `fluid.sh place adguard` relancé — accès UI validé.
12. **Compte principal `kpihx@kpihx-labs.com` sur Vaultwarden & tunnel Cloudflare renommé `fluid` (16/12)** — `SIGNUPS_ALLOWED` passé temporairement à `true` dans `compose/vaultwarden/compose.yaml`, création du 2ᵉ compte `kpihx@kpihx-labs.com` (en navigation privée, car une session déjà authentifiée redirige `#/register` vers `#/vault`), invitation et confirmation comme Owner dans l'organisation `KpihX-Labs` (avec `user@example.com` conservé en secours), puis `SIGNUPS_ALLOWED` remis à `false`. Côté Cloudflare Zero Trust, le tunnel `fluid-pve-debian` a été renommé en **`fluid`** (modèle 1 tunnel logique partagé × N connecteurs `cloudflared` répliqués).
13. **Stack unifiée `db` (Postgres 17 + MongoDB 7 + Adminer) & fix `removeheader=true` Traefik → AdGuard (16/12)** — suppression de `compose/postgres/initdb.d/01-apps.sql` (les apps gèrent leurs propres DBs), unification de `compose/postgres` en `compose/db` (`postgres:17-alpine` + `mongo:7` + `adminer:4-standalone`, clé `db` dans `stacks.jsonc`), arrêt de l'ancien `fluid-postgres` et déploiement propre (`placed db → node-a (clean)`). Côté AdGuard UI (`dns.kpihx-labs.com`), les erreurs `429` répétées au chargement provenaient du header `Authorization: Basic` de Traefik transmis tel quel à AdGuard (6 requêtes parallèles échouant en 140 ms avant même la saisie) ; ajout de `traefik.http.middlewares.auth.basicauth.removeheader=true` dans `compose/traefik/compose.yaml` + redémarrage Traefik/AdGuard → connexion AdGuard UI validée.
14. **Montée de version Vaultwarden `1.37.2 → 1.37.5` (16/12)** — le changement de Master Password sur `kpihx@kpihx-labs.com` échouait en `422 Unprocessable Entity` (`missing field newMasterPasswordHash`) à cause d'un décalage de schéma entre le Web Vault et le backend `1.37.2`. Passage à `vaultwarden/server:1.37.5` dans `compose/vaultwarden/compose.yaml` + `fluid.sh place vaultwarden` sur PVE Debian → changement de Master Password validé.

---

## 2026-12-20 — Bascule complète, refonte réseau/boot agnostique, API unifiée `/api/v1`, Fluid Board v1 & Nextcloud SFTP

15. **Migration finale des dernières stacks & purge complète de l'ancien LXC 100** —
    - Migration de `cursor-go-proxy` sur le template CI Fluid (`node-a`, `HTTPS -> 200`), vérification de `stock-api` (`stockline`), `kpihx-labs` (priorité routeur portal `priority=100` pour que l'apex `https://kpihx-labs.com` prenne le pas sur `wildcard-certs`, base renommée `kpihx_db` → `kpihx_labs` sous PostgreSQL 17 TLSv1.3, ancienne base zombie supprimée) et `sapient-ai` + workflow `n8n` (`sapientAiPipeline01` actif, connectivité `sapient-api -> n8n:5678/healthz` OK).
    - Sauvegarde à froid `vzdump` du LXC 100 (`vzdump-lxc-100-2026_12_20-16_36_50.tar.zst`, `7.37 Go`) transférée par `rsync` sur `/media/kpihx/KpihX-Datas/Backups/PVE/`, intégrité vérifiée (`zstd -t`), anciennes archives purgées, puis destruction définitive du LXC 100 (`pct destroy 100 --purge`).
    - Nettoyage complet de l'ancien environnement : suppression du runner GitLab legacy `#51055873` et de 6 variables de groupe obsolètes, suppression de l'ancien tunnel Cloudflare `kpihx-labs` (8 CNAMEs et 6 Access Apps obsolètes), archivage de l'ancien skill dans `~/.agents/skills/archived/` (GitLab uniquement, dépôt GitHub supprimé).
    - Vérification visuelle et HTTP de **18/18 URLs `*.kpihx-labs.com`** dans Edge (`browser-proxy`), incluant l'ajout des rewrites AdGuard `kpihx-labs.com → 100.64.0.1` et `stock-ai.kpihx-labs.com → 216.198.79.65`.

16. **Refonte réseau, DNS agnostique et robustesse au redémarrage (`k-pve` + `k-pve-debian`)** —
    - **Problème au reboot de la VM 101 (`pve-debian`)** : après passage de la VM 101 à **10 Go de RAM** (`10240 MB`, `free -h` = `9.7 GiB`) et redémarrage à froid, l'accès Proxmox renvoyait `502` et `cloudflared` bouclait en échec DNS. Deux causes racines identifiées :
      1. `cloud-init` réinjectait l'ancienne IP DNS morte (`10.10.10.10`) et désactivait `systemd-resolved` à chaque démarrage.
      2. Docker démarrait avant que le réseau, le DNS et Tailscale ne soient prêts.
    - **Solution 100 % agnostique (zéro IP DNS externe hardcodée dans les skills)** :
      - Sur **`kpihx-pve`** (`k-pve`) : déploiement du relais `dnsmasq` lié uniquement à `vmbr1` (`10.10.10.1:53`, `assets/network/dnsmasq-vmbr1.conf`), ouverture du port `53` pour `10.10.10.0/24` dans `assets/network/host.fw`, suppression des anciennes règles DNAT `80/443/9443`, ajout du profil `interfaces.dhcp`, généralisation de `network_watchdog.sh` + `lib_guest_bridge_heal.sh` (`PASS=13 FAIL=0`) et suppression des doublons `tap101`.
      - Sur **`node-a`** (`k-pve-debian`) : centralisation en mode `copy` de `20-wired.network` & `interfaces` (`DNS=10.10.10.1`), `wait-network-dns.conf` (drop-in systemd pour retarder Docker jusqu'à la disponibilité réseau/DNS) et `cloud-init.disabled` (`/etc/cloud/cloud-init.disabled` pour neutraliser définitivement la réécriture réseau/DNS au boot).
    - **Validation à froid** : redémarrage complet de `pve-debian` sans aucune commande manuelle → `systemd-resolved` actif, `resolv.conf` = `10.10.10.1`, Tailscale `Health: []`, **22/22 conteneurs Up** (`cloudflared` inclus), `https://proxmox.kpihx-labs.com` = `200`, `fluid status` = `UP`.

17. **Refonte `fluid` (API unifiée `/api/v1` + Telegram) & `fluid-board` (BFF authentifié + design système « π »)** —
    - **Fluid (`src/fluid/`)** :
      - Migration `.env` vers XDG (`~/.config/fluid/.env`) et ajout de `TELEGRAM_FLUID_TOKEN` + `TELEGRAM_CHAT_ID` dans `.env.example`, `validate/assets.py` et `assets/compose/fluid/compose.yaml`.
      - Nouveau module `src/fluid/core/notify.py` (notifications Telegram centralisées : échappement HTML, découpage 4096 chars sur fins de ligne avec `(i/N)`, retry HTTP `429` `retry_after`, zéro fuite de secret) + commande CLI `fluid notify test`.
      - Nouveau registre d'opérations unique `src/fluid/ops/registry.py` (source de vérité commune `CLI ⇄ /api/v1`) avec test bloquant de parité `tests/test_parity.py`.
      - Nouvelle API `src/fluid/api/v1.py` : `/api/v1/ops`, `/openapi.json`, `/infras`, `/stacks`, `/leases`, `/peers`, `/replication`, `/backups`, `/ci/contracts`, `/config/{file}`, `/containers` (`logs`, `start`/`stop`/`restart`), **Jobs asynchrones + SSE live logs** (`/jobs/{id}/stream`), proxy transparent `?infra=<peer>`, et métriques RAM détaillées (`used_mb`, `cache_mb`, `free_mb`, `available_mb`).
      - Daemon Docker `assets/compose/fluid/Dockerfile` enrichi (`docker-cli`, `docker-cli-compose`, `git`) + socket Docker RW pour exécuter toute opération depuis l'API.
    - **Fluid Board (`fluid-board/`, dépôt autonome découplé)** :
      - Remplacement de Nginx par un **BFF Python 3.12 autonome** (`src/fluid_board/` : authentification `/login` avec hash `scrypt`, cookie signé `HttpOnly; Secure; SameSite=Strict`, CSRF obligatoire, rate-limiting, rôles `admin`/`viewer`, Audit Log JSONL persistant, mode standalone `--mock`).
      - Retrait du middleware Traefik `auth@docker` (fin de la collision Basic Auth) ; variables CI/CD GitLab (`FLUID_BOARD_ADMIN_USER`, `FLUID_BOARD_ADMIN_PASSWORD`, `FLUID_BOARD_SESSION_SECRET`) et génération `.env` (`umask 077`) au déploiement.
      - Nouvelle UI **design système « π »** (thèmes Light cyan/blanc & Dark gris Linux, zéro arrondi gadget, `fluid_logo.png` exclusif à `fluid-board`, 10 vues complètes couvrant 100 % du CLI + télémétrie Sentinel + Move Wizard + Jobs SSE + Audit). Déployé via pipeline GitLab CI `#3225462187` (100 % vert) et vérifié dans Edge.

18. **Nextcloud : montage Ubuntu (`rclone`), SFTP sidecar sécurisé & routage Traefik TCP `:2223`** —
    - **Ubuntu** : remote WebDAV `nextcloud:` configuré dans `~/.config/rclone/rclone.conf`, exemple ajouté dans `k-mount/assets/rclone/rclone.example.conf`, service `rclone-nextcloud.service` (paramètres VFS/cache/RC identiques à `rclone-gdrive-x.service`, `--rc-addr 127.0.0.1:5574`) enregistré dans `links.jsonc` + `services.jsonc`, actif sur `~/Nextcloud`.
    - **Nextcloud SFTP (`pve-debian`)** : ajout du sidecar `nextcloud-sftp` (`atmoz/sftp:alpine`, UID/GID `33` `www-data`, bind mount direct sans duplication sur `.../data/kpihx/files`, port interne `22` / hôte `2224`) dans `assets/compose/nextcloud/compose.yaml`.
    - **Routage TCP Traefik agnostique à l'IP** : ouverture de `--entrypoints.sftp.address=:2223` sur `${TAILNET_IP}:2223` dans `assets/compose/traefik/compose.yaml` + routeur dynamique `assets/traefik-dynamic/nextcloud-sftp.yml` (`HostSNI('*')` → `nextcloud-sftp:22` sur le réseau `proxy`, bannière `SSH-2.0-OpenSSH_10.6` vérifiée). Connexion SFTP `Nextcloud` configurée dans Samsung My Files sur `cloud.kpihx-labs.com:2223` via ADB.

19. **Durcissement `zombie_guard` (cause racine arrêt `postgres`)** —
    - Lors d'un redémarrage du conteneur `fluid`, `fluid-watch` a stoppé `postgres` (`watch zombie stop`) alors qu'aucun autre pair ne détenait le bail (`holder = None`).
    - Correction dans `src/fluid/ops/zombie_guard.py` et `src/fluid/ops/placement.py` : lorsque `auto_adopt=true` et `holder is None` / `status == "absent"`, `zombie_guard` ne stoppe plus la stack locale et la laisse être adoptée automatiquement ; en cas de conflit réel avec un autre pair (`holder != self`), il coupe la stack et envoie une alerte Telegram via `fluid.core.notify`. 10/10 tests verts dans `tests/test_zombie_guard.py`, redéployé sur `pve-debian` sans aucune coupure de service.

20. **Alignement OpenCode `v2.6.4` & accès mobile sur `pve-debian`** —
    - Mise à jour d'`opencode` `v2.4.5 → v2.6.4`, alignement 100 % des sous-modules `k-opencode` avec Ubuntu, recompilation de `opencode-web-stream` (`dist/plugin.js` `140 080` octets → bouton `Live` visible dans Edge), synchronisation des 9 intégrations `opencode auth` (`export | import`, fin de l'erreur `No cookie auth credentials found`), exposition Tailscale Serve (`https://node-a.tailnet.ts.net:1443 -> 127.0.0.1:30011`), et pairing vérifié de l'app Android OpenCode (`Kpihx Pve Debian`).

---

## 2026-12-27 — AI Gateway v2.2 (`ai.kpihx-labs.com`) + `k-ais` microservice: static & dynamic map

21. **Stack `ai-gateway` en service (Fluid single-writer, v2.2)** — `assets/compose/ai-gateway/` (`fluid-ai-gateway`, conteneur `:8080` sur réseau `proxy`, SQLite WAL `/data/ai_gateway.db` sur volume nommé `ai_gateway_data`, `read_only`, UID `10001`, `cap_drop: [ALL]`). Dashboard admin + proxy inverse streaming zéro-buffer (`/{backend}/{path}`), tokens scopés `sk-ai-…` (SHA-256 + préfixe 12 chars, **zéro token par défaut**), quotas IP/token/utilisateur (défauts live : `ip_rpm=30`, `token_rpm=60`, `max_body_bytes=10 MiB`, concurrence 8, timeout streaming 600 s), audit logs + SSE `/api/admin/stream`, bascule ordonnée des `upstreams` sur erreur de connexion/timeout/502-504, en-têtes `X-Accel-Buffering: no`, `X-Gateway-Upstream`, `X-Gateway-Failover`. Santé vérifiée : `/health` → `{"status":"ok"}`, `/ready` → `{"status":"ready","backends_configured":4,"backends_enabled":4,"admin_configured":true}`. `stacks.jsonc` : `replication` snapshot 300 s / keep 3 + backup chiffré `sqlite-volume` (`fluid-ai-gateway_ai_gateway_data` / `ai_gateway.db`, `rclone_subdir: AI-Gateway`).

22. **Carte statique — chemin complet & identité** — Split DNS Tailscale `kpihx-labs.com` → AdGuard/Traefik Ubuntu `100.64.0.2` → `mesh-fallback` (`assets/traefik-dynamic/mesh-fallback.yml`, priorité 5, `X-Fluid-Mesh-Hop: 1`) → Traefik PVE Debian `100.64.0.1` → routeur `Host(ai.kpihx-labs.com)` → `ai-gateway:8080` (middlewares headers HSTS + ratelimit 60/30). Chemin public : Cloudflare Tunnel `kpihx-labs` (`db6721cb-…`) ingress `ai.kpihx-labs.com` → `https://traefik:443` + Cloudflare Access app **AI** (`a780fa9e-…`, politique `Admins`, session `24h`, Google SSO/OTP). Deux couches d'auth distinctes : Access protège le nom public ; le token Bearer gateway protège chaque `/{backend}/...` y compris sur tailnet.

23. **Carte statique — `tailscale serve status` live (vérifié 2026-12-27)** — toutes les expositions sont HTTPS **tailnet-only** (`/` → proxy) :
    - `node-b` (`node-b.tailnet.ts.net`, `100.64.0.2`) : `:8000 → 127.0.0.1:8000` Colibri (`bonsai-4b`, socket on-demand → `:18000`) · `:11435 → 127.0.0.1:11435` Ollaya (`largha:latest`, `/v1/systemone`, socket → `:11439`) · `:11437 → 127.0.0.1:11437` OpenVINO GenAI · `:11440 → 127.0.0.1:11440` k-ais profil complet (`hex`, `edge-tts`, `tesseract`, `docling`, `nobg`, `uncanny`, `confyui`) · `:1443 → 127.0.0.1:30011` K-Opencode UI · `:2443 → 100.64.0.2:9119` Hermes UI · `:8181 → 127.0.0.1:8181` QMD HTTP MCP (`qmd mcp --http`, `/mcp`, `/health`).
    - `node-a` (`node-a.tailnet.ts.net`, `100.64.0.1`) : `:11440 → 127.0.0.1:11440` k-ais profil léger (`edge-tts` seul, autres `auto: null`) · `:1443 → 127.0.0.1:30011` K-Opencode UI. Pas de `:11435` Ollaya ni de QMD sur PVE Debian.
    - Backends gateway actifs : `openvino` (`:11437`), `colibri` (`:8000`), `ollaya` (`:11435`), `k-ais` (`:11440` Ubuntu → `:11440` PVE Debian en failover #2) ; `hex` et `qmd` déclarés mais désactivés. Discovery : `/v1/models` sauf `k-ais` = `/capabilities` (`test_path: /v1/chat/completions`).

24. **Carte statique — dépôts** — `kpihx-labs/fluid` (gateway + stacks) · `kpihx-labs/k-ais` (`$HOME/Labs/KpihX-Labs/AI/k-ais`, `uv tool install .`, `k-ais.service`) · `KpihX/colibri` (fork `v2.4.0`, upstream `JustVugg/colibri`) · `kpihx-labs/openvino` (`k-openvino`) · `kpihx-labs/confyui` (`confyui`, moteur image de k-ais). Doubles remotes GitHub + GitLab.

25. **Carte dynamique — déployer sur une nouvelle infra / ajouter un backend / tokens / OpenCode** — moteurs liés à `127.0.0.1` exposés par `sudo tailscale serve --bg --yes --https=<port> http://127.0.0.1:<port>` ; `.env` du stack (`chmod 600`, gitignored) renseigné via `python -m app.hash_password` + `openssl rand -hex 32` et `*_UPSTREAM_URL` / `*_UPSTREAMS`, puis `fluid place --soft ai-gateway`. Nouveau backend = bloc `<NAME>` dans `config.yaml` + variables `<NAME>_*` + `fluid place ai-gateway` + activation Dashboard + scope du token (agnostique, aucun hostname codé en dur). Tokens créés dans Dashboard → Users & Tokens (label, `scopes`, `allowed_models`, overrides RPM/burst, expiry) ; plaintext `sk-ai-…` révélé **une seule fois** → `K_AI_API_KEY` dans `$HOME/.agents/.env` ; block/unblock réversible, revoke définitif ; appel via `with-env curls -p k-ai` (provider `k-ai` dans `k-clis/assets/providers.json`, mutations POST/PUT/PATCH sous HITL tmux). OpenCode : providers `openvino-kai` (`https://ai.kpihx-labs.com/openvino/v1`) et `colibri-kai` (`…/colibri/v1`) + `opencode --standalone auth login` (serveur privé, évite le cache du service de fond).

26. **Pièges & vérités opérationnelles consignés** — (a) Colibri `:8000` et Ollaya `:11435` rejettent le `Host` FQDN Tailscale en appel direct (`403 forbidden` / `invalid_request_error`) : passer par le gateway (qui retire `Host`) ou par `127.0.0.1` en local ; (b) QMD `:8181` parle JSON-RPC MCP (`POST /mcp`, `/health`) et non `/v1/models` : backend gateway `qmd` maintenu désactivé, usage via `qmd`/`qmdr` ou client MCP ; (c) `/v1/systemone` d'Ollaya renvoie du texte YAML (`model:`, `answers:`, `usage:`), pas du JSON ; (d) k-ais expose `/capabilities`, `/tts`, `/stt`, `/ocr`, `/nobg`, `/detect`, `/image/generate`, `/image/edit` (pas de `/v1/models`) ; (e) deux niveaux d'auth (Cloudflare Access + token gateway) et zéro secret dans les docs. Handbook complet (schéma d'architecture, exemples et formats de réponse exacts) : `$HOME/.agents/skills/k-ai/references/ai-gateway.md` ; miroir static/dynamic dans `README.md` et `k-fluid/SKILL.md`.

27. **AI Gateway v2.4 — `health_path` par backend & 6ᵉ backend `web`** — `config.yaml` / `app/main.py` / `app/runtime.py` : `health_path` configurable par backend (défaut `/health`) ; `ollaya` sonde désormais `/v1/models` (404 sur `/health`, 200 sur `/v1/models`). Ajout du backend `web` (`WEB_ENABLED`, `WEB_UPSTREAM_URL`, `WEB_UPSTREAMS`, `health_path: /health`, `scope: web`, `rate_limit_rpm: 60` / `rate_limit_burst: 30`, `discovery_path: /health`, `openai_compatible: false`), câblage explicite dans `compose.yaml` et `.env.example`, rate-limit optionnel par backend (`TokenBucket`, 429 + `Retry-After`) et scope dédié appliqués au proxy, `/services` et `/v1/*`. Dashboard : carte de santé affichant `health_path` et `scope`, Quick Test affichant la cible `POST /<backend><test_path>`, le health path, le scope et la limite. 31 tests verts (`test-guard.sh`), `node --check` OK ; `.env` mis à jour sur `node-b` et `node-a` (`WEB_ENABLED=true`, 2 upstreams Tailscale `:11441`, `AI_GATEWAY_LOCKOUT_ENABLED=true`, mode `600`).

28. **AI Gateway Studio v3 — vérification UX réelle & correctifs (`www/studio.js`, `tests/test_studio.py`)** — L'audit dans Edge (`browser-proxy`) a révélé que le rail et les panneaux Human/Dev Inspector ne se montaient pas : `renderList()` déclarée comme `function` dans un module ES strict perdait `this` → `Cannot read properties of undefined (reading 'state')`. Correction en closure arrow + reset de `onCatalogRefresh` au changement de capability. Autres correctifs : `buildSystemOne` qui appelait `.join()` sur la chaîne d'options par défaut (`TypeError` à l'ouverture de System-1 Decisions), bouton Inspector rendant le markup `<span class="label">` littéral (remplacé par `el('span', …)`), classe `st-drawer-toggle insp` visible sur desktop comme sur mobile (et `st-drawer-toggle rail` alignée sur la media query ≤ 920 px, topbar au-dessus du backdrop), changement de capability ne repliant plus le Dev Inspector, `el()` appliquant désormais la propriété `.value` après les enfants (Raw Editor pré-rempli avec la bonne méthode/body au lieu de `GET`/vide), et synchronisation temps réel **Human → Dev Inspector** déléguée sur `input`/`change` pour tous les champs des 9 capabilities (Preview, 4 snippets et Raw Editor). Documentation Studio v3 ajoutée dans `README.md`. 40 tests verts (`test-guard.sh`), `node --check` OK, reconstruit `fluid-ai-gateway:local --no-cache` et redéployé `fluid place --soft ai-gateway`, re-vérifié 100 % propre dans Edge.

29. **AI Gateway Studio v4 — 100 % live-discovered dynamic UI, zéro hardcoding (`app/studio.py`, `app/main.py`, `app/runtime.py`, `www/studio.js`, `www/studio.css`, `www/studio.html`, `www/index.html`, `tests/test_studio.py`)** — Nouveau `GET /studio/schema` (cache TTL 30 s, `?refresh=true` force le refresh) accessible par session Admin **ou** Bearer valide sur `/studio`, avec filtrage des backends par scopes et des modèles par `allowed_models`, et sanitisation des clés sensibles. Introspection live en parallèle (`asyncio.gather` + timeout/fallback par backend) des 6 backends activés : `openvino` (`/v1/models` + `/v1/model/info` → `context_length`, `max_output_tokens`, modalities, device), `colibri` (`/v1/models`), `ollaya` (`/v1/models` → descriptions + modèle live par défaut), `k-ais` (`/capabilities` → schéma complet stt/tts/ocr/image/detect/pdf/video/nobg), `web` (`/capabilities` → 26 catégories, moteurs actifs, langues, time ranges, modes audio, actions map exactes), `qmd` (MCP `initialize` + `tools/list` → outils et `inputSchema` live). Frontend : bouton **Refresh Catalog** dans la topbar (`?refresh=true`) mettant à jour tous les dropdowns, UX **Simple par défaut + accordéon « Advanced Parameters »** sur chaque capability, zéro liste de modèles/voix/langues/catégories/détecteurs codée en dur, Dev Inspector synchronisé en temps réel (Preview, 4 snippets, Raw Editor bidirectionnel). Code 100 % agnostique (aucune chaîne personnelle, aucun chemin local, aucune donnée PII). 46 tests verts (`test-guard.sh`), `node --check www/*.js` OK, reconstruit `fluid-ai-gateway:local --no-cache` et redéployé `fluid place --soft ai-gateway`, vérifié en live dans Edge (0 erreur console).

---

## 2026-12-28 — Correctifs source A/B : replication Syncthing véridique, auto-guérison des timers, snapshot SQLite générique et rétention 2 copies

30. **A — Santé Syncthing véridique, timers auto-guéris, volume SQLite générique et propreté `*.partial`** — `fluid continuous apply` est idempotent : il crée les marqueurs `.stfolder` dans chaque `data_path` et génère/persiste une `apikey` GUI Syncthing non vide ; `continuous/<stack>.json` et `fluid continuous status` sont désormais calculés depuis `/rest/db/status?folder=fluid-<stack>` (`state`, `error`, `global_bytes`, `local_bytes`, `need_bytes`, `healthy`, `status=OK|DEGRADED|ERROR|UNKNOWN`, vrai `completion_pct`, sortie 1 si unhealthy — fin du faux 100 %). Retrait de `Persistent=true` sur les timers monotones `OnUnitInactiveSec` (`setup.py`), ajout de `Restart=on-failure` / `RestartSec=5s` sur `assets/systemd/fluid-*.service`, et auto-guérison générique bornée dans `fluid watch` (`reset-failed` + `restart` des `fluid-*.timer` écoulés, en début de cycle avant le sweep zombie). Résolution générique du volume Docker porteur de la DB SQLite depuis le chemin live (`sqlite_live_path`/`sqlite_db`) via `docker inspect`, tolérant des volumes supplémentaires au lieu d'échouer sur un écart de cardinalité. Nettoyage des répertoires snapshot `*.partial` en `try/finally` sur échec et purge des `*.partial` périmés par `fluid watch` (`2 * snapshot.interval_sec`), sans fichier temporaire abandonné.

31. **B — Rétention générique à 2 copies par backup, sans vider la corbeille utilisateur** — `backup.keep = 2` et `snapshot.keep = 2` partout ; plafond générique de **2 copies par backup** sur l'union local (répertoire de backup + corbeilles colocalisées `.Trash-*` / `.rclone-trash` / `backup_dir` configuré) et distant (rclone live + trashed), avec suppression permanente directe (`Path.unlink`, `rclone deletefile ... --drive-use-trash=false`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`). La corbeille générale de l'utilisateur (`~/.local/share/Trash`) n'est **jamais** vidée. Toutes les fréquences restent inchangées : `watch` 15 s, `snapshot` 300 s, `continuous` 30 s / timer 3600 s, `backup` 86400 s.

---

## 2026-12-28 — Fix 1 & Fix 2 : garde-fou `FLUID_NO_NOTIFY` et plafond global `snapshot.keep`

32. **Fix 1 — `FLUID_NO_NOTIFY` pour tests / CI** — le notificateur bloque tout envoi Telegram réel lorsque `FLUID_NO_NOTIFY` est actif (`1`, `true`, `yes`), avant tout accès aux identifiants, au throttling, à l'UI ou au réseau, empêchant les tests unitaires et la CI d'émettre des messages réels.

33. **Fix 2 — plafond global `snapshot.keep` appliqué aux stacks déclarées et externes** — `global_snapshot_keep()` impose `snapshot.keep >= 1` présent dans `fluid.jsonc` (fail-closed, aucun défaut inventé) ; `replication_of()`, `snapshot_push()` et `handle_snapshot_upload()` plafonnent tout `keep` déclaré (y compris `external-stacks.jsonc`) par cette valeur globale pour la rotation locale, l'en-tête `X-Fluid-Keep`, le manifeste, Restic et le texte de notification. `validate.assets` n'accepte plus de `snapshot.keep` implicite. Aucun intervalle modifié ; tests de régression dédiés.

---

## 2026-12-28 — Root fixes génériques : marqueur Syncthing sur successeur & dérivation `StartLimitBurst`

34. **Marqueur Syncthing : 3ᵉ repli générique par conteneur helper (`src/fluid/replication/continuous.py`, `.env.example`)** — sur un successeur `receiveonly`, le `data_path` peut être possédé par le conteneur applicatif du holder (absent localement) : après l'écriture directe et le repli `docker exec <conteneur déclaré>`, `ensure_folder_marker()` lance désormais un conteneur minimal `docker run --rm --label fluid.helper=true --user <uid>:<gid> -v <path>:/data <image> sh -c 'mkdir -p "/data/<marker>"'` avec l'uid/gid issu de `os.stat(path)`, l'image par défaut `alpine:latest` surchargeable via `FLUID_MARKER_HELPER_IMAGE`, et validation du nom de marqueur (pas de `/`, `\`, `..`, ni caractère shell). Vérification du marqueur sur l'hôte ; échec fermé `RuntimeError` si les trois voies échouent, idempotence (marqueur existant → zéro appel Docker), aucune donnée utilisateur modifiée. `cmd_apply` et `syncthing.ensure()` propagent l'échec.

35. **Anti `start-limit-hit` : `StartLimitBurst` dérivé de la fréquence du timer & auto-guérison `watch` (`src/fluid/ops/setup.py`, `src/fluid/ops/placement.py`, `assets/fluid.jsonc`)** — systemd compte chaque activation de timer dans `StartLimitBurst`, même `rc=0` : un `fluid-watch.timer` à 15 s atteignait la limite de 3 en 300 s. `with_restart_policy()` remplace désormais les valeurs statiques du template et calcule `StartLimitBurst = max(setup.restart_burst, ceil(setup.restart_interval_sec / trigger_interval_sec) + setup.restart_burst_margin)` à partir des intervalles configurés (`sync.watch_sec`, `continuous.resync_interval_sec`, `snapshot.interval_sec`, `backup.interval_sec`) : ~23 pour `watch` à 15 s, 3–4 pour les timers lents ; `Restart=on-failure` / `RestartSec=5s` inchangés. `cmd_watch()` appelle en plus `reset_start_limit_hit_services()` (découverte générique bornée des `fluid-*.service` en `Result=start-limit-hit`, `systemctl --user reset-failed`, non bloquant) avant le réarmement des timers `elapsed`. Tests de régression dans `tests/test_continuous_health.py` et `tests/test_timer_selfheal.py`.

36. **Syncthing `receiveonly` bloqué malgré `.stfolder` : alignement générique du daemon & santé véridique (`src/fluid/replication/continuous.py`, `src/fluid/ops/syncthing.py`, `assets/compose/fluid/syncthing/compose.yaml`, `tests/`)** — diagnostic live : marqueur créé par le conteneur helper en `uid:gid` du `data_path` (owner du répertoire, mode 775), mais le daemon `fluid-syncthing` tournait avec l'UID/GID de l'hôte : `mkdir ... permission denied`, `chmod ... operation not permitted`, `pullErrors=47997`, `state=idle`, `error=""`, `receiveOnlyChangedFiles=28768`. `fluid continuous status` affichait `DEGRADED` sans raison ; `fluid continuous apply` renvoyait `ok: true` malgré zéro octet transféré. Correctif générique (aucun UID/owner/stack/chemin codé en dur) : `desired_syncthing_identity()` dérive l'UID requis de `os.stat(data_path)` (échec fermé si propriétaires divergents) ; `ensure-syncthing.py` aligne `PUID` sur ce propriétaire, `PGID` sur le groupe hôte avec `UMASK=0002` pour conserver l'accès hôte au home partagé, répare uniquement le home Syncthing (état Fluid) et le mode du root `data_path` (jamais récursivement sur les données utilisateur) via un conteneur helper minimal, et realigne un daemon déjà lancé avec un UID différent ; `fluid continuous apply` échoue fermé sur divergence d'identité ; `folder_health()` remonte `pullErrors`, `watchError` et `invalid` en `ERROR` avec message exploitable, même quand `state=idle` et `error=""`. Tests de régression dans `tests/test_continuous_health.py` et `tests/test_syncthing_identity.py`.

37. **Syncthing `0700 config/` respectué : écritures `config.xml` par conteneur helper générique (`src/fluid/replication/continuous.py`, `src/fluid/ops/syncthing.py`, `tests/`)** — diagnostic live : après réalinement `681dea2`, Syncthing re-sécurise son répertoire `config/` en `0700 <daemon_uid>:<host_gid>` à chaque démarrage ; imposer `2770` créait une guerre de permissions sans débloquer l'hôte, et `cmd_apply` / `ensure_apikey` échouaient en `EACCES` sur `config.xml`. Correctif : `ensure_syncthing_home_access` exclut désormais `config/` de toute vérification/modification de mode (`-path /data/config -prune -o`), sans toucher aux données utilisateur ; toutes les écritures hôte de `config.xml` passent par le conteneur helper racine générique (`--label fluid.helper=true`, staging hors de `config/`, copie in-place préservant propriétaire/mode/`apikey`, UID daemon dérivé de `os.stat(config_dir).st_uid`, GID hôte `os.getgid()`, échec fermé si le helper échoue, nettoyage du fichier temporaire en `finally`), et la lecture bascule sur le même helper en cas de `EACCES`. Tests de régression : réalinement avec `daemon_uid != host_uid` et `config/` `0700`, `cmd_apply` / `ensure_apikey` via helper avec `apikey` préservé, échec fermé helper indisponible, et correction du test `Path.stat` trop large sur PVE Debian.

38. **Root fixes génériques : `.stignore` auto pour chemins inaccessibles au daemon, `.partial` snapshot unique par invocation, timeout helper piloté par config (`src/fluid/replication/continuous.py`, `src/fluid/replication/snapshot.py`, `src/fluid/ops/window.py`, `assets/fluid.jsonc`, `src/fluid/validate/assets.py`, `tests/`)** — (a) diagnostic live : `need_bytes=0` mais `pullErrors` persistants (`chmod ... operation not permitted` / `error while traversing ... permission denied`) sur des fichiers applicatifs root dans `data_path` que le daemon Syncthing (UID dérivé du propriétaire de `data_path`) ne peut ni lire ni `chmod` ; `cmd_apply` dérive désormais l'identité via `desired_syncthing_identity()`, effectue un scan POSIX borné et lecture seule (uid/gid/mode, sans suivre les symlinks, sans noms codés en dur, `.stfolder`/`.stignore` exclus) et régénère de façon idempotente un bloc délimité `# >>> fluid-generated: unwritable paths` … `# <<< fluid-generated` dans `.stignore`, fusionné avec les patterns utilisateur verbatim et les patterns déclaratifs `replication.ignore` / `continuous.ignore` ; écriture directe puis repli par conteneur helper racine générique en cas d'`EACCES` (échec fermé), suivie d'un `POST /rest/db/scan?folder=<folder_id>` (clé API jamais loguée) ; seuls les chemins prouvés inaccessibles sont ignorés, `folder_health` continue de remonter les vraies erreurs. (b) deux invocations concurrentes (`fluid snapshot <stack>` + `fluid-snapshot@<stack>.service`) calculaient le même `ts` et partageaient `<ts>.partial` → collision `[Errno 17]` et `rmtree` croisé ; `new_snapshot_id()` ajoute un suffixe aléatoire court au timestamp UTC (`YYYYMMDDTHHMMSSZ-<hex>`), conservant le tri lexical de rotation et la validité d'`X-Fluid-Snapshot-Id`, et chaque invocation ne nettoie que son propre `.partial`. (c) le timeout fixe de 15 s des helpers Docker sous charge (load average 17) est remplacé par `continuous.helper_timeout_sec = 45` dans `assets/fluid.jsonc`, validé fail-closed par `fluid.validate.assets` et appliqué à toutes les lectures/écritures helper (`config.xml`, `.stignore`). Tests de régression : `tests/test_continuous_ignore.py` (détection uid/gid mockée, fusion idempotente, helper `EACCES` + rescan, échec fermé, timeout config), `tests/test_snapshot_partial.py` (ids uniques, concurrence sans partage ni suppression croisée).

39. **Auto-guérison `watch` des services `failed` bloquant leur timer & zéro notification Telegram depuis les tests (`src/fluid/ops/placement.py`, `tests/test_timer_selfheal.py`, `tests/test_snapshot_partial.py`, `tests/test_snapshot_sqlite_volume.py`, `tests/test_snapshot_http.py`, `docs/multi-node-failover.md`)** — diagnostic live : `fluid-continuous.service` restait `ActiveState=failed (Result=exit-code, NRestarts=4)` après une erreur de permission sur `config.xml` et `reset_start_limit_hit_services()` ne traitait que `Result=start-limit-hit`, donc `fluid-continuous.timer` ne réactivait plus l'unité. `service_show_fields()` interroge désormais aussi `NRestarts` et `TriggeredBy` ; `is_failed_service_reset_eligible()` / `reset_failed_services()` (ancien nom conservé en alias) réinitialisent de façon générique et bornée tout `fluid-*.service` `failed` en `start-limit-hit` ou en échec répété/timer-propriétaire (`Result in {exit-code, signal, timeout}` avec `NRestarts>0` ou `TriggeredBy`), avant le réarmement des timers `elapsed` par `cmd_watch()`, sans toucher aux unités non-Fluid ni bloquer `watch`. Par ailleurs la garde `FLUID_NO_NOTIFY` est appliquée de façon ciblée aux appels `snapshot_push()` des tests sans patch de `notify` (`test_snapshot_partial.py`, `test_snapshot_sqlite_volume.py`, `TestSnapshotGuards` de `test_snapshot_http.py`), `TestNotifyStyle` et `Makefile` inchangés : zéro message Telegram réel émis par `make check`, tout en conservant le formatage `[FLUID · ERR]` vérifiable. Tests de régression : prédicat d'éligibilité, `exit-code` + `NRestarts>0` / unités non-Fluid préservées, et blocage de `urlopen` sur chemin d'échec `snapshot_push` avec `FLUID_NO_NOTIFY=1`.

40. **Timeout cohérent et piloté par config pour l'archive SQLite live (`assets/fluid.jsonc`, `src/fluid/validate/assets.py`, `src/fluid/replication/sqlite_archive.py`, `src/fluid/replication/snapshot.py`, `src/fluid/backup/backup.py`, `tests/`)** — diagnostic live : sous charge concurrente de snapshots, le helper générique `.backup()` SQLite dépassait le `timeout=95` codé en dur de `subprocess.run` avant que l'échéance interne de 80 s du script `COPY_AND_TAR` ne puisse s'exprimer. `snapshot.sqlite_timeout_sec = 300` est désormais la source de vérité, validée fail-closed (`int > 0`) par `assert_sqlite_timeout_sec()`, transmise sans défaut inventé par `snapshot_push()` et `backup_sqlite_volume()` à `write_sqlite_archive()` : même valeur pour `subprocess.run(timeout=...)` et, en argument `sys.argv[2]`, pour l'échéance interne du snippet (`max(1, sqlite_timeout_sec - 15)` pour laisser la marge de compression/drain). Échec fermé et nettoyage de l'archive partielle conservés sur timeout réel. Tests de régression : validation de la config (acceptation 300, rejet 0/négatif/absent/type), cohérence timeout helper ↔ deadline `COPY_AND_TAR`, câblage depuis `fluid.jsonc`, et nettoyage sur `TimeoutExpired`.

41. **Rétention union-wide générique : plafond de 2 copies sur toutes les destinations de backup (`src/fluid/backup/backup.py`, `tests/test_backup_retention.py`)** — `enforce_global_keep()` applique le plafond de 2 copies à l'union répertoire de backup local + corbeilles de montage colocalisées + distant rclone (live et trashed), pour chaque préfixe activé dérivé génériquement de `backup_stacks()` / `backup_spec.rclone_subdir` (aucun nom d'infra, de stack, de conteneur, d'utilisateur ou de chemin codé en dur). Appelée au début de `run_backup` (avant la boucle de saut par stack) puis après chaque archive réussie : tri timestamp-first (estampille du nom de fichier, repli sur mtime/ModTime, départage par nom), suppression permanente directe des copies trop petites (`< MIN_BACKUP_BYTES`) et des plus anciennes (`Path.unlink` + sidecar `.trashinfo`, `rclone deletefile ... --drive-use-trash=false`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`), `protected_name` jamais supprimé ; échec d'énumération distant → avertissement et application quand même de la rétention locale. La corbeille générale de l'utilisateur n'est jamais vidée. Fréquences et `keep = 2` inchangés (`watch` 15 s, `snapshot` 300 s, `continuous` 30 s / timer 3600 s, `backup` 86400 s). Tests de régression dans `tests/test_backup_retention.py`.

42. **Snapshots tar live : vérification d'archive avant échec, journalisation précise et helper unique (`src/fluid/replication/snapshot.py`, `.env.example`, `tests/test_snapshot_volume_tar.py`, `Makefile`, `docs/multi-node-failover.md`)** — diagnostic live : sur un volume DB actif monté root, le helper `tar` sortait parfois `rc=1` (`file changed as we read it`) alors que l'archive `.tar.zst` comprimée était complète et valide (`zstd -t` / `tar --zstd -tf` OK, upload `[FLUID · OK]`), mais `_tar_volume()` jugeait l'échec sur `rc_tar == 0 and rc_comp == 0`, capturait `stderr` pour la jeter et journalisait `snapshot volume skipped/failed` (avertissement ambigu, indistinguishable d'un vrai échec). Correctif générique (aucun nom d'infra/stack/conteneur/volume/image codé en dur) : `_stream_tar()` capture et assainit (`fluidlog.redact`) les `stderr` du tar, du compresseur et du helper, vérifie l'archive produite (décompression complète + structure tar via `_decompress_cmd()` / `tar -tf -` inverse de `_compress_cmd()`), n'accepte `rc_tar=1` qu'avec un avertissement bénin documenté (`file changed as we read it`, seule ligne) **et** vérification réussie, journalise alors `snapshot volume tar warning ... — archive verified OK` (niveau `WARNING`, `snapshot_push` continue), et sur échec réel journalise `snapshot volume tar failed ... rc_tar rc_comp err` (niveau `ERROR` avec volume, rc du helper/compresseur et `stderr`), supprime l'archive incomplète/corrompue et fait échouer `snapshot_push` (plus de `skipped/failed` ni de `.partial` résiduel). Même sémantique pour `_tar_dir()` (branche chemin hôte). Nom du conteneur helper suffixé d'un UUID court (`fluid-tar-snapshot-<stem>-<pid>-<hex8>`), `--rm` et `--label fluid.helper=true` conservés, image surchargeable via `FLUID_TAR_HELPER_IMAGE` (défaut `alpine:latest`, cohérent avec `FLUID_MARKER_HELPER_IMAGE`). Tests de régression dans `tests/test_snapshot_volume_tar.py` (avertissement bénin sur archive valide, échec réel + suppression, avertissement bénin sur archive corrompue → échec, noms de helper uniques, branche hôte `_tar_dir`, `snapshot_push` bout en bout).

43. **Rétention par destination (plus de budget union-global) + unification des 2 archives les plus récentes (`assets/fluid.jsonc`, `src/fluid/validate/assets.py`, `src/fluid/backup/backup.py`, `tests/test_backup_destinations.py`, `tests/test_backup_retention.py`, `Makefile`, `docs/`)** — correction du défaut introduit par `enforce_global_keep` : plafonner l'union local + distant à 2 permettait à une copie locale de consommer le budget d'une destination distante (1 seule archive par service sur une destination). `backup.destinations` déclare désormais toutes les destinations dans la configuration uniquement (code 100 % agnostique ; défaut `backup.dir` + `backup.rclone.remote` en l'absence du tableau), validé fail-closed par `assert_backup_destinations()`. Pour **chaque destination indépendamment**, `_cap_destination_items()` supprime définitivement toute copie correspondante dans sa corbeille colocalisée (`.Trash-*` / `.rclone-trash` / `backup_dir`) ou distante trashed (`Path.unlink` + `.trashinfo`, `rclone deletefile ... --drive-use-trash=false [--drive-trashed-only]`), puis `enforce_keep()` conserve les `keep=2` copies live les plus récentes du préfixe. `converge_backup_destinations()` sélectionne les 2 archives valides (`>= MIN_BACKUP_BYTES`) les plus récentes de l'union des sources et publie les copies manquantes vers chaque destination déclarée (local : staging `.part` puis `os.replace` atomique ; distant : `rclone copyto`), sans jamais écraser une archive plus récente, puis applique le plafond par destination. Exécutée en pré-pass et après intégrité d'archive (`protected_name`), y compris sur hôte non-holder. Corbeille générale utilisateur et fichiers non-Fluid intacts ; fréquences et `keep=2` inchangés. Tests de régression : 3 destinations × 7 services avec copies périmées, corbeilles et destinations asymétriques → exactement 2 copies par service sur chaque destination, 0 copie de backup dans leurs corbeilles.

---

## 2026-12-28 — Root fix générique : suppressions distantes idempotentes sous pairs concurrents

44. **Convergence de rétention concurrente : `rclone` rc=4 « déjà absent » traité comme succès (`src/fluid/backup/backup.py`, `tests/test_backup_retention.py`, `tests/test_backup_destinations.py`)** — diagnostic live : deux pairs exécutant `fluid backup all` sur les mêmes destinations distantes déclarent énumérer le même objet périmé ; le premier le supprime définitivement, le second reçoit `rclone deletefile ... --drive-use-trash=false` rc=4 (`object not found` / `doesn't exist`) et levait `RuntimeError` → fausse notification `[FLUID · ERR]` `op=backup`. `_rclone_already_absent()` reconnaît désormais uniquement rc=4 dont `stderr` contient `object not found` / `doesn't exist` / `not found` (insensible à la casse) : l'état final voulu (absence permanente) est déjà atteint, aligné sur `Path.unlink(missing_ok=True)` local ; journal `backup remote delete already-absent target=...`. Même sémantique dans `_delete_retention_item()` (live et `--drive-trashed-only`) et `_purge_remote_trash()` (nettoyage scopé pré-upload). Échec fermé conservé pour toute autre erreur (auth `invalid_grant`, quota, permission, réseau, rc≠4, rc=4 avec texte sans rapport), avec le message exact incluant `stderr`. Tests de régression : rc=4 absence (live + trashed) sans exception, rc=4 non lié / rc=1 auth → `RuntimeError` avec stderr, purge trashed idempotente, et deux `run_backup("all")` concurrents sur un remote partagé (premier supprime, second voit rc=4) → `rc=0` pour les deux, zéro notification `[FLUID · ERR]`.
