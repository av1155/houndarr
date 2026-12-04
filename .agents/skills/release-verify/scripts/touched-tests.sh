#!/usr/bin/env bash
# Quick tier: run the test files a diff changes, by path, with a JUnit report.
# Usage: bash touched-tests.sh [RANGE | FILE...]   (default: the TESTS line of select.sh $RV_RANGE)
# Pass: junit tests > 0 and equal to the collected count; failures, errors and skips 0.
# pytest exit 5 (nothing collected) fails. Last line: touched-tests: PASS|FAIL|N/A.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-tests}" || exit 1

case "${1:-}" in
  *.py | *::*) files="$*" ;;
  *)
    sel="$(bash "$RV_BIN/select.sh" "${1:-$RV_RANGE}")" || {
      echo "touched-tests: FAIL (select.sh could not read the range ${1:-$RV_RANGE})"
      exit 1
    }
    files="$(printf '%s\n' "$sel" | sed -n 's/^TESTS: //p')"
    ;;
esac
if [ -z "$files" ]; then
  echo "touched-tests: N/A (no changed test files)"
  exit 0
fi
set -f
# shellcheck disable=SC2086
collected="$(.venv/bin/pytest --collect-only -q -W ignore -p no:cacheprovider $files 2> /dev/null \
  | awk -F': ' '/^tests\/.*: [0-9]+$/ {s += $2} END {print s + 0}')"
xml="$RV_ART/logs/touched-tests-junit.xml"
# shellcheck disable=SC2086
.venv/bin/pytest -n auto -rfEs -p no:cacheprovider --junitxml="$xml" $files > "$RV_ART/logs/touched-tests.log" 2>&1
rc=$?
summary="$(.venv/bin/python "$RV_BIN/junit.py" "$xml" 2> /dev/null)"
tail -5 "$RV_ART/logs/touched-tests.log"
echo "files: $(printf '%s\n' $files | grep -c .); collected $collected; pytest exit $rc; junit: ${summary:-none}"
tests="$(printf '%s' "$summary" | sed -n 's/.*tests=\([0-9]*\).*/\1/p')"
if [ "$rc" -eq 0 ] && [ "${tests:-0}" -gt 0 ] && [ "$tests" = "$collected" ] \
  && printf '%s' "$summary" | grep -q 'failures=0 errors=0 skipped=0'; then
  echo "touched-tests: PASS"
else
  echo "touched-tests: FAIL (log $RV_ART/logs/touched-tests.log)"
  exit 1
fi
