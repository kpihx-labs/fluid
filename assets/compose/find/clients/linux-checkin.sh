#!/usr/bin/env bash
set -uo pipefail

# shellcheck source=common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

collect() (
    local battery='' charging='' capacity state total=0 count=0 ssid='' bssids='[]'
    local beacons='[]' derp='' lid='' uptime='' network='' scan ip=${FIND_PUBLIC_IP:-} gw_mac=''
    local power gateway='' gw_ip='' cache cache_tmp full_interval now wifi
    for power in /sys/class/power_supply/*; do
        [[ $(cat "$power/type" 2>/dev/null) == Battery ]] || continue
        read -r capacity <"$power/capacity" || continue
        [[ $capacity =~ ^[0-9]+$ ]] || continue
        total=$((total + capacity))
        count=$((count + 1))
        state=$(cat "$power/status" 2>/dev/null)
        if [[ $state == Charging || $state == Full ]]; then charging=true
        elif [[ -z $charging ]]; then charging=false
        fi
    done
    if ((count)); then battery=$((total / count)); fi
    if command -v nmcli >/dev/null; then
        ssid=$(timeout 5 nmcli -t --escape no -f ACTIVE,SSID device wifi list --rescan no 2>/dev/null |
            sed -n 's/^yes://p' | head -n1)
        network=$(timeout 4 nmcli -t -f TYPE,STATE device status 2>/dev/null |
            awk -F: '$2=="connected" && $1~/^(wifi|ethernet|gsm)$/ {print $1; exit}')
    fi
    if command -v tailscale >/dev/null; then
        derp=$(timeout 4 tailscale status --json 2>/dev/null | jq -r '.Self.Relay // empty' 2>/dev/null)
    fi
    if [[ -z $ip ]]; then
        ip=$(timeout 3 curl -fsS https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null | sed -n 's/^ip=//p' | head -n1)
    fi
    if command -v ip >/dev/null; then
        gateway=$(ip route show default 2>/dev/null | head -n1)
        gw_ip=$(awk '$2=="via" {print $3}' <<<"$gateway")
        if [[ -n $gw_ip ]]; then
            gw_mac=$(ip neigh show "$gw_ip" 2>/dev/null | awk '/lladdr/ {print tolower($5); exit}')
            [[ $gw_mac =~ ^([0-9a-f]{2}:){5}[0-9a-f]{2}$ ]] || gw_mac=''
        fi
    fi
    lid=$(awk 'tolower($2) ~ /^(open|closed)$/ {print tolower($2); exit}' /proc/acpi/button/lid/*/state 2>/dev/null)
    read -r uptime _ </proc/uptime || uptime=''
    uptime=${uptime%%.*}
    now=$(date +%s)
    full_interval=${FIND_FULL_CHECKIN_S:-600}
    [[ $full_interval =~ ^[1-9][0-9]*$ ]] || full_interval=600
    if [[ ${FIND_LIGHTWEIGHT:-0} == 1 ]] && cache=$(jq -ce --arg ssid "$ssid" --arg gateway "$gateway" \
            --arg mac "$gw_mac" --argjson now "$now" --argjson interval "$full_interval" '
            select(.ssid==$ssid and .gateway==$gateway and .mac==$mac and
                   .ts<=$now and $now-.ts<$interval) | .bssids' "$FIND_STATE/wifi.json" 2>/dev/null); then
        bssids=$cache
    else
        if command -v nmcli >/dev/null; then
            wifi=$(timeout 6 nmcli -t --escape no -f BSSID,SIGNAL device wifi list --rescan yes 2>/dev/null) ||
                wifi=$(timeout 4 nmcli -t --escape no -f BSSID,SIGNAL device wifi list --rescan no 2>/dev/null)
            bssids=$(jq -Rsc '[split("\n")[] | capture("^(?<mac>([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}):(?<signal>[0-9]+)$") |
                {mac:.mac,rssi:((.signal|tonumber)/2-100|floor)}][:64]' <<<"$wifi")
        fi
        if [[ -n ${FIND_BLE_SCAN_COMMAND:-} && -x $FIND_BLE_SCAN_COMMAND ]]; then
            scan=$(timeout 8 "$FIND_BLE_SCAN_COMMAND")
            beacons=$(jq -ce 'select(type=="array")[:64]' <<<"$scan" 2>/dev/null) || beacons='[]'
        elif [[ ${FIND_BLE_SCAN:-false} == true ]] && command -v bluetoothctl >/dev/null; then
            scan=$(timeout 7 bluetoothctl --timeout 5 scan on 2>/dev/null)
            beacons=$(jq -Rsc '[split("\n")[] |
                capture("Device (?<id>([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}) RSSI: (?:0x[[:xdigit:]]+ \\()?(?<rssi>-[0-9]+)") |
                {id,rssi:(.rssi|tonumber)} | select(.rssi>=-127)][:64]' <<<"$scan")
        fi
        if cache_tmp=$(mktemp "$FIND_STATE/wifi.XXXXXXXX"); then
            trap 'rm -f -- "$cache_tmp"' EXIT
            jq -nc --arg ssid "$ssid" --arg gateway "$gateway" --arg mac "$gw_mac" \
                --argjson ts "$now" --argjson bssids "${bssids:-[]}" \
                '{ssid:$ssid,gateway:$gateway,mac:$mac,ts:$ts,bssids:$bssids}' >"$cache_tmp" &&
                mv -f -- "$cache_tmp" "$FIND_STATE/wifi.json"
        fi
    fi
    jq -nc --arg battery "$battery" --arg charging "$charging" --arg ssid "$ssid" \
        --argjson bssids "${bssids:-[]}" --argjson beacons "${beacons:-[]}" --arg derp "$derp" \
        --arg lid "$lid" --arg uptime "$uptime" --arg network "${FIND_NETWORK_TYPE:-$network}" --arg ip "$ip" --arg gw_mac "$gw_mac" '
        {} + (if $battery!="" then {battery_pct:($battery|tonumber),charging:($charging=="true")} else {} end)
        + (if $ssid!="" then {ssid:$ssid} else {} end) + {bssids:$bssids,ble_beacons:$beacons}
        + (if $derp!="" then {derp_region:$derp} else {} end)
        + (if $lid!="" then {lid_state:$lid} else {} end)
        + (if $uptime!="" then {uptime_s:($uptime|tonumber)} else {} end)
        + (if $network!="" then {network_type:$network} else {} end)
        + (if $gw_mac!="" then {gateway_mac:$gw_mac} else {} end)
        + (if $ip!="" then {public_ip:$ip} else {} end)'
)

ring() (
    local seconds=$1 until=${SECONDS} restore='' muted='' tone=${FIND_RING_FILE:-/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga}
    local player='' rc
    if command -v wpctl >/dev/null; then
        read -r _ restore muted < <(wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null)
        if [[ -n $restore ]]; then
            trap 'wpctl set-volume @DEFAULT_AUDIO_SINK@ "$restore"; [[ $muted != "[MUTED]" ]] || wpctl set-mute @DEFAULT_AUDIO_SINK@ 1' EXIT
            wpctl set-mute @DEFAULT_AUDIO_SINK@ 0 >/dev/null 2>&1
            wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.0 >/dev/null 2>&1
        fi
    elif command -v pactl >/dev/null; then
        restore=$(pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null |
            awk '{for (i=1; i<=NF; i++) if ($i ~ /^[0-9]+%$/) print $i}')
        muted=$(pactl get-sink-mute @DEFAULT_SINK@ 2>/dev/null)
        if [[ -n $restore ]]; then
            trap 'mapfile -t channels <<<"$restore"; pactl set-sink-volume @DEFAULT_SINK@ "${channels[@]}"; [[ $muted != "Mute: yes" ]] || pactl set-sink-mute @DEFAULT_SINK@ 1' EXIT
            pactl set-sink-mute @DEFAULT_SINK@ 0 >/dev/null 2>&1
            pactl set-sink-volume @DEFAULT_SINK@ 100% >/dev/null 2>&1
        fi
    fi
    timeout 3 notify-send -- 'Find' 'Device recovery alarm' >/dev/null 2>&1 || true
    if [[ -r $tone ]]; then
        for player in paplay pw-play; do
            command -v "$player" >/dev/null || continue
            until=$((SECONDS + seconds))
            while (( SECONDS < until )); do
                timeout "$((until - SECONDS))" "$player" "$tone" >/dev/null 2>&1
                rc=$?
                [[ $rc == 124 ]] && return 0
                [[ $rc == 0 ]] || break
                if (( SECONDS < until )); then sleep 1; fi
            done
            (( SECONDS >= until )) && return 0
        done
    fi
    command -v speaker-test >/dev/null || return 1
    timeout "$seconds" speaker-test -t sine -f 880 -c 1 >/dev/null 2>&1
    [[ $? == 124 ]]
)

recovery_notice() {
    local kind=$1 enabled=$2 message=$3
    if [[ $kind == lost_mode && $enabled == false ]]; then message='Lost mode ended'; fi
    timeout 5 notify-send -u critical -- 'Find' "${message:-This device has been marked lost.}"
}

if [[ ${1:-} == --wake ]]; then
    find_init && find_process_commands
else
    find_main
fi
