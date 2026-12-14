#!/usr/bin/env bash
# Keep the vault clone identical to its git remote and re-index qmd when it changed.
#
# Anything local that isn't on the remote (edits, commits) is thrown away on every run. The
# hermes-notekeeper write tools change notes under .git/vault-git.lock. This script holds that lock
# only while it touches git, so a write never waits for indexing.
#
# Prints one JSON line per run. If OTEL_EXPORTER_OTLP_ENDPOINT is set, the same values are also sent
# there as an OpenTelemetry log (OTLP over HTTP, JSON). OTEL_EXPORTER_OTLP_HEADERS holds any headers it
# needs, such as Authorization=Basic%20abc. A failed post never fails the run.
set -euo pipefail

VAULT_DIR="${VAULT_DIR:-$HOME/vault}"
BRANCH="${VAULT_BRANCH:-main}"
QMD_BIN="${QMD_BIN:-qmd}"
FETCH_TIMEOUT="${FETCH_TIMEOUT:-30}"     # seconds
GIT_LOCK_WAIT="${GIT_LOCK_WAIT:-90}"     # seconds to wait for a vault write before skipping this run
UPDATE_TIMEOUT="${UPDATE_TIMEOUT:-300}"  # seconds
EMBED_MINUTES="${EMBED_MINUTES:-110}"    # qmd embed session limit; qmd's own default (30) is too short for a first embed on a slow CPU

# Milliseconds since the epoch. BSD date has no %N, so fall back to whole seconds there.
now_ms() {
  local t; t=$(date +%s%3N)
  [[ $t =~ ^[0-9]+$ ]] || t=$(( $(date +%s) * 1000 ))
  echo "$t"
}

START_MS=$(now_ms)
STATUS="failed"; DETAIL=""; BEFORE=""; AFTER=""; DIRTY=0; PASS_DIRTY=0; INDEXED="no"; LOCK_WAIT_MS=0

log_json() {
  local dur=$(( $(now_ms) - START_MS )) host detail
  host=$(hostname)
  detail=$(printf '%s' "$DETAIL" | tr -d '"\\' | tr '\000-\037' ' ' | cut -c1-300)
  printf '{"source":"hermes-notekeeper-sync","host":"%s","status":"%s","before":"%s","after":"%s","dirty_reset":%s,"indexed":"%s","lock_wait_ms":%s,"duration_ms":%s,"detail":"%s"}\n' \
    "$host" "$STATUS" "$BEFORE" "$AFTER" "$DIRTY" "$INDEXED" "$LOCK_WAIT_MS" "$dur" "$detail"
  send_log "$(text_attribute source hermes-notekeeper-sync),$(text_attribute host "$host"),$(text_attribute status "$STATUS"),$(
    text_attribute before "$BEFORE"),$(text_attribute after "$AFTER"),$(text_attribute indexed "$INDEXED"),$(
    text_attribute detail "$detail"),$(number_attribute dirty_reset "$DIRTY"),$(
    number_attribute lock_wait_ms "$LOCK_WAIT_MS"),$(number_attribute duration_ms "$dur")" || true
}

text_attribute() { printf '{"key":"%s","value":{"stringValue":"%s"}}' "$1" "$2"; }
number_attribute() { printf '{"key":"%s","value":{"intValue":"%s"}}' "$1" "$2"; }

send_log() {
  local base="${OTEL_EXPORTER_OTLP_ENDPOINT:-}" url headers item
  url="${OTEL_EXPORTER_OTLP_LOGS_ENDPOINT:-${base:+${base%/}/v1/logs}}"
  [[ -n $url ]] || return 0
  # The headers go through stdin, because other users can see a program's arguments.
  headers="${OTEL_EXPORTER_OTLP_LOGS_HEADERS:-${OTEL_EXPORTER_OTLP_HEADERS:-}}"
  tr ',' '\n' <<<"$headers" | while IFS= read -r item; do
    [[ $item != *=* ]] || printf '%s: %b\n' "${item%%=*}" "$(sed 's/\\/\\\\/g; s/%\([0-9A-Fa-f][0-9A-Fa-f]\)/\\x\1/g' <<<"${item#*=}")"
  done | curl -fsS -m 5 -o /dev/null -H @- -H 'Content-Type: application/json' --data-binary @<(printf \
    '{"resourceLogs":[{"resource":{"attributes":[%s]},"scopeLogs":[{"scope":{"name":"hermes-notekeeper-sync"},"logRecords":[{"timeUnixNano":"%s000000","severityNumber":9,"severityText":"INFO","body":{"stringValue":"sync"},"attributes":[%s]}]}]}]}' \
    "$(text_attribute service.name hermes-notekeeper-sync)" "$(now_ms)" "$1") "$url"
}
trap 'rc=$?; [[ $STATUS == failed && -z $DETAIL ]] && DETAIL="exit $rc at line $LINENO"; log_json; exit $rc' EXIT

cd "$VAULT_DIR"

# One run at a time. The lock files live in .git so `git clean` never removes them.
exec 9>"$VAULT_DIR/.git/vault-sync.lock"
if ! flock -n 9; then STATUS="skipped_locked"; exit 0; fi

exec 8>"$VAULT_DIR/.git/vault-git.lock"
STATE_FILE="$VAULT_DIR/.git/vault-sync.indexed"   # last commit indexed
STAMP_FILE="$VAULT_DIR/.git/vault-written"        # last commit the vault write tools pushed
MAX_PASSES=3

# Fetch, reset and clean under the git lock shared with the vault write tools.
git_phase() {
  local start; start=$(now_ms)
  if ! flock -w "$GIT_LOCK_WAIT" 8; then
    LOCK_WAIT_MS=$(( LOCK_WAIT_MS + $(now_ms) - start ))
    STATUS="skipped_busy"; DETAIL="a vault write held the git lock for over ${GIT_LOCK_WAIT}s"; exit 0
  fi
  LOCK_WAIT_MS=$(( LOCK_WAIT_MS + $(now_ms) - start ))
  [[ -n $BEFORE ]] || BEFORE=$(git rev-parse HEAD)
  PASS_DIRTY=0
  if [[ -n $(git status --porcelain) ]]; then PASS_DIRTY=1; DIRTY=1; fi
  if ! timeout "$FETCH_TIMEOUT" git fetch --quiet origin "$BRANCH"; then
    DETAIL="git fetch failed or timed out"; exit 1
  fi
  git reset --quiet --hard "origin/$BRANCH"
  git clean -fdq
  AFTER=$(git rev-parse HEAD)
  flock -u 8
}

# Re-index when HEAD differs from the last commit that was indexed (so a failed run is retried
# next time), or when local edits were just thrown away.
index_phase() {
  local last; last=$(cat "$STATE_FILE" 2>/dev/null || true)
  [[ $AFTER != "$last" || $PASS_DIRTY == 1 ]] || return 0
  timeout "$UPDATE_TIMEOUT" "$QMD_BIN" update >/dev/null || { DETAIL="qmd update failed"; exit 1; }
  # qmd embed exits 0 even when chunks failed or another embed holds its lock, so read its
  # output. On any failure HEAD is not recorded as indexed, and the next run repeats update
  # and embed (embed only redoes the missing chunks).
  EMBED_OUT=$(timeout $(( EMBED_MINUTES * 60 + 120 )) "$QMD_BIN" embed --timeout "$EMBED_MINUTES" 2>&1) \
    || { DETAIL="qmd embed failed: $(tail -n 2 <<<"$EMBED_OUT")"; exit 1; }
  if grep -qE 'still failed after retries|Session expired|Another embed process is already running' <<<"$EMBED_OUT"; then
    STATUS="embed_incomplete"
    DETAIL=$(grep -E 'still failed|Session expired|Another embed' <<<"$EMBED_OUT" | head -n 2)
    exit 1
  fi
  echo "$AFTER" > "$STATE_FILE"
  INDEXED="yes"
}

# A vault write that lands while this run indexes can't start this service again (systemd
# drops a path trigger for a running unit), so go around again until it is indexed.
write_missed() {
  local commit; commit=$(cat "$STAMP_FILE" 2>/dev/null) || return 1
  [[ -n $commit ]] && ! git merge-base --is-ancestor "$commit" "$AFTER" 2>/dev/null
}

for (( pass = 1; pass <= MAX_PASSES; pass++ )); do
  git_phase
  index_phase
  write_missed || break
done
if [[ $INDEXED == yes ]]; then STATUS="ok"; else STATUS="no_change"; fi
