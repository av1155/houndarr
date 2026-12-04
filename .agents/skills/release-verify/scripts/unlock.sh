#!/usr/bin/env bash
# Release a lock this run holds, with no prefix: for a session isolated in a worktree, or after
# a script or agent died holding one. rv_unlock refuses a lock this run and agent do not hold, so
# pass the id that took it (the second word of the lock's owner file).
# Usage: RV_AGENT_ID=<id that took it> bash ~/houndarr-verify/<run>/bin/unlock.sh <lock>
# Exit: 0 released, 1 not held by this run and that id (it prints the owner), 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-main}" || exit 1

case "${1:-}" in
  '' | *[!a-z0-9-]*)
    echo "usage: RV_AGENT_ID=<id that took it> bash unlock.sh <lock>   (lock: lowercase letters, digits and dashes)" >&2
    exit 2
    ;;
esac
rv_unlock "$1"
