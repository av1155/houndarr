#!/usr/bin/env bash
# Full tier: every setting Houndarr can't start with, beside close neighbours it must start with.
# Usage: bash start-refused.sh   (no ports, no volumes; under a minute)
# The quick tier's exit-codes.sh has the reserved URL bases and proxy sign-in without a header.
# Pass rule: a refused setting ends in its exit code with its message and without a traceback,
# before the server starts; a neighbour starts, and proxy sign-in lets a named visitor in and no
# other. The control image, v1.14.0, starts with the settings it didn't check yet, so its lines
# show that the refusals come from the check (RV_CONTROL_TAG and RV_CONTROL_IMAGE change it).
# A new fatal message in validate_auth_config needs a case here: the script counts them.
# Exit: 0 PASS, 1 FAIL, 4 INCONCLUSIVE (a new message, or a control that did not start or is not
# local). Last line: start-refused: PASS|FAIL|INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-start-refused}" || exit 1

known_messages=8
ctl_tag="${RV_CONTROL_TAG:-v1.14.0}"
ctl_img="${RV_CONTROL_IMAGE:-ghcr.io/av1155/houndarr:$ctl_tag}"
sfx="$(date -u +%H%M%S)"
fails=0
unsure=0

name() { rv_n "refused-$1-$sfx"; }
finish() {
  rv_end_children
  # shellcheck disable=SC2046  # a list of ids
  docker stop -t 10 $(docker ps -q --filter "name=^/$(name '.*')\$") > /dev/null 2>&1
}
trap finish EXIT
boot() {  # boot LABEL IMAGE [docker run args]
  local c img
  c="$(name "$1")"
  img="$2"
  shift 2
  rv_run "$c" -e TZ=UTC "$@" "$img" > /dev/null || { echo "FAIL  $c did not start"; fails=$((fails + 1)); }
}
refused() {  # refused LABEL CODE TEXT...: judge a container that had to end with CODE and every TEXT
  local c="" code="$2" label="$1" ex text missing=""
  c="$(name "$1")"
  shift 2
  ex="$(rv_wait_exit "$c" 60)"
  for text in "$@"; do [ "$(rv_count "$c" "$text")" -ge 1 ] || missing="$missing; no '$text'"; done
  if [ "${ex% *}" = "exited $code" ] && [ -z "$missing" ] && [ "$(rv_count "$c" Traceback)" = 0 ] \
    && [ "$(rv_count "$c" 'Started server process')" = 0 ]; then
    echo "PASS  $label: exited $code, $# message(s)"
  else
    echo "FAIL  $label: $ex$missing; its last lines:"
    docker logs "$c" 2>&1 | tail -4 | sed 's/^/      /'
    fails=$((fails + 1))
  fi
}
visit() {  # visit LABEL [curl args]: status of /settings from 127.0.0.1 inside the container
  local c
  c="$(name "$1")"
  shift
  docker exec "$c" curl -s -m 5 -o /dev/null -w '%{http_code}' "$@" http://127.0.0.1:8877/settings
}
skipped='entry 1 is not an IP address or subnet; skipping it'

found="$(sed -n -E '/def validate_auth_config/,/^(    def |# ---)/p' "$RV_WT/src/houndarr/config.py" | grep -c 'errors.append(')"
if [ "$found" != "$known_messages" ]; then
  echo "REVIEW  validate_auth_config has $found fatal messages, this script knows $known_messages: add a case"
  unsure=1
fi

proxy=(-e HOUNDARR_AUTH_MODE=proxy)
boot no-list "$RV_IMAGE" "${proxy[@]}" -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User
boot reserved "$RV_IMAGE" "${proxy[@]}" -e HOUNDARR_AUTH_PROXY_HEADER=Cookie -e HOUNDARR_TRUSTED_PROXIES=127.0.0.1
boot colon "$RV_IMAGE" "${proxy[@]}" -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User: -e HOUNDARR_TRUSTED_PROXIES=127.0.0.1
boot both "$RV_IMAGE" "${proxy[@]}" -e 'HOUNDARR_AUTH_PROXY_HEADER=Remote User' -e HOUNDARR_TRUSTED_PROXIES=nginx
boot url-base "$RV_IMAGE" -e 'HOUNDARR_URL_BASE=/my base'
boot samesite "$RV_IMAGE" -e HOUNDARR_COOKIE_SAMESITE=none
boot auth-mode "$RV_IMAGE" -e HOUNDARR_AUTH_MODE=ldap
boot padded "$RV_IMAGE" "${proxy[@]}" -e 'HOUNDARR_AUTH_PROXY_HEADER= Remote-User ' -e HOUNDARR_TRUSTED_PROXIES=127.0.0.1
boot partlist "$RV_IMAGE" "${proxy[@]}" -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User -e HOUNDARR_TRUSTED_PROXIES=nginx,127.0.0.1
boot builtin "$RV_IMAGE" -e HOUNDARR_TRUSTED_PROXIES=nginx,10.0.0.1

refused no-list 1 'Configuration error: HOUNDARR_TRUSTED_PROXIES is required when HOUNDARR_AUTH_MODE=proxy'
refused reserved 1 "Configuration error: HOUNDARR_AUTH_PROXY_HEADER 'Cookie' conflicts with a reserved HTTP header"
refused colon 1 "Configuration error: HOUNDARR_AUTH_PROXY_HEADER 'Remote-User:' is not a valid header name"
refused both 1 "Configuration error: HOUNDARR_AUTH_PROXY_HEADER 'Remote User' is not a valid header name" \
  'Configuration error: HOUNDARR_TRUSTED_PROXIES has no entry that can be used' "$skipped"
refused url-base 1 "Configuration error: HOUNDARR_URL_BASE must be a path such as '/houndarr'"
refused samesite 2 "Invalid value for '--cookie-samesite'"
refused auth-mode 2 "Invalid value for '--auth-mode'"

started() {  # started LABEL WANT OBSERVED
  if [ "$2" = "$3" ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3 (want $2)"; fails=$((fails + 1)); fi
}
for x in padded partlist builtin; do rv_wait "$(name "$x")" 'Uvicorn running on' 40 > /dev/null; done
started padded "named 200, unnamed 401, skipped 0" \
  "named $(visit padded -H 'Remote-User: alice'), unnamed $(visit padded), skipped $(rv_count "$(name padded)" "$skipped")"
started partlist "named 200, unnamed 401, skipped 1" \
  "named $(visit partlist -H 'Remote-User: alice'), unnamed $(visit partlist), skipped $(rv_count "$(name partlist)" "$skipped")"
started builtin "running, skipped 1 at the start" \
  "$(docker inspect -f '{{.State.Status}}' "$(name builtin)"), skipped $(rv_count "$(name builtin)" "$skipped") at the start"

if docker image inspect "$ctl_img" > /dev/null 2>&1; then
  boot old-both "$ctl_img" "${proxy[@]}" -e 'HOUNDARR_AUTH_PROXY_HEADER=Remote User' -e HOUNDARR_TRUSTED_PROXIES=nginx
  boot old-builtin "$ctl_img" -e HOUNDARR_TRUSTED_PROXIES=nginx,10.0.0.1
  for x in old-both old-builtin; do rv_wait "$(name "$x")" 'Uvicorn running on' 40 > /dev/null || unsure=1; done
  echo "control $ctl_tag: both wrong starts and turns a named visitor away with $(visit old-both -H 'Remote-User: alice'); built-in sign-in reports $(rv_count "$(name old-builtin)" "$skipped") skipped entries at the start"
else
  echo "NOT RUN  the control image $ctl_img is not local; pulling it needs the user's yes"
  unsure=1
fi

if [ "$fails" -gt 0 ]; then
  echo "start-refused: FAIL ($fails)"
  exit 1
elif [ "$unsure" = 1 ]; then
  echo "start-refused: INCONCLUSIVE"
  exit 4
fi
echo "start-refused: PASS"
