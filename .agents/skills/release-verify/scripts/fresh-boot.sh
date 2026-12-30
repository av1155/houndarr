#!/usr/bin/env bash
# Quick tier: boot the image on a new volume and check what a new install gets.
# Usage: bash fresh-boot.sh   (port offset 0; under 1 minute)
# Checks: key lines in order, schema = SCHEMA_VERSION, one-time markers, file modes and owner,
# uid 1000, healthy, setup 303, a stop inside Docker's own 10 s with every shutdown line in order,
# and no Traceback/ERROR/CRITICAL in the whole log beside a positive control. Prints PASS/FAIL per
# check (REVIEW when the stored markers differ from the code's) and a last line
# fresh-boot: PASS|FAIL[, N REVIEW item(s)]. Exit: 0 PASS, 1 FAIL.
# Every wait is capped and ends early when the container stops.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-fresh}" || exit 1

sfx="$(date -u +%H%M%S)"
vol="$(rv_n "fresh-$sfx")"
ctr="$vol"
base="$(rv_url 0)"
fails=0
review=0
judge() {  # judge NAME OK|NO|REVIEW OBSERVED
  case "$2" in
    OK) echo "PASS  $1: $3" ;;
    REVIEW) echo "REVIEW  $1: $3"; review=$((review + 1)) ;;
    *) echo "FAIL  $1: $3"; fails=$((fails + 1)) ;;
  esac
}

want_schema="$(awk -F' = ' '/^SCHEMA_VERSION = / {print $2}' "$RV_WT/src/houndarr/database.py")"
verdict_printed=0
finish() {
  rv_end_children
  docker stop -t 30 "$ctr" > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "fresh-boot: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT
rv_image
rv_vol "$vol" || exit 1
t0="$(date -u +%s)"
rv_run "$ctr" -p "$(rv_port 0):8877" -e TZ=UTC -v "$vol:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$ctr" 'Application startup complete' 120 || { rv_logs "$ctr" fresh-boot; tail -20 "$RV_ART/logs/fresh-boot.log"; verdict_printed=1; echo "fresh-boot: FAIL (no startup)"; exit 1; }
echo "startup complete $(($(date -u +%s) - t0))s after docker run"

health=""
for _ in $(seq 1 45); do
  health="$(docker inspect -f '{{.State.Health.Status}}' "$ctr")"
  [ "$health" = healthy ] && break
  rv_alive "$ctr" || { health="stopped"; break; }
  sleep 2
done
judge healthy "$([ "$health" = healthy ] && echo OK || echo NO)" "$health after $(($(date -u +%s) - t0))s"

rv_logs "$ctr" fresh-boot
log="$RV_ART/logs/fresh-boot.log"
gen="$(grep -n -F 'No master key file at' "$log" | cut -d: -f1 | head -1)"
loaded="$(grep -n -F 'Master key loaded from' "$log" | cut -d: -f1 | head -1)"
ngen="$(grep -c -F 'No master key file at' "$log")"
judge key-lines "$([ "$ngen" = 1 ] && [ -n "$loaded" ] && [ "$gen" -lt "$loaded" ] && echo OK || echo NO)" \
  "generated x$ngen at line ${gen:-none}, loaded at line ${loaded:-none}"
dbline="$(grep -F 'Database initialized at schema version' "$log" | head -1)"
judge schema-line "$(case "$dbline" in *"version $want_schema") echo OK ;; *) echo NO ;; esac)" "${dbline:-none} (code: $want_schema)"
grep -n -F -e 'No instances configured' -e 'no enabled instances configured' "$log" | sed 's/^/      /'

stored="$(rv_q "$ctr" "SELECT value FROM settings WHERE key = 'schema_version'" | jq -r '.[0].value')"
judge schema-stored "$([ "$stored" = "$want_schema" ] && echo OK || echo NO)" "$stored"
markers_set="$(rv_q "$ctr" "SELECT key, value FROM settings WHERE key LIKE 'v%\_complete' ESCAPE '\\'" \
  | jq -r '.[] | select((.value | tostring) == "1") | .key' | sort -u | tr '\n' ' ')"
markers_code="$(grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | tr -d "'" | sort -u | tr '\n' ' ')"
judge markers "$([ -n "$markers_code" ] && [ "$markers_set" = "$markers_code" ] && echo OK || echo REVIEW)" \
  "stored as 1: ${markers_set:-none}; written by the code: ${markers_code:-none} (on REVIEW, read the fresh-install path to tell which apply)"

modes="$(docker exec "$ctr" stat -c '%a %u:%g %n' /data/houndarr.db /data/houndarr.masterkey)"
keymode="$(printf '%s\n' "$modes" | awk '/masterkey/ {print $1, $2}')"
dbowner="$(printf '%s\n' "$modes" | awk '/houndarr.db$/ {print $2}')"
judge files "$([ "$keymode" = '600 1000:1000' ] && [ "$dbowner" = 1000:1000 ] && echo OK || echo NO)" "$(printf '%s' "$modes" | tr '\n' ';')"
uid="$(docker exec "$ctr" awk '/^Uid:/ {print $2}' /proc/1/status)"
judge uid "$([ "$uid" = 1000 ] && echo OK || echo NO)" "pid 1 uid $uid"

code="$(rv_setup "$base")"
judge setup "$([ "$code" = 303 ] && echo OK || echo NO)" "POST /setup $code"

# Process 1 exits 0 whatever its shutdown did, so the lines it writes on the way are the check.
t1="$(date -u +%s)"
docker stop -t 30 "$ctr" > /dev/null
took=$(($(date -u +%s) - t1))
ex="$(rv_exit "$ctr")"
steps='Shutting down|Waiting for application shutdown|Houndarr shutting down|Application shutdown complete|Finished server process'
seen="$(docker logs "$ctr" 2>&1 | grep -oE "$steps" | tr '\n' '|')"
judge stop "$(case "$ex" in "exited 0 "*) [ "$seen" = "$steps|" ] && [ "$took" -lt 10 ] && echo OK || echo NO ;; *) echo NO ;; esac)" \
  "$ex after $took s, lines: $seen"

tb="$(rv_count "$ctr" Traceback)"
errs="$(docker logs "$ctr" 2>&1 | grep -c -E '^(ERROR|CRITICAL):')"
ctl="$(rv_count "$ctr" 'Application startup complete')"
judge no-errors "$([ "$tb" = 0 ] && [ "$errs" = 0 ] && [ "$ctl" -ge 1 ] && echo OK || echo NO)" \
  "Traceback $tb, ERROR/CRITICAL $errs up to the end, control 'Application startup complete' $ctl"
rv_logs "$ctr" fresh-boot

echo "evidence: $log; container $ctr and volume $vol stay until cleanup"
verdict_printed=1
echo "fresh-boot: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")$([ "$review" -gt 0 ] && echo ", $review REVIEW item(s) to judge")"
[ "$fails" -eq 0 ] || exit 1
