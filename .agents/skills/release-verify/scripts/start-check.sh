#!/usr/bin/env bash
# Full tier (upgrade, rollback, long-jump): start the image under test for real on a volume another
# release wrote, use it, start it a second time and stop it. A dry run shows none of this.
# Usage: RV_AGENT_ID=<caller's agent id> bash start-check.sh LABEL OFFSET VOLUME NETWORK
#   LABEL    names the container (rv_n LABEL, kept stopped for the audit), logs/LABEL.log,
#            snap/LABEL.json and logs/LABEL-start-check.txt (what this prints)
#   VOLUME   a stopped volume; the server writes to it, so pass a copy of one you still need
#   NETWORK  holds the mock under the alias fixture-mock (rv_mock with --items 200 --seed 42)
# Judges: a clean start with one task per enabled instance; the login with RV_PASS; the pages, with
# the fixture's URL password never shown though older rows may hold it in clear; one Run now per
# enabled instance and a search from each one's missing and cutoff lists, where those are on; a
# second start that changes nothing in the database; the stop; the database after it. Prints the
# first start's database lines for the reader to judge.
# 40 to 120 seconds, most of it waiting for searches. Last line: start-check LABEL: PASS|FAIL.
# Exit: 0 PASS, 1 FAIL, 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-startcheck}" || exit 1

[ "$#" -eq 4 ] || { echo "usage: bash start-check.sh LABEL OFFSET VOLUME NETWORK" >&2; exit 2; }
# Runs itself once more behind tee, so the printed lines are kept too.
if [ "${RV_START_CHECK:-}" != "$1" ]; then
  trap rv_end_children EXIT
  RV_START_CHECK="$1" bash "$here/start-check.sh" "$@" 2>&1 | tee "$RV_ART/logs/$1-start-check.txt"
  exit "${PIPESTATUS[0]}"
fi
label="$1"
base="$(rv_url "$2")"
c="$(rv_n "$label")"
jar="$(rv_jar "$label")"
fails=0
judge() {
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
one() { rv_q "$c" "$1" | jq -r '.[0].n'; }
db_lines='Migrated database from|Schema v[0-9]+: |Database initialized'
bad_lines='Traceback|^(ERROR|CRITICAL):|Application startup failed|cannot be decrypted with'
verdict_printed=0
taken="$(docker container inspect -f yes "$c" 2> /dev/null)" # another call's container, which rv_run refuses
finish() {
  rv_end_children
  [ -n "$taken" ] || docker stop -t 30 "$c" > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "start-check $label: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT

rv_image
docker volume inspect "$3" > /dev/null 2>&1 || { echo "no volume $3"; exit 1; }
rv_run "$c" --network "$4" -p "$(rv_port "$2"):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$3:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 100 || exit 1
docker logs "$c" 2>&1 | grep -E "$db_lines" | sed 's/^/      first start: /'
enabled="$(one "SELECT COUNT(*) n FROM instances WHERE enabled = 1")"
tasks="$(rv_count "$c" 'Supervisor: started task for instance')"
judge tasks "$([ "$tasks" = "$enabled" ] && [ "$enabled" -gt 0 ] && echo OK || echo NO)" "$tasks started for $enabled enabled instances"
login="$(rv_login "$base" "$jar")"
judge login "$([ "$login" = 303 ] && echo OK || echo NO)" "$login"

leaks=0
masked=0
answers=
read_page() {
  answers="$answers $(rv_req GET "$base" "$jar" "$1")"
  leaks=$((leaks + $(grep -oF rvfixture "$RV_BODY" | grep -c .)))
  masked=$((masked + $(grep -oF ':[secure]@' "$RV_BODY" | grep -c .)))
}
for p in / /api/status /settings /logs; do read_page "$p"; done
clear="$(one "SELECT COUNT(*) n FROM search_log WHERE instr(message, 'rvfixture') > 0")"
for i in $(rv_q "$c" "SELECT DISTINCT instance_id i FROM search_log WHERE instr(message, 'rvfixture') > 0 AND instance_id IS NOT NULL" | jq -r '.[].i'); do
  read_page "/logs?instance_id=$i&action=error&hide_system=false"
done
judge pages "$([ -z "$(printf '%s' "$answers" | sed 's/ 200//g')" ] && echo OK || echo NO)" "answers$answers"
# A masked password on the same pages shows that the 0 could have been more.
creds="$(one "SELECT COUNT(*) n FROM instances WHERE instr(url, 'rvfixture') > 0")"
judge "password on the pages" "$([ "$leaks" = 0 ] && { [ "$masked" -gt 0 ] || [ "$creds" = 0 ]; } && echo OK || echo NO)" \
  "shown $leaks times, masked $masked times, stored in clear in $clear rows"

s0="$(one "SELECT COALESCE(MAX(id), 0) n FROM search_log")"
runs=
for i in $(rv_q "$c" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'); do
  runs="$runs $(rv_req POST "$base" "$jar" "/api/instances/$i/run-now")"
done
want="$(one "SELECT SUM(missing_enabled + cutoff_enabled) n FROM instances WHERE enabled = 1")"
end=$(($(date -u +%s) + 90))
while :; do
  n="$(one "SELECT COUNT(DISTINCT instance_id || search_kind) n FROM search_log WHERE id > $s0 AND action = 'searched' AND search_kind IN ('missing', 'cutoff')")"
  { [ "$n" -ge "$want" ] || [ "$(date -u +%s)" -ge "$end" ]; } && break
  rv_alive "$c" || break
  sleep 3
done
judge "run now" "$([ -n "$runs" ] && [ -z "$(printf '%s' "$runs" | sed 's/ 202//g')" ] && echo OK || echo NO)" "answers$runs"
judge searches "$([ "$n" = "$want" ] && [ "$want" -gt 0 ] && echo OK || echo NO)" "from $n of $want missing and cutoff lists"

docker stop -t 30 "$c" > /dev/null
first_exit="$(rv_exit "$c")"
rv_start "$c"
rv_wait "$c" 'Application startup complete' 60 "$(rv_since "$c")" || exit 1
second="$(docker logs --since "$(rv_since "$c")" "$c" 2>&1)"
changed="$(printf '%s\n' "$second" | grep -cE "$db_lines")"
ready="$(printf '%s\n' "$second" | grep -cF 'Database ready at')"
judge "second start" "$([ "$changed" = 0 ] && [ "$ready" = 1 ] && echo OK || echo NO)" \
  "$changed database lines beside 'Database ready at' x$ready, health $(curl -s -o /dev/null -w '%{http_code}' "$base/api/health")"
docker stop -t 30 "$c" > /dev/null
judge stops "$([ "$first_exit $(rv_exit "$c")" = 'exited 0 restarts=0 exited 0 restarts=0' ] && echo OK || echo NO)" "$first_exit, then $(rv_exit "$c")"
rv_logs "$c" "$label"
bad="$(grep -cE "$bad_lines" "$RV_ART/logs/$label.log")"
judge log "$([ "$bad" = 0 ] && grep -q '^INFO:' "$RV_ART/logs/$label.log" && echo OK || echo NO)" \
  "$bad error lines beside $(grep -c '^INFO:' "$RV_ART/logs/$label.log") INFO lines"
rv_snap "$3" "$label"
judge database "$(jq -r 'if .integrity == ["ok"] and .foreign_key_check == [] and ([.orphans[]] | add) == 0 then "OK" else "NO" end' "$RV_ART/snap/$label.json")" \
  "$(jq -c '{integrity, foreign_key_check, orphans, schema: .settings.schema_version}' "$RV_ART/snap/$label.json")"
verdict_printed=1
echo "start-check $label: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
[ "$fails" -eq 0 ]
