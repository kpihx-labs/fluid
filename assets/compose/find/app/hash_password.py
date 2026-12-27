"""Generate FIND_ADMIN_PASSWORD_HASH without putting the password in argv."""

import argparse
import getpass
import sys

from app.auth import hash_password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stdin", action="store_true", help="read the password from stdin")
    args = parser.parse_args()
    if args.stdin:
        password = sys.stdin.readline(1026).rstrip("\r\n")
    else:
        password = getpass.getpass("Admin password: ")
        if password != getpass.getpass("Confirm password: "):
            parser.error("Passwords do not match")
    try:
        print(hash_password(password))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
