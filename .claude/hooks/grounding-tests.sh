#!/usr/bin/env bash
# Stop hook: run the grounding tests (about 6 s). A failure blocks the stop
# once and sends the failing tests back to Claude; a second stop in a row is
# let through, so a test that cannot be fixed never traps the session.
input=$(cat)
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
out=$(.venv/Scripts/python -m pytest -q -p no:warnings \
  tests/test_research.py tests/test_grounding.py tests/test_fact_check.py \
  tests/test_fact_check_display.py tests/test_outdated_law.py \
  tests/test_dry_run.py tests/test_recheck.py 2>&1)
status=$?
[ "$status" -eq 0 ] && exit 0
if printf '%s' "$input" | grep -q '"stop_hook_active"[[:space:]]*:[[:space:]]*true'; then
  echo '{"systemMessage": "Grounding tests still failing; stop allowed."}'
  exit 0
fi
{ echo "Grounding tests failed. Fix them before stopping:"; printf '%s\n' "$out" | tail -40; } >&2
exit 2
