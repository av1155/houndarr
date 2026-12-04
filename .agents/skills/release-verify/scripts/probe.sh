#!/usr/bin/env bash
# Quick tier: run one probe on the worktree. Usage: bash probe.sh reconcile|upgrade|http
# gates.sh calls it for the probes a diff fires; call it alone to rerun one. Each call writes
# its own $RV_ART/logs/probe-<name>-<HHMMSS>.log, so a rerun keeps the earlier samples.
# Last line: probe-<name>: REVIEW (exit 0; judge the figures by quick.md) or FAIL (exit <n>).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-probe}" || exit 1

name="${1:-}"
case "$name" in
  reconcile) set -- -m tests.mock_arr.probe_reconcile_walks --mode both --refreshes 120 --seed 7 ;;
  upgrade) set -- -m tests.mock_arr.probe_upgrade_coverage ;;
  http) set -- -m tests.mock_arr.probe_http_boundary ;;
  *) echo "usage: bash probe.sh reconcile|upgrade|http" >&2; exit 2 ;;
esac
log="$RV_ART/logs/probe-$name-$(date -u +%H%M%S).log"
.venv/bin/python "$@" > "$log" 2>&1
rc=$?
echo "probe $name exit $rc ($log), the pass rule's lines (or the last 12 when none match):"
{ grep -E '^===|eligible=|verdict:|  ok  |NO DISPATCH|FAIL|item-level|model:' "$log" || tail -12 "$log"; } \
  | sed 's/^/      /'
echo "probe-$name: $([ "$rc" -eq 0 ] && echo "REVIEW (judge the figures by quick.md)" || echo "FAIL (exit $rc)")"
exit "$rc"
