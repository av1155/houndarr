#!/usr/bin/env bash
# Full tier, proxy-helm: one form from a visitor who isn't signed in can't block the server or fill
# its memory.
# Usage: RV_AGENT_ID=<caller's agent id> bash huge-forms.sh   (about 40 seconds; no ports, no network)
#   A form in the punycode charset with one field of 250,000 characters, whose decoding takes time
#   by the square of its length, and a form of 100 MB, sent with its length and without.
#   Every form is sent from inside the container, so no proxy in between can refuse it first.
# Each runs on RV_IMAGE and on RP_OPEN_IMAGE (v1.14.0 by default), the last release that read such
# forms to the end; that side is the control. The 100 MB also go to a server with proxy sign-in.
# Pass: the punycode form is refused with 422 within 1 s (control: over 2 s); 100 MB get 413 each
# time and the server's peak memory grows by less than 30 MB (control: 422, over 60 MB more); the
# server still answers afterwards.
# Last line: huge-forms: PASS|FAIL|INCONCLUSIVE. Exit: 0 PASS, 1 FAIL, 3 INCONCLUSIVE (a container
# did not start, or a control answered as the release did and so proves nothing).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxy}" || exit 1
open="${RP_OPEN_IMAGE:-ghcr.io/av1155/houndarr:v1.14.0}"
puny="$RV_TMP/huge-puny.bin"
huge="$RV_TMP/huge-100mb.bin"
form='Content-Type: application/x-www-form-urlencoded'

unproven() {
  echo "huge-forms: INCONCLUSIVE ($1)"
  exit 3
}
finish() {
  local c
  rm -f "$puny" "$huge"
  for c in new old proxy; do docker stop -t 30 "$(rv_n "huge-$c")" > /dev/null 2>&1; done
}
docker image inspect "$open" > /dev/null 2>&1 || unproven "$open is not local"
trap finish EXIT

"$RV_WT/.venv/bin/python" -I - "$puny" "$huge" << 'PY' || unproven "the forms were not written"
import sys

field = b'--rv\r\nContent-Disposition: form-data; name="username"\r\n\r\n%s\r\n--rv--\r\n'
with open(sys.argv[1], "wb") as out:
    out.write(field % (b"9" * 250_000))
with open(sys.argv[2], "wb") as out:
    out.write(b"&".join(b"field%d=" % n + b"a" * 111_000 for n in range(900)))
PY

start() {  # start NAME IMAGE [docker run args]
  local n i
  n="$(rv_n "huge-$1")"
  i="$2"
  shift 2
  rv_run "$n" --pull never --network none -e TZ=UTC "$@" "$i" > /dev/null || unproven "$n was not created"
}
start new "$RV_IMAGE"
start old "$open"
start proxy "$RV_IMAGE" -e HOUNDARR_AUTH_MODE=proxy -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User \
  -e HOUNDARR_TRUSTED_PROXIES=127.0.0.1
for c in new old proxy; do
  rv_wait "$(rv_n "huge-$c")" 'Application startup complete' 60 > /dev/null || unproven "huge-$c did not start"
done

fails=0
pairs=0
judge() { if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi; }
control() { if [ "$2" = OK ]; then echo "PASS  control, $1: $3"; else echo "??    control, $1: $3"; pairs=$((pairs + 1)); fi; }
is() { if awk "BEGIN {exit !($1)}"; then echo OK; else echo NO; fi; }  # is EXPRESSION: OK when it holds

post() {  # post NAME PATH FILE [curl args]: the status and the seconds; 000 is no answer, so ask again
  local c file="$3" path="$2" got _
  c="$(rv_n "huge-$1")"
  shift 3
  for _ in 1 2 3; do
    got="$(docker exec -i "$c" curl -s -o /dev/null -w '%{http_code} %{time_total}' "$@" \
      --data-binary @- "http://127.0.0.1:8877$path" < "$file")"
    case "$got" in 000*) ;; *) break ;; esac
  done
  echo "$got"
}
peak() { docker exec "$(rv_n "huge-$1")" awk '/^VmHWM:/ {print int($2 / 1024)}' /proc/1/status; }

multi='Content-Type: multipart/form-data; charset=punycode; boundary=rv'
read -r code secs <<< "$(post new /login "$puny" -H "$multi")"
judge "a punycode form is refused at once" "$(is "\"$code\" == \"422\" && $secs < 1")" "$code in $secs s"
read -r code secs <<< "$(post old /login "$puny" -H "$multi")"
control "the same blocks the server" "$(is "\"$code\" == \"422\" && $secs > 2")" "$code in $secs s"

both() {  # both NAME PATH [curl args]: the two answers to 100 MB, and by how many MB the peak grew
  local name="$1" path="$2" before stated open_end
  shift 2
  before="$(peak "$name")"
  stated="$(post "$name" "$path" "$huge" -H "$form" "$@")"
  open_end="$(post "$name" "$path" "$huge" -H "$form" -H 'Transfer-Encoding: chunked' "$@")"
  echo "${stated%% *} ${open_end%% *} $(($(peak "$name") - before))"
}
read -r stated open_end grew <<< "$(both new /login)"
judge "100 MB, length stated and not" "$(is "\"$stated $open_end\" == \"413 413\" && $grew < 30")" \
  "$stated $open_end, peak memory +$grew MB"
read -r stated open_end grew <<< "$(both old /login)"
control "the same is read to the end" "$(is "\"$stated $open_end\" == \"422 422\" && $grew > 60")" \
  "$stated $open_end, peak memory +$grew MB"
# With a token cookie, the token check reads the form before the page does.
read -r stated open_end grew <<< "$(both proxy /settings/instances -H 'Remote-User: rv-alice' -H 'Cookie: houndarr_csrf=rv')"
judge "100 MB with proxy sign-in, length stated and not" \
  "$(is "\"$stated $open_end\" == \"413 413\" && $grew < 30")" "$stated $open_end, peak memory +$grew MB"

for c in new proxy; do
  n="$(rv_n "huge-$c")"
  health="$(docker exec "$n" curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8877/api/health)"
  rv_logs "$n" "huge-$c"
  errors="$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/huge-$c.log")"
  judge "huge-$c still answers, error lines" "$(is "\"$health\" == \"200\" && $errors == 0")" "$health, x$errors"
done
[ "$fails" -eq 0 ] || { echo "huge-forms: FAIL ($fails)"; exit 1; }
[ "$pairs" -eq 0 ] || unproven "$pairs control(s) on $open answered as the release did"
echo "huge-forms: PASS"
