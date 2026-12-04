#!/usr/bin/env bash
# Quick tier: just check's five gates, with pytest's skip reasons and a JUnit report, plus the
# probes the diff fires, run beside it. Usage: bash gates.sh [reconcile] [upgrade] [http]
# Logs go to $RV_ART/logs/gates-*.log and, through probe.sh, probe-<name>-<HHMMSS>.log. Each probe
# ends with probe-<name>: REVIEW (judge its figures by quick.md) or FAIL.
# Last line: just-check: PASS|FAIL. Exit: 0 PASS, 1 FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-gates}" || exit 1

for probe in "$@"; do
  case "$probe" in
    reconcile | upgrade | http) ;;
    *) echo "unknown probe $probe (reconcile, upgrade, http)" >&2; exit 2 ;;
  esac
done
pids=""
for probe in "$@"; do
  RV_AGENT_ID="$RV_AGENT" bash "$here/probe.sh" "$probe" > "$RV_TMP/$RV_AGENT-probe-$probe.out" 2>&1 &
  pids="$pids $!:$probe"
done

t0="$(date -u +%s)"
fails=0
for gate in lint fmt-check type sec; do
  if just "$gate" > "$RV_ART/logs/gates-$gate.log" 2>&1; then
    echo "PASS  just $gate"
  else
    echo "FAIL  just $gate: $(tail -3 "$RV_ART/logs/gates-$gate.log" | tr '\n' ' ')"
    fails=$((fails + 1))
  fi
done
xml="$RV_ART/logs/gates-pytest-junit.xml"
.venv/bin/pytest -n auto -rs -p no:cacheprovider --junitxml="$xml" > "$RV_ART/logs/gates-pytest.log" 2>&1
rc=$?
summary="$(.venv/bin/python "$RV_BIN/junit.py" "$xml" 2> /dev/null)"
if [ "$rc" -eq 0 ]; then echo "PASS  pytest (just test with -rs): $summary"; else echo "FAIL  pytest exit $rc: $summary"; fails=$((fails + 1)); fi
grep -E '^SKIPPED' "$RV_ART/logs/gates-pytest.log" | sed 's/^/      /'
tail -1 "$RV_ART/logs/gates-pytest.log" | sed 's/^/      /'
echo "gates took $(($(date -u +%s) - t0))s"

for entry in $pids; do
  pid="${entry%%:*}"
  name="${entry#*:}"
  wait "$pid"
  cat "$RV_TMP/$RV_AGENT-probe-$name.out"
  rm -f "$RV_TMP/$RV_AGENT-probe-$name.out"
done
echo "just-check: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
[ "$fails" -eq 0 ] || exit 1
