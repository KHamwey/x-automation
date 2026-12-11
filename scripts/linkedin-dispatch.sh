#!/usr/bin/env bash
# Cron entry point on kwade. Starts the LinkedIn autopost GitHub Actions
# workflow. Posting stays in Actions, where the secrets live.
# Before dispatching, it checks how the previous workflow run ended. A
# failed run is logged as "ALERT previous run ..." and written to
# data/linkedin-dispatch.alert (LINKEDIN_DISPATCH_ALERT overrides the path)
# so a health check can find it. A successful previous run removes the file.
# The check never blocks the dispatch.
# Schedule (America/New_York, weekdays; cron already runs in local ET):
#   15 9 * * 1-5  /home/wadeflavor/projects/x-automation/scripts/linkedin-dispatch.sh
#   30 13 * * 1-5 /home/wadeflavor/projects/x-automation/scripts/linkedin-dispatch.sh
set -euo pipefail

# owner/repo from a git remote URL. Drops userinfo so a tokenized https
# URL is never passed to gh or written to the log.
repo_slug_from_url() {
  local url="$1"
  url="${url%/}"
  url="${url%.git}"
  url="${url%/}"
  if [[ "$url" == *"://"* ]]; then
    url="${url#*://}"
    url="${url#*@}"
  elif [[ "$url" == git@*:* ]]; then
    url="${url#*:}"
  fi
  url="${url#github.com/}"
  printf '%s\n' "$url"
}

# Run gh with a timeout when `timeout` exists.
run_gh() {
  local seconds="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$seconds" "$gh" "$@"
  else
    "$gh" "$@"
  fi
}

# Log how the previous run of $workflow ended and keep $alert in sync.
check_previous_run() {
  local info id run_status conclusion url
  if ! info="$(run_gh 30 run list --workflow "$workflow" -R "$repo" -L 1 \
      --json databaseId,status,conclusion,url \
      --jq '.[0] | "\(.databaseId)|\(.status)|\(.conclusion)|\(.url)"' 2>&1)"; then
    _log "previous run check failed: ${info//$'\n'/ }"
    return 0
  fi
  if [[ -z "$info" || "$info" == "null|null|null|null" ]]; then
    _log "previous run: none found"
    return 0
  fi
  IFS='|' read -r id run_status conclusion url <<<"$info"
  case "$conclusion" in
    success)
      _log "previous run $id ok"
      rm -f "$alert"
      ;;
    failure|cancelled|timed_out|startup_failure|action_required)
      _log "ALERT previous run $id concluded $conclusion: $url"
      printf '%s previous run %s concluded %s: %s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$id" "$conclusion" "$url" > "$alert"
      ;;
    *)
      _log "previous run $id status=$run_status conclusion=${conclusion:-none}"
      ;;
  esac
}

main() {
  local root log lock origin repo workflow gh output status flat alert
  root="$(cd "$(dirname "$0")/.." && pwd)"
  cd "$root"
  mkdir -p "$root/data"

  # Cron's PATH is often /usr/bin:/bin. Keep whatever was passed in (a
  # user install, or a test double) and then add the usual locations.
  export PATH="${PATH:-/usr/bin:/bin}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
  if [[ -n "${HOME:-}" ]]; then
    export PATH="$PATH:$HOME/bin:$HOME/.local/bin:$HOME/.linuxbrew/bin"
  fi
  export PATH="$PATH:/home/linuxbrew/.linuxbrew/bin"

  # data/ is gitignored. LINKEDIN_DISPATCH_LOG overrides the path.
  log="${LINKEDIN_DISPATCH_LOG:-$root/data/linkedin-dispatch.log}"
  mkdir -p "$(dirname "$log")"
  # Rotate at 1 MiB, keep 5 old copies. Never fails the dispatch.
  "$root/scripts/rotate-log.sh" "$log" 1048576 5 || true

  alert="${LINKEDIN_DISPATCH_ALERT:-$root/data/linkedin-dispatch.alert}"

  _log() {
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$log"
  }

  lock="$root/data/linkedin-dispatch.lock"
  exec 9>"$lock"
  if ! flock -n 9; then
    _log "dispatch skipped; previous run still active"
    exit 0
  fi

  if ! command -v gh >/dev/null 2>&1; then
    _log "dispatch failed: gh not found on PATH"
    exit 127
  fi
  gh="$(command -v gh)"

  if ! origin="$(git remote get-url origin 2>/dev/null)"; then
    _log "dispatch failed: no origin remote"
    exit 1
  fi
  repo="$(repo_slug_from_url "$origin")"
  if [[ ! "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    _log "dispatch failed: origin is not an owner/repo slug"
    exit 1
  fi

  workflow="linkedin-autopost.yml"
  check_previous_run

  output=""
  status=0
  output="$(run_gh 60 workflow run "$workflow" -f dry_run=false -R "$repo" 2>&1)" || status=$?

  flat="${output//$'\n'/ }"
  if [[ "$status" -eq 0 ]]; then
    if [[ -n "$flat" ]]; then
      _log "dispatched $workflow dry_run=false repo=$repo: $flat"
    else
      _log "dispatched $workflow dry_run=false repo=$repo"
    fi
    exit 0
  fi
  _log "dispatch failed repo=$repo exit=$status: $flat"
  exit "$status"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
