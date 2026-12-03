# 🌊 Fluid Lifecycle Pro: Agnostic Engine & Sovereign State

> [!IMPORTANT]
> **FLUID TRANSPARENCY MANIFESTO**
> 1. **100% Fluid**: The documentation flow must be as seamless and logical as the engine itself.
> 2. **Zero Compression**: Never compact, overlook, or skip any step of the lifecycle.
> 3. **Zero Global Rewrite**: Every modification must be a meticulous and incremental `edit`. Never overwrite the history of evolution.
> 4. **100% Transparency**: Every file, every directory, and every binary created must appear explicitly.
> 5. **100% Agnostic**: The `fluid` engine is universal. The `{{NAME}}-fluid` truth is private.
> 6. **100% Private Sovereignty**: Only the configuration repository (`{{NAME}}-fluid`) contains sensitive data.
> 7. **100% Precision & Conciseness**: Every sentence must be factual. Any gap must point to a documentation URL.
> 8. **100% Agnosticism**: URLs and paths are defined by constants (e.g., `{{FLUID_REPO_URL}}`) with values centralized at the end of the document.

---

## 🏗️ ARCHITECTURAL CONSTANTS (FHS COMPLIANCE)

Fluid strictly follows the Filesystem Hierarchy Standard to ensure platform agnosticism and robustness.

| Path | Name | Nature | Sync | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `/usr/local/bin/fluid` | **Entrypoint** | Symlink | ❌ | Global CLI access |
| `/opt/fluid/` | **The Engine** | Immutable | ✅ | Binaries, Libs, Templates (The Brain) |
| `<PATH_ETC>/fluid/` | **The Truth** | Mutable | ✅ | Configuration, Inventory, Policies (The Intent) |
| `<PATH_VAR>/fluid/` | **The State** | Mutable | ❌ | Cluster locks, Runtime logs, Tokens (The Memory) |

---

## 🎭 IDENTITY MATRIX: ROLES & PROFILES

Fluid uses a polymorphic inheritance model for its nodes. Every node is defined by its **Profile** which dictates its **Capabilities**.

### 1. The Roles (Contractual Status)
- **Manager (The Pilot)**: Joins the Swarm Control Plane. Holds the cluster DB and handles orchestration.
    - *Impact*: Consumes RAM/CPU for metadata; essential for quorum.
- **Worker (The Engine)**: Runs workloads (containers). Does not participate in cluster decisions.
    - *Impact*: Primarily focused on user-service execution.
- **Observer/Guest (The Eye)**: Ephemeral node. Does not run shared workloads.
    - *Impact*: Primarily for resource borrowing or truth replication (Portable Truth).

### 2. The Capabilities (Operational Flags)
- **`survivor_capable`**: Node can run `scripts/runtime/continuity.sh` to heal the cluster.
- **`authority_eligible`**: Node can be promoted to Authority (Active Truth + Swarm Leadership).
- **`portable_truth_replica`**: Node maintains an encrypted local copy of the Sovereign State.
- **`authority_weight` (0-100)**: Quantitative priority for leader election.
    - *Ex*: Debian (100) vs. Mac (10). Authority favors high-weight nodes.
- **`continuity_enabled`**: Node actively runs self-healing timers and health-checks.

### 3. The Profiles (Inheritance & Shims)
- **`debian` / `ubuntu`** (Authority Tier): Extends `linux`. High weight (100).
    - *Shim*: `scripts/platform/debian/` handles FHS paths and `systemd` services.
- **`android`** (Ephemeral Tier): Standalone. Weight 0.
    - *Shim*: `scripts/platform/android/` handles Termux `$PREFIX` and Crontab.
- **`mac`** (Observer Tier): Standalone. Weight 10.
    - *Shim*: `scripts/platform/mac/` handles `launchd` and BSD-style paths.
- **`wsl`** (Bridge Tier): Extends `linux`. Weight 50.
    - *Shim*: `scripts/platform/wsl/` handles inter-op with Windows host.
---

## 🏛️ THE AUTHORITY MATRIX (GOVERNANCE)
Fluid distinguishes between **Swarm Quorum** (Cluster availability) and **Sovereign Authority** (Truth consistency).

### 📐 Quorum Rules:
- **`minimum_authority_size`**: Set in `fabric/policies/authority.json` (Default: 1).
- **Promotion Threshold**: A node must have `authority_weight >= 50` to be eligible for auto-promotion.
- **Split-Brain Protection**: If two nodes claim Authority, the highest weight wins.
---

## ⚖️ THE CONSENSUS LOOP (DECISION)
When the mesh is in a state of flux (e.g., Bootstrap or Recovery), a Leader is elected.

### 🗳️ Election Algorithm:
1. **Weight Sort**: Nodes are sorted by `authority_weight`.
2. **Freshness Audit**: If weights are equal, the node with the most recent `cluster-state.json` wins.
3. **Seeding**: The winner becomes the **Primary Authority** and pushes its Truth to the cloud.
4. **Followers**: Other nodes pull the Truth and join the Swarm as subordinates.

---

## 🛡️ PHASE 0: THE VIGILANCE (PREREQUISITES)

Before the engine can breathe, the environment must be validated. Fluid **never** auto-installs core dependencies in V0. It audits them.

### 🔍 Execution Flow:

1. **Audit Network Identity (Tailscale)**:
    - **Action**: Checking if Tailscale is installed and connected.
    - **Command**: `tailscale status --json`
    - **Why**: Fluid uses Tailscale as its only network identity (Underlay). No Tailscale = No Fluid.
    - **Success Factor**: `BackendState: "Running"`.

2. **Audit Compute Plane (Docker)**:
    - **Action**: Checking the Docker daemon and user permissions.
    - **Command**: `docker info --format '{{.Name}}'`
    - **Why**: Fluid orchestrates containers. It requires a healthy, non-root-group Docker socket.
    - **Success Factor**: Zero exit code.

3. **Audit Repository Presence**:
    - **Action**: Verifying the Fluid Meta repository location.
    - **Command**: `ls -d $HOME/Labs/KpihX-Labs/Fluid/fluid`
    - **Why**: Fluid operates from a fixed meta-repo path to ensure script consistency.
    - **Success Factor**: Directory exists.
4. **Audit Kernel Capabilities**:
    - **Action**: Checking for Cgroups V2 and IP Forwarding.
    - **Command**: `sysctl net.ipv4.ip_forward` and `grep cgroup /proc/filesystems`.
    - **Why**: Docker Swarm requires packet forwarding to bridge Tailscale traffic to containers.
    - **Success Factor**: `net.ipv4.ip_forward = 1`.

```ascii
[AUDIT VERDICT]
If any check fails:
- STOP: Display the missing dependency.
- Pointers: Show the {{FLUID_DOCS_INSTALL_URL}} link.
- Exit: Zero side-effects on the system.
```

---

## 🚀 PHASE 1: THE BOOTSTRAP (THE SPARK)
Installation is launched on the **First Node**. This is where the mechanical foundations and sovereign identity are created.

This command downloads the `install.sh` script and executes it in memory with the bootstrap flag.

**Command**: `curl -sSL {{FLUID_INSTALL_URL}} | bash -s -- --bootstrap` (or `-b`)

### 🏗️ Execution Flow:
1. **Download Engine**: The script is fetched from the Agnostic Engine repository.
2. **Execute In-Memory**: The installer runs without prior local storage of the script itself.
3. **Initialize Bootstrap**: The script detects the `--bootstrap` flag and initiates the First Node creation.

### 🛠️ What happens during execution:

1. **Anchor the Core**:
    - **Download Engine Files**:
        - `fluid.sh`: The main CLI entry point.
            - *Why*: To provide a single command interface for all mesh operations (Install, Join, Deploy).
            - *Ex*: Instead of manually running three different scripts to deploy a database, you just run `fluid project deploy db`.
        - `scripts/lib/`: Shared internal logic (The Library).
            - *Why*: To store reusable functions (the "Cogs") used by active scripts. Unlike `scripts/runtime/`, these files are passive; they are "sourced" but not executed directly.
            - *Ex (scripts/lib/net.sh)*: 
              ```bash
              function get_ip() { tailscale ip -4; } # A tool used by every node.
              ```
        - `scripts/platform/` (The Senses): OS-specific shims (Adapters).
            - *Why*: To adapt Fluid to Linux, Mac, or Android/Termux by resolving paths and persistence models.
            - *Ex (android.sh)*: Resolving the Termux `$PREFIX` or `$HOME` instead of hardcoded root paths.
        - `scripts/lifecycle/` (The Life): Logic for engine evolution and node attachment.
            - *Why*: To handle the node's birth (Join), growth (Update), and death (Exit) phases.
            - *Ex (update.sh)*: Safely pulling the next engine version while preserving the local Sovereign State.
        - `scripts/runtime/` (The Hands): Active orchestration logic (Active).
            - *Why*: To control the Docker Swarm Plane and the Continuity engine.
            - *Ex (swarm-manager.sh)*: Logic to detect cluster leadership and handle manager promotions.
        - `templates/`: Configuration blueprints.
            - *Why*: To provide empty models that Fluid fills with your specific node data (IPs, Hostnames).
            - *Ex (templates/systemd.service)*:
              ```ini
              Description=Fluid Sync for {{HOSTNAME}} # A blueprint for consistency.
              ```
    - **Initialize Engine Storage (`/opt/fluid/`)**:
        - *Description*: Creating the primary, isolated directory for the **Agnostic Engine**.
        - *Why*: To keep mechanical logic (scripts, templates) separate from system tools.
    - **Initialize Truth Storage (`<PATH_ETC>/fluid/`)**:
        - *Description*: Creating the directory for the **Sovereign Truth** (Configs, Inventory).
        - *Why*: This folder is **Synchronized** across the mesh. It represents the "Collective Intent".
    - **Initialize State Storage (`<PATH_VAR>/fluid/`)**:
        - *Description*: Creating the directory for the **Local State** (Tokens, Locks, Deploy Logs).
        - *Why*: This folder is **Local** and never synced. It represents the "Node Memory".
    - **Create Entrypoint (`/usr/local/bin/fluid`)**:
        - *Description*: Linking the engine binary for global CLI access.

- **Mesh IPC (Inter-Node Protocol)**:
    - *Tool*: `tailscale ssh`.
    - *Action*: Remote execution of `scripts/runtime/` via the CLI.
    - **Trust Model**: Nodes only accept SSH keys from peers listed in `fabric/nodes.json`.
    - **Audit**: Every remote command is logged in the Authority's `state/audit.log`.

2. **Initialize Sovereignty**:
    - **Prompt for Fluid Name & Profile**:
        - *Description*: Defining the mesh identity (`{{NAME}}`) and selecting the host profile (e.g., `debian`).
### 📋 OS COMPATIBILITY MATRIX:
Fluid is tested and verified on the following platforms:

- **Debian 12+ (Stable Baseline)**: Full feature support.
- **Ubuntu 22.04+ (Server/Desktop)**: Full feature support.
- **Fedora CoreOS (Atomic)**: Restricted to `Worker` role (Read-Only FHS).
- **Mechanical Check**: `scripts/lifecycle/check-os.sh` verifies `systemd` and `cgroups v2` before bootstrap.

---

    - **Inject Policies (The Governance)**:
        - *Description*: Loading the Access Matrix from `fabric/policies/access.json`.
        - **Capability Groups**:
            - `admin`: Full cluster control (Deploy, Promote, Purge).
            - `pilot`: Can manage workloads but cannot promote others.
            - `guest`: Read-only `sync` and local resource execution.
        - *Action*: `scripts/lib/auth.sh` verifies these group memberships on every CLI command.
    - **Anchor Authority Policy**:
        - *Description*: Setting the `minimum_authority_size` (default 1) in `fabric/policies/authority.json`.
        - *Why*: To establish the quorum rules for survival.
    - **Select Cloud Provider**:
        - *Description*: Choosing between **GitLab** (Default) or **GitHub**.
        - *Why*: To select the hosting platform for your private configuration.
    - **Customize Repository**:
        - *Description*: Interactive prompt for **README** generation (Auto-gen by default) and **LICENSE** choice (Apache 2.0, MIT, or None).
        - *Why*: To ensure your sovereign truth is documented and legally protected from the start.
        - *Choice*: **Apache 2.0** is recommended for professional rigor; **None** for absolute private sovereignty.
    - **Authorize Access**:
        - *Description*: Prompting for your **Access Token** (PAT).
        - *Why*: To provide the necessary credentials for the upcoming API calls.
    - **Create Private Repository**:
        - *Description*: Sending a `POST` request to the selected provider's API with the chosen Name, Visibility (Private), and Initialization files.
        - *Why*: To prepare the cloud storage for your sovereign state.
        - *Ex (GitLab)*: `curl --request POST --header "PRIVATE-TOKEN: $TOKEN" "https://gitlab.com/api/v4/projects?name=$REPO_NAME&visibility=private&initialize_with_readme=true"`
    - **Clone Private Truth (<PATH_ETC>/fluid/)**:
        - *Description*: Securely cloning the newly created private repository into the local Truth Directory.
        - *Why*: To establish the local node as the authoritative source for the mesh's shared configuration.
        - *Ex*: `git clone https://oauth2:$TOKEN@gitlab.com/$USER/$REPO_NAME.git <PATH_ETC>/fluid/`
    - **Anchor Credentials (`fluid.env`)**:
        - *Description*: Saving secrets into `<PATH_ETC>/fluid/fluid.env` (chmod 600) and ensuring it is listed in the local `.gitignore`.
        - *Why*: To persist authentication locally on this node without ever committing it to the cloud.

### 🛑 BOOTSTRAP FAILURE RUNBOOK:
If the spark fails to ignite, apply these mechanical corrections:

- **Error: PAT Expired**:
    - *Action*: Update `fluid.env` and run `fluid bootstrap --resume`.
- **Error: Repo Already Exists**:
    - *Action*: Use `fluid bootstrap --force-relink` to attach to an existing Truth repository.
- **Error: API Timeout**:
    - *Action*: `scripts/lifecycle/bootstrap.sh` includes a 3-retry backoff mechanism.

3. **Ignite the Fabric (The Action)**:
    - **Initialize Docker Swarm**:
        - *Description*: Executing `docker swarm init --advertise-addr <TAILSCALE_IP>`.
        - *Why*: To create the compute cluster using Tailscale as the **only transport layer**.
        - *Ex*: Ensuring that cluster traffic is encrypted and peer-to-peer by default.
    - **Engage Continuity (The Survival)**:
        - *Description*: Sourcing `fabric/policies/continuity.json` and awakening the persistence engine.
        - *Why*: To apply the "Self-Healing" timers immediately after cluster creation.
    - **Anchor Inventory & Locks**:
        - *Description*: Initializing `fabric/hosts.json` and creating cluster locks in `<PATH_VAR>/fluid/state/locks`.
        - *Why*: To prevent concurrent deployments during the bootstrap phase.
- **Distributed Locks (Concurrency Control)**:
    - *Action*: Creating ephemeral files in `<PATH_VAR>/fluid/state/locks/`.
    - **Lease Timeout**: Locks expire after 30 minutes to prevent deadlocks.
    - *Why*: To ensure that only one node is modifying a specific service stack at a time.
- **Network Hardening (Zero-Trust)**:
    - *Tool*: `scripts/runtime/ingress.sh`.
    - *Action*: Rendering `templates/access/acl.hujson.example` into `render/access/`.
    - **Mechanical Rule**: Every node is isolated via `tag:fluid`. Only the `Authority` tag can initiate SSH to workers.
    - *Verification*: `tailscale status` must match the `fabric/nodes.json` fingerprint on every sync.
### 🛡️ SECURITY HARDENING CHECKLIST:
- **Secret Hygiene**: `fluid.env` must be `chmod 600`. `scripts/lib/audit.sh` enforces this on every sync.
- **SSH Lockdown**: `tailscale ssh` is restricted to the `fluid` tag. Local SSH is disabled on exposed ports.
- **Socket Protection**: The Docker socket is isolated. Only the `fluid user` has access.
- **Identity Sovereignty (GPG Signing)**:
    - *Action*: Generating a GPG key on the first node.
    - **Mechanical Rule**: The Git provider must enforce "Signed Commits Only".
    - *Verification*: `fluid state sync` runs `git verify-commit` before applying any changes to `/etc/fluid`.
    - *Impact*: Even if the PAT is leaked, the attacker cannot push malicious policies without the GPG key.
### 🚀 ENGINE EVOLUTION (VERSIONING):
Fluid updates itself through a controlled Canary loop.

- **Canary Phase**:
    - *Action*: The Authority node pulls the latest `scripts/` from the Engine Repository.
    - **Verification**: `make test` must return a zero exit code.
- **Propagation Phase**:
    - *Action*: If the Canary is successful, the version tag is updated in `fabric/manifest.json`.
- **Rollback Phase**:
    - *Action*: If the Canary fails, `scripts/lifecycle/update.sh` restores the previous version from the local `/opt/fluid.bak`.

### 🛑 UPDATE FAILURE RUNBOOK:
If the Canary dies during update, apply these mechanical corrections:

- **Error: Checksum Mismatch**:
    - *Action*: `fluid update --verify-only`. The engine redownloads only the corrupted scripts.
- **Error: Manifest Conflict**:
    - *Action*: `scripts/lifecycle/update.sh --resolve-manifest`.
- **Emergency Restore**:
    - *Action*: `scripts/lifecycle/restore-engine.sh`. Copies `/opt/fluid.bak` back to `/opt/fluid`.

---
[FIRST NODE ARCHITECTURE]
/opt/fluid/                     <-- ENGINE: The Brain (Immutable)
<PATH_ETC>/fluid/               <-- TRUTH: Configuration & Policies (Sync)
│   ├── fluid.env               <-- FOUNDATION: Credentials
│   ├── fabric/nodes.json       <-- INVENTORY: Current node registered
│   └── fabric/policies/        <-- RULES: Access Matrix
<PATH_VAR>/fluid/               <-- STATE: Cluster tokens & runtime data
```

4. **Setup Persistence**:
    - **Install Persistence Engine**:
        - *Description*: Creating the service configuration based on your platform. Fluid follows a **Linux-Baseline** model with verified overrides for **Mac** and **Android**.
        - *Ex (Linux)*: `fluid-{{NAME}}-sync.service` in `/etc/systemd/system/` (Systemd).
        - *Ex (Mac)*: `com.{{NAME}}.fluid.sync.plist` in `/Library/LaunchDaemons/` (Launchd).
        - *Ex (Android)*: `fluid-{{NAME}}-sync` in `$HOME/.termux/boot/` (Termux:Boot) or `$PREFIX/var/service/` (Termux-Services).
        - *Why*: To ensure the node stays synchronized with the Sovereign Cloud even after a reboot, using the native orchestration tool of each OS.
    - **Execute First Synchronization**:
        - *Description*: Running the first `fluid state sync` through the newly active service.
        - *Why*: To complete the mechanical engine by downloading all operational folders:
            - `scripts/runtime/` (The Hands): Active scripts that control Docker and Swarm.
                - *Ex*: `swarm-manager.sh` to handle cluster leadership.
            - `scripts/platform/` (The Senses): OS-specific shims that adapt Fluid to its host.
                - *Ex*: `android.sh` to resolve `$HOME`-based paths in Termux.
            - `scripts/lifecycle/` (The Life): Logic for engine evolution and node exit.
                - *Ex*: `update.sh` to fetch the next engine version safely.
            - `templates/` (The Blueprints): Construction models for system configs.
                - *Ex*: `daemon.json` to configure the Docker engine.
            - `data/` (The Memory): Internal storage for engine caches and local state.
                - *Ex*: `update-lock` to prevent concurrent engine updates.

```ascii
[THE FULLY EQUIPPED NODE (AFTER FIRST SYNC)]
/
├── usr/local/bin/fluid             <-- Link to /opt/fluid/fluid.sh
├── opt/fluid/                      <-- The Engine (Immutable)
│   ├── fluid.sh                    <-- Seed
│   ├── scripts/
│   │   ├── lib/                    <-- Heart (Logic)
│   │   ├── runtime/                <-- Hands (Action)
│   │   ├── platform/               <-- Senses (OS Adapters)
│   │   └── lifecycle/              <-- Life (Install/Join)
│   ├── templates/                  <-- Blueprints
│   └── data/                       <-- Cache & State
├── <PATH_ETC>/fluid/               <-- The Truth (Mutable)
│   ├── fluid.env                   <---- FOUNDATION: Provider, Token, Repo Name
│   └── fabric/nodes.json           <---- INVENTORY: Network map
└── <PATH_VAR>/fluid/               <-- The State (Mutable)
    └── state/                      <---- RUNTIME: Cluster tokens and locks
```

> [!NOTE]
> **Platform Adaptation**: Paths like `<PATH_ETC>` (e.g., `/etc` on Linux, `/usr/local/etc` on Mac, or `$HOME/.config` on Android/Termux) and the **Persistence Engine** (Systemd, Launchd, or Crontab) are automatically resolved by the platform shims in `scripts/platform/`.

### ✅ POST-BOOTSTRAP CHECKLIST
Once the spark has ignited, verify these 5 pillars of Sovereignty:

1. **Engine Check**: `fluid --version` returns the active version.
2. **Truth Check**: `ls /etc/fluid/fabric/nodes.json` is readable.
3. **State Check**: `fluid state locks list` shows no pending locks.
4. **Swarm Check**: `docker node ls` shows the node as `Leader`.
5. **Sync Check**: `systemctl status fluid-{{NAME}}-sync` is `active`.

---

## 🛰️ PHASE 2: THE EXPANSION (JOIN SCENARIOS)
Nodes join the mesh based on their **Profile** and **Policies**.

### 🏗️ Join Scénarios:

1. **Scenario A: Control Plane Expansion (Manager)**:
    - *Profile*: Debian. `authority_eligible: true`, `role: manager`.
    - **Raft Participation**:
        - *Heartbeat*: Node joins the 3-node consensus ring (Raft).
        - *Leadership*: Node is eligible to become the `Leader` if Node 1 fails.
    - *Mechanical Impact*: `fluid join --manager` seeds the Swarm token.
    - *Result*: The node now holds a redundant copy of the cluster state.
2. **Scenario B: Data Plane Expansion (Worker)**:
    - *Profile*: WSL. `role: worker`.
    - **Resource Quarantine (The Tuning)**:
        - *Memory*: Hard cap via Cgroups. Reserved 20% for Host OS.
        - *CPU*: Priority weighted via `cpu_shares`.
        - *I/O*: Restricted for non-storage nodes to prevent SSD wear.
    - *Mechanical Impact*: `scripts/runtime/swarm.sh` applies these limits during the join.
    - *Result*: The node accepts containers but cannot hold the cluster's Authority locks.
3. **Scenario C: Guest Resource Borrowing (Android/Mac)**:
    - *Profile*: Android. `role: observer`.
    - **Guest Lease Model**:
        - *Access*: Read-only `/etc/fluid`. No access to `fluid.env`.
        - *Lifecycle*: The node is automatically pruned from `fabric/hosts.json` after 24h of inactivity.
    - **Mechanical Isolation**:
        - *Tool*: `scripts/platform/android/isolation.sh`.
        - *Action*: Workloads are restricted to a dedicated `$HOME/fluid-work` folder.
        - *Security*: Fluid cannot access Termux internal binaries or storage.
### 🛡️ SHIM SECURITY AUDIT:
Before any OS adapter is executed, the engine validates its source.

- **SHA-256 Verification**:
    - *Action*: `fluid --audit` compares the active `scripts/platform/` file against the `fabric/manifest.json`.
- **Runtime Lockdown**:
    - *Action*: Shims are sourced as **Read-Only** in the shell session to prevent runtime mutation.
- **Permission Check**:
    - *Action*: Enforcing `chmod 500` (Read/Execute for owner only) on the platform directory.

```ascii
[NEW ELEMENTS ACTIVATED]
<PATH_ETC>/fluid/
├── fabric/nodes.json               <-- READ: To find managers | WRITE: To register self
└── continuity/                     <-- LOAD: Survival scripts for this specific node
<PATH_VAR>/fluid/
└── state/cluster-state.json        <-- UPDATE: Recording the new cluster topology
```
### 🔄 THE NODE STATE MACHINE:
Every node transitions through 5 mechanical states:

- **Active**: Normal operation. Workloads are running.
- **Paused**: Node refuses new workloads but keeps active ones.
    - *Trigger*: `fluid node pause` (e.g., during thermal throttling).
- **Drained**: Node evacuates all workloads to peers.
    - *Trigger*: `fluid node drain` (e.g., before maintenance).
- **Degraded**: Connectivity loss detected. Isolation mode active.
- **Retired**: Node removed from cluster. Local Truth wiped.

---
### 🛠️ PLATFORM RESILIENCE (OS-SPECIFIC SHIMS):

- **WSL (Networking)**:
    - *Detection*: If the host Windows IP changes, the shim triggers `tailscale up --force-reauth`.
- **Android (Storage)**:
    - *Detection*: If Termux loses storage permissions, `fluid state status` reports a **Lockdown**.
    - *Action*: Workloads are paused until `termux-setup-storage` is verified.
- **Mac (Launchd)**:
    - *Detection*: If the sync service hangs, `scripts/platform/mac/resilience.sh` runs `launchctl kickstart`.
Deployment is not just launching a container; it's a multi-layered orchestration.

### 📦 THE WORKLOAD MATRIX (SERVICE PROFILES)
Fluid categorizes services into specialized profiles.

#### 1. The Database Profile (Persistent)
- **Constraint**: `node.labels.fluid.storage == true`.
- **Adapter**: `adapters/storage/nextcloud` (FUSE Sync).

#### 2. The AI Profile (Compute Heavy)
- **Constraint**: `node.labels.fluid.compute.gpu == true`.
- **GPU Passthrough**:
    - *Detection*: `scripts/platform/linux/gpu-shim.sh` identifies NVIDIA (CUDA) or Intel (OpenVINO).
    - **Mechanical Action**:
        - Injecting `--device /dev/dri` (Intel) or using the NVIDIA container toolkit.
    - **Resource Tuning**: `shm_size: 2gb` (Shared memory injection).
- **Ex**: Ollama, local LLMs.

### 🏗️ Deployment Matrix:

1. **Service Placement (Locality Enforcement)**:
    - *Action*: Mapping `fabric/profiles/{{PROFILE}}.json` labels to Docker node labels.
    - *Why*: To ensure a "Storage" service only lands on a `survivor_capable` node.
    - *Ex*: A Vaultwarden DB requires `node.labels.fluid.storage == true`.
    - *Script*: `scripts/lifecycle/sync-labels.sh` audits this mapping on every sync.
2. **Service Strategies (The Blueprint)**:
    - **Global Mode**: Running on every node (e.g., Monitoring).
    - **Replicated Mode**: Local to specific hosts (e.g., Databases).
    - **Network Policy (The Ingress)**:
        - *Rule*: `fabric/policies/network.json` restricts exposure to `interface: tailscale0`.
        - **Automatic TLS**: Fluid uses Tailscale's built-in Certs (`tailscale cert`).
        - *Action*: `scripts/runtime/ingress.sh` provisions certificates during service start.
        - *Impact*: Every service has a sovereign `.ts.net` domain with 100% encryption.
3. **Sovereign Secret Injection (The Vault)**:
    - *Tool*: `scripts/runtime/vault.sh`.
    - *Mechanical Action*: Sourcing `fluid.env` on the Authority and creating Docker Secrets.
    - **Security Invariant**: Secrets are **never** written to the Worker's disk.
    - **Lease Model**: Secrets are only available to services running on authorized nodes (defined in `fabric/policies/access.json`).
4. **Blueprint Hydration (Template Rendering)**:
    - *Action*: Merging `templates/project/fluid.yml.example` with dynamic node metadata.
    - **Variables Mapping**:
        - `{{TAILSCALE_IP}}`: Resolved via `scripts/lib/net.sh`.
        - `{{NODE_NAME}}`: Resolved via `fabric/hosts.json`.
        - `{{VAULT_TOKEN}}`: Injected in memory only.
    - *Output*: The final rendered YAML is stored in `render/stacks/` for deployment.
5. **Lifecycle Hooks (Project Sync)**:
    - *Action*: Executing `scripts/lifecycle/project.sh` hooks.
    - **Pre-Deploy**: Checking prerequisites (e.g., volume presence).
    - **Post-Deploy**: Validating service health via `docker service ls`.
    - *Why*: To ensure the service is not just "sent" to the cluster, but actually "living" and healthy.
12. **Resource Priority (Sovereign Scheduling)**:
    - **CPU Prioritization**:
        - *Action*: Critical services (Authority/Sync) are assigned `nice -n -10`.
    - **I/O Prioritization**:
        - *Action*: Background backups use `ionice -c 3` (Idle priority).
    - **Cgroup Lockdown**:
        - *Tool*: `scripts/runtime/cgroups-shim.sh`.
        - *Action*: Restricting the Engine's CPU usage to 10% during heavy workload periods to prevent "Engine Starvation".

```ascii
[ACTIVE COMPONENTS MOBILIZED]
templates/                          <-- SOURCE: Rendering blueprints
scripts/runtime/                    <-- EXECUTE: Orchestrating Docker & Secrets
<PATH_VAR>/fluid/state/             <-- WRITE: Persisting deployment status
<PATH_VAR>/fluid/storage/           <-- MOUNT: Persistent service data (e.g., Vaultwarden)
```

6. **Storage Abstraction (The Data Life)**:
    - **Local Adapter** (`adapters/storage/none`): Uses the local disk on the specific node.
        - *Impact*: High speed, but data is locked to the host.
    - **Sovereign Sync Adapter** (`adapters/storage/nextcloud`): Mounts a FUSE filesystem.
        - *Impact*: Data follows the service across the mesh.
        - *Mechanical Action*: `scripts/data/portable-truth.sh` triggers the mount before stack deployment.
    - **Persistence Policy**: Defined in `fabric/policies/continuity.json` (e.g., `backup_on_calendar: hourly`).

7. **Stack Recovery (Auto-Rollback)**:
    - *Action*: `docker stack deploy` with `--rollback-on-failure`.
    - **Stability Window**: Fluid monitors the service for 300s after deploy.
    - *Mechanical Impact*: If the container crashes, the Swarm reverts the image and config to the last known `render/stacks/` stable version.
    - *Why*: To prevent a faulty update from killing a critical service.
8. **Service Migration Flow (Zero-Downtime)**:
    - *Scenario*: Moving a Database from Node A to Node B.
    - **Handover Phase**:
        - Authority updates the blueprint constraint to Node B.
        - Node A's container stays UP until Node B's container reports `healthy`.
    - **Volume Handover**:
        - The `storage/nextcloud` adapter handles the concurrent mount during the transition.
9. **TLS Certificate Lifecycle (Tailscale HTTPS)**:
    - *Action*: `tailscale cert {{DOMAIN}}`.
    - **Lease Window**: Certificates are valid for 90 days.
    - **Mechanical Rotation**:
        - `scripts/runtime/ingress.sh` checks the expiry date daily.
        - Fluid triggers a silent renewal if the certificate has < 30 days of life.
    - *Impact*: Zero-downtime rotation. Swarm services reload the new secret in-memory.

10. **Image Versioning Strategy (Immutability)**:
    - **SHA-256 Pinning**:
        - Fluid **never** deploys using the `:latest` tag in production.
        - *Action*: `scripts/lib/registry.sh` resolves tags to their SHA-256 digest.
    - **Registry Audit**:
        - Every pull is verified against the `fabric/policies/registry.json` allow-list.
    - *Impact*: Prevents "Image Poisoning" and ensures that every node runs the exact same binary.

11. **Persistent Volume Lifecycle (The Data Anchor)**:
    - **Creation Phase**:
        - *Action*: `docker volume create --label fluid.managed=true`.
        - *Mount*: Mapped to `<PATH_VAR>/fluid/storage/{{SERVICE}}/`.
    - **Retention Policy**:
        - **Orphan Guard**: Fluid **never** auto-deletes volumes during `fluid project purge` unless the `--force-data-wipe` flag is used.
        - *Audit*: `scripts/data/volume-manager.sh` lists orphaned volumes monthly.
    - **Sanitization**:
        - *Action*: Scrambling data on decommissioned nodes via `shred`.

---

## 🛡️ PHASE 4: THE SURVIVAL (LIVE SIMULATIONS)
Fluid is not a static setup; it's a living organism. Here we simulate crises and document the engine's response.

### 🧪 SCENARIO 1: TOTAL LOSS OF PRIMARY MANAGER
**Situation**: The First Authority node (e.g., your Homelab server) suddenly burns or loses connectivity.

1. **Detection Phase**:
    - *Node 2 & 3* (Managers) detect quorum loss via Docker Swarm heartbeat.
    - `scripts/runtime/swarm.sh` signals a **Degraded State**.
2. **Promotion Phase**:
    - You (the Pilot) run `fluid node promote` on Node 2.
    - *Engine Action*: `scripts/lifecycle/promote.sh` is triggered.
    - *Factual Result*: Node 2 becomes the **Active Authority**.

```ascii
[BEFORE: HEALTHY QUORUM]
Node 1 (M/A) <---> Node 2 (M) <---> Node 3 (M)

[CRISIS: NODE 1 DOWN]
Node 1 (OFF)       Node 2 (M) <---> Node 3 (M) (DEGRADED)

[AFTER: PROMOTION]
Node 1 (OFF)       Node 2 (M/A) <---> Node 3 (M)
```
### 🧪 SCENARIO 2: NETWORK SPLIT (QUORUM GUARD)
**Situation**: A node stays up but its Tailscale tunnel collapses.

1. **Isolation Phase**:
    - `scripts/runtime/watchdog.sh` fails to ping the Manager Majority.
    - **Quorum Guard**: The node enters **Safety Mode**.
2. **Mechanical Action**:
    - *Containers*: Non-essential services are paused to prevent stale data writes.
    - *Truth*: Local Git is locked. `fluid state sync` is blocked.
3. **Re-Entry**:
    - Upon tunnel recovery, the node triggers `scripts/runtime/swarm.sh --rejoin`.

---

```ascii
[MESH CONNECTED]
Node 1 <===(Tailscale)===> Node 2 <===(Tailscale)===> Node 3

[MESH SPLIT: NODE 2 ISOLATED]
Node 1 <===(Tailscale)===> Node 3
            (Isolated)
              Node 2 [Workloads: ON | Sync: OFF]
```
### 🧪 SCENARIO 3: LOCAL TRUTH CORRUPTION
**Situation**: Your `<PATH_ETC>/fluid/` directory is accidentally wiped or corrupted.

1. **Detection Phase**:
    - `fluid state status` reports a **Broken Truth**.
2. **Recovery Phase**:
    - The engine identifies a `portable_truth_replica` peer (e.g., your Android phone).
    - *Action*: `scripts/data/portable-truth.sh` initiates a P2P restore.
    - *Result*: The `nodes.json` and policies are restored from the peer.

```ascii
[NODE A: TRUTH BROKEN]
[!] /etc/fluid (WIPED)

[P2P RESTORE: FROM REPLICA]
Node A <---(P2P: scripts/data/portable-truth.sh)--- Node B (Android)
(Truth Restored)
```
### 🧪 SCENARIO 4: ENGINE UPDATE (ROLLING EVOLUTION)
**Situation**: A new version of the Agnostic Engine is released.

1. **Canary Verification**:
    - A node with `canary_eligible: true` pulls the update first.
    - *Action*: Runs `make test` locally on the new engine.
2. **Cluster Propagation**:
    - Upon success, the Canary pushes a `version_marker` to the Truth.
3. **Automatic Follow & Pinning**:
    - *Action*: Nodes run `scripts/lifecycle/update.sh` to match the `engine_version` defined in `fabric/policies/engine.json`.
4. **Emergency Rollback**:
    - If `make test` fails after update, the node restores the previous `/opt/fluid` from the local `data/cache/`.
    - *Audit*: Failure is reported to the Authority via the **Monitoring Loop**.

---
### 🧪 SCENARIO 5: INTENTIONAL DISCONNECTION (RETIRE)
**Situation**: You want to permanently remove a node from the mesh.

1. **Transfer Phase**:
    - The engine triggers `scripts/lifecycle/retire.sh`.
    - *Action*: The node transfers its active locks to a peer and pulls a final sync.
2. **Evacuation Phase**:
    - Workloads are migrated to other nodes via Docker Swarm `node drain`.
3. **Purge Phase**:
    - `purge.sh` wipes `/opt/fluid` and `/etc/fluid`. The node is officially removed from `fabric/hosts.json`.
### 🧪 SCENARIO 6: MANUAL AUTHORITY REBUILD
**Situation**: Quorum is lost, and auto-promotion fails (e.g., all high-weight nodes are dead).

1. **Escalation Phase**:
    - You select a healthy node (even a Low Weight one).
    - *Action*: Run `fluid node promote --force`.
2. **Reconstruction Phase**:
    - `scripts/lifecycle/rebuild-authority.sh` is triggered.
    - *Engine Action*: The node forces itself as the new Swarm Manager and re-anchors the Truth.
3. **Collective Result**:
    - The mesh is "re-born" from this node. Other surviving nodes follow the new authority.
### 🧪 SCENARIO 7: AUTHORITY CONFLICT (SPLIT-BRAIN WIN)
**Situation**: Two nodes claim Authority after a network partition re-joins.

1. **Conflict Phase**:
    - Both nodes detect another "Active Authority".
2. **Resolution Phase**:
    - The engine triggers the **Consensus Protocol** in `scripts/runtime/swarm.sh`.
    - *Action*: Comparing `authority_weight` and `cluster-state.json` timestamps.
3. **Outcome**:
    - The node with the **Highest Weight** (e.g., Debian 100 > Mac 10) wins.
    - The loser node demotes itself automatically via `scripts/lifecycle/demote.sh`.
### 🧪 SCENARIO 8: DOUBLE FAILURE (MANAGER 1 & 2 DOWN)
**Situation**: Two out of three managers are permanently lost.

1. **State Phase**:
    - Node 3 (Survivor) loses Swarm quorum. Workloads enter a "Frozen State".
2. **Authority Recovery Phase**:
    - You run `fluid node promote --force --authority-only`.
    - *Engine Action*: Node 3 bypasses the `authority_size: 3` rule using the `minimum_authority_size: 1` override.
3. **Outcome**:
    - Node 3 re-anchors the Truth and allows the mesh to accept new nodes to rebuild the 3-node quorum.
### 🧪 SCENARIO 9: CUSTOM PROFILE EXTENSION
**Situation**: You add a new node with a specialized GPU for Ollama.

1. **Definition Phase**:
    - You create `fabric/profiles/debian-gpu.json`.
    - *Action*: `extends: "debian"`, `labels: { "fluid.compute.gpu": "true" }`.
2. **Join Phase**:
    - `fluid join --profile debian-gpu`.
3. **Mechanical Impact**:
    - The engine automatically applies the GPU label.
    - *Result*: The Ollama service (restricted via blueprint) only deploys on this node.
### 🧪 SCENARIO 10: LOG FLOOD (DISK SATURATION)
**Situation**: A misconfigured service generates 10GB of logs in 5 minutes.

1. **Detection Phase**:
    - `scripts/runtime/watchdog.sh` detects `/var/log/` exceeding 80%.
    - **Mechanical Trigger**: The engine sends a `SIGTERM` to the offending container.
2. **Mitigation Phase**:
    - *Action*: `scripts/runtime/cleanup.sh --force-truncate`.
    - **Mechanical Rule**: Log files are truncated to 100MB immediately.
3. **Prevention Phase**:
    - The engine updates the service blueprint with a `max-size: 10m` logging driver constraint.

### 🧪 SCENARIO 11: SWARM VERSION MISMATCH
**Situation**: A node running an outdated Docker engine (e.g., v20.10) tries to join a v24.0 cluster.

1. **Detection Phase**:
    - `scripts/lifecycle/join.sh` queries the Manager's `SWARM_PROTOCOL_VERSION`.
    - **Mechanical Refusal**: If versions are incompatible, the join process stops.
2. **Resolution Phase**:
    - *Action*: The engine triggers `scripts/platform/{{PROFILE}}/update-docker.sh`.
3. **Outcome**:
    - The node is updated to the mesh's baseline before being allowed to join the fabric.

### 🧪 SCENARIO 12: IDENTITY HIJACKING PREVENTION
**Situation**: A malicious node tries to join using an existing `NODE_ID`.

1. **Detection Phase**:
    - `scripts/lib/auth.sh` compares the node's current **Tailscale Fingerprint** against the one stored in `fabric/hosts.json`.
2. **Mechanical Rejection**:
    - If fingerprints differ, the Manager rejects the `join` and triggers a **Security Alert**.
3. **Quarantine Phase**:
    - *Action*: The IP of the malicious node is automatically added to the `fabric/policies/blacklist.json`.

### 🧪 SCENARIO 13: POWER-AWARE LIFECYCLE (UPS/BATTERY)
**Situation**: A node (e.g., your Homelab server) switches to UPS battery during a blackout.

1. **Detection Phase**:
    - `scripts/platform/linux/power-audit.sh` monitors `NUT` or `sysfs`.
    - **Mechanical Trigger**: If battery < 20%, the node enters **Survivor Mode**.
2. **Load Shedding Phase**:
    - *Action*: Non-essential workloads (AI, Backups) are stopped.
    - *Truth*: The node sets itself to `unreachable` in the Swarm to prevent new tasks.
3. **Shutdown Phase**:
    - At 5% battery, `fluid node retire --temporary` is called to sync the final state before graceful power off.

### 🧪 SCENARIO 14: REGISTRY POISONING DETECTION
**Situation**: A hacker compromises your registry and overwrites an image with the same tag but different code.

1. **Detection Phase**:
    - `scripts/lib/registry.sh` performs a `docker manifest inspect` before every pull.
    - **Mechanical Check**: Comparing the fetched **SHA-256 Digest** against the one pinned in the `fabric/policies/registry.json`.
2. **Rejection Phase**:
    - If digests differ, the node refuses to pull and locks the service.
3. **Recovery Phase**:
    - *Action*: The engine triggers a rollback to the previous known-good digest from the Truth history.

### 🧪 SCENARIO 15: IP ADDRESS CONFLICT (ARP SPOOF)
**Situation**: A rogue device on the local physical network tries to claim a node's IP.

1. **Detection Phase**:
    - `scripts/lib/net.sh` runs a background ARP audit.
    - **Mechanical Verification**: If the Local IP's MAC address changes without a signed commit, the node enters **Quarantine**.
2. **Isolation Phase**:
    - *Action*: The node drops its physical interface and switches to **Tailscale-Only** mode (forcing all traffic through the encrypted tunnel).
3. **Resolution**:
    - The Pilot is notified to investigate the local network layer.

### 🧪 SCENARIO 16: UPS COMMUNICATION FAILURE
**Situation**: The USB cable connecting the UPS to the node is unplugged.

1. **Detection Phase**:
    - `scripts/platform/linux/power-audit.sh` reports `COMM_FAILURE`.
2. **Failsafe Phase**:
    - **Mechanical Rule**: The engine assumes a power loss and enters **Failsafe Mode**.
    - *Action*: All CPU-intensive background tasks are suspended to preserve current battery (if any).
3. **Resolution**:
    - The engine waits for 300s before attempting a graceful shutdown if communication is not restored.

### 🧪 SCENARIO 17: FUSE MOUNT FAILURE (GHOST VOLUME)
**Situation**: An Rclone/Nextcloud mount hangs, blocking all I/O to a service.

1. **Detection Phase**:
    - `scripts/data/mount-audit.sh` detects a "Transport endpoint is not connected" error.
2. **Mechanical Recovery**:
    - *Action*: `umount -l <PATH_VAR>/fluid/storage/{{SERVICE}}`.
    - **Re-Mount Phase**: The engine triggers `scripts/data/portable-truth.sh --remount`.
3. **Service Impact**:
    - The affected container is restarted to refresh its file descriptors.

### 🧪 SCENARIO 18: GID/UID MISMATCH (IDENTITY CONFLICT)
**Situation**: A container expects UID 1000 (Debian) but the host volume is owned by UID 100 (Android/Termux).

1. **Detection Phase**:
    - `scripts/runtime/permission-shim.sh` detects a "Permission Denied" on a volume mount.
2. **Mechanical Action**:
    - **Remapping Phase**: The engine injects a `user: "${UID}:${GID}"` override into the rendered blueprint.
3. **Outcome**:
    - *Action*: `chown -R` is only called if the `fabric/policies/storage.json` explicitly authorizes "In-Place Ownership Fix".

---

## 🔍 PHASE 5: THE VIGILANCE (AUDIT LOOP)
Once active, Fluid enters a cycle of continuous self-audit to ensure the Sovereignty remains intact.

### 🛡️ State Guard Mechanics:
- **Continuous Audit**: `scripts/runtime/continuity.sh` runs every hour.
- **Authority Marker**: The current Leader writes an `authority_marker` in the Truth.
- **Drift Detection**: If a node's local files differ from the Truth without a lock, it is automatically corrected.
- **Recovery Shell**: In case of total failure, `continuity.sh` spawns an emergency shell to allow manual Truth reconstruction.
### 🧹 Cleanup Loop Mechanics:
- **Image Purge**: `scripts/runtime/cleanup.sh` removes dangling Docker images weekly.
- **Render Purge**: Old rendered blueprints in `render/stacks/` are rotated after 10 versions.
- **State Rotation**: Logs in `<PATH_VAR>/fluid/logs/` are compressed and archived in `render/backups/`.
- **Policy**: Governed by `fabric/policies/cleanup.json`.

### 🔄 Sync Conflict Resolution:
- **Authority Priority**: The active Authority node always wins a conflict during push.
- **Worker Pull**: Workers use `git reset --hard origin/main` to ensure their local Truth matches the Cloud precisely.
- **Manual Intervention**: If a conflict occurs on the Authority, the sync service stops and triggers an **Alert**.
- *Tool*: `scripts/runtime/sync-safety.sh` audits the Git tree before every operation.

### 🏗️ FHS Integrity Audit:
- **Baseline Verification**:
    - *Tool*: `scripts/lib/fhs-audit.sh`.
    - *Action*: Comparing the local directory tree against the `fabric/manifest.json` source of truth.
- **Unauthorized File Detection**:
    - If an unknown file is detected in `/opt/fluid/`, it is automatically moved to `render/quarantine/`.
- **Permission Enforcement**:
    - Enforcing `755` for scripts and `644` for templates across the entire engine.
### ⚙️ THE GIT SYNC ENGINE:
- **Atomic Commits**:
    - *Action*: `fluid state sync` stages all changes in `/etc/fluid`.
    - **Mechanical Rule**: Commits are only created if `git status` reports a non-zero change.
- **Push/Pull Loop**:
    - **Workers**: 1-minute poll (Pull only).
    - **Authority**: Event-driven (Push on Change + 5-minute Pulse).
- **Credential Handling**:
    - *Action*: Secrets from `fluid.env` are injected into `GIT_ASKPASS`.
### 🛑 SYNC FAILURE RUNBOOK:
If the Cloud Truth becomes unreachable, Fluid activates its local P2P mesh.

- **Git Provider Outage (GitHub/GitLab Down)**:
    - *Detection*: `scripts/runtime/sync.sh` reports a `remote: error`.
    - **P2P Fallback**: `fluid state sync --from-peer={{PEER_IP}}`.
    - *Action*: The node pulls the latest Truth commit directly from an Authority peer via Tailscale SSH.
- **API Rate Limit**:
    - *Action*: Sync pulse is automatically slowed down to 15 minutes until the limit reset.

---

## 📊 PHASE 6: THE OBSERVABILITY (MONITORING LOOP)
Fluid tracks its own health and the performance of the mesh through a distributed logging matrix.

### 📈 Monitoring Hooks:
- **Local Logs**: Engine actions are logged in `<PATH_VAR>/fluid/logs/engine.log`.
- **Service Logs**: `scripts/runtime/logs.sh` aggregates Docker service stderr/stdout.
- **Healthchecks**: Every service blueprint in `templates/project/` must define a healthcheck command.
- **Alerting**: If a critical service fails, `scripts/runtime/continuity.sh` sends a notification (e.g., via Telegram bot).

### 📂 Distributed Log Matrix:
- **Authority Aggregation**:
    - *Action*: `scripts/runtime/logs.sh` pulls logs from workers using `tailscale ssh`.
    - **Buffer Phase**: Logs are stored in `<PATH_VAR>/fluid/logs/mesh/`.
- **Retention Policy**:
    - *Action*: `scripts/runtime/cleanup.sh` rotates the mesh logs after 30 days.
- **Searchability**:
    - *Tool*: `fluid logs search --service=nextcloud` queries the aggregated buffer.

### 📦 Truth Backup Loop:
- **Archive**: `scripts/data/portable-truth.sh` zips the entire `/etc/fluid` folder daily.
- **Encryption**: Archives are AES-256 encrypted using the `TRUTH_KEY` from `fluid.env`.
- **Rotation**: Keeping the last 7 daily and 4 weekly archives in `render/backups/`.
- **Offsite**: The Authority pushes the encrypted zip to the Cloud Provider as a **Release Asset**.

---

## 🌋 PHASE 7: THE HARDWARE DISASTER MATRIX
Fluid is aware of the physical limits of its host. When hardware fails, the engine retracts to protect the Truth.

### 📉 Physical Failure Scenarios:

1. **CPU Thermal Throttling (95°C+)**:
    - *Detection*: `scripts/platform/linux/temp.sh` monitors `/sys/class/thermal/`.
    - *Action*: The engine triggers `fluid node pause`.
    - *Impact*: New workloads are refused; active ones are migrated if another node is available.
2. **RAM OOM (Out of Memory)**:
    - *Detection*: Kernel `dmesg` audit via `scripts/runtime/watchdog.sh`.
    - *Action*: Automatic restart of the failing service with a 20% lower memory reservation.
3. **Disk Exhaustion (90%+)**:
    - *Action*: `fluid state cleanup` is forced. If it fails, the node demotes itself to `Observer` to stop logs from growing.

---

## 🌐 PHASE 7.1: THE NETWORK DISASTER MATRIX
Network instability is the silent killer of distributed systems. Fluid uses active probing to detect and mitigate degradation.

### 📡 Network Failure Scenarios:

1. **High Latency (>500ms)**:
    - *Detection*: `scripts/runtime/watchdog.sh` probes the Manager every 10s.
    - *Action*: The node enters **Congestion Mode**.
    - *Impact*: Heavy sync operations (Truth Push/Pull) are delayed to prioritize heartbeat traffic.
2. **MTU Mismatch (Fragmentation)**:
    - *Detection*: `scripts/platform/linux/net-audit.sh` checks Tailscale MTU (default 1280).
    - *Action*: Automatic adjustment of Docker Swarm MTU to match the underlay.
3. **Partial Partition (Zombie State)**:
    - *Action*: If the node can see the cloud but not peers, it force-refreshes its Tailscale keys via `tailscale up --force-reauth`.

---

## 💾 PHASE 7.2: THE STORAGE DISASTER MATRIX
Data is the soul of Fluid. If the storage layer hangs, the engine intervenes to prevent corruption.

### 🗄️ Storage Failure Scenarios:

1. **FUSE Mount Hang (Nextcloud)**:
    - *Detection*: `scripts/data/check-mount.sh` detects I/O Wait > 5s.
    - *Action*: `umount -l /var/lib/fluid/storage/{{SERVICE}}` (Lazy Unmount).
    - *Recovery*: The service is rescheduled on a node with healthy Local Storage.
2. **Ghost Volume (Orphaned state)**:
    - *Action*: `fluid storage cleanup --orphans` identifies volumes without active containers.
3. **Database Consistency Failure**:
    - *Action*: `scripts/data/db-audit.sh` runs a `VACUUM` or `integrity_check` before every hourly backup.
### 🔐 VAULT SECRET RECOVERY:
If the RAM-based Vault fails to inject secrets, apply this sovereign override:

- **Token Recovery**:
    - *Action*: `scripts/runtime/vault.sh --force-refresh`.
- **Emergency Unseal**:
    - *Requirement*: The GPG Master Key must be available on the node.
    - *Action*: `scripts/runtime/vault-recovery.sh` decrypts the `fluid.env.gpg` backup and re-initializes the in-memory store.

---

## 🗺️ PHASE 7.3: THE DNS DISASTER MATRIX
If name resolution fails, the mesh goes blind. Fluid implements a "Hardcoded Fallback" for critical nodes.

### 🧭 DNS Failure Scenarios:

1. **MagicDNS Outage (Tailscale)**:
    - *Detection*: `scripts/runtime/dns-audit.sh` fails to resolve `authority.fluid.ts.net`.
    - **Mechanical Fallback**:
        - `scripts/runtime/dns-fallback.sh` injects the `fabric/hosts.json` mapping into the node's local `/etc/hosts`.
2. **Search Domain Mismatch**:
    - *Action*: Automatic reconstruction of `/etc/resolv.conf` to prioritize the Tailscale interface.

---

## ⌛ PHASE 7.4: THE TIME DRIFT MATRIX
Clocks must be synced for TLS and Raft consensus. Fluid audits temporal drift.

### ⏰ Time Failure Scenarios:

1. **NTP Desync (>30s)**:
    - *Detection*: `scripts/runtime/time-audit.sh` compares local time against a trusted peer.
    - **Mechanical Fix**:
        - `chronyc -a makestep` is triggered.
        - *Fallback*: Correcting time via HTTP `Date` headers if NTP ports are blocked.
2. **TLS Validation Error**:
    - *Action*: If `git push` fails due to clock skew, the engine pauses workloads until time is corrected.

---

## ⚡ PHASE 7.5: THE HARDWARE ACCELERATION DISASTER MATRIX
Compute-heavy workloads (Ollama/Stable Diffusion) rely on GPU/NPU. Fluid audits driver health.

### 🎮 Acceleration Failure Scenarios:

1. **Driver Missing/Incompatible**:
    - *Detection*: `scripts/runtime/gpu-audit.sh` fails to run `nvidia-smi` or `rocminfo`.
    - **Mechanical Fallback**:
        - The engine re-renders the blueprint with the `device: cpu` override.
2. **Library Mismatch (CUDA/ROCm)**:
    - *Action*: If the container exits with "Shared library not found", Fluid pins the service to a "Legacy Driver" profile.

---

## 🐳 PHASE 7.6: THE DOCKER STACK DISASTER MATRIX
Containers are the lifeblood of Fluid. Their failure must be handled mechanically.

### 📦 Container Failure Scenarios:

1. **Image Pull Backoff**:
    - *Detection*: `docker service ps` reports "No such image".
    - **Mechanical Fix**:
        - `scripts/lib/registry.sh --force-refresh` triggers a re-authentication with the registry.
2. **CrashLoopBackOff**:
    - *Detection*: Service restarts > 5 times in 10 minutes.
    - **Mechanical Action**:
        - The engine triggers an automatic `docker stack rollback`.
        - *Audit*: The service is pinned to the last stable version in `render/stacks/`.

---

## 🌐 PHASE 7.7: THE NETWORK STACK DISASTER MATRIX
The Tailscale mesh is the backbone. High latency or MTU issues can paralyze the cluster.

### 🔌 Network Failure Scenarios:

1. **MTU Mismatch (Fragmentation)**:
    - *Detection*: `scripts/runtime/net-audit.sh` detects packet loss on large payloads.
    - **Mechanical Fix**:
        - `tailscale up --mtu=1280`. The engine forces a smaller MTU to ensure traversal through restrictive ISPs.
2. **High DERP Latency (>500ms)**:
    - *Detection*: `tailscale status` reports relay usage with extreme lag.
    - **Mechanical Action**:
        - The engine triggers `scripts/runtime/net-optimize.sh` to attempt a Direct P2P connection via UPnP/NAT-PMP.

---

## 🗳️ PHASE 7.8: THE RAFT QUORUM DISASTER MATRIX
Docker Swarm managers use Raft for consensus. If the log diverges, the cluster dies.

### 🗳️ Consensus Failure Scenarios:

1. **Leader Election Loop**:
    - *Detection*: `docker node ls` shows constant status changes for managers.
    - **Mechanical Fix**:
        - `scripts/runtime/swarm-audit.sh` identifies the node with the most advanced Raft index and promotes it.
2. **Raft Log Lag (>1000 entries)**:
    - *Detection*: `docker info` reports out-of-sync manager state.
    - **Mechanical Action**:
        - The lagging node is removed and re-added to trigger a full snapshot sync.

---

## 🔏 PHASE 7.9: THE GPG CRYPTOGRAPHIC DISASTER MATRIX
Fluid uses GPG to sign the Truth and encrypt the Vault. Key failure is critical.

### 🔐 Security Failure Scenarios:

1. **Subkey Expired**:
    - *Detection*: `git verify-commit` returns `[EXPIRED]`.
    - **Mechanical Fix**:
        - `scripts/lib/gpg-audit.sh` triggers an automatic renewal if the Master Key is available in the offline vault.
2. **Decryption Error (Vault)**:
    - *Detection*: `scripts/runtime/vault.sh` fails to decrypt `fluid.env.gpg`.
    - **Mechanical Action**:
        - The engine triggers a "Manual Unseal" request to the Pilot.

---

## 🗄️ PHASE 7.10: THE STORAGE STACK DISASTER MATRIX
Storage is the persistent soul of services. Disk failure is the ultimate threat.

### 💾 Drive Failure Scenarios:

1. **Disk Read-Only (Hardware Error)**:
    - *Detection*: `touch /var/lib/fluid/state/write-test` fails.
    - **Mechanical Fix**:
        - The engine triggers `fluid node drain` and marks the host as **Retired**.
2. **High I/O Wait (>50%)**:
    - *Detection*: `scripts/data/storage-audit.sh` monitors `iostat`.
    - **Mechanical Action**:
        - The engine pauses non-critical background jobs (e.g., QMD Indexing) to free the IOPS for live services.

---

## 🔑 PHASE 7.11: THE SECRET SEQUESTRATION DISASTER MATRIX
If the core secrets are leaked, the entire mesh must be re-keyed.

### 🔓 Compromise Scenarios:

1. **PAT/Token Leakage**:
    - *Action*: Revoke the token at the Cloud Provider.
    - **Mechanical Fix**:
        - Update `fluid.env` and trigger `scripts/runtime/rekey.sh`.
2. **GPG Master Key Compromise**:
    - *Detection*: Manual report or suspicious Truth commits.
    - **Mechanical Action**:
        - **Nuclear Option**: The engine triggers a full mesh teardown and rebuild with a new Master GPG identity.

---

## ⚰️ PHASE 7.12: THE DECOMMISSIONING DISASTER MATRIX
A node that refuses to "die" gracefully is a security risk.

### 🧟 Ghost Node Scenarios:

1. **Shred Failure (Hardware Lock)**:
    - *Detection*: `scripts/lifecycle/exit.sh` returns a non-zero code.
    - **Mechanical Fix**:
        - The engine triggers an immediate **Physical Wipe** request to the Pilot.
2. **Ghost Identity (Cloud Truth Mismatch)**:
    - *Detection*: `fabric/hosts.json` still lists a node that has locally exited.
    - **Mechanical Action**:
        - The Authority runs `fluid node purge --force` to clean the Truth.

---

## ⚖️ PHASE 7.13: THE AUDIT FAILURE DISASTER MATRIX
When the self-audit detects a violation of the Sovereign Bible.

### 🚩 Compliance Failure Scenarios:

1. **FHS Integrity Breach**:
    - *Detection*: Unauthorized files found in `/opt/fluid/`.
    - **Mechanical Fix**:
        - The engine triggers an automatic `git checkout -- .` to restore the immutable brain.
2. **Signature Drift**:
    - *Detection*: Commits found without GPG verification.
    - **Mechanical Action**:
        - **Lockdown Mode**: The node refuses to sync until the Pilot verifies the history.

---

## 🔧 PHASE 7.14: THE MAINTENANCE DISASTER MATRIX
When the mechanical renewal of the host OS or engine fails.

### 🛠️ Maintenance Failure Scenarios:

1. **Host Patch Hang**:
    - *Detection*: `scripts/lifecycle/host-patch.sh` exceeds its `MAX_PATCH_TIME` (default 1h).
    - **Mechanical Fix**:
        - The engine kills the `apt/dnf` process and restores the `REBOOT_LOCK` to the Authority.
2. **Infinite Reboot Loop**:
    - *Detection*: Authority detects > 3 reboots in 30 minutes for a node.
    - **Mechanical Action**:
        - The node is set to `Paused` to prevent cluster disruption.

---

## 🔐 PHASE 7.15: THE SECRET SEQUESTRATION DISASTER MATRIX
The RAM-only secret storage must be protected from memory exhaustion or drift.

### 🔑 Vault Failure Scenarios:

1. **Vault Memory Leak**:
    - *Detection*: `tmpfs` usage for `/run/fluid/vault/` exceeds 512MB.
    - **Mechanical Fix**:
        - `scripts/runtime/vault.sh --flush-and-reload`.
2. **Rotation Out-of-Sync**:
    - *Detection*: Service fails to load new secrets after a rotation.
    - **Mechanical Action**:
        - The engine triggers a `docker service update --force` to re-inject the secrets from the Authority.

---

## 👨‍✈️ PHASE 7.16: THE PILOT ERROR DISASTER MATRIX
Even the sovereign Pilot can make mistakes. Fluid provides a "Safety Net".

### ⚠️ Human Error Scenarios:

1. **Self-Lockout (RBAC Error)**:
    - *Situation*: You accidentally remove your own GPG key from the `admin` group.
    - **Mechanical Recovery**:
        - `scripts/lib/auth-recovery.sh` (Local only).
        - *Action*: Using the GPG Master Key locally to re-inject the Pilot's identity into the Truth.
2. **Accidental Purge**:
    - *Action*: `fluid project purge` on the wrong stack.
    - **Mechanical Restore**:
        - Use the `render/stacks/` history to re-deploy.

---

## 🐤 PHASE 7.17: THE CANARY ERROR DISASTER MATRIX
When the Canary node fails to validate a safe update.

### 🐣 Canary Failure Scenarios:

1. **False Positive (Test Leak)**:
    - *Detection*: `make test` passes but the service crashes in production.
    - **Mechanical Action**:
        - **Blacklist**: The version is blacklisted in `fabric/policies/engine.json`.
2. **Canary Hang**:
    - *Detection*: Authority detects that the Canary has been "Updating" for > 1h.
    - **Mechanical Fix**:
        - The Authority rotates the Canary role to a different manager peer.

---

## 🏛️ PHASE 7.18: THE GOVERNANCE QUORUM DISASTER MATRIX
Governance policies define who controls the Truth. A drift here means loss of control.

### 🏛️ Governance Failure Scenarios:

1. **Policy Drift**:
    - *Detection*: `fabric/policies/` differ across nodes without a signed commit.
    - **Mechanical Fix**:
        - `scripts/lib/governance-audit.sh` forces a reset to the version signed by the Master GPG Key.
2. **Consensus Deadlock**:
    - *Detection*: No manager can agree on a new Authority.
    - **Mechanical Action**:
        - The engine triggers an "Authority Auction" based on the `authority_eligible` flags.

---

## 🔑 PHASE 7.19: THE SECRET DISTRIBUTION DISASTER MATRIX
How Fluid ensures that secrets only reach authorized and healthy nodes.

### 🔐 Distribution Failure Scenarios:

1. **Compromised Node Blacklist Error**:
    - *Detection*: A node flagged as `Retired` still receives secret updates.
    - **Mechanical Fix**:
        - `scripts/runtime/secret-audit.sh` wipes the Authority's memory of that node's public key.
2. **Token Revocation Lag**:
    - *Detection*: A revoked PAT still allows `sync`.
    - **Mechanical Action**:
        - The engine triggers a "Cloud Emergency Purge" via the Provider's API.

---

## ⚓ PHASE 7.20: THE LIFECYCLE HOOK DISASTER MATRIX
Hooks connect the engine to the services. A broken hook can block the mesh.

### ⚓ Hook Failure Scenarios:

1. **Pre-Deploy Hook Hang**:
    - *Detection*: `scripts/lifecycle/project.sh` exceeds 60s during a `pre-deploy` task.
    - **Mechanical Fix**:
        - The engine kills the hook and marks the stack as **Failed**.
2. **Post-Purge Cleanup Failure**:
    - *Detection*: Orphaned files remain in `/var/lib/fluid/storage/` after a purge.
    - **Mechanical Action**:
        - `scripts/lifecycle/hook-audit.sh` schedules a "Deep Scrub" on the next maintenance cycle.

---

## 🗜️ PHASE 7.21: THE SHIM DISASTER MATRIX
Shims adapt Fluid to the host OS. A broken shim means loss of "Senses".

### 🗜️ Shim Failure Scenarios:

1. **Command Not Found (Broken Dependency)**:
    - *Detection*: `scripts/platform/{{PROFILE}}/shim.sh` fails to find `tailscale` or `docker`.
    - **Mechanical Fix**:
        - The engine triggers `scripts/lifecycle/check-os.sh` to re-verify dependencies.
2. **Profile Mismatch**:
    - *Detection*: A node identified as `debian` is running on `fedora`.
    - **Mechanical Action**:
        - The engine forces a profile re-discovery.

---

## 🏗️ PHASE 7.22: THE REGISTRY DISASTER MATRIX
The image registry (GHCR/DockerHub) is the source of all binaries.

### 📦 Registry Failure Scenarios:

1. **Authentication Error (PAT Expired)**:
    - *Detection*: `docker pull` returns `unauthorized`.
    - **Mechanical Fix**:
        - `scripts/lib/registry-audit.sh` triggers a re-login using the Vault's secondary credentials.
2. **Quota Exceeded (Pull Limit)**:
    - *Detection*: HTTP 429 Error.
    - **Mechanical Action**:
        - The engine switches to the **Registry Proxy** (if defined in `fabric/policies/registry.json`).

---

## 📐 PHASE 7.23: THE BLUEPRINT DISASTER MATRIX
The blueprint is the construction model. A flaw here leads to an invalid stack.

### 📐 Blueprint Failure Scenarios:

1. **Syntax Error (YAML/TOML)**:
    - *Detection*: `docker stack deploy` fails with a "parsing error".
    - **Mechanical Fix**:
        - `scripts/runtime/render-audit.sh` verifies the template syntax before deployment.
2. **Variable Injection Failure**:
    - *Detection*: Rendered stack contains empty `{{VAR}}`.
    - **Mechanical Action**:
        - The engine refuses to deploy and triggers a `render --debug` report.

---

## 🔒 PHASE 7.24: THE SYNC-LOCK DISASTER MATRIX
The sync-lock prevents Truth corruption during concurrent updates.

### 🔒 Lock Failure Scenarios:

1. **Stale Lock (Dead Authority)**:
    - *Detection*: A `sync.lock` file exists in the Truth but the owning node is offline.
    - **Mechanical Fix**:
        - `scripts/runtime/sync-audit.sh` checks the node health and auto-deletes the lock after 10 minutes of inactivity.
2. **Concurrent Push Collision**:
    - *Detection*: `git push` fails with a "non-fast-forward" error.
    - **Mechanical Action**:
        - The Authority node triggers a `git pull --rebase` and re-applies the policy changes.

---

## 🖥️ PHASE 7.25: THE PVE-VM DISASTER MATRIX
When a Fluid node is hosted as a VM on Proxmox, the hypervisor layer can fail.

### 🖥️ VM Failure Scenarios:

1. **VM Freeze (Kernel Panic)**:
    - *Detection*: Authority detects a persistent "Offline" state for the PVE-VM node.
    - **Mechanical Fix**:
        - `scripts/platform/pve/vm-audit.sh` (running on PVE host) triggers a `qm reset {{VMID}}`.
2. **KVM Hang (I/O Block)**:
    - *Detection*: VM is up but no data flows to/from the virtual disk.
    - **Mechanical Action**:
        - The engine triggers a "Hard Reset" via the Proxmox API.

---

## 📱 PHASE 7.26: THE ANDROID-TERMUX DISASTER MATRIX
When a Fluid node runs on an Android device via Termux, the OS can kill the process.

### 📱 Mobile Failure Scenarios:

1. **WakeLock Loss (Battery Optimization)**:
    - *Detection*: `scripts/platform/android/termux-audit.sh` detects that CPU is throttled while the screen is off.
    - **Mechanical Fix**:
        - `termux-wake-lock`. The engine re-acquires the lock to prevent process suspension.
2. **Termux:Boot Hang**:
    - *Detection*: Node fails to sync after an Android reboot.
    - **Mechanical Action**:
        - The engine triggers a "Notification Intent" to prompt the user to manually start Termux.

---

## 🧭 PHASE 7.27: THE DNS STACK DISASTER MATRIX
Even with Tailscale, external resolution (e.g., for `github.com`) can be poisoned.

### 🛰️ DNS Failure Scenarios:

1. **DNS Poisoning (ISP Level)**:
    - *Detection*: `scripts/runtime/dns-audit.sh` resolves a known domain to a suspicious IP.
    - **Mechanical Fix**:
        - The engine switches the node's local resolver to **Cloudflare DoH** (DNS over HTTPS) via `cloudflared`.
2. **DNSSEC Validation Error**:
    - *Action*: If the host's `systemd-resolved` blocks valid domains, Fluid forces a fallback to the Tailscale interface's Global DNS.

---

## 🔄 PHASE 7.28: THE SYNC DISASTER MATRIX
When the mechanical synchronization of the Truth fails due to history divergence.

### 🔄 Sync Failure Scenarios:

1. **Git Merge Conflict (Manual Truth Edit)**:
    - *Detection*: `scripts/runtime/sync.sh` fails with a "conflict" error.
    - **Mechanical Fix**:
        - The engine triggers a `git reset --hard @{u}` to prioritize the Remote Truth.
2. **Truth Corruption (Broken Manifest)**:
    - *Detection*: `fabric/hosts.json` is unparsable.
    - **Mechanical Action**:
        - The node enters **Recovery Mode** and pulls the last signed stable manifest.

---

## 🆘 PHASE 8: THE EMERGENCY RUNBOOK (GOD MODE)
When all simulations fail and the mesh is in a "Deadlock", use these sovereign overrides.

### 🛠️ Emergency Commands:
- **State Reset**: `rm -rf /var/lib/fluid/state/*` (Clears local memory, preserves Truth).
- **Authority Force**: `fluid node promote --force --i-am-the-truth`.
- **Sync Purge**: `fluid state sync --clean` (Wipes local Truth and pulls a fresh copy).
- **Swarm Rebuild**: `docker swarm leave --force` followed by `scripts/runtime/swarm.sh`.
- **Emergency Shell**: `fluid debug shell` (Enters a shell with all Fluid shims sourced).
### 🛰️ FORCED QUORUM RECOVERY:
When the 3-node manager ring is broken, the cluster enters a "Read-Only" state.

- **Forced Re-Initialization**:
    - *Command*: `docker swarm init --force-new-cluster --advertise-addr {{TS_IP}}`.
    - **Mechanical Impact**: This node becomes the single-manager leader of a new Raft ring, preserving existing services.
- **Node Re-Attachment**:
    - *Action*: Surviving workers must be re-joined using the new cluster token.

### 💾 BACKUP RECOVERY RUNBOOK:
If a scheduled backup fails or is corrupted, Fluid activates the "Integrity Chain".

- **Corruption Detection**:
    - *Action*: `scripts/data/db-audit.sh` verifies the GPG signature of the `.tar.gz.gpg` archive.
- **Point-in-Time Restore**:
    - *Action*: `fluid storage restore --date={{ISO_DATE}}`.
    - **Mechanical Flow**: The engine fetches the specific version from the `render/backups/` history and re-injects it into the volume.

---

## 🏛️ SYNTHESIS: THE SOVEREIGN ANATOMY (REPO STRUCTURE)
Every folder in the `fluid` repository has a factual role in the node's lifecycle.

```ascii
fluid/
├── Makefile                <-- [The pilot center: automates tests, sync, and deploy]
├── fluid.sh                <-- [The universal binary: Entrypoint for all mesh commands]
├── install.sh              <-- [The life initiator: handles Bootstrap and Join logic]
├── fabric/                 <-- [THE INTENT: Declarative definitions of your mesh]
│   ├── hosts.json          <-- [Inventory of all nodes, their IPs, and Roles]
│   ├── profiles/           <-- [Capabilities shims: mac, android, debian]
│   └── policies/           <-- [Access matrix and security rules]
├── state/                  <-- [THE TRUTH: Mutable state of the collective]
│   ├── cluster-state.json  <-- [Session tokens and cluster-wide locks]
│   └── locks/              <-- [Distributed locks for deployment safety]
├── adapters/               <-- [THE BRIDGES: Tailscale & Storage abstractions]
├── render/                 <-- [THE OUTPUT: Generated artifacts & backups]
│   ├── backups/            <-- [Periodic Zips of the Truth & Volumes]
│   └── access/             <-- [Rendered Tailscale ACLs]
├── scripts/                <-- [THE MECHANICS: Internal business logic]
│   ├── lib/                <-- [THE HEART: Passive shared library (net, logs, auth)]
│   ├── lifecycle/          <-- [THE LIFE: Birth (Join), Growth (Update), Death (Exit)]
│   ├── platform/           <-- [THE SENSES: OS Shims (Linux, Mac, Android adapters)]
│   └── runtime/            <-- [THE HANDS: Swarm orchestration & Survival logic]
├── templates/              <-- [THE BLUEPRINTS: Models for services, systemd, and cron]
└── docs/                   <-- [THE MEMORY: Architecture, Runbooks, and Simulations]
```

---

## 🛠️ CONSTANTS REGISTER (AGNOSTIC TRUTH)

| Constant | Current Value | Role |
| :--- | :--- | :--- |
| `{{FLUID_INSTALL_URL}}` | `https://raw.githubusercontent.com/kpihx-labs/fluid/main/install.sh` | Bootstrap entry point |
| `{{FLUID_DOCS_URL}}` | `https://github.com/kpihx-labs/fluid/blob/main/docs` | Online documentation base |
| `{{FLUID_DOCS_INSTALL_URL}}` | `{{FLUID_DOCS_URL}}/requirements/install` | Prerequisite installation guide |
| `{{FLUID_STATE_REPO}}` | `kpihx-labs/kpihx-fluid` | Private repository containing your identity |

> [!TIP]
> **Future Optimization**
> By migrating to Cloudflare, `{{FLUID_INSTALL_URL}}` will become `https://fluid.kpihx-labs.com`. Only this table will need to be updated.

## 🛡️ RESPONSIBILITY SUMMARY

| Layer | Technology | Role |
| :--- | :--- | :--- |
| **Network** | **Tailscale (Mesh)** | Zero-trust P2P encrypted tunnel and unique node ID. |
| **Logic** | **Fluid Engine** | Bash-based orchestration shims and FHS management. |
| **Intent** | **Your-Fluid Truth** | Git-based declarative inventory and RBAC policies. |
| **Runtime** | **Docker Swarm** | Container orchestration, Service Mesh, and Healthchecks. |
| **Persistence** | **Portable Truth** | `scripts/data/portable-truth.sh` for P2P state backups. |

> **Sovereign Installation Experience**
> We use a short and memorable installation URL to reinforce the OS-like nature of Fluid.
> - **Action**: `curl -sSL {{FLUID_INSTALL_URL}} | bash`

---

## 🛠️ PHASE 9: THE DEEP MAINTENANCE (ROTATION)
Sovereignty requires periodic renewal of its core secrets. Fluid automates the rotation of mesh identities.

### 🔄 Rotation Cycles:

1. **Mesh Key Rotation (Tailscale)**:
    - *Action*: `tailscale up --authkey={{NEW_KEY}}`.
    - **Mechanical Trigger**: Every 180 days, the Authority generates a new Auth Key via the Tailscale API and updates `fabric/policies/network.json`.
2. **Swarm Token Rotation**:
    - *Action*: `docker swarm update --rotate-worker-token`.
    - *Impact*: The old join token is invalidated. The new token is committed to the encrypted Truth.
3. **Engine Binary Pinning**:
    - *Action*: `scripts/lib/bin-audit.sh` verifies the SHA-256 of `docker`, `tailscale`, and `git`.

### 🧬 TAILSCALE ENGINE MAINTENANCE:
The mesh underlay must be kept uniform to prevent routing desync.

- **Version Pinning**:
    - *Action*: `fabric/policies/network.json` defines the `MIN_TAILSCALE_VERSION`.
- **Mechanical Update**:
    - *Action*: If a node is below the version, `scripts/platform/{{PROFILE}}/update-tailscale.sh` is triggered.
- **Drift Warning**:
    - If version mismatch > 2 minor versions, the node is flagged as **Unstable**.

### 🐧 HOST OS MAINTENANCE (PATCHING):
Sovereignty requires the underlying OS to be patched without breaking the mesh.

- **Reboot Lock Protocol**:
    - *Action*: `scripts/lifecycle/host-patch.sh` queries the Authority for a `REBOOT_LOCK`.
    - **Mechanical Rule**: Only 1 node in the Quorum can reboot at any given time.
- **Auto-Apt Security**:
    - *Action*: `unattended-upgrades` is configured to only install Security patches.
- **Post-Reboot Health**:
    - The node is only re-admitted to the Swarm after `scripts/runtime/watchdog.sh` reports 100% health.

---

## 🔐 PHASE 10: THE SECRET SEQUESTRATION (CRYPTOGRAPHY)
Fluid doesn't just store secrets; it sequestrates them. Cryptographic keys are layered to prevent total mesh compromise.

### 🔑 Key Hierarchy Matrix:

1. **GPG Master Key (The Soul)**:
    - *Nature*: Offline-first. Generated on the First Node during Bootstrap.
    - *Mechanical Storage*: Exported to an encrypted zip in `render/backups/`.
2. **GPG Subkeys (The Hands)**:
    - *Nature*: Used for daily signing of the Truth.
    - *Action*: `scripts/lib/gpg-vault.sh` loads subkeys into `gpg-agent` in RAM.
3. **SSH Host Keys**:
    - *Action*: Unique to every node. Fingerprints are stored in `fabric/hosts.json` to prevent MITM.

---

## ⚰️ PHASE 11: THE DECOMMISSIONING (RETIREMENT)
When a node's watch ends, it must be purged to prevent identity leakage.

### 🧹 Retirement Workflow:

1. **Workload Evacuation**:
    - *Action*: `fluid node drain`. Swarm migrates services to peers.
2. **Data Sanitization**:
    - *Action*: `scripts/lifecycle/exit.sh` runs `shred` on `/var/lib/fluid/state`.
3. **Identity Purge**:
    - **Cloud**: Node is removed from `fabric/hosts.json` via a signed commit.
    - **Mesh**: `tailscale logout` followed by an API call to expire the node.

---

## ⚖️ PHASE 12: THE SOVEREIGN AUDIT (COMPLIANCE)
To trust the mesh, you must audit its adherence to the Sovereign Bible.

### 🔍 Audit Metrics:

1. **Signature Coverage**:
    - *Action*: `scripts/audit/compliance.sh` verifies that 100% of commits in `/etc/fluid` are signed.
2. **FHS Integrity Score**:
    - *Action*: Ensuring zero unauthorized files in `/opt/fluid`.
3. **Rotation Freshness**:
    - *Action*: Checking that all mesh keys are < 180 days old.

### 🔒 AUDIT LOG SEQUESTRATION:
Security logs are treated as sovereign artifacts.

- **Immutable Trail**:
    - *Action*: `scripts/audit/lockdown.sh` signs the `engine.log` every 24h.
- **P2P Replication**:
    - *Action*: Signed logs are committed to the Truth repository in a dedicated `logs/` branch.
- **Verification**:
    - *Action*: `scripts/audit/compliance.sh` verifies the chain of signatures on the audit trail.

---

## 📖 THE MECHANICAL LEXICON
To speak Fluid is to understand its sovereign FHS logic.

- **The Engine** (`/opt/fluid`): Immutable mechanical brain (Scripts/Templates).
- **The Truth** (`/etc/fluid`): Shared collective intent (Synchronized Inventory).
- **The State** (`/var/lib/fluid`): Local node memory (Locks/Tokens/Logs).
- **The Authority**: The temporary holder of the Truth lock (Active Leader).
- **The Shim**: OS-specific adapter located in `scripts/platform/`.
- **The Blueprint**: A service model in `templates/project/`.
- **The Vault**: RAM-only secret injection via `scripts/runtime/vault.sh`.
- **The Canary**: The first node to validate an engine update.
- **The Quorum**: The minimum number of managers required for consensus.
- **The Mesh**: The encrypted Tailscale overlay connecting all nodes.
