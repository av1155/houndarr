#!/usr/bin/env bash
# Full tier: starts that fail for good, under the restart policy the project's compose file uses.
# Usage: bash restart-loops.sh   (no ports; about a minute, the four loops side by side)
#   notdb    houndarr.db is not a database             exit 1
#   refuse   the database refuses a startup write      exit 3
#   setting  a proxy header that can't be a name       exit 1
#   key      an empty houndarr.masterkey               exit 1
# notdb has a new volume, the others a copy of the previous tag's fixture. Each container runs
# with --restart unless-stopped and is sampled every 5 s for 35 s.
# Pass rule: Docker starts it again at least twice, every sample that is not running shows the
# exit code, every failed attempt logs the message, and the stop leaves that code (a stop that
# lands on a running attempt may leave 0). The data stays: the same database bytes in notdb and
# key, at most one upgrade and the same rows in the others, and no key made or changed beyond
# notdb's first. A copy with one changed row must hash differently, or the byte check proves nothing.
# Exit: 0 PASS, 1 FAIL. Last line: restart-loops: PASS|FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-loops}" || exit 1

sfx="$(date -u +%H%M%S)"
fails=0
verdict_printed=0

name() { rv_n "loop-$1-$sfx"; }
finish() {
  rv_end_children
  docker stop -t 30 "$(name notdb)" "$(name refuse)" "$(name setting)" "$(name key)" > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "restart-loops: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT

db_sum() { rv_vsh "$1" 'cat /data/houndarr.db /data/houndarr.db-wal 2> /dev/null | sha256sum'; }
key_sum() { rv_vsh "$1" 'sha256sum < /data/houndarr.masterkey'; }
rows() {
  rv_vq "$1" "SELECT (SELECT COUNT(*) FROM instances) || ' ' || (SELECT COUNT(*) FROM cooldowns) || ' ' || (SELECT COUNT(*) FROM search_log) || ' ' || (SELECT group_concat(integrity_check) FROM pragma_integrity_check) AS r" | jq -r '.[0].r'
}
judge() {  # judge NAME OBSERVED WANT
  if [ "$2" = "$3" ]; then echo "PASS  $1: $2"; else echo "FAIL  $1: $2 (want $3)"; fails=$((fails + 1)); fi
}
code_of() { case "$1" in refuse) echo 3 ;; *) echo 1 ;; esac; }
text_of() {
  case "$1" in
    notdb) echo 'file is not a database' ;;
    refuse) echo 'Application startup failed. Exiting.' ;;
    setting) echo 'is not a valid header name' ;;
    key) echo 'is damaged: it does not hold a' ;;
  esac
}

bash "$here/fixture-restore.sh" "$(name refuse)" || exit 1
for x in setting key changed; do rv_vcopy "$(name refuse)" "$(name "$x")" || exit 1; done
rv_vol "$(name notdb)" || exit 1
rv_vsh "$(name notdb)" "yes 'this is not a database' | head -64 > /data/houndarr.db && chown 1000:1000 /data/houndarr.db" || exit 1
rv_vx "$(name refuse)" "CREATE TRIGGER rv_refuse_start BEFORE INSERT ON search_log WHEN NEW.message LIKE 'Supervisor started%' BEGIN SELECT RAISE(ABORT, 'search_log write refused'); END;" > /dev/null || exit 1
rv_vx "$(name changed)" "UPDATE instances SET batch_size = batch_size + 1 WHERE id = 1" > /dev/null || exit 1
rv_vsh "$(name key)" ': > /data/houndarr.masterkey' || exit 1

notdb_before="$(db_sum "$(name notdb)")"
key_before="$(db_sum "$(name key)")"
judge "the byte check sees one changed row" "$([ "$(db_sum "$(name changed)")" = "$key_before" ] && echo no || echo yes)" yes
master_before="$(key_sum "$(name refuse)")"
rows_before="$(rows "$(name setting)")"

for x in notdb refuse setting key; do
  extra=()
  [ "$x" != setting ] || extra=(-e HOUNDARR_AUTH_MODE=proxy -e 'HOUNDARR_AUTH_PROXY_HEADER=Remote User' -e HOUNDARR_TRUSTED_PROXIES=127.0.0.1)
  rv_run "$(name "$x")" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 "${extra[@]}" --restart unless-stopped \
    -v "$(name "$x"):/data" "$RV_IMAGE" > /dev/null || exit 1
done
for _ in 1 2 3 4 5 6 7; do
  sleep 5
  for x in notdb refuse setting key; do
    s="$(rv_exit "$(name "$x")")"
    echo "$x $s lines=$(rv_count "$(name "$x")" "$(text_of "$x")")"
  done
done | tee "$RV_ART/logs/restart-loops-samples.txt"

for x in notdb refuse setting key; do
  c="$(name "$x")"
  want="$(code_of "$x")"
  mine="$(grep "^$x " "$RV_ART/logs/restart-loops-samples.txt")"
  judge "$x: exit code of every ended attempt" \
    "$(printf '%s\n' "$mine" | awk '$2 != "running" {print $3}' | sort -u | tr '\n' ' ' | sed 's/ $//')" "$want"
  judge "$x: it starts again, and every failure is logged" \
    "$(printf '%s\n' "$mine" | awk '{split($4, r, "="); split($5, l, "="); if (l[2] < r[2]) bad = 1} END {print (r[2] >= 2 && !bad) ? "yes" : "no: " $0}')" yes
  was="$(docker inspect -f '{{.State.Status}}' "$c")"
  docker stop -t 30 "$c" > /dev/null
  now="$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$c")"
  want_now="exited $want"
  [ "$was $now" != "running exited 0" ] || want_now="exited 0"
  judge "$x: the stop (it was $was)" "$now" "$want_now"
  made="$(rv_count "$c" 'generated a new one')"
  judge "$x: keys made" "$made" "$([ "$x" = notdb ] && echo 1 || echo 0)"
  rv_logs "$c" "restart-loop-$x"
done
judge "notdb: the file" "$([ "$(db_sum "$(name notdb)")" = "$notdb_before" ] && echo same || echo changed)" same
judge "key: the database" "$([ "$(db_sum "$(name key)")" = "$key_before" ] && echo same || echo changed)" same
judge "key: the key file" "$(rv_vsh "$(name key)" 'wc -c < /data/houndarr.masterkey' | tr -d ' ') bytes" "0 bytes"
for x in refuse setting; do
  judge "$x: instances, cooldowns, log rows, integrity" "$(rows "$(name "$x")")" "$rows_before"
  judge "$x: the key file" "$([ "$(key_sum "$(name "$x")")" = "$master_before" ] && echo same || echo changed)" same
  n="$(rv_count "$(name "$x")" 'Migrated database from schema version')"
  judge "$x: upgraded at most once ($n)" "$([ "$n" -le 1 ] && echo yes || echo no)" yes
done

verdict_printed=1
if [ "$fails" -gt 0 ]; then
  echo "restart-loops: FAIL ($fails)"
  exit 1
fi
echo "restart-loops: PASS"
