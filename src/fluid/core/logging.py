#!/usr/bin/env python3
"""Fluid shared syslog logging — Ubuntu journald via syslog (tag ``fluid``).

Module name is ``fluid_logging`` (not ``logging``) to avoid shadowing the
stdlib. Import from p2p.py / backup.py / continuous.py::

    import fluid_logging as fluidlog

Never logs secrets (FLUID_DEPLOY_TOKEN, FLUID_VAULT_PASSPHRASE, passwords,
tokens). Levels: DEBUG, INFO, NOTICE, WARNING, ERROR, CRITICAL
(map to syslog LOG_* under LOG_USER). Bash twin: ``scripts/logging.sh``.
"""

from __future__ import annotations

import atexit
import os
import re
import syslog
from typing import Any, Sequence

_TAG = os.environ.get("FLUID_LOG_TAG", "fluid")
_OPENED = False
_SESSION_CMD = ""
_SESSION_ARGS = ""
_SESSION_ACTIVE = False

# Keys / header names whose values are redacted
_SECRET_KEY_RE = re.compile(
    r"(?i)\b("
    r"FLUID_DEPLOY_TOKEN|FLUID_VAULT_PASSPHRASE|X-Fluid-Token|X_FLUID_TOKEN|"
    r"PASSWORD|PASSPHRASE|SECRET|TOKEN|APIKEY|API_KEY|AUTHORIZATION"
    r")\b(\s*[=:]\s*)([^\s\"',}\]]+)",
)
_SECRET_JSON_RE = re.compile(
    r'(?i)("(?:FLUID_DEPLOY_TOKEN|FLUID_VAULT_PASSPHRASE|password|passphrase|token|secret|api_?key)")'
    r'(\s*:\s*)("[^"]*")',
)

_LEVEL_MAP = {
    "DEBUG": syslog.LOG_DEBUG,
    "INFO": syslog.LOG_INFO,
    "NOTICE": syslog.LOG_NOTICE,
    "WARNING": syslog.LOG_WARNING,
    "WARN": syslog.LOG_WARNING,
    "ERROR": syslog.LOG_ERR,
    "ERR": syslog.LOG_ERR,
    "CRITICAL": syslog.LOG_CRIT,
    "CRIT": syslog.LOG_CRIT,
    "FATAL": syslog.LOG_CRIT,
}


def redact(text: str) -> str:
    """Strip secret values from a log line."""
    if not text:
        return text
    out = _SECRET_KEY_RE.sub(r"\1\2***REDACTED***", text)
    out = _SECRET_JSON_RE.sub(r"\1\2***REDACTED***", out)
    for key in ("FLUID_DEPLOY_TOKEN", "FLUID_VAULT_PASSPHRASE"):
        val = (os.environ.get(key) or "").strip()
        if len(val) >= 4 and val in out:
            out = out.replace(val, "***REDACTED***")
    return out


def _ensure_open() -> None:
    global _OPENED
    if _OPENED:
        return
    # LOG_PID → journal shows fluid[pid]; identifier stays fluid
    syslog.openlog(_TAG, syslog.LOG_PID, syslog.LOG_USER)
    _OPENED = True


def setup(tag: str | None = None) -> None:
    """(Re)open syslog with optional tag override."""
    global _TAG, _OPENED
    if tag:
        _TAG = tag
    if _OPENED:
        syslog.closelog()
        _OPENED = False
    _ensure_open()


def log(level: str, message: str, *args: Any) -> None:
    _ensure_open()
    if args:
        try:
            message = message % args
        except Exception:
            message = f"{message} {' '.join(str(a) for a in args)}"
    pri = _LEVEL_MAP.get(level.upper(), syslog.LOG_INFO)
    syslog.syslog(pri, redact(str(message)))


def debug(msg: str, *a: Any) -> None:
    log("DEBUG", msg, *a)


def info(msg: str, *a: Any) -> None:
    log("INFO", msg, *a)


def notice(msg: str, *a: Any) -> None:
    log("NOTICE", msg, *a)


def warning(msg: str, *a: Any) -> None:
    log("WARNING", msg, *a)


def error(msg: str, *a: Any) -> None:
    log("ERROR", msg, *a)


def critical(msg: str, *a: Any) -> None:
    log("CRITICAL", msg, *a)


def step(msg: str, *a: Any) -> None:
    notice("STEP " + msg, *a)


def fail(msg: str, *, rc: int = 1, where: str = "") -> None:
    suffix = f" at {where}" if where else ""
    error(f"FAIL rc={rc}{suffix}: {msg}")


def args_redacted(argv: Sequence[str]) -> str:
    return " ".join(redact(str(a)) for a in argv)


def session_start(prog: str, argv: Sequence[str] | None = None) -> None:
    global _SESSION_CMD, _SESSION_ARGS, _SESSION_ACTIVE
    _ensure_open()
    _SESSION_CMD = prog
    _SESSION_ARGS = args_redacted(argv or ())
    _SESSION_ACTIVE = True
    notice(
        f"START cmd={prog} args=[{_SESSION_ARGS}] pid={os.getpid()} "
        f"cwd={os.getcwd()} user={os.environ.get('USER', '?')}"
    )

    def _atexit() -> None:
        # Only if still active (main forgot session_end)
        if _SESSION_ACTIVE:
            session_end(0)

    atexit.register(_atexit)


def session_end(rc: int) -> None:
    global _SESSION_ACTIVE
    if not _SESSION_ACTIVE:
        return
    _SESSION_ACTIVE = False
    if rc == 0:
        notice(f"STOP cmd={_SESSION_CMD} rc=0 args=[{_SESSION_ARGS}]")
    else:
        error(f"STOP cmd={_SESSION_CMD} rc={rc} args=[{_SESSION_ARGS}]")


def run_logged(desc: str, argv: Sequence[str], runner) -> int:
    """Call ``runner(argv) -> int``, logging begin/end and rc."""
    step(f"run begin: {desc}")
    debug("run argv: %s", args_redacted(argv))
    try:
        rc = int(runner())
    except Exception as exc:  # noqa: BLE001 — log then re-raise
        fail(f"{desc}: {exc}", rc=1)
        raise
    if rc == 0:
        info(f"run ok: {desc} rc=0")
    else:
        fail(f"command failed: {desc}", rc=rc)
    return rc
