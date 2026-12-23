#!/usr/bin/env python3
"""Set the RokoShots admin email and password.

Writes ADMIN_EMAIL, ADMIN_PASSWORD_HASH and SECRET_KEY into server/.env,
which is gitignored. Only a scrypt hash of the password is stored — the
password itself never touches the disk, the repository, or your shell
history (it is read with getpass, so it is not echoed and not recorded).

    server/venv/bin/python server/set_password.py

Re-run it any time to change the password. Existing unrelated keys in
.env (SMTP settings and so on) are preserved.
"""

import getpass
import os
import re
import secrets
import stat
import sys
from pathlib import Path

try:
    from werkzeug.security import generate_password_hash
except ImportError:
    sys.exit(
        "Werkzeug is missing. Run this with the project interpreter:\n"
        "  server/venv/bin/python server/set_password.py"
    )

ENV_PATH = Path(__file__).parent / ".env"
MIN_LENGTH = 10
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def read_env(path):
    """Existing key/value pairs, in file order."""
    pairs = {}
    if not path.exists():
        return pairs
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        pairs[key.strip()] = value.strip()
    return pairs


def write_env(path, pairs):
    body = "".join(f"{k}={v}\n" for k, v in pairs.items())
    header = (
        "# RokoShots server secrets — NEVER commit this file.\n"
        "# Regenerate the admin password with server/set_password.py\n"
    )
    path.write_text(header + body, encoding="utf-8")
    # Owner read/write only.
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def prompt_email(current):
    suffix = f" [{current}]" if current else ""
    while True:
        value = input(f"Admin email{suffix}: ").strip().lower()
        if not value and current:
            return current
        if EMAIL_RE.match(value):
            return value
        print("  Enter a valid email address.\n")


def prompt_password():
    while True:
        first = getpass.getpass("New admin password: ")
        if len(first) < MIN_LENGTH:
            print(f"  Too short — use at least {MIN_LENGTH} characters.\n")
            continue
        if first != getpass.getpass("Confirm password: "):
            print("  Those did not match. Try again.\n")
            continue
        return first


def main():
    if not sys.stdin.isatty():
        sys.exit("Run this in an interactive terminal so the password is not echoed.")

    env = read_env(ENV_PATH)
    existing = "ADMIN_PASSWORD_HASH" in env

    print("\nRokoShots admin credentials")
    print("---------------------------")
    print(f"Writing to {ENV_PATH}")
    if existing:
        print("An admin password is already set — this will replace it.")
    print()

    email = prompt_email(env.get("ADMIN_EMAIL", ""))
    password = prompt_password()

    env["ADMIN_EMAIL"] = email
    env["ADMIN_PASSWORD_HASH"] = generate_password_hash(password, method="scrypt")

    if not env.get("SECRET_KEY"):
        env["SECRET_KEY"] = secrets.token_hex(32)
        print("\nGenerated a new SECRET_KEY (signs the session cookie).")
    else:
        print("\nKept the existing SECRET_KEY.")

    write_env(ENV_PATH, env)

    print(f"Saved to {ENV_PATH} (permissions {oct(ENV_PATH.stat().st_mode & 0o777)}).")
    print(f"Sign in at http://127.0.0.1:8000/admin.html as {email}")
    if existing:
        print("\nRestart the server for the change to take effect.")
    print()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled — nothing was changed.")
        sys.exit(1)
