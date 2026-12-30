#!/usr/bin/env bash
# Full tier: wait until a query on a running container's database counts enough.
# Usage: RV_AGENT_ID=<caller's agent id> bash wait-rows.sh CONTAINER WANT CAP_SECONDS SQL
#   SQL  a read-only query whose first row has a column n, such as SELECT COUNT(*) AS n FROM ...
# Capped by the clock (150 s at most in a foreground call); repeat the call when a step allows
# longer. Ends early when the container stops. Last line: wait-rows: <n> of WANT after <seconds>.
# Exit: 0 reached, 1 not reached or the container stopped, 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-waitrows}" || exit 1

case "$#:$2$3" in 4:*[!0-9]* | [!4]:*) echo "usage: bash wait-rows.sh CONTAINER WANT CAP_SECONDS SQL" >&2; exit 2 ;; esac
begin="$(date -u +%s)"
while :; do
  n="$(rv_q "$1" "$4" | jq -r '.[0].n // 0')"
  took=$(($(date -u +%s) - begin))
  if [ "${n:-0}" -ge "$2" ]; then
    echo "wait-rows: $n of $2 after ${took}s"
    exit 0
  fi
  if ! rv_alive "$1" || [ "$took" -ge "$3" ]; then
    echo "wait-rows: only ${n:-0} of $2 after ${took}s"
    exit 1
  fi
  sleep 4
done
