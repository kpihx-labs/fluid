# Find stack — engineering history

Chronological record of the Find device-recovery stack under `assets/compose/find/`,
from the initial build through the final production verification pass. Every entry
reflects an actual commit in the repository history (oldest first) and describes the
limitation or failure that prompted it, the root cause, the concrete fix, and the
verification available in the repository.

All hostnames, carriers and devices below are generic placeholders
(`find.example.com`, `fmd.example.com`, `carrier-a`, `server-a`, `laptop-a`,
`phone-a`, `bike-tracker`).

---

## 2026-12-27 — 1. Initial build of the self-hosted device recovery stack (`371e437`)

**What changed.** Added the complete stack: a FastAPI application with SQLite WAL
persistence, a Leaflet-based dashboard, Linux/Termux check-in collectors, standard
external ingest adapters, scoped tokens, a durable command queue, an ordered
location-resolution waterfall, administrative endpoints, and unit/integration tests.
Application modules were split by concern (`app/auth.py`, `app/db.py`, `app/geo.py`,
`app/ingest.py`, `app/main.py`, `app/models.py`, `app/routes.py`, `app/settings.py`),
with static assets in `www/`, collectors in `clients/`, `Dockerfile`, `compose.yaml`,
`config.yaml`, `.env.example`, and `README.md`.

**Why / limitation addressed.** There was no single self-hosted place to collect
location and health reports from heterogeneous devices and tags, resolve a fix when
a device has no native GPS, and dispatch recovery commands without delegating the
data to a third-party service.

**Design and fix.** SQLite WAL holds devices, tokens (SHA-256 digests plus a short
display prefix only), connectors, reports, commands, events, and login attempt
state. Sessions use a host-only `Secure`, `HttpOnly`, `SameSite=Strict` cookie with
CSRF checks on mutating admin APIs and a TCP-peer-based login lockout. Resolution
is strictly ordered: native coordinates, opt-in Wi-Fi lookup (BeaconDB with a
bounded semaphore and short timeout), phone-witness correlation, BLE proximity,
optional City MMDB IP lookup, and finally a DERP relay-region estimate displayed
with a 500 km radius. Collectors poll `GET /api/v1/commands/next` and persist an
acknowledgement via `POST /api/v1/commands/{id}/ack`.

**Verification.** `tests/test_find.py` exercised health/fail-closed readiness,
cookie/CSRF/logout behavior, lockout, token scope and revocation, WAL mode,
history dedup and input validation, the witness/BLE/IP/DERP waterfall, OwnTracks
and OsmAnd ingest, command claim/retry/idempotent acknowledgement, SQLite WAL
archiving, JS/shell syntax, and full collector runs with mocked system tools.

---

## 2026-12-27 — 2. Interim Carto Voyager tiles to work around OSM tile 403 (`d1711b4`)

**What changed.** Switched the street tile layer in `www/app.js` from
`https://tile.openstreetmap.org/{z}/{x}/{y}.png` to
`https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png` with
appropriate CARTO attribution.

**Failure and root cause.** The `Boundaries` middleware sent
`Referrer-Policy: no-referrer`. The OSM tile endpoint rejected requests with HTTP
403 when no `Referer` header was present, so the street map layer rendered blank.

**Fix (interim).** Replaced only the street layer URL with Carto Voyager, which did
not require a referrer. The dark layer already used Carto tiles; the satellite
layer remained Esri World Imagery.

**Outcome.** This was a dead end, not the final solution: it introduced a
dependency on Carto's tile service and was superseded in iteration 3.

---

## 2026-12-27 — 3. Zero-API-key OSM tiles, dark CSS filter, strict-origin referrer (`9abbb23`)

**What changed.** Changed `Boundaries` to send
`Referrer-Policy: strict-origin-when-cross-origin`; moved both `dark` and `street`
layers to `https://tile.openstreetmap.org/{z}/{x}/{y}.png`; added a
`.map-dark-tiles .leaflet-tile-pane` CSS filter (`invert(100%) hue-rotate(180deg)
brightness(92%) contrast(92%)`) toggled when the dark layer is active; kept Esri
Satellite as the third layer.

**Failure and root cause.** The Carto interim from iteration 2 required an API key
for reliable use, which conflicted with the zero-key deployment goal. The real
cause of the original OSM 403 was the over-strict `no-referrer` policy, not OSM
itself.

**Fix.** Send the origin only on cross-origin tile requests so OSM accepts them,
and synthesize the dark appearance locally with CSS instead of paying for a
separate dark tile provider. No API key or external tile account is needed.

**Verification.** `test_javascript_syntax` checks `www/app.js` parses; the CSP in
`app/main.py` permits `https://tile.openstreetmap.org` and (from iteration 19)
its `a/b/c` subdomains.

---

## 2026-12-27 — 4. Accept auxiliary OwnTracks message types (`7a330b1`)

**What changed.** Widened the OwnTracks `_type` allowlist in `app/ingest.py` from
`("beacon", "transition")` to
`("beacon", "transition", "status", "waypoints", "waypoint", "lwt", "card", "cmd")`,
returning `200 []` for these non-location messages.

**Failure and root cause.** OwnTracks clients emit periodic status/heartbeat,
waypoint, last-will (`lwt`), card, and command messages in addition to `location`
and `transition`. Those auxiliary messages hit `raise HTTPException(422,
"Unsupported OwnTracks message type")`, producing client errors and interrupting
the roughly 10-minute ping heartbeat used to keep the device visible.

**Fix.** Treat recognized auxiliary message types as successful no-op ingest
(`200 []`) rather than validation failures; only genuinely unknown `_type` values
still return 422.

**Verification.** `test_owntracks_location_and_optional_events` asserts `200 []`
for `location`, `beacon`, and `transition` and checks battery/charging telemetry
and event logging; the wider auxiliary allowlist follows the same adapter path.

---

## 2026-12-27 — 5. FMD Server sidecar and private FMDN bridge (`cabde5a`)

**What changed.** Added two optional services to `compose.yaml` and corresponding
environment templates in `.env.example`:
- `fmd` (`registry.gitlab.com/fmd-foss/fmd-server:0.16.0`, volume `fmd_data`) for
  FMD Android commands including remote ring and SMS fallback;
- `fmdn-bridge` (GoogleFindMyTools Web UI, volume `fmdn_data`) bound by default
  to `FMDN_BIND_ADDR=127.0.0.1:4321`, with `traefik.enable=false` so the bridge
  is never exposed publicly;
- `FMD_HOST=fmd.example.com` and `FMDN_BIND_ADDR` in `.env.example`.

**Why / limitation addressed.** Third-party recovery networks needed to coexist
with Find without exposing their admin UIs on the public edge or duplicating
their credentials inside Find.

**Fix.** Both sidecars joined the internal `proxy` network with Traefik disabled
at this stage; Find itself remained the only publicly routed service. Follow-up
iterations unified access to these bridges behind Find's own authenticated origin.

---

## 2026-12-27 — 6. Cross-channel phone-witness matching (`c4f7c01`)

**What changed.**
- `app/geo.py`: `Resolver.witness` dropped `r.channel='checkin'` from the
  candidate query (keeping `r.source='gps'`, phone/tablet category, and the
  ±600 s time window) and passed global `public_ip` into `witness_fix`.
- `witness_fix` added `same_ssid` and `same_ip` signals alongside shared BSSIDs
  and hotspot matching, with `matched_by` attribution and an accuracy floor
  (30 m for BSSID/hotspot, 150 m for SSID/public IP).
- `app/ingest.py`: OwnTracks adapter now extracts `SSID`/`ssid`.
- `app/routes.py`: `apply_report` derives a global `public_ip` from
  `cf-connecting-ip` or the first `x-forwarded-for` entry when absent, and
  `backfill_witnesses` triggers on public IP as well as BSSIDs/SSID.
- `clients/linux-checkin.sh`: falls back to a public-IP lookup when no local IP
  was available.

**Failure and root cause.** Witness resolution only inspected reports with
`channel='checkin'`, so GPS fixes arriving through OwnTracks or FMD/FMDN ingest
could never act as witnesses for a laptop or tag at the same location. In
addition, matching required two shared BSSIDs or a hotspot SSID; a single shared
BSSID, identical ordinary SSID, or identical public WAN IP was ignored.

**Fix.** Widened candidate selection across all GPS channels and added SSID and
global public-IP correlation with conservative accuracy floors and explicit
`matched_by` attribution.

**Verification.** `test_phone_witness_two_distinct_bssids_or_hotspot_within_window`
and `test_late_phone_fix_backfills_coarse_observer_and_ble_tag` cover the
two-BSSID, hotspot, and backfill paths; `test_ip_precedes_derp_without_resolving_private_addresses`
covers global vs. non-global IP handling.

---

## 2026-12-27 — 7. Unified bridge URLs, Network Anchors and GPS auto-learning (`75637a6`)

**What changed.**
- `compose.yaml`: removed the direct `find-fmd` Traefik router and the
  `FMDN_BIND_ADDR` publish; both sidecars became internal-only
  (`traefik.enable=false`), with `FIND_FMD_UPSTREAM=http://find-fmd:8080` and
  `FIND_FMDN_UPSTREAM=http://find-fmdn-bridge:4321` injected into Find.
- `app/settings.py`: added `fmd_upstream` and `fmdn_upstream`.
- `app/routes.py`: added `GET /api/admin/bridges` health/config status, generic
  `_proxy_to` reverse proxy, `proxy_fmd` under `/fmd/{path:path}`, and
  admin-gated `proxy_fmdn` under `/api/admin/bridges/fmdn/{path:path}`.
- `app/main.py`: relaxed `frame-src`/`frame-ancestors` to `'self'` and changed
  `X-Frame-Options` from `DENY` to `SAMEORIGIN` so proxied UIs can be embedded
  on the Find origin; Traefik's `customFrameOptionsValue` followed in iteration 9.
- `app/db.py`, `app/models.py`, `app/geo.py`, `app/routes.py`: added an `anchors`
  table, `Anchor` model, `GET/POST /api/admin/anchors` and
  `DELETE /api/admin/anchors/{anchor_id}`, `Resolver.anchor`, and
  `learn_anchor_from_gps`. Resolution order became
  `primary → witness → anchor → coarse`. Anchors match by BSSID (≥2 for
  auto-learned, ≥1 for manually created), gateway MAC, or public IP; manual
  anchors can capture their network fingerprint from an existing device's latest
  report (`from_device_id`). Auto-learning runs only on phone/tablet GPS fixes
  with accuracy ≤150 m, expires auto-learned anchors after 600 s relative to the
  report timestamp, and takes less precedence than manual anchors.
- `clients/linux-checkin.sh`: added `gateway_mac` collection from the default
  route's neighbour entry.
- `www/index.html`, `www/app.js`: added a Locations management tab, anchor
  creation/deletion, and a Connectors section showing unified bridge status and
  links (`/fmd/`, `/api/admin/bridges/fmdn/`).

**Why / limitation addressed.** Two separately routed sidecars required separate
hostnames, separate TLS ingress, and ad-hoc network exposure. Meanwhile, devices
without native GPS or a nearby phone witness fell straight through to coarse IP
or DERP estimates even when they repeatedly appeared at a known Wi-Fi site.

**Fix.** Put both bridges behind Find's authenticated origin on the internal
proxy network, and persist known-location network fingerprints (manual or
auto-learned from trusted phone GPS) as an intermediate resolution tier.

**Verification.** `test_connector_ingest_scope_disable_and_delete` checks FMD
and FMDN connector ingest scoping; the anchor UI and bridge proxy are validated
by the syntax and production checks listed in the final section.

---

## 2026-12-27 — 8. Integrated "Ring via FMD" modal on phone device card (`9f86834`)

**What changed.** Added a `<dialog id="bridge-modal">` with an iframe in
`www/index.html` plus `openBridge(title, url)` handlers in `www/app.js`, cleared
`iframe.src` to `about:blank` on close, and added a "Ring via FMD" action button
for `category === 'phone'` that opens `/fmd/` in the modal.

**Why / limitation addressed.** Ringing a phone through FMD required leaving the
Find dashboard and opening a separate origin manually, breaking the recovery
workflow during an urgent loss.

**Fix.** Embed the proxied FMD UI inside a same-origin modal launched directly
from the phone's device card.

---

## 2026-12-27 — 9. SSE command stream, Linux agent, capabilities, configurable freshness (`7abe3bd`)

**What changed.**
- `app/command_bus.py`: new in-process `CommandBus` with per-device bounded
  `asyncio.Queue` subscribers (128 max); slow streams are closed so they recover
  pending commands from durable SQLite state.
- `app/routes.py`: added `DeviceEventStream`,
  `device_capabilities(category, fmd_upstream, live_connected)`,
  `GET /api/admin/meta`, `GET /api/admin/devices/{device_id}`, and
  `GET /api/device/stream` (Bearer-authenticated SSE with backlog replay,
  25 s keepalive, and revocation checks). `send_command` became async, commits
  to SQLite via `run_in_threadpool` and then publishes to the bus. `device_json`
  now reports `freshness`, `fix_freshness`, `live_connected`, and `capabilities`.
- `app/settings.py`, `config.yaml`, `.env.example`, `compose.yaml`: added
  `FIND_FRESH_MAX_SECONDS` (1200), `FIND_STALE_MAX_SECONDS` (7200),
  `FIND_CARRIER_HOST`, with validation that stale must exceed fresh; enabled
  BeaconDB by default; changed Traefik `customFrameOptionsValue` to `SAMEORIGIN`.
- `app/models.py` and `www/app.js`: expanded device categories (`desktop`,
  `workstation`, `router`, `iot`, `tracker`, `tag`) and made UI actions and
  freshness labels capability-/threshold-driven, with a "Live SSE" badge.
- `clients/find-agent.py`: new stdlib-only Python 3 agent that parses the client
  env file, holds the SSE connection to `/api/device/stream`, wakes the
  collector on command events, sends heartbeats (default 180 s), triggers full
  check-ins (default 600 s), and handles backoff and clean shutdown.
- `clients/linux-checkin.sh` and `clients/common.sh`: added Wi-Fi scan caching
  (`wifi.json`), `--wake` command-processing mode, and
  `FIND_LIGHTWEIGHT=0` on `locate_now` so a forced location command always
  performs a full scan.
- `README.md`: documented the agent, freshness settings, and carrier display.

**Failure and root cause.** Command delivery previously depended on 15-minute
polling from a `systemd` `OnCalendar` timer. A suspended laptop that was woken
by that timer often had no network yet, so the collector's initial check-in and
command poll failed; a fixed `active(elapsed)` gate could deadlock delivery
until the next manual run. Fixed 1200 s / 7200 s freshness labels also misled
operators on heterogeneous networks.

**Fix.** Replaced fixed-timer wake-up with an authenticated SSE stream plus a
long-running stdlib agent that reacts to committed commands immediately, while
retaining the SQLite queue for offline/replay durability. Capabilities now
express what each device can actually do, and freshness thresholds are
configurable per deployment.

**Verification.** Added 194 lines of tests: `test_configurable_freshness_and_carrier`,
`test_carrier_falls_back_to_hostname`, parametrized `test_device_capabilities`,
`test_command_bus_wakes_subscribers`,
`test_linux_agent_reads_client_env_and_command_events`,
`test_authenticated_device_stream_replays_delivers_and_disconnects`, and
extended collector tests asserting Wi-Fi scan caching and `--wake` behavior.

---

## 2026-12-27 — 10. Compatibility routes for FMD 0.16 root-relative command path (`95f5998`)

**What changed.** Added `/api/v1/{command,commandLogs,picture,pictures,locations,location,push}`
compatibility routes in `app/routes.py` that proxy to the FMD upstream's
`api/v1/<endpoint>`.

**Failure and root cause.** FMD Server 0.16's web UI hardcodes a root-relative
`/api/v1/command` call (missing a `./` prefix). When mounted under `/fmd/`,
that request hit Find's own `/api/v1/...` namespace instead of the FMD sidecar,
breaking FMD UI actions while the rest of `/fmd/` worked.

**Fix.** Proxy the non-conflicting FMD v1 endpoints transparently from Find's
`/api/v1/*` namespace to the FMD upstream, leaving Find's own
`/api/v1/checkin`, `/api/v1/commands/*`, and `/ingest/*` routes untouched.

---

## 2026-12-27 — 11. Inherit host DNS resolver for BeaconDB behind campus firewalls (`865ac2a`)

**What changed.** Removed the explicit `dns: [100.100.100.100, 1.1.1.1]` block
from the `find` service in `compose.yaml`; the image build already uses
`network: host`.

**Failure and root cause.** The custom public DNS pair bypassed the hosting
network's resolver, which is required to reach `api.beacondb.net` behind a
restrictive campus firewall. Wi-Fi-based location resolution therefore failed
even though the endpoint was reachable from the host.

**Fix.** Let the container inherit the host's DNS configuration instead of
hardcoding resolvers in the compose file. This also removes hosting-network
specific values from static configuration.

---

## 2026-12-27 — 12. Rewrite root-relative asset and API paths in the FMDN proxy (`4868292`)

**What changed.** Extended `_proxy_to` with a `rewrite_prefix` parameter:
- forwards `X-Forwarded-Prefix: /api/admin/bridges/fmdn`;
- rewrites root-relative `Location` redirect headers to include the prefix;
- rewrites root-relative `href`/`src`/`action`/`hx-*`/`data-url` attributes in
  `text/html` responses;
- rewrites quoted root-relative `/api`, `/static`, `/devices`, `/settings`,
  `/forwarding`, `/firmware`, `/tools`, `/logs`, `/config`, `/auth`, `/ws`
  references in JavaScript and CSS;
- added `PATCH` to the FMDN proxy route methods.

**Failure and root cause.** The GoogleFindMyTools Web UI emitted root-relative
`/api`, `/static`, and similar paths. Under `/api/admin/bridges/fmdn/`, browsers
resolved those against the server root, bypassing the Find reverse proxy and
returning 404 or Find's own routes.

**Fix.** Rewrite upstream HTML/JS/CSS and redirects on the fly so the entire
bridge UI stays within its subpath.

---

## 2026-12-27 — 13. Strict same-origin CSRF check for proxied FMDN POSTs (`16ec55e`)

**What changed.** In `app/main.py`'s `session` dependency, mutating requests to
`/api/admin/bridges/fmdn*` are now validated with a strict same-origin check
using `Sec-Fetch-Site: same-origin` or an `Origin`/`Referer` matching the
request `Host` (http or https); all other mutating admin routes keep the
`X-CSRF-Token` check. `Boundaries` also rejects `Sec-Fetch-Site: cross-site` on
`/api/admin/` mutations with 403 and caps mutating request bodies at 64 KiB (413).

**Failure and root cause.** The Find UI's `X-CSRF-Token` belongs to Find's
session, not to the upstream bridge's own CSRF scheme. Proxied POSTs therefore
either failed upstream CSRF validation or had to bypass CSRF entirely, leaving
admin mutations exposed.

**Fix.** Enforce same-origin at Find's boundary for the proxied bridge paths,
backed by the cross-site rejection and body-size cap in `Boundaries`.

**Verification.** `test_auth_cookie_csrf_logout_and_zero_default_tokens` asserts
403 for missing CSRF token and for `Sec-Fetch-Site: cross-site`;
`test_native_history_dedup_validation_and_fix_age` asserts 413 for an oversized
request body.

---

## 2026-12-27 — 14. Admin-gated noVNC HTTP + WebSocket proxy for Find Hub sign-in (`29529e7`)

**What changed.** Added `websockets==15.0.1` to `Dockerfile`, an authenticated
`/vnc/{path:path}` HTTP proxy, and `_proxy_fmdn_ws` WebSocket relay with
`/websockify` and `/api/admin/bridges/fmdn/websockify` endpoints. The WebSocket
relay verifies the Find session cookie (length ≤100, valid digest, unexpired,
matching `credential_version`), forwards `sec-websocket-protocol`, bridges
bidirectional text/binary frames, and closes with 1008 on auth failure or 1011 on
upstream failure.

**Why / limitation addressed.** Google Find Hub sign-in and end-to-end encryption
confirmation require an interactive browser session inside the bridge container.
Exposing a separate VNC endpoint would create an unauthenticated or
separately-authenticated remote-control surface.

**Fix.** Gate both HTTP and WebSocket VNC traffic through Find's own admin
session so the sign-in flow can run inside an embedded noVNC on the Find origin.

---

## 2026-12-27 — 15. Correct websockify route, `/ws/*` event sockets, `wss:` CSP (`8b30b03`)

**What changed.** Added `/vnc/websockify`, `/api/admin/bridges/fmdn/websockify`,
`/ws/{path:path}`, and `/api/admin/bridges/fmdn/ws/{path:path}` WebSocket routes,
mapping `websockify` to upstream `vnc/websockify` and `ws/{path}` to upstream
`ws/{path}`. Added `wss:` to `connect-src` in the base CSP.

**Failure and root cause.** The bridge's noVNC client expected `/vnc/websockify`
and `/ws/*` event sockets, while the initial proxy exposed `/websockify` and
forwarded to upstream `websockify` without the `/vnc/` prefix. The CSP also
blocked secure WebSocket connections.

**Fix.** Align both the mounted WebSocket paths and the upstream path mapping
with the bridge UI's expectations, and allow `wss:` in `connect-src`.

---

## 2026-12-27 — 16. Use the `COOKIE` constant in FMDN WebSocket auth (`3dd25db`)

**What changed.** Replaced `ws.cookies.get("find_session", "")` with
`ws.cookies.get(COOKIE, "")` in `_proxy_fmdn_ws`.

**Failure and root cause.** The actual session cookie name defined in
`app/auth.py` is `__Host-find_session`; the hardcoded `"find_session"` never
matched, so every WebSocket upgrade failed session validation and closed with
code 1008.

**Fix.** Reuse the single `COOKIE` constant from `app/auth.py` so HTTP and
WebSocket session lookups cannot drift apart.

---

## 2026-12-27 — 17. Dedicated CSP for noVNC inline module scripts (`7168e8f`)

**What changed.** `Boundaries` now applies a separate `Content-Security-Policy`
to `/vnc/*` responses: `script-src 'self' 'unsafe-inline' 'unsafe-eval'`,
`img-src 'self' data: blob:`, `connect-src 'self' wss:`, `frame-ancestors 'self'`;
other routes keep the strict base CSP.

**Failure and root cause.** noVNC ships inline ES module scripts that require
inline script execution and `eval`, plus `blob:` image URLs for the framebuffer.
The strict base CSP (`script-src 'self' https://cdn.jsdelivr.net`,
`img-src` without `blob:`) blocked the viewer from starting.

**Fix.** Scope the relaxed directives exclusively to the admin-gated `/vnc/`
route instead of weakening the CSP for the whole dashboard.

---

## 2026-12-27 — 18. Persist Google Find Hub auth at the bridge's data path (`c3a170e`)

**What changed.** Changed the `fmdn_data` volume mount in the `fmdn-bridge`
service from `/app/data` to `/data` (the `GFMT_DATA_DIR` path).

**Failure and root cause.** The upstream bridge writes its authentication state
and credentials under `/data`; mounting the volume at `/app/data` left that
state inside the container's writable layer, so Google sign-in disappeared on
every container recreate.

**Fix.** Mount `fmdn_data` at `/data` so sign-in state survives recreation.
Credentials remain outside all Git checkouts.

---

## 2026-12-27 — 19. OSM subdomains, bridge inline scripts, SQLite busy timeout (`bbe88c9`)

**What changed.**
- `app/main.py`: added `https://*.tile.openstreetmap.org` to `img-src` in the base
  CSP; applied the dedicated bridge CSP (which already allows `'unsafe-inline'`
  `'unsafe-eval'` scripts and `blob:` images) to both `/vnc/*` and
  `/api/admin/bridges/fmdn*`; added OSM tile and Esri origins to the bridge CSP's
  `img-src`.
- `app/db.py`: raised `sqlite3.connect(..., timeout=15)` and added
  `PRAGMA busy_timeout = 15000`.

**Failure and root cause.** OSM serves tiles from `a`/`b`/`c` subdomains, which
the exact-host CSP entry blocked intermittently depending on which subdomain the
browser chose. The bridge UI also needed inline scripts under its proxy prefix,
which was still receiving the base CSP. Concurrent check-in ingest plus bridge
and admin traffic hit SQLite write-lock contention under the previous 5 s
timeout.

**Fix.** Allow the OSM tile subdomains, extend the bridge CSP to its exact
prefix with map tile sources, and give SQLite a 15 s busy timeout so concurrent
transactions queue instead of failing.

---

## Final production verification

**Final architecture.** Find runs as a read-only, `cap_drop: ALL`,
`no-new-privileges:true` container behind an external Traefik `proxy` network on
HTTPS with HSTS, rate limiting, and `SAMEORIGIN` framing. Two internal-only
sidecars — FMD Server `0.16.0` and the GoogleFindMyTools Web UI — are reachable
only through Find's authenticated reverse proxies (`/fmd/`,
`/api/admin/bridges/fmdn/`, `/vnc/*` HTTP and WebSocket), with no published
sidecar ports or public Traefik routers. DNS is inherited from the host. State
lives in named volumes: `find_data` (SQLite WAL with 15 s busy timeout),
`fmd_data`, and `fmdn_data` mounted at `/data` for persistent sign-in.

**Resolution and delivery.** Location resolution is ordered and attributed:
native GPS / external coordinates → phone-witness (cross-channel, ±600 s,
BSSID / hotspot / SSID / global public IP) → known-location anchors (manual
first, then GPS auto-learned with a 600 s validity window) → optional local City
MMDB IP lookup → DERP relay region at 500 km accuracy. Command delivery is
durable in SQLite and real-time over Bearer-authenticated SSE with backlog
replay, keepalive, and live capability reporting; the stdlib Linux agent wakes
the collector on command events.

**Security boundaries.** `Boundaries` sets `Cache-Control: no-store`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`,
`X-Frame-Options: SAMEORIGIN`, and a strict base CSP, with a narrowly scoped
relaxed CSP only for `/vnc/*` and `/api/admin/bridges/fmdn*`. Admin mutations
require a session cookie plus either `X-CSRF-Token` or (for proxied bridge
paths) a strict same-origin `Sec-Fetch-Site`/`Origin`/`Referer` check; cross-site
admin mutations are rejected with 403 and bodies are capped at 64 KiB (413).

**Validation gates (run on the final tree).**
- `uv run pytest -q --timeout=60 assets/compose/find/tests/` → **43 passed**
  (3465 upstream deprecation warnings from FastAPI/Starlette/AnyIO, no failures).
  The suite checks fail-closed readiness, auth/cookie/CSRF/lockout, token scope
  and revocation, WAL archiving, history dedup and validation, configurable
  freshness and carrier host, device capabilities, `CommandBus`, SSE stream
  replay/live delivery/disconnect, Linux agent config parsing and event parsing,
  BeaconDB fallback, phone-witness and BLE proximity, IP/DERP ordering,
  OwnTracks/OsmAnd/FMD/FMDN ingest scoping, command polling/ack, JS and shell
  syntax, and Linux/Termux collector runs with stubbed system tools.
- `docker compose -p fluid-find -f assets/compose/find/compose.yaml config --no-env-resolution --quiet` → **OK** (compose schema and interpolation valid).
- `make check` → **OK** (asset validation plus the full Fluid unit-test suite pass;
  no warnings or errors reported).

**Known scope limits.** The automated suite exercises application routes and
collector scripts with mocked transports; the upstream FMD/FMDN UIs, Traefik
ingress, TLS issuance, VNC sign-in flow, and real DNS resolution behind a
restrictive firewall are verified operationally on a deployed carrier rather than
by the unit suite.

---

## 2026-12-28 — 20. Persistent Android Termux check-in and OwnTracks Move mode

**What changed.** Documented the persistent 15-minute `termux-job-scheduler` job
using the `find-termux-checkin` wrapper around `termux-checkin.sh` with
`--period-ms 900000 --persisted true --battery-not-low false`, combined with
OwnTracks **Move mode** configured with interval `600` s and minimal displacement
`0` m.

**Failure and root cause.** A stationary indoor or screen-off phone with Battery
Saver enabled emitted no OwnTracks location events (Move mode suppresses updates
without displacement) and non-persisted / battery-gated Termux jobs were deferred,
so the device drifted to Stale despite being powered and connected.

**Fix.** A persisted, battery-not-low-exempt scheduler job guarantees a periodic
collector heartbeat, while OwnTracks Move mode with `0` m displacement still emits
a fix every 600 s while stationary. Together these keep phones Fresh under Battery
Saver; Android battery optimizations still require an exemption for the Termux
collector / OwnTracks apps.

**Verification.** Operational on a carrier after enabling the scheduled job and
Move mode settings; `tests/test_find.py` covers shell syntax
(`test_shell_syntax[termux-checkin.sh]`) and a stubbed Termux collector run.

---

## 2026-12-28 — 21. Explicit tracker `device_id` UUIDs for `find-fmdn-bridge`

**What changed.** Documented that `/data/devices.yaml` of `find-fmdn-bridge` must
declare an explicit tracker `device_id` UUID per device (e.g. `<device-uuid>`)
instead of leaving the unexpanded `{{device_id}}` template token.

**Failure and root cause.** When the forwarder rendered `{{device_id}}` literally
into the JSON POST body, `POST /ingest/fmdn` rejected the report with
`403 'Token scope does not permit this report'`: the connector-scoped token did
not match the literal string, so the report could never be ingested.

**Fix.** Put a concrete tracker UUID in `/data/devices.yaml` for each forwarded
device, matching the Find connector/token scope. Generic placeholders are used in
documentation; real identifiers stay in the bridge's `fmdn_data` volume.

**Verification.** Forwarder preview plus a successful `POST /ingest/fmdn` with the
connector-scoped token, confirmed against the device's activity/history.

---

## 2026-12-28 — 22. `find-fmd` IPv6 egress fix

**What changed.** Set `net.ipv6.conf.eth0.disable_ipv6=1` and
`net.ipv6.conf.default.disable_ipv6=1` on the `find-fmd` service in
`compose.yaml` (persisted in the live deployment).

**Failure and root cause.** With a dead IPv6 default route, FMD push notifications
to external relays (e.g. ntfy.sh / UnifiedPush) attempted IPv6 first and timed out
instead of failing over promptly to IPv4, delaying or dropping wake-ups.

**Fix.** Disable IPv6 on the container's primary interface and future default
interfaces. **`net.ipv6.conf.all.disable_ipv6` is deliberately never set:**
`fmd-server` binds its metrics listener on `[::1]:9100`, which would break if
loopback IPv6 were disabled globally.

**Verification.** `docker compose -p fluid-find -f assets/compose/find/compose.yaml config --no-env-resolution --quiet` → OK; push relay delivery verified operationally on the carrier.

---

## 2026-12-28 — 23. Fluid watch zombie-guard fail-safe (`5485e5a`)

**What changed.** `src/fluid/ops/placement.py` now skips the zombie `compose_down`
when `GET /status/<stack>` fails (non-200, timeout, or response dict containing
`error`), logging `watch zombie skip stack=... code=... (API lookup failed)`.

**Failure and root cause.** A transient ~2 s API timeout during a `fluid watch`
cycle made the status lookup fail; the zombie guard treated the missing lease
response as evidence of no holder and stopped the local compose of
`auto_adopt: false` stacks such as `find` — a destructive stop caused by a lookup
failure rather than by a real lease state.

**Fix.** Fail closed on uncertainty: only a successful `200` status response with
a valid lease dict may authorize `compose_down`. Lookup failures are logged and
skipped, leaving the running stack untouched until the next watch cycle.

**Verification.** Regression test
`test_watch_skips_zombie_stop_on_api_lookup_failure` in `tests/test_zombie_guard.py`
asserts `compose_down` is never called on a timed-out `/status/<stack>` lookup;
`make test` → **16/16 pass**.

---

## 2026-12-28 — 24. History Explorer human-readable Range presets & UI audit

**What changed.** Fixed the History Explorer preset chips that rendered raw seconds
(`3600`, `21600`, `86400`, `604800`, `2592000`, `7776000`) and an empty button for the unbounded
preset: `initExplorerControls()` had destructured `rangePresets` as `[key, label]` while the second
tuple element is the duration in seconds. Chips now render `1h`, `6h`, `24h`, `7d`, `30d`, `90d`,
`All`, with seconds kept only in JS config and `data-seconds` attributes; `aria-pressed`,
`applyPreset()`, `openHistory({hours})`, and the `#history-range-hint` summary stay aligned.

**Human-readability audit.** `durationLabel()` now formats days (`2h 15m`, `5d 3h`); stats show
singular/plural fix counts, a human duration span, `X of Y fixes` when downsampled, and named
sources instead of raw keys; popups use source names and `±100 m` accuracy; source chips use
consistent human names; the Sources hint reads `All sources`; accuracy/no-fix labels carry plain
tooltips. Zero inline scripts/handlers (strict CSP preserved), `node --check www/app.js` OK.

**Verification.** Regression test `test_history_explorer_range_presets_are_human_readable` in
`tests/test_history_explorer.py`; `uv run --offline pytest -q` → **57 passed**; root `make test` →
**PASS**.
