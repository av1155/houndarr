#!/usr/bin/env bash
# Print which quick-tier checks and conditional full-tier scenarios a diff fires.
# Usage: bash select.sh [RANGE]
#   From a run's bin/ (run.env beside it), it loads rv.sh, runs in RV_WT and RANGE defaults to
#   RV_RANGE. From the skill's own scripts/, it runs in the current folder and needs RANGE.
#   RANGE is anything git diff takes: origin/main...<sha> for a PR, <prev tag>..<sha> for a release.
# Reads triggers.tsv beside this script. Exit 2 on a bad range. The first line names the
# range's end commit (the part after the dots, or HEAD when the range has none).
# A check fires on any changed file its globs match; TESTS lists only changed test_*.py files.
# Last lines, for scripts: QUICK: <checks>, FULL: <scenarios>, TESTS: <changed test files>.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
if [ -f "$here/../run.env" ]; then
  . "$here/rv.sh" "${RV_AGENT_ID:-select}" || exit 1
fi
set -f  # globs below are patterns, never file names
range="${1:-${RV_RANGE:-}}"
if [ -z "$range" ]; then
  echo "select.sh: give a range, for example origin/main...<sha>" >&2
  exit 2
fi
table="$here/triggers.tsv"

files="$(git diff --name-only "$range")" || {
  echo "select.sh: git diff --name-only $range failed" >&2
  exit 2
}
total="$(printf '%s\n' "$files" | grep -c .)"
case "$range" in
  *..*) end="${range##*..}" ;;
  *) end="" ;;
esac
echo "range $range: $total changed file(s) at $(git rev-parse --short "${end:-HEAD}^{commit}")"

rows="$(grep -v '^#' "$table")"
checks="$(printf '%s\n' "$rows" | awk -F '\t' 'NF == 2 && !seen[$1]++ {print $1}')"
quick=""
full=""
for check in $checks; do
  globs="$(printf '%s\n' "$rows" | awk -F '\t' -v c="$check" '$1 == c {print $2}')"
  hits=0
  first=""
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    for g in $globs; do
      # shellcheck disable=SC2254
      case "$f" in
        $g)
          if [ "$check" = touched-tests ]; then
            case "$f" in tests/e2e_browser/* | tests/mock_arr/*) continue ;; esac
          fi
          hits=$((hits + 1))
          [ -n "$first" ] || first="$f"
          break
          ;;
      esac
    done
  done <<< "$files"
  if [ "$hits" -gt 0 ]; then
    printf 'fires  %-22s %4d file(s), e.g. %s\n' "$check" "$hits" "$first"
    case "$check" in
      full:*) full="$full ${check#full:}" ;;
      *) quick="$quick $check" ;;
    esac
  else
    printf 'quiet  %s\n' "$check"
  fi
done

case " $quick " in
  *" fresh-boot "* | *" upgrade-dry "* | *" exit-codes "* | *" masking "* | *" debug-values "* | *" whatsnew-render "*)
    quick="image$quick"
    ;;
esac

tests="$(git diff --name-only --diff-filter=d "$range" -- 'tests/*.py' \
  | grep -E '(^|/)test_[^/]*\.py$' | grep -v -E '^tests/(e2e_browser|mock_arr)/' | tr '\n' ' ')"
echo "QUICK: ${quick# }"
echo "FULL: ${full# }"
echo "TESTS: ${tests% }"
