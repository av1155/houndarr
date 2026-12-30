#!/usr/bin/env bash
# Full tier (upgrade): does a tag exclude an older release stored still hold every search back?
# Usage: RV_AGENT_ID=<caller's agent id> bash exclude-check.sh CONTAINER MOCK OFFSET ID TAG
#   ID   a Radarr instance whose general Tag Exclude is TAG; no movie in the mock carries TAG yet
# Tags every movie, so the excluded set is all the instance could search, then runs three cycles.
# A cycle reads the tag list once, at its start, so one that was running when the tags went on
# still searches: only the cycles that started after the tags count. Then takes the tags off and
# runs one more cycle, which has to search: without it a 0 could come from an empty list. When
# every missing movie is on cooldown the lift can't show anything, and the result says so.
# 1 to 2 minutes. Last line: exclude-check: PASS|FAIL|INCONCLUSIVE.
# Exit: 0 PASS, 1 FAIL, 2 bad usage, 3 INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-exclude}" || exit 1

[ "$#" -eq 5 ] || { echo "usage: bash exclude-check.sh CONTAINER MOCK OFFSET ID TAG" >&2; exit 2; }
c="$1"
mock="$2"
base="$(rv_url "$3")"
id="$4"
tag="$5"
jar="$(rv_jar exclude)"
trap 'rv_tag_clear "$mock" radarr "$tag" > /dev/null' EXIT

row="$(rv_q "$c" "SELECT name, type, tag_filter_exclude x, cooldown_days d FROM instances WHERE id = $id" | jq -c '.[0]')"
echo "instance $id: $row; login $(rv_login "$base" "$jar")"
[ "$(printf '%s' "$row" | jq -r '"\(.type) \(.x)"')" = "radarr $tag" ] || { echo "exclude-check: FAIL (the stored exclude is not $tag)"; exit 1; }
name="$(printf '%s' "$row" | jq -r .name)"
start="[$name] starting search cycle"
end="[$name] cycle complete: "

run_cycle() {  # run_cycle SINCE: Run now, then wait until one more cycle since SINCE has ended
  local n cap
  n="$(docker logs --since "$1" "$c" 2>&1 | grep -cF -- "$end")"
  echo "Run now $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"
  cap=$(($(date -u +%s) + 60))
  while [ "$(docker logs --since "$1" "$c" 2>&1 | grep -cF -- "$end")" -le "$n" ]; do
    rv_alive "$c" || return 1
    [ "$(date -u +%s)" -lt "$cap" ] || { echo "no cycle ended within 60 s"; return 1; }
    sleep 1
  done
}
searched_since() {  # searched_since TIME: this instance's searches, and its rows the exclude skipped
  rv_q "$c" "SELECT COALESCE(SUM(action = 'searched'), 0) searched, COALESCE(SUM(reason = 'tag filter (excluded tag)'), 0) excluded FROM search_log WHERE instance_id = $id AND timestamp >= '$1'" | jq -c '.[0]'
}

free="$(rv_q "$c" "SELECT COUNT(*) n FROM cooldowns WHERE instance_id = $id AND search_kind = 'missing' AND searched_at > strftime('%Y-%m-%dT%H:%M:%f', 'now', '-$(printf '%s' "$row" | jq -r .d) days')" | jq -r '.[0].n')"
free=$(($(rv_mcall "$mock" GET '/radarr/api/v3/wanted/missing?page=1&pageSize=1&sortKey=movieMetadata.sortTitle' | jq .totalRecords) - free))
echo "missing movies off cooldown: $free"

rv_tag_all "$mock" radarr "$tag" > /dev/null
tagged="$(rv_now)"
sleep 1
for _ in 1 2 3; do run_cycle "$tagged" || { echo "exclude-check: FAIL (a cycle did not end)"; exit 1; }; done
first="$(docker logs -t --since "$tagged" "$c" 2>&1 | grep -F -- "$start" | head -1 | cut -c1-23)"
cycles="$(docker logs --since "${first}Z" "$c" 2>&1 | grep -cF -- "$end")"
held="$(searched_since "$first")"
echo "with every movie tagged, from the first cycle that started after it ($first): $cycles cycles, $held"

rv_tag_clear "$mock" radarr "$tag" > /dev/null
sleep 1
lifted="$(rv_now)"
run_cycle "$lifted" || { echo "exclude-check: FAIL (no cycle after the lift)"; exit 1; }
after="$(searched_since "${lifted%Z}")"
echo "with the tags off again: $after"

if [ "$(printf '%s' "$held" | jq .searched)" != 0 ] || [ "$(printf '%s' "$held" | jq .excluded)" = 0 ] || [ "$cycles" -lt 2 ]; then
  echo "exclude-check: FAIL"
  exit 1
fi
if [ "$(printf '%s' "$after" | jq .searched)" = 0 ]; then
  [ "$free" -gt 0 ] && { echo "exclude-check: FAIL (nothing searched after the lift)"; exit 1; }
  echo "exclude-check: INCONCLUSIVE (nothing was off cooldown)"
  exit 3
fi
echo "exclude-check: PASS"
