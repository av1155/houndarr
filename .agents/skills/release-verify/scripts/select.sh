#!/usr/bin/env bash
# Print which quick-tier checks and conditional full-tier scenarios a diff fires.
# Usage: bash select.sh [RANGE]
#   From a run's bin/ (run.env beside it), it loads rv.sh, runs in RV_WT and RANGE defaults to
#   RV_RANGE. From the skill's own scripts/, it runs in the current folder and needs RANGE.
#   RANGE is anything git diff takes: origin/main...<sha> for a PR, <prev tag>..<sha> for a release.
# Reads triggers.tsv beside this script. Exit 2 on a bad range. The first line names the
# range's end commit (the part after the dots, or HEAD when the range has none).
# A check fires on any changed file its globs match; touched-tests counts only test_*.py files
# outside tests/e2e_browser and tests/mock_arr, the files TESTS lists (deleted ones aside).
# The setup scenarios run in every full check, so FULL names them for any range; their own line
# still says whether the diff touched what they install or connect.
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

files="$(git diff --name-only --no-renames "$range")" || {
  echo "select.sh: git diff --name-only $range failed" >&2
  exit 2
}
total="$(printf '%s\n' "$files" | grep -c .)"
unit_tests() { grep -E '(^|/)test_[^/]*\.py$' | grep -v -E '^tests/(e2e_browser|mock_arr)/'; }
unit="$(printf '%s\n' "$files" | unit_tests)"
case "$range" in
  *..*) end="${range##*..}" ;;
  *) end="" ;;
esac
echo "range $range: $total changed file(s) at $(git rev-parse --short "${end:-HEAD}^{commit}")"

rows="$(grep -v '^#' "$table")"
checks="$(printf '%s\n' "$rows" | awk -F '\t' 'NF == 2 && !seen[$1]++ {print $1}')"
always="install-docker install-k8s proxies sso integrations real-sonarr"
quick=""
full=" $always"
for check in $checks; do
  globs="$(printf '%s\n' "$rows" | awk -F '\t' -v c="$check" '$1 == c {print $2}')"
  hits=0
  first=""
  src="$files"
  [ "$check" != touched-tests ] || src="$unit"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    for g in $globs; do
      # shellcheck disable=SC2254
      case "$f" in
        $g)
          hits=$((hits + 1))
          [ -n "$first" ] || first="$f"
          break
          ;;
      esac
    done
  done <<< "$src"
  if [ "$hits" -gt 0 ]; then
    printf 'fires  %-22s %4d file(s), e.g. %s\n' "$check" "$hits" "$first"
    name="${check#full:}"
    if [ "$name" = "$check" ]; then
      quick="$quick $check"
    else
      case " $full " in *" $name "*) ;; *) full="$full $name" ;; esac
    fi
  else
    case " $always " in
      *" ${check#full:} "*) printf 'always %s\n' "$check" ;;
      *) printf 'quiet  %s\n' "$check" ;;
    esac
  fi
done

case " $quick " in
  *" fresh-boot "* | *" upgrade-dry "* | *" exit-codes "* | *" masking "* | *" debug-values "* | *" whatsnew-render "* | *" page-cache "*)
    quick="image$quick"
    ;;
esac

tests="$(git diff --name-only --no-renames --diff-filter=d "$range" -- 'tests/*.py' | unit_tests | tr '\n' ' ')"
echo "QUICK: ${quick# }"
echo "FULL: ${full# }"
echo "TESTS: ${tests% }"
