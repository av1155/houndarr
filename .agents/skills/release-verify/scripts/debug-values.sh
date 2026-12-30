#!/usr/bin/env bash
# Quick tier: at HOUNDARR_LOG_LEVEL=debug, setup, a password change, adding and editing an instance
# and its first search cycle must write no statement parameter values to the container log.
# Usage: bash debug-values.sh [OFFSET]   (port offset, default 2; the full tier's debug-level
# passes 15; about 40 seconds)
# Counts only, through debug-values-count.sh; the log is never printed or saved. Last line:
# debug-values: PASS|FAIL|INCONCLUSIVE, INCONCLUSIVE (exit 4) when a write step did not happen
# (setup, both logins 303, the instance added, batch_size 6 after the edit, a cycle with a search)
# or no control lines. The control is RV_IMAGE=<v1.13.4's image> before bash: it must FAIL, since
# that release still logged the values.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-debug}" || exit 1

off="${1:-2}"
case "$off" in
  '' | *[!0-9]*) echo "usage: bash debug-values.sh [OFFSET 0 to $RV_PORT_LAST]" >&2; exit 2 ;;
esac
[ "$off" -le "$RV_PORT_LAST" ] || { echo "usage: bash debug-values.sh [OFFSET 0 to $RV_PORT_LAST]" >&2; exit 2; }
sfx="$(date -u +%H%M%S)"
net="$(rv_n "dbg-net-$sfx")"
mock="$(rv_n "dbg-mock-$sfx")"
ctr="$(rv_n "dbg-$sfx")"
base="$(rv_url "$off")"
jar="$(rv_jar dbg)"
newpass="${RV_PASS}-2"
verdict_printed=0
finish() {
  [ "$verdict_printed" = 1 ] || echo "debug-values: FAIL (a setup step failed; see the lines above)"
  docker stop -t 30 "$ctr" "$mock" > /dev/null 2>&1
}
trap finish EXIT
rv_image

rv_net "$net" || exit 1
rv_mock "$mock" "$net" dbg-mock --items 200 --seed 42 > /dev/null || exit 1
rv_vol "$ctr" || exit 1
rv_run "$ctr" --network "$net" -p "$(rv_port "$off"):8877" -e TZ=UTC -e HOUNDARR_LOG_LEVEL=debug \
  -v "$ctr:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$ctr" 'Application startup complete' 120 || exit 1
setup="$(rv_setup "$base")"
login="$(rv_login "$base" "$jar")"
echo "setup $setup login $login"
echo "password change $(rv_req POST "$base" "$jar" /settings/account/password \
  --data-urlencode "current_password=$RV_PASS" --data-urlencode "new_password=$newpass" \
  --data-urlencode "new_password_confirm=$newpass")"
relogin="$(rv_login "$base" "$jar" "$newpass")"
echo "login with the new password $relogin (303 means the password change saved)"
echo "add $(rv_add "$base" "$jar" 'Debug Sonarr' sonarr http://dbg-mock:9100/sonarr random)"
id="$(rv_q "$ctr" "SELECT id FROM instances WHERE name = 'Debug Sonarr'" | jq -r '.[0].id // empty')"
echo "edit instance ${id:-none} $(rv_req POST "$base" "$jar" "/settings/instances/${id:-0}" \
  --data-urlencode 'name=Debug Sonarr' --data-urlencode type=sonarr \
  --data-urlencode url=http://dbg-mock:9100/sonarr --data-urlencode api_key=__UNCHANGED__ \
  --data-urlencode connection_verified=true --data-urlencode sonarr_search_mode=episode \
  --data-urlencode search_order=random --data-urlencode missing_enabled=on \
  --data-urlencode cutoff_enabled=on --data-urlencode upgrade_enabled=on \
  --data-urlencode batch_size=6 --data-urlencode sleep_interval_mins=1 \
  --data-urlencode hourly_cap=0 --data-urlencode cutoff_batch_size=3 \
  --data-urlencode cutoff_hourly_cap=0 --data-urlencode upgrade_batch_size=3 \
  --data-urlencode upgrade_hourly_cap=5)"
batch="$(rv_q "$ctr" "SELECT batch_size FROM instances WHERE id = ${id:-0}" | jq -r '.[0].batch_size // empty')"
echo "stored batch_size after the edit: ${batch:-none} (6 means the edit saved)"
rv_wait "$ctr" '[Debug Sonarr] cycle complete' 90
searched="$(rv_q "$ctr" "SELECT COUNT(*) AS n FROM search_log WHERE action = 'searched'" | jq -r '.[0].n')"
echo "searched rows: $searched"
bash "$here/debug-values-count.sh" "$ctr" | sed '$d'
result=${PIPESTATUS[0]}
steps_ok=0
[ "$setup" = 303 ] && [ "$login" = 303 ] && [ "$relogin" = 303 ] && [ -n "$id" ] && [ "$batch" = 6 ] \
  && [ "${searched:-0}" -ge 1 ] && steps_ok=1
echo "container $ctr (debug level: never save its log), $mock and $net stay, stopped, until cleanup"
verdict_printed=1
if [ "$result" = 1 ]; then
  echo "debug-values: FAIL"
elif [ "$result" = 0 ] && [ "$steps_ok" = 1 ]; then
  echo "debug-values: PASS"
elif [ "$result" = 0 ] || [ "$result" = 4 ]; then
  echo "debug-values: INCONCLUSIVE (want setup, both logins 303, the instance added, batch_size 6 and a searched row; or no DEBUG control lines)"
  result=4
else
  echo "debug-values: FAIL (debug-values-count.sh exited ${result:-unknown})"
  result=1
fi
exit "$result"
