# Fluid — logging

Fluid logs to the Ubuntu system journal via **`syslog`** (Python). Tag / identifier: **`fluid`**. No custom log files; secrets are never written.

## Modules

| Language | Module | Entry |
|----------|--------|--------|
| Python | `src/fluid/core/logging.py` | Python CLI logging (syslog/journal, no bash logging shim) |
| Python | `src/fluid/core/logging.py` | imported by `src/fluid/ops/p2p.py`, `src/fluid/backup/backup.py`, `src/fluid/replication/continuous.py` |

`src/fluid/ops/window.py` stays pure logic (no I/O); callers log around it.

## Levels (syslog / journald)

`DEBUG` · `INFO` · `NOTICE` · `WARNING` · `ERROR` · `CRITICAL`

Mapped to facility `user.*`. Key lifecycle steps use `NOTICE` (`STEP …`). Command boundaries: `START` / `STOP` with redacted args and return code.

## Secrets

Never logged: `FLUID_DEPLOY_TOKEN`, `FLUID_VAULT_PASSPHRASE`, `X-Fluid-Token`, password/token/passphrase-like `KEY=value`. Live env values are scrubbed from message text (`***REDACTED***`).

## Consult logs

```bash
# All Fluid script tags
journalctl -t fluid -n 100 --no-pager

# Follow live
journalctl -t fluid -f

# Priority filter (0=emerg … 7=debug). warning and above:
journalctl -t fluid -p warning..emerg -n 50

# Since boot / time window
journalctl -t fluid -b
journalctl -t fluid --since "1 hour ago"

# systemd unit stdout (timers)
journalctl -u fluid-backup.service -n 50
journalctl -u 'fluid-snapshot@vaultwarden.service' -n 50
journalctl -u fluid-continuous.service -n 50
journalctl -u fluid-watch.service -n 50

# Or by unit SyslogIdentifier
journalctl -t fluid-backup -t fluid-snapshot -t fluid-continuous -t fluid-watch -n 80

# User timers (installed by fluid setup / place fluid / deploy)
journalctl --user -t fluid -t fluid-watch -t fluid-backup -n 50
systemctl --user list-timers 'fluid-*'
```

## systemd units

`assets/systemd/fluid-backup.service`, `fluid-snapshot@.service`, `fluid-continuous.service`, `fluid-watch.service` set:

- `StandardOutput=journal`
- `StandardError=journal`
- `SyslogIdentifier=fluid-backup` | `fluid-snapshot` | `fluid-continuous` | `fluid-watch`
- `Restart=on-failure`
- `RestartSec=5s`

CLI-level lines still use tag `fluid` (via `src/fluid/core/logging.py`, syslog/journal). Unit identifiers catch bare stdout/stderr from the service process.

## Env knobs

| Variable | Default | Role |
|----------|---------|------|
| `FLUID_LOG_TAG` | `fluid` | syslog / logger tag |
| `FLUID_LOG_FACILITY` | `user` | syslog facility (Python) |
| `FLUID_LOG_STDERR` | `auto` | mirror WARNING+ to stderr when tty (`1`/`0` force) |
