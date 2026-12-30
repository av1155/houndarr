#!/usr/bin/env bash
# Print the run's parameters and check the worktree, Docker, LAN IP, ports, images, locks and tools
# (the same as rv_selftest in a shell that sourced rv.sh), then check that the helpers work, that the
# ones a check rests on can fail, and that every code string the skill expects is in RV_WT's source.
# Usage: bash selftest.sh   (about 15 seconds; creates nothing in Docker)
# The helper checks run against a stand-in for docker and a clock that moves only when a helper
# waits, in a folder of their own under $RV_TMP.
# Exit: 0 no problems, 1 at least one PROBLEM line.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-main}" || exit 1
rv_selftest
bad=$?

py="$RV_WT/.venv/bin/python"
box="$RV_TMP/selftest"
rm -rf "$box"
mkdir -p "$box/art/logs" "$box/locks"
want() {  # want NAME EXPECTED SEEN
  if [ "$2" = "$3" ]; then
    echo "ok       $1"
  else
    echo "PROBLEM  $1: want '$2', got '$3'"
    bad=1
  fi
}

helpers() (
  RV_ART="$box/art" RV_LOCKS="$box/locks" RV_CREATED="$box/created.txt"
  bad=0
  : > "$RV_CREATED"
  echo 0 > "$box/clock"
  running=running
  docker() {
    echo "$*" >> "$box/docker"
    case "$*" in
      'volume inspect here') ;;
      'network inspect '* | 'volume inspect '*) return 1 ;;
      *' refused') echo 'no permission' >&2; return 1 ;;
      *".0.0/24 "* | *".1.0/24 "*) echo 'invalid pool request: Pool overlaps with other one' >&2; return 1 ;;
      'logs '*) sleep 10; echo 'INFO:     Started' ;;
      'inspect '*) echo "$running" ;;
    esac
  }
  sleep() { echo $(($(cat "$box/clock") + $1)) > "$box/clock"; }
  date() { if [ "$*" = '-u +%s' ]; then cat "$box/clock"; else command date "$@"; fi; }
  asked() { grep -c -- "$1" "$box/docker"; }

  rv_net free --internal
  want "rv_net takes the first free /24" "network create --internal --subnet $RV_NET_RANGE.2.0/24 free" "$(tail -1 "$box/docker")"
  rv_net given --subnet 10.1.2.0/24
  want "rv_net keeps a subnet it is given" 'network create --subnet 10.1.2.0/24 given' "$(tail -1 "$box/docker")"
  rv_net refused 2> /dev/null
  want "rv_net fails on any other error" '1 network free|network given|' "$? $(tr '\n' '|' < "$RV_CREATED")"

  rv_vq gone 'SELECT 1' 2> /dev/null || rv_vcopy gone copy 2> /dev/null || rv_snap gone x 2> /dev/null
  want "a volume that does not exist is refused" '1 0' "$? $(asked '^\(run\|volume create\)')"
  rv_vq here 'SELECT 1'
  want "a volume that exists is read" 1 "$(asked '^run ')"

  : > "$box/docker"
  rv_wait slow 'never logged' 30 > /dev/null
  want "rv_wait caps by the clock" '1 3' "$? $(asked '^logs')"
  want "rv_wait finds the text" "rv_wait: 'Started' after 10s" "$(rv_wait slow Started 30)"
  rv_wait_exit slow 5 > /dev/null
  want "rv_wait_exit gives up on a running container" 1 $?
  running='exited 0'
  want "rv_wait sees a stopped container" "rv_wait: slow stopped: exited 0" "$(rv_wait slow 'never logged' 30)"

  rv_take one 20 > /dev/null
  first=$?
  (RV_AGENT=other rv_take one 20 > /dev/null)
  want "rv_take takes a free lock and gives up on a held one" '0 1' "$first $?"

  rv_stopped > /dev/null
  first=$?
  echo reason > "$RV_ART/P0_STOP"
  want "rv_stopped follows P0_STOP" "1 P0_STOP is set: reason" "$first $(rv_stopped)"
  rv_status 'lane a done'
  want "rv_status adds a line" 1 "$(grep -c "$RV_AGENT lane a done" "$RV_ART/logs/lanes.status")"

  # shellcheck disable=SC2329
  fails_with_3() { echo said; return 3; }
  rv_rec rec fails_with_3 > /dev/null
  want "rv_rec keeps a function's body, output and exit code" '3 1 1 1' \
    "$? $(grep -c '^#.*return 3' "$RV_ART/logs/rec.txt") $(grep -c '^said' "$RV_ART/logs/rec.txt") $(grep -c '^# exit 3' "$RV_ART/logs/rec.txt")"

  printf '%s\n' 'ERROR:    cycle failed' 'Traceback (most recent call last):' 'httpx.ConnectError: refused' '' \
    'The above exception was the direct cause:' 'app.errors.CycleError: gone' 'INFO:     next' \
    'ERROR:    cycle failed: inline' 'ERROR:    other' 'KeyError: 1' > "$box/errors.log"
  want "rv_pair_errors pairs each entry with its last exception" \
    '1: ends with app.errors.CycleError: gone|8: no traceback: ERROR:    cycle failed: inline|' \
    "$(rv_pair_errors 'cycle failed' "$box/errors.log" | tr '\n' '|')"

  printf '%s\n' 'tunnel /nowhere/k3s.sock' 'lab a machine' > "$RV_CREATED"
  want "rv_cleanup names what it can't remove" 'gone     tunnel /nowhere/k3s.sock|by hand  lab a machine|' \
    "$(rv_cleanup 2> /dev/null | grep -v phone | tr '\n' '|')"
  exit "$bad"
)
helpers || bad=1

case_xml() { printf '<testcase classname="tests.test_a" name="%s">%s</testcase>' "$1" "$2"; }
report() { printf '<testsuite tests="2" failures="0" errors="0" skipped="0">%s</testsuite>' "$1" > "$box/junit.xml"; }
exact() { "$py" -B "$RV_BIN/ledger-exact.py" "$box/collect.txt" "$box/junit.xml" | head -1; }
printf '%s\n' 'tests/test_a.py::test_one[x]' 'tests/test_a.py::test_one[y]' > "$box/collect.txt"
report "$(case_xml 'test_one[x]')$(case_xml 'test_one[y]')"
want "ledger-exact.py passes a full report" 'ids 2, report 2, missing 0, extra 0, not passed 0, more than once 0' "$(exact)"
want "junit.py reads a test by its bare name" 2 "$("$py" -B "$RV_BIN/junit.py" "$box/junit.xml" test_one | grep -c ': passed')"
report "$(case_xml 'test_one[x]' '<skipped/>')$(case_xml 'test_one[x]')$(case_xml 'test_two')"
want "ledger-exact.py sees every kind of gap" 'ids 2, report 3, missing 1, extra 1, not passed 1, more than once 1' "$(exact)"

want "select.sh prints the setup scenarios for any range" 'FULL: install-docker install-k8s proxies sso integrations real-sonarr' \
  "$(bash "$RV_BIN/select.sh" "$RV_SHA..$RV_SHA" | grep '^FULL: ')"
while IFS= read -r glob; do
  [ -n "$(git ls-files -- "$glob")" ] || echo "note     triggers.tsv: no tracked file matches $glob"
done <<< "$(grep -v '^#' "$RV_BIN/triggers.tsv" | cut -f 2 | sort -u)"
last="$(sed -n '/^## Ports/,/^## Names/p' "$RV_SKILL/references/setup.md" | sed -n 's/^| \([0-9, to]*\) |.*/\1/p' | grep -oE '[0-9]+' | sort -n | tail -1)"
want "setup.md's port table ends at RV_PORT_LAST" "$RV_PORT_LAST" "$last"
unnamed="$(grep -hoE '\$\{(R[VP]_[A-Z0-9_]*IMAGE|RV_(K8S|K3S|FLUX)_[A-Z]+):?[-=?]' "$RV_BIN"/*.sh | grep -oE 'R[VP]_[A-Z0-9_]+' \
  | sort -u | while read -r key; do grep -q "^#* *$key=" "$RV_BIN/run.env.example" || printf '%s ' "$key"; done)"
want "run.env.example names every image and machine key the scripts read" '' "$unnamed"
strings="$(bash "$RV_BIN/expect-check.sh" "$RV_SKILL" 2>&1)"
code=$?
[ "$code" = 0 ] || printf '%s\n' "$strings"
want "the source holds every code string the skill expects" 0 "$code"

rm -rf "$box"
echo "selftest with the helpers: $([ "$bad" = 0 ] && echo "no problems" || echo "fix every PROBLEM line first")"
exit "$bad"
