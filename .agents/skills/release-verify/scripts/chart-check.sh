#!/usr/bin/env bash
# Quick tier: the Helm chart tests, with helm on PATH so the strict lint cannot skip.
# Usage: bash chart-check.sh   (a few seconds). Last line: chart: PASS|FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-chart}" || exit 1

command -v helm > /dev/null 2>&1 || { echo "chart: FAIL (helm is not on PATH, so the strict lint would skip)"; exit 1; }
echo "helm $(helm version --short 2> /dev/null)"
xml="$RV_ART/logs/chart-junit.xml"
.venv/bin/pytest -rfEs -p no:cacheprovider --junitxml="$xml" tests/test_helm_chart.py > "$RV_ART/logs/chart.log" 2>&1
rc=$?
summary="$(.venv/bin/python "$RV_BIN/junit.py" "$xml" test_chart_passes_strict_lint)"
printf '%s\n' "$summary"
if [ "$rc" -eq 0 ] && printf '%s' "$summary" | grep -q 'failures=0 errors=0 skipped=0' \
  && printf '%s' "$summary" | grep -q 'test_chart_passes_strict_lint: passed'; then
  echo "chart: PASS"
else
  echo "chart: FAIL (log $RV_ART/logs/chart.log)"
  exit 1
fi
