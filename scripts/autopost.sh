#!/usr/bin/env bash
# Cron entry point. Posts up to the daily cap with no manual approval.
# Schedule (America/New_York): 0 8,13,18 * * *
#
# Output goes to data/autopost.log, rotated at 1 MiB with 5 old copies
# (AUTOPOST_LOG_MAX_BYTES / AUTOPOST_LOG_KEEP override).
# Every run also rewrites data/autopost.status with one line a health check
# can read:
#   <UTC time> OK
#   <UTC time> FAILED exit=<n>
#   <UTC time> X_CREDITS_EXHAUSTED exit=3   (X API answered 402 Payment Required)
#   <UTC time> SETUP_FAILED <reason>         (venv missing or broken; nothing ran)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "$ROOT/data"

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

LOG="$ROOT/data/autopost.log"
STATUS="$ROOT/data/autopost.status"
PYTHON="$ROOT/.venv/bin/python"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }

"$ROOT/scripts/rotate-log.sh" "$LOG" "${AUTOPOST_LOG_MAX_BYTES:-1048576}" "${AUTOPOST_LOG_KEEP:-5}"

# No silent fallback to system python: a broken venv must be visible.
setup_error=""
if [[ ! -x "$PYTHON" ]]; then
  setup_error="missing $PYTHON; recreate the venv: python3 -m venv .venv && .venv/bin/pip install -e ."
elif ! import_error="$("$PYTHON" -c "import x_automation" 2>&1)"; then
  setup_error="x_automation does not import in .venv: ${import_error//$'\n'/ }"
fi
if [[ -n "$setup_error" ]]; then
  echo "===== $(stamp) autopost SETUP FAILED: $setup_error =====" >> "$LOG"
  echo "$(stamp) SETUP_FAILED $setup_error" > "$STATUS"
  echo "autopost: $setup_error" >&2
  exit 2
fi

LOCK="$ROOT/data/autopost.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "===== $(stamp) autopost skipped; previous run still active =====" >> "$LOG"
  exit 0
fi

status=0
{
  echo "===== $(stamp) autopost ====="
  "$PYTHON" -m x_automation.cli drafts autopost
} >> "$LOG" 2>&1 || status=$?

case "$status" in
  0) echo "$(stamp) OK" > "$STATUS" ;;
  3) echo "$(stamp) X_CREDITS_EXHAUSTED exit=3" > "$STATUS"
     echo "===== $(stamp) autopost FAILED: X API credits exhausted (402) =====" >> "$LOG" ;;
  *) echo "$(stamp) FAILED exit=$status" > "$STATUS"
     echo "===== $(stamp) autopost FAILED exit=$status =====" >> "$LOG" ;;
esac
exit "$status"
