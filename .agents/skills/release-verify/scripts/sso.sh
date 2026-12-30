#!/usr/bin/env bash
# Full tier, sso: the whole scenario in three waves of parts that run side by side.
# Usage: bash sso.sh [PART...]    (all parts about 8 minutes; start it in the background)
#   PART   config, or a PROVIDER of sso-provider.sh: authentik authelia nginx-authentik
#          oauth2-proxy nginx caddy nginx-oauth2-proxy
# Authentik needs the most memory, so each wave holds one of its two stacks at most.
# A provider goes through every stage and is taken down again, whatever happened. Authelia's also
# walks through the browser once more as the user with a name in another alphabet.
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

run_part() {  # run_part PART: exit code of the part
  local code more
  export RV_AGENT_ID="$RV_AGENT"
  if [ "$1" = config ]; then bash "$here/sso-config.sh"; return; fi
  bash "$here/sso-provider.sh" "$1" all
  code=$?
  if [ "$1" = authelia ] && [ "$code" != 4 ]; then
    echo "== a name in another alphabet, in the browser"
    bash "$here/sso-provider.sh" authelia open || code=1
    more="$(rv_port 43)"
    (cd "$RV_WT" && uv run --frozen --group e2e python "$here/sso-browser.py" authelia "$more" \
      --user 用户 --label yonghu) || code=1
  fi
  [ "$code" = 4 ] || bash "$here/sso-provider.sh" "$1" down || code=1
  return "$code"
}

(cd "$here" && shasum -a 256 sso*.sh sso-*.py sso-nginx-*.conf docblock.py e2e-pass.py) > "$RV_ART/logs/sso-scripts.txt"
trap 'rv_end_children' EXIT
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
