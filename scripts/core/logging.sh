# fluid/scripts/logging.sh — shared syslog/journald logging for Fluid (Ubuntu `logger`)
# Source from bash entrypoints / lib.sh. Never logs secrets (token, passphrase, passwords).
# Levels map to syslog priorities under facility user: debug|info|notice|warning|err|crit.

# Idempotent: safe to source multiple times
if [[ -n "${FLUID_LOGGING_SH_LOADED:-}" ]]; then
  return 0 2>/dev/null || true
fi
FLUID_LOGGING_SH_LOADED=1

FLUID_LOG_TAG="${FLUID_LOG_TAG:-fluid}"
FLUID_LOG_FACILITY="${FLUID_LOG_FACILITY:-user}"
# 0=quiet stderr mirror off (default: also mirror WARNING+ to stderr when interactive)
FLUID_LOG_STDERR="${FLUID_LOG_STDERR:-auto}"

# Names (and substrings) whose values must never appear in logs
FLUID_LOG_SECRET_KEYS=(
  FLUID_DEPLOY_TOKEN
  FLUID_VAULT_PASSPHRASE
  X-Fluid-Token
  X_FLUID_TOKEN
  PASSWORD
  PASSPHRASE
  SECRET
  TOKEN
  APIKEY
  API_KEY
  AUTHORIZATION
)

fluid_log_redact() {
  # Redact secret-looking KEY=value / header pairs and known env values.
  local text="${1-}"
  local key val
  for key in "${FLUID_LOG_SECRET_KEYS[@]}"; do
    # KEY=value / KEY: value / "KEY": "value"
    text="$(printf '%s' "$text" | sed -E \
      -e "s/(${key})[=:][[:space:]]*[^[:space:]\"',}]+/\1=***REDACTED***/Ig" \
      -e "s/(\"${key}\")[[:space:]]*:[[:space:]]*\"[^\"]*\"/\1:***REDACTED***/Ig")"
  done
  # Live env values (exact substring replace)
  for key in FLUID_DEPLOY_TOKEN FLUID_VAULT_PASSPHRASE; do
    val="${!key-}"
    if [[ -n "$val" && ${#val} -ge 4 ]]; then
      text="${text//"$val"/***REDACTED***}"
    fi
  done
  printf '%s' "$text"
}

fluid_log_priority() {
  case "${1^^}" in
    DEBUG) echo debug ;;
    INFO) echo info ;;
    NOTICE) echo notice ;;
    WARN|WARNING) echo warning ;;
    ERR|ERROR) echo err ;;
    CRIT|CRITICAL|FATAL) echo crit ;;
    *) echo info ;;
  esac
}

fluid_log() {
  # fluid_log LEVEL message...
  local level="${1:-INFO}"
  shift || true
  local raw msg pri
  raw="$*"
  msg="$(fluid_log_redact "$raw")"
  pri="$(fluid_log_priority "$level")"
  if command -v logger >/dev/null 2>&1; then
    logger -i -t "$FLUID_LOG_TAG" -p "${FLUID_LOG_FACILITY}.${pri}" -- "$msg" 2>/dev/null || true
  fi
  # Mirror warnings+ to stderr (never secrets — already redacted)
  case "$pri" in
    warning|err|crit)
      if [[ "$FLUID_LOG_STDERR" == "1" ]] || {
           [[ "$FLUID_LOG_STDERR" == "auto" ]] && [[ -t 2 ]]
         }; then
        printf '[fluid:%s] %s\n' "${level^^}" "$msg" >&2
      fi
      ;;
  esac
}

fluid_log_debug()    { fluid_log DEBUG "$*"; }
fluid_log_info()     { fluid_log INFO "$*"; }
fluid_log_notice()   { fluid_log NOTICE "$*"; }
fluid_log_warning()  { fluid_log WARNING "$*"; }
fluid_log_error()    { fluid_log ERROR "$*"; }
fluid_log_critical() { fluid_log CRITICAL "$*"; }

fluid_log_args_redacted() {
  # Join argv for logging; redact secret-looking tokens after KEY=
  local out=() a
  for a in "$@"; do
    out+=("$(fluid_log_redact "$a")")
  done
  printf '%s' "${out[*]}"
}

# Session tracking (start/stop of a CLI invocation).
# Nested entrypoints (fluid.sh → snapshot-push.sh) must NOT overwrite the outer session.
FLUID_LOG_SESSION_CMD="${FLUID_LOG_SESSION_CMD:-}"
FLUID_LOG_SESSION_ARGS="${FLUID_LOG_SESSION_ARGS:-}"
FLUID_LOG_SESSION_ACTIVE="${FLUID_LOG_SESSION_ACTIVE:-0}"
FLUID_LOG_TRAP_INSTALLED="${FLUID_LOG_TRAP_INSTALLED:-0}"

fluid_log_session_start() {
  # fluid_log_session_start <prog> [args...]
  local prog="${1:-fluid}"
  shift || true
  if [[ "${FLUID_LOG_SESSION_ACTIVE}" -eq 1 ]]; then
    fluid_log_debug "subcmd start under ${FLUID_LOG_SESSION_CMD}: ${prog} $(fluid_log_args_redacted "$@")"
    return 0
  fi
  FLUID_LOG_SESSION_CMD="$prog"
  FLUID_LOG_SESSION_ARGS="$(fluid_log_args_redacted "$@")"
  FLUID_LOG_SESSION_ACTIVE=1
  fluid_log_notice "START cmd=${prog} args=[${FLUID_LOG_SESSION_ARGS}] pid=$$ cwd=$(pwd) user=$(id -un 2>/dev/null || echo '?')"
}

fluid_log_session_end() {
  local rc="${1:-$?}"
  [[ "${FLUID_LOG_SESSION_ACTIVE}" -eq 1 ]] || return 0
  FLUID_LOG_SESSION_ACTIVE=0
  if [[ "$rc" -eq 0 ]]; then
    fluid_log_notice "STOP cmd=${FLUID_LOG_SESSION_CMD} rc=0 args=[${FLUID_LOG_SESSION_ARGS}]"
  else
    fluid_log_error "STOP cmd=${FLUID_LOG_SESSION_CMD} rc=${rc} args=[${FLUID_LOG_SESSION_ARGS}]"
  fi
  return 0
}

fluid_log_install_exit_trap() {
  # Only the outermost entrypoint owns EXIT → STOP.
  [[ "${FLUID_LOG_TRAP_INSTALLED}" -eq 1 ]] && return 0
  FLUID_LOG_TRAP_INSTALLED=1
  trap 'fluid_log_session_end $?' EXIT
}

fluid_log_step() {
  # Key lifecycle step (config, API, hold, compose, migrate, …)
  fluid_log_notice "STEP $*"
}

fluid_log_fail() {
  # Error with bash source context: fluid_log_fail "message" [rc]
  local msg="$1"
  local rc="${2:-1}"
  local src="${BASH_SOURCE[1]:-?}"
  local line="${BASH_LINENO[0]:-?}"
  local fn="${FUNCNAME[1]:-main}"
  fluid_log_error "FAIL rc=${rc} at ${src}:${line} in ${fn}(): $(fluid_log_redact "$msg")"
}

fluid_log_run() {
  # Run a command, log description + return code. Preserves rc; does not abort on failure.
  # Usage: fluid_log_run "compose up vaultwarden" docker compose ...
  local desc="$1"
  shift
  local rc
  fluid_log_step "run begin: ${desc}"
  fluid_log_debug "run argv: $(fluid_log_args_redacted "$@")"
  set +e
  "$@"
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    fluid_log_info "run ok: ${desc} rc=0"
  else
    fluid_log_fail "command failed: ${desc} argv=[$(fluid_log_args_redacted "$@")]" "$rc"
  fi
  return "$rc"
}
