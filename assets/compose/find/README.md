# Find — Operator & Deployment Guide

Find is a self-hosted device and tag recovery control plane. Collectors and external bridges submit
HTTPS reports; the dashboard renders the latest position, confidence, history and queued recovery
actions behind one authenticated origin.

This guide is written to take an operator from zero to a running, verified stack in one pass, and
to serve as the reference during incidents and carrier migration. All hostnames, carriers and device
identifiers below are generic placeholders (`find.example.com`, `fmd.example.com`, `carrier-a`,
`laptop-a`, `phone-a`, `bike-tracker`).

---

## 1. Architecture

### 1.1 Single-URL control plane

Everything an operator or device uses is exposed on one HTTPS origin, `https://find.example.com`,
by the `find` container. The two upstream bridges run as **internal-only sidecars** on the external
`proxy` Docker network and are never published by Traefik directly.

| Service / container | Image or build | Network | Exposure | Persistence |
| --- | --- | --- | --- | --- |
| `find` / `find` | `Dockerfile` → `fluid-find:local` (python:3.12-slim, uvicorn 0.58.0, FastAPI 0.169.0) | external `proxy` | Traefik `websecure`, host `FIND_HOST`, container port `8080` | `find_data:/data` → `/data/find.db` |
| `fmd` / `find-fmd` | `registry.gitlab.com/fmd-foss/fmd-server:0.16.0` | external `proxy` | `traefik.enable=false`; proxied by Find at `/fmd/` and `/api/v1/*` compat | `fmd_data:/var/lib/fmd-server/db` |
| `fmdn-bridge` / `find-fmdn-bridge` | `ghcr.io/p6g9yhk6/googlefindmytools:latest` (`PUID=1000`, `PGID=1000`, `TZ`) | external `proxy` | `traefik.enable=false`; admin-gated proxy at `/api/admin/bridges/fmdn/`, noVNC at `/vnc/*`, WebSockets | `fmdn_data:/data` (`GFMT_DATA_DIR`) |

```text
  browsers / collectors / phones / bridges
        │  HTTPS (websecure, certresolver myresolver)
        ▼
  Traefik (find-headers + find-ratelimit) ──▶ find:8080 (FastAPI + SQLite WAL)
                                                │
                      ┌─────────────────────────┼──────────────────────────┐
                      │ /fmd/ + /api/v1 compat  │ /api/admin/bridges/fmdn/ │
                      ▼                         ▼                          │
               find-fmd:8080            find-fmdn-bridge:4321 ── forwarder ┘
               (FMD Server 0.16)        (GoogleFindMyTools Web UI + noVNC)
                                            POST http://find:8080/ingest/fmdn
```

### 1.2 Ingress, hardening and probes

`compose.yaml` sets these Traefik labels on `find`:

| Concern | Setting |
| --- | --- |
| Network | `traefik.docker.network=proxy`; `proxy` declared `external: true` |
| Router | `traefik.http.routers.find.rule=Host(`${FIND_HOST:-find.example.com}`)` |
| TLS | `entrypoints=websecure`, `tls=true`, `tls.certresolver=myresolver` |
| Service | `traefik.http.services.find.loadbalancer.server.port=8080`, healthcheck path `/ready` |
| Middlewares | `find-headers,find-ratelimit` |
| Headers | `stsSeconds=31536000`, `forceSTSHeader=true`, `stsPreload=true`, `contentTypeNosniff=true`, `customFrameOptionsValue=SAMEORIGIN` |
| Rate limit | `average=60`, `burst=30` |
| Watchtower | `com.centurylinklabs.watchtower.enable=false` on all three services |

Container hardening: `read_only: true`, `tmpfs: [/tmp]`, `cap_drop: [ALL]`,
`security_opt: [no-new-privileges:true]`, UID/GID `10001:10001`, uvicorn
`--no-access-log --no-proxy-headers --limit-concurrency 128`. Because uvicorn ignores proxy headers,
the login lockout uses the real TCP peer rather than a client-supplied `X-Forwarded-For`.

Probes (also usable as operational checks):

- `GET /health` → `{"status":"ok"}` as soon as the process serves HTTP.
- `GET /ready` → `{"status":"ready"}` only when SQLite is readable **and** `FIND_ADMIN_USERNAME` is
  set; otherwise `503`. The Docker healthcheck polls `/ready` every 15 s (3 s timeout, 3 retries,
  10 s start period). Startup fails closed if only one of username/password hash is configured, or
  if the hash parameters are unsupported.

### 1.3 Application boundary, sessions and CSP

The `Boundaries` ASGI middleware in `app/main.py` applies to every HTTP response:

- `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: SAMEORIGIN`.
- A general `Content-Security-Policy` allowing `'self'`, Leaflet from `https://cdn.jsdelivr.net`,
  `wss:` connects, and tile hosts `tile.openstreetmap.org`, `*.tile.openstreetmap.org`,
  `*.basemaps.cartocdn.com`, `server.arcgisonline.com`.
- A relaxed bridge CSP for `/vnc/*` and `/api/admin/bridges/fmdn*` (`'unsafe-inline'`,
  `'unsafe-eval'`, `wss:`, OSM + Esri tiles, `blob:` images) so noVNC and the embedded Web UI can run.
- Mutating methods (`POST`/`PUT`/`PATCH`/`DELETE`) are capped at 65 536 bytes (`413`) and
  `Sec-Fetch-Site: cross-site` on `/api/admin/*` is rejected (`403`).

Admin authentication (`app/auth.py`, `app/main.py`):

- `POST /api/admin/login` requires `Content-Type: application/json` (`415` otherwise). Success sets
  `__Host-find_session` with `Secure; HttpOnly; SameSite=strict; Path=/` and returns
  `{"csrf": "..."}`. `GET /api/admin/session` returns the CSRF for an existing session;
  `POST /api/admin/logout` returns `204` and clears the cookie.
- All mutating `/api/admin/*` routes require `X-CSRF-Token` equal to the session CSRF.
- **Exception:** mutating requests under `/api/admin/bridges/fmdn*` use strict same-origin checks
  (`Sec-Fetch-Site: same-origin`, or `Origin` / `Referer` matching the request `Host`) instead of
  `X-CSRF-Token`, because the embedded Web UI posts its own forms.
- Sessions are stored as SHA-256 digests of the cookie in SQLite with expiry and
  `credential_version = sha256(username + "\0" + password_hash)`. Rotating admin credentials
  invalidates all existing sessions.
- Login lockout keys off `request.client.host` (real TCP peer), so clients behind one reverse proxy
  share a lockout bucket. Login attempts are serialized with a non-blocking lock (`429` on
  contention). Defaults: 5 failures in 300 s, with `Retry-After` on `429`.

### 1.4 Frontend and map layers

`www/index.html` loads Leaflet **1.9.4** from jsDelivr with SRI hashes (`leaflet.css`,
`leaflet.js`). `www/app.js` polls `/api/admin/devices` and `/api/admin/meta` every 15 s and offers
four map styles:

| Layer | Tile source | Notes |
| --- | --- | --- |
| Dark map (default) | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | CSS `.map-dark-tiles .leaflet-tile-pane` applies `filter: invert(100%) hue-rotate(180deg) brightness(92%) contrast(92%)` |
| OpenStreetMap | same OSM tiles | Standard street map, `maxZoom: 19`, OSM attribution |
| Satellite | `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}` | Esri World Imagery, `maxZoom: 18` |
| Offline grid | no tiles | Plots markers and history trails on a CSS/canvas world grid; marker selection, coordinates and playback remain usable |

If the Leaflet CDN is unavailable (checked for up to 10 s), or 3 tile errors occur before any
tile loads, or no tile loads within 8 s, the UI automatically falls back to **Offline grid** with a
status message. External tiles disclose the viewed area to the tile provider; choose **Offline grid**
when that is unacceptable. History trails query `/api/admin/devices/{id}/history?hours=24|168|720`
and uniformly sample to at most 4 999 points while keeping both endpoints.

### 1.5 SQLite storage

`app/db.py` uses short-lived connections with `timeout=15`, `PRAGMA busy_timeout = 15000`,
`PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, and explicit `BEGIN IMMEDIATE` for
write transactions. Tables: `devices`, `connectors`, `tokens`, `sessions`, `login_attempts`,
`reports` (unique on `device_id, ts, channel`), `commands`, `events`, `anchors`.
A maintenance loop prunes reports/events/expired commands, sessions and login attempts hourly using
`FIND_HISTORY_DAYS`.

---

## 2. Configuration reference

`app/settings.py` reads `config.yaml` (`FIND_CONFIG`, default `/app/config.yaml`) and overlays any
`FIND_<FIELD_UPPER>` environment variable. Invalid values fail startup; `stale_max_seconds` must
strictly exceed `fresh_max_seconds`.

### 2.1 `config.yaml` and `.env.example` (server)

| `config.yaml` key | Env override | Default | Meaning |
| --- | --- | --- | --- |
| — | `FIND_HOST` | `find.example.com` | Traefik router host for the Find UI and APIs |
| — | `FMD_HOST` | `fmd.example.com` | Operator reference hostname for the unified FMD endpoint (`https://<FIND_HOST>/fmd`); the FMD sidecar itself is internal-only |
| — | `FMDN_BIND_ADDR` | `127.0.0.1:4321` | Bind policy reminder for the GoogleFindMyTools Web UI: loopback/Tailscale only, never public. `compose.yaml` publishes no host port |
| — | `FIND_ADMIN_USERNAME` | empty | Admin username; required together with the password hash. Login form pre-fills `admin`; replace it |
| — | `FIND_ADMIN_PASSWORD_HASH` | empty | Generated by `python3 -m app.hash_password` |
| `lockout_enabled` | `FIND_LOCKOUT_ENABLED` | `true` | Enable TCP-peer login lockout |
| `lockout_attempts` | `FIND_LOCKOUT_ATTEMPTS` | `5` | Failures before lockout (1–50) |
| `lockout_seconds` | `FIND_LOCKOUT_SECONDS` | `300` | Lockout window (10–86 400 s) |
| `session_seconds` | `FIND_SESSION_SECONDS` | `43200` | Session lifetime (60–86 400 s; default 12 h) |
| `beacondb_enabled` | `FIND_BEACONDB_ENABLED` | `true` | Allow BeaconDB Wi-Fi triangulation requests |
| `beacondb_url` | `FIND_BEACONDB_URL` | `https://api.beacondb.net/v1/geolocate` | Compatible geolocation endpoint |
| `beacondb_timeout_s` | `FIND_BEACONDB_TIMEOUT_S` | `2` | Per-request deadline (0–5 s) |
| `mmdb_path` | `FIND_MMDB_PATH` | `""` | Path inside container to a local City MMDB (read-only mount required; see §3.3) |
| `derp_enabled` | `FIND_DERP_ENABLED` | `true` | Enable Tailscale DERP region coarse estimate |
| `history_days` | `FIND_HISTORY_DAYS` | `90` | Retention window (30–3 650 days) |
| `fresh_max_seconds` | `FIND_FRESH_MAX_SECONDS` | `1200` | Report/fix "fresh" threshold (< 20 min) |
| `stale_max_seconds` | `FIND_STALE_MAX_SECONDS` | `7200` | "Stale" threshold (< 2 h); beyond is "old". Must exceed fresh |
| `carrier_host` | `FIND_CARRIER_HOST` | `""` | Label shown in the Manage header; falls back to `socket.gethostname()` |
| — | `TZ` | `UTC` | Container timezone (also passed to `find-fmdn-bridge`) |

Internal service wiring is fixed in `compose.yaml` (not overridable from `.env`):

| Env | Value | Purpose |
| --- | --- | --- |
| `FIND_CONFIG` | `/app/config.yaml` | Config file path |
| `FIND_DB_PATH` | `/data/find.db` | SQLite database in `find_data` |
| `FIND_FMD_UPSTREAM` | `http://find-fmd:8080` | FMD Server sidecar |
| `FIND_FMDN_UPSTREAM` | `http://find-fmdn-bridge:4321` | GoogleFindMyTools Web UI + noVNC |

### 2.2 Client environment (`client.env`)

Both Bash collectors and `find-agent.py` read
`${FIND_CLIENT_ENV:-${XDG_CONFIG_HOME:-$HOME/.config}/find/client.env}`. Keep it mode `600`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `FIND_URL` | required | HTTPS origin, e.g. `https://find.example.com` (optional trailing slash) |
| `FIND_TOKEN` | required | Device-scoped token `find_` + 43 URL-safe chars (48 total) |
| `FIND_HEARTBEAT_S` | `180` | Agent heartbeat interval (seconds) |
| `FIND_FULL_CHECKIN_S` | `600` | Agent full Wi-Fi/BLE scan interval (seconds); also bounds Wi-Fi cache age |
| `FIND_NETWORK_TYPE` | detected | Override `network_type`, e.g. `hotspot` |
| `FIND_RING_FILE` | `/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga` (Linux); unset (Termux) | Local alarm audio file |
| `FIND_BLE_SCAN` | `false` | Enable short `bluetoothctl` BLE scan on Linux |
| `FIND_BLE_SCAN_COMMAND` | unset | Executable alternative BLE decoder; prints JSON array of `{id, rssi}` |
| `FIND_PUBLIC_IP` | Cloudflare trace / unset | Override public IP detection (both collectors) |
| `FIND_STATE_DIR` | `${XDG_STATE_HOME:-$HOME/.local/state}/find` | Collector lock, response temp, `wifi.json`, `ack.json` |
| `FIND_LIGHTWEIGHT` | `0` | `1` reuses cached Wi-Fi scan; `--wake` / `locate_now` force `0` |

---

## 3. Deployment from zero

### 3.1 Prerequisites

On the carrier host (`carrier-a`):

- Docker Engine + Compose plugin, and the external `proxy` network already created
  (`docker network inspect proxy`).
- Traefik running on the `proxy` network with `websecure` and certresolver `myresolver` configured,
  plus DNS A/AAAA records for `find.example.com` (and `fmd.example.com` if used as an operator
  alias) pointing to the carrier's ingress.
- A Fluid checkout with `carrier-a` declared in `assets/infras.json` and listed in `carriers` for
  `find` in `assets/stacks.jsonc`; `FLUID_DEPLOY_TOKEN` set in `assets/.env` for authenticated
  snapshot transport; `FLUID_VAULT_PASSPHRASE` for encrypted backups.
- For optional external DNS resolution: outbound access to `api.beacondb.net` (port 443) from the
  container, and to `cdn.jsdelivr.net`, `tile.openstreetmap.org`, `server.arcgisonline.com` from
  operator browsers.

### 3.2 Carrier preparation and credentials

```sh
cd "$FLUID_ROOT"
git pull --ff-only
fluid ready
fluid status peers

cd assets/compose/find
cp .env.example .env
chmod 600 .env
```

Generate the admin password hash **from this directory** so `app.hash_password` is importable. The
helper avoids putting the password in `argv`:

```sh
python3 -m app.hash_password                    # interactive prompt + confirm
printf '%s\n' '<strong-password>' | python3 -m app.hash_password --stdin
```

Accepted hash formats (`app/auth.py`):

- `pbkdf2_sha256:600000:<salt-hex>:<digest-hex>` (default output of `hash_password`)
- `scrypt:<N>:<r>:<p>:<salt-hex>:<digest-hex>` where `N ∈ {32768,65536,131072}`, `r=8`,
  `1 <= p <= 4`, `N*p >= 131072`; salt 16–64 bytes, digest 32 bytes.

Edit `.env` with at least:

```sh
FIND_HOST=find.example.com
FMD_HOST=fmd.example.com
FMDN_BIND_ADDR=127.0.0.1:4321
FIND_ADMIN_USERNAME=<private-admin-username>
FIND_ADMIN_PASSWORD_HASH=<hash from app.hash_password>
FIND_CARRIER_HOST=carrier-a
TZ=UTC
```

Use the **same credentials on every carrier** that may hold the `find` lease, and keep `.env` out of
Git. `find` starts with zero collector credentials and fails `/ready` until admin credentials exist.

### 3.3 Optional City MMDB mount

`FIND_MMDB_PATH` needs a read-only mounted database; `compose.yaml` has no `/geo` bind by default and
the container filesystem is read-only. Add a bind mount to the `find` service and point at the path:

```yaml
    volumes:
      - ./config.yaml:/app/config.yaml:ro
      - ./geo:/geo:ro
      - find_data:/data
```

```sh
FIND_MMDB_PATH=/geo/GeoLite2-City.mmdb
```

The file must be readable by UID/GID `10001`. `app/main.py` opens it with `maxminddb` at startup
and closes it on shutdown.

### 3.4 Ingress and launch

Validate the compose file, then place through Fluid (single-writer, manual adoption):

```sh
cd "$FLUID_ROOT"
docker compose -p fluid-find -f assets/compose/find/compose.yaml config --no-env-resolution --quiet
fluid place find                 # or: fluid place --soft find
fluid status find
```

Configuration details enforced by the stack:

- Traefik routes `Host(find.example.com)` on `websecure` to `find:8080` with certresolver
  `myresolver`, `find-headers` and `find-ratelimit` (60 avg / 30 burst).
- `find-fmd` and `find-fmdn-bridge` are on `proxy` with `traefik.enable=false`; no host ports are
  published.
- Find is `single-writer` with `auto_adopt: false`: a standby never starts with an empty or
  out-of-date database after a lease expires. Use `fluid place --force --yes find` only after
  fencing the previous holder (§11).

### 3.5 Admin login and enrollment

1. Open `https://find.example.com`. Log in with `FIND_ADMIN_USERNAME` and the password used to
   generate `FIND_ADMIN_PASSWORD_HASH` (replace the pre-filled `admin`).
2. **Manage → Devices & tags**: create a device. Categories: `phone`, `tablet`, `laptop`,
   `desktop`, `workstation`, `server`, `router`, `iot`, `other`, `tracker`, `tag`, `ble_tag`,
   `fmdn_tag`, `vehicle`. `expected_interval_s` defaults to 900 s (15–604 800 s). For a `ble_tag`,
   set `beacon_id` to the exact broadcast ID the observer reports (MAC or consistent
   iBeacon/Eddystone identifier); beacon IDs are only accepted on `ble_tag` and are casefolded.
3. **Manage → Tokens**: select the device scope, create a token, and **copy it immediately** — only
   its SHA-256 digest and 12-character prefix are stored. Store it privately on the device.
4. **Manage → Connectors** (external feeds): create a connector bound to a target device and
   protocol (`owntracks`, `osmand`, `fmdn`, `fmd`), optionally with an exact `external_id`, then
   create a **connector-scoped** token. Changing a connector's protocol, device or external ID
   revokes all of its active tokens. Connector tokens can only submit their configured protocol.
5. **Manage → Locations**: optionally create manual network anchors (BSSIDs, gateway MAC, public IP)
   from a device's captured telemetry. Manual anchors require ≥1 shared BSSID; auto-learned anchors
   require ≥2.
6. **Manage → Connectors → Setup snippets**: generates curl snippets using the current dashboard
   origin. **Manage → Activity** shows admin events; Fleet view shows freshness and queued commands.
   Deleting a device cascades to its history, commands, connectors and tokens.

---

## 4. Geolocation waterfall (zero hardcoding)

`app/routes.py:apply_report` resolves a fix in a strict order via `app/geo.py:Resolver`. Every stage
is optional and keyed off actual telemetry; no coordinates are hardcoded in the app.

| Order | Stage | Source label | Exact behavior |
| --- | --- | --- | --- |
| 1 | **Primary fix** | `gps`, or `fmd` / `fmdn` | If `lat` is present (and `lon` paired), uses the reported coordinates directly. For `checkin`/`owntracks`/`osmand` channels the source is `gps`; for connector ingest on `fmd` / `fmdn` the source is the channel name. Primary wins over BeaconDB, witnesses, anchors and coarse estimates. |
| 2 | **BeaconDB Wi-Fi** | `beacondb` | Enabled by default. Only when no primary fix, `bssids` non-empty, `FIND_BEACONDB_ENABLED=true`, and one of **4 concurrent semaphore slots** is free. POSTs minimal `{wifiAccessPoints: [{macAddress, signalStrength}], considerIp: false}` to `FIND_BEACONDB_URL` with `Accept-Encoding: identity`, `User-Agent: Fluid-Find/1.0`, `trust_env=False` (no proxy env), `follow_redirects=False`. Bounded by `FIND_BEACONDB_TIMEOUT_S` (2 s) and 16 KiB response cap. On failure/timeout, falls through to the next stage. [BeaconDB privacy notice](https://beacondb.net/privacy/) |
| 3 | **Phone-witness** | `phone-witness` | Looks for `source='gps'` reports from `phone`/`tablet` devices within **±600 s** of the report timestamp, ordered by closest time. Requires ≥2 distinct shared BSSIDs, a shared SSID with `network_type=hotspot` on either report, the same SSID, or the same global `public_ip`. Accuracy floor 30 m (BSSIDs/hotspot) or 150 m (SSID/public IP), raised to the phone's accuracy if larger. A newly arriving GPS phone fix **backfills** recent `checkin` reports with `source IS NULL OR source IN ('ip','derp')` in the same ±600 s window, and re-propagates their BLE witnesses. |
| 4 | **Network Anchors** | `anchor` | Manual anchors (≥1 shared BSSID) checked before auto-learned anchors (≥2 shared BSSIDs, and only if report `ts >= updated_at - 600`). Otherwise first matching `gateway_mac` or global `public_ip` anchor. Anchors sorted `auto_learned ASC, updated_at DESC`. Phone/tablet GPS fixes with `accuracy_m <= 150` auto-learn/update an anchor (`auto_<device_id[:12]>`) from BSSIDs, SSID, gateway MAC and public IP. |
| 5 | **BLE witness propagation** | `ble-witness` | When a report with a fix contains `ble_beacons`, registered `ble_tag` devices whose `beacon_id` matches (casefolded) receive a report on channel `ble:<observer_id>` using the strongest RSSI. Distance hint `10^((-59 - rssi)/20)` m; accuracy `max(10, observer_accuracy) + distance`. Attribution records observer, RSSI, distance hint and observer source. A coarse observer fix produces a coarse tag fix; backfill upgrades both. |
| 6 | **Local MaxMind City MMDB** | `ip` | Only if `FIND_MMDB_PATH` is set and `public_ip` is global. Accuracy floor `max(1000, (accuracy_radius or 25) * 1000)` metres. |
| 7 | **Tailscale DERP region** | `derp` | Only if `FIND_DERP_ENABLED=true`, no `ip` fix was produced, and `derp_region` matches a numeric ID or code in `app/derp.json`. Display accuracy `500 000` m (500 km radius); attribution shows the region code. [Tailscale DERP regions](https://tailscale.com/docs/reference/derp-servers) |

**Precedence nuances to remember:**

- A global `public_ip` always takes precedence over `derp_region` (stage 6 before 7). Private or
  non-global IPs are ignored by both anchor IP matching and coarse lookup.
- BeaconDB can return `beacondb` even when `derp_region` is also present; if BeaconDB fails or is
  disabled, the same report falls through to witness/anchor/coarse and may resolve as `derp`.
- `fmd` / `fmdn` primary fixes supply coordinates but do **not** act as phone witnesses or
  auto-learn anchors (those queries require `source='gps'`).
- `public_ip` fallback: if a report omits `public_ip`, `apply_report` uses the global IP from
  `cf-connecting-ip` or the first `x-forwarded-for` entry. Send explicit `public_ip` from collectors
  for trustworthy network anchoring.
- Report and location ages are computed **separately**: `fresh` < `fresh_max_seconds` (20 min),
  `stale` < `stale_max_seconds` (2 h), `old` ≥ `stale_max_seconds`, `unknown` if never reported.

---

## 5. Ingest endpoints and wire formats

All ingest uses a `find_` token (Bearer, or Basic with username `find` and the token as password for
`owntracks` and `osmand`). Keep credentials in headers, never in URLs or proxy logs.

| Client | Endpoint | Method / body |
| --- | --- | --- |
| Sovereign check-in | `POST /api/v1/checkin` | JSON `Report`; Bearer device token |
| OwnTracks HTTP | `POST /ingest/owntracks` | `location` updates fix; `beacon`, `transition`, `status`, `waypoints`, `waypoint`, `lwt`, `card`, `cmd` return `200 []` and log activity. External ID `tid` or `X-Limit-D`; Basic auth `find:<token>` |
| Traccar OsmAnd | `GET` or `POST /ingest/osmand` | Query params, JSON, or form data with `id`/`deviceid`, `lat`, `lon`, optional `timestamp`, `accuracy`, `hdop`, `batt`, `speed`; `valid=false` → 422 |
| Google Find Hub bridge | `POST /ingest/fmdn` | JSON from Web UI forwarder / exporter; connector token |
| FMD Server bridge | `POST /ingest/fmd` | Decoded synced location from a trusted FMD client/exporter; connector token |

`Report` fields (all optional, unknown fields rejected): `device_id` (optional ownership assertion),
`ts` (ISO 8601 UTC — naive timestamps treated as UTC — or Unix seconds/milliseconds; must not be
in the future by >60 s nor older than `FIND_HISTORY_DAYS`), `lat`, `lon` (always paired),
`accuracy_m`, `battery_pct` (0–100), `charging`, `ssid`, `bssids` (`[{mac, rssi}]`, max 64, RSSI
−127..0), `ble_beacons` (`[{id, name?, rssi}]`, max 64), `gateway_mac`, `public_ip`, `derp_region`
(region ID or code), `lid_state` (`open`/`closed`/`unknown`), `uptime_s`, `network_type`.
Deduplication key is `UNIQUE(device_id, ts, channel)`; supplying `ts` makes retries idempotent.

```sh
curl --fail-with-body "https://find.example.com/api/v1/checkin" \
  -H "Authorization: Bearer $FIND_TOKEN" -H 'Content-Type: application/json' \
  --data '{"lat":10.25,"lon":20.5,"accuracy_m":15,"battery_pct":84,"charging":false}'
```

`fmdn` / `fmd` adapters accept `device_id`, `tag_id`, `tracker_id`, `id`, or `deviceId`; `lat` /
`latitude`, `lon` / `lng` / `longitude`; `ts` / `timestamp` / `time` / `fix_time` /
`google_timestamp`; `accuracy_m` / `accuracy` / `gps_accuracy`; `battery_pct` / `battery` /
`battery_level` / `batteryLevel`; `ssid` / `wifi_ssid`; plus optional `name` / `device_name` and
`status`. A complete coordinate fix is required (`422` otherwise). [OwnTracks HTTP documentation](https://owntracks.org/booklet/tech/http/) · [Traccar OsmAnd protocol](https://www.traccar.org/osmand/)

---

## 6. Collectors and command delivery

### 6.1 Real-time Linux SSE agent (recommended)

`GET /api/device/stream` is a Bearer-authenticated, **device-scoped** SSE stream (`text/event-stream`,
`X-Accel-Buffering: no`; connector tokens get `403`).

- `CommandBus` (`app/command_bus.py`) fans out committed commands in memory with an
  `asyncio.Queue(maxsize=128)` per device; SQLite `commands` remains the durable queue. Delivery to
  a connected agent is typically **<100 ms**.
- On connect, the stream replays all pending, unexpired commands from SQLite (`event: command`),
  deduplicating against live bus publishes. It emits `: connected` when there is no backlog.
- `: keepalive` is sent every **25 s**. On every event and every keepalive the stream re-validates
  the token hash against SQLite, so revoked tokens disconnect promptly.
- If a subscriber's queue fills (slow client), it is drained and sent a `None` sentinel that closes
  the stream so the agent reconnects and recovers from SQLite.

`clients/find-agent.py` (Python 3.9+, standard library only) runs two threads:

- **scheduler**: heartbeats every `FIND_HEARTBEAT_S` (180 s), full scan every
  `FIND_FULL_CHECKIN_S` (600 s) by launching `linux-checkin.sh`.
- **listener**: maintains the SSE connection with exponential reconnect backoff (2→30 s) and runs
  `linux-checkin.sh --wake` on any `WAKE_COMMANDS` event (`locate`, `locate_now`, `ring`,
  `lost_mode`, `lock_notice`, `cancel`). `--wake` executes `find_init && find_process_commands`
  without a redundant check-in.

Run it as the desktop user with access to the audio session:

```sh
install -m 755 clients/common.sh clients/linux-checkin.sh clients/find-agent.py "$HOME/bin/"
install -d -m 700 "$HOME/.config/find"
install -m 600 /dev/null "$HOME/.config/find/client.env"
# Edit "$HOME/.config/find/client.env" (mode 600) with your editor:
#   FIND_URL=https://find.example.com
#   FIND_TOKEN='<device token from Manage>'
#   # FIND_NETWORK_TYPE=hotspot
#   # FIND_RING_FILE=/path/to/local/alarm.ogg
"$HOME/bin/find-agent.py"
```

Systemd user service (`~/.config/systemd/user/find-agent.service`):

```ini
[Unit]
Description=Find real-time collector agent
After=network-online.target

[Service]
Type=simple
ExecStart=%h/bin/find-agent.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now find-agent.service
```

### 6.2 Linux Bash collector and systemd timer (fallback)

`clients/linux-checkin.sh` sources `clients/common.sh` from the same directory. Required tools:
Bash, `curl`, `jq`, `timeout`, `flock`. Install both scripts in the same private bin directory and
source the same mode-600 `client.env`.

`collect` gathers: battery/charging from `/sys/class/power_supply`, active SSID and network type
from `nmcli`, `derp_region` from `tailscale status --json` (`.Self.Relay`), `public_ip` from
`FIND_PUBLIC_IP` or `https://www.cloudflare.com/cdn-cgi/trace`, `gateway_mac` from
`ip neigh`, `lid_state` from `/proc/acpi/button/lid`, `uptime_s` from `/proc/uptime`, up to 64
`bssids` from `nmcli` (rescan yes, fallback no), and `ble_beacons` from
`FIND_BLE_SCAN_COMMAND` (executable, 8 s timeout, JSON array) or `FIND_BLE_SCAN=true` with
`bluetoothctl` (7 s timeout).

`FIND_LIGHTWEIGHT=1` reuses `$FIND_STATE_DIR/wifi.json` when SSID, gateway and gateway MAC are
unchanged and the cache is younger than `FIND_FULL_CHECKIN_S`; otherwise a full scan runs and the
cache is refreshed atomically. `common.sh` takes a non-blocking `flock` on
`$FIND_STATE_DIR/collector.lock` (a concurrent run exits 0), passes the token via `curl --config -`
so it never appears in `argv`, and writes acknowledgements atomically to `ack.json` before moving
on; if the collector stops mid-action, the next run reports `"Collector interrupted during execution"`.

`ring` temporarily unmutes and raises volume via `wpctl` or `pactl` (restoring on exit), sends a
desktop notification, plays `FIND_RING_FILE` in a loop via `paplay`/`pw-play`, and falls back to
`speaker-test -t sine -f 880 -c 1`. `lost_mode` / `lock_notice` call `notify-send -u critical`.

Timer fallback (`~/.config/systemd/user/find-checkin.service` and `find-checkin.timer`):

```ini
# find-checkin.service
[Unit]
Description=Find periodic collector
After=network-online.target

[Service]
Type=oneshot
ExecStart=%h/bin/linux-checkin.sh
```

```ini
# find-checkin.timer
[Unit]
Description=Run Find collector every 15 minutes

[Timer]
OnCalendar=*:0/15
Persistent=true
WakeSystem=true

[Install]
WantedBy=timers.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now find-checkin.timer
```

`WakeSystem=true` requires RTC wake support and logind permission to wake the system; run the
service under the collector's user with access to the audio session. Command delivery resumes once
the network is up.

### 6.3 Termux collector (Android alternative)

Install Termux:API from the same source as Termux, then:

```sh
pkg install termux-api curl jq coreutils util-linux
```

Grant precise/background location, Wi-Fi scanning and notifications in Android settings. Set
`FIND_RING_FILE` for a local alarm track and test playback/vibration. The collector reads
`termux-location -p gps` (fallback `network`, accepts fixes with `elapsedMs <= 120000`),
`termux-battery-status`, `termux-wifi-connectioninfo`, `termux-wifi-scaninfo`; `ring` raises the
alarm stream to maximum, vibrates and plays the tone.

Schedule the collector with a **persisted 15-minute job** through the
`find-termux-checkin` wrapper (which sets the collector environment and invokes
`termux-checkin.sh`):

```sh
termux-job-scheduler --script "$HOME/bin/find-termux-checkin" \
  --period-ms 900000 --persisted true --battery-not-low false
```

`--persisted true` keeps the job across reboots and `--battery-not-low false`
allows it to run under Battery Saver; keep `FIND_URL` / `FIND_TOKEN` in the
mode-600 `client.env` read by the wrapper. Use Android battery controls
(**Do not optimize / Unrestricted** for Termux) if the OS still defers background
jobs. Pair this with OwnTracks **Move mode** (interval `600` s, minimal
displacement `0` m, §8.1) so a stationary indoor or screen-off phone keeps
emitting periodic fixes and stays **Fresh** even with Battery Saver enabled.

### 6.4 Command contract

Administrators queue `ring` (`duration_s` 1–120), `locate_now`, `lost_mode` (`enabled`, `message`),
`lock_notice` (`message`), and `cancel` via `POST /api/admin/devices/{id}/command`; the command is
immediately published to `CommandBus`.

Collectors claim work with `GET /api/v1/commands/next` (HTTP `204` when none) and acknowledge with
`POST /api/v1/commands/{id}/ack` and `{"status":"executed"|"failed","detail":"…"}`. Claims are
re-deliverable after a **180 s** delivery lease, unclaimed commands expire after **7 days**, and
acknowledgements are idempotent. `cancel` marks pending commands cancelled and cannot undo an
action already running. `lost_mode` records the desired state on the device separately from the
command execution result. These commands apply to devices running a Find collector; for third-party
trackers use the bridge's native ring/recovery channel.

---

## 7. Device capabilities and UI actions

`device_capabilities(category, fmd_upstream, live_connected)` in `app/routes.py` determines the
buttons shown in the device detail panel:

| Category | Capabilities |
| --- | --- |
| `laptop`, `desktop`, `workstation` | `ring_native`, `locate`, `lost_mode`, `lock_notice` |
| `phone`, `tablet` **with** `FIND_FMD_UPSTREAM` | `ring_fmd`, `locate_fmd`, `lost_mode`, `lock_notice`, plus `ring_native` **only while live SSE is connected** |
| `phone`, `tablet` **without** FMD upstream | `ring_native`, `locate`, `lost_mode`, `lock_notice` |
| `server`, `router`, `iot`, `other` | `locate`, `lost_mode`, `lock_notice` — **no Ring** |
| `tracker`, `tag`, `ble_tag`, `fmdn_tag`, `vehicle` | `locate` only |

UI behavior (`www/app.js`):

- **Ring Device**: if `ring_native` is present, queues a `ring` command using the duration selector
  (10 / 20 / 30 / 60 / 120 s); if `ring_fmd` is present (phone with FMD and no live SSE), opens the
  **FMD · Ring & Locate** modal at `/fmd/` instead.
- **Locate Now**: if `locate_fmd` is present, opens the FMD modal; otherwise queues `locate_now`
  (which forces a full collector scan and requires a non-null fix to succeed).
- **Lost mode** toggles `devices.lost_mode`; **Lock notice** queues a `lock_notice`;
  **Cancel pending** appears only when commands are pending. A `Live SSE` badge appears when
  `/api/device/stream` is connected for that device.

---

## 8. Android setup

### 8.1 OwnTracks HTTP (battery-friendly heartbeat)

Create an OwnTracks connector and token in **Manage → Connectors / Tokens**, then configure
OwnTracks HTTP mode with URL `https://find.example.com/ingest/owntracks`, Basic auth username
`find` and password equal to the token. Set the heartbeat to **10 minutes** (`ping=10` in the
OwnTracks client config) and set the client's tracker ID (`tid`) to match the connector's
`external_id` if one is configured. `location` messages update the fix; `_type` auxiliary messages
(`beacon`, `transition`, `status`, `waypoints`, `waypoint`, `lwt`, `card`, `cmd`) are accepted with
`200 []` and logged as events.

Use **Move mode** with interval **600 s** and minimal displacement **0 m** rather than
displacement-only reporting: a stationary indoor or screen-off phone with Battery Saver
enabled still emits a fix every 10 minutes, so it remains **Fresh** instead of drifting to
Stale. Exempt OwnTracks from Android battery optimization if the OS defers its timer.

### 8.2 FMD Android on the unified `/fmd/` sidecar

1. Ensure `find-fmd` is up (`Manage → Connectors` shows **Unified FMD Server · Online**). The
   registration URL shown by the dashboard is `https://find.example.com/fmd` (serve `/fmd/`).
2. Set up FMD Android: location permission, background operation, and registration against that URL
   with your FMD credentials. FMD Server stores encrypted reports; a trusted FMD client or exporter
   decodes them and POSTs to `POST /ingest/fmd` with an `fmd` connector token, e.g.
   `{"device_id":"tracker-1","latitude":10.25,"longitude":20.5,"accuracy":15,"battery":90}`.
   FMD credentials stay with the FMD client.
3. Configure **ntfy UnifiedPush** as the foreground service transport for reliable wake-ups.
   The `find-fmd` service in `compose.yaml` sets
   `net.ipv6.conf.eth0.disable_ipv6=1` and `net.ipv6.conf.default.disable_ipv6=1` to avoid
   dead-IPv6 timeouts to push relays (e.g. ntfy.sh / UnifiedPush). **Never use
   `net.ipv6.conf.all.disable_ipv6=1`**: `fmd-server` binds its metrics listener on
   `[::1]:9100`, which requires loopback IPv6.
4. Grant battery exemptions in Android: **Do not optimize / Unrestricted** battery, plus
   Notification, Overlay and Do Not Disturb permissions as required by FMD Android's foreground
   push flow.
5. Configure **SMS emergency access** *before* you need it: set an allowed sender or SMS password
   with only the commands you want, e.g. `fmd locate gps` and `fmd ring 20`. SMS is an independent
   recovery channel when mobile data is unavailable. [FMD Server setup](https://fmd-foss.org/docs/fmd-server/overview/) · [FMD Android commands](https://fmd-foss.org/docs/fmd-android/overview/)

### 8.3 Termux collector alternative

See §6.3. Use a device-scoped token (not an FMD connector token), `FIND_URL=https://find.example.com`,
and schedule the `find-termux-checkin` wrapper → `termux-checkin.sh` at 15-minute intervals with
`--persisted true --battery-not-low false`. This gives native GPS/network/Wi-Fi/BLE
telemetry and native ring/lost-mode commands alongside FMD, and keeps a stationary
screen-off phone Fresh under Battery Saver when paired with OwnTracks Move mode (§8.1).

---

## 9. Google Find Hub Bridge setup

The `find-fmdn-bridge` sidecar runs `ghcr.io/p6g9yhk6/googlefindmytools:latest` with
`fmdn_data:/data` (`GFMT_DATA_DIR`), `PUID=1000`, `PGID=1000`, and no published host port. It is
reachable only through Find's admin-gated proxy over the `proxy` network.

1. Log in to Find and open **Manage → Connectors → Open Find Hub Bridge**
   (`/api/admin/bridges/fmdn/`). The proxy requires an active Find admin session; HTML/JS/CSS
   root-relative asset links are rewritten under `/api/admin/bridges/fmdn`, and proxied POSTs use
   strict same-origin checks.
2. Complete the **two-step Google sign-in** and **E2EE confirmation** inside the embedded Web UI
   (or via its **VNC** tab / `/vnc/`). Google credentials, `secrets.json`, identity cache and
   cached keys live in `fmdn_data:/data` — keep them out of all Git checkouts and restrict access to
   the Docker volume.
3. Open **Forwarding** → **Add Custom HTTP endpoint** → JSON POST:
   - Target URL inside the `proxy` network: `http://find:8080/ingest/fmdn` (Find's container name
     is `find`). From outside the Docker network use `https://find.example.com/ingest/fmdn`.
   - Header: `Authorization: Bearer <fmdn connector token>` and `Content-Type: application/json`.
   - Create **one connector per target device** in Find, bound to protocol `fmdn`, and one
     connector-scoped token per connector (optionally with exact `external_id`).
   - Select the tracker to forward and enable the schedule. Use the upstream forwarder preview to
     verify the rendered JSON (especially tracker names with punctuation). Send only completed
     coordinate reports.
   - **In `/data/devices.yaml` (bridge volume `fmdn_data`), set an explicit tracker `device_id`
     UUID per device** (e.g. `<device-uuid>`), not a literal / unexpanded `{{device_id}}` token.
     Otherwise `POST /ingest/fmdn` returns `403 Token scope does not permit this report` because
     the connector-scoped token cannot match the unrendered identifier.

```json
{
  "device_id": "{{tracker_id}}",
  "name": "{{device_name}}",
  "lat": {{latitude}},
  "lon": {{longitude}},
  "accuracy": "{{accuracy_m}}",
  "timestamp": {{google_timestamp}},
  "battery": "{{battery_pct}}",
  "status": "{{status}}"
}
```

For CLI-only GoogleFindMyTools, send the same JSON record from your local exporter after it
receives a decoded fix. [GoogleFindMyToolsWebUi forwarding source](https://github.com/P6g9YHK6/GoogleFindMyToolsWebUi/tree/main/webui/forwarders)

### 9.1 Proxy routes and noVNC details

Find proxies the bridge's HTTP and WebSocket surfaces only for an authenticated admin session:

| Route | Upstream | Auth |
| --- | --- | --- |
| `/api/admin/bridges/fmdn` and `/api/admin/bridges/fmdn/{path}` | `FIND_FMDN_UPSTREAM` + prefix rewriting (`X-Forwarded-Prefix`, `Location`, HTML attributes, JS/CSS literals) | Admin session + strict same-origin on mutations |
| `/vnc/{path}` (`GET`, `HEAD`) | `vnc/{path}` | Admin session |
| `/websockify`, `/vnc/websockify`, `/api/admin/bridges/fmdn/websockify` | `vnc/websockify` | Admin session cookie |
| `/ws/{path}`, `/api/admin/bridges/fmdn/ws/{path}` | `ws/{path}` | Admin session cookie |

WebSocket routes authenticate using the **`__Host-find_session` cookie constant** from `app/auth.py`
— no session token in the URL. The handler checks the cookie's SHA-256 digest, expiry and
`credential_version`, closes with `1008` on missing/invalid subscriber identity, `1011` when the
upstream is unavailable, and forwards `Sec-WebSocket-Protocol` subprotocols. The bridge CSP permits
OSM tiles, inline scripts and `wss:` so noVNC's canvas/WebSocket transport works.

Upstream image notes: ensure `chrome_crashpad_handler` has the executable bit (`+x`) and start
`x11vnc` with `-forever` if you rebuild or reconfigure the sidecar; otherwise the embedded VNC tab
will fail to reconnect after a browser reload.

---

## 10. Operations, backup and disaster recovery

### 10.1 Normal operation

- Active carrier stores `find.db` in the `fluid-find_find_data` named volume (SQLite WAL).
- `fluid snapshot find` snapshots **committed transactions** with the SQLite backup API while Find
  is running, producing a standalone `find.db` archive (WAL/SHM sidecars excluded), and streams it
  over authenticated peer HTTP transport to configured successors. `assets/stacks.jsonc` sets
  `replication.mode=snapshot`, `interval_sec=300`, `keep=2`. A 2-copy retention cap applies per backup across the local backup dir + colocated `.Trash-*`/`.rclone-trash`/configured `backup_dir` + remote live/trashed, using direct permanent deletion (`Path.unlink`, `rclone deletefile ... --drive-use-trash=false`, `rclone delete --drive-trashed-only --drive-use-trash=false --include "<backup_prefix>/**"`) and never emptying general user trash; all frequencies unchanged.
- Set `FLUID_DEPLOY_TOKEN` in the Fluid environment (`assets/.env`) for snapshot transport auth.
- `fluid backup find` uses the encrypted `sqlite-volume` backup spec (`encrypt: true`,
  `rclone_subdir: Find`) driven by `fluid-backup.timer`. Restrict access to all snapshot
  directories and backups: they contain device location history.

### 10.2 Failover and carrier move

Find is `single-writer` with `auto_adopt: false`. Never start a second writer and never place on a
standby with an empty or out-of-date database.

1. **Quiesce** device traffic (stop collectors and external forwarders) before a planned move.
2. On the current holder, capture and verify a final `fluid snapshot find`.
3. Release the current holder through Fluid (`fluid release find`), confirming the lease is cleared.
4. On the target, place Find through Fluid (`fluid place find` / `fluid place --force --yes find`
   only after confirming the old holder is fenced). Verify `/ready`, the admin login, and the latest
   expected report before resuming collectors.

### 10.3 Restore from snapshot or encrypted backup

After a failure, verify the previous holder is fenced and identify the **newest complete** snapshot
or encrypted backup. While the target container is down:

```sh
# Example: restore a standalone find.db archive into the Find volume.
# Preserve existing find.db, find.db-wal and find.db-shm together before overwriting.
docker run --rm -v fluid-find_find_data:/data -v /var/tmp/find-restore:/restore:ro \
  alpine:3.20 sh -c 'cp /restore/find.db /data/find.db && chown 10001:10001 /data/find.db && chmod 600 /data/find.db'

docker run --rm -v fluid-find_find_data:/data alpine:3.20 \
  sh -c 'apk add --no-cache sqlite && sqlite3 /data/find.db "PRAGMA quick_check;"'
```

Restore into the Find volume with **container UID/GID `10001`** and run `PRAGMA quick_check` on the
restored file. Then place Find through Fluid on the target, verify `/ready` and the latest expected
report, and resume device traffic.

**Caution:** restoring a snapshot can roll back recently revoked tokens or replay old queued
commands. Review tokens and pending commands in the activity feed before resuming collectors.
Recovery time and potential data loss are bounded by snapshot age and the `FIND_HISTORY_DAYS`
retention window.

---

## 11. Verification

Run from the Fluid root:

```sh
make check
uv run pytest -q --timeout=60 assets/compose/find/tests/
docker compose -p fluid-find -f assets/compose/find/compose.yaml config --no-env-resolution --quiet
```

Live smoke checks against the placed stack:

```sh
curl -fsS https://find.example.com/health          # {"status":"ok"}
curl -fsS https://find.example.com/ready           # {"status":"ready"}

# Admin login (returns {"csrf": "..."}; cookie jar kept mode 600)
umask 077
curl -fsS -c /var/tmp/find-cookies -H 'Content-Type: application/json' \
  --data "{\"username\":\"$FIND_ADMIN_USERNAME\",\"password\":\"$FIND_ADMIN_PASSWORD\"}" \
  https://find.example.com/api/admin/login

CSRF=$(curl -fsS -b /var/tmp/find-cookies https://find.example.com/api/admin/session | jq -r .csrf)
curl -fsS -b /var/tmp/find-cookies -H "X-CSRF-Token: $CSRF" https://find.example.com/api/admin/bridges
curl -fsS -b /var/tmp/find-cookies -H "X-CSRF-Token: $CSRF" https://find.example.com/api/admin/meta

# Device check-in with a newly created device token
curl --fail-with-body "https://find.example.com/api/v1/checkin" \
  -H "Authorization: Bearer $FIND_TOKEN" -H 'Content-Type: application/json' \
  --data '{"lat":10.25,"lon":20.5,"accuracy_m":15,"battery_pct":84,"charging":false}'
```

The test suite (`tests/test_find.py`) exercises HTTP routes, lockout and forwarded-IP distrust,
CSRF and cookie flags, token scoping/revocation, freshness thresholds, device capabilities,
CommandBus and SSE backlog/keepalive/revocation, BeaconDB priority and timeout fallback,
phone-witness and backfill, BLE propagation, IP-before-DERP precedence, OwnTracks/OsmAnd/fmdn/fmd
ingest, command claim/ack, SQLite archive contents, and JS/Bash syntax.

For the full chronological engineering history — including tile-provider, DNS, subpath,
WebSocket-auth and volume-mount iterations — see [CHANGELOG.md](CHANGELOG.md).

---

## 12. Troubleshooting & known upstream gotchas

| Symptom | Cause / fix |
| --- | --- |
| `/ready` returns `503`, login returns `503` | Admin credentials missing or only one of `FIND_ADMIN_USERNAME` / `FIND_ADMIN_PASSWORD_HASH` set; check `.env` and the container logs. |
| `429 Too many login attempts` for several users | Lockout keys off the real TCP peer (§1.3); clients behind one reverse proxy share a bucket. Tune `FIND_LOCKOUT_ENABLED`, `FIND_LOCKOUT_ATTEMPTS`, `FIND_LOCKOUT_SECONDS` or wait out `Retry-After`. |
| `403 Cross-site request rejected` or `403 CSRF token required` | Admin mutations need `X-CSRF-Token` from login/session; `/api/admin/bridges/fmdn*` POSTs instead require strict same-origin (`Sec-Fetch-Site` / `Origin` / `Referer`). `Referrer-Policy: strict-origin-when-cross-origin` means cross-origin form posts will not carry a full Referer. |
| Proxied FMD UI actions fail / session not retained | FMD Server **0.16** uses root-relative `/api/v1/command` when mounted under `/fmd/`. Find adds compat routes `/api/v1/{command,commandLogs,picture,pictures,locations,location,push}`. Also note `_proxy_to` strips `Cookie` from forwarded requests, so upstream cookie-based FMD sessions are not relayed; use the FMD sidecar directly on the `proxy` network for cookie-dependent flows. |
| Map shows "Map tiles unavailable · offline grid" / OSM `403` | OSM tile servers reject `no-referrer` requests (`403`); the app's `Referrer-Policy: strict-origin-when-cross-origin` and CSP allow only `tile.openstreetmap.org`, `*.tile.openstreetmap.org`, `*.basemaps.cartocdn.com` and `server.arcgisonline.com`. Do not point tiles at an unconfigured Carto endpoint — Carto tile hosts require an API key and a matching CSP entry. Three tile errors (or no tile within 8 s) trigger the **Offline grid** fallback. |
| BeaconDB never contributes a fix | `FIND_BEACONDB_ENABLED=false`, no `bssids` in the report, a primary GPS/`fmd`/`fmdn` fix already won, all 4 concurrent Wi-Fi slots busy, or DNS/outbound 443 blocked. Compose has no custom `dns` (and uses `build.network: host`), so the container inherits Docker's host resolver chain; test resolution of `api.beacondb.net` from `find` and remember the HTTP client uses `trust_env=False` (proxy env vars are ignored). |
| `database is locked` under concurrent ingest | SQLite WAL with `busy_timeout=15000`, `timeout=15` and `BEGIN IMMEDIATE` serializes writers; sustained lock errors indicate a stalled external writer or a volume I/O problem. Check disk latency and long-running transactions. |
| noVNC black screen or CSP console errors | The bridge CSP allows inline scripts, `'unsafe-eval'`, `wss:` and OSM/Esri tiles. Confirm the WebSocket routes (`/vnc/websockify`, `/websockify`, `/api/admin/bridges/fmdn/websockify`, `/ws/*`, `/api/admin/bridges/fmdn/ws/*`) are reachable over `wss://` with the `__Host-find_session` cookie present (no token query parameter). Check `chrome_crashpad_handler +x` and `x11vnc -forever` upstream. |
| Google Find Hub forwarder 401 / 403 | Create a connector with protocol `fmdn`, a **connector-scoped** token, and matching `external_id`; device-scoped tokens and `/api/v1/checkin` are rejected for `/ingest/fmdn`. Use `http://find:8080/ingest/fmdn` inside the `proxy` network or `https://find.example.com/ingest/fmdn` externally. |
| `403 Token scope does not permit this report` on `POST /ingest/fmdn` | `/data/devices.yaml` of `find-fmdn-bridge` still contains an unexpanded `{{device_id}}` (or a wrong identifier). Declare an explicit tracker `device_id` UUID per device (e.g. `<device-uuid>`) matching the Find connector/token scope, then re-enable forwarding (§9). |
| Phone goes Stale while stationary / screen-off (Battery Saver) | Enable OwnTracks **Move mode** with interval `600` s and minimal displacement `0` m (§8.1) so stationary indoor/screen-off phones keep sending fixes, and pair it with the persisted Termux 15-minute check-in (§6.3). Exempt OwnTracks / Termux from battery optimization. |
| Termux scheduled checkin stops under Battery Saver | Register the persisted job with the `find-termux-checkin` wrapper: `termux-job-scheduler --script "$HOME/bin/find-termux-checkin" --period-ms 900000 --persisted true --battery-not-low false` (§6.3), and set **Do not optimize / Unrestricted** battery for Termux. |
| `find-fmd` push relays time out (ntfy.sh / UnifiedPush) | Dead IPv6 egress causes timeouts before IPv4 fallback. `compose.yaml` sets `net.ipv6.conf.eth0.disable_ipv6=1` and `net.ipv6.conf.default.disable_ipv6=1` on `find-fmd`; never use `net.ipv6.conf.all.disable_ipv6=1` because `fmd-server` binds metrics on `[::1]:9100` (§8.2). |
| `fmdn_data` credentials lost after redeploy | Google identity cache and E2EE material live in `fmdn_data:/data` (`GFMT_DATA_DIR`). Never recreate the volume without a verified backup of its contents. |
| SSE agent shows no `Live SSE` badge | `find-agent.py` requires an HTTPS `FIND_URL` and a device-scoped token (connector tokens get `403`). Verify `/api/device/stream` with `curl -N -H "Authorization: Bearer $FIND_TOKEN"`; check that the reverse proxy does not buffer `text/event-stream` (`X-Accel-Buffering: no` is set by Find). |
| Collector exits silently on schedule | `flock -n` on `$FIND_STATE_DIR/collector.lock` means an overlapping run exits `0` by design. Check for long `ring` actions or a stuck previous run. |
| Location stuck on `ip` or `derp` | No GPS, BeaconDB, phone witness or anchor matched. Add a phone/tablet with GPS on the same Wi-Fi, or create a manual network anchor in **Manage → Locations**; a phone GPS fix with `accuracy_m <= 150` auto-learns nearby BSSIDs. DERP regions are ~500 km coarse estimates, and global `public_ip` always beats DERP. |

---

## 13. History Explorer (unified location trails & playback)

The **History** button in the top bar opens the History Explorer: a unified, multi-device location
trail view with timeline playback and data export. It supersedes the per-device "History Trail"
control while keeping the legacy endpoint for compatibility.

**Controls (all visible text is human-readable, no raw second counts):**
- **Range** — quick presets `1h`, `6h`, `24h`, `7d`, `30d`, `90d`, `All`, plus exact `From` / `To`
  `datetime-local` fields (second precision). Seconds are kept only in JS config / `data-seconds`
  attributes; the range hint spells out the active selection (`Last 24 hours`,
  `All recorded history`, `Custom range`).
- **Devices** — multi-select checkboxes with trail colour swatches, `Select all` / `None`.
- **Sources** — human-named chips (`GPS`, `OwnTracks`, `OsmAnd`, `Find Hub`, `FMD`, `BeaconDB`,
  `Known location`, `Witness`, `IP estimate`, `Coarse region`); no chip selected means all sources.
- **Max accuracy (m)** and **Include no-fix** — strict accuracy cap (`accuracy_m <= value`, with
  unknown accuracy excluded) and optional reports without coordinates.
- **Load History** / **Clear Trail**, **Export** (`GPX`, `GeoJSON`, `CSV`, `JSON`), and the
  playback bar (`▶ Play` / `❚❚ Pause`, `1x` / `5x` / `20x`, scrubber, timestamp readout).
- Results show singular/plural fix counts, total trail distance in `km`, a human duration span
  (e.g. `2h 15m`, `5d 3h`), per-device source breakdowns, and popups with `±<n> m` accuracy.
  When tile servers are unavailable, trails render on the offline grid.

**API (admin session + CSRF):**
| Endpoint | Purpose |
| --- | --- |
| `GET /api/admin/history` | Unified structured payload: `from_ts`, `to_ts`, `total_points`, `devices[]` with `id`, `name`, `category`, `count`, `raw_count`, `distance_km`, `first_ts`, `last_ts`, `sources`, and ordered `points[]` (`ts`, `received_at`, `lat`, `lon`, `accuracy_m`, `source`, `battery`, `attribution`). |
| `GET /api/admin/history/export` | Same filters with `format=gpx\|geojson\|csv\|json` (default `geojson`) and `raw=true\|false` (default `true`); returns `Content-Disposition: attachment; filename="find-history_..."`. |
| `GET /api/admin/devices/{id}/history` | Backward-compatible flat `list[dict]` per device; accepts the same filters. |

Common query parameters: `from_ts` / `to_ts` (UNIX epoch seconds or ISO-8601; naive ISO is UTC),
`hours` (fallback range only when no explicit bounds are given), `device_ids` (comma-separated),
`sources` (comma-separated), `max_accuracy_m`, `include_no_fix=true`, `max_points` (default `5000`,
`0` = raw; downsampling always preserves endpoints). Ranges are inclusive to the second.

**Retention:** `FIND_HISTORY_DAYS` (config `history_days`, default **`365`**) prunes reports older
than the window; **`0` = unlimited** (no report age pruning, while sessions and login attempts are
still pruned). Invalid values (< `0`) fail startup. Increasing the window or setting `0` never
deletes existing history; decreasing it prunes old reports on the next prune cycle.
