"""Compose-safe password hashes and opaque credential primitives."""

import hashlib
import hmac
import secrets

COOKIE = "__Host-find_session"
ITERATIONS = 600_000


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def hash_password(password: str) -> str:
    if not password or len(password) > 1024:
        raise ValueError("Password must contain 1–1024 characters")
    salt = secrets.token_bytes(16)
    result = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256:{ITERATIONS}:{salt.hex()}:{result.hex()}"


def password_parts(stored: str) -> tuple[str, list[int], bytes, bytes]:
    scheme, *parameters, salt, expected = stored.split(":")
    parameters = [int(value) for value in parameters]
    salt, expected = bytes.fromhex(salt), bytes.fromhex(expected)
    if not 16 <= len(salt) <= 64 or len(expected) != 32:
        raise ValueError("Invalid salt or digest length")
    if scheme == "pbkdf2_sha256" and len(parameters) == 1:
        if ITERATIONS <= parameters[0] <= 2_000_000:
            return scheme, parameters, salt, expected
    if scheme == "scrypt" and len(parameters) == 3:
        n, r, p = parameters
        if n in (32768, 65536, 131072) and r == 8 and 1 <= p <= 4 and n * p >= 131072:
            return scheme, parameters, salt, expected
    raise ValueError("Unsupported password hash parameters")


def verify_password(password: str, stored: str) -> bool:
    scheme, parameters, salt, expected = password_parts(stored)
    if scheme == "scrypt":
        n, r, p = parameters
        actual = hashlib.scrypt(
            password.encode(), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=160 * 1024**2
        )
    else:
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, parameters[0])
    return hmac.compare_digest(actual, expected)
