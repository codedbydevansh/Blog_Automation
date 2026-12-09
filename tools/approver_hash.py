"""Make an n8n approver entry: Name=scrypt$<salt hex>$<key hex>.

    python tools/approver_hash.py "Alice"

Asks for the passcode twice (it is not echoed) and prints the entry to paste into
Approval Config -> approvers in the n8n workflow. Each entry gets its own random salt,
so two approvers with the same passcode get different entries.

The parameters must match CHECK_APPROVAL in n8n/build_workflow.py.
"""

from __future__ import annotations

import getpass
import hashlib
import secrets
import sys

N, R, P, KEY_BYTES = 16384, 8, 1, 32
MAXMEM = 64 * 1024 * 1024
MIN_LENGTH = 12
MAX_LENGTH = 200  # the form's maxlength; longer passcodes are refused


def entry(name: str, passcode: str, salt: bytes | None = None) -> str:
    salt = salt if salt is not None else secrets.token_bytes(16)
    key = hashlib.scrypt(passcode.encode("utf-8"), salt=salt, n=N, r=R, p=P, maxmem=MAXMEM, dklen=KEY_BYTES)
    return f"{name}=scrypt${salt.hex()}${key.hex()}"


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    name = sys.argv[1].strip()
    if any(c in name for c in ",=\n") or len(name) > 60:
        print("The name cannot contain ',', '=' or a newline, and must be at most 60 characters.", file=sys.stderr)
        return 2
    passcode = getpass.getpass("Passcode: ")
    if not MIN_LENGTH <= len(passcode) <= MAX_LENGTH:
        print(f"Use a passcode of {MIN_LENGTH} to {MAX_LENGTH} characters.", file=sys.stderr)
        return 1
    if getpass.getpass("Again: ") != passcode:
        print("The passcodes don't match.", file=sys.stderr)
        return 1
    print(entry(name, passcode))
    return 0


if __name__ == "__main__":
    sys.exit(main())
