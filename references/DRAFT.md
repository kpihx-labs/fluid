Prescrit vs réel
Élément	Playbook deploy-on-infra.md	Réel PVE	Réel legacy
Stacks déclarées	16 (fluid, edge, services, runner, watchtower)	6 conteneurs : adguard, cloudflared, traefik, fluid, fluid-ui, fluid-syncthing	~25 conteneurs, dont tous les services applicatifs
adguard placement	replicated (version locale)	single-writer (skill PVE à b64cec9, un commit derrière)	actif, config legacy
.env de stacks	1 par stack avec .env.example	2 seulement : traefik, cloudflared	—
Timers fluid-*	actifs et tournants	active mais LAST = 12/12, NEXT = - (arrêtés depuis 2 jours)	—
Backups	fluid.sh backup all après données en place	3 archives du 12/12 (adguard, postgres, traefik)	—
Runner	un par infra, tag = identité infra	pve-debian enregistré, Docker executor, OK	runner legacy encore présent
acme.json	sous traefik/letsencrypt/, chmod 600	présent, root:root 600	—
Route dns.kpihx-labs.com	URL de go-live	labels Traefik posés, aucune route déclarée, aucun tunnel UI	—
Plan ordonné — étapes post-DNS
Finaliser la migration DNS (déjà en cours) : démontage Docker, puis bascule Split DNS private-domain et kpihx-labs.com vers le résolveur PVE. Rien d'autre ne commence avant ça.
Mettre à jour le skill sur le PVE : git -C ~/.agents/skills/fluid pull pour passer de b64cec9 à 2049228 — adguard passe en replicated, alignement avec la version locale et le heal edge.
Créer les 9 .env manquants sur le PVE depuis leur .env.example : vaultwarden, postgres, nextcloud, n8n, portal, assets, stock-api, sapient, sentinel. Renseigner les secrets (PG, n8n, Sapient, JWT) ; ne jamais committer.
Restaurer les données avant exposition : vaultwarden_data, dump PG (pg_dumpall → psql, jamais copie du data dir), volumes n8n, portal, static assets. Password vault GPG via FLUID_VAULT_PASSPHRASE.
Placer les stacks dans l'ordre du playbook (après fluid, déjà up) : vaultwarden, postgres, nextcloud, n8n, kpihx-labs (portal), kpihx-labs-assets, stock-api (DB stock_ai sur le PG partagé, pas de stock-postgres), sapient, sentinel, portainer, watchtower. --soft pour les single-writer tant que le legacy tourne ; bascule de lease ensuite.
Réactiver/verifier les timers : fluid.sh setup puis systemctl --user list-timers 'fluid-*' — LAST doit se mettre à jour et NEXT être renseigné. fluid.sh backup all une fois les données restaurées.
Runner CI : le runner pve-debian est déjà enregistré ; vérifier gitlab-runner verify en ligne et CI_RUNNER_TAG=node-a dans les pipelines. Retirer le runner legacy legacy-shared-runner seulement après validation.
Exposer l'UI AdGuard : aucune route n'existe — soit port-forward SSH local ssh -L 3001:127.0.0.1:3000 kpihx@pve-debian depuis l'Ubuntu, soit déclarer un fichier statique Traefik dns.kpihx-labs.com → adguard:80 avec auth. Pas d'ouverture publique directe du port 3000.
Go-live : smoke des URL du §10 (kpihx-labs.com, vault, cloud, n8n, stock-api, sapient-ai, sentinel, fluid), fluid.sh status peers, backup final.
Nettoyage legacy : arrêt des conteneurs migrez sur le Docker Host, dont postgres, stock-postgres, polytask, adminer, tick-mcp/wa-bot (en restart loop) — seulement après vérification de chaque service sur le PVE.
