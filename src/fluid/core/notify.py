"""Centralized Telegram notification service for Fluid — stdlib only.

Best practices:
- Reads TELEGRAM_FLUID_TOKEN and TELEGRAM_CHAT_ID from environment / Fluid .env.
- Zero-touch secrets: never logs or returns raw bot token in error messages.
- HTML parse_mode with safe &/< /> escaping (no double-escaping).
- 4096-char line-boundary chunking with (i/N) suffix — never truncates.
- HTTP 429 flood-wait retry honoring Telegram's retry_after (capped).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

from fluid.core.paths import load_root_env

MAX_TELEGRAM_CHARS = 4096
CHUNK_TARGET_CHARS = 3900
MAX_RETRIES = 3
MAX_RETRY_AFTER_SEC = 15.0
HTTP_TIMEOUT_SEC = 10.0

SEVERITY_PREFIX = {
    "info": "INFO",
    "ok": "OK",
    "warn": "WARN",
    "error": "ERR",
}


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

    Appends `(i/N)` header/footer when split into multiple chunks.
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


def _resolve_credentials(
    token: str | None = None,
    chat_id: str | None = None,
) -> tuple[str, str]:
    load_root_env()
    tok = (token if token is not None else os.environ.get("TELEGRAM_FLUID_TOKEN", "")).strip()
    cid = (chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    return tok, cid


def notify_status() -> dict[str, Any]:
    """Return non-secret configuration state for UI/API diagnostics."""
    tok, cid = _resolve_credentials()
    return {
        "configured": bool(tok and cid),
        "token_present": bool(tok),
        "chat_id_present": bool(cid),
        "chat_id_hint": (f"...{cid[-4:]}" if len(cid) >= 4 else ("set" if cid else "")),
    }


def _redact(text: str, token: str) -> str:
    if token and token in text:
        return text.replace(token, "[REDACTED]")
    return text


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


def send_event(
    *,
    title: str,
    body: str = "",
    severity: str = "info",
    infra: str = "",
    op: str = "",
    token: str | None = None,
    chat_id: str | None = None,
) -> dict[str, Any]:
    """Format and send a structured Fluid operational event to Telegram."""
    sev = SEVERITY_PREFIX.get(severity.lower(), "INFO")
    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    header_parts = [f"<b>[FLUID · {escape_html(sev)}]</b>", escape_html(title)]
    lines = [" ".join(header_parts)]
    meta_parts = []
    if infra:
        meta_parts.append(f"infra=<code>{escape_html(infra)}</code>")
    if op:
        meta_parts.append(f"op=<code>{escape_html(op)}</code>")
    meta_parts.append(f"ts=<code>{ts}</code>")
    lines.append(" · ".join(meta_parts))
    if body:
        lines.append("")
        lines.append(f"<pre>{escape_html(body)}</pre>")
    return send_html(
        "\n".join(lines),
        token=token,
        chat_id=chat_id,
        disable_notification=(severity.lower() == "info"),
    )
