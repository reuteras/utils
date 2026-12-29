#!/usr/bin/env bats

setup() {
  load helper
  setup_auditor
  DIR="$AUDITOR/lockfiles/o__r__v1"
  mkdir -p "$DIR"
  seen 2099-01-01T00:00:00Z lockfiles/o__r__v1
}

seen() {
  jq -n --arg e "$1" --arg d "$2" \
    '{k: {expires: $e, lockfile_dir: $d, label: "o/r @ v1"}}' > "$AUDITOR/state/seen.json"
}

scan() { run "$AUDITOR/scan-lockfiles.sh"; echo "$output"; }

@test "clean scan succeeds, and is silent when nothing changed" {
  echo 0 > "$DIR/uv.lock"
  scan
  [ "$status" -eq 0 ]
  [[ "$output" == *"VERDICT: CLEAN"* ]]
  scan
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "new finding is reported as a change" {
  echo 0 > "$DIR/uv.lock"
  scan
  printf '1\nGHSA-x\n' > "$DIR/uv.lock"
  scan
  [ "$status" -eq 0 ]
  [[ "$output" == *"SCAN CHANGES"*"+     GHSA-x"* ]]
}

@test "scan error exits non-zero, also when nothing changed" {
  printf '127\nboom\n' > "$DIR/uv.lock"
  scan
  [ "$status" -ne 0 ]
  [[ "$output" == *"VERDICT: SCAN ERROR"* ]]
  scan
  [ "$status" -ne 0 ]
}

@test "findings do not hide a scan error" {
  printf '1\nGHSA-x\n' > "$DIR/uv.lock"
  printf '127\nboom\n' > "$DIR/go.sum"
  scan
  [ "$status" -ne 0 ]
  [[ "$output" == *"FINDINGS DETECTED, AND SCAN ERRORS"* ]]
}

@test "every requirements file is scanned, other files are not" {
  echo 0 > "$DIR/requirements-test.txt"
  echo 0 > "$DIR/README.md"
  scan
  [ "$(calls osv-scanner)" = 1 ]
}

@test "missing lockfile directory and corrupt state are errors" {
  rmdir "$DIR"
  scan
  [ "$status" -ne 0 ]
  echo '{' > "$AUDITOR/state/seen.json"
  scan
  [ "$status" -ne 0 ]
  [[ "$output" == *"Corrupt state file"* ]]
}

@test "expired and unsafe entries are not scanned" {
  echo 0 > "$DIR/uv.lock"
  seen 2020-01-01T00:00:00Z lockfiles/o__r__v1
  scan
  [ "$status" -eq 0 ]
  seen 2099-01-01T00:00:00Z lockfiles/../lockfiles/o__r__v1
  scan
  [[ "$output" == *"Skipping malformed"* ]]
  [ "$(calls osv-scanner)" = 0 ]
}
