#!/usr/bin/env bash
# Quick tier: leave Houndarr for another page, come back with Back, and use the page the browser
# kept. The browser suite can't do this, since Playwright switches the page cache off.
# Usage: bash page-cache.sh [ENGINE...]   (port offset 0, after fresh-boot; about 1 minute)
#   ENGINE chromium, firefox or safari; all three by default. safari is this Mac's own, in an
#   automation window with no cookies of the user's; it opens on the screen for about 10 seconds,
#   under the safari lock, since Safari takes one such window at a time.
# Pass: page-cache.py passes in Chromium and Firefox, and in Safari unless this machine has none or
# its remote automation is off, which the last line then names.
# Each engine's lines are kept in $RV_ART/logs/page-cache-<agent id>-<engine>.txt. To see it fail,
# run it on v1.14.0 (RV_IMAGE=<that image> before bash, under another agent id): six dead lines.
# Last line: page-cache: PASS (the engines that passed)|FAIL|INCONCLUSIVE.
# Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-page-cache}" || exit 1

[ "$#" -gt 0 ] || set -- chromium firefox safari
for engine in "$@"; do
  case "$engine" in
    chromium | firefox | safari) ;;
    *) echo "page-cache: engine must be chromium, firefox or safari, not '$engine'" >&2; exit 2 ;;
  esac
done

setup_failed() {
  echo "page-cache: INCONCLUSIVE ($1)"
  exit 3
}

sfx="$(date -u +%H%M%S)"
ctr="$(rv_n "cache-$sfx")"
base="$(rv_url 0)"
jar="$(rv_jar cache)"
locked=0
stop() {
  rv_end_children
  [ "$locked" = 0 ] || rv_unlock safari > /dev/null
  docker stop -t 30 "$ctr" "$ctr-mock" > /dev/null 2>&1
}
trap stop EXIT
rv_image
{ rv_net "$ctr" && rv_vol "$ctr"; } || setup_failed "Docker setup"
rv_mock "$ctr-mock" "$ctr" cache-mock --items 40 --seed 42 > /dev/null || setup_failed "mock"
rv_run "$ctr" --network "$ctr" -p "$(rv_port 0):8877" -e TZ=UTC -v "$ctr:/data" "$RV_IMAGE" \
  > /dev/null || setup_failed "container"
rv_wait "$ctr" 'Application startup complete' 120 || setup_failed "no startup"
rv_setup "$base" > /dev/null
rv_login "$base" "$jar" > /dev/null
code="$(rv_add "$base" "$jar" Cache sonarr http://cache-mock:9100/sonarr random)"
[ "$code" = 200 ] || setup_failed "adding the instance answered $code"

passed=""
failed=0
unproven=""
note=""
for engine in "$@"; do
  if [ "$engine" = safari ]; then
    echo "page-cache: waiting up to 2 minutes for the safari lock"
    rv_lock safari 2 || { unproven="$unproven safari"; continue; }
    locked=1
  else
    uv run --frozen --group e2e playwright install "$engine" > /dev/null
  fi
  rv_rec "page-cache-$RV_AGENT-$engine" uv run --frozen --group e2e python "$RV_BIN/page-cache.py" \
    "$(rv_bhost cache 0)" "$engine"
  case "$?:$engine" in
    0:*) passed="$passed $engine" ;;
    6:*) failed=1 ;;
    4:safari) note="; safari NOT RUN: see its line" ;;
    *) unproven="$unproven $engine" ;;
  esac
done
rv_alive "$ctr" || failed=1

if [ "$failed" = 1 ]; then
  echo "page-cache: FAIL"
  exit 1
elif [ -n "$unproven" ] || [ -z "$passed" ]; then
  echo "page-cache: INCONCLUSIVE (no result from${unproven:- any browser})"
  exit 3
fi
echo "page-cache: PASS (${passed# }$note)"
