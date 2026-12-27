"""Admin authentication: PBKDF2/scrypt password hashes, HMAC-SHA256 signed
HttpOnly session cookies, CSRF double-submit protection and per-IP lockout.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

SESSION_COOKIE = "ag_session"
CSRF_COOKIE = "ag_csrf"
SESSION_TTL_SEC = 12 * 3600
PBKDF2_ITERATIONS = 600_000
DEFAULT_ADMIN_USERNAME = "operator"
MAX_LOGIN_FAILS = 5
LOCKOUT_SEC = 300


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Return a colon-separated pbkdf2_sha256 hash (zero '$' for compose/.env)."""
    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, dklen=32
    )
    return f"pbkdf2_sha256:{iterations}:{salt.hex()}:{digest.hex()}"


def verify_username(username: Any, expected: str | None) -> bool:
    """Constant-time comparison of the admin username honeypot field."""
    if not isinstance(username, str) or not isinstance(expected, str) or not expected:
        return False
    return hmac.compare_digest(username.encode("utf-8"), expected.encode("utf-8"))


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time verification of ':' or legacy '$' pbkdf2_sha256/scrypt hashes."""
    if not stored or not isinstance(password, str):
        return False
    # Legacy hashes used '$' as separator; normalize so both formats verify.
    parts = str(stored).strip().replace("$", ":").split(":")
    try:
        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            iterations = int(parts[1])
            if not 1000 <= iterations <= 2_000_000:
                return False
            salt = bytes.fromhex(parts[2])
            expected = bytes.fromhex(parts[3])
            actual = hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), salt, iterations, dklen=len(expected)
            )
            return hmac.compare_digest(actual, expected)
        if parts[0] == "scrypt" and len(parts) == 6:
            n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
            if n < 1024 or n > (1 << 20) or r < 1 or r > 32 or p < 1 or p > 16:
                return False
            salt = bytes.fromhex(parts[4])
            expected = bytes.fromhex(parts[5])
            actual = hashlib.scrypt(
                password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected)
            )
            return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, OverflowError):
        return False
    return False


class SessionManager:
    """Stateless HMAC-SHA256 signed session cookie with embedded CSRF nonce."""

    def __init__(self, secret: str, ttl_sec: int = SESSION_TTL_SEC) -> None:
        if not secret or len(secret) < 16:
            raise ValueError("AI_GATEWAY_SESSION_SECRET must be at least 16 characters")
        self._secret = secret.encode("utf-8")
        self.ttl_sec = ttl_sec

    def _sign(self, payload_b64: str) -> str:
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return _b64url_encode(sig)

    def create(self) -> tuple[str, str, int]:
        csrf = secrets.token_hex(24)
        exp = int(time.time()) + self.ttl_sec
        payload = {"v": 1, "exp": exp, "csrf": csrf}
        payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        return f"{payload_b64}.{self._sign(payload_b64)}", csrf, exp

    def verify(self, cookie: str | None) -> dict[str, Any] | None:
        if not cookie or "." not in cookie:
            return None
        payload_b64, sig = cookie.rsplit(".", 1)
        expected = self._sign(payload_b64)
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            payload = json.loads(_b64url_decode(payload_b64))
        except (ValueError, TypeError):
            return None
        if not isinstance(payload, dict) or payload.get("v") != 1:
            return None
        exp = payload.get("exp")
        csrf = payload.get("csrf")
        if not isinstance(exp, int) or not isinstance(csrf, str) or not csrf:
            return None
        if exp <= int(time.time()):
            return None
        return payload


@dataclass
class _LoginState:
    fails: int = 0
    locked_until: float = 0.0
    first_fail: float = 0.0


class LoginGuard:
    """Optional per-IP brute-force lockout (5 failures -> 5 min when enabled)."""

    def __init__(
        self,
        max_fails: int = MAX_LOGIN_FAILS,
        lockout_sec: int = LOCKOUT_SEC,
        enabled: bool = False,
    ) -> None:
        self.max_fails = max(1, int(max_fails))
        self.lockout_sec = max(1, int(lockout_sec))
        self.enabled = bool(enabled)
        self._states: dict[str, _LoginState] = {}

    def lock_remaining(self, ip: str) -> int:
        if not self.enabled:
            return 0
        state = self._states.get(ip)
        if not state:
            return 0
        now = time.monotonic()
        if state.locked_until > now:
            return int(state.locked_until - now) + 1
        if state.locked_until:
            self._states.pop(ip, None)
        return 0

    def record_failure(self, ip: str) -> int:
        if not self.enabled:
            return 0
        now = time.monotonic()
        state = self._states.setdefault(ip, _LoginState(first_fail=now))
        if state.locked_until and state.locked_until <= now:
            state.fails = 0
            state.locked_until = 0.0
            state.first_fail = now
        if now - state.first_fail > self.lockout_sec * 4:
            state.fails = 0
            state.first_fail = now
        state.fails += 1
        if state.fails >= self.max_fails:
            state.locked_until = now + self.lockout_sec
        return self.lock_remaining(ip)

    def reset(self, ip: str) -> None:
        self._states.pop(ip, None)

    def verify_csrf(
        self,
        header_token: str | None,
        cookie_token: str | None,
        session_csrf: str,
    ) -> bool:
        if not header_token or not cookie_token or not session_csrf:
            return False
        return (
            hmac.compare_digest(header_token, cookie_token)
            and hmac.compare_digest(header_token, session_csrf)
        )
