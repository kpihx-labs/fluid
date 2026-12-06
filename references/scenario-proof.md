# Fluid — scenario proof (post Phase-1/2)

Proof walkthrough against code on `main` after fencing `max_epoch`, soft-quorum
`force-carry`, token auth, git-gated deploy, and full-carrier pull.

Legend: **OK** = intended safe outcome with current code · **OK\*** = OK with
documented residual · **OPS** = requires operator action (not a silent auto-heal).

---

## 1. Cold start — new infra

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Tailscale up; clone skill; set `FLUID_IDENTITY`; rotate `deploy.token` | Token non-empty |
| 2 | `fluid.sh carry fluid` | API :7676, healthcheck green |
| 3 | `fluid.sh carry <stack>` → `pull-upstream` all carriers | No remote `source=local` → start |
| 4 | `hold starting` with `epoch = mesh_max+1` → compose → `hold running` | Lease + `max_epoch` persisted |

**Résultat :** first carrier to succeed owns the stack. Dual cold race still possible
if two nodes start before either heartbeats (residual). Prefer sequential bootstrap.  
**Statut :** OK\*

---

## 2. Tailscale partition then heal

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Holder isolated; successors stop receiving `/signal` | Local signal `fresh=false` after TTL |
| 2 | `watch-successor` → `confirm_orphan` | `action=take` for first living in K-window |
| 3 | If `auto_adopt=true` → `force-carry` | Soft quorum: skip if other still `source=local` |
| 4 | Partition heals; old holder heartbeats | Peers with higher `max_epoch` reject stale signal (409) |

**Résultat :** successor can take; old holder cannot overwrite with lower epoch. Old
compose may still run until operator stops it (no auto step-down).  
**Statut :** OK\*

---

## 3. Crash mid-acquire (`hold starting` → crash)

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `hold starting` saved in `state.json` + `max_epoch` | Persisted |
| 2 | Process dies before compose / before `running` | — |
| 3 | API restart; `GET /leases/{stack}` | If starting age > 180s → expired, holder null |
| 4 | Retry carry | New acquire with `max_epoch+1` |

**Résultat :** stale `starting` leases expire on lease read; stack may need manual
compose cleanup if up without `running`.  
**Statut :** OK\*

---

## 4. Two nodes reboot together

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Both load `held` + `max_epoch` from disk | Each restores own view |
| 2 | Both `push_loop` | Heartbeats carry epochs |
| 3 | Peer with lower epoch signal | Rejected (`epoch < max_epoch`) |
| 4 | Soft quorum on later force-carry | Refuses second writer if first already local |

**Résultat :** no automatic compose down of the loser. Operator runs `where` + release.  
**Statut :** OK\*

---

## 5. K changes while services run

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Edit `successor_window_k`; mtime reload | In-process `window_k()` updates |
| 2 | Holder heartbeats | Fanout to new K window |
| 3 | Peer leaving window | Stops getting signals; outside_window on watch |

**Résultat :** no grace period; brief orphan noise possible.  
**Statut :** OK\*

---

## 6. Carriers list changed while stack running

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Edit `stacks.jsonc` carriers; reload | New list live |
| 2 | Old holder may be off-list but still `held` | Containers keep running |
| 3 | Watch/pull use new carriers | May not adopt automatically |

**Résultat :** requires `migrate` / force-release. Not auto.  
**Statut :** OPS

---

## 7. Syncthing before holder ready

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `continuous apply` without lease | May mkdir empty `data_path`, sendonly as self |
| 2 | Later real holder starts | Must re-apply; conflict risk if both sendonly |

**Résultat :** continuous is not gated on lease=running.  
**Statut :** OPS (run apply only after carry)

---

## 8. Token misconfigured

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Missing/wrong `X-Fluid-Token` on POST | **401** |
| 2 | Empty token in config | Mutations refused (`check_token` false) |
| 3 | Divergent tokens across peers | Heartbeat fanout fails; mesh silent |

**Résultat :** fail-closed on auth. Rotate sample token.  
**Statut :** OK

---

## 9. Clock jump (NTP)

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Wall clock jumps forward | Signal age uses `time.time()` → may look stale |
| 2 | `auto_adopt` could fire | Possible false orphan |

**Résultat :** epoch fencing still holds; TTL ages are wall-clock.  
**Statut :** OK\* (keep NTP healthy)

---

## 10. Orphan Docker volume after force-release

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `force-release` → compose down + lease clear | Volumes typically kept |
| 2 | Later carry on another node | Fresh volumes unless bind/data_path shared |

**Résultat :** data not auto-deleted (safe). Operator manages volumes.  
**Statut :** OK (intentional)

---

## 11. Auto deploy during manual migrate

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `migrate` remote-release + `FLUID_FORCE_UNSAFE=1 force-carry` | Takeover |
| 2 | Concurrent `POST /deploy` | Needs token + `auto_enabled`; force-carry soft-quorum |
| 3 | If migrate already holds locally | Deploy peer may skip (pull sees local holder) |

**Résultat :** reduced dual-writer risk; no global migrate lock.  
**Statut :** OK\*

---

## 12. Node returns after 3 hours

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | Stale node loads old `held` / low epoch | — |
| 2 | Pushes signal with old epoch | Peers **409** if `< max_epoch` |
| 3 | Tries hold with old epoch | **409** unless refresh as same holder at current epoch |

**Résultat :** cannot overwrite newer fencing generation. Must release/reconcile.  
**Statut :** OK

---

## 13. Disk full on successor during snapshot

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `snapshot-push.sh` writes `$ts.partial/` | — |
| 2 | rsync fails | `failed=1`, partial **not** renamed |
| 3 | Exit 1 | No false COMPLETE |

**Résultat :** incomplete snapshots stay `.partial`.  
**Statut :** OK

---

## 14. Git pull fails mid-deploy

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `POST /deploy` → `run_git_sync` fails | Log `REFUSED carry` |
| 2 | Reload still runs | Config mtime reload |
| 3 | Carry | **Skipped**; `ok=false`, `error=git_sync_failed` |

**Résultat :** no force-carry on stale code.  
**Statut :** OK

---

## 15. Fluid container restart loop

| Step | What runs | Expected |
|------|-----------|----------|
| 1 | `restart: unless-stopped` + HEALTHCHECK `/health` | Unhealthy visible |
| 2 | Bad JSONC mount | Process exits; Docker backoff |
| 3 | State volume | `held` / `max_epoch` survive |

**Résultat :** loop diagnosable; leases restored after fix.  
**Statut :** OK

---

## Phase-1 fix verification (execution paths)

| Fix | Path | Verdict |
|-----|------|---------|
| Fencing `max_epoch` | `state.json` ← `_save`/`_load` → `hold`/`apply_signal`/`lease_for` → client `mesh_max_epoch` + `POST /hold` | **Verified** (fixed mesh vs local max mismatch: server accepts `epoch > max_epoch`) |
| `auto_adopt` | `fluid_watch` → `action=take` → `fluid_force_carry` (real hold+compose) | **Verified** (+ soft quorum inside force-carry) |
| Token 401 | `require_mutation_auth` on hold/release/signal/sync/reload/deploy | **Verified** |
| Deploy git fail | `handle_deploy` skips carry, `ok=false` | **Verified** |
| Pull all carriers | `cmd_pull_upstream` loops all carriers for `source=local` | **Verified** |
