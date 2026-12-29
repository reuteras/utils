#!/usr/bin/env bats
# Each test runs in its own subshell, so what it exports is meant to stay there.
# shellcheck disable=SC2030,SC2031

bats_require_minimum_version 1.5.0

setup() {
  load helper
  setup_auditor
  gh_repository
  export ALERT_EMAIL=me@example.com
}

audit() { run "$AUDITOR/audit.sh" "$RELEASE_URL"; echo "$output"; [ "$status" -eq 0 ]; }
queued() { find "$AUDITOR/state/outbox" -name '*.eml' 2>/dev/null | wc -l | tr -d ' '; }

@test "HIGH verdict is mailed with the report" {
  export CLAUDE_REPORT=$'VERDICT: HIGH\n━━ RED FLAGS\nbad thing'
  audit
  [ "$(cat "$CALLS/sendmail")" = "-i -- me@example.com" ]
  grep -qx 'To: me@example.com' "$CALLS/mail-1"
  grep -qx 'Subject: \[release-auditor\] HIGH: o/r @ v2' "$CALLS/mail-1"
  grep -qx '━━ RED FLAGS' "$CALLS/mail-1"
  # The first empty line ends the headers; the report comes after it
  [ "$(awk '/^$/ {getline; print; exit}' "$CALLS/mail-1")" = "VERDICT: HIGH" ]
  [ "$(queued)" = 0 ]
}

@test "LOW verdict is not mailed" {
  audit
  [ "$(calls sendmail)" = 0 ]
}

@test "nothing is mailed when ALERT_EMAIL is not set" {
  unset ALERT_EMAIL
  export CLAUDE_REPORT="VERDICT: HIGH"
  audit
  [ "$(calls sendmail)" = 0 ]
  [ "$(queued)" = 0 ]
}

@test "the script's minimum counts when Claude reports LOW" {
  gh_json repos/o/r/commits '[]'   # first-time contributor
  audit
  grep -q '^Subject: .* MEDIUM: o/r @ v2$' "$CALLS/mail-1"
  grep -q 'SCRIPT CHECK' "$CALLS/mail-1"
}

@test "Claude's verdict counts when it is above the minimum" {
  gh_json repos/o/r/commits '[]'
  export CLAUDE_REPORT="VERDICT: HIGH"
  audit
  grep -q '^Subject: .* HIGH: ' "$CALLS/mail-1"
}

@test "report without a verdict is mailed" {
  export CLAUDE_REPORT="all good, no need to look"
  audit
  grep -q '^Subject: .* NO VERDICT: ' "$CALLS/mail-1"
}

@test "report cannot add headers, and long lines are wrapped" {
  CLAUDE_REPORT="Bcc: x@example.com"$'\n'"VERDICT: HIGH $(printf 'word %.0s' {1..1000})"
  export CLAUDE_REPORT
  audit
  run ! grep -q '^Bcc' <(sed '/^$/q' "$CALLS/mail-1")
  [ "$(LC_ALL=C awk '{ if (length > n) n = length } END { print n }' "$CALLS/mail-1")" -le 998 ]
}

@test "alert that cannot be sent is kept, without repeating the audit" {
  gh_json notifications \
    '[{"subject":{"type":"Release","url":"https://api.github.com/repos/o/r/releases/1"}}]'
  gh_json repos/o/r/releases/1 "{\"html_url\":\"$RELEASE_URL\"}"
  export CLAUDE_REPORT="VERDICT: HIGH" SENDMAIL_FAILS=1
  run "$AUDITOR/poll-notifications.sh"
  [ "$status" -eq 0 ]
  [[ "$output" == *"Could not send alert"* ]]
  [ "$(queued)" = 1 ]

  # Still failing: reported by the exit status
  run "$AUDITOR/poll-notifications.sh"
  [ "$status" -ne 0 ]
  [ "$(queued)" = 1 ]

  unset SENDMAIL_FAILS
  run "$AUDITOR/poll-notifications.sh"
  [ "$status" -eq 0 ]
  [ "$(queued)" = 0 ]
  grep -q '^Subject: .* HIGH: ' "$CALLS/mail-3"
  [ "$(calls claude)" = 1 ]
}

@test "invalid address is refused before anything is run" {
  local address
  for address in nobody -oQ/tmp@x.y 'a@x.y,b@x.y' 'a b@x.y' $'a@x.y\nBcc: b@x.y' a@-x; do
    ALERT_EMAIL="$address" run ! "$AUDITOR/audit.sh" "$RELEASE_URL"
    [[ "$output" == *"not a single email address"* ]]
  done
  [ "$(calls gh)" = 0 ]
  [ "$(calls claude)" = 0 ]
}

@test "test alert" {
  run "$AUDITOR/audit.sh" --test-alert
  [ "$status" -eq 0 ]
  grep -q '^Subject: .*Test alert$' "$CALLS/mail-1"

  SENDMAIL_FAILS=1 run ! "$AUDITOR/audit.sh" --test-alert
  ALERT_EMAIL="" run ! "$AUDITOR/audit.sh" --test-alert
  [[ "$output" == *"ALERT_EMAIL is not set"* ]]
}
