# Fluid — scenario proof (post Phase-1/2)

Proof walkthrough against code on `main` (`8e229fc`+) after fencing
`max_epoch`, soft-quorum `force-carry`, token auth, git-gated deploy, and
full-carrier pull.

Legend: **OK** = intended safe outcome with current code · **OK\*** = OK with
documented residual · **OPS** = requires operator action (not a silent auto-heal).

Code anchors: `assets/compose/fluid/server/app.py`, `scripts/p2p.py`,
`scripts/lib.sh`, `scripts/fluid.sh`.

---

## 1. Cold start — new infra

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Tailscale up; clone skill; set `FLUID_IDENTITY`; rotate `deploy.token` | Token non-empty (`expected_api_token`) |
| 2 | `fluid.sh carry fluid` → `fluid_compose_up fluid` | API :7676, HEALTHCHECK `/health` green |
| 3 | `fluid.sh carry <stack>` → `fluid_carry` → `p2p.py pull-upstream` | Loops **all** `carriers`; no remote `source=local` → `action=start` |
| 4 | `p2p.py hold` → `mesh_max_epoch` → `next_fence_epoch` → `POST /hold` | `State.hold`: `epoch > max_epoch` (or refresh); persist `held` + `max_epoch` |
| 5 | `fluid_compose_up` → `hold --status running` | Lease `running` |

**Résultat :** first carrier to succeed owns the stack. Dual cold race still possible
if two nodes start before either heartbeats (residual). Prefer sequential bootstrap.  
**Statut :** OK\*

---

## 2. Tailscale partition then heal

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Holder isolated; successors stop receiving `/signal` | Local signal `fresh=false` after TTL (`State` heartbeat age) |
| 2 | `fluid_watch` → `p2p.py watch-successor` → `confirm_orphan` | First living peer in K-window gets `action=take` |
| 3 | If `sync.auto_adopt=true` → `fluid_force_carry` | Soft quorum via `pull-upstream` (rc 10) if another still `source=local` |
| 4 | Soft path passes → `hold starting` with `mesh_max+1` → compose → `running` | New `max_epoch` persisted |
| 5 | Partition heals; old holder heartbeats `/signal` | Peers reject stale `epoch < max_epoch` (**409** `ConflictError`) |

**Résultat :** successor can take; old holder cannot overwrite with lower epoch. Old
compose may still run until operator stops it (no auto step-down).  
**Statut :** OK\*

---

## 3. Crash mid-acquire (`hold starting` → crash)

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `POST /hold` status=`starting` | Saved in `state.json`; `_bump_max_epoch` |
| 2 | Process / host dies before compose or before `running` | — |
| 3 | API restart → `_load` restores `held` + `max_epoch` | |
| 4 | `GET /leases/{stack}` / `lease_for` | If starting age > `STARTING_TTL` (180s) → expired, holder null |
| 5 | Retry `carry` / `force-carry` | New acquire with epoch `> max_epoch` |

**Résultat :** stale `starting` leases expire on lease read; stack may need manual
compose cleanup if containers up without `running`.  
**Statut :** OK\*

---

## 4. Two nodes reboot together

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Both load `held` + `max_epoch` from disk (`_load`) | Each restores own view |
| 2 | Both `push_loop` / heartbeats | Signals carry local epochs |
| 3 | Peer receives lower-epoch signal | `apply_signal` **409** if `epoch < max_epoch` |
| 4 | Later `force-carry` on loser | Soft quorum refuses if other already `source=local` (unless `FLUID_FORCE_UNSAFE=1`) |

**Résultat :** no automatic compose down of the loser. Operator runs `where` + release.  
**Statut :** OK\*

---

## 5. K changes while services run

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Edit `fluid.jsonc` `sync.successor_window_k` (or equivalent) | File mtime changes |
| 2 | Hot reload (`reload_from_disk` / deploy reload / watch) | In-process `window_k()` reads new K |
| 3 | Holder heartbeat fanout | Signals only to peers in new `successors_of(..., k)` |
| 4 | Peer that left the window | `watch-successor` → `outside_window` / `noop`; no auto take |
| 5 | Peer that entered the window | Eligible for orphan take after TTL + confirm |

**Résultat :** no grace period; brief orphan noise possible while signals catch up.  
**Statut :** OK\*

---

## 6. Carriers list changed while stack running

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Edit `stacks.jsonc` `carriers`; `POST /reload` (token required) | New list live in `STATE.stacks` |
| 2 | Old holder may be off-list but still in `held` | Containers keep running; lease unchanged |
| 3 | `pull-upstream` / `watch-successor` use new carriers only | Off-list peers not probed; may not adopt |
| 4 | Operator | `migrate` or `force-release` + carry on a listed carrier |

**Résultat :** not auto. Mis-edit of carriers without migrate leaves a “ghost” holder.  
**Statut :** OPS

---

## 7. Syncthing before holder ready

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `continuous apply` / timer without lease `running` | May `mkdir` empty `data_path`; self as sendonly |
| 2 | `build_config_xml` with empty/wrong `holder_of` | Wrong folder type risk |
| 3 | Real holder later carries | Must re-apply continuous; conflict if dual sendonly |

**Résultat :** continuous is **not** gated on lease=`running`. Operator: apply only after carry.  
**Statut :** OPS

---

## 8. Token misconfigured

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Missing/wrong `X-Fluid-Token` on POST | `require_mutation_auth` / `check_token` → **401** |
| 2 | Endpoints covered | `/hold`, `/release`, `/signal`, `/sync`, `/reload`, `/deploy` |
| 3 | Empty token in config / env | `check_token` false — all mutations refused |
| 4 | Divergent tokens across peers | Heartbeat fanout fails; mesh silent |

**Résultat :** fail-closed on auth. Rotate sample token out of repo defaults.  
**Statut :** OK

---

## 9. Clock jump (NTP)

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Wall clock jumps forward | Signal / starting age uses wall `time.time()` → may look stale |
| 2 | `watch-successor` + `confirm_orphan` | Possible false orphan → `action=take` |
| 3 | If `auto_adopt` → `force-carry` | Soft quorum may still block if another `source=local` reachable |
| 4 | Epoch fencing | Stale lower epoch still **409**; fencing independent of clock |

**Résultat :** epoch fencing holds; TTL ages are wall-clock — keep NTP healthy.  
**Statut :** OK\*

---

## 10. Orphan Docker volume after force-release

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `fluid_force_release` → compose down + `release --force` | Lease cleared; Docker volumes typically kept |
| 2 | Later carry on another node | Fresh named volumes unless bind/`data_path` shared |
| 3 | Continuous / snapshot data | Under `data_path` / snapshot dirs — not deleted by release |

**Résultat :** data not auto-deleted (safe). Operator manages volumes.  
**Statut :** OK (intentional)

---

## 11. Auto deploy during manual migrate

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `fluid_migrate` → `remote-release` then `FLUID_FORCE_UNSAFE=1 fluid_force_carry` | Intentional takeover |
| 2 | Concurrent `POST /deploy` on a peer | Needs valid token + `auto_enabled`; `run_git_sync` then optional carry |
| 3 | Deploy peer `force-carry` / carry path | Soft quorum sees migrate node `source=local` → skip (rc 10) |
| 4 | Deploy with git fail | Carry skipped entirely (`git_sync_failed`) |

**Résultat :** reduced dual-writer risk; no global migrate lock.  
**Statut :** OK\*

---

## 12. Node returns after 3 hours

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Stale node loads old `held` / low epoch from disk | — |
| 2 | Pushes `/signal` with old epoch | Peers **409** if `epoch < max_epoch` |
| 3 | Tries `POST /hold` with old/low epoch | **409** unless same-holder refresh at **current** held epoch |
| 4 | Operator path | `force-release` locally, then follow current holder / migrate |

**Résultat :** cannot overwrite newer fencing generation.  
**Statut :** OK

---

## 13. Disk full on successor during snapshot

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `snapshot-push.sh` writes `$ts.partial/` | Staging dir |
| 2 | rsync fails (ENOSPC) | `failed=1`, partial **not** renamed to complete |
| 3 | Exit non-zero | No false COMPLETE marker |

**Résultat :** incomplete snapshots stay `.partial`.  
**Statut :** OK

---

## 14. Git pull fails mid-deploy

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `POST /deploy` → `handle_deploy` → `run_git_sync` fails | Log `REFUSED carry` |
| 2 | `reload_from_disk` still runs | Config mtime reload + successor notify |
| 3 | Carry branch | **Skipped**; `carry.skipped`, `error=git_sync_failed`, `ok=false` |

**Résultat :** no force-carry on stale code.  
**Statut :** OK

---

## 15. Fluid container restart loop

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Compose `restart: unless-stopped` + HEALTHCHECK `GET /health` | Unhealthy visible in `docker ps` |
| 2 | Bad JSONC mount / crash in `main` | Process exits; Docker backoff restart |
| 3 | State volume mount | `held` / `max_epoch` survive across restarts (`_load`) |
| 4 | After fix | API green; leases restored; stacks still need separate carry if down |

**Résultat :** loop diagnosable; lease fencing state survives.  
**Statut :** OK

---

## Phase-1 fix verification (execution paths)

| Fix | Path | Verdict |
|-----|------|---------|
| Fencing `max_epoch` | `state.json` ← `_save`/`_load` → `hold`/`apply_signal`/`lease_for` → client `mesh_max_epoch` + `POST /hold` | **Verified** (server accepts `epoch > max_epoch` for mesh catch-up) |
| `auto_adopt` | `fluid.sh watch` → `fluid_watch` → `action=take` → `fluid_force_carry` (hold+compose) | **Verified** (+ soft quorum inside force-carry) |
| Token 401 | `require_mutation_auth` / `check_token` on hold/release/signal/sync/reload/deploy | **Verified** |
| Deploy git fail | `handle_deploy`: carry only if `git_ok`; else skip + `ok=false` | **Verified** |
| Pull all carriers | `cmd_pull_upstream` loops all carriers for `source=local` | **Verified** |

---

## Residuals still open (not Phase-1 blockers)

| Item | Nature |
|------|--------|
| Dual cold-start race | Two nodes may both acquire before heartbeats |
| No compose auto step-down | Old holder containers keep running after fence loss |
| Wall-clock TTL | NTP jump can false-orphan |
| Continuous not lease-gated | Syncthing apply before holder ready |
| Sample deploy token in assets | Rotate in real deploys |
