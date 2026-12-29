# shellcheck shell=bash
# lib.sh — shared helpers for the release-auditor scripts. Source, don't run.
#
# Everything that ends up in a filesystem path, an API path or a prompt is
# validated here first. Inputs come from command-line arguments, GitHub
# notifications and seen.json, none of which are trusted.

# cron has a short PATH; sendmail is in /usr/sbin.
PATH="${PATH}:/home/linuxbrew/.linuxbrew/bin:/usr/sbin"
umask 077

# File names (without directory) that audit.sh saves and scan-lockfiles.sh scans.
# shellcheck disable=SC2034  # used by the scripts that source this file
LOCKFILE_RE='^(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lock|requirements[^/]*\.txt|poetry\.lock|Pipfile\.lock|uv\.lock|go\.sum|Cargo\.lock|composer\.lock|Gemfile\.lock|mix\.lock|pubspec\.lock|Package\.resolved)$'

die() {
  echo "ERROR: $*" >&2
  exit 1
}

require_cmds() {
  local cmd missing=""
  for cmd in "$@"; do
    command -v "$cmd" &>/dev/null || missing+=" $cmd"
  done
  [[ -z "$missing" ]] || die "Missing required tools:$missing"
}

# ── Validation ───────────────────────────────────────────────────────────────

valid_owner() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}$ ]]
}

valid_repo() {
  [[ "$1" =~ ^[A-Za-z0-9._-]{1,100}$ && "$1" != "." && "$1" != ".." ]]
}

# Git refs (tags, branches, SHAs). Deliberately stricter than git itself:
# no "..", "//", leading "-" or "/", trailing "/", or shell/URL metacharacters.
valid_ref() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._@+/-]{0,199}$ ]] || return 1
  [[ "$1" != *..* && "$1" != *//* && "$1" != */ ]]
}

# GitHub logins, including app accounts such as "dependabot[bot]".
valid_login() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$ ]]
}

# Directory name under lockfiles/ or reports/. A single segment that starts
# with an alphanumeric and contains no "/" cannot escape its parent.
valid_entry_name() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._@+-]{0,250}$ ]]
}

# Ref → single path segment ("release/1.0" → "release_1.0").
safe_name() {
  printf '%s' "${1//\//_}"
}

# Percent-encode a value for use inside a URL path or query string.
urlencode() {
  jq -rn --arg v "$1" '$v | @uri'
}

# ── Dates ────────────────────────────────────────────────────────────────────

utc_now() {
  date -u +%Y-%m-%dT%H:%M:%SZ
}

utc_plus_days() {
  date -u -d "+$1 days" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null \
    || date -u -v+"$1"d +%Y-%m-%dT%H:%M:%SZ
}

# ── Locking ──────────────────────────────────────────────────────────────────
# mkdir is atomic on every platform we run on (flock is not available on
# macOS). The lock records its owner's PID and start time. It is stale if that
# process is gone, or if the PID now belongs to a process with another start
# time (PIDs are reused, notably after a reboot).

# Prints a value that identifies when a process started, or nothing if unknown.
process_start() {
  local pid="$1" stat
  if [[ -r "/proc/$pid/stat" ]]; then
    # Field 22 is the start time in ticks since boot. The command name (field
    # 2) may contain spaces, so count from its closing parenthesis.
    stat="$(cat "/proc/$pid/stat" 2>/dev/null)" || return 0
    printf '%s-%s' "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)" \
      "$(awk '{print $20}' <<< "${stat##*) }")"
  else
    LC_ALL=C TZ=UTC ps -o lstart= -p "$pid" 2>/dev/null | tr -s ' ' '_' || true
  fi
}

lock_is_stale() {
  local lockdir="$1" pid="" start=""
  { read -r pid start < "$lockdir/pid"; } 2>/dev/null || true
  if [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    # The owner is about to write its PID, or died before it could.
    [[ -n "$(find "$lockdir" -maxdepth 0 -mmin +1 2>/dev/null)" ]]
    return
  fi
  kill -0 "$pid" 2>/dev/null || return 0
  [[ -n "$start" && "$start" != "$(process_start "$pid")" ]]
}

# acquire_lock <lockdir> <timeout-seconds>   (timeout 0 = fail immediately)
acquire_lock() {
  local lockdir="$1" timeout="$2" waited=0
  while ! mkdir "$lockdir" 2>/dev/null; do
    if lock_is_stale "$lockdir"; then
      rm -f "$lockdir/pid"
      rmdir "$lockdir" 2>/dev/null && continue
    fi
    (( waited >= timeout )) && return 1
    sleep 1
    waited=$((waited + 1))
  done
  echo "$$ $(process_start "$$")" > "$lockdir/pid"
}

release_lock() {
  rm -f "$1/pid"
  rmdir "$1" 2>/dev/null || true
}

# ── Email alerts ─────────────────────────────────────────────────────────────
# Enabled by the environment variable ALERT_EMAIL. Alerts are kept in
# state/outbox/ until sendmail has accepted them, so a failure loses nothing.

valid_email() {
  [[ "$1" =~ ^[A-Za-z0-9._+][A-Za-z0-9._+-]*@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]
}

# Fail early, before an audit is paid for, if alerts cannot work.
check_alerts() {
  [[ -n "${ALERT_EMAIL:-}" ]] || return 0
  valid_email "$ALERT_EMAIL" || die "ALERT_EMAIL is not a single email address: $ALERT_EMAIL"
  require_cmds sendmail
}

# queue_alert <file-name> <subject> — message text on stdin
queue_alert() {
  local outbox="$AUDITOR_DIR/state/outbox" subject
  subject="$(printf '%s' "$2" | tr -d '[:cntrl:]')"
  mkdir -p "$outbox"
  {
    printf 'Subject: %s\n' "$subject"
    printf 'Date: %s\n' "$(LC_ALL=C date -u '+%a, %d %b %Y %H:%M:%S +0000')"
    printf 'MIME-Version: 1.0\nContent-Type: text/plain; charset=UTF-8\n'
    printf 'Content-Transfer-Encoding: 8bit\n\n'
    fold -s -w 900   # mail allows at most 998 bytes per line
  } > "$outbox/$1.tmp"
  mv "$outbox/$1.tmp" "$outbox/$1.eml"
}

# Send everything in the outbox. Fails if something could not be sent.
send_alerts() {
  local outbox="$AUDITOR_DIR/state/outbox" lockdir="$AUDITOR_DIR/state/.outbox.lock"
  local message rc=0
  [[ -n "${ALERT_EMAIL:-}" && -d "$outbox" ]] || return 0
  acquire_lock "$lockdir" 60 || return 1
  for message in "$outbox"/*.eml; do
    [[ -f "$message" ]] || continue
    if { printf 'To: %s\n' "$ALERT_EMAIL"; cat "$message"; } | sendmail -i -- "$ALERT_EMAIL"; then
      rm -f "$message"
    else
      echo "Could not send alert, it will be retried: $message" >&2
      rc=1
    fi
  done
  release_lock "$lockdir"
  return "$rc"
}
