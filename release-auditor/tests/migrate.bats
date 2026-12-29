#!/usr/bin/env bats

setup() {
  load helper
  setup_auditor
  SEEN="$AUDITOR/state/seen.json"
}

@test "string entries are migrated, with slashes in tags kept" {
  local base=https://github.com/o/r/releases/tag
  jq -n --arg b "$base" '{"\($b)/v1": "2026-01-01T00:00:00Z",
    "\($b)/release/1.0": "2026-01-01T00:00:00Z",
    "\($b)/release%2F2.0": "2026-01-01T00:00:00Z"}' > "$SEEN"
  run "$AUDITOR/migrate-seen.sh"
  echo "$output"
  [ "$status" -eq 0 ]
  [ "$(jq -r '[.[].tag] | sort | join(" ")' "$SEEN")" = "release/1.0 release/2.0 v1" ]
  [ "$(jq -r '[.[].lockfile_dir] | sort | join(" ")' "$SEEN")" = \
    "lockfiles/o__r__release_1.0 lockfiles/o__r__release_2.0 lockfiles/o__r__v1" ]
  [ "$(jq -r '[.[].expires] | unique | join(" ")' "$SEEN")" = 2026-01-08T00:00:00Z ]
  [ ! -e "$AUDITOR/state/.seen.lock" ]

  cp "$SEEN" "$SEEN.before"
  run "$AUDITOR/migrate-seen.sh"
  [ "$status" -eq 0 ]
  cmp "$SEEN" "$SEEN.before"
}
