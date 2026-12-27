# Find

Find is a self-hosted dashboard for recovering devices and tags you administer. Collectors send location and health reports over HTTPS. The dashboard shows their latest position, confidence, history and queued recovery actions.

## Provision a carrier

Set the intended hostname in `FIND_HOST`. Copy `.env.example` to a mode-600 `.env` on each carrier that will run Find. Set a private `FIND_ADMIN_USERNAME` and generate `FIND_ADMIN_PASSWORD_HASH` with `python3 -m app.hash_password` from this directory. The helper accepts interactive input or `--stdin`. Use the same credentials across carriers and keep them outside Git.

The stack uses Traefik's external `proxy` network, container port 8080, the HTTPS entrypoint and the existing certificate resolver. Configure hostname ingress before placement. Launch through `fluid place find` on a declared carrier. `/health` responds when the application is running. `/ready` also verifies usable admin configuration and database access.

Find starts with zero collector credentials. The login form pre-fills `admin`. Replace it with the configured username. Sessions expire after 12 hours by default and use a host-only Secure, HttpOnly, SameSite=Strict cookie. Mutating admin APIs require the `X-CSRF-Token` returned from login or the session endpoint. Admin credential rotation invalidates prior sessions. The default login lockout is five failures in five minutes. It keys off the real TCP peer, so users behind the same reverse proxy can share a lockout bucket. `FIND_LOCKOUT_ENABLED`, `FIND_LOCKOUT_ATTEMPTS` and `FIND_LOCKOUT_SECONDS` control this behavior.

## Enroll devices and tokens

1. Open **Manage → Devices & tags** and create a device. For a BLE tag, enter the broadcast ID your observer actually reports. Use a MAC address or a consistent iBeacon/Eddystone identifier from the observer.
2. Open **Tokens**, select the device, and copy the credential shown after creation. Store it privately on the device. Only its SHA-256 digest and a short display prefix are retained on the server.
3. For an external feed, create a connector bound to a target device and protocol, then create a token scoped to that connector. Optionally require an exact external tracker ID. Rebinding the connector revokes its previous tokens. Connector tokens can only submit ingest for their configured protocol.
4. Use **Connectors → Setup snippets** for commands with the current dashboard origin. The Fleet view and activity feed show check-in state and admin events. Delete a device to remove its history, commands, connectors and tokens from the current database.

### Sovereign check-in

Use a device token in `Authorization: Bearer …`. The token establishes the report owner. Set `device_id` only if you want to assert that it matches the owner. Reporting times accept ISO 8601 UTC and Unix timestamps in seconds or milliseconds. Supply a report timestamp when retrying to deduplicate it.

```sh
curl --fail-with-body "https://find.example.com/api/v1/checkin" \
  -H "Authorization: Bearer $FIND_TOKEN" -H 'Content-Type: application/json' \
  --data '{"lat":10.25,"lon":20.5,"accuracy_m":15,"battery_pct":84,"charging":false}'
```

Fields are optional. Send both coordinates together. Additional fields include `ssid`, `bssids` objects with `mac` and `rssi`, `ble_beacons` objects with `id`, optional `name`, and `rssi`, `public_ip`, `derp_region`, `lid_state`, `uptime_s`, and `network_type`.

### Location sources and privacy

- Native GPS or network coordinates take priority. Find can send nearby Wi-Fi MACs and signal strengths to BeaconDB when it needs a Wi-Fi fix. Set `FIND_BEACONDB_ENABLED=false` to disable these requests or set `FIND_BEACONDB_URL` to use another compatible endpoint. [BeaconDB privacy notice](https://beacondb.net/privacy/)
- A phone or tablet with a native fix can act as a witness within ten minutes on either side of the report. The two devices must share at least two distinct BSSIDs, or share an SSID with `network_type=hotspot` on one report. A newly arriving witness can update a recent unresolved or coarse report. The dashboard records the witness and match method.
- An enrolled BLE tag inherits its observer's fix with explicit attribution. RSSI distance is an approximate signal-strength hint. An observer's coarse position produces a coarse tag position.
- An optional City MMDB supplies local geolocation for a reported public IP. Mount the database read-only and set `FIND_MMDB_PATH` to its path inside the container. `FIND_DERP_ENABLED` controls the final relay-region estimate. DERP coordinates are relay regions with a 500 km display radius. [Tailscale DERP regions](https://tailscale.com/docs/reference/derp-servers)
- The dashboard ages check-ins and location fixes separately. Fresh is under 20 minutes, stale is under two hours, and old is two hours or more. Offline grid mode keeps marker selection, coordinates and trail playback available if map tiles fail. External map tiles can reveal the area being viewed to the tile provider. Choose **Offline grid** to view locations without requesting tiles.

### Standard and external ingest

| Client | Endpoint | Setup |
| --- | --- | --- |
| OwnTracks HTTP | `POST /ingest/owntracks` | Use a Bearer token if your client supports headers. For native HTTP mode, use Basic auth with username `find` and the token as password. `location` reports update the fix. `transition` and `beacon` messages log activity. If binding an external ID, use `tid` or the `X-Limit-D` header. |
| Traccar OsmAnd | `GET` or `POST /ingest/osmand` | Use Bearer or dedicated Basic auth over HTTPS. A client without auth-header support needs a trusted forwarder to add the header. Send `id` or `deviceid`, `lat`, `lon` and optional `timestamp`, `accuracy`, `hdop`, `batt`, `speed`. Use `accuracy` for meters. The API retains HDOP separately. |
| Google Find Hub bridge | `POST /ingest/fmdn` | Use a Find Hub connector token. Forward the external ID, coordinates and optional name, fix timestamp, accuracy, battery and status. |
| FMD Server bridge | `POST /ingest/fmd` | Use an FMD connector token. Forward a decoded synced location with an external ID, coordinates and optional accuracy, fix timestamp, battery and status. |

See the [OwnTracks HTTP documentation](https://owntracks.org/booklet/tech/http/) and [Traccar OsmAnd protocol](https://www.traccar.org/osmand/). Put ingest credentials in the Authorization header. Keep them out of URLs and reverse-proxy logs.

#### GoogleFindMyTools and Web UI

Run the optional bridge separately from Find. Complete Google authentication in that installation and keep its `secrets.json`, identity cache and credentials outside all Git checkouts. For the Web UI, open **Forwarding**, add a Custom HTTP endpoint, and configure a JSON POST to `https://find.example.com/ingest/fmdn` with the connector Bearer header. Select the tracker to forward and enable the schedule. Configure one connector mapping for each target device. The dashboard snippet supplies the JSON template. You can extend it with the upstream variables below. For CLI-only GoogleFindMyTools, send the same record from your local exporter after it receives a decoded fix.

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

Use the upstream forwarder preview to check the rendered JSON, especially tracker names with punctuation. Send only completed coordinate reports. [GoogleFindMyToolsWebUi forwarding source](https://github.com/P6g9YHK6/GoogleFindMyToolsWebUi/tree/main/webui/forwarders)

#### FMD Android and SMS fallback

Set up location permission and background operation in FMD Android, then register it with your own FMD Server. FMD Server stores encrypted reports. A trusted FMD client or exporter must decode them with your FMD credentials and POST a report such as `{"device_id":"tracker-1","latitude":10.25,"longitude":20.5,"accuracy":15,"battery":90}` to Find. The connector is an HTTP receiver for that exporter. FMD credentials stay with the FMD client.

For recovery without mobile data, configure SMS access in FMD Android before you need it. Grant an allowed sender or SMS password only the powers you need. With the default command keyword, test `fmd locate gps` and `fmd ring 20` with the appropriate FMD credentials. SMS is an independent recovery channel. [FMD Server setup](https://fmd-foss.org/docs/fmd-server/overview/) · [FMD Android commands](https://fmd-foss.org/docs/fmd-android/overview/)

## Collectors and command delivery

The dashboard uses `FIND_FRESH_MAX_SECONDS` and `FIND_STALE_MAX_SECONDS` for report and location age. The Manage header displays `FIND_CARRIER_HOST`, which falls back to the app's hostname when empty.

Place both the platform script and `common.sh` in the same private bin directory. The scripts need Bash, curl, jq, timeout and flock. Set the following in a mode-600 `~/.config/find/client.env`, or point `FIND_CLIENT_ENV` to a private file.

```sh
FIND_URL=https://find.example.com
FIND_TOKEN='<device token from Manage>'
# FIND_NETWORK_TYPE=hotspot
# FIND_RING_FILE=/path/to/local/alarm.ogg
```

**Linux.** Run `linux-checkin.sh` as the user with access to the desktop audio session. It reads the battery and lid state when available and uses NetworkManager and Tailscale if installed. Set `FIND_BLE_SCAN=true` for a short Bluetooth scan when BlueZ is available. If your observer has another BLE decoder, set `FIND_BLE_SCAN_COMMAND` to its executable path. It must output a JSON array containing beacon IDs and RSSI.

For real-time delivery, install `find-agent.py` next to the collector and run it with Python 3.9 or later under the same desktop user. For a systemd user service, set `ExecStart=%h/bin/find-agent.py` and `Restart=on-failure`. The agent listens for commands, reports every three minutes, and runs a full scan every ten minutes. Set `FIND_HEARTBEAT_S` and `FIND_FULL_CHECKIN_S` in the same client env file to change those intervals. A network change or a Locate Now command also triggers a full scan.

For a systemd user timer, set the service's `ExecStart=%h/bin/linux-checkin.sh` with `Type=oneshot`. Set `OnCalendar=*:0/15` and `Persistent=true` in the timer. A timer that wakes the machine needs RTC wake support and the system manager's `WakeSystem=true` permission. Run its service under the collector's user and provide access to the audio session. Command delivery resumes when the network is up.

**Termux.** Install Termux:API from the same source as Termux, then install `termux-api`, `curl`, `jq`, `coreutils`, and `util-linux` inside Termux. Grant precise/background location, Wi-Fi scanning and notifications as supported by Android. Set `FIND_RING_FILE` for a local alarm track and test playback and vibration on the device. Use the Android app's battery controls if the OS defers background jobs.

```sh
termux-job-scheduler --script "$HOME/bin/termux-checkin.sh" --period-ms 900000 --persisted true --battery-not-low false
```

**Commands.** Collectors claim commands using `GET /api/v1/commands/next` and acknowledge with `POST /api/v1/commands/{id}/ack` and `{"status":"executed","detail":"…"}` or `"failed"`. The Linux agent polls on a Bearer-authenticated `/api/device/stream` event as well as at check-in. HTTP 204 means no command is currently available. Claims are re-deliverable after three minutes and unclaimed commands expire after seven days. The supplied collectors persist an acknowledgement before moving on. If a collector stops mid-action, its next run reports the interruption. **Cancel pending** cancels queued actions and cannot undo actions already running. A lost-mode or lock-notice action displays a client notification. The dashboard records the desired lost-mode state and shows the separate execution result. These commands apply to devices running a Find collector. For third-party trackers, use their native ring/recovery channel.

## Data recovery across carriers

The active carrier stores `find.db` in the `fluid-find_find_data` named volume using SQLite WAL. `fluid snapshot find` snapshots committed transactions with the SQLite backup API while Find is running. Fluid sends the standalone database archive over the authenticated peer transport and keeps three recent snapshots per source. Set `FLUID_DEPLOY_TOKEN` in the Fluid environment for snapshot transport. The encrypted `fluid backup find` path uses Fluid's backup configuration and passphrase. Restrict access to all snapshot directories and backups because they contain device location history.

Find is manually adopted so a standby cannot start with an empty or out-of-date database after a lease expires. For a move, quiesce device traffic, capture and verify a final snapshot from the current holder, then release it through Fluid. For a recovery after failure, verify that the previous holder is fenced and identify the newest complete snapshot or encrypted backup. While the target is down, preserve its existing database and WAL sidecars together, restore the standalone archive into its Find volume with container UID/GID 10001, and run `PRAGMA quick_check` on the restored file. Place Find through Fluid on the target, verify readiness and the latest expected report, then resume device traffic. Restoring a snapshot can roll back recently revoked tokens or replay old queued commands. Review credentials and pending actions before resuming collectors. Restore time and the age of the last successful snapshot determine recovery time and potential data loss.

Reports, events and completed command records age out according to `FIND_HISTORY_DAYS` (90 days by default). Older backup archives follow Fluid retention settings.

## Verification

Run from the Fluid root.

```sh
make check
uv run pytest -q --timeout=60 assets/compose/find/tests/
docker compose -p fluid-find -f assets/compose/find/compose.yaml config --no-env-resolution --quiet
```
