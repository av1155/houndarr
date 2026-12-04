#!/usr/bin/env bash
# Quick tier (and full, per engine): the Playwright browser suite against `just e2e-up`, under the
# machine-wide e2e-stack lock. Usage: bash browser-suite.sh [BROWSER [LOCK_WAIT_MINUTES]]
#   BROWSER chromium (default), firefox or webkit; LOCK_WAIT_MINUTES 0 to 9 (default 0).
# Pass: junit tests equal the collected count, no failure, error or skip, the stack torn down,
# the lock released, git status clean. Exit: 0 PASS, 1 FAIL, 3 foreign stack (NEEDS_USER),
# 4 lock held (retry later; after 30 minutes of retries, NEEDS_USER).
# On any exit after the take, a failure or kill included, an EXIT trap runs `just e2e-down` once
# `just e2e-up` has started and releases the lock (SIGKILL excepted: then use unlock.sh).
# The session that owns the run broadcasts the lock's take time (in ~/.cache/houndarr-locks/
# e2e-stack/owner while this runs in the background) and the release time this prints.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-browser}" || exit 1

browser="${1:-chromium}"
case "$browser" in chromium | firefox | webkit) ;; *) echo "browser must be chromium, firefox or webkit" >&2; exit 2 ;; esac
rv_lock e2e-stack "${2:-0}" || { echo "browser-$browser: LOCKED"; exit 4; }
stack=0
down_rc=0
unlock_rc=0
# A failed or killed run must not leave the stack up or the lock held.
teardown() {
  trap - EXIT
  [ "$stack" = 0 ] || just e2e-down >> "$log" 2>&1 || down_rc=$?
  rv_unlock e2e-stack || unlock_rc=1
}
trap teardown EXIT
foreign="$(docker ps -a --format '{{.Names}}' | grep -x -E 'houndarr-e2e|mock-sonarr|mock-radarr'; docker network ls --format '{{.Name}}' | grep -x arr-net)"
if [ -n "$foreign" ]; then
  echo "NEEDS_USER: an e2e stack is up without the lock: $(printf '%s' "$foreign" | tr '\n' ' ')"
  exit 3
fi
log="$RV_ART/logs/browser-$browser.log"
xml="$RV_ART/logs/browser-$browser-junit.xml"
t0="$(date -u +%s)"
stack=1
just e2e-up > "$log" 2>&1
up=$?
collected="$(uv run --frozen --group e2e pytest --collect-only -q -W ignore tests/e2e_browser \
  --confcutdir tests/e2e_browser 2> /dev/null | awk -F': ' '/^tests\/.*: [0-9]+$/ {s += $2} END {print s + 0}')"
rc=1
if [ "$up" -eq 0 ]; then
  uv run --frozen --group e2e playwright install "$browser" >> "$log" 2>&1
  uv run --frozen --group e2e pytest tests/e2e_browser/ --confcutdir tests/e2e_browser \
    --browser "$browser" -q --junitxml="$xml" >> "$log" 2>&1
  rc=$?
else
  echo "just e2e-up failed; last lines:"
  tail -15 "$log"
fi
teardown
dirty="$(git status --porcelain)"
echo "suite took $(($(date -u +%s) - t0))s; pytest exit $rc; collected $collected"
summary="$([ -f "$xml" ] && "$RV_WT/.venv/bin/python" "$RV_BIN/junit.py" "$xml")"
echo "junit: ${summary:-none}"
tail -3 "$log"
tests="$(printf '%s' "$summary" | sed -n 's/.*tests=\([0-9]*\).*/\1/p')"
if [ "$rc" -eq 0 ] && [ "$tests" = "$collected" ] && [ "$tests" -gt 0 ] \
  && printf '%s' "$summary" | grep -q 'failures=0 errors=0 skipped=0' && [ -z "$dirty" ] \
  && [ "$down_rc" = 0 ] && [ "$unlock_rc" = 0 ]; then
  echo "browser-$browser: PASS"
else
  [ -z "$dirty" ] || echo "git status not clean: $dirty"
  [ "$down_rc" = 0 ] || echo "just e2e-down exited $down_rc: check that the stack is down"
  [ "$unlock_rc" = 0 ] || echo "the e2e-stack lock was not released: unlock.sh e2e-stack under this agent id"
  echo "browser-$browser: FAIL (log $log)"
  exit 1
fi
