# shellcheck shell=bash
# Shared setup: run copies of the scripts, with stubs for everything that
# would use the network, so that state/ and reports/ end up in a temp directory.

SHA_FROM=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
SHA_TO=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
# shellcheck disable=SC2034  # used by the tests
RELEASE_URL=https://github.com/o/r/releases/tag/v2

setup_auditor() {
  AUDITOR="$BATS_TEST_TMPDIR/auditor"
  export FIXTURES="$BATS_TEST_TMPDIR/fixtures" CALLS="$BATS_TEST_TMPDIR/calls"
  mkdir -p "$AUDITOR/state" "$FIXTURES" "$CALLS"
  unset ALERT_EMAIL
  cp "$BATS_TEST_DIRNAME"/../*.sh "$BATS_TEST_DIRNAME/../AGENTS.md" "$AUDITOR/"
  export PATH="$BATS_TEST_DIRNAME/stubs:$PATH"
}

gh_json() {  # gh_json <api-path> <json>
  printf '%s\n' "$2" > "$FIXTURES/${1//\//__}"
}

calls() {  # calls <command> → number of times the stub ran
  if [[ -f "$CALLS/$1" ]]; then wc -l < "$CALLS/$1" | tr -d ' '; else echo 0; fi
}

gh_ref() {  # gh_ref <tags|heads> <name> <sha>
  gh_json "repos/o/r/git/ref/$1/$2" \
    "{\"ref\":\"refs/$1/$2\",\"object\":{\"type\":\"commit\",\"sha\":\"$3\"}}"
}

gh_compare() {  # gh_compare <jq filter applied to an unremarkable comparison>
  gh_json "repos/o/r/compare/$SHA_FROM...$SHA_TO" "$(jq -n '{
      status: "ahead", total_commits: 1,
      commits: [{sha: "cccccccccccccc", author: {login: "dev", type: "User"},
                 commit: {author: {name: "Dev"}, message: "m"}, parents: [1]}],
      files: [{filename: "src/a.txt", status: "modified", additions: 1,
               deletions: 0, patch: "+x"}]
    }' | jq "$1")"
}

# A repository in which the release v2 follows v1 and nothing stands out.
gh_repository() {
  gh_json repos/o/r '{"default_branch":"main"}'
  gh_ref tags v1 "$SHA_FROM"
  gh_ref tags v2 "$SHA_TO"
  gh_ref heads main "$SHA_TO"
  gh_json repos/o/r/releases '[{"tag_name":"v2","published_at":"2026-01-02"},
                               {"tag_name":"v1","published_at":"2026-01-01"}]'
  gh_json repos/o/r/releases/tags/v2 '{"tag_name":"v2","author":{"login":"dev"}}'
  gh_json repos/o/r/commits '[{}]'
  gh_json "repos/o/r/compare/$SHA_TO...$SHA_TO" '{"status":"identical"}'
  gh_json "repos/o/r/git/trees/$SHA_TO" '{"tree":[],"truncated":false}'
  gh_compare .
}
