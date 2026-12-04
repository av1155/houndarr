#!/usr/bin/env bash
# Print the run's parameters and check the worktree, Docker, LAN IP, ports, images, locks and tools.
# Usage: bash selftest.sh   (the same as rv_selftest in a shell that sourced rv.sh)
# Exit: 0 no problems, 1 at least one PROBLEM line.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-main}" || exit 1
rv_selftest
