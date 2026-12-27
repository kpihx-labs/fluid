# Shared HTTPS transport and durable command acknowledgement for the collectors.

find_init() {
    local config="${FIND_CLIENT_ENV:-${XDG_CONFIG_HOME:-$HOME/.config}/find/client.env}"
    if [[ -r "$config" ]]; then
        # The operator owns this file and restricts it to mode 600.
        # shellcheck disable=SC1090
        source "$config"
    fi
    if [[ ! ${FIND_URL:-} =~ ^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?$ ||
          ! ${FIND_TOKEN:-} =~ ^find_[A-Za-z0-9_-]{43}$ ]]; then
        echo 'Configure an HTTPS FIND_URL and a scoped FIND_TOKEN.' >&2
        return 1
    fi
    FIND_URL=${FIND_URL%/}
    local tool
    for tool in curl jq flock timeout; do
        command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; return 1; }
    done
    umask 077
    FIND_STATE=${FIND_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/find}
    mkdir -p "$FIND_STATE" || return 1
    exec 9>"$FIND_STATE/collector.lock"
    flock -n 9 || exit 0
    FIND_RESPONSE=$(mktemp "$FIND_STATE/response.XXXXXXXX") || return 1
    trap 'rm -f -- "$FIND_RESPONSE" "${FIND_STATE}/ack.new"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

find_request() {
    local method=$1 route=$2 extra=()
    if [[ $# -ge 3 ]]; then
        extra=(--header 'Content-Type: application/json' --data-binary "$3")
    fi
    FIND_CODE=$(printf 'header = "Authorization: Bearer %s"\n' "$FIND_TOKEN" |
        curl --disable --config - --silent --show-error --proto '=https' --connect-timeout 5 --max-time 15 \
            --request "$method" --output "$FIND_RESPONSE" --write-out '%{http_code}' \
            "${extra[@]}" "$FIND_URL$route")
}

find_checkin() {
    local report
    report=$(collect) || return 1
    if ! find_request POST /api/v1/checkin "$report" || [[ $FIND_CODE != 200 ]]; then
        echo "Check-in failed (HTTP ${FIND_CODE:-unavailable})" >&2
        return 1
    fi
}

find_write_ack() {
    local id=$1 status=$2 detail=$3
    jq -nc --arg id "$id" --arg status "$status" --arg detail "$detail" \
        '{id:$id,status:$status,detail:$detail}' >"$FIND_STATE/ack.new" &&
        mv -f -- "$FIND_STATE/ack.new" "$FIND_STATE/ack.json"
}

find_send_ack() {
    local id body ack="$FIND_STATE/ack.json"
    [[ -s "$ack" ]] || return 0
    id=$(jq -er '.id | select(test("^[a-f0-9]{32}$"))' "$ack") || return 1
    body=$(jq -c 'del(.id)' "$ack") || return 1
    if ! find_request POST "/api/v1/commands/$id/ack" "$body"; then
        return 1
    fi
    case "$FIND_CODE" in
        200|404|409) rm -f -- "$ack" ;;
        *) echo "Acknowledgement failed (HTTP $FIND_CODE)" >&2; return 1 ;;
    esac
}

find_process_commands() {
    local id type seconds message enabled cmd status detail count
    find_send_ack || return 1
    for count in {1..5}; do
        find_request GET /api/v1/commands/next || return 1
        case "$FIND_CODE" in
            204) return 0 ;;
            200) ;;
            *) echo "Command poll failed (HTTP $FIND_CODE)" >&2; return 1 ;;
        esac
        cmd=$(cat "$FIND_RESPONSE")
        id=$(jq -er '.id | select(test("^[a-f0-9]{32}$"))' <<<"$cmd") || return 1
        type=$(jq -er '.type' <<<"$cmd") || return 1
        seconds=$(jq -r '.payload.duration_s // 20 | select(type=="number" and . >= 1 and . <= 120)' <<<"$cmd")
        message=$(jq -r '.payload.message // ""' <<<"$cmd")
        enabled=$(jq -r 'if .payload.enabled == false then "false" else "true" end' <<<"$cmd")
        find_write_ack "$id" failed 'Collector interrupted during execution' || return 1
        status=executed
        detail=''
        case "$type" in
            ring)
                if ! [[ $seconds =~ ^[0-9]+$ ]] || ! ring "$seconds"; then
                    status=failed detail='Alarm audio is unavailable'
                fi
                ;;
            locate_now)
                if ! FIND_LIGHTWEIGHT=0 find_checkin; then status=failed detail='Check-in failed';
                elif ! jq -e '.source != null' "$FIND_RESPONSE" >/dev/null; then
                    status=failed detail='Check-in succeeded without a location fix'
                fi
                ;;
            lost_mode|lock_notice)
                if ! recovery_notice "$type" "$enabled" "$message"; then
                    status=failed detail='Notification service is unavailable'
                fi
                ;;
            cancel) detail='Pending actions cleared' ;;
            *) status=failed detail='Unsupported command' ;;
        esac
        find_write_ack "$id" "$status" "$detail" && find_send_ack || return 1
    done
}

find_main() {
    local report_status=0
    find_init || return 1
    find_checkin || report_status=$?
    find_process_commands || return 1
    return "$report_status"
}
