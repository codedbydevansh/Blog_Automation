import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import approver_hash  # noqa: E402

# Checked against crypto.scryptSync in the n8n Check Approval node (N=16384, r=8, p=1, 32 bytes).
KNOWN = ("Alice=scrypt$00112233445566778899aabbccddeeff$"
         "8cc0de9218d3d6723ae203a934c046cf2bb9aa70723c2cf4b1cf06ca35c89adb")


def test_entry_matches_the_n8n_parameters():
    assert approver_hash.entry("Alice", "correct horse battery", bytes.fromhex("00112233445566778899aabbccddeeff")) == KNOWN


def test_entry_format_and_random_salt():
    a = approver_hash.entry("Bob", "same passcode here")
    b = approver_hash.entry("Bob", "same passcode here")
    assert re.fullmatch(r"Bob=scrypt\$[0-9a-f]{32}\$[0-9a-f]{64}", a)
    assert a != b
