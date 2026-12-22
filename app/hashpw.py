"""Make a password hash for the .env file, so the real password never sits in it.

    python -m app.hashpw                 (asks for the password, nothing is shown while you type)
    python -m app.hashpw my-password     (less safe: the password stays in your shell history)

Put the line it prints into .env, for example   WISEWATCH_PASSWORD_HASH=pbkdf2_sha256:600000:...
and delete the WISEWATCH_PASSWORD line. Roles: WISEWATCH_SUPERVISOR_PASSWORD_HASH, WISEWATCH_OPERATOR_PASSWORD_HASH.
"""
from __future__ import annotations

import getpass
import sys

from .auth import hash_password


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        pw = args[0]
    else:
        pw = getpass.getpass("New password: ")
        if pw != getpass.getpass("Again: "):
            print("The two passwords are not the same.")
            return 1
    if len(pw) < 8:
        print("Use at least 8 characters.")
        return 1
    print(hash_password(pw))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
