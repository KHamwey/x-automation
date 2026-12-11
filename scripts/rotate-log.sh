#!/usr/bin/env bash
# Size-based log rotation for the cron scripts (no logrotate needed).
#   rotate-log.sh <file> [max_bytes] [keep]
# When <file> is at least max_bytes (default 1 MiB), it becomes <file>.1,
# older copies shift up, and anything past <file>.<keep> (default 5) is
# removed. A missing file is fine. Never fails the caller.
set -u

rotate_log() {
  local file="$1" max_bytes="${2:-1048576}" keep="${3:-5}" size i
  [[ -f "$file" ]] || return 0
  size="$(stat -c %s "$file" 2>/dev/null || wc -c <"$file")"
  (( size >= max_bytes )) || return 0
  rm -f "$file.$keep"
  for (( i = keep - 1; i >= 1; i-- )); do
    [[ -f "$file.$i" ]] && mv -f "$file.$i" "$file.$((i + 1))"
  done
  mv -f "$file" "$file.1"
  : >"$file"
  return 0
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  rotate_log "$@" || true
fi
