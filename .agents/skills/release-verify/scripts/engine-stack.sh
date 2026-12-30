#!/usr/bin/env bash
# Full tier (g0): the whole browser suite in one engine, on a stack of its own that runs RV_IMAGE,
# the image under test. So the three engines can run side by side, with no e2e-stack lock.
# Usage: bash engine-stack.sh ENGINE OFFSET   (chromium, firefox or webkit; one port offset per
#   engine; 5 to 8 minutes with all three at once: start it with run_in_background)
# The mocks, the test account and the pytest call are browser-suite.sh's. An earlier run's report
# is kept as browser-<engine>-junit.xml.before-<HHMMSS>.
# Pass: junit tests equal the collected count, no failure, error, skip or rerun, git status clean.
# Last line: browser-<engine>: PASS|FAIL. Exit: 0 PASS, 1 FAIL, 2 usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-engine-stack}" || exit 1

usage() { echo "usage: bash engine-stack.sh chromium|firefox|webkit OFFSET" >&2; exit 2; }
engine="${1:-}"
off="${2:-}"
case "$engine" in chromium | firefox | webkit) ;; *) usage ;; esac
case "$off" in '' | *[!0-9]*) usage ;; esac
[ "$off" -le "$RV_PORT_LAST" ] || usage

sfx="$(date -u +%H%M%S)"
ctr="$(rv_n "bs-$engine-$sfx")"
log="$RV_ART/logs/browser-$engine.log"
xml="$RV_ART/logs/browser-$engine-junit.xml"
t0="$(date -u +%s)"
for old in "$log" "$xml"; do [ ! -e "$old" ] || mv "$old" "$old.before-$sfx"; done
down() {
  trap - EXIT
  docker rm -f -v "$ctr" "$ctr-sonarr" "$ctr-radarr" > /dev/null 2>&1
  docker network rm "$ctr" > /dev/null 2>&1
}
trap down EXIT
failed() {
  echo "browser-$engine: FAIL ($1)"
  exit 1
}

rv_image
rv_net "$ctr" || failed network
for mock in sonarr:Sonarr:8989 radarr:Radarr:7878; do
  IFS=: read -r name app port <<< "$mock"
  rv_run "$ctr-$name" --network "$ctr" --network-alias "mock-$name" \
    -v "$RV_WT/tests/e2e_browser/mock_arr.py:/app/mock_arr.py:ro" \
    --entrypoint python "$RV_IMAGE" /app/mock_arr.py --app "$app" --port "$port" > /dev/null || failed "mock $name"
done
rv_run "$ctr" --network "$ctr" -p "127.0.0.1:$(rv_port "$off"):8877" -e TZ=UTC "$RV_IMAGE" > /dev/null || failed container
rv_wait "$ctr" 'Application startup complete' 120 || failed "no startup"
curl -s -o /dev/null -w 'setup %{http_code}\n' "$(rv_url "$off")/setup" \
  -d 'username=admin&password=CITestPass1!&password_confirm=CITestPass1!'

uv run --frozen --group e2e playwright install "$engine" > "$log" 2>&1
collected="$(uv run --frozen --group e2e pytest --collect-only -q -W ignore tests/e2e_browser \
  --confcutdir tests/e2e_browser 2> /dev/null | awk -F': ' '/^tests\/.*: [0-9]+$/ {s += $2} END {print s + 0}')"
HOUNDARR_URL="http://localhost:$(rv_port "$off")" uv run --frozen --group e2e pytest tests/e2e_browser/ \
  --confcutdir tests/e2e_browser -p no:cacheprovider --browser "$engine" -q --tb=short --junitxml="$xml" >> "$log" 2>&1
rc=$?
down
dirty="$(git status --porcelain)"
summary="$([ -f "$xml" ] && "$RV_WT/.venv/bin/python" "$RV_BIN/junit.py" "$xml")"
reruns="$(grep -cE '^RERUN|[0-9]+ rerun' "$log")"
echo "suite took $(($(date -u +%s) - t0))s; pytest exit $rc; collected $collected; rerun lines $reruns; junit: ${summary:-none}"
grep -E '^(FAILED|ERROR)' "$log" | head -20
tests="$(printf '%s' "$summary" | sed -n 's/.*tests=\([0-9]*\).*/\1/p')"
[ -z "$dirty" ] || echo "git status not clean: $dirty"
if [ "$rc" -eq 0 ] && [ "${tests:-0}" -gt 0 ] && [ "$tests" = "$collected" ] && [ "$reruns" = 0 ] \
  && printf '%s' "$summary" | grep -q 'failures=0 errors=0 skipped=0' && [ -z "$dirty" ]; then
  echo "browser-$engine: PASS"
else
  failed "log $log"
fi
