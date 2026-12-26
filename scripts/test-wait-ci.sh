#!/usr/bin/env bash
# Tests for scripts/wait-ci.sh with gh stubbed: each poll reads the next line
# of a script of run states. Needs only bash. Usage: ./scripts/test-wait-ci.sh
set -euo pipefail

SCRIPT="$(cd "$(dirname "$0")" && pwd)/wait-ci.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export STATES="$TMP/states" JOBS="$TMP/jobs" HEADS="$TMP/heads" CALLS="$TMP/calls"
cat > "$TMP/gh" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$CALLS"
next() { head -1 "$1"; if [ "$(wc -l < "$1")" -gt 1 ]; then sed -i.bak 1d "$1"; fi; }
case "$1 $2" in
  "pr view") next "$HEADS" ;;
  "run list") line="$(next "$STATES")"; [ "$line" = ERROR ] && exit 1
    [ "$line" = NONET ] && { echo "gh: no network" >&2; exit 1; }
    [ "$line" = HANG ] && exec sleep 30; echo "$line" ;;
  "run view") cat "$JOBS" ;;
esac
STUB
chmod +x "$TMP/gh"
export PATH="$TMP:$PATH" WAIT_POLL=0 WAIT_TIMEOUT=5

failures=0
# t <name> <want exit> <want text> <states> <failed jobs> <heads> [args...]
t() {
  local name="$1" want="$2" text="$3" out rc=0
  printf '%b\n' "$4" > "$STATES"; printf '%b' "$5" > "$JOBS"; printf '%b\n' "$6" > "$HEADS"; : > "$CALLS"
  shift 6
  out="$("$SCRIPT" "$@" 2>&1)" || rc=$?
  if [ "$rc" = "$want" ] && [[ "$out" == *"$text"* ]]; then echo "ok   - $name"
  else echo "FAIL - $name: exit $rc, $out" >&2; failures=$((failures + 1)); fi
}
A=aaaaaaaaaaaa
t "passes when the run succeeds" 0 "passed for aaaaaaa (run 7)" "7 in_progress \n7 completed success" "" "$A" pr 1
t "fails when the run fails, naming the job" 1 "api" "7 completed failure" "api\n" "$A" pr 1
t "stops at the first failed job" 1 "still finishing" "7 in_progress " "ui\n" "$A" pr 1
t "a cancelled run is not a pass" 1 "cancelled" "7 completed cancelled" "" "$A" pr 1
t "waits for the run to appear" 0 "run 8" "\n\n8 completed success" "" "$A" pr 1
t "a gh error is retried, not an answer" 0 "run 7" "ERROR\n7 completed success" "" "$A" pr 1
start=$SECONDS
WAIT_CALL=1 t "a gh call that hangs is cut off and retried" 0 "run 7" "HANG\n7 completed success" "" "$A" pr 1
if [ $((SECONDS - start)) -lt 10 ]; then echo "ok   - the hung call did not hold it up"
else echo "FAIL - the hung call held it up" >&2; failures=$((failures + 1)); fi
WAIT_TIMEOUT=1 t "giving up says why gh failed" 3 "gh: no network" "NONET" "" "$A" pr 1
t "a push while waiting stops it" 3 "moved from aaaaaaa to bbbbbbb" "7 in_progress " "" "$A\nbbbbbbbbbbbb" pr 1
WAIT_TIMEOUT=1 t "gives up in the end" 3 "gave up" "7 in_progress " "" "$A" pr 1
t "no arguments is a usage error" 2 "wait-ci.sh pr" "" "" "$A"
sha="$(git rev-parse HEAD)"
t "deploy follows the given commit" 0 "deploy.yml passed for ${sha:0:7}" "9 completed success" "" "" deploy HEAD
if grep -q -- "--workflow deploy.yml --commit $sha" "$CALLS"; then echo "ok   - only that commit's run is read"
else echo "FAIL - the deploy run wasn't looked up by commit" >&2; failures=$((failures + 1)); fi
[ "$failures" = 0 ] || { echo "$failures failed" >&2; exit 1; }
echo "wait-ci: all passed"
