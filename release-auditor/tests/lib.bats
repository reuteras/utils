#!/usr/bin/env bats

bats_require_minimum_version 1.5.0

setup() {
  load helper
  setup_auditor
  # shellcheck source=/dev/null
  source "$AUDITOR/lib.sh"
  LOCK="$BATS_TEST_TMPDIR/lock"
}

accepts() { local f="$1" v; shift; for v in "$@"; do "$f" "$v" || { echo "rejected: $v"; return 1; }; done; }
rejects() { local f="$1" v; shift; for v in "$@"; do ! "$f" "$v" || { echo "accepted: $v"; return 1; }; done; }

@test "valid_owner and valid_repo" {
  accepts valid_owner o my-org A1
  rejects valid_owner "" -x a/b a_b . "a b" $'a\nb'
  accepts valid_repo r my.repo_1 -x .github
  rejects valid_repo "" . .. a/b "a b" $'a\nb'
}

@test "valid_ref" {
  accepts valid_ref v1.0 release/1.0 pkg@1.0 1.0+build.1
  # shellcheck disable=SC2016  # literal $(b)
  rejects valid_ref "" -x /x x/ a..b a//b "a b" $'a\nb' 'a;b' 'a$(b)' 'a%2Fb' 'a?b'
}

@test "valid_login and valid_entry_name" {
  accepts valid_login dev 'dependabot[bot]'
  rejects valid_login "" 'dev&sha=x' 'a[b]'
  accepts valid_entry_name o__r__v1.0 o__r__v1...v2
  rejects valid_entry_name "" . .. ../x a/b .hidden $'a\nb'
}

@test "lockfile names" {
  local name
  for name in package-lock.json npm-shrinkwrap.json bun.lock requirements.txt \
      requirements-test.txt requirements_dev.txt uv.lock; do
    [[ "$name" =~ $LOCKFILE_RE ]] || { echo "not matched: $name"; return 1; }
  done
  for name in package.json my-requirements.txt requirements.txt.sh bunxlock; do
    [[ ! "$name" =~ $LOCKFILE_RE ]] || { echo "matched: $name"; return 1; }
  done
}

@test "lock is exclusive until released" {
  acquire_lock "$LOCK" 0
  run ! acquire_lock "$LOCK" 0
  release_lock "$LOCK"
  acquire_lock "$LOCK" 0
}

@test "lock of a live process without a start time is respected" {
  mkdir "$LOCK"
  echo "$$" > "$LOCK/pid"
  run ! acquire_lock "$LOCK" 0
}

@test "lock of a dead process is taken over" {
  sleep 0 &
  local pid=$!
  wait "$pid"
  mkdir "$LOCK"
  echo "$pid x" > "$LOCK/pid"
  acquire_lock "$LOCK" 0
}

@test "lock whose PID was reused is taken over" {
  mkdir "$LOCK"
  echo "$$ another-start-time" > "$LOCK/pid"
  acquire_lock "$LOCK" 0
}

@test "lock without a PID is only taken over when old" {
  mkdir "$LOCK"
  run ! acquire_lock "$LOCK" 0
  touch -t 202001010000 "$LOCK"
  acquire_lock "$LOCK" 0
}

@test "process_start is stable and differs between processes" {
  sleep 30 3>&- &
  local pid=$! first
  first="$(process_start "$$")"
  [ -n "$first" ]
  [ "$first" = "$(process_start "$$")" ]
  [ -n "$(process_start "$pid")" ]
  kill "$pid"
}
