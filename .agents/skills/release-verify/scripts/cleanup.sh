#!/usr/bin/env bash
# List, or with --do remove, exactly the Docker objects this run's created.txt records:
# containers (docker rm -f -v), then networks, volumes and images. Nothing else is touched.
# Usage: bash cleanup.sh [--do]   (the same as rv_cleanup in a shell that sourced rv.sh)
# A simulated iPhone phone.sh left up counts among them. A "by hand" line names what neither form
# can remove: a cluster, an ssh tunnel or a lab machine (setup.md, Cleanup, says how each one goes).
# Then lists the run's locks still held and any listener left on its ports.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-main}" || exit 1
rv_cleanup "${1:-}"
held="$(grep -l -F "$RV_RUN " "$RV_LOCKS"/*/owner 2> /dev/null)"
echo "locks held by this run: ${held:-none}"
off=0
while [ "$off" -le "$RV_PORT_LAST" ]; do
  p="$(rv_port "$off")"
  lsof -nP -iTCP:"$p" -sTCP:LISTEN 2> /dev/null | awk -v p="$p" 'NR == 2 {print "listener on " p ": " $1 " pid " $2}'
  off=$((off + 1))
done
