#!/usr/bin/env bash
# Full tier: the next release's What's-new window on the simulated iPhone phone.sh started, as
# everyone meets it once after the update: the longest text the app shows, on its smallest screen.
# Usage: bash phone-whatsnew.sh   (offsets 20 and 21; about 1 minute, start it in the background)
#   Runs the image under test with VERSION and CHANGELOG.md mounted as the bump will write them
#   ([Unreleased] promoted to RV_TARGET_VERSION, or to the next patch when that is blank), one
#   instance on a mock, and the previous tag's version as the last one seen.
#   One image per phone, as phone-walk.sh; run it before phone-walk.sh --sideways.
# Pass: phone-whatsnew.py passes, and the last seen version is the previous tag's before and the new
# one after. The pictures still need a look: no line may run out of the window.
# Last line: phone-whatsnew: PASS|FAIL|INCONCLUSIVE|N/A ([Unreleased] has no bullets).
# Exit: 0 PASS or N/A, 1 FAIL, 3 INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-phone}" || exit 1
rv_image

stopped() {
  echo "phone-whatsnew: INCONCLUSIVE ($1)"
  exit 3
}

awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f' "$RV_WT/CHANGELOG.md" \
  | grep -q '^- ' || { echo "phone-whatsnew: N/A ([Unreleased] has no bullets)"; exit 0; }
[ -f "$RV_TMP/phone-udid" ] || stopped "no phone is up: phone.sh up"
udid="$(cat "$RV_TMP/phone-udid")"
image="$(docker image inspect -f '{{.Id}}' "$RV_IMAGE")" || stopped "no image $RV_IMAGE"
walked="$(cat "$RV_TMP/phone-image" 2> /dev/null)"
[ "${walked:-$image}" = "$image" ] \
  || stopped "this phone has seen another image: phone.sh down, then up"
current="$(tr -d '[:space:]' < "$RV_WT/VERSION")"
next="${RV_TARGET_VERSION:-$(printf '%s' "$current" | awk -F. '{print $1 "." $2 "." $3 + 1}')}"
sfx="$(date -u +%H%M%S)"
ctr="$(rv_n "phone-wn-$sfx")"
base="$(rv_url 20)"
jar="$(rv_jar phone-wn)"
files="$RV_ART/logs/phone-wn-$sfx"
log="$files.jsonl"
shots="$RV_ART/shots/phone-wn-$sfx"
mkdir -p "$files"
: > "$log"
printf '%s\n' "$next" > "$files/VERSION"
V="$next" D="$(date -u +%F)" perl -0pe \
  's/^## \[Unreleased\]\n/## [Unreleased]\n\n---\n\n## [$ENV{V}] - $ENV{D}\n/m' \
  "$RV_WT/CHANGELOG.md" > "$files/CHANGELOG.md"
grep -qF "## [$next] - " "$files/CHANGELOG.md" || stopped "the block was not promoted"
finish() {
  rv_end_children
  docker stop -t 30 "$ctr" "$ctr-mock" > /dev/null 2>&1
}
trap finish EXIT
{ rv_net "$ctr" && rv_vol "$ctr"; } || stopped "Docker setup"
rv_mock "$ctr-mock" "$ctr" phone-mock --items 40 --seed 42 > /dev/null || stopped "mock"
rv_run "$ctr" --network "$ctr" -p "$(rv_port 20):8877" -e TZ=UTC -v "$ctr:/data" \
  -v "$files/VERSION:/app/VERSION:ro" -v "$files/CHANGELOG.md:/app/CHANGELOG.md:ro" "$RV_IMAGE" \
  > /dev/null || stopped "container"
rv_wait "$ctr" 'Application startup complete' 120 || stopped "no startup"
rv_setup "$base" > /dev/null
rv_login "$base" "$jar" > /dev/null
code="$(rv_add "$base" "$jar" Phone sonarr http://phone-mock:9100/sonarr random)"
[ "$code" = 200 ] || stopped "adding the instance answered $code"
last_seen() {
  rv_q "$ctr" "SELECT value FROM settings WHERE key = 'changelog_last_seen_version'" \
    | jq -r '.[0].value'
}
rv_x "$ctr" "UPDATE settings SET value = '${RV_PREV_TAG#v}' WHERE key = 'changelog_last_seen_version'" \
  > /dev/null
before="$(last_seen)"
[ "$before" = "${RV_PREV_TAG#v}" ] || stopped "the last seen version reads $before"
echo "running $(docker exec "$ctr" cat /app/VERSION), last seen before: $before"
"$RV_WT/.venv/bin/python" "$RV_BIN/phone-proxy.py" "$(rv_port 21)" "$base" "$log" &
proxy=$!
sleep 1
kill -0 "$proxy" 2> /dev/null || stopped "phone-proxy.py did not start on port $(rv_port 21)"
echo "$image" > "$RV_TMP/phone-image"
"$RV_WT/.venv/bin/python" -B "$RV_BIN/phone-whatsnew.py" "http://127.0.0.1:$(rv_port 21)" "$log" \
  "$udid" "$shots"
rc=$?
after="$(last_seen)"
echo "last seen after: $after (want $next)"
echo "pictures: $shots"
[ "$rc" != 0 ] || [ "$after" = "$next" ] || rc=6
case "$rc" in
  0) echo "phone-whatsnew: PASS" ;;
  6) echo "phone-whatsnew: FAIL"; exit 1 ;;
  *) stopped "a step could not be taken" ;;
esac
