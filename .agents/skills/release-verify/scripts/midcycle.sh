#!/usr/bin/env bash
# Full tier (midcycle): the race fixture and one change at a time against a cycle that is running.
# Usage: RV_AGENT_ID=<caller's agent id> bash midcycle.sh COMMAND
#   start   network, mock (2,000 items), the container rv_n race at debug level on port offset 14,
#           setup, and the fixture instance, a Sonarr in Chronological order
#   walk    Run now, one cycle after another, until the missing page offset is above 1
#   reset | save | upgrade-off | upgrade-off-radarr | double-run | stale | lap
#           make the change midcycle.md describes, record it (midcycle.py or stale-cycle.py), judge
#           it (midcycle-judge.py) and put the fixture back. reset and save walk first;
#           upgrade-off-radarr adds a Radarr, whose upgrade pass keeps the item offset a Sonarr
#           never writes
#   finish  a refused form as the control for the count of refused forms, the log's counts, the stop
# Every command but start and finish takes 1 to 6 minutes: run it in the background. The output is
# kept in $RV_ART/logs/midcycle-COMMAND.txt with the exit code as its last line, which is there only
# once the command has ended. The container's log is counted and never printed or saved.
# Exit: 0 done or PASS, 1 failed or FAIL, 2 bad usage, 3 INCONCLUSIVE (run the command again).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-midcycle}" || exit 1

cmd="${1:-}"
c="$(rv_n race)"
mock="$(rv_n race-mock)"
net="$(rv_n race-net)"
base="$(rv_url 14)"
bbase="$(rv_bhost race 14)"
jar="$(rv_jar race)"
. "$here/form.sh" "$c" "$base" "$jar"
# Cycles long enough to act in (20 searches at 3 s), none but Run now's after the first (Sleep 60),
# no cap that ends the upgrade pass, whose last line marks a cycle's end, and a cooldown, without
# which the walk comes back to what it has just searched.
fixture=(search_order=chronological sonarr_search_mode=episode missing_enabled=on cutoff_enabled=on
  upgrade_enabled=on batch_size=20 hourly_cap=1000 cooldown_days=1 cutoff_batch_size=3
  cutoff_hourly_cap=0 upgrade_batch_size=3 upgrade_hourly_cap=0 sleep_interval_mins=60)
id_of() { rv_q "$c" "SELECT id FROM instances WHERE name = '$1'" | jq -r '.[0].id // empty'; }
offsets_of() { rv_q "$c" "SELECT missing_page_offset m, cutoff_page_offset c, upgrade_item_offset i, upgrade_series_offset s, upgrade_enabled u FROM instances WHERE id = $1" | jq -c '.[0]'; }

wait_count() {  # wait_count TEXT N CAP_SECONDS: until TEXT is in the log N times
  local cap=$(($(date -u +%s) + $3))
  while [ "$(rv_count "$c" "$1")" -lt "$2" ]; do
    rv_alive "$c" || return 1
    [ "$(date -u +%s)" -lt "$cap" ] || { echo "'$1' not seen $2 times within $3 s"; return 1; }
    sleep 2
  done
}

one_cycle() {  # one_cycle NAME ID: Run now, to the end of the cycle's upgrade pass
  local n
  n="$(rv_count "$c" "[$1] upgrade pass complete: ")"
  echo "$1: Run now $(rv_form_run "$2")"
  wait_count "[$1] upgrade pass complete: " $((n + 1)) 200 || return 1
  echo "$1: offsets $(offsets_of "$2")"
}

walk() {  # A page is left only once every row on it was used, so this takes about three cycles.
  local _
  wait_count '[Sonarr] upgrade pass complete: ' 1 200 || return 1
  for _ in 1 2 3 4 5; do
    [ "$(offsets_of "$id" | jq .m)" -gt 1 ] && { echo "Sonarr: offsets $(offsets_of "$id")"; return 0; }
    one_cycle Sonarr "$id" || return 1
  done
  echo "the missing page offset is still 1 after five cycles"
  return 1
}

act() {  # act KIND ACTION ID: change something during ID's cycle, then judge the record
  uv run --frozen --group e2e python "$here/midcycle.py" "$2" "$1" "$c" "$bbase" "$3" > "$RV_TMP/midcycle-act.out" 2>&1 \
    || { tail -5 "$RV_TMP/midcycle-act.out"; return 1; }
  uv run --frozen python "$here/midcycle-judge.py" "$1" "$RV_ART/logs/midcycle-$1.json"
}

wait_behind() {  # wait_behind KIND: Run now during a scheduled cycle, then judge the record
  local cycle searched head record="$RV_ART/logs/stale-cycle-$1.json"
  uv run --frozen --group e2e python "$here/stale-cycle.py" "$1" "$c" "$bbase" "$id" > "$RV_TMP/midcycle-act.out" 2>&1 \
    || { tail -5 "$RV_TMP/midcycle-act.out"; return 1; }
  [ "$1" = lap ] || { uv run --frozen python "$here/midcycle-judge.py" "$1" "$record"; return; }
  cycle="$(jq -r '.[] | select(.event == "cycles in search_log") | .rows[] | select(.cycle_trigger == "run_now") | .cycle_id' "$record")"
  searched="$(rv_q "$c" "SELECT item_id FROM search_log WHERE cycle_id = '$cycle' AND search_kind = 'missing' AND action = 'searched' ORDER BY id" | jq -c 'map(.item_id)')"
  head="$(rv_mcall "$mock" GET '/sonarr/api/v3/wanted/missing?page=1&pageSize=5&sortKey=airDateUtc&sortDirection=ascending' | jq -c '.records | map(.id)')"
  uv run --frozen python "$here/midcycle-judge.py" lap "$record" "$searched" "$head"
}

start() {
  rv_image
  docker network inspect "$net" > /dev/null 2>&1 || rv_net "$net" || return 1
  rv_mock "$mock" "$net" race-mock --items 2000 --seed 42 > /dev/null || return 1
  rv_vol "$c" || return 1
  rv_run "$c" --network "$net" -p "$(rv_port 14):8877" -e TZ=UTC -e HOUNDARR_LOG_LEVEL=debug -v "$c:/data" "$RV_IMAGE" > /dev/null || return 1
  rv_wait "$c" 'Application startup complete' 90 || return 1
  rv_wait "$mock" 'Application startup complete' 30 || return 1
  echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
  rv_form_add Sonarr sonarr http://race-mock:9100/sonarr "${fixture[@]}" || return 1
  rv_form_inst
}

radarr() {
  local rid
  rid="$(id_of 'Race Radarr')"
  if [ -z "$rid" ]; then
    rv_form_add 'Race Radarr' radarr http://race-mock:9100/radarr search_order=chronological cutoff_enabled=off \
      batch_size=5 upgrade_batch_size=3 upgrade_hourly_cap=0 sleep_interval_mins=60 || return 1
    rid="$(id_of 'Race Radarr')"
    wait_count '[Race Radarr] upgrade pass complete: ' 1 90 || return 1
  else
    rv_form_upd "$rid" search_order=chronological upgrade_enabled=on upgrade_batch_size=3 upgrade_hourly_cap=0 || return 1
    one_cycle 'Race Radarr' "$rid" || return 1
  fi
  sleep 2
  echo "Race Radarr after a cycle nothing met, i has to be above 0: $(offsets_of "$rid")"
  act upgrade-off-radarr upgrade-off "$rid"
}

lap() {  # At Cooldown 0 and Batch 5 three cycles end on page 1, and the next one moves to page 2.
  local _
  echo "save $(rv_form_upd "$id" cooldown_days=0 batch_size=5 cutoff_enabled=off upgrade_enabled=on upgrade_batch_size=1 upgrade_hourly_cap=0)"
  for _ in 1 2 3; do one_cycle Sonarr "$id" || return 1; done
  wait_behind lap
}

finish() {
  local n refused rc=0
  n="$(rv_count "$c" 'HTMX validation error on')"
  refused="$(rv_req POST "$base" "$jar" "/settings/instances/$id" --data-urlencode batch_size=abc)"
  echo "refused forms: $n before, a form with batch_size=abc answers $refused, then $(rv_count "$c" 'HTMX validation error on')"
  { [ "$n" = 0 ] && [ "$refused" = 422 ] && [ "$(rv_count "$c" 'HTMX validation error on')" = 1 ]; } || rc=1
  echo "Traceback $(rv_count "$c" Traceback) beside $(rv_count "$c" 'Application startup complete') startup line"
  [ "$(rv_count "$c" Traceback) $(rv_count "$c" 'Application startup complete')" = '0 1' ] || rc=1
  docker stop -t 30 "$c" > /dev/null
  echo "stopped: $(rv_exit "$c")"
  [ "$(rv_exit "$c")" = 'exited 0 restarts=0' ] || rc=1
  docker logs "$mock" > "$RV_ART/logs/midcycle-race-mock.log" 2>&1
  docker stop -t 10 "$mock" > /dev/null
  return "$rc"
}

run() {
  local rc=0
  case "$cmd" in
    start) start; return ;;
    finish) finish; return ;;
    walk) walk; return ;;
    reset | save) { walk && act "$cmd" "$cmd" "$id"; } || rc=$? ;;
    upgrade-off) act upgrade-off upgrade-off "$id" || rc=$? ;;
    upgrade-off-radarr) radarr || rc=$?; return "$rc" ;;
    double-run) act double-run double-run "$id"; return ;;
    stale) wait_behind stale; return ;;
    lap) lap || rc=$? ;;
  esac
  # This Edit save also puts both page offsets back to 1.
  echo "fixture put back: $(rv_form_upd "$id" "${fixture[@]}")"
  rv_form_inst "WHERE id = $id"
  return "$rc"
}

case "$cmd" in
  start | walk | reset | save | upgrade-off | upgrade-off-radarr | double-run | stale | lap | finish) ;;
  *) sed -n '2,17s/^# \{0,1\}//p' "$0" >&2; exit 2 ;;
esac
out="$RV_ART/logs/midcycle-$cmd.txt"
rm -f "$out"
id=
[ "$cmd" = start ] || id="$(id_of Sonarr)"
{ echo "midcycle.sh $cmd at $(rv_now), load $(uptime | sed 's/.*averages*: //')"; run; } > "$out.part" 2>&1
rc=$?
echo "exit $rc" >> "$out.part"
mv "$out.part" "$out"
cat "$out"
exit "$rc"
