# Fluid Real-Life Lifecycle

This document does not explain Fluid by abstract definition.
It reconstructs what actually happens, file by file and phase by phase, starting from:

- one Ubuntu machine
- then one Proxmox-backed execution node is added
- then real services start living on the cluster

The goal is total operational transparency:

- what command is run
- what file is read
- what file is created or modified
- what host state changes
- what cluster state changes
- where every artifact lives
- what breaks in the current repository state

---

## 1. First Reality Check

Before describing the ideal path, here is the current observed state from this repository:

```text
Fluid root
└── /home/kpihx/Labs/KpihX-Labs/Fluid/fluid

Observed from scripts + commands
├── Fluid is Swarm-first, not VM-first
├── Tailscale is the mandatory underlay by default
├── Ubuntu is the first practical manager
├── A "pve" profile exists
├── But the current PVE-like host entry is named "fluid-node-pve"
│   and still uses profile "ubuntu", not profile "pve"
├── mutable state lives in state/fluid-state.json
├── that state file is currently owned by root:root and mode 600
│   so normal reads fail with "Permission denied"
├── ts_proxy already has docker-compose.yml
└── ts_proxy does NOT yet have fluid.yml, so Fluid cannot deploy it as-is
```

Current important files:

```text
fluid/
├── CONTRACT.md
├── README.md
├── CHANGELOG.md
├── TODO.md
├── fluid.sh
├── install.sh
├── uninstall.sh
├── config/
│   ├── fluid.env
│   ├── hosts.json
│   ├── profiles/
│   └── policies/
├── state/
│   └── fluid-state.json
├── scripts/
│   ├── lib/
│   ├── lifecycle/
│   ├── runtime/
│   ├── platform/
│   └── data/
└── templates/
```

The real control plane is not one file. It is this:

```text
Operator intent
    |
    v
config/hosts.json --------------------+
config/profiles/*.json                |
config/policies/*.json                |
config/fluid.env                      |
                                      v
                              scripts/lib/*.sh
                                      |
                    +-----------------+------------------+
                    |                 |                  |
                    v                 v                  v
            scripts/runtime/    scripts/lifecycle/   scripts/data/
                    |                 |                  |
                    +---------> host changes <----------+
                                      |
                                      v
                             state/fluid-state.json
                                      |
                                      v
                             runtime/rendered/*
```

---

## 2. The Source-of-Truth Layers

Fluid is really a layered projection system.

```text
LAYER 1: Static intent
  config/fluid.env
  config/hosts.json
  config/profiles/*.json
  config/policies/*.json

LAYER 2: Mutable cluster memory
  state/fluid-state.json

LAYER 3: Generated artifacts
  runtime/rendered/...
  runtime/backups/...
  runtime/logs/...
  runtime/cache/...

LAYER 4: Installed host artifacts
  /etc/fluid/...
  /var/lib/fluid/...
  /etc/systemd/system/fluid-*.service

LAYER 5: External systems
  Docker Swarm
  Tailscale ACL
  GitLab CI / docker registry / SSH deploy path
```

If you want to know why a host behaves the way it does, the lookup path is:

```text
host-specific env override
    >
global env override
    >
effective host config (host entry merged with profile)
    >
policy json
    >
fallback in shell code
```

That resolution logic is implemented in:

- `scripts/lib/resolve.sh`
- `scripts/lib/inventory.sh`

---

## 3. The Real Lifecycle as a Tree

```text
Phase 0  Prepare the repo and inventory
   |
   +--> audit inventory and policies
   |
   v
Phase 1  Bootstrap Ubuntu as first manager
   |
   +--> prepare Ubuntu host
   +--> install missing packages
   +--> enable Docker
   +--> docker swarm init
   +--> capture join tokens
   +--> write state/fluid-state.json
   +--> render/apply continuity payload
   |
   v
Phase 2  Ubuntu-only service plane
   |
   +--> one manager
   +--> all project deploys go there
   +--> labels start mattering
   |
   v
Phase 3  Add the PVE-backed node
   |
   +--> choose actual behavior:
   |      A. current repo reality = host uses profile "ubuntu"
   |      B. intended PVE behavior = host uses profile "pve"
   |
   +--> prepare second node
   +--> docker swarm join
   +--> sync node labels
   +--> extend authority set if manager-capable
   +--> continuity payload on second node
   |
   v
Phase 4  Deploy real services
   |
   +--> validate repo has fluid.yml
   +--> render swarm override
   +--> deploy stack
   +--> optionally render/apply managed Tailscale ACL block
   |
   v
Phase 5  Operate / backup / restore / promote / retire
   |
   +--> continuity
   +--> portable truth backup
   +--> restore validation
   +--> node role changes
   +--> uninstall / retirement
```

---

## 4. Phase 0: What Exists Before the First Bootstrap

If you start on Ubuntu with only this repository cloned, Fluid already knows a lot.

### 4.1 Static files already present

`config/fluid.env` defines:

- directory roots
- policy paths
- runtime paths
- Docker Swarm defaults
- backup defaults
- continuity defaults
- package baselines

Important current defaults:

```text
State path:         fluid/state/fluid-state.json
Runtime root:       fluid/runtime/
Rendered root:      fluid/runtime/rendered/
Backup root:        fluid/runtime/backups/
Etc root:           /etc/fluid
Var root:           /var/lib/fluid
Systemd units:      /etc/systemd/system
Underlay:           tailscale
Advertise mode:     tailscale-ip
Privilege tool:     sudo   <-- current repo default
```

`config/hosts.json` currently says:

```text
ubuntu
  profile: ubuntu
  role outcome: manager

fluid-node-pve
  profile: ubuntu    <-- not pve in the current file
  role outcome: manager

homelab
  profile: linux
  role outcome: worker

mac
  profile: mac
  role outcome: worker

windows
  profile: wsl
  role outcome: worker

s25 / tablet
  profile: android
  role outcome: none
```

### 4.2 Role is not written directly as a field

Role is inferred from the effective host config:

```text
if swarm_manager=true and authority_eligible=true
    => manager
else if swarm_worker=true
    => worker
else
    => none
```

This matters because changing one profile field changes the whole lifecycle branch.

---

## 5. Phase 1: Bootstrap Ubuntu as the First Manager

### 5.1 Operator command

```bash
./fluid.sh audit
./fluid.sh bootstrap ubuntu
```

### 5.2 What `audit` really does

`./fluid.sh audit` goes to `scripts/lifecycle/audit.sh`.

It checks:

- `config/hosts.json` exists and has hosts
- every host can resolve platform/profile/network data
- authority policy can be parsed
- state file can be bootstrapped
- directories under `runtime/` exist
- `python3` and `rsync` exist

Actual caveat from current repo:

```text
audit prints "Audit passed"
even when jq hits Permission denied on state/fluid-state.json
```

So audit is currently good at validating shape, but weak at validating readable mutable state.

### 5.3 What `bootstrap ubuntu` actually triggers

```text
./fluid.sh bootstrap ubuntu
    |
    v
scripts/lifecycle/bootstrap.sh
    |
    +--> resolve target host = ubuntu
    +--> load effective host profile
    +--> run platform script
    +--> run scripts/runtime/swarm.sh bootstrap ubuntu
    +--> render continuity payload
    +--> apply continuity payload if supported
```

### 5.4 Ubuntu platform preparation

Because `ubuntu.sh` delegates to `linux.sh`, the real preparation logic is in:

- `scripts/platform/linux/linux.sh`

That script:

1. resolves package baseline
2. installs missing packages
3. requires Tailscale if policy says so
4. requires `jq`, `curl`, `unzip`, `docker`, `python3`
5. enables Docker with systemd
6. adds `$USER` to the `docker` group if needed

Concrete package baseline for Ubuntu:

```text
curl
unzip
jq
python3-yaml
rsync
docker.io
tailscale
```

### 5.5 What gets modified on the Ubuntu host

If packages are missing:

```text
APT database / installed packages
systemd service state for docker
user group membership for docker
```

This is outside the repo. It changes the machine itself.

### 5.6 Swarm bootstrap on Ubuntu

Then `scripts/runtime/swarm.sh bootstrap ubuntu` runs.

Real path:

```text
detect local advertise IP
    |
    +--> prefer config/hosts.json tailscale_ip
    +--> else inspect local tailscale0 IPv4

if local swarm inactive:
    docker swarm init
        --advertise-addr <tailscale-ip>
        --listen-addr 0.0.0.0:2377
        --data-path-port 4789

read fresh join tokens:
    docker swarm join-token -q manager
    docker swarm join-token -q worker

write cluster runtime to state/fluid-state.json
add ubuntu to authority_set
clear ubuntu from retired_hosts
sync labels for ubuntu
refresh authority set from cluster managers
```

### 5.7 Files changed during bootstrap

Inside the repo:

```text
state/fluid-state.json
runtime/rendered/continuity/ubuntu/*
```

On the Ubuntu host:

```text
/etc/fluid/continuity/bin/state-guard.sh
/etc/fluid/continuity/bin/authority-marker.sh
/etc/fluid/continuity/bin/backup-trigger.sh
/etc/fluid/continuity/bin/fluid-recovery-shell.sh

/etc/systemd/system/fluid-state-guard.service
/etc/systemd/system/fluid-authority-marker.service
/etc/systemd/system/fluid-backup-trigger.service
/etc/systemd/system/fluid-backup-trigger.timer
/etc/systemd/system/fluid-recovery-shell.service

/var/lib/fluid/state/
```

### 5.8 What continuity is really doing

Continuity is not cluster orchestration.
It is host-local survivability scaffolding.

```text
Fluid continuity payload
├── state-guard.sh
│   ensures local continuity dirs exist
├── authority-marker.sh
│   writes local marker with active authority set
├── backup-trigger.sh
│   calls ./fluid.sh backup
├── fluid-recovery-shell.sh
│   exposes recovery commands
└── systemd units/timer
    materialize the above behavior on the host
```

So after Phase 1, Ubuntu is both:

- cluster manager
- continuity carrier

### 5.9 Phase 1 visual

```text
Ubuntu before bootstrap
-----------------------
repo cloned
docker maybe absent
tailscale maybe absent
swarm inactive
no continuity payload

Command
-------
./fluid.sh bootstrap ubuntu

Ubuntu after bootstrap
----------------------
packages installed
docker enabled
tailscale required
swarm manager active
join tokens generated
state/fluid-state.json written
continuity payload rendered and installed

Logical shape
-------------
             +----------------------+
             | ubuntu               |
             | role: manager        |
             | class: app           |
             | site: ubuntu         |
             | continuity: yes      |
             +----------+-----------+
                        |
                        v
                 one-node Fluid cluster
```

---

## 6. Phase 2: Ubuntu-Only Cluster, Before PVE Exists

At this point, Fluid is real but small:

```text
one repo
one readable policy inventory
one mutable state file
one swarm manager
one deploy target
one place where stack deploy happens
```

What exists now:

```text
config/                source of truth
state/fluid-state.json cluster runtime memory
runtime/rendered/      generated artifacts
docker swarm           live cluster
systemd continuity     host-local survivability
```

Operational consequence:

- every service can already be deployed
- but placement diversity is fake until a second execution node joins
- constraints like `node.labels.fluid.class == app` do not create distribution yet
- they only declare future intent

This is a crucial real-life point:

```text
Before the second node joins,
"placement policy" is mostly a promise to the future.
```

---

## 7. Phase 3: Add the PVE-Backed Node

This phase has two branches:

```text
Branch A: current repository reality
  host name = fluid-node-pve
  profile   = ubuntu

Branch B: intended PVE semantic
  host name = fluid-node-pve
  profile   = pve
```

### 7.1 Why this branch matters

The current `pve.sh` script is only an alias to `linux.sh`.
So script behavior is the same today.

But profile behavior is not the same:

```text
profile ubuntu
  class: app
  site: ubuntu
  promotion_weight: 95
  resource_profile: app-core

profile pve
  class: core
  site: pve
  promotion_weight: 100
  resource_profile: stable-core
```

So the practical difference is not package installation.
The practical difference is:

- node labels
- scheduling intent
- authority ranking
- how services target the node

### 7.2 Operator command

On the second node:

```bash
./fluid.sh join fluid-node-pve
```

### 7.3 What `join` really does

```text
scripts/lifecycle/join.sh
    |
    +--> resolve target host
    +--> run platform script (linux path again)
    +--> run scripts/runtime/swarm.sh join <host>
    +--> render continuity payload
    +--> apply continuity payload if supported
```

### 7.4 Join internals

`scripts/runtime/swarm.sh join` does:

1. determine desired role from config
2. check local swarm state
3. if inactive, load the correct join token from `state/fluid-state.json`
4. join manager endpoint `<manager_advertise_addr>:2377`
5. if role is manager, add host to `authority_set`
6. clear host from retired list
7. sync labels on the Swarm node

### 7.5 Files and systems changed during join

Inside the repo:

```text
state/fluid-state.json
runtime/rendered/continuity/fluid-node-pve/*
```

On the new node:

```text
docker enabled
docker swarm active
/etc/fluid/continuity/bin/*
/etc/systemd/system/fluid-*.service
/var/lib/fluid/state/*
```

Inside the swarm control plane:

```text
new node appears in `docker node ls`
node labels are applied or replaced
authority set may grow
```

### 7.6 The critical difference between Branch A and Branch B

#### Branch A: current file as-is

`fluid-node-pve` uses profile `ubuntu`.

So after join, labels look conceptually like:

```text
fluid.class=app
fluid.site=ubuntu
fluid.platform=ubuntu
fluid.profile=ubuntu
fluid.role=manager
```

This means:

- the PVE-backed node is treated like another Ubuntu app-core node
- it does not look like dedicated core substrate
- any service targeting `fluid.class == core` will not land there

#### Branch B: intended PVE semantic

If `config/hosts.json` switches this host to profile `pve`, labels become:

```text
fluid.class=core
fluid.site=pve
fluid.platform=pve
fluid.profile=pve
fluid.role=manager
```

This means:

- core services can target it explicitly
- app services can stay elsewhere
- the topology becomes semantically meaningful

### 7.7 Phase 3 visual

#### As-is current repo behavior

```text
                  one cluster
                      |
        +-------------+-------------+
        |                           |
        v                           v
+---------------+           +------------------+
| ubuntu        |           | fluid-node-pve   |
| profile=ubuntu|           | profile=ubuntu   |
| class=app     |           | class=app        |
| manager       |           | manager          |
+---------------+           +------------------+
```

#### Intended PVE semantic behavior

```text
                  one cluster
                      |
        +-------------+-------------+
        |                           |
        v                           v
+---------------+           +------------------+
| ubuntu        |           | fluid-node-pve   |
| profile=ubuntu|           | profile=pve      |
| class=app     |           | class=core       |
| manager       |           | manager          |
+---------------+           +------------------+
```

That one profile switch changes the whole service-placement story.

---

## 8. Phase 4: Service Onboarding Is Where Fluid Becomes Useful

Fluid does not deploy arbitrary repos by magic.
Each service repo must declare deployment intent with `fluid.yml`.

Current parser expects:

```text
repo/
├── docker-compose.yml
└── fluid.yml
```

Optional but normal:

```text
repo/
├── Dockerfile
├── .gitlab-ci.yml
├── docker-compose.yml
└── fluid.yml
```

### 8.1 What the project pipeline really does

```text
./fluid.sh project validate <repo>
    |
    +--> parse fluid.yml
    +--> verify compose files exist
    +--> verify services are declared

./fluid.sh project render <repo>
    |
    +--> write runtime/rendered/projects/<stack>/metadata.json
    +--> write runtime/rendered/projects/<stack>/swarm.override.yml

./fluid.sh project deploy <repo>
    |
    +--> require known manager host
    +--> re-render project
    +--> docker stack deploy
         -c compose_file
         -c generated_swarm_override
         <stack>
```

The override file is where Fluid injects:

- replicas
- placement constraints
- placement preferences
- deploy labels/resources/update config if declared
- `x-fluid-access`

---

## 9. Concrete Service Figure 1: A Specific Single-Host Service

This is the best fit for `ts_proxy`.

### 9.1 Why this figure exists

`ts_proxy` is not a public shared app first.
It is an operator-facing control service with secrets, host bindings, and Tailscale API power.

Real-life logic:

```text
If a service is sensitive and operational,
start by pinning it to one trusted node.
Do not spread it first just because Swarm can.
```

### 9.2 Current reality for `ts_proxy`

Current repo:

```text
/home/kpihx/Labs/KpihX-Labs/Fluid/ts_proxy
├── docker-compose.yml   exists
└── fluid.yml            missing
```

So this currently fails:

```bash
./fluid.sh project validate ../ts_proxy
```

Observed result:

```text
Missing fluid.yml in /home/kpihx/Labs/KpihX-Labs/Fluid/ts_proxy
```

### 9.3 Real onboarding path for `ts_proxy`

You would add a `fluid.yml` such as:

```yaml
stack: ts-proxy
compose:
  - docker-compose.yml
access:
  exposure: tailnet
  auth: service
  use: [owner]
  observe: [owner, elevated]
  adjust: [owner, elevated]
  deploy: [owner, elevated]
services:
  ts-proxy:
    replicas: 1
    constraints:
      - node.labels.fluid.host == ubuntu
    preferences:
      - spread: node.labels.fluid.site
```

Why this is a good first real-life shape:

- `replicas: 1` because this is a control tool, not a horizontally scaled frontend
- pinned to `ubuntu` because the host is already trusted and carries the first manager
- tailnet-only exposure because this is admin infrastructure

### 9.4 What Fluid then creates

When rendered:

```text
runtime/rendered/projects/ts-proxy/
├── metadata.json
└── swarm.override.yml
```

Conceptual output:

```text
docker-compose.yml
    +
swarm.override.yml
    =
final stack spec sent to `docker stack deploy`
```

### 9.5 Real deployment path

```text
GitLab CI or local operator
        |
        v
./fluid.sh project deploy ../ts_proxy
        |
        v
docker stack deploy
        |
        v
manager node executes deploy
        |
        v
Swarm schedules ts-proxy on ubuntu only
```

### 9.6 Visual

```text
                 ts_proxy
                     |
                     v
            +------------------+
            | replicas = 1     |
            | host = ubuntu    |
            | exposure=tailnet |
            +---------+--------+
                      |
                      v
               scheduled on ubuntu

Cluster view
------------
+---------------+          +------------------+
| ubuntu        |          | fluid-node-pve   |
| ts-proxy      |          | not eligible     |
| running       |          | for this stack   |
+---------------+          +------------------+
```

---

## 10. Concrete Service Figure 2: A Shared App Service

This is the "shared with members" case.

Example usage:

- personal dashboard
- notes web app
- mini internal portal

Fluid shape:

```yaml
stack: notes-web
compose:
  - docker-compose.yml
access:
  exposure: tailnet
  auth: service
  use: [owner, members]
  observe: [owner, elevated]
  adjust: [owner, elevated]
  deploy: [owner, elevated]
services:
  web:
    replicas: 2
    constraints:
      - node.labels.fluid.class == app
    preferences:
      - spread: node.labels.fluid.site
```

Real-life meaning:

- members can use it
- only owner/elevated can change it
- it prefers app nodes
- once Ubuntu and PVE-backed node are both eligible app nodes, replicas can split

Visual:

```text
members
   |
   v
tailnet auth
   |
   v
notes-web stack
   |
   +--> replica 1 on ubuntu
   |
   +--> replica 2 on fluid-node-pve   (only if labels match)
```

If `fluid-node-pve` stays profile `ubuntu`, this still works as app-on-app.
If it becomes profile `pve` with `class=core`, then this app will avoid it unless constraints change.

---

## 11. Concrete Service Figure 3: A Recommended Core Service

This is the "recommended substrate service" case.

Example usage:

- private registry cache
- secret relay
- reverse-proxy control service
- internal service discovery helper

This figure makes sense only if the PVE-backed node is semantically core.

Example:

```yaml
stack: registry-cache
compose:
  - docker-compose.yml
access:
  exposure: tailnet
  auth: service
  use: [owner, elevated]
  observe: [owner, elevated]
  adjust: [owner]
  deploy: [owner]
services:
  registry:
    replicas: 1
    constraints:
      - node.labels.fluid.class == core
```

Real-life meaning:

- this is not a "friendly shared app"
- this is infrastructure
- it belongs on the most stable substrate node

Visual:

```text
                registry-cache
                       |
            constraint: fluid.class==core
                       |
                       v
              +------------------+
              | fluid-node-pve   |
              | profile=pve      |
              | class=core       |
              +------------------+
```

If `fluid-node-pve` keeps profile `ubuntu`, this stack has nowhere correct to run.

That is why the profile mismatch is not cosmetic.

---

## 12. Concrete Service Figure 4: A Tool / Dev-Only Service

This is the WSL or ephemeral helper case.

Example usage:

- temporary CLI companion
- build helper
- internal migration tool UI

Example:

```yaml
stack: schema-migrator
compose:
  - docker-compose.yml
access:
  exposure: tailnet
  auth: service
  use: [owner]
  adjust: [owner]
  deploy: [owner]
services:
  migrator:
    replicas: 1
    constraints:
      - node.labels.fluid.class == tool
```

Real-life meaning:

- this should not land on your stable substrate
- it follows the "tool" class
- WSL is acceptable for this kind of workload if you accept weaker continuity

Visual:

```text
temporary operator tool
        |
        v
constraint: class == tool
        |
        v
windows / WSL node
```

---

## 13. Concrete Service Figure 5: An AI / Heavy Compute Service

This is the mac worker case.

Example usage:

- embedding worker
- batch transcription worker
- image generation helper

Example:

```yaml
stack: embed-worker
compose:
  - docker-compose.yml
access:
  exposure: internal
  auth: service
  use: [owner, elevated]
  observe: [owner, elevated]
  adjust: [owner]
  deploy: [owner]
services:
  worker:
    replicas: 1
    constraints:
      - node.labels.fluid.class == ai
      - node.labels.fluid.gpu == true
```

Real-life meaning:

- not for the phone
- not for WSL
- not for the stable core node
- best on the Mac worker if that is where the heavy capability sits

Visual:

```text
AI workload
   |
   +--> needs gpu-ish node
   |
   v
+---------------+
| mac           |
| class=ai      |
| gpu=true      |
+---------------+
```

---

## 14. What `access render` and `access apply tailscale` Really Do

Fluid has a second plane besides placement:

- service placement
- access intent

### 14.1 `access render`

This command generates:

```text
runtime/rendered/access/access-matrix.json
runtime/rendered/access/ACCESS.md
runtime/rendered/access/tailscale-managed-acl.hujson
```

It reads:

- `config/policies/access.json`
- `config/hosts.json`

It transforms abstract selectors like:

```text
fluid:all:*
fluid:elevated:22
fluid:elevated:2377
fluid:elevated:7946
fluid:elevated:4789
```

into concrete IP:port destinations for Tailscale.

### 14.2 `access apply tailscale`

This is more invasive.

It:

1. validates policy
2. renders the managed ACL block
3. calls `ts-proxy` to read current Tailscale ACL
4. patches the current ACL text
5. calls `ts-proxy` again to update the ACL

Visual:

```text
access.json + hosts.json
        |
        v
tailscale-managed-acl.hujson
        |
        +--> get current ACL via ts-proxy
        |
        +--> patch managed block
        |
        +--> update ACL via ts-proxy
        |
        v
Tailscale policy changed
```

### 14.3 Real current caveat

`config/fluid.env` currently points `FLUID_TAILSCALE_PROXY_DIR` to:

```text
$HOME/Work/KpihX_Labs/Docker-Host/ts_proxy
```

That path contains:

- `KpihX_Labs` with underscore
- `Docker-Host/ts_proxy`

But the repo in this task is:

```text
/home/kpihx/Labs/KpihX-Labs/Fluid/ts_proxy
```

So the access lifecycle currently depends on a path assumption that does not match this repo location.

In real life, that means:

```text
Fluid access management is only as real
as the ts_proxy path is correct.
```

---

## 15. Phase 5: Backup, Restore, and "Portable Truth"

Fluid also preserves its own control plane as data.

### 15.1 What backup includes

`./fluid.sh backup` goes to `scripts/data/portable-truth.sh snapshot`.

It archives:

- `README.md`
- `CONTRACT.md`
- `CHANGELOG.md`
- `TODO.md`
- `.gitignore`
- `config/`
- `state/`
- `fluid.sh`
- `install.sh`
- `uninstall.sh`
- `scripts/`
- `templates/`

Optional includes:

- `runtime/rendered/`
- `reference/`

Output location:

```text
runtime/backups/portable-truth-YYYYMMDD-HHMMSS.tar.gz
```

And it updates:

```text
state/fluid-state.json -> .last_backup
```

### 15.2 Restore

`./fluid.sh restore --from <archive> [--into <dir>]`

does not immediately overwrite the live repo.
It extracts into a target directory.

That is an important safety characteristic.

### 15.3 Validate restore

`./fluid.sh validate-restore`

restores the latest archive into a temp dir and verifies that key files exist.

Visual:

```text
live repo
   |
   +--> backup archive
           |
           +--> restore into temp dir
                   |
                   +--> verify control files exist
```

This is not workload backup.
This is Fluid control-plane backup.

---

## 16. Phase 6: Promotion, Demotion, Retirement, Uninstall

### 16.1 Promote

```bash
./fluid.sh promote <host>
```

Real effect:

- swarm node promoted to manager
- host added to `authority_set`
- labels resynced

### 16.2 Demote

```bash
./fluid.sh demote <host>
```

Real effect:

- swarm node demoted
- host removed from `authority_set`
- labels resynced

### 16.3 Retire

```bash
./fluid.sh retire <host>
```

Real effect:

- host added to `retired_hosts`
- host removed from `authority_set`
- local swarm leave if the retiring machine is the one running the command and is active
- manager removes node from the cluster

### 16.4 Uninstall

```bash
./fluid.sh uninstall [host]
```

Real effect:

- continuity units removed
- continuity directories removed
- swarm leave forced if active
- legacy Nomad artifacts removed
- `/etc/fluid` removed
- `/var/lib/fluid` removed

Visual:

```text
retire = cluster membership lifecycle
uninstall = local machine cleanup lifecycle

They overlap, but they are not the same operation.
```

---

## 17. End-to-End Ubuntu -> PVE -> ts_proxy Simulation

This is the most concrete compressed story.

### 17.1 Day 0: only Ubuntu exists

```text
Machine:
  ubuntu

Repo:
  fluid cloned

State:
  maybe absent, maybe bootstrap template only

Cluster:
  none
```

Run:

```bash
./fluid.sh audit
./fluid.sh bootstrap ubuntu
```

Result:

```text
ubuntu becomes first manager
join tokens are stored
continuity payload is installed
state file becomes critical cluster memory
```

### 17.2 Day 1: Ubuntu can host the first real operator service

You want `ts_proxy`.

Reality:

```text
ts_proxy cannot be deployed by Fluid yet
because fluid.yml is missing
```

So the real first step is not deploy.
The real first step is:

```text
define scheduling intent
define access intent
then render and deploy
```

### 17.3 Day 2: you add the Proxmox-backed node

Run on the second node:

```bash
./fluid.sh join fluid-node-pve
```

Result:

```text
second node joins cluster
labels decide whether it behaves like app-core or real core
continuity payload appears there too
```

### 17.4 Day 3: you deploy `ts_proxy`

After adding `fluid.yml`:

```bash
./fluid.sh project validate ../ts_proxy
./fluid.sh project render ../ts_proxy
./fluid.sh project deploy ../ts_proxy
```

Result:

```text
rendered metadata created
rendered swarm override created
docker stack deploy executed on the manager
ts_proxy lands on ubuntu if pinned there
```

### 17.5 Day 4: you add a shared service

Example: `notes-web`

```text
owner uses it
members use it
placement prefers app nodes
two replicas become meaningful only now
because there are at least two execution-capable nodes
```

### 17.6 Day 5: you add a core substrate service

Example: `registry-cache`

This only becomes semantically clean if:

```text
fluid-node-pve uses profile pve
therefore class=core
therefore core-only constraints become meaningful
```

---

## 18. The Important Hidden Realities in the Current Repo

These are not theory problems.
They change what the lifecycle really feels like in practice.

### 18.1 Root-owned mutable state

Observed:

```text
state/fluid-state.json
owner: root:root
mode: 600
```

Effects:

- `status` emits `Permission denied`
- `audit` still passes
- any mutable command requiring writable state will fail unless ownership is fixed

Visual:

```text
Fluid wants repo-owned mutable state
but current file ownership makes it machine-owned mutable state
```

### 18.2 `audit` is optimistic

It reports success even though state reads fail.

Meaning:

```text
shape validation passes
operational readability is not enforced hard enough
```

### 18.3 Default privilege tool is `sudo`

Current default in `config/fluid.env`:

```text
FLUID_PRIVILEGE_TOOL=sudo
```

Meaning:

- Fluid is not aligned by default with the KpihX `sui` discipline
- host lifecycle behavior depends on raw sudo unless overridden

### 18.4 `python3-yaml` fallback is not clean

Inside `fluid_package_present`, the `python3-yaml` branch can fall through to:

```text
sudo -H /usr/bin/python3 -m pip install pyyaml --break-system-packages
```

Meaning:

- dependency detection can mutate the host in a surprising way
- package presence check is not purely observational

### 18.5 PVE profile is not actually used by the current PVE-like host

Meaning:

```text
the topology says "PVE node"
the effective scheduling semantics say "another Ubuntu app node"
```

### 18.6 `ts_proxy` is presented as a likely Fluid building block, but not yet Fluid-ready here

Meaning:

- compose exists
- deploy intent file does not
- project lifecycle is incomplete for this concrete repo

### 18.7 Access apply depends on a ts_proxy path that may not match this repository layout

Meaning:

```text
Fluid access automation is coupled to a concrete ts_proxy installation path.
If that path drifts, access lifecycle is broken.
```

---

## 19. The Shortest Honest Summary

Fluid is not "a tool that deploys services".
Fluid is a layered projection pipeline:

```text
inventory + profiles + policies
        |
        v
effective host identity
        |
        v
swarm role + node labels
        |
        v
project render/deploy
        |
        v
service placement
        |
        +--> continuity on hosts
        +--> portable truth backups
        +--> optional Tailscale ACL synchronization
```

In the exact Ubuntu -> PVE story:

```text
Ubuntu first
  => becomes first manager and first trust anchor

PVE second
  => only becomes a real "core substrate" if its profile is pve

ts_proxy first real operator service
  => should start as a pinned, single-host, tailnet-only service

shared apps later
  => become meaningful once the second node joins

core services later
  => become clean only when the PVE profile is truly used
```

That is the real lifecycle, with the current repository behavior included instead of hidden.
