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
