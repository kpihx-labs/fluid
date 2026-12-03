# Fluid Lifecycle Pro

> **RÈGLE KπX** : Ce document **définit la cible finale** pour Fluid.
> **Style** : Pragmatique, concis, 100% transparent. Chaque élément **doit** pointer vers un fichier ou script **existant** dans `$HOME/Labs/KpihX-Labs/Fluid/fluid/`.
> **Priorité** : Ce fichier **prime sur tout** (anciens `README.md`, `CONTRACT.md`, `LIFECYCLE.md`).
> **Portage** : La cible finale vivra dans `/opt/fluid/`. `fluid/` actuel reste **dev non partagé**.
> **Méthode** : Découverte progressive — on ne décrit que ce qui est **déjà implémenté** ou **en cours de validation**.

---

## 🏗️ ARCHITECTURE CIBLE (Basée sur l’existant)

### Structure finale (FHS Compliant)

```
/opt/fluid/                          # ENGINE (immuable, partagé)
├── fabric/
│   ├── defaults.env                 # Constantes globales (chemins, timeouts)
│   ├── hosts.json                   # Inventaire des 7 hôtes
│   ├── profiles/                    # Profils par OS (ubuntu.json, debian.json, ...)
│   └── policies/                    # Politiques (access.json, network.json, authority.json, continuity.json)
│
├── scripts/
│   ├── lib/                         # Fonctions partagées
│   │   ├── common.sh                 # Logging, erreurs, execution
│   │   ├── inventory.sh              # Gestion des hôtes/profils/politiques
│   │   ├── resolve.sh                # Résolution des variables
│   │   └── tailscale.sh              # Helpers Tailscale (IP, status)
│   │
│   ├── lifecycle/                   # Commandes principales
│   │   ├── audit.sh                  # Vérification des prérequis
│   │   ├── bootstrap.sh              # Initialisation du 1er nœud
│   │   ├── join.sh                   # Ajout d’un nœud au cluster
│   │   ├── project.sh                # validate | render | deploy
│   │   ├── promote.sh                # Promotion en manager
│   │   ├── demote.sh                 # Rétrogradation en worker
│   │   ├── retire.sh                 # Retrait propre (drain)
│   │   ├── purge.sh                  # Nettoyage complet
│   │   └── status.sh                 # État du cluster (JSON ou texte)
│   │
│   ├── platform/                    # Adaptateurs OS
│   │   ├── linux/                   # Pour Debian/Ubuntu/WSL
│   │   │   └── linux.sh             # FHS, systemd, cgroups v2
│   │   ├── mac/                     # Pour macOS
│   │   │   └── mac.sh               # launchd, BSD paths
│   │   └── android/                 # Pour Termux
│   │       └── android.sh           # $PREFIX, termux-services
│   │
│   └── runtime/                     # Orchestration active
│       ├── swarm.sh                 # Docker Swarm (init, join, leave, labels)
│       └── continuity.sh             # Self-healing (state-guard, authority-marker, backup-trigger)
│
└── templates/
    ├── ci/                         # GitLab CI
    │   └── gitlab-ci.example.yml
    └── project/                     # Modèles de fluid.yml
        └── README.md

/etc/fluid/                          # TRUTH (mutable, synchronisée via Git)
├── fabric/                          # Miroir de /opt/fluid/fabric/
│   ├── hosts.json
│   ├── profiles/
│   └── policies/
│
└── continuity/                       # Scripts de survie par hôte (générés par continuity.sh)
    └── <host>.sh

/var/fluid/                          # STATE (mutable, LOCAL, jamais synchronisé)
├── state/
│   ├── cluster-state.json           # {cluster_name, manager_host, authority_set, ...}
│   ├── locks/                      # Verrous distribués (ex: deploy-lock)
│   └── authority-marker.env         # Marqueur d’autorité active
│
├── logs/
│   └── engine.log                   # Logs de l’engine
│
└── render/                          # Artefacts générés
    ├── access/
    │   ├── access-matrix.json        # Matrice d’accès (générée depuis policies/access.json)
    │   ├── ACCESS.md                 # Documentation humanoide
    │   └── tailscale-managed-acl.hujson # ACL Tailscale à appliquer
    │
    ├── continuity/                   # Scripts de continuité rendus
    │   └── <host>/
    │       ├── state-guard.service
    │       ├── authority-marker.service
    │       └── backup-trigger.timer
    │
    ├── projects/                     # Stacks Docker Swarm
    │   └── <stack>/
    │       ├── metadata.json          # Métadonnées du projet
    │       └── swarm.override.yml     # Override Swarm généré
    │
    └── backups/                      # Sauvegardes de la vérité portable
        └── <timestamp>.tar.gz.enc    # Chiffrées (AES-256)
```

---

## 🎭 IDENTITÉ : RÔLES & PROFILS (Implémentés)

### 1. Rôles (Dans `fabric/hosts.json`)

| Hôte               | Rôle    | Profil  | Élévé | Tailscale Name   | Autorité | Survivant | Continuité |
|--------------------|---------|---------|-------|------------------|----------|-----------|------------|
| fluid-node-ubuntu  | manager | ubuntu  | true  | kpihx-ubuntu     | true     | true      | true       |
| fluid-node-pve     | manager | debian  | true  | fluid-node-pve   | true     | true      | true       |
| fluid-node-homelab | worker  | linux   | false | kpihx-labs       | false    | false     | true       |
| fluid-node-mac     | observer| mac     | false | kpihx-mac        | false    | false     | false      |
| fluid-node-windows | observer| wsl     | false | kpihx-windows    | false    | false     | false      |
| fluid-node-s25     | observer| android | false | kpihx-s25        | false    | false     | false      |
| fluid-node-tablet  | observer| android | false | kpihx-tablet     | false    | false     | false      |

**Champs d’un hôte** (ex: `fluid-node-ubuntu` dans `fabric/hosts.json`):
```json
{
  "name": "fluid-node-ubuntu",
  "profile": "ubuntu",
  "elevated": true,
  "hostnames": ["kpihx-ubuntu", "ubuntu"],
  "network": {
    "tailscale_name": "kpihx-ubuntu",
    "tailscale_ip": "100.82.95.70"
  }
}
```

### 2. Profils (Dans `fabric/profiles/<profil>.json`)

**Exemple** : `fabric/profiles/ubuntu.json`
```json
{
  "extends": "linux",
  "platform": "ubuntu",
  "role": "manager",
  "survivor_capable": true,
  "authority_eligible": true,
  "portable_truth_replica": true,
  "continuity_enabled": true,
  "authority_weight": 95
}
```

**Règles** :
- Un hôte **peut être dans l’autorité** SI :
  - `role == manager` **ET**
  - `authority_eligible == true` **ET**
  - `survivor_capable == true`.
- **Poids d’autorité** (`authority_weight`) : Priorité pour l’élection (ex: `100` > `50`).

**À corriger** :
- `fluid-node-pve` utilise `profile: "debian"` mais `fabric/profiles/debian.json` **n’existe pas** → **Créer ce fichier** (copie de `ubuntu.json` avec `platform: "debian"`).
- `authority_weight: 95` pour `ubuntu.json` → **Standardiser à 100** (comme `debian`).

---

## ⚖️ AUTORITÉ : GOUVERNANCE (Implémentée dans `scripts/runtime/swarm.sh`)

### 1. Quorum
- **Taille minimale** : `minimum_authority_size` (défini dans `fabric/policies/authority.json`).
  **Valeur actuelle** : `1` (d’après `"minimum_authority_size": 1` dans `authority.json`).
- **Taille cible** : `authority_set` (liste directe dans `state/cluster-state.json`).

### 2. Élection (Algorithme implémenté)

**Déclenchée quand** :
1. Bootstrap du 1er nœud (`bootstrap.sh`).
2. Perte du manager actuel (`docker node ls` → `Down`).
3. Conflit détecté (`authority_set` → 2+ nœuds revendiquent le rôle).

**Algorithme** (dans `scripts/runtime/swarm.sh` → `swarm_find_live_authority_hosts` + `swarm_refresh_authority_from_cluster`):
1. **Filtre les managers Swarm actifs** :
   ```bash
   docker node ls --format '{{.Hostname}}\t{{.ManagerStatus}}'
   ```
2. **Vérifie `authority_eligible`** pour chaque hôte.
3. **Trie par `authority_weight`** (descendant).
4. **Si égalité** → Le nœud avec le **`cluster-state.json` le plus récent** gagne.
5. **Résultat** : `authority_set` = `[gagnant]` dans `state/cluster-state.json`.

---

## 🚀 CYCLE DE VIE : COMMANDES (Implémentées dans `scripts/lifecycle/`)

### 0. Prérequis (Obligatoires)

**Chaque hôte DOIT avoir** :
```bash
# Tailscale
command -v tailscale >/dev/null && tailscale status --json | jq -r '.BackendState'  # → "Running"

# Docker
command -v docker >/dev/null && docker info >/dev/null 2>&1  # → exit 0

# Utilisateur dans le groupe docker
groups | grep -q docker

# Dépôt Fluid
[ -d "$HOME/Labs/KpihX-Labs/Fluid/fluid" ]  # Pour l’instant en dev
```

---

### 1. Audit (`scripts/lifecycle/audit.sh`)

**Objectif** : Valider l’environnement **avant toute opération**.

**Commande** :
```bash
./scripts/lifecycle/audit.sh
```

**Ce qu’il vérifie** :
1. `fabric/hosts.json` existe et contient ≥1 hôte.
2. Chaque hôte a :
   - `platform` (ex: `ubuntu`)
   - `profile` (ex: le fichier `fabric/profiles/<profile>.json` existe)
   - `network.tailscale_name`
   - `role`
3. Commandes requises : `jq`, `python3`, `rsync`, `docker`, `tailscale`.
4. Package requis : `python3-yaml` (via `fluid_package_present` dans `common.sh`).

**Sortie** :
```
[INFO] Auditing host inventory.
[INFO] Auditing authority policy.
[INFO] Auditing mutable state.
[INFO] Auditing directories.
[INFO] Auditing cluster prerequisites.
[INFO] Audit passed.
```

---

### 2. Bootstrap (`scripts/lifecycle/bootstrap.sh`)

**Objectif** : Initialiser le **1er nœud** (cluster Swarm + autorité).

**Commande** :
```bash
./scripts/lifecycle/bootstrap.sh <nom_hôte>
```

**Exemple** :
```bash
./scripts/lifecycle/bootstrap.sh fluid-node-ubuntu
```

**Prérequis** :
- `<nom_hôte>` **existe** dans `fabric/hosts.json`.
- `<nom_hôte>` a : `role: manager` **ET** `authority_eligible: true`.
- Prérequis **Phase 0** (ci-dessus) **OK**.

**Ce qu’il fait** (`bootstrap.sh` + `swarm.sh bootstrap`):
1. Vérifie l’hôte (`fluid_host_exists`).
2. Charge le profil (`fluid_host_profile_name`).
3. Initialise Docker Swarm :
   ```bash
   docker swarm init --advertise-addr $(tailscale ip -4)
   ```
4. Définit l’autorité dans `state/cluster-state.json` :
   - `manager_host` = `<nom_hôte>`
   - `authority_set` = `[<nom_hôte>]`
5. Génère les **artefacts de continuité** :
   ```bash
   ./scripts/runtime/continuity.sh render <nom_hôte>
   ./scripts/runtime/continuity.sh apply <nom_hôte>  # Si continuity_enabled=true
   ```
   → Crée :
   - `/var/fluid/render/continuity/<nom_hôte>/state-guard.sh`
   - `/var/fluid/render/continuity/<nom_hôte>/authority-marker.sh`
   - `/var/fluid/render/continuity/<nom_hôte>/backup-trigger.sh`
   - `/var/fluid/render/continuity/<nom_hôte>/fluid-recovery-shell.sh`
   - `/var/fluid/render/continuity/<nom_hôte>/fluid-<nom_hôte>-state-guard.service` (systemd)

**Sortie** :
```
[INFO] Bootstrapping Fluid on 'fluid-node-ubuntu'.
[INFO] Bootstrap completed for 'fluid-node-ubuntu'.
```

---

### 3. Join (`scripts/lifecycle/join.sh`)

**Objectif** : Ajouter un **nouveau nœud** au cluster.

**Commande** :
```bash
./scripts/lifecycle/join.sh <nom_hôte>
```

**Exemple** :
```bash
./scripts/lifecycle/join.sh fluid-node-pve-debian
```

**Prérequis** :
- Un **manager existe déjà** (sinon → `bootstrap` d’abord).
- `<nom_hôte>` **existe** dans `fabric/hosts.json`.

**Ce qu’il fait** (`join.sh` + `swarm.sh join`):
1. Vérifie l’hôte (`fluid_host_exists`).
2. Exécute le **shim de plateforme** :
   ```bash
   ./scripts/platform/linux/linux.sh  # Si profile = linux/debian/ubuntu
   ```
3. Rejoint Docker Swarm :
   - Récupère le **token worker** depuis `state/cluster-state.json` :
     ```bash
     worker_token=$(jq -r '.worker_join_token' /var/fluid/state/cluster-state.json)
     docker swarm join --token $worker_token <manager_ip>:2377
     ```
4. Synchronise les **labels Swarm** :
   ```bash
   ./scripts/lifecycle/sync-labels.sh <nom_hôte>
   ```
   → Applique : `fluid.role=<manager|worker|observer>`.
5. Génère les artefacts de continuité (si `continuity_enabled: true`).

**Sortie** :
```
[INFO] Joining Fluid with host 'fluid-node-pve-debian'.
[INFO] Join completed for 'fluid-node-pve-debian'.
```

---

### 4. Project (`scripts/lifecycle/project.sh`)

**Objectif** : Déployer un **service** (ex: `ts_proxy`, `whats_proxy`).

**Commandes** :
```bash
# 1. Valider la configuration
./scripts/lifecycle/project.sh validate /chemin/vers/repo

# 2. Générer les artefacts Swarm (sans déployer)
./scripts/lifecycle/project.sh render /chemin/vers/repo

# 3. Déployer sur le cluster
./scripts/lifecycle/project.sh deploy /chemin/vers/repo
```

**Exemple** :
```bash
./scripts/lifecycle/project.sh validate $HOME/Work/KpihX-Labs/Docker-Host/ts_proxy
./scripts/lifecycle/project.sh deploy $HOME/Work/KpihX-Labs/Docker-Host/ts_proxy
```

#### Sous-commande : `validate`
**Ce qu’il fait** :
1. Vérifie que `/chemin/vers/repo/fluid.yml` **existe**.
2. Parse `fluid.yml` pour extraire :
   - `stack` (nom du stack)
   - `compose` (liste des fichiers docker-compose)
   - `services` (dictionnaire des services)
3. Vérifie que chaque fichier dans `compose` **existe** dans le repo.
4. Vérifie que `services` **n’est pas vide**.

**Sortie** :
```
[INFO] Project config valid for stack 'fluid-ts-proxy'.
[INFO] Compose files: docker-compose.yml
[INFO] Services declared: ts-proxy
```

#### Sous-commande : `render`
**Ce qu’il fait** :
1. Exécute `validate` (même checks).
2. Génère :
   - `/var/fluid/render/projects/<stack>/metadata.json` (métadonnées complètes).
   - `/var/fluid/render/projects/<stack>/swarm.override.yml` (override Swarm).

**Contenu de `swarm.override.yml`** (exemple pour `ts_proxy`) :
```yaml
version: "3.9"
services:
  ts-proxy:
    deploy:
      placement:
        constraints:
          - node.labels.fluid.host == fluid-node-ubuntu
      replicas: 1
      restart_policy:
        condition: on-failure
```

**Sortie** :
```
[INFO] Rendered project metadata: /var/fluid/render/projects/fluid-ts-proxy/metadata.json
[INFO] Rendered Swarm override: /var/fluid/render/projects/fluid-ts-proxy/swarm.override.yml
```

#### Sous-commande : `deploy`
**Ce qu’il fait** :
1. Exécute `render` (génère les artefacts).
2. Vérifie qu’un **manager existe** (`fluid_manager_host`).
3. Déploie avec `docker stack deploy` :
   ```bash
   docker stack deploy \
     -c /chemin/vers/repo/docker-compose.yml \
     -c /var/fluid/render/projects/<stack>/swarm.override.yml \
     <stack>
   ```

**Sortie** :
```
[INFO] Deployed stack 'fluid-ts-proxy'.
```

---

### 5. Promote (`scripts/lifecycle/promote.sh`)

**Objectif** : Promouvoir un nœud en **manager Swarm**.

**Commande** :
```bash
./scripts/lifecycle/promote.sh <nom_hôte>
```

**Prérequis** :
- `<nom_hôte>` **existe** dans `fabric/hosts.json`.
- `<nom_hôte>` a `role: manager` (dans son profil).

**Ce qu’il fait** (`promote.sh` + `swarm.sh promote`):
1. Vérifie que l’hôte est un **manager** (`fluid_host_swarm_role`).
2. Exécute :
   ```bash
   docker node promote <node_id>
   ```
   (où `<node_id>` = résultat de `swarm_find_node_id`).
3. Met à jour l’**autorité** (`swarm_refresh_authority_from_cluster`).

**Sortie** :
```
[INFO] Promoted 'fluid-node-pve-debian' to Fluid manager.
```

---

### 6. Demote (`scripts/lifecycle/demote.sh`)

**Objectif** : Rétrograder un nœud en **worker**.

**Commande** :
```bash
./scripts/lifecycle/demote.sh <nom_hôte>
```

**Ce qu’il fait** (`demote.sh` + `swarm.sh demote`):
1. Exécute :
   ```bash
   docker node demote <node_id> --force
   ```
2. Met à jour l’**autorité** (`swarm_refresh_authority_from_cluster`).

**Sortie** :
```
[INFO] Demoted 'fluid-node-pve-debian' to Fluid worker.
```

---

### 7. Retire (`scripts/lifecycle/retire.sh`)

**Objectif** : Retirer un nœud **proprement** (drain).

**Commande** :
```bash
./scripts/lifecycle/retire.sh <nom_hôte>
```

**Ce qu’il fait** (`retire.sh` + `swarm.sh retire`):
1. Trouve l’`node_id` du nœud.
2. Draine le nœud :
   ```bash
   docker node drain <node_id> --ignore-daemon
   ```
3. Supprime le nœud du Swarm :
   ```bash
   docker node rm <node_id>  # Sans --force (attend que les conteneurs soient migrés)
   ```
4. Met à jour `state/cluster-state.json` :
   - Ajoute `<nom_hôte>` à `retired_hosts`.
   - Supprime `<nom_hôte>` de `authority_set` si présent.

**Sortie** :
```
[INFO] Retired 'fluid-node-homelab' from Fluid.
```

**À faire après** :
- Si le nœud ne reviendra **jamais** → `purge.sh` pour nettoyer complètement.

---

### 8. Purge (`scripts/lifecycle/purge.sh`)

**Objectif** : **Supprimer complètement** un nœud de Fluid (y compris de `fabric/hosts.json`).

**Commande** :
```bash
./scripts/lifecycle/purge.sh <nom_hôte>
```

**Ce qu’il fait** :
1. Supprime le nœud de `fabric/hosts.json` (via `jwt` ou édition manuelle).
2. Nettoie :
   - `/var/fluid/render/continuity/<nom_hôte>/`
   - `/var/fluid/state/locks/<nom_hôte>*`
3. Désinstalle les services systemd (si `continuity_enabled: true`).
4. Si le nœud était un **manager** :
   - Quitte le Swarm :
     ```bash
     docker swarm leave --force
     ```

**Sortie** :
```
[INFO] Local Fluid uninstall completed for 'fluid-node-homelab'.
```

---

### 9. Status (`scripts/lifecycle/status.sh`)

**Objectif** : Afficher l’**état complet** du cluster.

**Commandes** :
```bash
# Format texte (par défaut)
./scripts/lifecycle/status.sh

# Format JSON (pour les agents)
./scripts/lifecycle/status.sh --json
```

**Sortie (texte)** :
```
[INFO] Fluid root: /home/kpihx/Labs/KpihX-Labs/Fluid/fluid
[INFO] Hosts: /home/kpihx/Labs/KpihX-Labs/Fluid/fluid/fabric/hosts.json
[INFO] State: /home/kpihx/Labs/KpihX-Labs/Fluid/fluid/state/cluster-state.json
[INFO] Render dir: /home/kpihx/Labs/KpihX-Labs/Fluid/fluid/render/
[INFO] Tailscale status: Running
[INFO] Local platform detection: ubuntu
[INFO] Local host entry: fluid-node-ubuntu
[INFO] Local tailscale IP: 100.82.95.70
[INFO] Underlay: tailscale via tailscale0
[INFO] Advertise mode: tailscale-ip
[INFO] Manager host: fluid-node-ubuntu

[INFO] Authority hosts:
[INFO]   - fluid-node-ubuntu

[INFO] Portable truth replicas:
[INFO]   - fluid-node-ubuntu

[INFO] Host summary:
[INFO] - fluid-node-ubuntu: platform=ubuntu role=manager survivor=true authority=true continuity=true
[INFO] - fluid-node-pve-debian: platform=debian role=manager survivor=true authority=true continuity=true
[INFO] - fluid-node-homelab: platform=linux role=worker survivor=false authority=false continuity=true

[INFO] Local swarm status:
[RUN] RUN: docker node ls --format table
   ID                            HOSTNAME              STATE   STATUS  AVAILABILITY  MANAGER STATUS
   abc123... *                    fluid-node-ubuntu    Ready  Active   Active         Leader
   def456...                      fluid-node-pve-debian Ready  Active   Active
   ghi789...                      fluid-node-homelab   Ready  Active   Active
```

**Sortie (JSON)** :
```json
{
  "fluid_root": "/home/kpihx/Labs/KpihX-Labs/Fluid/fluid",
  "hosts_path": "/home/kpihx/Labs/KpihX-Labs/Fluid/fluid/fabric/hosts.json",
  "state_path": "/home/kpihx/Labs/KpihX-Labs/Fluid/fluid/state/cluster-state.json",
  "render_dir": "/home/kpihx/Labs/KpihX-Labs/Fluid/fluid/render/",
  "tailscale_status": "Running",
  "local_platform": "ubuntu",
  "local_host": "fluid-node-ubuntu",
  "local_tailscale_ip": "100.82.95.70",
  "underlay": {"type": "tailscale", "interface": "tailscale0"},
  "advertise_mode": "tailscale-ip",
  "manager_host": "fluid-node-ubuntu",
  "authority_hosts": ["fluid-node-ubuntu"],
  "hosts": [
    {"name": "fluid-node-ubuntu", "platform": "ubuntu", "role": "manager", "survivor_capable": true, "authority_eligible": true, "continuity_enabled": true},
    {"name": "fluid-node-pve-debian", "platform": "debian", "role": "manager", "survivor_capable": true, "authority_eligible": true, "continuity_enabled": true},
    {"name": "fluid-node-homelab", "platform": "linux", "role": "worker", "survivor_capable": false, "authority_eligible": false, "continuity_enabled": true}
  ],
  "local_swarm_status": {"state": "ready", "control_plane": "manager"}
}
```

---
---

## 📦 PROJETS : `fluid.yml` (Format Requis)

**Fichier** : `<repo>/fluid.yml`
**Exemple minimal pour `ts_proxy`** :
```yaml
# Nom du stack Docker Swarm (obligatoire, unique)
stack: fluid-ts-proxy

# Liste des fichiers docker-compose (obligatoire)
compose:
  - docker-compose.yml

# Services à déployer (obligatoire)
services:
  ts-proxy:
    # Nombre de réplicas (optionnel, défaut: 1)
    replicas: 1
    
    # Contraintes de placement (OBLIGATOIRE)
    constraints:
      - node.labels.fluid.host == fluid-node-ubuntu
    
    # Déploiement (optionnel)
    deploy:
      labels:
        - fluid.service=proxy
      resources:
        limits:
          memory: 512M
```

**Exemple pour `whats_proxy`** :
```yaml
stack: fluid-whats-proxy
compose:
  - docker-compose.yml
services:
  whats-proxy:
    constraints:
      - node.labels.fluid.host == fluid-node-pve-debian
    deploy:
      labels:
        - fluid.service=communications
    volumes:
      - ~/.whats_proxy:/home/whatsuser/.whats_proxy:ro
```

**Règles** :
1. `stack` : **Unique** dans le cluster.
2. `compose` : Fichiers **relatifs au repo**. Doivent **exister**. Valides : `docker-compose.yml`, `docker-compose.override.yml`, etc.
3. `services` : **Au moins un service**. Chaque service **doit** avoir :
   - `constraints` (sinon → **erreur**).
   - Exemple valide : `node.labels.fluid.host == <nom_hôte>`.

**Erreurs courantes** :
- ❌ `constraints` manquant → `fluid_die "fluid.yml: service <x> must define constraints"`.
- ❌ Fichier dans `compose` introuvable → `fluid_die "Compose file missing: <fichier>"`.
- ❌ `stack` déjà utilisé → `docker stack ls` échoue.

---
---

## 🔐 ACCÈS TAILSCALE (`scripts/lifecycle/access.sh`)

### 1. Configuration (`fabric/policies/access.json`)

**Exemple actuel** :
```json
{
  "version": 2,
  "principals": {
    "owner": ["group:admin"],
    "elevated": ["group:admin"],
    "members": ["group:fluid-members"],
    "guests": ["group:fluid-guests"]
  },
  "defaults": {
    "use": ["owner", "members"],
    "observe": ["owner", "elevated"],
    "modify": ["owner", "elevated"],
    "deploy": ["owner", "elevated"]
  },
  "layers": {
    "network": "tailscale-policy-file",
    "http": "service-auth",
    "deploy": "docker-swarm"
  },
  "tailscale": {
    "managed_rules": [
      {
        "comment": "Owner access to all Fluid hosts",
        "action": "accept",
        "src": ["group:admin"],
        "dst": ["fluid:all:*"]
      },
      {
        "comment": "Swarm control plane traffic",
        "action": "accept",
        "proto": "tcp",
        "src": ["fluid:authority"],
        "dst": ["fluid:authority:2377", "fluid:authority:7946"]
      },
      {
        "comment": "Swarm overlay traffic",
        "action": "accept",
        "proto": "udp",
        "src": ["fluid:authority"],
        "dst": ["fluid:authority:7946", "fluid:authority:4789"]
      }
    ]
  }
}
```

### 2. Commandes

```bash
# 1. Générer les artefacts d’accès
./scripts/lifecycle/access.sh render
# → Crée :
#    /var/fluid/render/access/access-matrix.json
#    /var/fluid/render/access/ACCESS.md
#    /var/fluid/render/access/tailscale-managed-acl.hujson

# 2. Appliquer les ACLs sur Tailscale
FLUID_TAILSCALE_TAILNET=kpihx-labs \
FLUID_TAILSCALE_API_KEY=tskey-... \
./scripts/lifecycle/access.sh apply tailscale
```

**Ce que fait `apply tailscale`** :
1. Récupère la politique actuelle :
   ```bash
   tailscale acl read
   ```
2. Fusionne avec `tailscale-managed-acl.hujson`.
3. Valide la nouvelle politique :
   ```bash
   tailscale acl validate /tmp/merged.hujson
   ```
4. Applique :
   ```bash
   tailscale acl write /tmp/merged.hujson
   ```

---
---

## 🛡️ RÈGLES DE SÉCURITÉ (Implémentées)

### 1. Secrets
- **Jamais en clair** dans :
  - `/opt/fluid/` (Engine).
  - `/etc/fluid/` (sauf `fluid.env`).
- **`fluid.env`** (`/etc/fluid/fluid.env`) :
  - **chmod 600** (obligatoire).
  - Contient :
    ```bash
    # Git (pour sync de /etc/fluid/)
    FLUID_GIT_PROVIDER=gitlab
    FLUID_GIT_REPO=git@gitlab.com:KpihX/fluid-kpihx.git
    FLUID_GIT_PAT=glpat-...
    
    # GPG (pour signer les commits)
    FLUID_GPG_KEY_ID=ABCD1234
    
    # Tailscale (pour l’adaptateur ACL)
    FLUID_TAILSCALE_TAILNET=kpihx-labs
    FLUID_TAILSCALE_API_KEY=tskey-...
    ```

### 2. Permissions

| Chemin                  | Permission | Propriétaire | Notes                          |
|-------------------------|-------------|--------------|--------------------------------|
| `/opt/fluid/`           | 755         | root:root    | Immuable (lecture seule)       |
| `/etc/fluid/`           | 700         | $USER:$USER  | Synchronisée via Git           |
| `/etc/fluid/fluid.env`  | 600         | $USER:$USER  | Secrets                        |
| `/var/fluid/`           | 700         | $USER:$USER  | État local (jamais synchronisé)|

### 3. Signing (GPG)
- **Obligatoire** pour tous les commits dans `/etc/fluid/`.
- **Vérification** : 
  ```bash
  git -C /etc/fluid verify-commit HEAD || fluid_die "Commit not signed!"
  ```
- **Clé** : Définie dans `fluid.env` (`FLUID_GPG_KEY_ID`).

---
---

## 🔄 SYNCHRONISATION DE LA TRUTH (`/etc/fluid/`)

### Mécanisme
- **Truth** (`/etc/fluid/`) : Synchronisée via **Git** avec un dépôt **privé**.
  - **Dépôt** : Ex: `git@gitlab.com:KpihX/fluid-kpihx.git`.
  - **Branche** : `main`.
  - **Signing** : **Obligatoire** (GPG).

### Workflow

**Sur l’Autorité (push)** :
```bash
cd /etc/fluid

# 1. Modifier les fichiers (fabric/*, etc.)
# 2. Valider les changes
git diff --cached

# 3. Commit + sign
GIT_ASKPASS="$(echo $FLUID_GIT_PAT > /tmp/git-pass && chmod 600 /tmp/git-pass && printf %s /tmp/git-pass)" \
  git commit -S -m "<message>" --author="KπX <kapoivha@gmail.com>"

# 4. Push
GIT_ASKPASS="$(echo $FLUID_GIT_PAT > /tmp/git-pass && chmod 600 /tmp/git-pass && printf %s /tmp/git-pass)" \
  git push origin main

# 5. Supprimer le fichier temporaire
rm -f /tmp/git-pass
```

**Sur les Workers (pull automatique)** :
```bash
cd /etc/fluid
git pull --ff-only origin main
git verify-commit HEAD  # Vérifie la signature
```

**Fréquence** :
- **Autorité** : Push **immédiat** après chaque changement.
- **Workers** : Pull **toutes les 5 minutes** (via `cron` ou systemd timer).

---
---

## 🧹 NETTOYAGE (`scripts/runtime/cleanup.sh`)

**Commande** :
```bash
./scripts/runtime/cleanup.sh
```

**Ce qu’il nettoie** :
1. **Images Docker dangling** :
   ```bash
   docker image prune -f
   ```
2. **Artefacts obsolètes dans `render/`** :
   - Garde **les 10 dernières versions** de chaque stack dans `render/projects/`.
   - Supprime les anciens `swarm.override.yml` et `metadata.json`.
3. **Locks courts** :
   - Supprime les fichiers dans `/var/fluid/state/locks/` **âgés de >30 minutes**.

**Règles** :
- **Never** : Supprimer un volume Docker **marqué** (`fluid.managed=true`).
- **Always** : Sauvegarder avant nettoyage (`/var/fluid/backups/`).

---
---

## 🔍 CONTINUITÉ (`scripts/runtime/continuity.sh`)

**Objectif** : **Self-healing** du cluster (déjà implémenté dans `continuity.sh`).

### Composants (Définis dans `fabric/policies/continuity.json`)
```json
{
  "version": 2,
  "defaults": {
    "enabled": true,
    "backup_on_calendar": "hourly"
  },
  "components": {
    "state_guard": true,       # Vérifie que /var/fluid/state/ existe
    "authority_marker": true,  # Écrit le marqueur d’autorité
    "backup_trigger": true,    # Déclenche les sauvegardes
    "recovery_shell": true     # Shell de récupération
  }
}
```

### Commandes

```bash
# Activer la continuité pour un hôte
./scripts/runtime/continuity.sh render <nom_hôte>
./scripts/runtime/continuity.sh apply <nom_hôte>

# Désactiver
./scripts/runtime/continuity.sh uninstall <nom_hôte>
```

**Ce que `render` généré** (ex: pour `fluid-node-ubuntu`) :
- `/var/fluid/render/continuity/fluid-node-ubuntu/state-guard.sh` :
  ```bash
  #!/bin/bash
  mkdir -p /etc/fluid/continuity /var/fluid/state
  touch /var/fluid/state/.guard-ok
  ```
- `/var/fluid/render/continuity/fluid-node-ubuntu/authority-marker.sh` :
  ```bash
  #!/bin/bash
  mkdir -p /var/fluid/state
  cat > /var/fluid/state/authority-marker.env <<EOF
  ACTIVE_AUTHORITY_SET=fluid-node-ubuntu
  UPDATED_AT=$(date -Is)
  EOF
  ```
- `/var/fluid/render/continuity/fluid-node-ubuntu/backup-trigger.sh` :
  ```bash
  #!/bin/bash
  cd /home/kpihx/Labs/KpihX-Labs/Fluid/fluid
  ./fluid.sh backup
  ```
- `/var/fluid/render/continuity/fluid-node-ubuntu/fluid-state-guard.service` (systemd) :
  ```ini
  [Unit]
  Description=Fluid state guard
  After=network-online.target
  
  [Service]
  Type=oneshot
  ExecStart=/var/fluid/render/continuity/fluid-node-ubuntu/state-guard.sh
  RemainAfterExit=yes
  
  [Install]
  WantedBy=multi-user.target
  ```

---
---

## 🔧 RÈGLES ABSOLUES (KπX)

1. **Zéro Hardcode** :
   - ❌ `/home/kpihx`, `~`, `100.82.95.70` (sauf dans des exemples documentés).
   - ✅ `$HOME`, `$USER`, `fluid_host_tailscale_ip <host>`, `$(tailscale ip -4)`.

2. **Zéro Magie** :
   - Chaque action **doit** être **explicite** et **traçable**.
   - ✅ `fluid_info 