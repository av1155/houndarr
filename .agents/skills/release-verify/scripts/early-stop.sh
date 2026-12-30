#!/usr/bin/env bash
# Full tier: stop the first start on the new version at several moments, then start it for real.
# Usage: bash early-stop.sh ['SQL']   (no ports; about 90 s)
# Every copy of the previous tag's fixture gets one early stop, 0.2 to 1.4 s after docker run,
# with Docker's default 10 s, and then a complete start with the web server and the search loops.
# SQL plants the state a kill inside the upgrade can leave, on one more copy: read
# _init_db_migrations for steps that commit before the last one, such as the version written
# before its columns: "UPDATE settings SET value = '<SCHEMA_VERSION>' WHERE key = 'schema_version'".
# Pass rule: each early stop ends in "exited 0"; each second start serves the page, starts a loop
# per enabled instance and stops with 0; and each database then equals the one of a copy that
# was upgraded in one go: version, tables, columns with type and default, indexes, integrity, and
# what db-same.sh says about the fixture's rows, settings and API keys. At least one stop must
# land before the start was complete, or nothing was tested: set shorter ones in RV_DELAYS.
# Exit: 0 PASS, 1 FAIL, 4 INCONCLUSIVE. Last line: early-stop: PASS|FAIL|INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-early-stop}" || exit 1

sfx="$(date -u +%H%M%S)"
base="$(rv_n "early-$sfx")"
fails=0
early=0
verdict_printed=0
copies=""
finish() {
  rv_end_children
  # shellcheck disable=SC2086  # a list of names
  docker stop -t 10 "$base-once" $copies > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "early-stop: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT

judge() {  # judge NAME OBSERVED WANT
  if [ "$2" = "$3" ]; then echo "PASS  $1: $2"; else echo "FAIL  $1: $2 (want $3)"; fails=$((fails + 1)); fi
}
boot() { rv_run "$1" --network none -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$1:/data" "$RV_IMAGE" > /dev/null; }
shape() {  # shape VOLUME: every table's columns and every index, as one hash
  rv_vq "$1" "SELECT m.name AS t, p.name AS c, p.type AS y, p.\"notnull\" AS n, p.dflt_value AS d, p.pk AS k FROM sqlite_master m JOIN pragma_table_info(m.name) p WHERE m.type = 'table' UNION ALL SELECT tbl_name, name, 'index', 0, sql, 0 FROM sqlite_master WHERE type = 'index' ORDER BY 1, 2" \
    | shasum -a 256 | cut -c1-12
}
facts() {
  local version
  version="$(rv_vq "$1" "SELECT value FROM settings WHERE key = 'schema_version'" | jq -r '.[0].value')"
  echo "schema $version $(shape "$1"), integrity $(rv_vq "$1" 'PRAGMA integrity_check' | jq -r '.[0].integrity_check')"
}
kept() {  # kept VOLUME: db-same.sh's lines about the fixture's rows, in one hash
  local label="early-stop-${1##*-}"
  RV_AGENT_ID="$RV_AGENT" bash "$here/db-same.sh" "$base" "$1" "$label" > /dev/null
  grep -q '^api_keys ' "$RV_ART/logs/$label.txt" || { echo "db-same.sh did not run"; return; }
  grep -v '^#' "$RV_ART/logs/$label.txt" | shasum -a 256 | cut -c1-12
}
served() {  # served CONTAINER SINCE: page status, loops started and exit code of one complete start
  local c="$1" since="$2" code
  rv_wait "$c" 'Uvicorn running on' 60 "$since" > /dev/null
  code="$(docker exec "$c" curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8877/api/health)"
  docker stop -t 10 "$c" > /dev/null
  echo "page $code, loops $(docker logs --since "$since" "$c" 2>&1 | grep -cF 'Supervisor: started task for instance'), $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$c")"
}

bash "$here/fixture-restore.sh" "$base" || exit 1
enabled="$(rv_vq "$base" 'SELECT COUNT(*) n FROM instances WHERE enabled = 1' | jq -r '.[0].n')"
rv_vcopy "$base" "$base-once" || exit 1
since="$(rv_now)"
boot "$base-once" || exit 1
judge "upgraded in one go" "$(served "$base-once" "$since")" "page 200, loops $enabled, exited 0"
want="$(facts "$base-once")"
want_kept="$(kept "$base-once")"
echo "note  before the upgrade: $(facts "$base")"
echo "note  after it:           $want; $(tail -1 "$RV_ART/logs/early-stop-once.txt")"
judge "the fixture's rows were compared" "$([ "${want_kept#db-same}" = "$want_kept" ] && echo yes || echo no)" yes

n=0
for d in ${RV_DELAYS:-0.2 0.3 0.4 0.6 0.9 1.4}; do
  n=$((n + 1))
  c="$base-$n"
  copies="$copies $c"
  rv_vcopy "$base" "$c" || exit 1
  boot "$c" || exit 1
  sleep "$d"
  docker stop -t 10 "$c" > /dev/null
  done_before="$(rv_count "$c" 'Application startup complete')"
  [ "$done_before" = 0 ] && early=$((early + 1))
  judge "stop after $d s (startup complete: $done_before)" "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$c")" "exited 0"
done
if [ -n "${1:-}" ]; then
  c="$base-planted"
  copies="$copies $c"
  rv_vcopy "$base" "$c" || exit 1
  rv_vx "$c" "$1" || exit 1
fi
for c in $copies; do
  since="$(rv_now)"
  if [ "$c" = "$base-planted" ]; then boot "$c" || exit 1; else docker start "$c" > /dev/null || exit 1; fi
  judge "${c##*-}: the next start" "$(served "$c" "$since")" "page 200, loops $enabled, exited 0"
  judge "${c##*-}: its database" "$(facts "$c")" "$want"
  judge "${c##*-}: the fixture's rows" "$(kept "$c")" "$want_kept"
done

verdict_printed=1
if [ "$fails" -gt 0 ]; then
  echo "early-stop: FAIL ($fails)"
  exit 1
elif [ "$early" = 0 ]; then
  echo "early-stop: INCONCLUSIVE (every stop came after the start was complete; set RV_DELAYS lower)"
  exit 4
fi
echo "early-stop: PASS ($early of $n stops landed inside the start)"
