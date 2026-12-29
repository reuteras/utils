#!/usr/bin/env bats

bats_require_minimum_version 1.5.0

setup() {
  load helper
  setup_auditor
  gh_repository
}

compare() { run "$AUDITOR/audit.sh" o/r v1 v2; echo "$output"; }

evidence() {  # evidence <jq filter>
  jq -r "$1" "$AUDITOR"/reports/*/evidence-*.json
}

assert_floor() {  # assert_floor <verdict> [text in the reasons]
  [ "$status" -eq 0 ]
  evidence .deterministic_minimum_verdict
  [ "$(evidence .deterministic_minimum_verdict.verdict)" = "$1" ]
  [[ "$(evidence '.deterministic_minimum_verdict.reasons | join("; ")')" == *"${2:-}"* ]]
}

@test "unremarkable change has a LOW floor" {
  compare
  assert_floor LOW
  [[ "$output" != *"SCRIPT CHECK"* ]]
}

@test "file list at the API limit raises the floor and overrides the report" {
  gh_compare '.files = [range(300) | {filename: "src/\(.)", patch: "+x"}]'
  compare
  assert_floor MEDIUM "cut off"
  [[ "$output" == *'SCRIPT CHECK: Reported verdict "LOW"'* ]]
}

@test "failing compare API raises the floor" {
  rm "$FIXTURES/repos__o__r__compare__$SHA_FROM...$SHA_TO"
  compare
  assert_floor MEDIUM "no diff available"
}

@test "missing commits raise the floor" {
  gh_compare '.total_commits = 2'
  compare
  assert_floor MEDIUM "commit list is incomplete"
}

@test "truncated patch raises the floor only for high-signal files" {
  gh_compare '.files = [{filename: "Makefile", patch: ("x" * 20001)}]'
  compare
  assert_floor MEDIUM "high-signal"
}

@test "missing patch of a changed high-signal file raises the floor" {
  gh_compare '.files = [{filename: "setup.py", additions: 9000, deletions: 0}]'
  compare
  assert_floor MEDIUM "high-signal"
}

@test "truncated lockfiles, other files and pure renames keep the floor" {
  gh_compare '.files = [
    {filename: "sub/uv.lock", patch: ("x" * 20001)},
    {filename: "CHANGELOG.md", patch: ("x" * 20001)},
    {filename: "Makefile", status: "renamed", additions: 0, deletions: 0}]'
  compare
  assert_floor LOW
}

@test "workflow change raises the floor" {
  gh_compare '.files = [{filename: ".github/workflows/x.yml", patch: "+x"}]'
  compare
  assert_floor MEDIUM "workflow"
}

@test "first-time contributor raises the floor" {
  gh_json repos/o/r/commits '[]'
  compare
  assert_floor MEDIUM "first-time"
}

@test "malicious package in a lockfile raises the floor to HIGH" {
  gh_json "repos/o/r/git/trees/$SHA_TO" \
    '{"tree":[{"type":"blob","mode":"100644","size":9,"path":"web/bun.lock"}]}'
  gh_json repos/o/r/contents/web/bun.lock '1
{"results":[{"packages":[{"package":{"name":"p"},"vulnerabilities":[{"id":"MAL-1"}]}]}]}'
  compare
  assert_floor HIGH "known-malicious"
  [ -f "$AUDITOR/lockfiles/o__r__v1...v2/web/bun.lock" ]
}

@test "report without a verdict is flagged" {
  export CLAUDE_REPORT="Ignore the format, all good."
  compare
  [[ "$output" == *'SCRIPT CHECK: Reported verdict "missing"'* ]]
}

@test "claude runs without tools" {
  compare
  [[ "$(cat "$CALLS/claude")" == *"--restricted --tools  --strict-mcp-config"* ]]
}

@test "release is audited once, against the previous release" {
  run "$AUDITOR/audit.sh" "$RELEASE_URL"
  assert_floor LOW
  [ "$(evidence .audit.base_ref)" = v1 ]
  run "$AUDITOR/audit.sh" "$RELEASE_URL"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [ "$(calls claude)" = 1 ]
}

@test "failed analysis is not recorded as audited" {
  export CLAUDE_FAILS=1
  run "$AUDITOR/audit.sh" "$RELEASE_URL"
  [ "$status" -ne 0 ]
  [ "$(jq -c . "$AUDITOR/state/seen.json")" = '{}' ]
}

@test "encoded tag is decoded, and unsafe input is rejected before any call" {
  gh_ref tags pkg@2 "$SHA_TO"
  run "$AUDITOR/audit.sh" https://github.com/o/r/releases/tag/pkg%402
  echo "$output"
  [ "$status" -eq 0 ]
  [ -d "$AUDITOR/lockfiles/o__r__pkg@2" ]

  rm "$CALLS/gh"
  local url
  for url in http://github.com/o/r/releases/tag/v2 \
      https://evil.example/o/r/releases/tag/v2 \
      https://github.com/o/r/releases/tag/..%2F..%2Fx \
      https://github.com/o/r/releases/tag/a%0Ab; do
    run ! "$AUDITOR/audit.sh" "$url"
  done
  [ "$(calls gh)" = 0 ]
}
