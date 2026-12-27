#!/data/data/com.termux/files/usr/bin/bash
set -uo pipefail

# shellcheck source=common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

collect() {
    local loc='{}' power='{}' wifi='{}' scan='[]'
    if command -v termux-location >/dev/null; then
        loc=$(timeout 12 termux-location -p gps -r once 2>/dev/null |
            jq -ce 'select(type=="object" and (.latitude|type)=="number")') || loc='{}'
        if [[ $loc == '{}' ]]; then
            loc=$(timeout 8 termux-location -p network -r once 2>/dev/null |
                jq -ce 'select(type=="object" and (.latitude|type)=="number")') || loc='{}'
        fi
    fi
    power=$(timeout 4 termux-battery-status 2>/dev/null | jq -ce 'select(type=="object")') || power='{}'
    wifi=$(timeout 4 termux-wifi-connectioninfo 2>/dev/null | jq -ce 'select(type=="object")') || wifi='{}'
    scan=$(timeout 5 termux-wifi-scaninfo 2>/dev/null | jq -ce 'select(type=="array")') || scan='[]'
    jq -nc --argjson loc "$loc" --argjson power "$power" --argjson wifi "$wifi" --argjson scan "$scan" \
        --arg network "${FIND_NETWORK_TYPE:-}" --arg ip "${FIND_PUBLIC_IP:-}" '
        (if (($loc.latitude|type)=="number" and ($loc.longitude|type)=="number" and
            ($loc.elapsedMs // 0) <= 120000) then
           {lat:$loc.latitude,lon:$loc.longitude,accuracy_m:$loc.accuracy}
         else {} end)
        + {battery_pct:($power.percentage | if type=="number" and .>=0 and .<=100 then . else null end),
           charging:($power.status | if .==null then null else (.=="CHARGING" or .=="FULL") end),
           bssids:([$scan[] | {mac:(.bssid // .BSSID),rssi:(.rssi // .level)} |
             select((.mac|type)=="string" and (.mac|test("^([a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}$")) and
                    (.rssi|type)=="number" and .rssi>=-127 and .rssi<=0)][:64])}
        + (if ($wifi.ssid|type)=="string" and $wifi.ssid!="" and $wifi.ssid!="<unknown ssid>"
           then {ssid:($wifi.ssid|ltrimstr("\"")|rtrimstr("\"")),network_type:"wifi"} else {} end)
        + (if $network!="" then {network_type:$network} else {} end)
        + (if $ip!="" then {public_ip:$ip} else {} end)
        | with_entries(select(.value!=null))'
}

ring() (
    local seconds=$1 original maximum until tone=${FIND_RING_FILE:-}
    local volume
    volume=$(timeout 4 termux-volume 2>/dev/null) || return 1
    original=$(jq -er '.[] | select(.stream=="alarm") | .volume' <<<"$volume") || return 1
    maximum=$(jq -er '.[] | select(.stream=="alarm") | .max_volume' <<<"$volume") || return 1
    trap 'timeout 5 termux-media-player stop >/dev/null 2>&1; timeout 5 termux-volume alarm "$original" >/dev/null 2>&1' EXIT
    timeout 5 termux-volume alarm "$maximum" >/dev/null || return 1
    timeout 5 termux-notification --id find-ring --title 'Find' --content 'Device recovery alarm' --sound >/dev/null 2>&1 || true
    timeout 5 termux-vibrate -f -d "$((seconds * 1000))" >/dev/null 2>&1
    local vibrated=$?
    if [[ -n $tone && -r $tone ]]; then
        until=$((SECONDS + seconds))
        while (( SECONDS < until )); do
            timeout 5 termux-media-player play "$tone" >/dev/null || return 1
            sleep "$((until - SECONDS > 4 ? 4 : until - SECONDS > 0 ? until - SECONDS : 0))"
        done
    else
        sleep "$seconds"
        (( vibrated == 0 )) || return 1
    fi
)

recovery_notice() {
    local kind=$1 enabled=$2 message=$3
    if [[ $kind == lost_mode && $enabled == false ]]; then
        timeout 5 termux-notification-remove find-recovery
    else
        timeout 5 termux-notification --id find-recovery --ongoing --title 'Find' \
            --content "${message:-This device has been marked lost.}"
    fi
}

find_main
