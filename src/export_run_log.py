"""Export one execution's log lines (e.g. for an audit) as UTF-8.

    python src/export_run_log.py exe_f91b4941383e [--out row96.log] [--log logs/agent.log]

Reads the rotating log (agent.log.5 ... agent.log, oldest first) as UTF-8 and writes, as UTF-8
without a byte-order mark, every line from the first one naming the execution to the end of
that batch ("Batch finished"). Reading or writing these files in another encoding is what turned
"Blog · Factual" into "Blog Â· Factual" in the row 96 export (TK-1584).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _log_files(current: Path) -> list[Path]:
    rotated = sorted(current.parent.glob(current.name + ".*"),
                     key=lambda p: int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0, reverse=True)
    return [p for p in rotated if p.suffix[1:].isdigit()] + ([current] if current.exists() else [])


def run_lines(lines: list[str], execution_id: str) -> list[str]:
    """The lines of one execution: first mention through the end of its batch."""
    hits = [i for i, line in enumerate(lines) if execution_id in line]
    if not hits:
        return []
    end = hits[-1]
    for i in range(hits[-1] + 1, len(lines)):
        end = i
        if "Batch finished" in lines[i]:
            break
    return lines[hits[0]: end + 1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("execution_id")
    parser.add_argument("--log", default=str(ROOT / "logs" / "agent.log"))
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    lines: list[str] = []
    for path in _log_files(Path(args.log)):
        lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
    found = run_lines(lines, args.execution_id)
    if not found:
        print(f"{args.execution_id} is not in {args.log} or its rotated files", file=sys.stderr)
        return 1
    out = Path(args.out or f"{args.execution_id}.log")
    out.write_text("\n".join(found) + "\n", encoding="utf-8")
    print(f"{len(found)} line(s) written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
