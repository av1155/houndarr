#!/usr/bin/env bash
# Full tier: walk through Houndarr on the simulated iPhone phone.sh started, with real taps and the
# on-screen keyboard. Usage: bash phone-walk.sh [--sideways]   (offsets 20 and 21; about 2 minutes,
#   so start it with run_in_background)
#   Starts Houndarr with one instance on a mock, phone-proxy.py in front of it, then phone-walk.py,
#   then page-cache.py for Safari's own Back. --sideways turns the phone first and runs only the
#   steps that differ; run it last, since AXe can turn the phone back only through a restart.
#   One image per phone: Safari keeps a build's scripts for good, so it would test the next image
#   with the last one's.
#   v1.14.0 is its control, on a phone of its own: RV_IMAGE=<that image> RV_ART=<folder> before bash.
# Pass: phone-walk.py and page-cache.py pass. The pictures, in the folder the pictures: line names,
# still need a look (references/scenarios/phone.md says at what).
# Last line: phone: PASS|FAIL|INCONCLUSIVE. Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-phone}" || exit 1

case "${1:-}" in
  '' | --sideways) held="${1:-}" ;;
  *) echo "usage: bash phone-walk.sh [--sideways]" >&2; exit 2 ;;
esac

stopped() {
  echo "phone: INCONCLUSIVE ($1)"
  exit 3
}

[ -f "$RV_TMP/phone-udid" ] || stopped "no phone is up: phone.sh up"
udid="$(cat "$RV_TMP/phone-udid")"
image="$(docker image inspect -f '{{.Id}}' "$RV_IMAGE")" || stopped "no image $RV_IMAGE"
walked="$(cat "$RV_TMP/phone-image" 2> /dev/null)"
[ "${walked:-$image}" = "$image" ] \
  || stopped "this phone has seen another image: phone.sh down, then up"
sfx="$(date -u +%H%M%S)"
ctr="$(rv_n "phone-$sfx")"
base="$(rv_url 20)"
jar="$(rv_jar phone)"
log="$RV_ART/logs/phone$held-$sfx.jsonl"
shots="$RV_ART/shots/phone$held-$sfx"
: > "$log"
finish() {
  rv_end_children
  docker stop -t 30 "$ctr" "$ctr-mock" > /dev/null 2>&1
}
trap finish EXIT
rv_image
{ rv_net "$ctr" && rv_vol "$ctr"; } || stopped "Docker setup"
rv_mock "$ctr-mock" "$ctr" phone-mock --items 40 --seed 42 > /dev/null || stopped "mock"
rv_run "$ctr" --network "$ctr" -p "$(rv_port 20):8877" -e TZ=UTC -v "$ctr:/data" "$RV_IMAGE" \
  > /dev/null || stopped "container"
rv_wait "$ctr" 'Application startup complete' 120 || stopped "no startup"
rv_setup "$base" > /dev/null
rv_login "$base" "$jar" > /dev/null
code="$(rv_add "$base" "$jar" Phone sonarr http://phone-mock:9100/sonarr random)"
[ "$code" = 200 ] || stopped "adding the instance answered $code"
"$RV_WT/.venv/bin/python" "$RV_BIN/phone-proxy.py" "$(rv_port 21)" "$base" "$log" &
proxy=$!
sleep 1
kill -0 "$proxy" 2> /dev/null || stopped "phone-proxy.py did not start on port $(rv_port 21)"

failed=0
unproven=""
echo "$image" > "$RV_TMP/phone-image"
"$RV_WT/.venv/bin/python" -B "$RV_BIN/phone-walk.py" "http://127.0.0.1:$(rv_port 21)" "$log" "$udid" \
  "$shots" ${held:+"$held"}
case "$?" in
  0) ;;
  6) failed=1 ;;
  *) unproven="the walk broke off" ;;
esac
if [ -z "$held" ]; then
  uv run --frozen --group e2e python "$RV_BIN/page-cache.py" "$base" iphone --udid "$udid"
  case "$?" in
    0) ;;
    6) failed=1 ;;
    *) unproven="${unproven:+$unproven; }Back in Safari: see its line" ;;
  esac
fi
echo "pictures: $shots"
rv_alive "$ctr" || failed=1
[ "$failed" = 0 ] || { echo "phone: FAIL"; exit 1; }
[ -z "$unproven" ] || stopped "$unproven"
echo "phone: PASS"
