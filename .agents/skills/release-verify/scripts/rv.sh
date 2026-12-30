# release-verify run helpers, for zsh and bash. Source it, never execute it:
#   . ~/houndarr-verify/<run>/bin/rv.sh <agent-id> || exit 1;
# Every script beside it sources it under ${RV_AGENT_ID:-<its own id>}, so a script call
# (bash ~/houndarr-verify/<run>/bin/<script>) needs no prefix; a session isolated in a
# worktree, which refuses most calls that source a file, uses only script calls.
# It loads ../run.env beside its bin/ folder, sets this agent's own body file,
# cookie jars and playwright-cli session, defines the rv_* helpers, and moves the
# shell into $RV_WT. It sets no shell options: it runs inside the caller's shell.
# Names: RV_* variables, rv_* functions, _rv_* locals (zsh reserves path and
# status, and does not split unquoted words).

_rv_self="${BASH_SOURCE[0]:-$0}"
RV_BIN="$(builtin cd -P -- "$(dirname -- "$_rv_self")" >/dev/null 2>&1 && pwd)" || {
  echo "rv.sh: cannot find its own folder" >&2
  return 1
}
RV_HOME="$(dirname -- "$RV_BIN")"
if [ ! -f "$RV_HOME/run.env" ]; then
  echo "rv.sh: $RV_HOME/run.env is missing (setup.md, step 2)" >&2
  return 1
fi
# The caller's image and evidence folder win over run.env's: a control names its own (on-control.sh).
_rv_image="${RV_IMAGE:-}" _rv_art="${RV_ART:-}"
set -a
. "$RV_HOME/run.env"
RV_IMAGE="${_rv_image:-${RV_IMAGE:-}}" RV_ART="${_rv_art:-${RV_ART:-}}"
set +a

RV_AGENT="${1:-main}"
case "$RV_AGENT" in
  '' | *[!a-z0-9-]*)
    echo "rv.sh: agent id '$RV_AGENT' must be lowercase letters, digits and dashes" >&2
    return 1
    ;;
esac

for _rv_k in RV_RUN RV_SHA RV_WT RV_PREFIX RV_PORT_BASE RV_HOST RV_LAN_IP RV_PASS RV_PREV_TAG RV_PREV_IMAGE; do
  eval "_rv_v=\${$_rv_k:-}"
  if [ -z "$_rv_v" ]; then
    echo "rv.sh: $_rv_k is empty in $RV_HOME/run.env" >&2
    return 1
  fi
done
for _rv_k in RV_SHA RV_WT RV_RANGE RV_PREV_TAG RV_PREV_IMAGE RV_OLDER_TAG RV_OLDER_IMAGE \
  RV_LONG_TAG RV_LONG_IMAGE RV_TARGET_VERSION RV_TRAEFIK_IMAGE; do
  eval "_rv_v=\${$_rv_k:-}"
  case "$_rv_v" in
    *'<'* | *'>'*) echo "rv.sh: $_rv_k still holds a placeholder in $RV_HOME/run.env" >&2; return 1 ;;
  esac
done
case "$RV_PREFIX" in
  *[!a-z0-9-]* | *[!-]) echo "rv.sh: RV_PREFIX must be lowercase letters, digits and dashes, ending in a dash" >&2; return 1 ;;
esac

: "${RV_SKILL:=$RV_WT/.agents/skills/release-verify}"
: "${RV_ART:=$RV_HOME/art}"
: "${RV_DOCS:=$RV_WT/website/docs}"  # the guides under test
: "${RV_LOG:=$RV_ART/evidence.md}"
: "${RV_IMAGE:=houndarr:rv-$RV_RUN}"
: "${RV_FIXTURES:=$HOME/houndarr-fixtures}"
: "${RV_LOCKS:=$HOME/.cache/houndarr-locks}"
: "${RV_ROLE:=release-verify}"
: "${RV_NET_RANGE:=10.217}"
RV_TMP="$RV_HOME/tmp"
RV_CREATED="$RV_HOME/created.txt"
RV_BODY="$RV_TMP/body-$RV_AGENT"
RV_PW="$RV_TMP/pw-$RV_AGENT"
RV_SESSION="$RV_RUN-$RV_AGENT"
export RV_BIN RV_HOME RV_AGENT RV_SKILL RV_ART RV_LOG RV_IMAGE RV_DOCS RV_FIXTURES RV_LOCKS RV_ROLE
export RV_TMP RV_CREATED RV_BODY RV_PW RV_SESSION RV_NET_RANGE
mkdir -p "$RV_TMP" "$RV_PW" "$RV_ART/logs" "$RV_ART/snap" "$RV_ART/shots" "$RV_ART/evidence"
# Cookie jars, response bodies and run-code parameter and output files live here.
chmod 700 "$RV_TMP"
touch "$RV_CREATED"

rv_port() { echo $((RV_PORT_BASE + $1)); }  # rv_port OFFSET
RV_PORT_LAST=68  # the highest offset in setup.md's port table

rv_url() { echo "http://127.0.0.1:$(rv_port "$1")"; }  # rv_url OFFSET: curl and Python only

rv_bhost() { echo "http://$1.$RV_HOST.localhost:$(rv_port "$2")"; }  # rv_bhost LABEL OFFSET: browsers only

rv_n() { echo "${RV_PREFIX}$1"; }  # rv_n NAME: this run's Docker name

rv_jar() { echo "$RV_TMP/jar-$RV_AGENT-$1"; }  # rv_jar LABEL: this agent's cookie jar

rv_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

rv_track() {  # rv_track KIND NAME: record something this run created, for cleanup
  grep -qxF "$1 $2" "$RV_CREATED" 2>/dev/null || echo "$1 $2" >> "$RV_CREATED"
}

rv_image() {  # rv_image: name the image under test, so a control on another image can't pass for the result
  echo "image $RV_IMAGE $(docker image inspect -f '{{.Id}}' "$RV_IMAGE" 2> /dev/null | cut -c8-19)"
}

rv_vol() {  # rv_vol NAME: create a named volume; refuses one that exists
  if docker volume inspect "$1" > /dev/null 2>&1; then
    echo "rv_vol: volume $1 exists; pick a new name" >&2
    return 1
  fi
  docker volume create "$1" > /dev/null && rv_track volume "$1"
}

# Docker's own address pools are shared by every session on the machine and run out at about 30
# networks, so rv_net takes a /24 of the run's range unless the caller names a subnet.
rv_net() {  # rv_net NAME [docker network create args]: create a network on the first free /24 of RV_NET_RANGE, or on the --subnet given; refuses one that exists
  local _rv_name="$1" _rv_i=0 _rv_out
  shift
  if docker network inspect "$_rv_name" > /dev/null 2>&1; then
    echo "rv_net: network $_rv_name exists" >&2
    return 1
  fi
  case " $* " in
    *' --subnet'*) docker network create "$@" "$_rv_name" > /dev/null || return 1 ;;
    *)
      until _rv_out="$(docker network create "$@" --subnet "$RV_NET_RANGE.$_rv_i.0/24" "$_rv_name" 2>&1)"; do
        case "$_rv_out" in
          *overlap*) _rv_i=$((_rv_i + 1)) ;;
          *) echo "rv_net: $_rv_out" >&2; return 1 ;;
        esac
        [ "$_rv_i" -le 255 ] || { echo "rv_net: no free /24 in $RV_NET_RANGE.0.0/16" >&2; return 1; }
      done
      ;;
  esac
  rv_track network "$_rv_name"
}

rv_run() {  # rv_run NAME [docker run args] IMAGE [cmd]: docker run -d, recorded for cleanup
  local _rv_name="$1"
  shift
  if docker container inspect "$_rv_name" > /dev/null 2>&1; then
    echo "rv_run: container $_rv_name exists; pick a new name" >&2
    return 1
  fi
  rv_track container "$_rv_name"
  docker run -d --name "$_rv_name" "$@"
}

rv_mock() {  # rv_mock NAME NETWORK ALIAS [mock flags]: the seeded mock *arr, reachable as http://ALIAS:9100/<app>
  local _rv_name="$1" _rv_net="$2" _rv_alias="$3"
  shift 3
  rv_run "$_rv_name" --network "$_rv_net" --network-alias "$_rv_alias" \
    -v "$RV_WT/tests:/mock/tests:ro" -w /mock -e PYTHONPATH=/mock \
    --entrypoint python "$RV_IMAGE" -m tests.mock_arr.server --host 0.0.0.0 --port 9100 "$@"
}

rv_faults() {  # rv_faults NAME NETWORK ALIAS [runner flags]: the mock plus /__rules__ faults; fails if the runner does not stay up
  local _rv_name="$1" _rv_net="$2" _rv_alias="$3"
  shift 3
  if [ ! -f "$RV_BIN/fault_runner.py" ]; then
    echo "rv_faults: $RV_BIN/fault_runner.py is missing; the steps that need a fault runner are NOT RUN" >&2
    return 1
  fi
  rv_run "$_rv_name" --network "$_rv_net" --network-alias "$_rv_alias" \
    -v "$RV_WT/tests:/mock/tests:ro" -v "$RV_BIN:/rv:ro" -w /mock -e PYTHONPATH=/mock \
    --entrypoint python "$RV_IMAGE" /rv/fault_runner.py --port 9100 "$@" || return 1
  sleep 3
  rv_alive "$_rv_name" || { docker logs "$_rv_name" 2>&1 | tail -5 >&2; return 1; }
}

rv_csrf() { awk '$6 == "houndarr_csrf" { print $7 }' "$1"; }  # rv_csrf JAR

rv_setup() {  # rv_setup BASE: 303 on a fresh database, 302 if setup already ran
  curl -s -o /dev/null -w '%{http_code}\n' -X POST "${1}/setup" \
    --data-urlencode username=admin --data-urlencode "password=$RV_PASS" \
    --data-urlencode "password_confirm=$RV_PASS"
}

rv_login() {  # rv_login BASE JAR [PASSWORD]: 303
  rm -f "$2"
  curl -s -o /dev/null -w '%{http_code}\n' -b "$2" -c "$2" -X POST "${1}/login" \
    --data-urlencode username=admin --data-urlencode "password=${3:-$RV_PASS}"
}

rv_req() {  # rv_req METHOD BASE JAR URL_PATH [curl args]: an htmx request, so signed out it gets 204 with HX-Redirect and no 302; prints the status; body in $RV_BODY
  local _rv_method="$1" _rv_base="$2" _rv_jar="$3" _rv_upath="$4"
  shift 4
  : > "$RV_BODY"
  curl -s -o "$RV_BODY" -w '%{http_code}\n' -b "$_rv_jar" -c "$_rv_jar" -X "$_rv_method" \
    -H "X-CSRF-Token: $(rv_csrf "$_rv_jar")" -H 'HX-Request: true' "$@" "${_rv_base}${_rv_upath}"
}

rv_add() {  # rv_add BASE JAR NAME TYPE URL ORDER [KEY]: all passes on, Sleep 1, small batches; KEY defaults to rv-TYPE-key
  rv_req POST "$1" "$2" /settings/instances \
    --data-urlencode "name=$3" --data-urlencode "type=$4" --data-urlencode "url=$5" \
    --data-urlencode "api_key=${7:-rv-$4-key}" --data-urlencode connection_verified=true \
    --data-urlencode sonarr_search_mode=episode --data-urlencode "search_order=$6" \
    --data-urlencode missing_enabled=on --data-urlencode cutoff_enabled=on \
    --data-urlencode upgrade_enabled=on --data-urlencode batch_size=5 \
    --data-urlencode sleep_interval_mins=1 --data-urlencode hourly_cap=0 \
    --data-urlencode cutoff_batch_size=3 --data-urlencode cutoff_hourly_cap=0 \
    --data-urlencode upgrade_batch_size=3 --data-urlencode upgrade_hourly_cap=5
}

rv_hdr() { curl -s -o /dev/null -w '%{http_code} %header{location}\n' "$@"; }

rv_has() { docker logs "$1" 2>&1 | grep -qF -- "$2"; }  # rv_has CONTAINER TEXT

rv_count() { docker logs "$1" 2>&1 | grep -cF -- "$2"; }  # rv_count CONTAINER TEXT: literal count, 2>&1 included

rv_exit() { docker inspect -f '{{.State.Status}} {{.State.ExitCode}} restarts={{.RestartCount}}' "$1"; }

rv_alive() {  # rv_alive CONTAINER: true while it runs; otherwise prints its state to stderr and fails
  [ "$(docker inspect -f '{{.State.Status}}' "$1" 2> /dev/null)" = running ] && return 0
  echo "rv_alive: $1 is not running: $(rv_exit "$1" 2> /dev/null || echo missing)" >&2
  return 1
}

rv_is_debug() {  # rv_is_debug CONTAINER: true when the container logs at debug level (env or --log-level)
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2> /dev/null \
    | grep -qixF 'HOUNDARR_LOG_LEVEL=debug' && return 0
  docker inspect -f '{{json .Args}}' "$1" 2> /dev/null | grep -qiE -- '--log-level(=|",")debug'
}

rv_logs() {  # rv_logs CONTAINER LABEL: save the log to $RV_ART/logs/LABEL.log; refuses debug-level logs
  if rv_is_debug "$1"; then
    echo "rv_logs: $1 logs at debug level; count its lines with grep -c, never save them" >&2
    return 1
  fi
  docker logs "$1" > "$RV_ART/logs/$2.log" 2>&1
}

# The waits below cap by the clock: on a busy machine a docker call can take longer than the sleep.
rv_wait() {  # rv_wait CONTAINER TEXT CAP_SECONDS [SINCE]: wait for TEXT in this boot's log; ends if the container stops
  local _rv_c="$1" _rv_t="$2" _rv_cap="$3" _rv_since="${4:-}" _rv_t0
  _rv_t0="$(date -u +%s)"
  set -- "$_rv_c"
  [ -z "$_rv_since" ] || set -- --since "$_rv_since" "$_rv_c"
  while :; do
    docker logs "$@" 2>&1 | grep -qF -- "$_rv_t" && { echo "rv_wait: '$_rv_t' after $(($(date -u +%s) - _rv_t0))s"; return 0; }
    if ! rv_alive "$_rv_c" 2> /dev/null; then
      echo "rv_wait: $_rv_c stopped: $(rv_exit "$_rv_c")"
      return 1
    fi
    [ $(($(date -u +%s) - _rv_t0)) -lt "$_rv_cap" ] || break
    sleep 2
  done
  echo "rv_wait: '$_rv_t' not seen in ${_rv_cap}s"
  return 1
}

rv_wait_exit() {  # rv_wait_exit CONTAINER CAP_SECONDS: wait until the container is no longer running
  local _rv_end=$(($(date -u +%s) + $2))
  while :; do
    case "$(docker inspect -f '{{.State.Status}}' "$1" 2> /dev/null)" in
      exited | dead) rv_exit "$1"; return 0 ;;
    esac
    [ "$(date -u +%s)" -lt "$_rv_end" ] || break
    sleep 1
  done
  echo "rv_wait_exit: $1 still $(rv_exit "$1") after ${2}s"
  return 1
}

rv_start() {  # rv_start CONTAINER: note the time, then start it; rv_since CONTAINER reads the time back
  rv_now > "$RV_TMP/since-$1"
  docker start "$1" > /dev/null
}

rv_since() { cat "$RV_TMP/since-$1"; }

rv_q() { docker exec -i "$1" python - q "$2" < "$RV_BIN/rvdb.py"; }  # rv_q CONTAINER SQL: read-only, running container

rv_x() { docker exec -i "$1" python - x "$2" < "$RV_BIN/rvdb.py"; }  # rv_x CONTAINER SQL: write, running container

# docker run -v makes a volume that does not exist, and an empty one answers for a mistyped name.
_rv_has_vol() {
  docker volume inspect "$1" > /dev/null 2>&1 && return 0
  echo "no volume $1" >&2
  return 1
}

rv_vq() {  # rv_vq VOLUME SQL: read-only query on a stopped volume
  _rv_has_vol "$1" || return 1
  docker run --rm -i -v "$1:/data" --entrypoint python "$RV_IMAGE" - q "$2" < "$RV_BIN/rvdb.py"
}

rv_vx() {  # rv_vx VOLUME SQL: write SQL into a stopped volume, never one a running container uses
  _rv_has_vol "$1" || return 1
  docker run --rm -i -v "$1:/data" --entrypoint python "$RV_IMAGE" - x "$2" < "$RV_BIN/rvdb.py"
}

rv_snap() {  # rv_snap VOLUME LABEL: snapshot a stopped volume to $RV_ART/snap/LABEL.json
  _rv_has_vol "$1" || return 1
  docker run --rm -i -v "$1:/data" --entrypoint python "$RV_IMAGE" - snap < "$RV_BIN/rvdb.py" \
    > "$RV_ART/snap/$2.json"
}

rv_vcopy() {  # rv_vcopy SRC DST: copy a stopped volume into a new volume
  { _rv_has_vol "$1" && rv_vol "$2"; } || return 1
  docker run --rm -v "$1:/from" -v "$2:/to" --entrypoint sh "$RV_IMAGE" -c 'cp -a /from/. /to/'
}

rv_vsh() {  # rv_vsh VOLUME 'command': run a shell command on a stopped volume, mounted at /data
  _rv_has_vol "$1" || return 1
  docker run --rm -v "$1:/data" --entrypoint sh "$RV_IMAGE" -c "$2"
}

rv_dry() {  # rv_dry VOLUME [IMAGE]: key load, migrations and the boot purge only (purge off); no server
  _rv_has_vol "$1" || return 1
  docker run --rm -v "$1:/data" -e HOUNDARR_LOG_RETENTION_DAYS=0 --entrypoint python "${2:-$RV_IMAGE}" -c '
import logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
from houndarr.bootstrap import bootstrap_non_web
bootstrap_non_web("/data")
print("bootstrap finished")'
}

rv_keys() {  # rv_keys VOLUME [IMAGE]: decrypt every instance key with the volume's master key; prints ids and ok/FAIL only; fails unless every one of at least one decrypts
  _rv_has_vol "$1" || return 1
  docker run --rm -v "$1:/data" --entrypoint python "${2:-$RV_IMAGE}" -c '
import sqlite3
from pathlib import Path
from houndarr.crypto import decrypt
key = Path("/data/houndarr.masterkey").read_bytes()
con = sqlite3.connect("file:/data/houndarr.db?mode=ro", uri=True)
rows = con.execute("SELECT id, encrypted_api_key FROM instances ORDER BY id").fetchall()
bad = 0
for iid, token in rows:
    try:
        ok = bool(decrypt(token, key))
    except Exception:
        ok = False
    bad += not ok
    verdict = "ok" if ok else "FAIL"
    print(f"instance {iid}: {verdict}")
print(f"keys: {len(rows) - bad} of {len(rows)} decrypt")
raise SystemExit(1 if bad or not rows else 0)'
}

rv_mcall() {  # rv_mcall CONTAINER METHOD PATH [JSON]: call a mock from inside its own container
  docker exec -i "$1" python - "$2" "$3" "${4:-}" << 'PY'
import sys, urllib.request
method, upath, body = sys.argv[1], sys.argv[2], sys.argv[3]
req = urllib.request.Request("http://localhost:9100" + upath, data=body.encode() if body else None,
                             method=method, headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(req).read().decode())
PY
}

rv_newest() {  # rv_newest CONTAINER: newest log row of every instance
  rv_q "$1" "SELECT s.instance_id, s.action, s.reason, s.cycle_trigger, replace(s.message, char(10), '\n') AS message FROM search_log s WHERE s.id = (SELECT MAX(id) FROM search_log WHERE instance_id = s.instance_id) ORDER BY 1"
}

rv_rows() {  # rv_rows CONTAINER INSTANCE_ID [N]: last N log rows of one instance
  rv_q "$1" "SELECT id, timestamp, action, reason, cycle_trigger, replace(message, char(10), '\n') AS message FROM search_log WHERE instance_id = $2 ORDER BY id DESC LIMIT ${3:-8}"
}

rv_tag_all() {  # rv_tag_all MOCK APP LABEL [SERIES_ID]: tag every movie, or every episode of one series, with LABEL
  local _rv_ids _rv_upath="/$2/api/v3/movie"
  [ -z "${4:-}" ] || _rv_upath="/$2/api/v3/episode?seriesId=$4"
  _rv_ids=$(rv_mcall "$1" GET "$_rv_upath" | jq -c '[.[].id]')
  rv_mcall "$1" PUT "/__tags__/$2" "$(printf '%s' "$_rv_ids" \
    | jq -c --arg l "$3" '{tags: [{id: 9, label: $l}], items: (map({key: tostring, value: [9]}) | from_entries)}')"
}

rv_tag_clear() {  # rv_tag_clear MOCK APP LABEL: keep the tag, untag every item
  rv_mcall "$1" PUT "/__tags__/$2" "$(jq -cn --arg l "$3" '{tags: [{id: 9, label: $l}], items: {}}')"
}

rv_pair_errors() {  # rv_pair_errors PATTERN LOGFILE: line number of each ERROR entry matching PATTERN, with its traceback's last exception, or its own text when it has none
  awk -v p="$1" '
    function flush() {
      if (n) print n ": " (last == "" ? "no traceback: " substr(msg, 1, 140) : "ends with " substr(last, 1, 160))
      n = 0; last = ""; msg = ""
    }
    /^(DEBUG|INFO|WARNING|ERROR|CRITICAL):/ { flush() }
    /^ERROR:/ && $0 ~ p { n = NR; msg = $0; next }
    n && /^((httpx|httpcore)\.[A-Za-z]+|[A-Za-z_][A-Za-z0-9_.]*(Error|Exception|Exit|Interrupt))(:|$)/ { last = $0 }
    END { flush() }' "$2"
}

rv_cmds_by_client() {  # rv_cmds_by_client MOCK SINCE: commands a shared mock received, counted by client IP
  docker logs -t --since "$2" "$1" 2>&1 | grep -E 'POST /[a-z_0-9]+/api/v[0-9]/command' \
    | awk '{split($3, a, ":"); print a[1]}' | sort | uniq -c
}

# The file holds the arguments as the shell expanded them, so never pass rv_rec a secret.
rv_rec() {  # rv_rec LABEL COMMAND...: run COMMAND, keep it, its output and exit code in $RV_ART/logs/LABEL.txt, print the output; a shell function's body is kept too
  local _rv_f="$RV_ART/logs/$1.txt" _rv_rc
  shift
  {
    printf '$'
    printf ' %s' "$@"
    printf '\n# %s\n' "$(rv_now)"
    if typeset -f "$1" > /dev/null 2>&1; then
      typeset -f "$1" | sed 's/^/#   /'
    fi
  } > "$_rv_f"
  "$@" > "$_rv_f.out" 2>&1
  _rv_rc=$?
  cat "$_rv_f.out" >> "$_rv_f"
  cat "$_rv_f.out"
  rm -f "$_rv_f.out"
  printf '# exit %s\n' "$_rv_rc" >> "$_rv_f"
  return "$_rv_rc"
}

rv_stopped() {  # rv_stopped: true once the main session wrote $RV_ART/P0_STOP; a long script then starts nothing new
  [ -e "$RV_ART/P0_STOP" ] || return 1
  echo "P0_STOP is set: $(cat "$RV_ART/P0_STOP")"
}

rv_status() { echo "$(rv_now) $RV_AGENT $*" >> "$RV_ART/logs/lanes.status"; }  # rv_status TEXT: one line the main session can follow

rv_lock() {  # rv_lock NAME [MINUTES]: take ~/.cache/houndarr-locks/NAME, polling each minute up to MINUTES (2 at most in a foreground call)
  local _rv_d="$RV_LOCKS/$1" _rv_m="${2:-0}" _rv_i=0
  mkdir -p "$RV_LOCKS"
  while ! mkdir "$_rv_d" 2> /dev/null; do
    if [ "$_rv_i" -ge "$_rv_m" ]; then
      echo "rv_lock: $1 is held: $(cat "$_rv_d/owner" 2> /dev/null)"
      return 1
    fi
    sleep 60
    _rv_i=$((_rv_i + 1))
  done
  echo "$RV_RUN $RV_AGENT role=$RV_ROLE sha=$(git -C "$RV_WT" rev-parse --short HEAD 2> /dev/null) $(rv_now)" > "$_rv_d/owner"
  echo "rv_lock: took $1 at $(rv_now)"
}

rv_take() {  # rv_take NAME CAP_SECONDS: rv_lock tried every 10 s, for a lock others hold only briefly (150 at most in a foreground call)
  local _rv_end=$(($(date -u +%s) + $2)) _rv_said
  until _rv_said="$(rv_lock "$1")"; do
    [ "$(date -u +%s)" -lt "$_rv_end" ] || { echo "$_rv_said"; return 1; }
    sleep 10
  done
  echo "$_rv_said"
}

rv_unlock() {  # rv_unlock NAME: release a lock this run and agent hold; never anyone else's
  local _rv_d="$RV_LOCKS/$1" _rv_o
  _rv_o="$(cat "$_rv_d/owner" 2> /dev/null)"
  case "$_rv_o" in
    "$RV_RUN $RV_AGENT "*) rm -r "$_rv_d" && echo "rv_unlock: released $1 at $(rv_now)" ;;
    *) echo "rv_unlock: $1 is not held by $RV_RUN $RV_AGENT (owner: ${_rv_o:-none})" >&2; return 1 ;;
  esac
}

rv_end_children() {  # rv_end_children: for a script's EXIT trap: stop what the script still runs, waiting up to 15 s
  local _rv_i=0
  pkill -P $$ 2> /dev/null
  while pgrep -P $$ > /dev/null && [ "$_rv_i" -lt 75 ]; do
    sleep 0.2
    _rv_i=$((_rv_i + 1))
  done
}

# What created.txt records beside Docker objects (a cluster, an ssh tunnel, a lab machine) is only
# listed: the script that made it, or its owner, takes it down (setup.md, Cleanup).
rv_cleanup() {  # rv_cleanup [--do]: list, or with --do remove, what created.txt records and a phone left up
  local _rv_kind _rv_name
  for _rv_kind in container network volume image; do
    awk -v k="$_rv_kind" '$1 == k {print $2}' "$RV_CREATED" | while read -r _rv_name; do
      if ! docker "$_rv_kind" inspect "$_rv_name" > /dev/null 2>&1; then
        echo "gone     $_rv_kind $_rv_name"
      elif [ "${1:-}" != --do ]; then
        echo "present  $_rv_kind $_rv_name"
      else
        case "$_rv_kind" in
          container) docker rm -f -v "$_rv_name" > /dev/null ;;
          network) docker network rm "$_rv_name" > /dev/null ;;
          volume) docker volume rm "$_rv_name" > /dev/null ;;
          image) docker image rm "$_rv_name" > /dev/null ;;
        esac && echo "removed  $_rv_kind $_rv_name" || echo "FAILED   $_rv_kind $_rv_name"
      fi
    done
  done
  awk 'NF && $1 !~ /^(container|network|volume|image)$/' "$RV_CREATED" | while read -r _rv_kind _rv_name; do
    if [ "$_rv_kind" = tunnel ] && [ ! -S "$_rv_name" ]; then
      echo "gone     $_rv_kind $_rv_name"
    else
      echo "by hand  $_rv_kind $_rv_name"
    fi
  done
  [ "${1:-}" = --do ] && set -- down || set -- list
  bash "$RV_BIN/phone.sh" "$1"
}

rv_selftest() {  # rv_selftest: print the run's parameters and check worktree, Docker, ports, LAN IP, images, locks and tools
  local _rv_bad=0 _rv_head _rv_off _rv_p _rv_ip _rv_t _rv_dv _rv_l
  echo "run=$RV_RUN agent=$RV_AGENT role=$RV_ROLE prefix=$RV_PREFIX host=$RV_HOST ports=$(rv_port 0)-$(rv_port "$RV_PORT_LAST")"
  echo "sha=$RV_SHA range=${RV_RANGE:-unset}"
  echo "wt=$RV_WT"
  echo "skill=$RV_SKILL"
  echo "home=$RV_HOME art=$RV_ART log=$RV_LOG"
  echo "image=$RV_IMAGE prev=$RV_PREV_TAG ($RV_PREV_IMAGE) older=${RV_OLDER_TAG:-none} (${RV_OLDER_IMAGE:-none}) long=${RV_LONG_TAG:-none} (${RV_LONG_IMAGE:-none})"
  echo "target=${RV_TARGET_VERSION:-none} traefik=${RV_TRAEFIK_IMAGE:-none}"
  echo "fixtures=$RV_FIXTURES locks=$RV_LOCKS lan=$RV_LAN_IP pass=set"
  if [ -n "${RV_OLDER_TAG:-}${RV_OLDER_IMAGE:-}" ] && { [ -z "${RV_OLDER_TAG:-}" ] || [ -z "${RV_OLDER_IMAGE:-}" ]; }; then
    echo "PROBLEM  RV_OLDER_TAG and RV_OLDER_IMAGE must be set together or both left blank"
    _rv_bad=$((_rv_bad + 1))
  fi
  _rv_head="$(git -C "$RV_WT" rev-parse HEAD 2> /dev/null)"
  case "$_rv_head" in
    "$RV_SHA"*) echo "ok       worktree HEAD $_rv_head" ;;
    *) echo "PROBLEM  worktree HEAD is '${_rv_head:-missing}', run.env says $RV_SHA"; _rv_bad=$((_rv_bad + 1)) ;;
  esac
  if [ -n "$(git -C "$RV_WT" status --porcelain 2> /dev/null)" ]; then
    echo "PROBLEM  worktree has changes (git status --porcelain is not empty)"
    _rv_bad=$((_rv_bad + 1))
  fi
  [ -d "$RV_SKILL/references" ] || { echo "PROBLEM  RV_SKILL has no references/: $RV_SKILL"; _rv_bad=$((_rv_bad + 1)); }
  if _rv_dv="$(docker version --format '{{.Server.Version}}' 2> /dev/null)"; then
    echo "ok       docker server $_rv_dv"
  else
    echo "PROBLEM  docker is not reachable"
    _rv_bad=$((_rv_bad + 1))
  fi
  _rv_ip="$(ipconfig getifaddr en0 2> /dev/null)"
  [ "$_rv_ip" = "$RV_LAN_IP" ] && echo "ok       LAN IP $_rv_ip" \
    || { echo "PROBLEM  LAN IP is '${_rv_ip:-none}', run.env says $RV_LAN_IP"; _rv_bad=$((_rv_bad + 1)); }
  case "$RV_LAN_IP" in
    "$RV_NET_RANGE".*)
      echo "PROBLEM  the LAN uses $RV_NET_RANGE.0.0/16, where rv_net puts its networks: set RV_NET_RANGE in run.env"
      _rv_bad=$((_rv_bad + 1))
      ;;
  esac
  _rv_off=0
  while [ "$_rv_off" -le "$RV_PORT_LAST" ]; do
    _rv_p="$(rv_port "$_rv_off")"
    _rv_l="$(lsof -nP -iTCP:"$_rv_p" -sTCP:LISTEN 2> /dev/null)"
    [ -z "$_rv_l" ] || echo "busy     port $_rv_p (offset $_rv_off): $(printf '%s\n' "$_rv_l" | awk 'NR == 2 {print $1, $2}')"
    _rv_off=$((_rv_off + 1))
  done
  # Every image key of run.env, so the setup scenarios' pulls are asked for once, before the run.
  env | sed -n -E 's/^R[VP]_([A-Z0-9_]+_)?IMAGE=(.+)$/\2/p' | sort -u | while read -r _rv_t; do
    docker image inspect "$_rv_t" > /dev/null 2>&1 && echo "ok       image $_rv_t" || echo "missing  image $_rv_t"
  done
  echo "locks:   $(/bin/ls "$RV_LOCKS" 2> /dev/null | tr '\n' ' ')"
  for _rv_t in git jq just uv docker curl lsof helm trivy playwright-cli xcrun axe; do
    command -v "$_rv_t" > /dev/null 2>&1 || echo "missing  tool $_rv_t"
  done
  echo "selftest: $_rv_bad problem(s)"
  [ "$_rv_bad" -eq 0 ]
}

builtin cd "$RV_WT" || {
  echo "rv.sh: $RV_WT is missing; restore it (setup.md)" >&2
  return 1
}
