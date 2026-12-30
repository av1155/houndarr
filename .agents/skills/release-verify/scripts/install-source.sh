#!/usr/bin/env bash
# Full tier, install-docker: the from-source page, run as written in throwaway containers.
# Usage: bash install-source.sh [--lab LABEL]   (about 4 minutes; no host port)
#   --lab LABEL  use the Docker of the machine run.env's RV_LAB_<LABEL> reaches (see install-host.sh)
# It downloads what the page's commands download: Python packages, npm packages, pnpm, corepack, uv
# and Python builds. Ask the user before the first call of a run. Images: RV_NODE_IMAGE
# (node:22-bookworm) and RV_PYTHON_IMAGE (python:3.14-slim); a missing one ends NOT RUN.
# Two at a time, each lane in its own container:
#   new    the Setup block as written, git clone included (git reads a bundle of the commit under test
#          for the GitHub address), on a Node.js without corepack, which the page's own command brings;
#          used end to end; a restart; what --dev promises; the refusal without the CSS bundle, and the
#          way out the page and the log name
#   clean  the page's sync line where no C compiler is: with the machine's own Python 3.14, and with
#          none, so uv brings it. Control: RV_CONTROL_TAG's line needs a compiler on the second one
#   old    the previous release from its own page's block, used, then checked out at the commit under
#          test with the same data and the page's commands again
#   pip    the Setup block with the page's pip lines in place of its sync line, the page's start
#          command, and what the page says a plain "pip install ." leaves out
# Output: $RV_ART/logs/inst-source-*.txt, or inst-source-<LABEL>-*.txt. Last line install-source: PASS|FAIL|NOT RUN.
# Exit: 0 PASS or NOT RUN, 1 FAIL.

# shellcheck disable=SC2015,SC2030,SC2031,SC2034,SC2329  # lanes run in subshells and are called by name; eval reads $q
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-install}" || exit 1
export COPYFILE_DISABLE=1 PYTHONDONTWRITEBYTECODE=1

LAB=""
FILES="$RV_ART/logs/inst-source" # another machine's files carry its label
if [ "${1:-}" = --lab ]; then
  FILES="$FILES-${2:?LABEL}"
  key="RV_LAB_$(printf '%s' "${2:?LABEL}" | tr 'a-z-' 'A-Z_')"
  eval "LAB=\"\${$key:-}\""
  [ -n "$LAB" ] || { echo "NOT RUN  source: run.env has no $key"; echo "install-source: NOT RUN"; exit 0; }
fi
: "${RV_CONTROL_TAG:=v1.14.0}"
NODE="${RV_NODE_IMAGE:-node:22-bookworm}"
PY="${RV_PYTHON_IMAGE:-python:3.14-slim}"
PAGE=website/docs/guides/installation/from-source.md
CSS=src/houndarr/static/css/app.built.css
stamp="$(date -u +%H%M%S)-$$" # two calls can start in the same second
n() { rv_n "src-$1-$stamp"; }
work="$RV_TMP/source-$stamp"
made=()

D() { # D ARGS: docker, here or on the lab machine; no argument holds a newline
  local q
  if [ -z "$LAB" ]; then docker "$@"; return; fi
  q="$(printf ' %q' "$@")"
  eval "$LAB \"docker\$q\""
}
finish() {
  rv_end_children
  for one in ${made[@]+"${made[@]}"}; do
    # shellcheck disable=SC2086
    D ${one%% *} rm ${one#* } < /dev/null > /dev/null 2>&1
  done
  rm -rf "$work"
}
trap finish EXIT
make_run() { # make_run NAME ARGS
  if [ -z "$LAB" ]; then rv_run "$@" > /dev/null; else D run -d --name "$@" < /dev/null > /dev/null; fi
}

fails=0
judge() { # judge NAME OK|NO OBSERVED
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
yes_if() { if "$@" > /dev/null 2>&1; then echo OK; else echo NO; fi; }

for i in "$NODE" "$PY" "$RV_IMAGE"; do
  D image inspect "$i" < /dev/null > /dev/null 2>&1 || {
    echo "NOT RUN  source: $i is not local; ask the user before pulling it"
    echo "install-source: NOT RUN"
    exit 0
  }
done

# --- what the containers read --------------------------------------------------------------------

mkdir -p "$work/in/tests"
page_block() { # page_block HEADING FILE [REF]: a bash block of the page, of REF's page with one
  local page="$RV_WT/$PAGE"
  if [ -n "${3:-}" ]; then page="$work/page-$3.md"; git -C "$RV_WT" show "$3:$PAGE" > "$page"; fi
  python3 "$RV_BIN/docblock.py" "$page" "$1" bash > "$2"
}
prose() { tr '\n' ' ' < "$RV_WT/$PAGE" | grep -oE "$1" | head -1; } # prose PATTERN: words of the page outside its blocks
stop() { judge "$1" NO "$2; read the page and update this script"; echo "install-source: FAIL"; exit 1; }
page_block Setup "$work/in/setup.sh" && page_block 'With pip' "$work/pip-lines.sh" || stop docs "a block is gone"
page_block Setup "$work/old-setup.sh" "$RV_PREV_TAG"
page_block Setup "$work/control-setup.sh" "$RV_CONTROL_TAG"
for f in "$work/in/setup.sh" "$work/old-setup.sh"; do
  for want in '^git clone https://github.com/av1155/houndarr.git$' '^cd houndarr$' '^uv sync( --python [0-9.]+)?$' '^pnpm run build-css$' '^uv run houndarr --data-dir ./data-dev --dev$'; do
    grep -qE "$want" "$f" || stop "Setup block" "$(basename "$f") no longer has a line like $want"
  done
done
SYNC="$(grep '^uv sync' "$work/in/setup.sh")"
PYTHONS="$(sed -n 's/^- Python \(3[0-9. or]*\) .*/\1/p' "$RV_WT/$PAGE")" # such as "3.13 or 3.14"
COREPACK="$(prose 'npm install -g corepack')"
PIP_START="$(prose '\.venv/bin/houndarr --data-dir \./data-dev --dev')"
[ -n "$PYTHONS" ] && [ -n "$COREPACK" ] && [ -n "$PIP_START" ] || stop docs "the Python versions, the corepack command or pip's start command is gone"
tail -1 "$work/in/setup.sh" > "$work/in/start.sh"
echo "$PIP_START" > "$work/in/pip-start.sh"
while IFS= read -r line; do
  case "$line" in 'uv sync'*) cat "$work/pip-lines.sh" ;; 'uv run houndarr'*) echo "$PIP_START" ;; *) echo "$line" ;; esac
done < "$work/in/setup.sh" > "$work/in/pip.sh"
awk -v t="$RV_PREV_TAG" '{print} $0 == "cd houndarr" {print "git checkout -q " t}' "$work/old-setup.sh" > "$work/in/setup-old.sh"
{ echo "git checkout -q $RV_SHA"; grep -vE '^(git clone|cd houndarr)' "$work/in/setup.sh"; } > "$work/in/update.sh"
git -C "$RV_WT" bundle create "$work/in/houndarr.bundle" HEAD "$RV_PREV_TAG" > /dev/null 2>&1 || stop "bundle of the commit" "git bundle failed"
cp "$RV_BIN/e2e-pass.py" "$RV_BIN/install-probe.py" "$work/in/"
for ref in "$RV_SHA" "$RV_CONTROL_TAG"; do git -C "$RV_WT" archive --prefix=houndarr/ -o "$work/in/tree-$ref.tar" "$ref"; done
(cd "$RV_WT/tests" && tar --exclude __pycache__ -cf - __init__.py mock_arr) | tar -xf - -C "$work/in/tests"
printf "export RV_PASS='%s'\n" "$RV_PASS" > "$work/in/pass.sh"

NET="$(n net)"
made=("container -f -v $(n new) $(n old) $(n pip) $(n clean) $(n mock)" "network $NET" "volume $(n in) $(n tools)")
if [ -z "$LAB" ]; then
  rv_net "$NET" && rv_vol "$(n in)" && rv_vol "$(n tools)" || exit 1
else
  D network create "$NET" < /dev/null > /dev/null && D volume create "$(n in)" < /dev/null > /dev/null && D volume create "$(n tools)" < /dev/null > /dev/null || exit 1
fi
tar --no-xattrs -cf - -C "$work/in" . | D run --rm -i -v "$(n in):/in" --entrypoint tar "$RV_IMAGE" -xf - -C /in
# uv's own docs name PyPI as a way to install it.
D run --rm -v "$(n tools):/tools" "$PY" pip install -q --root-user-action=ignore --target /tools/uv uv < /dev/null > "$FILES-uv.txt" 2>&1
judge "uv from PyPI" "$(yes_if D run --rm -v "$(n tools):/tools" --entrypoint /tools/uv/bin/uv "$NODE" --version)" "$(D run --rm -v "$(n tools):/tools" --entrypoint /tools/uv/bin/uv "$NODE" --version < /dev/null 2>&1 | tail -1)"
make_run "$(n mock)" --network "$NET" --network-alias mock -v "$(n in):/mock:ro" -w /mock -e PYTHONPATH=/mock \
  --entrypoint python "$RV_IMAGE" -m tests.mock_arr.server --host 0.0.0.0 --port 9100 --items 200 --seed 42 || exit 1

# --- one container per route ---------------------------------------------------------------------

box() { # box NAME IMAGE: a machine with git, Node and uv (or Python and pip), and nothing of Houndarr
  make_run "$(n "$1")" --init --network "$NET" --network-alias "$1" -v "$(n in):/in:ro" -v "$(n tools):/tools:ro" -w /root \
    -e PATH=/tools/uv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin --entrypoint sleep "$2" infinity
}
sh_in() { D exec "$(n "$1")" bash -c "$2" < /dev/null; } # sh_in NAME COMMAND
later() { D exec -d "$(n "$1")" bash -c "$2" < /dev/null; } # later NAME COMMAND: in the background

serves() { # serves NAME SECONDS: the address the page gives, from inside, as the reader would open it
  local end=$(($(date +%s) + $2)) t0
  t0="$(date +%s)"
  while [ "$(date +%s)" -lt "$end" ]; do
    if sh_in "$1" "$ASK" > /dev/null 2>&1; then
      judge "$1: answers at localhost:8877" OK "after $(($(date +%s) - t0)) s"
      return 0
    fi
    if [ -n "$(sh_in "$1" 'cat /root/rc 2> /dev/null')" ]; then break; fi
    sleep 2
  done
  judge "$1: answers at localhost:8877" NO "exit $(sh_in "$1" 'cat /root/rc 2> /dev/null'), last lines: $(sh_in "$1" 'tail -n 3 /root/log' 2>&1 | tr '\n' ' ' | cut -c1-400)"
  return 1
}
ASK="python3 -c 'import urllib.request as u; u.urlopen(\"http://localhost:8877/api/health\", timeout=5)'"

used() { # used NAME PHASE
  local out="$FILES-$1-$2.txt"
  D run --rm --network "$NET" -v "$(n in):/in:ro" --entrypoint sh "$RV_IMAGE" -c \
    ". /in/pass.sh && exec python /in/e2e-pass.py http://$1:8877 --mock http://mock:9100/sonarr --phase $2" < /dev/null > "$out" 2>&1
  grep '^FAIL' "$out"
  judge "$1: used end to end ($2)" "$([ "$(tail -1 "$out")" = "e2e-pass: PASS" ] && echo OK || echo NO)" "$(grep -c '^PASS' "$out") steps, $(tail -1 "$out")"
}
probe() { # probe NAME ARGS
  local name="$1" line
  shift
  line="$(D run --rm --network "$NET" -v "$(n in):/in:ro" --entrypoint sh "$RV_IMAGE" -c ". /in/pass.sh && exec python /in/install-probe.py http://$name:8877 $*" < /dev/null 2>&1 | tail -1)"
  judge "$name: $*" "$(case "$line" in PASS*) echo OK ;; *) echo NO ;; esac)" "${line#*  }"
}
run_block() { # run_block NAME FILE [FOLDER]: a block, stopping at its first error, with its log in /root/log
  later "$1" "cd ${3:-/root} && rm -f /root/rc && bash -e /in/$2 > /root/log 2>&1; echo \$? > /root/rc"
}
fresh() { D restart -t 5 "$(n "$1")" < /dev/null > /dev/null; } # fresh NAME: ends the server, keeps the files
git_here() { sh_in "$1" "git config --global url./in/houndarr.bundle.insteadOf https://github.com/av1155/houndarr.git && git config --global advice.detachedHead false"; }

at_least() { # at_least HAVE WANT: version numbers
  [ "$(printf '%s\n%s\n' "$2" "$1" | sort -t. -k1,1n -k2,2n -k3,3n | head -1)" = "$2" ]
}

version_ok() { case " $PYTHONS " in *" $1 "*) echo OK ;; *) echo NO ;; esac; } # version_ok 3.14: the page names it

synced() { # synced REF LINE LABEL: LINE in REF's tree; prints the exit code and says why in the lane's file
  local out="$FILES-clean-$3.txt"
  sh_in clean "rm -rf /root/$3 && mkdir /root/$3 && cd /root/$3 && tar xf /in/tree-$1.tar && cd houndarr && $2 && .venv/bin/houndarr --version && .venv/bin/python -V" > "$out" 2>&1
  echo $?
}

lane_clean() {
  local rc line got
  box clean "$PY" || return 1
  if sh_in clean 'command -v cc gcc clang' > /dev/null; then judge "clean: a machine without a C compiler" NO "$PY has one"; return 1; fi
  for line in own none; do
    [ "$line" = own ] || sh_in clean 'rm -rf /usr/local/bin/python3* /usr/local/bin/python /usr/local/lib/python3*'
    rc="$(synced "$RV_SHA" "$SYNC" "$line")"
    got="$(sed -n 's/^Python \(3\.[0-9]*\).*/\1/p' "$FILES-clean-$line.txt" | tail -1)"
    judge "clean: '$SYNC' with $line Python" "$([ "$rc" = 0 ] && version_ok "$got")" "exit $rc, Python ${got:-none}, the page names $PYTHONS"
  done
  line="$(grep '^uv sync' "$work/control-setup.sh")"
  sh_in clean 'rm -rf /root/.local/share/uv/python' # the Python the page's line just brought
  rc="$(synced "$RV_CONTROL_TAG" "$line" control)"
  judge "clean: control: $RV_CONTROL_TAG's '$line' there needs a compiler" "$([ "$rc" != 0 ] && grep -q "command 'cc' failed" "$FILES-clean-control.txt" && echo OK || echo NO)" \
    "exit $rc, $(grep -oE "command 'cc' failed[^(]*|Using CPython [0-9.]*" "$FILES-clean-control.txt" | sort -u | tr '\n' ' ')"
}

lane_new() {
  local want have before seen rc
  box new "$NODE" || return 1
  git_here new
  # Node.js 25 and later ship without corepack; the image's own yarn would be in the way of npm's.
  if sh_in new 'command -v corepack' > /dev/null; then
    sh_in new 'rm -rf /usr/local/lib/node_modules/corepack /usr/local/bin/corepack /usr/local/bin/yarn /usr/local/bin/yarnpkg'
  fi
  sh_in new "$COREPACK" > "$FILES-new-corepack.txt" 2>&1
  judge "new: '$COREPACK' where Node.js has none" "$(yes_if sh_in new 'corepack --version')" "$(sh_in new 'corepack --version' 2>&1 | tail -1)"
  want="$(sed -n 's/^- Node.js \([0-9.]*\) or later$/\1/p' "$RV_WT/$PAGE")"
  have="$(sh_in new 'node --version' | tr -d v)"
  judge "new: Node.js on this machine meets the page" "$([ -n "$want" ] && at_least "$have" "$want" && echo OK || echo NO)" "$have, the page asks for ${want:-nothing readable}"
  run_block new setup.sh
  serves new 300 || return 1
  judge "new: the commit under test" "$([ "$(sh_in new 'git -C houndarr rev-parse HEAD')" = "$RV_SHA" ] && echo OK || echo NO)" "$(sh_in new 'git -C houndarr log -1 --format=%h')"
  want="$(sed -n 's/^- pnpm \([0-9.]*\) or later.*/\1/p' "$RV_WT/$PAGE")"
  have="$(sh_in new 'cd houndarr && pnpm --version' 2> /dev/null | tail -1)"
  judge "new: pnpm that corepack brings" "$([ -n "$want" ] && at_least "$have" "$want" && echo OK || echo NO)" "$have, the page asks for ${want:-nothing readable}"
  have="$(sh_in new 'cd houndarr && .venv/bin/python -c "import sys; print(\"%d.%d\" % sys.version_info[:2])"')"
  judge "new: Python that uv brings" "$(version_ok "$have")" "$have, the page names $PYTHONS"
  used new first
  probe new status /api/docs 302
  probe new signed /api/docs 200
  before="$(sh_in new 'grep -c Reloading /root/log')"
  sh_in new 'touch houndarr/src/houndarr/app.py'
  for _ in $(seq 1 15); do
    sleep 1
    seen="$(sh_in new 'grep -c Reloading /root/log')"
    [ "$seen" -gt "$before" ] && break
  done
  judge "new: a code change restarts the server" "$([ "${seen:-0}" -gt "$before" ] && echo OK || echo NO)" "$before, then $seen Reloading lines"
  sh_in new 'cat /root/log; cat /root/rc 2> /dev/null' > "$FILES-new-server.txt" 2>&1 # says why when nothing restarted
  serves new 60
  fresh new
  run_block new start.sh /root/houndarr
  serves new 60 && used new again

  fresh new
  sh_in new "mv houndarr/$CSS /root/kept.css"
  sh_in new "cd houndarr && timeout 60 uv run houndarr --data-dir ./data-dev" > "$FILES-refusal.txt" 2>&1
  rc=$?
  # 124 would be the timeout: a server that started anyway.
  judge "new: refuses to start without the CSS bundle" "$([ "$rc" != 0 ] && [ "$rc" != 124 ] && echo OK || echo NO)" "exit $rc"
  judge "new: the log names the command" "$(yes_if grep -F 'pnpm run build-css' "$FILES-refusal.txt")" "$(grep -oE 'Compiled CSS bundle not found' "$FILES-refusal.txt" | head -1)"
  sh_in new 'cd houndarr && pnpm run build-css' > /dev/null 2>&1
  judge "new: the same bundle again" "$(yes_if sh_in new "cmp houndarr/$CSS /root/kept.css")" "$(sh_in new "wc -c < houndarr/$CSS") bytes"
  run_block new start.sh /root/houndarr
  serves new 60
}

lane_old() {
  box old "$NODE" || return 1
  git_here old
  run_block old setup-old.sh
  serves old 300 || return 1
  judge "old: the previous release" "$([ "$(sh_in old 'git -C houndarr describe --tags')" = "$RV_PREV_TAG" ] && echo OK || echo NO)" "$(sh_in old 'git -C houndarr describe --tags')"
  used old first
  fresh old
  run_block old update.sh /root/houndarr
  serves old 300 || return 1
  judge "old: now the commit under test" "$([ "$(sh_in old 'git -C houndarr rev-parse HEAD')" = "$RV_SHA" ] && echo OK || echo NO)" "$(sh_in old 'git -C houndarr log -1 --format=%h')"
  used old again
}

lane_pip() {
  local rc
  box pip "$NODE" || return 1
  git_here pip
  # A machine with the Python the page asks for: this image's own is older.
  sh_in pip "uv python install -q ${PYTHONS##* } && ln -sf \"\$(uv python find ${PYTHONS##* })\" /usr/local/bin/python3 && python3 -V" > "$FILES-pip-python.txt" 2>&1
  run_block pip pip.sh
  serves pip 300 || return 1
  judge "pip: no uv in it" "$(yes_if sh_in pip 'test -x houndarr/.venv/bin/pip && ! grep -q "^uv" /in/pip.sh')" "$(sh_in pip 'houndarr/.venv/bin/houndarr --version' 2>&1 | tail -1)"
  used pip first
  fresh pip
  run_block pip pip-start.sh /root/houndarr
  serves pip 60 && used pip again
  # The page: "Keep the -e: a plain pip install . leaves out the CSS bundle."
  sh_in pip 'cd houndarr && python3 -m venv /root/plain && /root/plain/bin/pip install -q . && cd /root && timeout 20 /root/plain/bin/houndarr --data-dir /root/plain-data' > "$FILES-pip-plain.txt" 2>&1
  rc=$?
  judge "pip: without -e the CSS bundle is missing, as the page says" "$([ "$rc" != 124 ] && grep -q 'Compiled CSS bundle not found' "$FILES-pip-plain.txt" && echo OK || echo NO)" "exit $rc"
}

for pair in "new clean" "old pip"; do
  pids=()
  for lane in $pair; do
    (
      trap - EXIT
      fails=0
      "lane_$lane" || [ "$fails" -gt 0 ] || judge "$lane" NO "a step before the checks failed"
      [ "$fails" -eq 0 ]
    ) > "$FILES-$lane.txt" 2>&1 &
    pids+=("$!:$lane")
  done
  for p in "${pids[@]}"; do
    wait "${p%%:*}" || fails=$((fails + 1))
    cat "$FILES-${p#*:}.txt"
  done
done
clean_files() { # clean_files FILE...: no password, widget key or master key in what this call saved
  local keys='hndarr_[A-Za-z0-9_-]{8,}|(^|[^A-Za-z0-9_-])[A-Za-z0-9_-]{43}=' hit
  # Three made-up values must be found first, or finding none says nothing.
  hit="$(printf 'a hndarr_%s\nb %s=\nc %s\n' 0123456789 "$(printf '%043d' 0)" "$RV_PASS" | grep -cE -e "$keys" -e "$(printf '%s' "$RV_PASS" | sed 's/[^A-Za-z0-9]/[&]/g')")"
  [ "$hit" = 3 ] || { judge "no secret in the saved files" NO "the search finds $hit of 3 made-up ones"; return; }
  hit="$(grep -lE "$keys" "$@"; grep -lF -- "$RV_PASS" "$@")"
  judge "no secret in the saved files" "$([ -z "$hit" ] && echo OK || echo NO)" "$# files${hit:+, found in: $(printf '%s' "$hit" | xargs -n1 basename | sort -u | tr '\n' ' ')}"
}
clean_files "$FILES"-*.txt
echo "scripts $(cat "$RV_BIN/install-source.sh" "$RV_BIN/install-probe.py" "$RV_BIN/e2e-pass.py" "$RV_BIN/docblock.py" | shasum -a 256 | cut -c1-12)"
echo "install-source: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
[ "$fails" -eq 0 ] || exit 1
exit 0
