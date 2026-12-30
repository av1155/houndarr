#!/bin/sh
# Full tier, install-docker: the documented Docker installs, run on the host itself. POSIX sh, since
# it also runs under BusyBox (docker:dind, NAS systems). install-host.sh copies it to the host with
# the docs' own code blocks, e2e-pass.py, install-probe.py, rvdb.py, unraid-template.py and host.env,
# then calls it:
#   sh install-cases.sh CASE
# Cases: facts, registry, compose, run, nonroot, owners, root0, ids-1000-100, ids-taken, port,
#   spaces, backup, unraid, unraid-fields, unraid-proxy, unraid-old-net, clean
#   visit-up, visit-check, visit-down    around a reboot of the host
#   move-out, move-in                    the data folder leaves this host in move.tar; the next runs it
#   backup-podman                        the backup page's two other ways to call tar; needs sudo
#   stay-quick, stay-page, stay-check    Podman around a logout and a reboot
# host.env: E (docker or podman), IMG and PREV (the two images by name), FLOAT (the tag the docs
#   name), PULL (yes: the case `registry` started one that this host knows as ghcr.io, so the docs'
#   pull lines run as written and bring what `serve` put there; empty: an update moves the tag),
#   NAME, PORT, MOCK_PORT, ROOT (put before the docs' absolute paths; empty: exactly as written),
#   PRE (prefix of everything else), HALF (1: new installs only, for the control on an old release),
#   REGISTRY and NGINX (those two images by name; empty when the host lacks them)
# Every doc block runs as written: `sub` puts in this host's values and fails when the text it
# replaces is gone. Needs only the engine on the host; Python runs from the image under test.
# Prints PASS, FAIL, NOTE or NOT RUN lines, then "install-cases CASE: PASS|FAIL|NOT RUN". Exit: 0 PASS
# or NOT RUN, 1 FAIL.
# It refuses a host that already has a container called NAME, NAME-run or NAME-user, a Compose project
# called NAME, the image tag, a folder or a port of the docs, and removes its containers, networks and
# folders at the end of each case, also of one that is stopped. `clean` ends a case that still runs.
# shellcheck disable=SC1091,SC2329  # host.env comes with the files, and cases are called by name
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/host.env"
CASE="${1:-}"
W="$HERE/w"
DIR="$W/$CASE/houndarr" # Compose names the project after this folder, as for a reader
OUT="$HERE/out-$CASE"
MARK="rv.run=${PRE}inst" # the label of the visitors, which have no name
MOCK_NAME="${PRE}inst-mock"
TWO="${PRE}inst-two"
FRONT="${PRE}inst-front"
GHCR="${PRE}inst-ghcr"
NAME0="$NAME"
PORT0="$PORT"
FAILS=0
KIND=""
DATA=""
BEFORE_UP=""
AFTER_FIRST=""
KEEP=""
SKIP=""
QUIET=""
REPO="${FLOAT%:*}"

ok() { echo "PASS  $CASE: $*"; }
bad() { echo "FAIL  $CASE: $*"; FAILS=$((FAILS + 1)); }
note() { echo "NOTE  $CASE: $*"; }
not_run() { echo "NOT RUN  $CASE: $*"; SKIP=1; }
judge() { if [ "$2" = "$3" ]; then ok "$1: $3"; else bad "$1: $3 (want $2)"; fi; } # judge WHAT WANT GOT
now() { date +%s; }

finish() {
  code=$?
  if [ -z "$KEEP" ]; then
    down > /dev/null 2>&1
    # One at a time: Podman 4.9 stops at the first name that does not exist.
    for one in "$TWO" "$FRONT" "$MOCK_NAME"; do $E rm -f -v "$one" > /dev/null 2>&1; done
    [ ! -f "$HERE/net" ] || { $E network rm proxy > /dev/null 2>&1; rm -f "$HERE/net"; }
    wipe
    asroot "$HERE" rm -rf "$W/$CASE"
    rm -f "$HERE/ours"
  fi
  rm -f "$HERE/pid-$CASE"
  [ "$code" = 0 ] || [ "$FAILS" -gt 0 ] || FAILS=1
  if [ "$FAILS" -gt 0 ]; then
    echo "install-cases $CASE: FAIL ($FAILS)"
    exit 1
  fi
  echo "install-cases $CASE: $([ -n "$SKIP" ] && echo "NOT RUN" || echo PASS)"
}

# --- files -------------------------------------------------------------------------------------

asroot() { # asroot FOLDER COMMAND [ARGS]: as root on FOLDER; through a container when the login is not root
  top="$1" first="$2"
  shift 2
  if [ "$(id -u)" = 0 ] && [ "$E" = docker ]; then
    "$first" "$@"
  else
    $E run --rm -v "$top:$top" --entrypoint "$first" "$IMG" "$@"
  fi
}

sub() { # sub FILE OLD NEW: replace every OLD, letter by letter; fails when OLD is not there
  if ! grep -qF -- "$2" "$1"; then
    bad "the docs no longer say \"$2\" ($(basename "$1")): read the page and update this case"
    exit 1
  fi
  OLD="$2" NEW="$3" awk 'BEGIN { o = ENVIRON["OLD"]; n = ENVIRON["NEW"] }
    { line = $0; out = ""
      while ((i = index(line, o)) > 0) { out = out substr(line, 1, i - 1) n; line = substr(line, i + length(o)) }
      print out line }' "$1" > "$1.new" && mv "$1.new" "$1"
}

block() { # block NAME FILE: one code block of the docs as FILE in this case's folder
  mkdir -p "$DIR"
  cp "$HERE/blocks/$1" "$DIR/$2" || exit 1
}

compose_block() { # compose_block NAME: a documented compose file, with this host's name, port and image
  KIND=compose DATA="$DIR/data"
  block "$1" docker-compose.yml
  sub "$DIR/docker-compose.yml" "image: ghcr.io/av1155/houndarr:latest" "image: $FLOAT"
  sub "$DIR/docker-compose.yml" "container_name: houndarr" "container_name: $NAME"
  sub "$DIR/docker-compose.yml" '- "8877:8877"' "- \"$PORT:8877\""
  sub "$DIR/docker-compose.yml" "- ./data:/data" "- ./data:/data"
}

run_block() { # run_block NAME [FOLDER]: the documented docker run command, for FOLDER instead of /path/to/data
  KIND=run DATA="${2:-$ROOT/path/to/data}"
  block "$1" up.sh
  sub "$DIR/up.sh" "docker run -d" "$E run -d"
  sub "$DIR/up.sh" "--name houndarr " "--name $NAME "
  sub "$DIR/up.sh" "-p 8877:8877" "-p $PORT:8877"
  sub "$DIR/up.sh" "/path/to/data" "$DATA"
  sub "$DIR/up.sh" "ghcr.io/av1155/houndarr:latest" "$FLOAT"
  # Docker makes a missing folder itself; Podman refuses.
  [ "$E" = docker ] || BEFORE_UP="mkdir -p $DATA"
}

wipe() { # remove the data folder, and the documented folders above it once they are empty
  case "$DATA" in
    "") ;;
    "$DIR/data") asroot "$W" rm -rf "$DATA" ;;
    "$ROOT/path/to/data")
      [ -d "$ROOT/path" ] || return 0
      asroot "$ROOT/path" rm -rf "$ROOT/path/to"
      # Docker made it in a folder an ordinary login can't write; rmdir takes an empty folder only.
      rmdir "$ROOT/path" 2> /dev/null || $E run --rm -v "${ROOT:-/}:/host" --entrypoint rmdir "$IMG" /host/path 2> /dev/null || true
      ;;
    "$ROOT/mnt/user/appdata/houndarr")
      [ -d "$ROOT/mnt/user" ] || return 0
      asroot "$ROOT/mnt" rm -rf "$ROOT/mnt/user"
      ;;
  esac
}

# --- the container -----------------------------------------------------------------------------

serve() { # serve IMAGE [TAG]: what a pull of the docs' tag brings from now on
  $E tag "$1" "$REPO:${2:-${FLOAT##*:}}" || exit 1
  [ -n "$PULL" ] || return 0
  # The push names this host's own address, never ghcr.io, so nothing can leave the host.
  local_ref="127.0.0.1:$([ "$E" = docker ] && echo 443 || echo 5000)/${REPO#*/}:${2:-${FLOAT##*:}}"
  $E tag "$1" "$local_ref" || exit 1
  if [ "$E" = docker ]; then set -- "$local_ref"; else set -- --tls-verify=false "$local_ref"; fi
  if ! $E push "$@" > "$OUT.push" 2>&1; then bad "the push to this host's registry: $(tail -n 1 "$OUT.push")"; exit 1; fi
  $E image rm "$local_ref" > /dev/null
}

forget() { [ -z "$PULL" ] || $E image rm "$FLOAT" > /dev/null 2>&1; } # forget: a host that never had the image, so the first start pulls it

up() { # up: the documented command, from the case's folder
  [ -z "$BEFORE_UP" ] || $BEFORE_UP || { bad "$BEFORE_UP"; return 1; }
  if ! (cd "$DIR" && sh ./up.sh) > "$OUT.up" 2>&1; then
    bad "the documented command: $(tail -n 3 "$OUT.up" | tr '\n' ' ')"
    return 1
  fi
}

down() {
  [ -n "$KIND" ] || return 0
  if [ "$KIND" = compose ]; then
    [ ! -f "$DIR/docker-compose.yml" ] || (cd "$DIR" && $E compose down -t 30)
  fi
  $E rm -f -v "$NAME"
}

update() { # update: the page's Updating block for this kind of install, then the start command it asks for
  block "update-$KIND.sh" update.sh
  if [ "$KIND" = run ] && [ "$E" != docker ]; then sub "$DIR/update.sh" "docker " "$E "; fi
  if [ -z "$PULL" ]; then
    note "no registry here, so the page's pull line is left out and the tag moved"
    grep -v ' pull' "$DIR/update.sh" > "$DIR/update.new" && mv "$DIR/update.new" "$DIR/update.sh"
  fi
  if (cd "$DIR" && sh -e ./update.sh) > "$OUT.up" 2>&1; then
    ok "the page's update: $(grep -v '^$' "$DIR/update.sh" | tr '\n' ';')"
  else
    bad "the page's update: $(tail -n 3 "$OUT.up" | tr '\n' ' ')"
    return 1
  fi
  [ "$KIND" = compose ] || up
}

renew() { # renew: a change of settings. Compose replaces the container; a run command needs it gone first
  if [ "$KIND" = run ]; then
    $E stop "$NAME" > /dev/null && $E rm "$NAME" > /dev/null
  fi
  up
}

field() { $E inspect -f "$1" "$NAME" 2> /dev/null; } # field FORMAT

log() { $E logs "$NAME" 2>&1; }

checked() { # checked: the image's health check by hand, for Podman, which keeps one only from Docker's own image format
  said="$($E healthcheck run "$NAME" 2>&1)" && { state="running healthy"; return; }
  state="$(field '{{.State.Status}}'), health check: $said"
  case "$said" in *"no defined healthcheck"*)
    $E exec "$NAME" curl -fsS http://localhost:8877/api/health > /dev/null 2>&1 && state="running healthy" ;;
  esac
}

healthy() { # healthy: the image's own health check says so, within 120 s
  cap=120
  start="$(now)"
  while :; do
    if [ "$E" = docker ]; then state="$(field '{{.State.Status}} {{.State.Health.Status}}')"; else checked; fi
    case "$state" in
      "running healthy") ok "healthy after $(($(now) - start)) s"; return 0 ;;
      "running unhealthy" | restarting* | exited* | dead*) break ;;
    esac
    [ $(($(now) - start)) -lt "$cap" ] || break
    sleep 1
  done
  why="$([ -n "$QUIET" ] || log | grep -E 'ERROR|CRITICAL|Error:' | tail -n 2 | cut -c1-300 | tr '\n' ' ')"
  bad "not healthy after $(($(now) - start)) s: ${state:-no container}, exit $(field '{{.State.ExitCode}}'); $why"
  return 1
}

code_of() { # code_of IMAGE or running: a fingerprint of the code, the same on every engine and store
  sum='cat /app/CHANGELOG.md /app/VERSION /app/src/houndarr/app.py /app/src/houndarr/__main__.py | sha256sum'
  if [ "$1" = running ]; then $E exec "$NAME" sh -c "$sum"; else $E run --rm --entrypoint sh "$1" -c "$sum"; fi
}

runs() { # runs new|old: the container runs that image's code
  if [ "$1" = new ]; then want="$NEW_CODE"; else want="$OLD_CODE"; fi
  if [ "$(code_of running)" = "$want" ]; then ok "runs the $1 image"; else bad "does not run the $1 image"; fi
}

python_from_image() { # python_from_image NETWORK SCRIPT ARGS...: a visitor on NETWORK
  net="$1"
  shift
  $E run --rm --label "$MARK" --network "$net" --env-file "$HERE/pass.env" -v "$HERE:/rv:ro" --entrypoint python "$IMG" "$@"
}

e2e() { # e2e PHASE BASE [e2e-pass options]; NET=bridge comes from a container's address instead of the host's
  phase="$1" base="$2"
  shift 2
  python_from_image "${NET:-host}" /rv/e2e-pass.py "$base" --mock "$MOCK" --phase "$phase" "$@" > "$OUT.e2e" 2>&1
  code=$?
  grep -vE '^(PASS|e2e-pass)' "$OUT.e2e" | sed 's/^/        /'
  steps="$(grep -c '^PASS' "$OUT.e2e")"
  if [ "$code" = 0 ] && [ "$(tail -n 1 "$OUT.e2e")" = "e2e-pass: PASS" ]; then
    ok "used end to end ($phase), $steps steps, at $base ${*:+[$*]}"
  else
    bad "used end to end ($phase) at $base ${*:+[$*]}: $(tail -n 1 "$OUT.e2e" | cut -c1-300)"
    return 1
  fi
}

probe() { # probe NETWORK BASE VERB...: one line of install-probe.py
  net="$1"
  shift
  line="$(python_from_image "$net" /rv/install-probe.py "$@" 2>&1 | tail -n 1)"
  case "$line" in PASS*) ok "${line#PASS  }" ;; *) bad "${line#FAIL  }" ;; esac
}

ids() { # ids UID:GID: who the app's own process is
  $E exec "$NAME" sh -c 'cat /proc/1/status; tr "\0" " " < /proc/1/cmdline' > "$OUT.status" 2>&1
  # A container that shares its host's process list would show the host's first process instead.
  if ! tail -n 1 "$OUT.status" | grep -q -- '-m houndarr '; then
    bad "the container's first process is not Houndarr: $(tail -n 1 "$OUT.status" | cut -c1-120)"
    return
  fi
  got="$(awk '/^Uid:/ { u = $2 } /^Gid:/ { g = $2 } END { print u ":" g }' "$OUT.status")"
  judge "the process runs as" "$1" "$got"
}

owners() { # owners UID:GID: every file in the data folder, the ones the running app just made included
  $E exec "$NAME" find /data -exec stat -c '%u:%g %n' '{}' + > "$OUT.files" 2>&1
  total="$(grep -c . "$OUT.files")"
  wrong="$(awk -v w="$1" '$1 != w { print $2 " " $1 }' "$OUT.files" | tr '\n' ',')"
  if ! grep -q '/data/houndarr.db-wal$' "$OUT.files"; then
    bad "no database log in the data folder, so new files could not be checked: $(tr '\n' ' ' < "$OUT.files" | cut -c1-200)"
  elif [ -z "$wrong" ]; then
    ok "all $total files and folders belong to $1"
  else
    bad "files not owned by $1: $wrong"
  fi
}

again() { # again: a restart; the container must be up afterwards
  $E restart "$NAME" > "$OUT.restart" 2>&1 && return
  why="$(tail -n 2 "$OUT.restart" | tr '\n' ' ')"
  if [ "$E" = podman ] && grep -q 'Address already in use' "$OUT.restart" && podman_race; then
    note "podman restart: $why; a plain web server failed the same way in $raced of 20 restarts, so it is Podman's; podman start after it"
    sleep 2
    $E start "$NAME" > /dev/null && return
  fi
  bad "the restart failed: $why"
}

podman_race() { # podman_race: does a plain web server lose its port on a restart too? Counts in $raced
  raced=0 tried=0
  $E run -d --name "$TWO" -p "$((PORT + 1)):8000" --entrypoint python "$IMG" -m http.server > /dev/null || return 1
  while [ "$tried" -lt 20 ]; do
    $E restart -t 1 "$TWO" 2>&1 | grep -q 'Address already in use' && { raced=$((raced + 1)); $E start "$TWO" > /dev/null; }
    tried=$((tried + 1))
  done
  $E rm -f -v "$TWO" > /dev/null
  [ "$raced" -gt 0 ]
}

settled() { # settled: a quick stop with exit code 0, and a log without errors
  start="$(now)"
  $E stop "$NAME" > /dev/null 2>&1
  took=$(($(now) - start))
  exit_code="$(field '{{.State.ExitCode}}')"
  # Docker kills after 10 seconds, which gives 137.
  if [ "$exit_code" = 0 ] && [ "$took" -lt 10 ]; then ok "stops in $took s with exit code 0"; else bad "stop took $took s, exit code $exit_code"; fi
  log > "$OUT.log"
  errors="$(grep -cE '^(ERROR|CRITICAL):|^Traceback' "$OUT.log")"
  started="$(grep -cF 'Application startup complete' "$OUT.log")"
  if [ "$errors" = 0 ] && [ "$started" -ge 1 ]; then
    ok "no errors in the log ($started start(s))"
  else
    bad "$errors error line(s) in the log beside $started start(s): $(grep -E '^(ERROR|CRITICAL):' "$OUT.log" | head -n 2 | cut -c1-300 | tr '\n' ' ')"
  fi
}

refused() { # refused TEXT: the container must not come up; it exits 1 and says TEXT
  start="$(now)" code=""
  while [ $(($(now) - start)) -lt 30 ]; do
    code="$(field '{{.State.ExitCode}}')"
    [ "$code" != 0 ] && log | grep -qF -- "$1" && break
    sleep 1
  done
  if [ "$code" = 1 ] && log | grep -qF -- "$1"; then
    ok "refused with exit code 1: \"$1\""
  else
    bad "should have been refused with \"$1\": state $(field '{{.State.Status}}'), exit code $code, last line: $(log | tail -n 1 | cut -c1-200)"
  fi
}

flow() { # flow UID:GID: a new install, a restart and a stop; then the previous release, updated by the page
  serve "$IMG"
  forget
  up || return
  healthy || return
  runs new
  e2e first "$BASE"
  ids "$1"
  owners "$1"
  [ -z "$AFTER_FIRST" ] || $AFTER_FIRST
  again
  healthy
  e2e again "$BASE"
  owners "$1"
  settled
  [ -z "$HALF" ] || return
  down > /dev/null 2>&1
  wipe
  echo "      update from the previous release:"
  serve "$PREV"
  up || return
  healthy || return
  runs old
  e2e first "$BASE"
  serve "$IMG"
  [ -z "$PULL" ] || $E tag "$PREV" "$FLOAT" # this host still holds the old image under that tag
  if [ -n "$PULL" ] && [ "$KIND" = compose ]; then
    up
    if [ "$(code_of running)" = "$OLD_CODE" ]; then ok "control: the start command alone keeps the old image"; else bad "control: the start command alone brought the new image"; fi
  fi
  update || return
  healthy || return
  runs new
  e2e again "$BASE"
  ids "$1"
  owners "$1"
  settled
}

# --- before every case -------------------------------------------------------------------------

in_use() { KEEP=1; bad "$*"; exit 1; } # in_use WHY: refuse this host and leave everything on it alone

begin() { # begin [again]: addresses, fingerprints, the mock; refuses a host that is in use
  HOST_IP="$($E run --rm --network host --entrypoint python "$IMG" -c \
    'import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])')"
  [ -n "$HOST_IP" ] || { bad "no address found for this host"; exit 1; }
  BASE="http://$HOST_IP:$PORT"
  # The address a reader would type for an app on the same host. Podman gives its containers a name for it.
  if [ "$E" = docker ]; then MOCK="http://$HOST_IP:$MOCK_PORT/sonarr"; else MOCK="http://host.containers.internal:$MOCK_PORT/sonarr"; fi
  [ "${1:-}" != again ] || return 0
  # The other two names are spot's.
  for one in "$NAME" "$NAME-run" "$NAME-user"; do
    [ -z "$($E ps -aq --filter "name=^/?$one\$")" ] || in_use "a container called $one is already here; use a fresh machine"
  done
  # Compose finds a project's containers by this label, whatever they are called, and replaces them.
  [ -z "$($E ps -aq --filter "label=com.docker.compose.project=${DIR##*/}")" ] \
    || in_use "a Compose project called ${DIR##*/} is already here; use a fresh machine"
  if $E image inspect "$FLOAT" > /dev/null 2>&1 && [ ! -f "$HERE/tagged" ]; then
    in_use "the image $FLOAT is already here, so this machine may use it; use a fresh machine"
  fi
  for port in "$PORT" "$MOCK_PORT"; do
    if $E run --rm --network host --entrypoint python "$IMG" -c \
      'import socket, sys; sys.exit(socket.socket().connect_ex((sys.argv[1], int(sys.argv[2]))) != 0)' "$HOST_IP" "$port"; then
      in_use "port $port is in use here"
    fi
  done
  for folder in "$ROOT/path/to" "$ROOT/mnt/user"; do
    [ ! -e "$folder" ] || in_use "$folder already exists here"
  done
  : > "$HERE/ours"
  : > "$HERE/tagged"
  mkdir -p "$W/$CASE"
  NEW_CODE="$(code_of "$IMG")" OLD_CODE="$(code_of "$PREV")"
  if [ -z "$NEW_CODE" ] || [ "$NEW_CODE" = "$OLD_CODE" ]; then
    bad "the two images hold the same code, so an update proves nothing"
    exit 1
  fi
  $E run -d --name "$MOCK_NAME" --restart unless-stopped -p "$MOCK_PORT:9100" -v "$HERE/tests:/mock/tests:ro" \
    -w /mock -e PYTHONPATH=/mock --entrypoint python "$IMG" -m tests.mock_arr.server \
    --host 0.0.0.0 --port 9100 --items 200 --seed 42 > /dev/null || { bad "the mock did not start"; exit 1; }
}

bridge() { # bridge: the network the docs' proxy example trusts, and the app's address on it
  SUBNET="$($E network inspect bridge -f '{{(index .IPAM.Config 0).Subnet}}')"
  INSIDE="$(field '{{.NetworkSettings.Networks.bridge.IPAddress}}'):8877"
}

# --- cases -------------------------------------------------------------------------------------

pulls() { # pulls: the two pull lines of docker.md, against this host's registry
  for one in pull.sh pull-pinned.sh; do
    block "$one" "$one"
    tag="$(sed -n 's/^docker pull .*://p' "$DIR/$one")"
    if [ "$tag" = latest ]; then serve "$IMG"; else serve "$PREV" "$tag"; fi
    $E image rm "$REPO:$tag" > /dev/null
    if (cd "$DIR" && sh -e "./$one") > "$OUT.up" 2>&1; then ok "$(cat "$DIR/$one")"; else bad "$(cat "$DIR/$one"): $(tail -n 1 "$OUT.up")"; fi
  done
}

pinned() { # pinned: a version in place of latest; the page says to put the new one in the file
  echo "      a pinned version:"
  down > /dev/null 2>&1
  wipe
  compose_block compose.yml
  block compose.sh up.sh
  serve "$PREV" rv-old
  serve "$IMG" rv-new
  sub "$DIR/docker-compose.yml" "image: $FLOAT" "image: $REPO:rv-old"
  up && healthy && runs old && e2e first "$BASE" || return
  sub "$DIR/docker-compose.yml" "image: $REPO:rv-old" "image: $REPO:rv-new"
  update && healthy && runs new && e2e again "$BASE"
}

case_compose() {
  [ -z "$PULL" ] || pulls
  compose_block compose.yml
  block compose.sh up.sh
  flow 1000:1000
  [ -n "$HALF" ] || pinned
}

case_run() {
  run_block run.sh
  flow 1000:1000
}

dropped() { # with cap_drop ALL the process holds no capability and can get none
  caps="$(awk '/^Cap(Prm|Eff|Bnd):/ { print $2 }' "$OUT.status" | sort -u | tr '\n' ' ')"
  judge "capabilities" "0000000000000000 " "$caps"
}

case_nonroot() {
  compose_block nonroot.yml
  block nonroot.sh prepare-and-up.sh
  judge "the page's last command" "docker compose up -d" "$(tail -n 1 "$DIR/prepare-and-up.sh")"
  tail -n 1 "$DIR/prepare-and-up.sh" > "$DIR/up.sh"
  serve "$IMG"
  echo "      without the page's mkdir and chown, Docker makes ./data for root:"
  up
  refused "ERROR: /data is not writable by UID 1000."
  if log | grep -qF "chown -R 1000:1000"; then ok "the log says how to fix it"; else bad "the log does not say how to fix it"; fi
  down > /dev/null 2>&1
  wipe
  echo "      as the page says:"
  cp "$DIR/prepare-and-up.sh" "$DIR/up.sh"
  AFTER_FIRST=dropped
  flow 1000:1000
  down > /dev/null 2>&1
  wipe
  echo "      with PUID and PGID left in:"
  serve "$IMG"
  sub "$DIR/docker-compose.yml" "      - TZ=America/New_York" "      - TZ=America/New_York
      - PUID=99
      - PGID=100"
  up && healthy && {
    if log | grep -qF "PUID/PGID are set but will be ignored"; then ok "says it ignores PUID and PGID"; else bad "does not say it ignores PUID and PGID"; fi
    ids 1000:1000
    owners 1000:1000
  }
}

id_flow() { # id_flow UID GID: the docs' run command with other ids
  run_block run.sh
  sub "$DIR/up.sh" "-e PUID=1000" "-e PUID=$1"
  sub "$DIR/up.sh" "-e PGID=1000" "-e PGID=$2"
  flow "$1:$2"
}

warned() {
  if log | grep -qF "WARNING: Running as root (PUID=0)"; then ok "warns that it runs as root"; else bad "no warning about running as root"; fi
}

case_root0() {
  AFTER_FIRST=warned
  id_flow 0 0
}

case_ids_1000_100() { id_flow 1000 100; }

case_ids_taken() { # numbers the image's own user and group lists already hold
  # As a volume the engine makes: chown, the process and a file it writes, without starting the app.
  for pair in 1000:100 1000:1001 1000:65534 99:1000 100:101 33:33 1001:33 65534:65534; do
    got="$($E run --rm -e "PUID=${pair%:*}" -e "PGID=${pair#*:}" "$IMG" sh -c 'touch /data/x; echo "$(id -u):$(id -g) $(stat -c %u:%g /data /data/x | tr "\n" " ")"' 2>&1 | tail -n 1)"
    judge "PUID=${pair%:*} PGID=${pair#*:}, process, folder and file" "$pair $pair $pair " "$got"
  done
  serve "$IMG"
  for pair in 33:33 65534:65534; do
    echo "      an install in use, then PUID=${pair%:*} PGID=${pair#*:}:"
    run_block run.sh
    up && healthy && e2e first "$BASE" || return
    sub "$DIR/up.sh" "-e PUID=1000" "-e PUID=${pair%:*}"
    sub "$DIR/up.sh" "-e PGID=1000" "-e PGID=${pair#*:}"
    renew && healthy && ids "$pair" && owners "$pair" && e2e again "$BASE"
    down > /dev/null 2>&1
    wipe
  done
}

case_port() { # the image's health check follows HOUNDARR_PORT
  serve "$IMG"
  for value in 9000 ""; do
    run_block run.sh
    sub "$DIR/up.sh" "-p $PORT:8877" "-p $PORT:${value:-8877}"
    # The image's own command at a shorter interval: three failures then take seconds, not minutes.
    sub "$DIR/up.sh" "$E run -d" "$E run -d --health-interval 5s -e HOUNDARR_PORT=$value"
    echo "      HOUNDARR_PORT=$value:"
    up && healthy && probe host "$BASE" status /api/health 200
    down > /dev/null 2>&1
    wipe
  done
}

case_spaces() { # "- PUID= 1000" in a Compose list keeps its space
  serve "$IMG"
  compose_block compose.yml
  block compose.sh up.sh
  sub "$DIR/docker-compose.yml" "- PUID=1000" "- PUID= 99"
  sub "$DIR/docker-compose.yml" "- PGID=1000" "- PGID= 100
      - HOUNDARR_PORT= 9000"
  sub "$DIR/docker-compose.yml" "$PORT:8877" "$PORT:9000"
  # The image's own command at a shorter interval, as in the case port.
  sub "$DIR/docker-compose.yml" "restart: unless-stopped" "restart: unless-stopped
    healthcheck:
      interval: 5s"
  cp "$DIR/docker-compose.yml" "$DIR/spaces.yml"
  up && healthy || return
  judge "the container got" "HOUNDARR_PORT= 9000;PGID= 100;PUID= 99;" \
    "$(field '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^(PUID|PGID|HOUNDARR_PORT)=' | sort | tr '\n' ';')"
  e2e first "$BASE"
  ids 99:100
  owners 99:100
  settled

  echo "      control: a start script without its two lines for the space:"
  $E run --rm --entrypoint cat "$IMG" /entrypoint.sh > "$DIR/whole.sh"
  grep -vF "tr -d '[:space:]'" "$DIR/whole.sh" > "$DIR/entrypoint.sh"
  judge "lines left out" 2 "$(($(grep -c '' "$DIR/whole.sh") - $(grep -c '' "$DIR/entrypoint.sh")))"
  chmod 755 "$DIR/entrypoint.sh"
  sub "$DIR/docker-compose.yml" "- ./data:/data" "- ./data:/data
      - ./entrypoint.sh:/entrypoint.sh:ro"
  up
  refused "unable to find user  99"

  echo "      control: a health check that doesn't drop the space:"
  cp "$DIR/spaces.yml" "$DIR/docker-compose.yml"
  own="$($E image inspect -f '{{index .Config.Healthcheck.Test 1}}' "$IMG")"
  bare="$(printf '%s' "$own" | sed 's/[$](echo \([^)]*\))/\1/')"
  if [ "$own" = "$bare" ]; then bad "the image's health check has no echo to take out: $own"; return; fi
  sub "$DIR/docker-compose.yml" "interval: 5s" "interval: 5s
      test: '$(printf '%s' "$bare" | sed 's/\$/$$/g')'"
  up
  start="$(now)"
  while [ "$(field '{{.State.Health.Status}}')" = starting ] && [ $(($(now) - start)) -lt 90 ]; do sleep 1; done
  judge "its health" unhealthy "$(field '{{.State.Health.Status}}')"
  probe host "$BASE" status /api/health 200
}

owner_step() { # owner_step UID:GID WHAT: after a change of owner everything still works
  echo "      $2:"
  renew && healthy && {
    ids "$1"
    # As root it changes no owner: root reads and writes every file, and the next step takes them over.
    [ "$1" = 0:0 ] || owners "$1"
    e2e again "$BASE"
  }
}

case_owners() { # one data folder, handed from owner to owner
  compose_block compose.yml
  block compose.sh up.sh
  cp "$DIR/docker-compose.yml" "$DIR/default.yml"
  serve "$IMG"
  up && healthy && e2e first "$BASE" || return
  sub "$DIR/docker-compose.yml" "PUID=1000" "PUID=99"
  sub "$DIR/docker-compose.yml" "PGID=1000" "PGID=100"
  owner_step 99:100 "to PUID=99 and PGID=100"
  sub "$DIR/docker-compose.yml" "PUID=99" "PUID=0"
  sub "$DIR/docker-compose.yml" "PGID=100" "PGID=0"
  owner_step 0:0 "to PUID=0 and PGID=0"
  echo "      to user: \"1000:1000\", without the chown first:"
  compose_block nonroot.yml
  renew
  refused "ERROR: /data is not writable by UID 1000."
  asroot "$W/$CASE" chown -R 1000:1000 "$DATA"
  down > /dev/null 2>&1
  owner_step 1000:1000 "after chown -R, as the docs say"
  echo "      a master key that belongs to someone else:"
  $E stop "$NAME" > /dev/null
  asroot "$W/$CASE" chown 0:0 "$DATA/houndarr.masterkey"
  $E start "$NAME" > /dev/null
  refused "ERROR: /data/houndarr.masterkey exists but is not readable by UID 1000."
  asroot "$W/$CASE" chown 1000:1000 "$DATA/houndarr.masterkey"
  cp "$DIR/default.yml" "$DIR/docker-compose.yml"
  owner_step 1000:1000 "back to PUID=1000 and PGID=1000"
  settled
}

second() { # second FOLDER: a second container on FOLDER, one port up
  $E rm -f -v "$TWO" > /dev/null 2>&1
  cp "$DIR/up.sh" "$DIR/two.sh"
  sub "$DIR/two.sh" "--name $NAME " "--name $TWO "
  sub "$DIR/two.sh" "-p $PORT:8877" "-p $((PORT + 1)):8877"
  sub "$DIR/two.sh" "-v $DATA:/data" "-v $1:/data"
  sh "$DIR/two.sh" > /dev/null
}

whole() { # whole FOLDER: SQLite's own check of the database in FOLDER, and how many log rows it holds
  $E run --rm -v "$1:/data" --entrypoint python "$IMG" -c '
import sqlite3
try:
    con = sqlite3.connect("/data/houndarr.db")
    print(con.execute("PRAGMA integrity_check").fetchone()[0][:60], con.execute("SELECT COUNT(*) FROM search_log").fetchone()[0])
except sqlite3.Error as error:
    print(error)' 2>&1 | tail -n 1
}

case_backup() {
  if [ "$(id -u)" != 0 ]; then
    not_run "the documented tar needs root to read files of user 99; this login is not root"
    return
  fi
  APPDATA="$ROOT/mnt/user/appdata"
  run_block run.sh "$APPDATA/houndarr"
  sub "$DIR/up.sh" "-e PUID=1000" "-e PUID=99"
  sub "$DIR/up.sh" "-e PGID=1000" "-e PGID=100"
  block backup.sh backup.sh
  sub "$DIR/backup.sh" "-C /mnt/user/appdata houndarr" "-C $APPDATA houndarr"
  serve "$IMG"
  up && healthy && e2e first "$BASE" || return
  # Enough rows for a copy to lose some, few enough for e2e-pass.py to still find the searches.
  $E exec -u 99:100 "$NAME" python -c '
import sqlite3, time
con = sqlite3.connect("/data/houndarr.db", timeout=30)
row = ("info", "rv-backup" + "x" * 900, time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()))
con.executemany("INSERT INTO search_log (action, message, timestamp) VALUES (?, ?, ?)", [row] * 300)
con.commit()'
  if (cd "$DIR" && sh -e ./backup.sh) > "$OUT.tar" 2>&1; then ok "the documented backup"; else bad "the documented backup: $(tail -n 1 "$OUT.tar")"; fi
  archive="$(echo "$DIR"/houndarr-*.tar.gz)"
  tar tzf "$archive" > "$OUT.list" 2>&1
  # A database log in the archive says that Houndarr ran during the copy.
  judge "the archive holds" "houndarr/ houndarr/houndarr.db houndarr/houndarr.masterkey" "$(sort "$OUT.list" | tr '\n' ' ' | sed 's/ $//')"
  healthy

  echo "      restored to a second folder:"
  mkdir -p "$ROOT/mnt/user/two"
  tar xzf "$archive" -C "$ROOT/mnt/user/two"
  $E stop "$NAME" > /dev/null
  copy="$(whole "$ROOT/mnt/user/two/houndarr")" kept="$(whole "$APPDATA/houndarr")"
  if [ "${copy% *}" = ok ] && [ "${copy#* }" -gt 300 ] && [ "${copy#* }" -le "${kept#* }" ]; then ok "the copy is whole: ${copy#* } rows of the ${kept#* } there are now"; else bad "the copy says \"$copy\", the original \"$kept\""; fi
  mkdir "$ROOT/mnt/user/torn"
  dd if="$ROOT/mnt/user/two/houndarr/houndarr.db" of="$ROOT/mnt/user/torn/houndarr.db" bs=4096 count=20 2> /dev/null
  torn="$(whole "$ROOT/mnt/user/torn")"
  case "$torn" in "ok "*) bad "control: a copy cut short passes the same check" ;; *) ok "control: a copy cut short says \"$(echo "$torn" | cut -c1-60)\"" ;; esac
  second "$ROOT/mnt/user/two/houndarr"
  e2e again "http://$HOST_IP:$((PORT + 1))"

  echo "      control: a restore one folder too high must not look like a success:"
  second "$ROOT/mnt/user/two"
  if python_from_image host /rv/e2e-pass.py "http://$HOST_IP:$((PORT + 1))" --mock "$MOCK" --phase again > "$OUT.e2e" 2>&1; then
    bad "the pass after a restore says PASS on an empty install, so it proves nothing"
  else
    ok "the pass after a restore fails on an empty install"
  fi
  $E rm -f -v "$TWO" > /dev/null 2>&1

  echo "      restored to the original path, as the page says:"
  rm -rf "$APPDATA/houndarr"
  tar xzof "$archive" -C "$APPDATA"
  # What an archiver without ownership leaves behind; the page's step 3 is there for it.
  chown -R 0:0 "$APPDATA/houndarr"
  if grep -qF 'chown -R 99:100' "$HERE/blocks/backup.md"; then ok "the page names chown -R 99:100 for Unraid"; else bad "the page no longer names chown -R 99:100"; fi
  chown -R 99:100 "$APPDATA/houndarr"
  $E start "$NAME" > /dev/null
  healthy && e2e again "$BASE" && owners 99:100
  settled
}

packed() { # packed TAR: the page's backup with TAR in place of tar; which of the two files the archive holds goes to $names
  rm -f "$DIR"/houndarr-*.tar.gz
  block backup.sh backup.sh
  sub "$DIR/backup.sh" "docker " "$E "
  sub "$DIR/backup.sh" "-C /mnt/user/appdata houndarr" "-C $APPDATA houndarr"
  sub "$DIR/backup.sh" "tar czf" "$1 czf"
  # Line by line, as a terminal takes them: the start still runs when tar left something out.
  (cd "$DIR" && sh ./backup.sh) > "$OUT.tar" 2>&1
  archive="$(echo "$DIR"/houndarr-*.tar.gz)"
  # A database log beside them is no fault here: a stop that cuts off a write leaves one, and it belongs in the copy.
  names="$(tar tzf "$archive" 2>&1 | grep -xE 'houndarr/houndarr\.(db|masterkey)' | sort | tr '\n' ' ' | sed 's/ $//')"
  healthy
}

case_backup_podman() { # a folder that belongs to another user: podman unshare tar and sudo tar, to back up and to restore
  APPDATA="$ROOT/mnt/user/appdata"
  run_block run.sh "$APPDATA/houndarr"
  serve "$IMG"
  up && healthy && e2e first "$BASE" || return
  packed tar
  judge "control: plain tar leaves the key out, as the page says" houndarr/houndarr.db "$names"
  echo "        $(grep -m1 masterkey "$OUT.tar")"
  for one in "podman unshare tar" "sudo tar"; do
    if ! grep -qF "\`$one\`" "$HERE/blocks/backup.md"; then bad "the page no longer says $one"; return; fi
    echo "      $one:"
    packed "$one"
    judge "the archive holds" "houndarr/houndarr.db houndarr/houndarr.masterkey" "$names"
    $E stop "$NAME" > /dev/null
    asroot "$ROOT/mnt" rm -rf "$APPDATA/houndarr"
    if sh -c "$one xzf '$archive' -C '$APPDATA'" > "$OUT.tar" 2>&1; then ok "restored"; else bad "the restore: $(tail -n 1 "$OUT.tar")"; fi
    $E start "$NAME" > /dev/null
    healthy && e2e again "$BASE" && owners 1000:1000
  done
  settled
}

case_move_out() { # "Stop Houndarr and copy the whole data directory", on the old host
  run_block run.sh
  serve "$IMG"
  up && healthy && e2e first "$BASE" || return
  $E stop "$NAME" > /dev/null
  asroot "$(dirname "$DATA")" tar cf - -C "$(dirname "$DATA")" "$(basename "$DATA")" > "$HERE/move.tar"
  ok "$(tar tf "$HERE/move.tar" | grep -c .) names leave this host"
}

moved() { # moved: the account, the instance and the log came along, and the stored key opens. The old host's mock is gone, so no search
  e2e again "$BASE" --no-search
  got="$($E exec "$NAME" python -c '
import sqlite3
from pathlib import Path
from houndarr.crypto import decrypt
token = sqlite3.connect("file:/data/houndarr.db?mode=ro", uri=True).execute("SELECT encrypted_api_key FROM instances").fetchone()[0]
print(decrypt(token, Path("/data/houndarr.masterkey").read_bytes()) == "rv-sonarr-key")' 2>&1 | tail -n 1)"
  judge "the stored API key opens with the master key" True "$got"
  owners 1000:1000
  settled
  down > /dev/null 2>&1
}

case_move_in() { # the copy on the new host, unpacked by root, in both modes
  [ -s "$HERE/move.tar" ] || { not_run "no move.tar; the backup group of install-host.sh dind makes it"; return; }
  run_block run.sh
  serve "$IMG"
  mkdir -p "$(dirname "$DATA")" 2> /dev/null || asroot "${ROOT:-/}" mkdir -p "$(dirname "$DATA")"
  $E run --rm -i -v "$(dirname "$DATA"):/to" --entrypoint tar "$IMG" xf - --no-same-owner -C /to < "$HERE/move.tar"
  up && healthy && moved
  echo "      in the user: mode, where the page asks for the owner to be set:"
  asroot "$(dirname "$DATA")" chown -R 0:0 "$DATA"
  sub "$DIR/up.sh" "-e PUID=1000" "--user 1000:1000"
  up
  refused "ERROR: /data is not writable by UID 1000."
  down > /dev/null 2>&1
  asroot "$(dirname "$DATA")" chown -R 1000:1000 "$DATA"
  up && healthy && moved
}

# --- Unraid ------------------------------------------------------------------------------------

unraid_folder() { # Unraid makes a missing folder on Apply and gives it to nobody:users
  [ -d "$DATA" ] || {
    asroot "${ROOT:-}/mnt" mkdir -p "$DATA"
    asroot "${ROOT:-}/mnt" chown 99:100 "$DATA"
  }
}

unraid_command() { # unraid_command [options]: the command Unraid builds from the published template
  mkdir -p "$DIR"
  python_from_image none /rv/unraid-template.py command /rv/houndarr.xml --name "$NAME" --image "$FLOAT" \
    --field "Web UI Port=$PORT" --field "Data Directory=$DATA" "$@" > "$DIR/up.sh" 2> "$OUT.unraid" || {
    bad "no command from the template: $(tail -n 1 "$OUT.unraid")"
    exit 1
  }
}

unraid_begin() {
  if [ ! -f "$HERE/houndarr.xml" ]; then
    not_run "no published template here; run install-unraid.sh first"
    exit 0
  fi
  KIND=run DATA="$ROOT/mnt/user/appdata/houndarr" BEFORE_UP=unraid_folder
  mkdir -p "${ROOT:-}/mnt" 2> /dev/null
  unraid_command
}

zone_is() { # zone_is ZONE: the app's own zone. Unraid passes the server's zone first and the field after it
  user="$(awk '/^Uid:/ { print $2 }' "$OUT.status"):$(awk '/^Gid:/ { print $2 }' "$OUT.status")"
  judge "the app's time zone" "$1" "$($E exec -u "$user" "$NAME" sh -c 'tr "\0" "\n" < /proc/1/environ' | sed -n 's/^TZ=//p' | tr '\n' ' ' | sed 's/ $//')"
}

unraid_extras() {
  zone_is UTC
  judge "process limit and label" "2048 dockerman" "$(field '{{.HostConfig.PidsLimit}} {{index .Config.Labels "net.unraid.docker.managed"}}')"
}

case_unraid() {
  unraid_begin
  AFTER_FIRST=unraid_extras
  flow 99:100
}

apply() { # apply WHAT [options]: the owner edits fields and presses Apply
  echo "      $1:"
  shift
  unraid_command "$@"
  renew
}

secrets() { # secrets: a debug-level log is counted, never shown. No password, API key, master key or database value in it
  (umask 077 && { sed -n 's/^RV_PASS=//p' "$HERE/pass.env" | sed 'p; s/!/%21/g'; echo rv-sonarr-key; $E exec "$NAME" cat /data/houndarr.masterkey; echo; echo 'executing functools.partial('; } | grep . | sort -u > "$HERE/values")
  lines="$(log | grep -c '^DEBUG')" hits="$(log | grep -cF -f "$HERE/values")" planted="$(grep -cF -f "$HERE/values" "$HERE/values")"
  if [ "$lines" -gt 0 ] && [ "$hits" = 0 ] && [ "$planted" -ge 4 ] && grep -qxE '[A-Za-z0-9_-]{43}=' "$HERE/values"; then
    ok "none of $lines debug lines holds a secret; the same search finds all $planted planted ones"
  else
    bad "$hits of $lines debug lines hold a secret ($planted planted ones found)"
  fi
  rm -f "$HERE/values"
}

sql() { $E exec -i "$NAME" python - "$1" "$2" < "$HERE/rvdb.py"; } # sql x|q SQL

aged() { # aged DAYS...: one log row of each age; the app itself writes the newer ones
  for days in "$@"; do
    sql x "INSERT INTO search_log (action, message, timestamp) VALUES ('info', 'rv-aged-$days', strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-$days days'))" > /dev/null
  done
}

kept() { # kept "DAYS ...": exactly these aged rows are left
  left="$(sql q "SELECT message FROM search_log WHERE message LIKE 'rv-aged-%' ORDER BY id")" || { bad "the old log rows could not be read"; return; }
  judge "old log rows left (days)" "$1" "$(printf '%s\n' "$left" | sed -n 's/.*rv-aged-\([0-9]*\).*/\1/p' | tr '\n' ' ' | sed 's/ $//')"
}

case_unraid_fields() {
  unraid_begin
  serve "$IMG"
  up && healthy && e2e first "$BASE" || return
  bridge
  probe bridge "http://$INSIDE" rate shared
  aged 40 10

  apply "Log Retention Days 30 (the default)"
  healthy
  kept 10
  apply "Log Retention Days 7" --field "Log Retention Days=7"
  healthy
  kept ""
  aged 400
  apply "Log Retention Days 0" --field "Log Retention Days=0"
  healthy
  kept 400

  apply "URL Base /houndarr" --field "URL Base=/houndarr"
  healthy
  e2e again "$BASE/houndarr"
  probe host "$BASE" land / /houndarr/login

  apply "Secure Cookies true" --field "Secure Cookies=true"
  healthy
  e2e again "$BASE" --secure-cookies

  apply "Trusted Proxies $SUBNET" --field "Trusted Proxies=$SUBNET"
  healthy
  bridge
  e2e again "$BASE" --no-search
  probe bridge "http://$INSIDE" rate separate

  apply "Auth Mode proxy, nothing else" --field "Auth Mode=proxy"
  refused "Configuration error:"

  apply "proxy sign-in" --field "Auth Mode=proxy" --field "Auth Proxy Header=Remote-User" --field "Trusted Proxies=$SUBNET"
  healthy
  bridge
  NET=bridge
  e2e again "http://$INSIDE" --proxy-auth rv-visitor --header "Remote-User: rv-visitor"
  NET=host
  probe bridge "http://$INSIDE" status / 401
  probe host "$BASE" status / 403 --header "Remote-User: rv-visitor"

  apply "Timezone Europe/London, and the two variables the template leaves out" --field "Timezone=Europe/London" \
    --var HOUNDARR_COOKIE_SAMESITE=strict --var HOUNDARR_LOG_LEVEL=debug
  QUIET=1
  healthy
  ids 99:100
  zone_is Europe/London
  probe host "$BASE" cookie samesite=strict
  e2e again "$BASE"
  secrets

  apply "Web UI Port $((PORT + 1))" --field "Web UI Port=$((PORT + 1))"
  QUIET=""
  healthy
  e2e again "http://$HOST_IP:$((PORT + 1))" --no-search
  closed "$BASE"

  apply "PUID 1001 and PGID 1002" --field PUID=1001 --field PGID=1002
  healthy
  ids 1001:1002
  owners 1001:1002
  e2e again "$BASE" --no-search

  apply "Data Directory, an empty folder" --field "Data Directory=$DATA-two"
  healthy
  probe host "$BASE" land / /setup
  $E stop "$NAME" > /dev/null
  asroot "$ROOT/mnt" sh -c 'rm -rf "$1-two" && cp -a "$1" "$1-two"' sh "$DATA"
  apply "Data Directory, the folder copied first" --field "Data Directory=$DATA-two"
  healthy
  e2e again "$BASE" --no-search

  apply "every field back to its default"
  healthy
  e2e again "$BASE"
  owners 99:100
  settled
}

closed() { # closed BASE: nothing answers there
  code="$($E run --rm --network host --entrypoint curl "$IMG" -s -m 5 -o /dev/null -w '%{http_code}' "$1/api/health")"
  judge "nothing answers at $1" 000 "$code"
}

front() { # front TARGET [HEADER VALUE]: the proxy container, at the address the page gives it once $FIXED is set, forwarding to TARGET
  $E rm -f -v "$FRONT" > /dev/null 2>&1
  # shellcheck disable=SC2016  # Nginx's own variables
  printf 'server { listen 80; location / { proxy_pass http://%s; proxy_set_header Host $host; proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;%s } }\n' \
    "$1" "${2:+ proxy_set_header $2 $3;}" > "$W/$CASE/front.conf"
  chmod 644 "$W/$CASE/front.conf"
  $E run -d --name "$FRONT" --network proxy ${FIXED:+--ip "$FIXED"} -p 80:80 -v "$W/$CASE/front.conf:/etc/nginx/conf.d/default.conf:ro" "$NGINX" > /dev/null || bad "the proxy container did not start"
}

tries() { # tries LAST_NUMBER WHAT ANSWERS [--header H]: wrong sign-ins through the proxy from an address of the proxy's network
  last="$1" what="$2"
  shift 2
  line="$($E run --rm --label "$MARK" --network proxy --ip "${FIXED%.*}.$last" --env-file "$HERE/pass.env" -v "$HERE:/rv:ro" --entrypoint python "$IMG" \
    /rv/install-probe.py "http://$FIXED" tries "$@" 2>&1 | tail -n 1)"
  case "$line" in PASS*) ok "$what: ${line#PASS  }" ;; *) bad "$what: ${line#FAIL  }" ;; esac
}

proxy_begin() { # proxy_begin: what the cases with a proxy need
  if ! $E image inspect "${NGINX:-none}" > /dev/null 2>&1; then not_run "no Nginx image here (RV_NGINX_IMAGE)"; return 1; fi
  FIXED=""
  unraid_begin
  serve "$IMG"
}

page_line() { # page_line FILE: one of the page's network commands; its last line goes to $said
  block "$1" net.sh
  (cd "$DIR" && sh -e ./net.sh) > "$OUT.up" 2>&1
  code=$?
  said="$(cat "$DIR/net.sh"): $(tail -n 1 "$OUT.up" | cut -c1-200)"
  return "$code"
}

page_net() { # page_net: the page's network, and the address it gives the proxy
  FIXED="$(cat "$HERE/blocks/unraid-ip")"
  if page_line unraid-net.sh; then : > "$HERE/net"; ok "the page's network: ${said%%:*}"; else bad "the page's network: $said"; return 1; fi
}

case_unraid_old_net() { # the page's words for a network called proxy that is already there, without a range
  proxy_begin || return
  # This case removes the network, so on a lent machine it must be its own.
  if ! $E network create proxy > "$OUT.up" 2>&1; then not_run "no network of its own: $(tail -n 1 "$OUT.up")"; return; fi
  : > "$HERE/net"
  unraid_command --network proxy
  up && healthy || return
  front "$NAME:8877"
  sleep 1
  e2e first "http://$HOST_IP:80"
  echo "      control: the page's setup without its words for this network:"
  page_line unraid-net.sh
  case "$said" in *"already exists"*) ok "$said" ;; *) bad "should have been refused: $said" ;; esac
  $E run --rm --network proxy --ip "$(cat "$HERE/blocks/unraid-ip")" --entrypoint true "$IMG" > "$OUT.up" 2>&1
  said="$(grep -m1 'user configured subnets' "$OUT.up" | cut -c1-200)"
  if [ -n "$said" ]; then ok "the fixed address: $said"; else bad "the fixed address should have been refused: $(head -n 1 "$OUT.up")"; fi
  echo "      by the page's words:"
  $E stop "$FRONT" "$NAME" > /dev/null
  if page_line unraid-net-rm.sh; then ok "${said%%:*}"; else bad "$said"; return; fi
  page_net || return
  $E start "$NAME" > "$OUT.up" 2>&1
  said="$(grep -m1 'network .* not found' "$OUT.up" | cut -c1-200)"
  if [ -n "$said" ]; then ok "a plain start fails, as the page says: $said"; else bad "a plain start should fail, the page says: $(head -n 1 "$OUT.up")"; fi
  unraid_command --network proxy --field "Trusted Proxies=$FIXED"
  renew && healthy || return
  front "$NAME:8877"
  sleep 1
  e2e again "http://$HOST_IP:80"
  tries 11 "one visitor" "401 401 401 401 401 429"
  tries 12 "another visitor" 401
  settled
}

case_unraid_proxy() { # the page's steps under Trusted Proxies and Auth Mode, with Nginx as the proxy
  proxy_begin && page_net || return
  unraid_command --network proxy --field "Trusted Proxies=$FIXED"
  up && healthy || return
  front "$NAME:8877"
  sleep 1
  e2e first "http://$HOST_IP:80"
  tries 11 "one visitor" "401 401 401 401 401 429"
  tries 11 "with a made-up X-Forwarded-For" 429 --header "X-Forwarded-For: 203.0.113.9"
  tries 12 "another visitor" 401
  echo "      control: the proxy forwards to the server's address, which the page warns about:"
  $E restart "$NAME" > /dev/null
  healthy
  front "$HOST_IP:$PORT"
  sleep 1
  tries 11 "one visitor" "401 401 401 401 401 429"
  tries 12 "then another one is locked out too" 429
  echo "      Auth Mode proxy, the Web UI Port field removed:"
  unraid_command --network proxy --field "Trusted Proxies=$FIXED" --field "Auth Mode=proxy" --field "Auth Proxy Header=Remote-User" --without "Web UI Port"
  renew && healthy || return
  front "$NAME:8877" Remote-User rv-visitor
  sleep 1
  e2e again "http://$HOST_IP:80" --proxy-auth rv-visitor
  closed "$BASE"
  probe proxy "http://$NAME:8877" status / 403 --header "Remote-User: rv-visitor"
  settled
}

# --- a reboot of the host, and Podman around a logout -------------------------------------------

spot() { # spot KIND: one of three installs that share this host, each with its own name, port and folder
  case "$1" in
    compose) NAME="$NAME0" PORT="$PORT0" KIND=compose ;;
    run) NAME="$NAME0-run" PORT=$((PORT0 + 1)) KIND=run ;;
    nonroot) NAME="$NAME0-user" PORT=$((PORT0 + 2)) KIND=compose ;;
  esac
  DIR="$W/visit/$1/$NAME" BASE="http://$HOST_IP:$PORT"
}

case_visit_up() {
  KEEP=1
  serve "$IMG"
  for one in compose run nonroot; do
    spot "$one"
    echo "      $one, as $NAME on port $PORT:"
    case "$one" in
      compose) compose_block compose.yml && block compose.sh up.sh ;;
      run) run_block run.sh "$DIR/data" ;;
      nonroot) compose_block nonroot.yml && block nonroot.sh up.sh ;;
    esac
    up && healthy && e2e first "$BASE"
    field '{{.State.StartedAt}}' > "$HERE/started-$one"
  done
  echo "address: http://$HOST_IP:$PORT0"
}

case_visit_check() {
  KEEP=1
  for one in compose run nonroot; do
    spot "$one"
    echo "      $one:"
    healthy
    if [ "$(field '{{.State.StartedAt}}')" != "$(cat "$HERE/started-$one")" ]; then ok "came back by itself after the reboot"; else bad "the container never restarted, so nothing was tested"; fi
    e2e again "$BASE"
  done
}

case_visit_down() {
  for one in compose run nonroot; do
    spot "$one"
    echo "      $one:"
    settled
    down > /dev/null 2>&1
  done
  KIND=""
  asroot "$HERE" rm -rf "$W/visit"
}

case_stay_quick() { # the Quick Start's command, left running when the user logs out
  run_block run.sh
  serve "$IMG"
  up && healthy && e2e first "$BASE"
  KEEP=1
}

case_stay_page() { # the page's Podman section: another restart policy and two commands
  KEEP=1
  run_block run.sh
  sub "$DIR/up.sh" "--restart unless-stopped" "--restart always"
  $E rm -f "$NAME" > /dev/null
  $E start "$MOCK_NAME" > /dev/null
  up && healthy && e2e again "$BASE"
  block podman.sh podman.sh
  if sh -e "$DIR/podman.sh" > "$OUT.up" 2>&1; then ok "$(tr '\n' ';' < "$DIR/podman.sh")"; else bad "the page's commands: $(tail -n 1 "$OUT.up")"; fi
  judge "the user stays, and the unit starts with him" "yes enabled" \
    "$(loginctl show-user "$(id -un)" -p Linger --value) $(systemctl --user is-enabled podman-restart.service 2>&1 | tail -n 1)"
}

case_stay_check() {
  KIND=run DATA="$ROOT/path/to/data"
  $E start "$MOCK_NAME" > /dev/null 2>&1
  healthy && e2e again "$BASE"
  settled
}

case_registry() { # a registry this host alone knows as ghcr.io, so the docs' pull lines run as written
  KEEP=1
  if [ "$E" = docker ]; then
    mkdir -p /etc/docker/certs.d/ghcr.io && cp "$HERE/ghcr.crt" /etc/docker/certs.d/ghcr.io/ca.crt && echo "127.0.0.1 ghcr.io" >> /etc/hosts
    $E run -d --name "$GHCR" --network host -v "$HERE:/rv:ro" -e REGISTRY_HTTP_ADDR=127.0.0.1:443 \
      -e REGISTRY_HTTP_TLS_CERTIFICATE=/rv/ghcr.crt -e REGISTRY_HTTP_TLS_KEY=/rv/ghcr.key "$REGISTRY" > /dev/null
    at=https://127.0.0.1
  else
    mkdir -p ~/.config/containers/registries.conf.d
    printf '[[registry]]\nprefix = "ghcr.io"\nlocation = "127.0.0.1:5000"\ninsecure = true\n' > ~/.config/containers/registries.conf.d/rv.conf
    $E run -d --name "$GHCR" --restart always -p 127.0.0.1:5000:5000 "$REGISTRY" > /dev/null
    at=http://127.0.0.1:5000
  fi
  code=000 start="$(now)"
  while [ "$code" != 200 ] && [ $(($(now) - start)) -lt 30 ]; do
    code="$($E run --rm --network host --entrypoint curl "$IMG" -sk -m 5 -o /dev/null -w '%{http_code}' "$at/v2/")"
  done
  judge "this host's registry answers for ghcr.io" 200 "$code"
}

case_facts() {
  KEEP=1
  echo "system: $(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2> /dev/null | tr -d '"'), kernel $(uname -r) $(uname -m), login uid $(id -u)"
  if [ "$E" = docker ]; then
    $E info --format 'engine: Docker {{.ServerVersion}}, storage {{.Driver}}, cgroup v{{.CgroupVersion}}, {{.NCPU}} CPUs, {{.SecurityOptions}}'
    $E compose version || bad "docker compose is missing"
  else
    $E info --format 'engine: Podman {{.Version.Version}}, rootless {{.Host.Security.Rootless}}, storage {{.Store.GraphDriverName}}, cgroup {{.Host.CgroupsVersion}}'
    judge "rootless" true "$($E info --format '{{.Host.Security.Rootless}}')"
  fi
  $E image inspect "$IMG" "$PREV" > /dev/null 2>&1 || bad "an image is missing: $IMG or $PREV"
}

runs_here() { grep -q install-cases.sh "/proc/${1:-none}/cmdline" 2> /dev/null; } # runs_here PID: it is a case, and no other program with that number

halt() { # halt: end a case that still runs, as one does when the connection it was called over is gone
  for one in "$HERE"/pid-*; do
    pid="$(cat "$one" 2> /dev/null)"
    if [ "$pid" = $$ ] || ! runs_here "$pid"; then continue; fi
    # A login gives each command a process group of its own; the case ends once its command has.
    group="$(awk '{ print $5 }' "/proc/$pid/stat")"
    kill -TERM "-$group"
    end=$(($(now) + 90))
    while runs_here "$pid" && [ "$(now)" -lt "$end" ]; do
      # A visitor ignores the signal its client passes on.
      for visitor in $($E ps -aq --filter "label=$MARK"); do $E rm -f "$visitor" > /dev/null 2>&1; done
      sleep 1
    done
    kill -KILL "-$group" 2> /dev/null
  done
}

case_clean() { # everything this script made on the host, except its own folder
  # First, so that a signal in the middle doesn't make finish remove a container by its name alone.
  KEEP=1
  KIND=run
  halt
  for one in "$HERE"/w/*/houndarr/docker-compose.yml "$W"/visit/*/*/docker-compose.yml; do
    [ ! -f "$one" ] || (cd "$(dirname "$one")" && $E compose down -t 5) > /dev/null 2>&1
  done
  # Only after begin found the names and the folders free does a case leave anything under them.
  if [ -f "$HERE/ours" ]; then
    for one in "$NAME" "$NAME-run" "$NAME-user"; do $E rm -f -v "$one" > /dev/null 2>&1; done
    for DATA in "$ROOT/path/to/data" "$ROOT/mnt/user/appdata/houndarr"; do wipe; done
  fi
  for one in "$TWO" "$FRONT" "$MOCK_NAME"; do $E rm -f -v "$one" > /dev/null 2>&1; done
  [ ! -f "$HERE/net" ] || $E network rm proxy > /dev/null 2>&1
  [ ! -f "$HERE/tagged" ] || $E image rm "$FLOAT" "$REPO:rv-old" "$REPO:rv-new" > /dev/null 2>&1
  [ ! -d "$W" ] || asroot "$HERE" rm -rf "$W"
  KIND=""
}

trap finish EXIT
trap 'exit 130' HUP INT PIPE TERM # PIPE: nobody reads the output any more
echo $$ > "$HERE/pid-$CASE"
case "$CASE" in
  facts | registry | clean) "case_$CASE" ;;
  visit-check | visit-down | stay-page | stay-check)
    begin again
    "case_$(echo "$CASE" | tr - _)"
    ;;
  compose | run | nonroot | owners | root0 | ids-1000-100 | ids-taken | port | spaces | backup | backup-podman \
    | move-out | move-in | unraid | unraid-fields | unraid-proxy | unraid-old-net | visit-up | stay-quick)
    begin
    "case_$(echo "$CASE" | tr - _)"
    ;;
  *)
    KEEP=1
    echo "install-cases: unknown case '$CASE'; the header lists them" >&2
    exit 1
    ;;
esac
exit 0
