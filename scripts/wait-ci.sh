#!/usr/bin/env bash
# Wait for CI and stop as soon as the answer is known: at the first failure,
# or when everything passed. Follows one exact commit, so it can't report an
# older run. Needs gh (signed in).
#   scripts/wait-ci.sh pr <number>       the PR's checks, on its current head
#   scripts/wait-ci.sh deploy [commit]   the deploy run of a commit on main
#                                        (default: origin/main, fetched first)
# Exits 0 passed, 1 failed (with the failing jobs), 2 usage, 3 timed out or
# the PR moved on. WAIT_POLL (default 5), WAIT_TIMEOUT (default 900) and
# WAIT_CALL (default 30, the longest one gh call may take) are seconds. Tests: scripts/test-wait-ci.sh.
set -euo pipefail

usage() { sed -n '5,7p' "$0" | sed 's/^# *//' >&2; exit 2; }
POLL="${WAIT_POLL:-5}"
TIMEOUT="${WAIT_TIMEOUT:-900}"
CALL="${WAIT_CALL:-30}"
errors="$(mktemp)"
trap 'rm -f "$errors"' EXIT

# gh has no timeout, and a call caught by a dropped connection or a sleeping
# laptop can hang for good. macOS has no timeout(1), hence perl; KILL because
# Go programs ignore ALRM.
gh() {
  perl -e 'my $t = shift; my $pid = fork // die "fork: $!";
    if (!$pid) { exec "gh", @ARGV or exit 127 }
    $SIG{ALRM} = sub { kill "KILL", $pid; print STDERR "gh $ARGV[0] $ARGV[1]: no answer after ${t}s\n"; exit 124 };
    alarm $t; waitpid $pid, 0; exit($? ? 1 : 0)' "$CALL" "$@"
}

workflow=""
case "${1:-}" in
  pr)
    [ -n "${2:-}" ] || usage
    sha="$(gh pr view "$2" --json headRefOid -q .headRefOid)"
    workflow=test.yml ;;
  deploy)
    [ -n "${2:-}" ] || git fetch -q origin main
    sha="$(git rev-parse --verify "${2:-origin/main}^{commit}")"
    workflow=deploy.yml ;;
  *) usage ;;
esac

# The newest run of this workflow for the commit: "<id> <status> <conclusion>".
run_state() {
  gh run list --workflow "$workflow" --commit "$sha" -L 1 --json databaseId,status,conclusion \
    -q '.[0] // empty | "\(.databaseId) \(.status) \(.conclusion)"'
}
failed_jobs() {
  gh run view "$1" --json jobs \
    -q '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out") | .name'
}

short="${sha:0:7}"
while [ "$SECONDS" -lt "$TIMEOUT" ]; do
  # A network blip is not an answer: try again on the next poll.
  state="$(run_state 2>"$errors")" || state=""
  read -r id status conclusion <<<"$state" || true
  if [ -n "${id:-}" ]; then
    if [ "$status" = completed ]; then
      if [ "$conclusion" = success ]; then echo "$workflow passed for $short (run $id)"; exit 0; fi
      echo "$workflow: $conclusion for $short (run $id)" >&2
      failed_jobs "$id" >&2 || true
      exit 1
    fi
    failed="$(failed_jobs "$id" 2>/dev/null)" || failed=""
    if [ -n "$failed" ]; then
      echo "$workflow failed for $short (run $id, still finishing):" >&2
      echo "$failed" >&2
      exit 1
    fi
  fi
  if [ "$1" = pr ]; then
    head="$(gh pr view "$2" --json headRefOid -q .headRefOid 2>/dev/null)" || head="$sha"
    if [ "$head" != "$sha" ]; then echo "PR $2 moved from $short to ${head:0:7}; run again" >&2; exit 3; fi
  fi
  sleep "$POLL"
done
echo "gave up after ${TIMEOUT}s waiting for $workflow on $short" >&2
cat "$errors" >&2 # the last lookup's error, if it failed
exit 3
