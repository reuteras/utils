#!/usr/bin/env bats

setup() {
  load helper
  setup_auditor
  gh_repository
  gh_json notifications '[
    {"subject":{"type":"Release","url":"https://api.github.com/repos/o/r/releases/1"}},
    {"subject":{"type":"Issue","url":"https://api.github.com/repos/o/r/issues/1"}}]'
  gh_json repos/o/r/releases/1 "{\"html_url\":\"$RELEASE_URL\"}"
  FAILURES="$AUDITOR/state/failures.json"
}

poll() { run "$AUDITOR/poll-notifications.sh"; echo "$output"; }

hours_until_retry() {
  jq --argjson now "$(date +%s)" \
    '.[].retry_after | (. - $now) / 3600 | round' "$FAILURES"
}

make_due() {
  jq 'map_values(.retry_after = (now | floor) - 1)' "$FAILURES" > "$FAILURES.new"
  mv "$FAILURES.new" "$FAILURES"
}

@test "new release is audited once" {
  poll
  [ "$status" -eq 0 ]
  poll
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [ "$(calls claude)" = 1 ]
}

@test "no notifications is silent" {
  gh_json notifications '[]'
  poll
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "failing to fetch notifications is an error" {
  rm "$FIXTURES/notifications"
  poll
  [ "$status" -ne 0 ]
  [[ "$output" == *"Could not fetch GitHub notifications"* ]]
}

@test "unexpected notification URL is skipped" {
  gh_json notifications '[{"subject":{"type":"Release","url":"https://api.github.com/user/../x"}}]'
  poll
  [ "$status" -eq 0 ]
  [[ "$output" == *"Skipping unexpected"* ]]
}

@test "failed audit waits before it is retried, up to a day" {
  export CLAUDE_FAILS=1
  poll
  [ "$status" -ne 0 ]
  poll
  [ "$status" -eq 0 ]
  [ "$(calls claude)" = 1 ]

  local hours
  for hours in 1 2 4 8 16 24 24; do
    [ "$(hours_until_retry)" = "$hours" ]
    make_due
    poll
    [ "$status" -ne 0 ]
  done
  [ "$(calls claude)" = 8 ]

  unset CLAUDE_FAILS
  make_due
  poll
  [ "$status" -eq 0 ]
  [ "$(jq -c . "$FAILURES")" = '{}' ]
}

@test "corrupt failures file does not stop polling" {
  echo '{' > "$FAILURES"
  poll
  [ "$status" -eq 0 ]
  [ "$(calls claude)" = 1 ]
}

@test "second poller exits while the first is active, but not for a stale lock" {
  mkdir "$AUDITOR/state/.poll.lock"
  poll
  [ "$status" -eq 0 ]
  [ "$(calls gh)" = 0 ]

  echo "1 another-start-time" > "$AUDITOR/state/.poll.lock/pid"
  poll
  [ "$(calls claude)" = 1 ]
  [ ! -e "$AUDITOR/state/.poll.lock" ]
}
