#!/usr/bin/env bash
# Full tier (midcycle): what do Admin > Reset settings and the refresh after it do to the cooldowns
# of a Sonarr that searches by season in all three passes? The reset touches no cooldown itself; the
# refresh that follows (every 10 minutes, at each start, and when an instance is enabled) deletes
# them, so a read right after the reset shows nothing.
# Usage: RV_AGENT_ID=<caller's agent id> bash reset-cooldowns.sh LABEL [IMAGE]
#   LABEL  names the container and its volume (rv_n cd-LABEL) and mock, the log and the lines saved
#          to $RV_ART/logs/reset-cooldowns-LABEL.txt. Port offset 14, network rv_n race-net
#   IMAGE  default RV_IMAGE. v1.14.0 is the control: it ends in FAIL on both upgrade lines
# Expects: the reset puts the search modes back, so the season cooldowns of the missing and cutoff
# passes go; upgrade cooldowns stay though the reset turned upgrade search off, except one whose
# episode is on the missing list (planted here, it proves that the refresh ran and deletes); and
# upgrade search, switched on again, searches none of the same seasons a second time.
# About 90 seconds. Last line: reset-cooldowns LABEL: PASS|FAIL. Exit: 0 PASS, 1 FAIL, 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-midcycle}" || exit 1

label="${1:-}"
case "$label" in '' | *[!a-z0-9-]*) echo "usage: bash reset-cooldowns.sh LABEL [IMAGE]" >&2; exit 2 ;; esac
img="${2:-$RV_IMAGE}"
c="$(rv_n "cd-$label")"
mock="$c-mock"
net="$(rv_n race-net)"
base="$(rv_url 14)"
jar="$(rv_jar "cd-$label")"
fails=0
judge() {
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
seasons() {  # seasons KIND: the season ids that pass has on cooldown, as a JSON list
  rv_q "$c" "SELECT item_id FROM cooldowns WHERE instance_id = $id AND search_kind = '$1' AND item_id < 0 ORDER BY item_id" | jq -c 'map(.item_id)'
}
all_rows() { rv_q "$c" "SELECT item_id, search_kind, searched_at FROM cooldowns WHERE instance_id = $id ORDER BY id" | jq -c .; }
passes_done() {  # passes_done N: wait until N upgrade passes have ended
  local cap=$(($(date -u +%s) + 90))
  while [ "$(rv_count "$c" '[Seasons] upgrade pass complete')" -lt "$1" ]; do
    rv_alive "$c" || return 1
    [ "$(date -u +%s)" -lt "$cap" ] || { echo "upgrade pass $1 did not end within 90 s"; return 1; }
    sleep 2
  done
}

main() {
  echo "image $img"
  docker network inspect "$net" > /dev/null 2>&1 || rv_net "$net" || return 1
  rv_mock "$mock" "$net" "cd-$label-mock" --items 200 --seed 42 > /dev/null || return 1
  rv_vol "$c" || return 1
  rv_run "$c" --network "$net" -p "$(rv_port 14):8877" -e TZ=UTC -v "$c:/data" "$img" > /dev/null || return 1
  rv_wait "$c" 'Application startup complete' 90 || return 1
  rv_wait "$mock" 'Application startup complete' 60 || return 1
  echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
  . "$here/form.sh" "$c" "$base" "$jar"
  modes=(sonarr_search_mode=season_context cutoff_sonarr_search_mode=season_context upgrade_sonarr_search_mode=season_context)
  rv_form_add Seasons sonarr "http://cd-$label-mock:9100/sonarr" search_order=chronological "${modes[@]}" \
    batch_size=1 cutoff_batch_size=1 upgrade_batch_size=3 upgrade_hourly_cap=0 sleep_interval_mins=60 || return 1
  id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Seasons'" | jq -r '.[0].id')"
  passes_done 1 || return 1

  episode="$(rv_mcall "$mock" GET '/sonarr/api/v3/wanted/missing?page=1&pageSize=1&sortKey=airDateUtc' | jq '.records[0].id')" || return 1
  rv_x "$c" "INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at) VALUES ($id, $episode, 'episode', 'upgrade', strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')" > /dev/null || return 1
  upgraded="$(seasons upgrade)"
  before="$(all_rows)"
  echo "on cooldown: missing $(seasons missing), cutoff $(seasons cutoff), upgrade $upgraded, planted episode $episode"
  judge "all passes searched" "$([ "$(printf '%s' "$before" | jq '[.[].search_kind] | unique | length')" = 3 ] && [ "$upgraded" != '[]' ] && echo OK || echo NO)" \
    "$(printf '%s' "$before" | jq -c 'group_by(.search_kind) | map({(.[0].search_kind): length}) | add')"

  echo "Reset settings $(rv_req POST "$base" "$jar" /settings/admin/reset-instances): $(rv_q "$c" "SELECT upgrade_enabled, sonarr_search_mode FROM instances WHERE id = $id" | jq -c '.[0]')"
  judge "right after the reset" "$([ "$(all_rows)" = "$before" ] && echo OK || echo NO)" "every cooldown is still there"
  since="$(rv_now)"
  echo "Disable and Enable, which runs the refresh: $(rv_form_toggle "$id") $(rv_form_toggle "$id")"
  rv_wait "$c" "reconciled cooldowns for instance $id: removed" 60 "$since"
  docker logs --since "$since" "$c" 2>&1 | grep -F "reconciled cooldowns for instance $id:" | sed 's/^/      /'
  left="$(rv_q "$c" "SELECT COUNT(*) n FROM cooldowns WHERE instance_id = $id AND item_id = $episode AND search_kind = 'upgrade'" | jq '.[0].n')"
  judge "planted cooldown of a wanted episode" "$([ "$left" = 0 ] && echo OK || echo NO)" "$left left"
  judge "season cooldowns of missing and cutoff" "$([ "$(seasons missing)$(seasons cutoff)" = '[][]' ] && echo OK || echo NO)" "left: $(seasons missing) $(seasons cutoff)"
  judge "upgrade cooldowns" "$([ "$(seasons upgrade)" = "$upgraded" ] && echo OK || echo NO)" "left: $(seasons upgrade)"

  n="$(rv_count "$c" '[Seasons] upgrade pass complete')"
  s0="$(rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq '.[0].n')"
  echo "upgrade search on again $(rv_form_upd "$id" "${modes[@]}" search_order=chronological missing_enabled=off cutoff_enabled=off upgrade_enabled=on upgrade_batch_size=5 upgrade_hourly_cap=0), Run now $(rv_form_run "$id")"
  passes_done $((n + 1)) || return 1
  again="$(rv_q "$c" "SELECT item_id FROM search_log WHERE instance_id = $id AND id > $s0 AND search_kind = 'upgrade' AND action = 'searched'" | jq -c 'map(.item_id)')"
  judge "no season searched twice" "$(jq -n --argjson a "$again" --argjson u "$upgraded" 'if ($a | length) > 0 and ($a - $u) == $a then "OK" else "NO" end' -r)" \
    "searched now $again, before the reset $upgraded"
  return 0
}

finish() {
  rv_end_children
  docker stop -t 30 "$c" "$mock" > /dev/null 2>&1
}
trap finish EXIT
out="$RV_ART/logs/reset-cooldowns-$label.txt"
{ main || { echo "a step could not run; see the lines above"; fails=99; }; } > "$out" 2>&1
if docker container inspect "$c" > /dev/null 2>&1; then rv_logs "$c" "reset-cooldowns-$label-app"; fi
echo "reset-cooldowns $label: $([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" >> "$out"
cat "$out"
[ "$fails" -eq 0 ]
