#!/usr/bin/env bash
# Cron entry point on kwade. Starts the LinkedIn autopost GitHub Actions
# workflow. Posting stays in Actions, where the secrets live.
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

main() {
  local root log lock origin repo workflow gh output status flat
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
  output=""
  status=0
  if command -v timeout >/dev/null 2>&1; then
    output="$(timeout 60 "$gh" workflow run "$workflow" -f dry_run=false -R "$repo" 2>&1)" || status=$?
  else
    output="$("$gh" workflow run "$workflow" -f dry_run=false -R "$repo" 2>&1)" || status=$?
  fi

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
