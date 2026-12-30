#!/usr/bin/env bash
# Full tier, proxy-helm: with proxy sign-in, whom does Houndarr believe when a request claims an
# address in X-Forwarded-For? The header may name the visitor, never the proxy that connects.
# Usage: RV_AGENT_ID=<caller's agent id> bash proxy-claims.sh   (about 20 seconds, no ports)
# Needs the scenario's env file (set -a before running it) and its mock, the visitor on the network.
#   near: 127.0.0.1 is trusted, as for a proxy on the same machine or in the same network namespace
#   away: only 198.51.100.9 is trusted, which nothing here has, and FORWARDED_ALLOW_IPS=* is set
# Each runs on RV_IMAGE and on RP_OPEN_IMAGE (v1.14.0 by default), the last release that took the
# header's address for the proxy's. That side is the control: it has to answer the other way round.
# Pass: near signs the named visitor in, with one proxy on the way and with two, and answers 401
# without a name; away answers 403 to a program that claims 198.51.100.9, from inside the container and
# from the network, and logs both by the address they really came from.
# Last line: proxy-claims: PASS|FAIL|INCONCLUSIVE. Exit: 0 PASS, 1 FAIL, 3 INCONCLUSIVE (a container
# did not start, or a control answered as the release did and so proves nothing).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxy}" || exit 1
: "${RV_PX_NET:?load the proxy-helm env file first}"
open="${RP_OPEN_IMAGE:-ghcr.io/av1155/houndarr:v1.14.0}"

unproven() {
  echo "proxy-claims: INCONCLUSIVE ($1)"
  exit 3
}
finish() {
  local c
  for c in near-new near-old away-new away-old; do
    docker stop -t 30 "$(rv_n "px-$c")" > /dev/null 2>&1
  done
}
docker image inspect "$open" > /dev/null 2>&1 || unproven "$open is not local"
rv_alive "$(rv_n px-mock)" || unproven "the scenario's mock is not up"
trap finish EXIT

start() {  # start NAME IMAGE TRUSTED [docker run args]
  local n i trusted="$3"
  n="$(rv_n "px-$1")"
  i="$2"
  shift 3
  rv_run "$n" --pull never --network "$RV_PX_NET" --network-alias "$n" -e TZ=UTC \
    -e HOUNDARR_AUTH_MODE=proxy -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User \
    -e "HOUNDARR_TRUSTED_PROXIES=$trusted" "$@" "$i" > /dev/null || unproven "$n was not created"
}
start near-new "$RV_IMAGE" 127.0.0.1
start near-old "$open" 127.0.0.1
start away-new "$RV_IMAGE" 198.51.100.9 -e 'FORWARDED_ALLOW_IPS=*'
start away-old "$open" 198.51.100.9 -e 'FORWARDED_ALLOW_IPS=*'
for c in near-new near-old away-new away-old; do
  rv_wait "$(rv_n "px-$c")" 'Application startup complete' 60 > /dev/null || unproven "px-$c did not start"
done

ask() {  # ask FROM TO [curl args]: the status, and how often the page shows the name rv-alice
  local from="$1" host=127.0.0.1
  [ "$from" = "$2" ] || host="$(rv_n "px-$2")"
  shift 2
  docker exec "$(rv_n "px-$from")" curl -s -w '\n%{http_code}' "$@" "http://$host:8877/settings" \
    | awk '{n += gsub(/>rv-alice</, "")} END {print $0, "name x" n + 0}'
}

fails=0
pairs=0
judge() {  # judge NAME WANT SEEN
  if [ "$2" = "$3" ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3 (want $2)"; fails=$((fails + 1)); fi
}
control() {  # control NAME WANT SEEN: the open release has to answer the other way round
  if [ "$2" = "$3" ]; then echo "PASS  control, $1: $3"; else echo "??    control, $1: $3 (want $2)"; pairs=$((pairs + 1)); fi
}

one=(-H 'Remote-User: rv-alice' -H 'X-Forwarded-For: 203.0.113.5')
two=(-H 'Remote-User: rv-alice' -H 'X-Forwarded-For: 203.0.113.5, 198.51.100.10')
judge "a listed proxy on 127.0.0.1 names the visitor" "200 name x1" "$(ask near-new near-new "${one[@]}")"
control "the same" "403 name x0" "$(ask near-old near-old "${one[@]}")"
judge "with a second proxy in front, which is not listed" "200 name x1" "$(ask near-new near-new "${two[@]}")"
judge "the listed proxy without a name" "401 name x0" "$(ask near-new near-new -H 'X-Forwarded-For: 203.0.113.5')"

claim=(-H 'Remote-User: rv-alice' -H 'X-Forwarded-For: 198.51.100.9')
judge "a program on the same machine claims the proxy's address" "403 name x0" "$(ask away-new away-new "${claim[@]}")"
control "the same" "200 name x1" "$(ask away-old away-old "${claim[@]}")"
judge "a visitor on the network claims it" "403 name x0" "$(ask mock away-new "${claim[@]}")"
control "the same" "200 name x1" "$(ask mock away-old "${claim[@]}")"

blocked='Proxy auth: blocked request from untrusted IP'
new="$(rv_n px-away-new)"
visitor="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$RV_PX_NET\").IPAddress}}" "$(rv_n px-mock)")"
judge "both refusals are logged by the address they came from" "1 1 of 2" \
  "$(rv_count "$new" "$blocked 127.0.0.1 to ") $(rv_count "$new" "$blocked $visitor to ") of $(rv_count "$new" "$blocked")"

finish
for c in near-new away-new; do
  n="$(rv_n "px-$c")"
  rv_logs "$n" "px-$c"
  judge "px-$c stopped, error lines" "exited 0 restarts=0, x0" \
    "$(rv_exit "$n"), x$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/px-$c.log")"
done
[ "$fails" -eq 0 ] || { echo "proxy-claims: FAIL ($fails)"; exit 1; }
[ "$pairs" -eq 0 ] || unproven "$pairs control(s) on $open answered as the release did"
echo "proxy-claims: PASS"
