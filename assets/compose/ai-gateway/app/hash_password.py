"""CLI helper to generate an admin password hash for AI_GATEWAY_ADMIN_PASSWORD_HASH.

Output uses colon-separated fields (pbkdf2_sha256:<iterations>:<salt>:<hash>)
with zero '$' characters so Docker Compose / .env interpolation never mangles it.

Usage:
    python -m app.hash_password
    python -m app.hash_password 'my-strong-password'
    python -m app.hash_password --stdin < password.txt
"""

from __future__ import annotations

import getpass
import sys

from app.auth import hash_password


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--stdin"]:
        password = sys.stdin.read().rstrip("\r\n")
    elif len(args) == 1:
        password = args[0]
    elif not args:
        password = getpass.getpass("Admin password: ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("Passwords do not match", file=sys.stderr)
            return 1
    else:
        print("Usage: python -m app.hash_password [password | --stdin]", file=sys.stderr)
        return 2
    if not password:
        print("Password must not be empty", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
