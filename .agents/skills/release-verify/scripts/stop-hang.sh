#!/usr/bin/env bash
# Full tier: stop Houndarr with Docker's own 10 s while an app or the name server never answers.
# Usage: bash stop-hang.sh   (no ports; about 90 s; start it with run_in_background)
# Three cases, each on the release and on the control image, all on copies of the control tag's
# fixture (8 enabled instances added by name):
#   app    the app hangs: Sonarr's own search cycle, a connection test, a save and a half-sent
#          sign-in form all wait at the stop
#   run    the name server goes silent once the page is up: a connection test must answer after
#          10 s while every page keeps answering, and a second one waits at the stop
#   start  the name server is silent from the start: the page must answer within 10 s, and a stop
#          right after that must work
# Pass rule: on the release every case holds what it should, ends in "exited 0" inside the 10 s
# with the shutdown lines logged, and leaves the database whole without the cut-off save. The
# control must be killed (137) in every case and serve no page in "start"; otherwise nothing hung
# and the run is INCONCLUSIVE.
# The control is v1.14.0, the last release that hangs: RV_CONTROL_TAG and RV_CONTROL_IMAGE change
# it. It needs that image and that tag's fixture, whatever the previous release is.
# Exit: 0 PASS, 1 FAIL, 4 INCONCLUSIVE. Last line: stop-hang: PASS|FAIL|INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-stop-hang}" || exit 1

ctl_tag="${RV_CONTROL_TAG:-v1.14.0}"
ctl_img="${RV_CONTROL_IMAGE:-ghcr.io/av1155/houndarr:$ctl_tag}"
sfx="$(date -u +%H%M%S)"
net="$(rv_n "hang-net-$sfx")"
arr="$(rv_n "hang-arr-$sfx")"
dns="$(rv_n "hang-dns-$sfx")"
base="$(rv_n "hang-$sfx")"
out="$RV_TMP/hang-$sfx"
fails=0
unsure=0
verdict_printed=0
finish() {
  rv_end_children
  docker stop -t 10 "$dns" "$arr" "$base"-{app,run,start}-{new,old} > /dev/null 2>&1
  docker network rm "$net" > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "stop-hang: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT

judge() {  # judge NAME YES|NO OBSERVED
  if [ "$2" = YES ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
control() {  # control NAME YES|NO OBSERVED: the old release must hang here
  if [ "$2" = YES ]; then echo "ok    control $1: $3"; else echo "UNSURE  control $1: $3"; unsure=1; fi
}
yes_if() { if "$@"; then echo YES; else echo NO; fi; }

page() { docker exec "$1" curl -s -m 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:8877/api/health; }
hold() {  # hold CONTAINER FILE MODE...: open requests from inside the container, in the background
  local c="$1" f="$2"
  shift 2
  docker exec -i -e RV_PASS "$c" python -u - "$@" < "$RV_BIN/open-request.py" > "$f" 2>&1 &
}
stop_now() {  # stop_now CONTAINER: "<seconds> <state> <code>" of a stop with Docker's default 10 s
  local t
  t="$(date -u +%s)"
  docker stop -t 10 "$1" > /dev/null
  echo "$(($(date -u +%s) - t)) $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$1")"
}
held() { echo "$(grep -c ' holding ' "$1") held, $(grep -c -E ' (test|save): [0-9]' "$1") answered early"; }

case_app() {  # case_app SIDE IMAGE
  local c="$base-app-$1"
  rv_run "$c" --network "$net" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$c:/data" "$2" > /dev/null || return 1
  rv_wait "$c" '[Sonarr] starting search cycle' 60 > /dev/null || return 1
  hold "$c" "$out-app-$1.client" test=http://fixture-mock:9100/sonarr save=http://fixture-mock:9100/sonarr form
  sleep 3
  held "$out-app-$1.client" > "$out-app-$1.held"
  echo "$(rv_count "$c" '[Sonarr] starting search cycle') started, $(rv_count "$c" '[Sonarr] cycle complete') ended" > "$out-app-$1.cycle"
  stop_now "$c" > "$out-app-$1.stop"
  wait
}
case_run() {  # case_run SIDE: the container is up and its name server has just gone silent
  local c="$base-run-$1"
  hold "$c" "$out-run-$1.first" test=http://sonarr-slow:8989 pages
  sleep 18
  hold "$c" "$out-run-$1.client" test=http://sonarr-slow:8989
  sleep 3
  held "$out-run-$1.client" > "$out-run-$1.held"
  stop_now "$c" > "$out-run-$1.stop"
  wait
}
case_start() {  # case_start SIDE IMAGE
  local c="$base-start-$1" t0 code=000
  t0="$(date -u +%s)"
  dns_run "$c" "$2" || return 1
  while [ $(($(date -u +%s) - t0)) -lt 10 ]; do
    code="$(page "$c")"
    [ "$code" = 200 ] && break
    sleep 0.5
  done
  echo "$code after $(($(date -u +%s) - t0)) s" > "$out-start-$1.page"
  stop_now "$c" > "$out-start-$1.stop"
}
dns_run() {  # dns_run CONTAINER IMAGE: Houndarr on the default bridge, one lookup taking up to 150 s
  rv_run "$1" --dns "$dns_ip" --dns-search . --dns-opt timeout:30 --dns-opt attempts:5 \
    -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$1:/data" "$2" > /dev/null
}

if ! docker image inspect "$ctl_img" > /dev/null 2>&1; then
  verdict_printed=1
  echo "NOT RUN  the control image $ctl_img is not local; pulling it needs the user's yes"
  echo "stop-hang: INCONCLUSIVE"
  exit 4
fi
bash "$here/fixture-restore.sh" "$base" "$ctl_tag" || exit 1
for x in app run start; do for side in new old; do rv_vcopy "$base" "$base-$x-$side" || exit 1; done; done
rv_net "$net" || exit 1
rv_faults "$arr" "$net" fixture-mock --items 20 --seed 42 > /dev/null || exit 1
rv_wait "$arr" 'Uvicorn running on' 60 > /dev/null || exit 1
rv_mcall "$arr" PUT /__rules__ '[{"match": ".", "delay": 90}]' > /dev/null || exit 1
rv_run "$dns" -v "$RV_BIN:/rv:ro" --entrypoint python "$RV_IMAGE" -u /rv/name-server.py > /dev/null || exit 1
rv_wait "$dns" 'dns up' 20 > /dev/null || exit 1
dns_ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$dns")"

case_app new "$RV_IMAGE" &
case_app old "$ctl_img" &
dns_run "$base-run-new" "$RV_IMAGE" || exit 1
dns_run "$base-run-old" "$ctl_img" || exit 1
for side in new old; do rv_wait "$base-run-$side" 'Uvicorn running on' 40 > /dev/null || exit 1; done
docker kill -s USR1 "$dns" > /dev/null
case_run new &
case_run old &
case_start new "$RV_IMAGE" &
case_start old "$ctl_img" &
wait

for x in app run start; do
  c="$base-$x-new"
  stop="$(cat "$out-$x-new.stop" 2> /dev/null || echo '- never stopped')"
  lines="$(rv_count "$c" 'Houndarr shutting down') $(rv_count "$c" 'Supervisor: all tasks stopped') $(rv_count "$c" 'Application shutdown complete')"
  judge "$x: the stop" "$(yes_if [ "${stop#* } $lines" = "exited 0 1 1 1" ])" \
    "${stop#* } after ${stop%% *} s; shutting down, tasks stopped, complete: $lines"
  stop="$(cat "$out-$x-old.stop" 2> /dev/null || echo '- never stopped')"
  control "$x: the stop" "$(yes_if [ "${stop#* }" = "exited 137" ])" "${stop#* } after ${stop%% *} s"
done
judge "app: requests held" "$(yes_if [ "$(cat "$out-app-new.held")" = "3 held, 0 answered early" ])" "$(cat "$out-app-new.held")"
judge "app: Sonarr's cycle waits" "$(yes_if [ "$(cat "$out-app-new.cycle")" = "1 started, 0 ended" ])" "$(cat "$out-app-new.cycle")"
judge "run: request held" "$(yes_if [ "$(cat "$out-run-new.held")" = "1 held, 0 answered early" ])" "$(cat "$out-run-new.held")"
answer="$(grep -E ' test: ' "$out-run-new.first" | cut -c1-220)"
judge "run: the test gives up by itself" "$(yes_if grep -qF 'could not be looked up within 10 seconds' "$out-run-new.first")" "${answer:-no answer}"
pages() {  # pages SIDE: "<answers> <slowest>" of the pages asked while the lookup hung
  awk '/ page .*: 200 in / {n++; if ($(NF - 1) > top) top = $(NF - 1)} END {print n + 0, top + 0}' "$out-run-$1.first"
}
new_pages="$(pages new)"
old_pages="$(pages old)"
judge "run: pages during the lookup" "$(yes_if [ "${new_pages% *}" -ge 20 ])" "answers, slowest in s: $new_pages"
judge "run: no page waited" "$(yes_if awk -v s="${new_pages#* }" 'BEGIN {exit !(s < 2)}')" "slowest ${new_pages#* } s"
control "run: pages during the lookup" "$(yes_if [ "${old_pages% *}" -lt 5 ])" "answers in 21 s: ${old_pages% *}"
judge "start: the page" "$(yes_if [ "$(cut -d' ' -f1 "$out-start-new.page")" = 200 ])" "$(cat "$out-start-new.page")"
control "start: the page" "$(yes_if [ "$(cut -d' ' -f1 "$out-start-old.page")" = 000 ])" "$(cat "$out-start-old.page")"
want="$(rv_vq "$base" 'SELECT COUNT(*) n FROM cooldowns' | jq -r '.[0].n')"
for x in app run start; do
  left="$(rv_vq "$base-$x-new" "SELECT (SELECT group_concat(integrity_check) FROM pragma_integrity_check) || ' ' || (SELECT COUNT(*) FROM instances) || ' ' || (SELECT COUNT(*) FROM instances WHERE name = 'Cut Off') || ' ' || (SELECT COUNT(*) FROM cooldowns) AS r" | jq -r '.[0].r')"
  judge "$x: the database" "$(yes_if [ "$left" = "ok 9 0 $want" ])" "integrity, instances, cut-off saves, cooldowns: $left (want ok 9 0 $want)"
  rv_logs "$base-$x-new" "stop-hang-$x"
done
echo "name server: $(rv_count "$dns" answered) answered, $(rv_count "$dns" query) dropped"

verdict_printed=1
if [ "$fails" -gt 0 ]; then
  echo "stop-hang: FAIL ($fails)"
  exit 1
elif [ "$unsure" = 1 ]; then
  echo "stop-hang: INCONCLUSIVE (the control did not hang)"
  exit 4
fi
echo "stop-hang: PASS"
