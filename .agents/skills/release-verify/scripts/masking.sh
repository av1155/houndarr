#!/usr/bin/env bash
# Quick tier: a URL password must not reach the log, the rows, /api/status, the Logs page or the
# Settings table.
# Usage: bash masking.sh   (port offset 1; about 1 minute)
# Adds two instances whose URLs carry a random sentinel password, lets them cycle, cuts the mock
# off so each writes a Could not reach row, then counts the sentinel (grep -cF) on every surface.
# Controls: the sentinel is stored in instances.url, both instances wrote a Could not reach row, and
# httpx lines show [secure]. To see the zeros fail, run it on v1.13.4 with an evidence folder of its
# own: RV_IMAGE=<that image> RV_ART=<folder> before bash.
# Last line: masking: PASS|FAIL. Exit: 0 PASS, 1 FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-mask}" || exit 1

sfx="$(date -u +%H%M%S)"
net="$(rv_n "mask-net-$sfx")"
mock="$(rv_n "mask-mock-$sfx")"
ctr="$(rv_n "mask-$sfx")"
base="$(rv_url 1)"
jar="$(rv_jar mask)"
sentinel="rvsentinel$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
fails=0
judge() {
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
verdict_printed=0
finish() {
  [ "$verdict_printed" = 1 ] || echo "masking: FAIL (a setup step failed; see the lines above)"
  docker stop -t 30 "$ctr" "$mock" > /dev/null 2>&1
}
trap finish EXIT
rv_image

rv_net "$net" || exit 1
rv_mock "$mock" "$net" mask-mock --items 200 --seed 42 > /dev/null || exit 1
rv_vol "$ctr" || exit 1
rv_run "$ctr" --network "$net" -p "$(rv_port 1):8877" -e TZ=UTC -v "$ctr:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$ctr" 'Application startup complete' 120 || exit 1
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
echo "add Mask A $(rv_add "$base" "$jar" 'Mask A' sonarr "http://rvuser:$sentinel@mask-mock:9100/sonarr" random)"
echo "add Mask B $(rv_add "$base" "$jar" 'Mask B' radarr "http://:$sentinel@mask-mock:9100/radarr" random)"

stored="$(rv_q "$ctr" "SELECT COUNT(*) n FROM instances WHERE instr(url, '$sentinel') > 0" | jq -r '.[0].n')"
judge control-stored "$([ "$stored" = 2 ] && echo OK || echo NO)" "sentinel in instances.url for $stored of 2 instances"

cycled=0
for _ in $(seq 1 30); do
  rv_alive "$ctr" || break
  cycled="$(rv_q "$ctr" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE instance_id IS NOT NULL AND action != 'info'" | jq -r '.[0].n')"
  [ "$cycled" -ge 2 ] && break
  sleep 5
done
echo "instances with a cycle row: $cycled of 2 at $(rv_now)"
secure="$(docker logs "$ctr" 2>&1 | grep -F 'HTTP Request:' | grep -cF '[secure]')"
judge control-httpx "$([ "$secure" -ge 1 ] && echo OK || echo NO)" "httpx lines with [secure]: $secure"

docker network disconnect "$net" "$mock" || exit 1
echo "mock disconnected at $(rv_now)"
down=0
for _ in $(seq 1 36); do
  rv_alive "$ctr" || break
  down="$(rv_q "$ctr" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE message LIKE 'Could not reach%'" | jq -r '.[0].n')"
  [ "$down" -ge 2 ] && break
  sleep 5
done
judge control-outage "$([ "$down" -ge 2 ] && echo OK || echo NO)" "instances with a Could not reach row: $down of 2"
rv_q "$ctr" "SELECT instance_id, replace(message, char(10), ' ') AS message FROM search_log WHERE message LIKE 'Could not reach%' ORDER BY id" | jq -r '.[] | "      \(.instance_id): \(.message)"'

in_log="$(rv_count "$ctr" "$sentinel")"
rows="$(rv_q "$ctr" "SELECT * FROM search_log")"
in_rows="$(printf '%s\n' "$rows" | grep -cF -- "$sentinel")"
rows_ctl="$(printf '%s\n' "$rows" | grep -cF 'Could not reach')"
# A failed fetch must not leave the previous page's body behind for the next count.
fetch() {
  : > "$RV_BODY"
  curl -s -o "$RV_BODY" -w '%{http_code}' -b "$jar" "$base$1"
}
status_code="$(fetch /api/status)"
in_status="$(grep -cF -- "$sentinel" "$RV_BODY")"
status_names="$(grep -cF 'Mask A' "$RV_BODY")"
logs_code="$(fetch '/logs?hide_system=false')"
in_logs_page="$(grep -cF -- "$sentinel" "$RV_BODY")"
logs_rows="$(grep -cF 'Could not reach' "$RV_BODY")"
api_code="$(fetch '/api/logs?limit=500')"
in_api_logs="$(grep -cF -- "$sentinel" "$RV_BODY")"
api_rows="$(grep -oF 'Could not reach' "$RV_BODY" | grep -c .)"
settings_code="$(fetch /settings)"
in_settings="$(grep -cF -- "$sentinel" "$RV_BODY")"
settings_names="$(grep -cF 'Mask A' "$RV_BODY")"
judge log "$([ "$in_log" = 0 ] && echo OK || echo NO)" "sentinel in the container log: $in_log"
judge rows "$([ "$in_rows" = 0 ] && [ "$rows_ctl" -ge 1 ] && echo OK || echo NO)" \
  "sentinel in search_log: $in_rows (control: Could not reach rows in the same read x$rows_ctl)"
judge api-status "$([ "$in_status" = 0 ] && [ "$status_code" = 200 ] && [ "$status_names" -ge 1 ] && echo OK || echo NO)" \
  "sentinel in /api/status: $in_status (control: HTTP $status_code, Mask A x$status_names)"
judge logs-page "$([ "$in_logs_page" = 0 ] && [ "$logs_code" = 200 ] && [ "$logs_rows" -ge 1 ] && echo OK || echo NO)" \
  "sentinel in /logs?hide_system=false: $in_logs_page (control: HTTP $logs_code, Could not reach on the page x$logs_rows)"
judge api-logs "$([ "$in_api_logs" = 0 ] && [ "$api_code" = 200 ] && [ "$api_rows" -ge 1 ] && echo OK || echo NO)" \
  "sentinel in /api/logs: $in_api_logs (control: HTTP $api_code, Could not reach x$api_rows)"
judge settings-page "$([ "$in_settings" = 0 ] && [ "$settings_code" = 200 ] && [ "$settings_names" -ge 1 ] && echo OK || echo NO)" \
  "sentinel in /settings: $in_settings (control: HTTP $settings_code, Mask A x$settings_names)"

docker stop -t 30 "$ctr" > /dev/null
rv_logs "$ctr" masking
echo "evidence: $RV_ART/logs/masking.log; containers $ctr, $mock and network $net stay, stopped, until cleanup"
verdict_printed=1
echo "masking: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
[ "$fails" -eq 0 ] || exit 1
