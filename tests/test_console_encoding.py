"""TK-1584: the console log is UTF-8 even when it is redirected (Windows used cp1252 there)."""
import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"

SCRIPT = """
import logging, sys
sys.path.insert(0, sys.argv[1])
from reliability import utf8_console
utf8_console()
logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("t").info("needs review: Blog \\u00b7 Factual \\u2192 done \\U0001f4dd")
"""


def test_a_redirected_console_log_is_utf8():
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    out = subprocess.run([sys.executable, "-I", "-c", SCRIPT, str(SRC)], capture_output=True, env=env, check=True)
    assert b"Logging error" not in out.stderr
    assert out.stderr.decode("utf-8").strip() == "needs review: Blog \u00b7 Factual \u2192 done \U0001f4dd"
