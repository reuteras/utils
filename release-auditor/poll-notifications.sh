#!/usr/bin/env bash
# poll-notifications.sh
# Polls GitHub notifications for release events and audits unseen ones.
# Run via cron: */10 * * * * /path/to/poll-notifications.sh >> /tmp/release-audits.log 2>&1
#
# Only one poller runs at a time; an audit can take longer than the cron
# interval. audit.sh validates every URL it is given and skips releases that
# are already recorded in state/seen.json.

set -euo pipefail

AUDITOR_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=SCRIPTDIR/lib.sh
source "$AUDITOR_DIR/lib.sh"

usage() {
  cat <<'EOF'
Usage: poll-notifications.sh [-h | --help]

Reads your unread GitHub notifications and runs audit.sh for every release
notification that has not been audited yet (see state/seen.json). Only one
poller runs at a time; a run that finds another still active exits silently.

A release whose audit failed is retried after 1 hour, then 2, 4, 8, 16 and at
most 24 hours. To retry at once, run audit.sh with the release URL.

If ALERT_EMAIL is set, audit.sh emails reports that need attention, and alerts
that could not be sent earlier are retried first.

Exits non-zero if notifications could not be fetched, any audit failed or an
earlier alert could still not be sent.

Cron example (every 10 minutes):
  */10 * * * * /path/to/release-auditor/poll-notifications.sh

Requires: gh (authenticated), jq, curl, claude, osv-scanner.
EOF
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  "") ;;
  *) usage >&2; exit 2 ;;
esac

require_cmds gh jq curl claude osv-scanner
check_alerts

POLL_LOCK="$AUDITOR_DIR/state/.poll.lock"
mkdir -p "$AUDITOR_DIR/state"
acquire_lock "$POLL_LOCK" 0 || exit 0   # previous poll still running
trap 'release_lock "$POLL_LOCK"' EXIT

# ── Retry backoff ────────────────────────────────────────────────────────────
# Each audit runs Claude, so a release that keeps failing must not be retried
# on every poll. failures.json maps a release URL to {count, retry_after}.

FAILURES="$AUDITOR_DIR/state/failures.json"
MAX_RETRY_HOURS=24

jq -e 'type == "object"' "$FAILURES" > /dev/null 2>&1 || echo '{}' > "$FAILURES"

update_failures() {  # update_failures <jq arguments...>
  jq "$@" "$FAILURES" > "$FAILURES.tmp" && mv "$FAILURES.tmp" "$FAILURES"
}

retry_is_due() {
  jq -e --arg u "$1" --argjson now "$(date +%s)" \
    '(.[$u].retry_after // 0) <= $now' "$FAILURES" > /dev/null
}

record_failure() {
  # shellcheck disable=SC2016  # jq variables
  update_failures --arg u "$1" --argjson now "$(date +%s)" --argjson max "$MAX_RETRY_HOURS" '
    ((.[$u].count // 0) + 1) as $n
    | ([pow(2; [$n - 1, 10] | min), $max] | min) as $hours
    | .[$u] = {count: $n, retry_after: ($now + $hours * 3600)}'
}

# Forget releases that have not failed for 30 days (e.g. notification read).
# shellcheck disable=SC2016  # jq variables
update_failures --argjson now "$(date +%s)" \
  'with_entries(select(.value.retry_after > $now - 30 * 86400))'

# ── Main ─────────────────────────────────────────────────────────────────────

failed=0

# Alerts that an earlier run could not send.
send_alerts || failed=$((failed + 1))

# Fetched before the loop so that a failure is not mistaken for "no releases".
api_urls="$(gh api --paginate notifications \
  --jq '.[] | select(.subject.type == "Release") | .subject.url // empty')" \
  || die "Could not fetch GitHub notifications"

while IFS= read -r api_url; do
  [[ -n "$api_url" ]] || continue
  # api_url looks like: https://api.github.com/repos/owner/repo/releases/12345678
  path="${api_url#https://api.github.com/}"
  # Copied at once: the valid_* functions overwrite BASH_REMATCH.
  owner="" repo=""
  if [[ "$path" =~ ^repos/([^/]+)/([^/]+)/releases/[0-9]+$ ]]; then
    owner="${BASH_REMATCH[1]}" repo="${BASH_REMATCH[2]}"
  fi
  if ! valid_owner "$owner" || ! valid_repo "$repo"; then
    echo "Skipping unexpected notification URL: $api_url" >&2
    continue
  fi

  html_url="$(gh api "$path" --jq '.html_url' 2>/dev/null)" || {
    echo "Failed to fetch release: $api_url" >&2
    failed=$((failed + 1))
    continue
  }

  retry_is_due "$html_url" || continue

  if "$AUDITOR_DIR/audit.sh" "$html_url" < /dev/null; then
    # shellcheck disable=SC2016  # jq variables
    update_failures --arg u "$html_url" 'del(.[$u])'
  else
    echo "Audit failed: $html_url" >&2
    record_failure "$html_url"
    failed=$((failed + 1))
  fi
done <<< "$api_urls"

(( failed == 0 ))
