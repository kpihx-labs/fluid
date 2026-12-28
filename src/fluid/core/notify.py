"""Centralized notification service for Fluid — stdlib only.

Style aligned with ``~/.agents/libs/notif/notifier.sh`` (single source of
truth for KπX skills): level→emoji map, bold title / escaped body, no
double-escaping, and a *throttled* success path so timers never spam.

Channels:
- Telegram: HTML parse_mode, 4096-char line-boundary chunking with (i/N)
  suffix — never truncates; HTTP 429 flood-wait retry honoring retry_after.
- UI: desktop ``notify-send`` (best effort) + a machine-readable event feed
  (``notify_feed()``, exposed by ``GET /api/v1/notify/feed``) that the board
  can poll. Every attempt (sent / throttled / skipped) is recorded once.

Secrets: reads TELEGRAM_FLUID_TOKEN / TELEGRAM_CHAT_ID from env / Fluid .env.
Never logs or returns the raw bot token in error messages. Restic/API tokens
are not used here.

Throttling: only ``ok``/``success`` events are debounced (default 1800s per
infra|op|title key). Errors always pass immediately and clear the key, so a
recovery success is never suppressed. ``force=True`` bypasses the throttle
(used by explicit ``fluid notify test``).

Offline/test guard: setting ``FLUID_NO_NOTIFY`` to a truthy value (``1``,
``true``, ``yes`` — case-insensitive, stripped) disables all dispatch before
any throttle, formatting, UI, credential or network access. Intended for
tests/CI only; production never sets it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fluid.core.paths import expand_path, load_root_env

MAX_TELEGRAM_CHARS = 4096
CHUNK_TARGET_CHARS = 3900
MAX_RETRIES = 3
MAX_RETRY_AFTER_SEC = 15.0
HTTP_TIMEOUT_SEC = 10.0
DEFAULT_SUCCESS_TTL_SEC = 1800
MAX_EVENTS_RETAINED = 200

# notifier.sh: notify_emoji <level> — same visual vocabulary everywhere.
LEVEL_EMOJI = {
    "OK": "✅",
    "SUCCESS": "✅",
    "ERROR": "❌",
    "ERR": "❌",
    "WARN": "⚠️",
    "WARNING": "⚠️",
    "LOCK": "🔒",
    "CLEAN": "🧹",
    "PURGE": "🧹",
    "INFO": "ℹ️",
}
DEFAULT_EMOJI = "🤖"

SEVERITY_PREFIX = {
    "info": "INFO",
    "ok": "OK",
    "success": "SUCCESS",
    "warn": "WARN",
    "warning": "WARN",
    "error": "ERR",
    "lock": "LOCK",
    "clean": "CLEAN",
    "purge": "PURGE",
}
SUCCESS_SEVERITIES = {"ok", "success"}
NO_NOTIFY_TRUTHY = {"1", "true", "yes"}


def _no_notify() -> bool:
    """True when FLUID_NO_NOTIFY disables notifications (test/CI offline guard)."""
    return os.environ.get("FLUID_NO_NOTIFY", "").strip().lower() in NO_NOTIFY_TRUTHY


def emoji_for(level: str) -> str:
    """Return the notifier.sh emoji for a level (upper-cased, unknown → 🤖)."""
    return LEVEL_EMOJI.get(str(level).strip().upper(), DEFAULT_EMOJI)


def notify_levels() -> list[str]:
    """Supported level names (mirrors notifier.sh:notify_levels)."""
    return ["OK", "SUCCESS", "ERROR", "WARN", "WARNING", "LOCK", "CLEAN", "PURGE", "INFO"]


def escape_html(text: str) -> str:
    """Escape HTML special characters for Telegram HTML parse_mode."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def chunk_message(text: str, *, limit: int = CHUNK_TARGET_CHARS) -> list[str]:
    """Split a long message on line boundaries, never truncating.

    Appends ``(i/N)`` suffix when split into multiple chunks.
    """
    if len(text) <= MAX_TELEGRAM_CHARS:
        return [text]

    raw_chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in text.splitlines(keepends=True):
        # Hard-split single lines longer than limit
        while len(line) > limit:
            if current_lines:
                raw_chunks.append("".join(current_lines).rstrip("\n"))
                current_lines = []
                current_len = 0
            raw_chunks.append(line[:limit])
            line = line[limit:]
        if current_len + len(line) > limit and current_lines:
            raw_chunks.append("".join(current_lines).rstrip("\n"))
            current_lines = [line]
            current_len = len(line)
        else:
            current_lines.append(line)
            current_len += len(line)

    if current_lines:
        raw_chunks.append("".join(current_lines).rstrip("\n"))

    total = len(raw_chunks)
    if total <= 1:
        return raw_chunks or [text]
    return [f"{chunk}\n\n<i>({idx}/{total})</i>" for idx, chunk in enumerate(raw_chunks, 1)]


def notify_dir() -> Path:
    """Persistent directory for throttle state + UI event feed.

    Inside the Fluid container FLUID_STATE_DIR=/var/lib/fluid (a named volume);
    outside it defaults to ~/.local/share/fluid/notify.
    """
    raw = os.environ.get("FLUID_NOTIFY_DIR")
    if raw:
        return expand_path(str(raw))
    state_dir = os.environ.get("FLUID_STATE_DIR")
    if state_dir:
        return Path(str(state_dir)).expanduser() / "notify"
    return Path.home() / ".local" / "share" / "fluid" / "notify"


def _events_path() -> Path:
    return notify_dir() / "events.jsonl"


def _throttle_path() -> Path:
    return notify_dir() / "throttle.json"


def _success_ttl_sec() -> int:
    try:
        return max(0, int(os.environ.get("FLUID_NOTIFY_SUCCESS_TTL_SEC") or DEFAULT_SUCCESS_TTL_SEC))
    except (TypeError, ValueError):
        return DEFAULT_SUCCESS_TTL_SEC


def _load_throttle() -> dict[str, float]:
    path = _throttle_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_throttle(state: dict[str, float]) -> None:
    path = _throttle_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # throttling is best-effort; never fail a notification over state I/O


def _log_event(entry: dict[str, Any]) -> None:
    """Append one UI-feed event, keeping the log bounded."""
    path = _events_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        if "id" not in entry:
            import hashlib

            fingerprint = "|".join(
                str(entry.get(k, "")) for k in ("ts", "level", "title", "op", "body", "status")
            )
            entry["id"] = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:16]
        lines.append(json.dumps(entry, ensure_ascii=False, sort_keys=True))
        lines = lines[-MAX_EVENTS_RETAINED:]
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def notify_feed(limit: int = 20) -> list[dict[str, Any]]:
    """Return the most recent UI notification events (newest first, no secrets)."""
    path = _events_path()
    if not path.is_file():
        return []
    try:
        rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except (OSError, ValueError):
        return []
    rows.reverse()
    return [r for r in rows if isinstance(r, dict)][: max(0, min(int(limit), MAX_EVENTS_RETAINED))]


def notify_status() -> dict[str, Any]:
    """Return non-secret configuration state for UI/API diagnostics."""
    disabled = _no_notify()
    tok, cid = ("", "") if disabled else _resolve_credentials()
    return {
        "disabled": disabled,
        "configured": (not disabled) and bool(tok and cid),
        "token_present": bool(tok),
        "chat_id_present": bool(cid),
        "chat_id_hint": (f"...{cid[-4:]}" if len(cid) >= 4 else ("set" if cid else "")),
        "levels": notify_levels(),
        "success_throttle_sec": _success_ttl_sec(),
        "ui_dir": str(notify_dir()),
    }


def _redact(text: str, token: str) -> str:
    if token and token in text:
        return text.replace(token, "[REDACTED]")
    return text


def _resolve_credentials(
    token: str | None = None,
    chat_id: str | None = None,
) -> tuple[str, str]:
    load_root_env()
    tok = (token if token is not None else os.environ.get("TELEGRAM_FLUID_TOKEN", "")).strip()
    cid = (chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    return tok, cid


def _post_chunk(
    token: str,
    chat_id: str,
    html_text: str,
    *,
    disable_notification: bool = False,
    timeout: float = HTTP_TIMEOUT_SEC,
) -> tuple[bool, str]:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
    ).encode("utf-8")

    last_err = "unknown error"
    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if data.get("ok"):
                    return True, ""
                last_err = str(data.get("description") or "telegram returned ok=false")
                return False, _redact(last_err, token)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            if exc.code == 429 and attempt < MAX_RETRIES:
                retry_after = 2.0
                try:
                    parsed = json.loads(raw)
                    retry_after = float(
                        (parsed.get("parameters") or {}).get("retry_after") or 2.0
                    )
                except Exception:
                    pass
                time.sleep(min(max(0.5, retry_after), MAX_RETRY_AFTER_SEC))
                continue
            last_err = f"HTTP {exc.code}: {raw[:240]}"
            return False, _redact(last_err, token)
        except Exception as exc:
            last_err = _redact(str(exc), token)
            if attempt < MAX_RETRIES:
                time.sleep(1.0 * attempt)
                continue
            return False, last_err
    return False, _redact(last_err, token)


def send_html(
    html_text: str,
    *,
    token: str | None = None,
    chat_id: str | None = None,
    disable_notification: bool = False,
) -> dict[str, Any]:
    """Send pre-formatted HTML text to Telegram (chunked at 4096 chars)."""
    if _no_notify():
        return {"ok": False, "skipped": True, "reason": "disabled"}
    tok, cid = _resolve_credentials(token, chat_id)
    if not tok or not cid:
        return {
            "ok": False,
            "skipped": True,
            "reason": "TELEGRAM_FLUID_TOKEN or TELEGRAM_CHAT_ID not configured",
        }

    chunks = chunk_message(html_text)
    sent = 0
    for chunk in chunks:
        ok, err = _post_chunk(
            tok,
            cid,
            chunk,
            disable_notification=disable_notification,
        )
        if not ok:
            return {
                "ok": False,
                "sent_chunks": sent,
                "total_chunks": len(chunks),
                "error": err,
            }
        sent += 1
    return {
        "ok": True,
        "sent_chunks": sent,
        "total_chunks": len(chunks),
    }


def notify_ui(level: str, title: str, body: str = "") -> bool:
    """Best-effort desktop notification (notifier.sh:notify_system)."""
    if not shutil.which("notify-send"):
        return False
    text = body.strip()
    if len(text) > 300:
        text = text[:297] + "..."
    try:
        subprocess.run(
            ["notify-send", f"{emoji_for(level)} {title} [{str(level).upper()}]", text],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def format_event(
    *,
    title: str,
    body: str = "",
    severity: str = "info",
    infra: str = "",
    op: str = "",
) -> tuple[str, str]:
    """Render a clean notifier.sh-style HTML message. Returns (html, level)."""
    level = SEVERITY_PREFIX.get(severity.lower(), "INFO")
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    icon = emoji_for(level)
    lines = [f"{icon} <b>[FLUID · {escape_html(level)}]</b> {escape_html(title)}"]

    meta_parts: list[str] = [f"[{level}]"]
    if infra:
        meta_parts.append(f"infra=<code>{escape_html(infra)}</code>")
    if op:
        meta_parts.append(f"op=<code>{escape_html(op)}</code>")
    meta_parts.append(f"ts=<code>{ts}</code>")
    lines.append(" · ".join(meta_parts))

    if body:
        lines.append("")
        if "\n" in body or len(body) > 180:
            lines.append(f"<pre>{escape_html(body)}</pre>")
        else:
            lines.append(escape_html(body))
    return "\n".join(lines), level


def _throttle_key(infra: str, op: str, title: str) -> str:
    """Severity-independent so an error/failure clears the success cooldown."""
    return "|".join([infra, op, title])


def _throttle_allows(
    key: str, severity: str, force: bool, infra: str = "", op: str = ""
) -> tuple[bool, dict[str, float]]:
    """Decide whether an event should be sent; update persisted state.

    A failure/warning clears every success cooldown for the same infra+op —
    recovery titles may differ from the original success title, so clearing
    only the exact key would suppress the recovery notification.
    """
    state = _load_throttle()
    now = time.time()
    if severity not in SUCCESS_SEVERITIES:
        prefix = f"{infra}|{op}|"
        cleared = [k for k in state if k.startswith(prefix)]
        for k in cleared:
            state.pop(k, None)
        if cleared:
            _save_throttle(state)
        return True, state
    ttl = _success_ttl_sec()
    if not force and ttl > 0:
        last = state.get(key)
        if last is not None and now - last < ttl:
            return False, state
    state[key] = now
    # Opportunistically prune stale keys (bounded state file).
    stale = [k for k, v in state.items() if now - v > max(86400, ttl * 4)]
    for k in stale:
        state.pop(k, None)
    _save_throttle(state)
    return True, state


def send_event(
    *,
    title: str,
    body: str = "",
    severity: str = "info",
    infra: str = "",
    op: str = "",
    token: str | None = None,
    chat_id: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Format and send a structured Fluid event to UI + Telegram.

    Success events are throttled per (severity, infra, op, title) so recurring
    timer completions do not flood either channel; errors are never throttled.
    When FLUID_NO_NOTIFY is truthy, returns immediately with no side effects.
    """
    if _no_notify():
        return {"ok": False, "skipped": True, "reason": "disabled"}
    sev = severity.lower()
    key = _throttle_key(infra, op, title)
    allowed, _state = _throttle_allows(key, sev, force, infra, op)
    html, rendered_level = format_event(
        title=title, body=body, severity=severity, infra=infra, op=op
    )
    ui_delivered = notify_ui(rendered_level, title, body)

    if not allowed:
        _log_event(
            {
                "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "level": rendered_level,
                "severity": sev,
                "title": title,
                "body": body,
                "infra": infra,
                "op": op,
                "status": "throttled",
                "ui": ui_delivered,
            }
        )
        return {
            "ok": True,
            "skipped": True,
            "throttled": True,
            "reason": "success notification throttled",
            "throttle_sec": _success_ttl_sec(),
            "ui": ui_delivered,
        }

    res = send_html(
        html,
        token=token,
        chat_id=chat_id,
        disable_notification=(sev == "info"),
    )
    _log_event(
        {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": rendered_level,
            "severity": sev,
            "title": title,
            "body": body,
            "infra": infra,
            "op": op,
            "status": "sent" if res.get("ok") else ("skipped" if res.get("skipped") else "failed"),
            "ui": ui_delivered,
            "error": res.get("error", ""),
        }
    )
    return {**res, "ui": ui_delivered, "throttled": False}
