#!/usr/bin/env bash
# Full tier, proxy-helm: use Houndarr in headless Chromium through one Traefik entrypoint, under the
# URL base, from the first sign-in to a factory reset.
# Usage: RV_AGENT_ID=<caller's agent id> bash proxy-walk.sh pass|strip
#   (about 1.5 minutes, so start it in the background; one variant at a time, since the failing
#   step takes the mock both use off the network)
# Needs the scenario's env file (set -a before running it), the admin account the smoke scripts
# made, and 60 s since their last wrong password. Ends with a factory reset, so it runs last.
# Runs the steps of proxy-walk.js one by one: sign in, add an instance after a connection test, Run
# now, the menu, the links of a failing card, edit, Disable and Enable, the saved copy of Settings,
# the Logs filter, What's new, Reset settings, Clear logs, Delete, a new password, Log out, signed
# out elsewhere, factory reset. The password reaches the browser in a 600-mode file in $RV_TMP,
# removed after each step, and is never printed.
# Pass: every check passes; of the session's requests none to Houndarr's own address leaves the base
# or is answered with 400 or more, beside app.js with 200; no page logs a console error.
# Saves $RV_ART/logs/px-walk-LABEL-*.{json,txt} and $RV_ART/shots/px-walk-LABEL/.
# Last line: proxy-walk-LABEL: PASS|FAIL|INCONCLUSIVE.
# Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE (a step broke off: read its lines and stopped.png).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxy}" || exit 1

label="${1:-}"
case "$label" in
  pass) off=18 ;;
  strip) off=19 ;;
  *) echo "usage: bash proxy-walk.sh pass|strip" >&2; exit 2 ;;
esac
: "${RV_PX_NET:?load the proxy-helm env file first}" "${RV_PX_BASE:?}"
c="$(rv_n "px-$label")"
mock="$(rv_n px-mock)"
b="$(rv_url "$off")$RV_PX_BASE"
jar="$(rv_jar "px-walk-$label")"
sess="$RV_SESSION-$label"
shots="$RV_ART/shots/px-walk-$label"
code="$RV_TMP/px-walk-$label.js"
raw="$RV_TMP/px-walk-$label.out"
mkdir -p "$shots"
fails=0

browser() { (cd "$RV_PW" && playwright-cli -s="$sess" "$@"); }
mock_back() {
  docker network connect --alias px-mock "$RV_PX_NET" "$mock" 2> /dev/null
}
finish() {
  browser close > /dev/null 2>&1
  mock_back
  rm -f "$code" "$raw" "$jar"
}
broken() {
  browser screenshot --filename="$shots/stopped.png" > /dev/null 2>&1
  [ "$fails" -eq 0 ] || { echo "proxy-walk-$label: FAIL ($fails, and $1)"; exit 1; }
  echo "proxy-walk-$label: INCONCLUSIVE ($1)"
  exit 3
}

step() {  # step NAME: run one step of proxy-walk.js, print its checks, count the ones that failed
  local out="$RV_ART/logs/px-walk-$label-$1.json"
  (
    umask 077
    PW_NOW="$RV_PASS" PW_NEXT="${RV_PASS}-2" jq -rn --arg step "$1" --arg shots "$shots" \
      --arg base "$(rv_bhost "$label" "$off")$RV_PX_BASE" '"P = " + ({step: $step, base: $base,
        shots: $shots, password: $ENV.PW_NOW, next: $ENV.PW_NEXT} | tojson) + ","' > "$code"
    cat "$RV_BIN/proxy-walk.js" >> "$code"
  )
  browser --raw run-code --filename="$code" > "$raw" 2>&1
  rm -f "$code"
  if ! jq 'if type == "string" then fromjson else . end | {step, checks}' "$raw" > "$out" 2> /dev/null; then
    PW_NOW="$RV_PASS" awk 'index($0, ENVIRON["PW_NOW"]) == 0' "$raw" | tail -8 | cut -c1-300
    broken "step $1 broke off"
  fi
  jq -r --arg l "$label $1" \
    '.checks[] | "\(if .ok then "PASS" else "FAIL" end)  \($l), \(.name): \(.seen | tostring)"' "$out"
  fails=$((fails + $(jq '[.checks[] | select(.ok | not)] | length' "$out")))
}

run_now() {  # run_now ID TEXT: ask for a cycle and wait for TEXT in the instance's last log rows
  local end
  echo "run now asked over HTTP: $(rv_req POST "$b" "$jar" "/api/instances/$1/run-now")"
  end=$(($(date -u +%s) + 60))
  # The cycle that finds the app again writes a row for each search after that one.
  until rv_rows "$c" "$1" 30 | grep -qF "$2"; do
    [ "$(date -u +%s)" -lt "$end" ] || broken "no log row says '$2'"
    sleep 2
  done
}

judge() {  # judge NAME WANT SEEN
  if [ "$2" = "$3" ]; then echo "PASS  $label, $1: $3"; else echo "FAIL  $label, $1: $3 (want $2)"; fails=$((fails + 1)); fi
}

rv_alive "$mock" || broken "the scenario's mock is not up"
trap finish EXIT
browser open > /dev/null 2>&1 || broken "playwright-cli could not open a session"
[ "$(rv_login "$b" "$jar")" = 303 ] || broken "the admin can't sign in: is the sign-in limit's minute over?"
for s in login add run menu; do step "$s"; done

id="$(rv_q "$c" "SELECT MAX(id) AS id FROM instances" | jq -r '.[0].id')"
docker network disconnect "$RV_PX_NET" "$mock" || broken "the mock stayed on the network"
run_now "$id" 'Could not reach'
step failing
mock_back || broken "the mock did not come back"
run_now "$id" 'is reachable again'

for s in edit toggle snapshot filter admin remove password again elsewhere again factory; do step "$s"; done

own="$(rv_bhost "$label" "$off")"
asked="$RV_ART/logs/px-walk-$label-requests.txt"
said="$RV_ART/logs/px-walk-$label-console.txt"
browser requests --static --all > "$asked" 2>&1
browser console error --all > "$said" 2>&1
under="$(grep -cF "] $own$RV_PX_BASE" "$asked")"
script="$(grep -F "] $own$RV_PX_BASE/static/js/app.js" "$asked" | grep -cF '=> [200]')"
echo "requests under the base: $under, app.js with 200: $script"
[ "$under" -gt 40 ] && [ "$script" -gt 0 ] || broken "the list of requests was not read"
judge "requests to its own address outside the base" 0 "$(grep -F "] $own" "$asked" | grep -vcF "] $own$RV_PX_BASE")"
judge "requests answered with 400 or more" 0 "$(grep -F "] $own" "$asked" | grep -cE '=> \[[45][0-9][0-9]\]')"
judge "console errors" 0 "$(sed -n 's/.*(Errors: \([0-9]*\),.*/\1/p' "$said" | head -1)"

echo "pictures: $shots"
[ "$fails" -eq 0 ] || { echo "proxy-walk-$label: FAIL ($fails)"; exit 1; }
echo "proxy-walk-$label: PASS"
