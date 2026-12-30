#!/usr/bin/env bash
# Full tier: in real Safari, leave a page while Run now is on its way, or click a menu link after
# signing out elsewhere, then come back with Back. The browser suite can't do this: Playwright
# switches the page cache off, and only Safari fails a request because its page is left.
# Usage: bash left-page.sh OFFSET PROXY_OFFSET [--control] [--udid UDID]
#   OFFSET       port offset of the Houndarr this starts, with one instance on a mock of its own
#   PROXY_OFFSET port offset the browser opens. Give each call its own: Safari keeps a page's
#                scripts for good, so the control's would stay in use on the same address
#   --control    take the three lines out of the image's app.js that see to both cases; the run then
#                has to show both faults, which proves the check can fail
#   --udid UDID  Safari on that booted simulated iPhone, whose simulator lock the caller holds,
#                instead of this Mac's, which opens on the screen for about 20 seconds under the
#                safari lock. One image per phone, as phone-walk.sh
# About 1.5 minutes, 45 seconds of it for the instance's first cycle. Pass: left-page.py passes, and
# Houndarr logged the Run now it was left with. Result in $RV_ART/logs/left-page-<engine>.txt.
# Last line: left-page: PASS|FAIL|INCONCLUSIVE|NOT RUN.
# Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE, 4 NOT RUN (Safari's remote automation is off).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-left-page}" || exit 1

usage() {
  echo "usage: bash left-page.sh OFFSET PROXY_OFFSET [--control] [--udid UDID]" >&2
  exit 2
}
off="${1:-}"
proxy="${2:-}"
case "$off/$proxy" in /* | */ | *[!0-9/]*) usage ;; esac
shift 2
engine=safari
extra=()
label=left-page
while [ "$#" -gt 0 ]; do
  case "$1" in
    --control)
      label=left-page-control
      extra+=(--control)
      ;;
    --udid)
      [ -n "${2:-}" ] || usage
      engine=iphone
      extra+=(--udid "$2")
      shift
      ;;
    *) usage ;;
  esac
  shift
done

inconclusive() {
  echo "$label: INCONCLUSIVE ($1)"
  exit 3
}

if [ "$engine" = iphone ]; then
  image="$(docker image inspect -f '{{.Id}}' "$RV_IMAGE")" || inconclusive "no image $RV_IMAGE"
  walked="$(cat "$RV_TMP/phone-image" 2> /dev/null)"
  [ "${walked:-$image}" = "$image" ] \
    || inconclusive "this phone has seen another image: phone.sh down, then up"
  echo "$image" > "$RV_TMP/phone-image"
fi

rv_image
sfx="$(date -u +%H%M%S)"
ctr="$(rv_n "left-$sfx")"
base="$(rv_url "$off")"
jar="$(rv_jar left)"
result="${label/left-page/left-page-$engine}"
locked=0
stop() {
  rv_end_children
  [ "$locked" = 0 ] || rv_unlock safari > /dev/null
  docker stop -t 30 "$ctr" "$ctr-mock" > /dev/null 2>&1
}
trap stop EXIT

mount=()
if [ "$label" = left-page-control ]; then
  inside=/app/src/houndarr/static/js/app.js
  mine="$RV_TMP/left-page-app.js"
  docker run --rm --entrypoint cat "$RV_IMAGE" "$inside" > "$mine.orig" || inconclusive "app.js"
  grep -vF -e "if (isRedirected) window.location.reload();" \
    -e "return timesLeft === leftBefore ?" \
    -e "addEventListener('pagehide', hideToasts" "$mine.orig" > "$mine"
  diff "$mine.orig" "$mine" > "$RV_ART/logs/$result.diff"
  [ "$(grep -c '^<' "$RV_ART/logs/$result.diff")" = 3 ] \
    || inconclusive "app.js no longer holds the three lines this takes out"
  mount=(-v "$mine:$inside:ro")
fi

{ rv_net "$ctr" && rv_vol "$ctr"; } || inconclusive "Docker setup"
rv_mock "$ctr-mock" "$ctr" left-mock --items 40 --seed 42 > /dev/null || inconclusive "mock"
rv_run "$ctr" --network "$ctr" -p "$(rv_port "$off"):8877" -e TZ=UTC -v "$ctr:/data" "${mount[@]}" \
  "$RV_IMAGE" > /dev/null || inconclusive "container"
rv_wait "$ctr" 'Application startup complete' 60 || inconclusive "no startup"
rv_setup "$base" > /dev/null
rv_login "$base" "$jar" > /dev/null
code="$(rv_add "$base" "$jar" Left sonarr http://left-mock:9100/sonarr random)"
[ "$code" = 200 ] || inconclusive "adding the instance answered $code"
rv_wait "$ctr" '[Left] upgrade pass complete' 90 || inconclusive "no first cycle"

if [ "$engine" = safari ]; then
  echo "left-page: waiting up to 2 minutes for the safari lock"
  rv_lock safari 2 || inconclusive "the safari lock is held"
  locked=1
fi
rv_rec "$result" uv run --frozen --group e2e python "$RV_BIN/left-page.py" "$base" \
  "$(rv_port "$proxy")" "$engine" "${extra[@]}"
rc=$?
rows="$(rv_q "$ctr" "SELECT COUNT(*) n FROM search_log WHERE cycle_trigger = 'run_now'" | jq -r '.[0].n')"
echo "log rows from Run now: ${rows:-none} (above 0: Houndarr took the request)"
case "$rc" in
  0) [ "${rows:-0}" -gt 0 ] || inconclusive "Houndarr never got the Run now" ;;
  4)
    echo "$label: NOT RUN (see the line above)"
    exit 4
    ;;
  6)
    echo "$label: FAIL"
    exit 1
    ;;
  *) inconclusive "see the lines above" ;;
esac
echo "$label: PASS"
