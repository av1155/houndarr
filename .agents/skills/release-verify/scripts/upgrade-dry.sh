#!/usr/bin/env bash
# Quick tier: migrate a copy of the previous tag's lived-in fixture with the image under test,
# with no server and no cycles. Two phases, in order:
#   bash upgrade-dry.sh predict   prints the schema step and the database.py diff; write the
#                                 predicted changes into the evidence log before running
#   bash upgrade-dry.sh run       restore, snapshot, dry run twice, compare, decrypt every key
# Needs the fixture (fixture-build.sh); exit 3 without it. About 2 minutes. Last line:
# upgrade-dry: PASS|FAIL, where differences the rule leaves to judgement print as REVIEW.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-upgrade}" || exit 1

manifest="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
[ -f "$manifest" ] || { echo "NEEDS_FIXTURE: no $RV_PREV_TAG fixture in $RV_FIXTURES (fixture-build.sh)"; exit 3; }
from="$(jq -r .schema "$manifest")"
to="$(awk -F' = ' '/^SCHEMA_VERSION = / {print $2}' "$RV_WT/src/houndarr/database.py")"

if [ "${1:-}" = predict ]; then
  echo "fixture $RV_PREV_TAG schema $from; code schema $to"
  if [ "$from" = "$to" ]; then
    echo "same schema: expect no migration line, one 'bootstrap finished', identical snapshots"
  else
    diff="$RV_ART/logs/upgrade-predict-database.diff"
    git -C "$RV_WT" diff "$RV_PREV_TAG" "$RV_SHA" -- src/houndarr/database.py > "$diff" || exit 1
    echo "schema $from -> $to: predict from this diff which tables, columns, indexes, settings and values change:"
    git -C "$RV_WT" diff --stat "$RV_PREV_TAG" "$RV_SHA" -- src/houndarr/database.py
    echo "the whole diff ($(grep -c . "$diff") lines) is in $diff; read it with the Read tool"
  fi
  exit 0
fi
[ "${1:-}" = run ] || { echo "usage: bash upgrade-dry.sh predict|run" >&2; exit 2; }

sfx="$(date -u +%H%M%S)"
vol="$(rv_n "up-dry-$sfx")"
fails=0
review=0
judge() {  # judge NAME OK|NO|REVIEW OBSERVED
  case "$2" in
    OK) echo "PASS    $1: $3" ;;
    REVIEW) echo "REVIEW  $1: $3"; review=$((review + 1)) ;;
    *) echo "FAIL    $1: $3"; fails=$((fails + 1)) ;;
  esac
}

bash "$here/fixture-restore.sh" "$vol" || exit 1
rv_snap "$vol" "up-before-$sfx" || exit 1
log1="$RV_ART/logs/upgrade-dry-1-$sfx.log"
rv_dry "$vol" > "$log1" 2>&1
rv_snap "$vol" "up-after-$sfx" || exit 1
log2="$RV_ART/logs/upgrade-dry-2-$sfx.log"
rv_dry "$vol" > "$log2" 2>&1
rv_snap "$vol" "up-again-$sfx" || exit 1

echo "dry run 1 ($log1), houndarr.database lines:"
grep -E '^(INFO|WARNING|ERROR|CRITICAL) houndarr\.database' "$log1" | sed 's/^/      /'
mig1="$(grep -c -F 'Migrated database from schema version' "$log1")"
fin1="$(grep -c -F 'bootstrap finished' "$log1")"
tb1="$(grep -c -E 'Traceback|^(ERROR|CRITICAL)' "$log1")"
want_mig=$([ "$from" = "$to" ] && echo 0 || echo 1)
judge migration-lines "$([ "$mig1" = "$want_mig" ] && [ "$fin1" = 1 ] && [ "$tb1" = 0 ] && echo OK || echo NO)" \
  "migrated x$mig1 (want $want_mig for $from -> $to), bootstrap finished x$fin1, Traceback/ERROR x$tb1"

snap="$RV_ART/snap"
cmp1="$RV_ART/logs/upgrade-dry-compare-$sfx.json"
if [ "$from" = "$to" ]; then
  jq -n --slurpfile a "$snap/up-before-$sfx.json" --slurpfile b "$snap/up-after-$sfx.json" \
    -f "$RV_BIN/snap-compare.jq" > "$cmp1"
else
  fresh="$(rv_n "up-fresh-$sfx")"
  # A server's first boot migrates twice (bootstrap, then the app's lifespan); the second pass
  # writes the markers a fresh init skips, such as v14_backfill_complete.
  freshlog="$RV_ART/logs/upgrade-dry-fresh-$sfx.log"
  rv_vol "$fresh" && rv_dry "$fresh" > "$freshlog" 2>&1 && rv_dry "$fresh" >> "$freshlog" 2>&1
  rv_snap "$fresh" "up-fresh-$sfx"
  jq -n --slurpfile a "$snap/up-before-$sfx.json" --slurpfile b "$snap/up-after-$sfx.json" \
    --slurpfile fresh "$snap/up-fresh-$sfx.json" -f "$RV_BIN/snap-compare.jq" > "$cmp1"
fi
jq -c '{integrity_after, foreign_key_check_after, orphans}' "$cmp1"
integ="$(jq -c '.integrity_after' "$cmp1")"
fkc="$(jq -c '.foreign_key_check_after' "$cmp1")"
judge integrity "$([ "$integ" = '["ok"]' ] && [ "$fkc" = '[]' ] && echo OK || echo NO)" "integrity $integ, foreign_key_check $fkc"
changes="$(jq -c '{tables, changed_tables: [.changed_tables[] | {table, count, rows_same, columns_added, columns_removed, column_order_same, sql_same}], indexes, triggers, settings, instance_diffs: (.instance_diffs | length)}' "$cmp1")"
same="$(jq '(.tables.added + .tables.removed + .changed_tables + .indexes.added + .indexes.removed + .indexes.changed + .settings.added + .settings.removed + .settings.changed + .instance_diffs) | length' "$cmp1")"
if [ "$from" = "$to" ]; then
  judge unchanged "$([ "$same" = 0 ] && echo OK || echo NO)" "$same difference(s): $changes"
else
  echo "      changes ($cmp1): $changes"
  judge vs-predictions REVIEW "compare every change above and in .instance_diffs with the predictions you wrote"
  judge vs-fresh REVIEW "$(jq -c '.vs_fresh | .column_lists_differ |= map({table, same_names: ((.fresh | sort) == (.this | sort)), only_fresh: (.fresh - .this), only_this: (.this - .fresh)})' "$cmp1"); explain every difference (full lists in $cmp1)"
fi

mig2="$(grep -c -F 'Migrated database from schema version' "$log2")"
fin2="$(grep -c -F 'bootstrap finished' "$log2")"
again="$(jq -n --slurpfile a "$snap/up-after-$sfx.json" --slurpfile b "$snap/up-again-$sfx.json" -f "$RV_BIN/snap-compare.jq" \
  | jq '(.tables.added + .tables.removed + .changed_tables + .settings.added + .settings.removed + .settings.changed + .instance_diffs) | length')"
judge second-run "$([ "$mig2" = 0 ] && [ "$fin2" = 1 ] && [ "$again" = 0 ] && echo OK || echo NO)" \
  "migrated x$mig2, bootstrap finished x$fin2, $again difference(s) from the first run's result"

keys="$(rv_keys "$vol")"
printf '%s\n' "$keys" | sed 's/^/      /'
judge keys "$(printf '%s\n' "$keys" | grep -q '^instance .*FAIL' && echo NO || echo OK)" "$(printf '%s\n' "$keys" | tail -1)"

echo "evidence: $log1, $log2, $cmp1, $snap/up-*-$sfx.json"
echo "upgrade-dry: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")$([ "$review" -gt 0 ] && echo ", $review REVIEW item(s) to judge")"
