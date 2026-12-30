#!/usr/bin/env bash
# Full tier (engine): does a running container search the series in the order engine-turns.py
# computes? The control for engine-turns.sh, whose waits come from the engine without a server.
# Usage: RV_AGENT_ID=engine bash engine-live-turns.sh [OFFSET]     port offset, default 13
#   One Sonarr of 17 series, upgrade search alone, batch 1, limit 1, Chronological order. Before
#   every Run now the stored searches are aged by 31 minutes, so a cycle stands for the default 30
#   and every second one meets the used-up limit. It runs as many cycles as engine-turns.py needs
#   until every series had a search, about 2 minutes.
# Saves $RV_ART/logs/engine-live-turns.log, .json (first search per series, in hours) and
# engine-live-turns-expected.json. The container, its volume, mock and network stay until cleanup.
# Pass: the two agree for every series. Exit: 0 PASS, 1 FAIL, 2 a step did not work.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-turns}" || exit 1

off="${1:-13}"
c="$(rv_n engine-turns)"
net="$(rv_n engine-turns-net)"
mock="$(rv_n engine-turns-mock)"
base="$(rv_url "$off")"
jar="$(rv_jar engine-turns)"
expected="$RV_ART/logs/engine-live-turns-expected.json"
seen="$RV_ART/logs/engine-live-turns.json"
log="$RV_ART/logs/engine-live-turns.log"
. "$RV_BIN/form.sh" "$c" "$base" "$jar"

docker run --rm -v "$RV_WT/tests:/mock/tests:ro" -v "$RV_BIN:/rv:ro" -e PYTHONPATH=/mock:/app/src \
  --entrypoint python "$RV_IMAGE" /rv/engine-turns.py run --library items:170:0:0.7 > "$expected" || exit 2
cycles="$(jq '.hours * 2' "$expected")"

rv_net "$net" || exit 2
rv_mock "$mock" "$net" turns-mock --items 170 --seed 42 --missing-ratio 0 --cutoff-ratio 0.7 > /dev/null || exit 2
rv_vol "$c" || exit 2
rv_run "$c" --network "$net" -p "$(rv_port "$off"):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 2
rv_wait "$mock" 'Application startup complete' 60 || exit 2
rv_wait "$c" 'Application startup complete' 120 || exit 2
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
rv_form_add Turns sonarr http://turns-mock:9100/sonarr search_order=chronological missing_enabled=off cutoff_enabled=off \
  upgrade_batch_size=1 upgrade_hourly_cap=1 upgrade_series_window_size=5 sleep_interval_mins=60
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Turns'" | jq -r '.[0].id')"

# The first cycle is the scheduled one, 10 s after the add.
k=1
while :; do
  end=$(($(date -u +%s) + 60))
  until [ "$(rv_count "$c" '[Turns] cycle complete')" -ge "$k" ]; do
    rv_alive "$c" || exit 2
    [ "$(date -u +%s)" -lt "$end" ] || { echo "engine-live-turns: cycle $k did not end in 60 s"; exit 2; }
    sleep 0.3
  done
  [ "$k" -lt "$cycles" ] || break
  # A Run now joins a manual cycle that has logged its last line but not ended yet.
  sleep 0.8
  rv_x "$c" "UPDATE search_log SET timestamp = strftime('%Y-%m-%dT%H:%M:%fZ', timestamp, '-31 minutes') WHERE instance_id = $id" > /dev/null
  code="$(rv_form_run "$id")"
  [ "$code" = 202 ] || { echo "engine-live-turns: Run now answered $code"; exit 2; }
  k=$((k + 1))
done
docker stop -t 30 "$c" > /dev/null
rv_logs "$c" engine-live-turns

# Episode ids start at 1000, ten to a series; the k-th pass stands for hour k / 2.
awk 'index($0, "[Turns] starting upgrade pass") { k++ }
  index($0, "[Turns] upgrade searched ") { s = int(($NF - 1000) / 10) + 1; if (!(s in first)) first[s] = k / 2 }
  END { printf "{"; for (s in first) { printf "%s\"%d\": %s", sep, s, first[s]; sep = ", " } print "}" }' "$log" > "$seen"
echo "$k cycles, exit state $(rv_exit "$c"), Traceback x$(grep -c Traceback "$log")"
verdict="$(jq -rn --slurpfile seen "$seen" --slurpfile want "$expected" '
  $want[0].first as $w | [$w | to_entries[] | select(.value != $seen[0][.key]) | "series \(.key): \($seen[0][.key]) h, expected \(.value) h"]
  | if ($w | length) != 17 then "the expected run holds \($w | length) series, not 17" elif length > 0 then join("\n") else "PASS" end')"
[ "$verdict" = PASS ] || { printf '%s\nengine-live-turns: FAIL\n' "$verdict"; exit 1; }
echo "engine-live-turns: PASS, 17 of 17 series searched first at the expected hour"
