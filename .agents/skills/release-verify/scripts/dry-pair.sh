#!/usr/bin/env bash
# Full tier (upgrade, long-jump): migrate a copy of a stopped volume twice with the image under
# test, with no server, and compare the result with the volume and with a new database.
# Usage: RV_AGENT_ID=<caller's agent id> bash dry-pair.sh VOLUME LABEL
#   VOLUME  stays as it is; the copy is VOLUME-dry, which must not exist yet
#   LABEL   names the files: snap/LABEL-base.json, -dry-1, -dry-2, logs/LABEL-dry-1.log, -dry-2,
#           LABEL-compare.json (volume against run 1, with vs_fresh), LABEL-compare-again.json
#           (run 1 against run 2), LABEL-same.txt (db-same.sh, volume against copy) and
#           LABEL-dry-pair.txt (what this prints)
# The new database is migrated twice too, as a server's first boot does, once per agent
# (snap/<agent id>-fresh.json). About 15 seconds.
# PASS and FAIL lines hold for every release; a REVIEW line is judged against the predictions.
# Last line: dry-pair LABEL: PASS|FAIL. Exit: 0 PASS, 1 FAIL, 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-drypair}" || exit 1

[ "$#" -eq 2 ] || { echo "usage: bash dry-pair.sh VOLUME LABEL" >&2; exit 2; }
# Runs itself once more behind tee, so the printed lines are kept too.
if [ "${RV_DRY_PAIR:-}" != "$2" ]; then
  RV_DRY_PAIR="$2" bash "$here/dry-pair.sh" "$@" 2>&1 | tee "$RV_ART/logs/$2-dry-pair.txt"
  exit "${PIPESTATUS[0]}"
fi
vol="$1"
label="$2"
snap="$RV_ART/snap"
logs="$RV_ART/logs"
fails=0
judge() {  # judge NAME OK|NO|REVIEW OBSERVED
  case "$2" in
    OK) echo "PASS    $1: $3" ;;
    REVIEW) echo "REVIEW  $1: $3" ;;
    *) echo "FAIL    $1: $3"; fails=$((fails + 1)) ;;
  esac
}
stop() { echo "$1"; echo "dry-pair $label: FAIL (a setup step failed)"; exit 1; }
count() { grep -cE -- "$1" "$2"; }
db_lines='^(INFO|WARNING|ERROR|CRITICAL) houndarr\.database'
bad_lines='Traceback|^(ERROR|CRITICAL)'

rv_image
fresh="$snap/$RV_AGENT-fresh.json"
if [ ! -s "$fresh" ]; then
  fvol="$(rv_n "$RV_AGENT-fresh")"
  { rv_vol "$fvol" && rv_dry "$fvol" > "$logs/$RV_AGENT-fresh.log" 2>&1 \
    && rv_dry "$fvol" >> "$logs/$RV_AGENT-fresh.log" 2>&1 && rv_snap "$fvol" "$RV_AGENT-fresh"; } \
    || stop "no new database to compare with; see $logs/$RV_AGENT-fresh.log"
  grep -E "$db_lines" "$logs/$RV_AGENT-fresh.log" | sed 's/^/        new database: /'
fi

{ rv_snap "$vol" "$label-base" && rv_vcopy "$vol" "$vol-dry"; } || stop "could not copy $vol"
from="$(jq -r .settings.schema_version "$snap/$label-base.json")"
to="$(jq -r .settings.schema_version "$fresh")"
for n in 1 2; do
  log="$logs/$label-dry-$n.log"
  rv_dry "$vol-dry" > "$log" 2>&1
  rc=$?
  rv_snap "$vol-dry" "$label-dry-$n" || stop "no snapshot after run $n"
  judge "run $n" "$([ "$rc" = 0 ] && [ "$(count '^bootstrap finished' "$log")" = 1 ] && [ "$(count "$bad_lines" "$log")" = 0 ] && echo OK || echo NO)" \
    "exit $rc, $(count '^bootstrap finished' "$log") finished, $(count "$bad_lines" "$log") Traceback or ERROR lines"
done

want=$([ "$from" = "$to" ] && echo 0 || echo 1)
moved="$(count "Migrated database from schema version $from to $to\$" "$logs/$label-dry-1.log")"
judge migration "$([ "$moved" = "$want" ] && [ "$(count 'Migrated database' "$logs/$label-dry-1.log")" = "$want" ] && echo OK || echo NO)" \
  "schema $from to $to, $moved such line in run 1 (want $want)"
jq -n --slurpfile a "$snap/$label-base.json" --slurpfile b "$snap/$label-dry-1.json" \
  --slurpfile fresh "$fresh" -f "$RV_BIN/snap-compare.jq" > "$logs/$label-compare.json" || stop "no compare"
jq -n --slurpfile a "$snap/$label-dry-1.json" --slurpfile b "$snap/$label-dry-2.json" \
  -f "$RV_BIN/snap-compare.jq" > "$logs/$label-compare-again.json" || stop "no second compare"
judge integrity "$(jq -r 'if .integrity_after == ["ok"] and .foreign_key_check_after == [] and ([.orphans.after[]] | add) == 0 then "OK" else "NO" end' "$logs/$label-compare.json")" \
  "$(jq -c '{integrity_after, foreign_key_check_after, orphans}' "$logs/$label-compare.json")"
judge sequence "$(jq -r 'if [.seq_changed[] | select(.after < .before)] == [] then "OK" else "NO" end' "$logs/$label-compare.json")" \
  "highest ids given out so far: changed $(jq -c .seq_changed "$logs/$label-compare.json")"
judge "run 2 changes nothing" "$([ "$(count "$db_lines" "$logs/$label-dry-2.log")" = 0 ] && [ "$(jq -c '[.difference_count, .seq_changed]' "$logs/$label-compare-again.json")" = '[0,[]]' ] && echo OK || echo NO)" \
  "$(count "$db_lines" "$logs/$label-dry-2.log") database lines, $(jq .difference_count "$logs/$label-compare-again.json") differences"

RV_AGENT_ID="$RV_AGENT" bash "$here/db-same.sh" "$vol" "$vol-dry" "$label-same" | sed 's/^/        /'
case "${PIPESTATUS[0]}" in
  0) judge "rows and settings" OK "nothing lost or changed" ;;
  1) judge "rows and settings" REVIEW "each difference above is predicted" ;;
  *) judge "rows and settings" NO "db-same could not judge" ;;
esac
keys="$(sed -n 's/^api_keys //p' "$logs/$label-same.txt")"
judge keys "$(printf '%s' "$keys" | jq -r 'if .same > 0 and .differ == [] and .unreadable == [] then "OK" else "NO" end' 2> /dev/null)" \
  "every instance opens to its own key: $(printf '%s' "$keys" | jq -c '{same, differ, unreadable}')"
grep -E "$db_lines" "$logs/$label-dry-1.log" | sed 's/^/        /'
judge "database lines of run 1" REVIEW "each one above is predicted, with its count, id, name and old value"
judge structure REVIEW "$(jq -c '{difference_count, tables, changed_tables: [.changed_tables[] | {table, count, rows_same, columns_added, columns_removed, column_order_same}], indexes, triggers, views, settings}' "$logs/$label-compare.json")"
judge "instance values" REVIEW "column, value, ids: $(jq -c '
  def by_value(f): group_by(.k) | map({(.[0].k): (group_by(f) | map({(.[0] | f | tostring): map(.id)}) | add)}) | add // {};
  {changed: [.instance_diffs[] | select(.changed != []) | {id, name, changed}],
   gone: ([.instance_diffs[] | .id as $id | .removed[] | . + {id: $id}] | by_value(.before)),
   new: ([.instance_diffs[] | .id as $id | .added[] | . + {id: $id}] | by_value(.after))}' "$logs/$label-compare.json")"
judge "against a new database" REVIEW "$(jq -c '.vs_fresh | .column_lists_differ |= map(del(.fresh, .this))' "$logs/$label-compare.json")"
if [ "$fails" -eq 0 ]; then
  echo "dry-pair $label: PASS, with the REVIEW lines to judge"
else
  echo "dry-pair $label: FAIL ($fails)"
  exit 1
fi
