#!/usr/bin/env bash
# Full tier, proxies: the whole scenario, in two waves of parts that run side by side.
# Usage: bash proxies.sh [PART...]    (all parts about 4 minutes; start it in the background)
#   PART   nginx caddy traefik npm swag        proxies-lane.sh, all three layouts
#          chain example outside ipv6 same-machine     proxies-trust.sh
# Each part writes $RV_ART/logs/rpx-<part>.txt; its lines are printed when its wave is over, so
# follow a run with tail -f on those files. rpx-scripts.txt holds the checksums of the scripts that
# ran. Port offsets 32 to 41, one or two per part; outside takes nginx's and Caddy's, so those two
# are in the first wave.
# Last line: "proxies: PASS|FAIL|INCONCLUSIVE|NOT RUN" with the parts that did not pass. FAIL beats
# INCONCLUSIVE, which beats NOT RUN. Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN, 4 INCONCLUSIVE.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxies}" || exit 1
. "$here/proxies-lib.sh"

lanes="nginx caddy traefik npm swag"
trust="chain example outside ipv6 same-machine"
# shellcheck disable=SC2086  # two lists of names
[ $# -gt 0 ] || set -- $lanes $trust
one="" two=""
for part in "$@"; do
  case " $lanes " in *" $part "*) one="$one $part"; continue ;; esac
  case " $trust " in *" $part "*) two="$two $part"; continue ;; esac
  sed -n '2,11p' "$here/proxies.sh" >&2
  exit 2
done
rp_ca || exit 1
(cd "$here" && shasum -a 256 proxies*.sh proxies-*.py docblock.py e2e-pass.py) > "$RV_ART/logs/rpx-scripts.txt"

trap 'rv_end_children' EXIT
trap 'exit 130' INT TERM
failed="" unsure="" skipped=""
for wave in "$one" "$two"; do
  pids=""
  for part in $wave; do
    case " $lanes " in
      *" $part "*) script=proxies-lane.sh ;;
      *) script=proxies-trust.sh ;;
    esac
    RV_AGENT_ID="$RV_AGENT-$part" bash "$here/$script" "$part" > "$RV_ART/logs/rpx-$part.txt" 2>&1 &
    pids="$pids $part=$!"
    sleep 1
  done
  for pair in $pids; do
    wait "${pair#*=}"
    code=$?
    cat "$RV_ART/logs/rpx-${pair%%=*}.txt"
    case "$code" in
      0) ;;
      3) skipped="$skipped ${pair%%=*}" ;;
      4) unsure="$unsure ${pair%%=*}" ;;
      *) failed="$failed ${pair%%=*}" ;;
    esac
  done
done
if [ -n "$failed" ]; then
  echo "proxies: FAIL ($failed${unsure:+; inconclusive:$unsure}${skipped:+; not run:$skipped} )"
  exit 1
fi
if [ -n "$unsure" ]; then
  echo "proxies: INCONCLUSIVE ($unsure${skipped:+; not run:$skipped} )"
  exit 4
fi
if [ -n "$skipped" ]; then
  echo "proxies: NOT RUN ($skipped )"
  exit 3
fi
echo "proxies: PASS"
