#!/usr/bin/env bash
# Full tier, sso: the whole scenario in three waves of parts that run side by side.
# Usage: bash sso.sh [PART...]    (all parts about 8 minutes; start it in the background)
#   PART   config, or a PROVIDER of sso-provider.sh: authentik authelia nginx-authentik
#          oauth2-proxy nginx caddy nginx-oauth2-proxy
# Authentik needs the most memory, so each wave holds one of its two stacks at most.
# A provider goes through every stage and is taken down again, whatever happened, also when this
# script is stopped. Authelia's also walks through the browser once more as the user with a name in
# another alphabet.
# Each part writes $RV_ART/logs/sso-<part>.txt, printed when its wave is over; follow a run with
# tail -f on those files. sso-scripts.txt holds the checksums of the scripts that ran. Ports: see
# sso-provider.sh.
# Last line: "sso: PASS|FAIL|NOT RUN" with the parts that did not pass. FAIL beats NOT RUN.
# Exit: 0 PASS, 1 FAIL, 2 usage, 4 when nothing failed and a part was NOT RUN.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-sso}" || exit 1

waves=("config authentik authelia" "nginx-authentik oauth2-proxy" "nginx caddy nginx-oauth2-proxy")
# shellcheck disable=SC2048,SC2086  # lists of names
[ $# -gt 0 ] || set -- ${waves[*]}
for part in "$@"; do
  case " ${waves[*]} " in *" $part "*) ;; *) sed -n '3,5p' "$here/sso.sh" >&2; exit 2 ;; esac
done
chosen=" $* "

# A shell hears a signal only between its commands, or while it waits for one in the background.
run() { "$@" & child=$!; wait "$child"; }

stop_part() {  # stop_part PART: end what the part runs, then take its stack down
  trap '' TERM
  # shellcheck disable=SC2046  # one number per child
  kill "$child" $(pgrep -P "$child") 2> /dev/null
  wait "$child"
  [ "$1" = config ] || bash "$here/sso-provider.sh" "$1" down
  exit 130
}

run_part() {  # run_part PART: exit code of the part
  local code more
  # shellcheck disable=SC2064  # the part's name goes in now
  trap "stop_part $1" TERM
  export RV_AGENT_ID="$RV_AGENT"
  if [ "$1" = config ]; then run bash "$here/sso-config.sh"; return; fi
  run bash "$here/sso-provider.sh" "$1" all
  code=$?
  if [ "$1" = authelia ] && [ "$code" != 4 ]; then
    echo "== a name in another alphabet, in the browser"
    run bash "$here/sso-provider.sh" authelia open || code=1
    more="$(rv_port 43)"
    run uv run --frozen --group e2e python "$here/sso-browser.py" authelia "$more" \
      --user 用户 --label yonghu || code=1
  fi
  [ "$code" = 4 ] || run bash "$here/sso-provider.sh" "$1" down || code=1
  return "$code"
}

(cd "$here" && shasum -a 256 sso*.sh sso-*.py sso-nginx-*.conf docblock.py e2e-pass.py) > "$RV_ART/logs/sso-scripts.txt"
# rv_end_children gives up after 15 s, and taking a stack down can last longer.
trap 'rv_end_children; wait' EXIT
trap 'exit 130' INT TERM
failed="" skipped=""
for wave in "${waves[@]}"; do
  pids=""
  for part in $wave; do
    case "$chosen" in *" $part "*) ;; *) continue ;; esac
    run_part "$part" > "$RV_ART/logs/sso-$part.txt" 2>&1 &
    pids="$pids $part=$!"
  done
  for pair in $pids; do
    wait "${pair#*=}"
    code=$?
    cat "$RV_ART/logs/sso-${pair%%=*}.txt"
    case "$code" in
      0) ;;
      4) skipped="$skipped ${pair%%=*}" ;;
      *) failed="$failed ${pair%%=*}" ;;
    esac
  done
done
if [ -n "$failed" ]; then
  echo "sso: FAIL ($failed${skipped:+; not run:$skipped} )"
  exit 1
fi
if [ -n "$skipped" ]; then
  echo "sso: NOT RUN ($skipped )"
  exit 4
fi
echo "sso: PASS"
