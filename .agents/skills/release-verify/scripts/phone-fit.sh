#!/usr/bin/env bash
# Full tier: on the simulated iPhone phone.sh started, measure whether the pages and dialogs fit
# when an instance has a very long name, then change one of its settings with iOS's own picker.
# Usage: bash phone-fit.sh   (offsets 20 and 21; about 2.5 minutes, so start it in the background)
#   Starts Houndarr with one instance on a mock, runs phone-fit.py in Safari through its remote
#   automation, then phone-proxy.py and phone-edit.py, which taps like a finger.
#   One image per phone, as phone-walk.sh; run it before phone-walk.sh --sideways.
# Pass: phone-fit.py and phone-edit.py pass, and of everything stored for the instance only the
# search mode chosen in the picker changed. The pictures still need a look.
# Last line: phone-fit-all: PASS|FAIL|INCONCLUSIVE. Exit: 0 PASS, 1 FAIL, 3 INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-phone}" || exit 1
rv_image

stopped() {
  echo "phone-fit-all: INCONCLUSIVE ($1)"
  exit 3
}

[ -f "$RV_TMP/phone-udid" ] || stopped "no phone is up: phone.sh up"
udid="$(cat "$RV_TMP/phone-udid")"
image="$(docker image inspect -f '{{.Id}}' "$RV_IMAGE")" || stopped "no image $RV_IMAGE"
walked="$(cat "$RV_TMP/phone-image" 2> /dev/null)"
[ "${walked:-$image}" = "$image" ] \
  || stopped "this phone has seen another image: phone.sh down, then up"
sfx="$(date -u +%H%M%S)"
ctr="$(rv_n "phone-fit-$sfx")"
base="$(rv_url 20)"
jar="$(rv_jar phone-fit)"
log="$RV_ART/logs/phone-fit-$sfx.jsonl"
shots="$RV_ART/shots/phone-fit-$sfx"
: > "$log"
finish() {
  rv_end_children
  docker stop -t 30 "$ctr" "$ctr-mock" > /dev/null 2>&1
}
trap finish EXIT
{ rv_net "$ctr" && rv_vol "$ctr"; } || stopped "Docker setup"
rv_mock "$ctr-mock" "$ctr" phone-mock --items 40 --seed 42 > /dev/null || stopped "mock"
rv_run "$ctr" --network "$ctr" -p "$(rv_port 20):8877" -e TZ=UTC -v "$ctr:/data" "$RV_IMAGE" \
  > /dev/null || stopped "container"
rv_wait "$ctr" 'Application startup complete' 120 || stopped "no startup"
rv_setup "$base" > /dev/null
rv_login "$base" "$jar" > /dev/null
name="Sonarr$(printf '%047d' 0 | tr 0 x)E"
code="$(rv_add "$base" "$jar" "$name" sonarr http://phone-mock:9100/sonarr random)"
[ "$code" = 200 ] || stopped "adding the instance answered $code"
id="$(rv_q "$ctr" "SELECT MAX(id) AS id FROM instances" | jq -r '.[0].id')"
echo "$image" > "$RV_TMP/phone-image"

failed=0
unproven=""
uv run --frozen --group e2e python -B "$RV_BIN/phone-fit.py" "$base" "$id" "$udid" "$shots"
case "$?" in
  0) ;;
  6) failed=1 ;;
  *) unproven="phone-fit.py: see its last line" ;;
esac

stored() {  # stored: the instance as saved, without its key and what a running cycle moves
  rv_q "$ctr" "SELECT * FROM instances WHERE id = $id" | jq -cS '.[0] | with_entries(select(.key
    | test("_offset$|^(encrypted_api_key|updated_at|monitored_total|unreleased_count|snapshot_refreshed_at)$")
    | not))'
}
before="$(stored)"
"$RV_WT/.venv/bin/python" "$RV_BIN/phone-proxy.py" "$(rv_port 21)" "$base" "$log" &
proxy=$!
sleep 1
kill -0 "$proxy" 2> /dev/null || stopped "phone-proxy.py did not start on port $(rv_port 21)"
"$RV_WT/.venv/bin/python" -B "$RV_BIN/phone-edit.py" "http://127.0.0.1:$(rv_port 21)" "$log" \
  "$udid" "$shots"
case "$?" in
  0) ;;
  6) failed=1 ;;
  *) unproven="${unproven:+$unproven; }phone-edit.py stopped" ;;
esac
changed="$(jq -cn --argjson a "$before" --argjson b "$(stored)" \
  '[$b | to_entries[] | select($a[.key] != .value) | {(.key): [$a[.key], .value]}] | add // {}')"
if [ "$changed" = '{"sonarr_search_mode":["episode","season_context"]}' ]; then
  echo "PASS  stored: only the search mode changed"
else
  echo "FAIL  stored: $changed (want sonarr_search_mode alone, episode to season_context)"
  [ -n "$unproven" ] || failed=1
fi

echo "pictures: $shots"
rv_alive "$ctr" || failed=1
[ "$failed" = 0 ] || { echo "phone-fit-all: FAIL"; exit 1; }
[ -z "$unproven" ] || stopped "$unproven"
echo "phone-fit-all: PASS"
