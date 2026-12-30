#!/usr/bin/env bash
# Full tier (debug-level): with cycles running, refused requests and every form used once, no
# password, key or cookie may reach a debug-level log.
# Usage: bash debug-cred.sh OFFSET [IMAGE]     about 2 minutes
# IMAGE defaults to RV_IMAGE. As a control run it on v1.13.4, which logs URL passwords: FAIL.
# Three instances whose URLs carry a random password meet a refused upgrade list, refused searches
# and a refused missing list, so the DEBUG lines with whole tracebacks are written. Then a wrong
# sign-in, a connection test, a widget key and an outage. Counts only: no line of the log is
# printed or saved, and every value is counted a second time with one planted line beside the log.
# Pass: every value 0, and 1 with the planted line; every line that names the mock with a login is
# masked; at least 3 tracebacks with an address; debug-values-count.sh passes.
# Last line: debug-cred: PASS|FAIL|INCONCLUSIVE. Exit: 0, 1, 4; 2 for bad usage or a failed step.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-debug}" || exit 1

off="${1:-}"
img="${2:-$RV_IMAGE}"
case "$off" in '' | *[!0-9]*) echo "usage: bash debug-cred.sh OFFSET [IMAGE]" >&2; exit 2 ;; esac
sfx="$(date -u +%H%M%S)"
net="$(rv_n "dbgcred-net-$sfx")"
faults="$(rv_n "dbgcred-mock-$sfx")"
c="$(rv_n "dbgcred-$sfx")"
base="$(rv_url "$off")"
jar="$(rv_jar dbgcred)"
rand() { od -An -N9 -tx1 /dev/urandom | tr -d ' \n'; }
urlpass="rvu$(rand)"
wrongpass="rvw$(rand)"
testkey="rvk$(rand)"
bad=0
finish() {
  rv_end_children
  docker stop -t 30 "$c" "$faults" > /dev/null 2>&1
}
trap finish EXIT

rv_net "$net" || exit 2
rv_faults "$faults" "$net" dbgcred --items 200 --seed 42 > /dev/null || exit 2
rv_vol "$c" || exit 2
rv_run "$c" --network "$net" -p "$(rv_port "$off"):8877" -e TZ=UTC -e HOUNDARR_LOG_LEVEL=debug -v "$c:/data" "$img" > /dev/null || exit 2
rv_wait "$c" 'Application startup complete' 120 || exit 2
rv_mcall "$faults" PUT /__rules__ '[{"match": "/radarr/api/v3/movie", "status": 401}, {"match": "/radarr/api/v3/command", "status": 500}, {"match": "/sonarr/api/v3/wanted/missing", "status": 500}]' > /dev/null
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
echo "add $(rv_add "$base" "$jar" 'Dbg Radarr' radarr "http://:$urlpass@dbgcred:9100/radarr" random)" \
  "$(rv_add "$base" "$jar" 'Dbg Sonarr' sonarr "http://rvuser:rv@$urlpass@dbgcred:9100/sonarr" random)" \
  "$(rv_add "$base" "$jar" 'Dbg Lidarr' lidarr "http://rvuser:$urlpass@dbgcred:9100/lidarr" random)"
stored="$(rv_q "$c" "SELECT COUNT(*) n FROM instances WHERE instr(url, '$urlpass') > 0" | jq -r '.[0].n')"

echo "wrong sign-in $(curl -s -o /dev/null -w '%{http_code}' -X POST "$base/login" --data-urlencode username=admin --data-urlencode "password=$wrongpass")"
echo "connection test $(rv_req POST "$base" "$jar" /settings/instances/test-connection --data-urlencode type=radarr --data-urlencode "url=http://u:$urlpass@dbgcred:9100/radarr" --data-urlencode "api_key=$testkey")"
echo "widget key $(rv_req POST "$base" "$jar" /settings/api-key/generate)"
widget="$(sed -n 's/.*id="houndarr-api-key-token"[^>]*>\([^<]*\)<.*/\1/p' "$RV_BODY" | head -1)"
: > "$RV_BODY"
hdr="$RV_TMP/widget-hdr-$RV_AGENT"
(umask 077 && printf 'X-Api-Key: %s\n' "$widget" > "$hdr")
echo "widget read $(curl -s -o /dev/null -w '%{http_code}' -H "@$hdr" "$base/api/v1/widget")"
rm -f "$hdr"

# Both failing cycles and Lidarr's full one start within 40 s of the adds.
rv_wait "$c" "ERROR:     Supervisor: search cycle for 'Dbg Sonarr'" 60
rv_wait "$c" '[Dbg Lidarr] cycle complete' 90
docker stop -t 10 "$faults" > /dev/null
echo "mock stopped"
rv_wait "$c" 'Supervisor: could not reach' 100 || bad=2

log() { docker logs "$c" 2>&1; }
value() {  # value LABEL WORD: lines holding WORD, then the same with one planted line
  local n p
  [ -n "$2" ] || { echo "$1: no value to count"; bad=2; return; }
  n="$(log | grep -cF -- "$2")"
  p="$({ log; echo "planted $2"; } | grep -cF -- "$2")"
  echo "$1: $n, with a planted line $p"
  [ "$p" = $((n + 1)) ] || bad=2
  [ "$n" = 0 ] || leaks=1
}
encoded() { printf '%s' "$1" | jq -Rrs @uri; }
leaks=0
value 'URL password' "$urlpass"
value 'the same, as a Basic sign-in' "$(printf 'rvuser:%s' "$urlpass" | base64 | tr -d '\n=')"
value 'admin password' "$RV_PASS"
[ "$(encoded "$RV_PASS")" = "$RV_PASS" ] || value 'the same, as a form sends it' "$(encoded "$RV_PASS")"
value 'wrong password' "$wrongpass"
for app in radarr sonarr lidarr; do value "$app API key" "rv-$app-key"; done
value 'tested API key' "$testkey"
value 'widget key' "$widget"
value 'session cookie' "$(awk '$6 == "houndarr_session" {print $7}' "$jar")"
value 'CSRF token' "$(rv_csrf "$jar")"
master() { docker exec "$c" cat /data/houndarr.masterkey; echo; }
m="$(log | grep -cFf <(master | sed '/^$/d'))"
mp="$({ log; master; } | grep -cFf <(master | sed '/^$/d'))"
echo "master key: $m, with a planted line $mp"
[ "$mp" = $((m + 1)) ] || bad=2
[ "$m" = 0 ] || leaks=1

named="$(log | grep -cF '@dbgcred:')"
open="$(log | grep -F '@dbgcred:' | grep -vcF '[secure]')"
traces="$(log | grep -cF "for url '")"
echo "lines naming the mock with a login: $named, not masked: $open; tracebacks with an address: $traces; stored addresses with the password: $stored"
[ "$open" = 0 ] || leaks=1
{ [ "$named" -gt 0 ] && [ "$traces" -ge 3 ] && [ "$stored" = 3 ]; } || bad=2
bash "$here/debug-values-count.sh" "$c"
case "$?" in 0) ;; 1) leaks=1 ;; *) bad=2 ;; esac
docker stop -t 30 "$c" > /dev/null
echo "container $c: $(rv_exit "$c"); never save its log"
if [ "$leaks" = 1 ]; then echo "debug-cred: FAIL"; exit 1; fi
if [ "$bad" != 0 ]; then echo "debug-cred: INCONCLUSIVE (a control did not hold)"; exit 4; fi
echo "debug-cred: PASS"
