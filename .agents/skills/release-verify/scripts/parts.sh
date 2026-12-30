# shellcheck shell=bash disable=SC2154
# Shared by homepage.sh and real-apps.sh, for bash: one PASS or FAIL line per check and a last line.
# Source it after rv.sh, never execute it:
#   . "$RV_BIN/parts.sh" TITLE PART
# TITLE-PART: PASS|FAIL|NOT RUN is the last line a script prints. Defines:
#   say RESULT NAME [DETAIL]   one check; RESULT is 0 for a pass
#   finish | not_run WHY | setup_failed WHAT   the last line, and the exit code 0 or 1 | 3 | 1
#   need_images IMAGE...       NOT RUN when one is not local; nothing here pulls
#   ask SCRIPT WHAT...         run a Python script of this folder; a failing line fails the part
#   houndarr NAME ALIAS VOLUME IMAGE [docker run args]   one Houndarr on $net
#   started NAME               wait for its startup line, of this boot when rv_start began it
#   stop_clean NAME            it must stop by itself within 12 s, with exit code 0
#   remove KIND NAME...        what this run recorded and nothing else, for a lane's part down

title="$1"
part="$2"
failed=0
export PYTHONDONTWRITEBYTECODE=1

say() {
  if [ "$1" = 0 ]; then
    echo "PASS  $2${3:+: $3}"
  else
    echo "FAIL  $2${3:+: $3}"
    failed=1
  fi
}

finish() {
  if [ "$failed" = 0 ]; then
    echo "$title-$part: PASS"
  else
    echo "$title-$part: FAIL"
  fi
  exit "$failed"
}

not_run() {
  echo "$title-$part: NOT RUN ($1)"
  exit 3
}

setup_failed() {
  say 1 "setup" "$1"
  finish
}

need_images() {
  local image
  for image in "$@"; do
    docker image inspect "$image" > /dev/null 2>&1 \
      || not_run "image $image is not local; ask before pulling it"
  done
}

ask() {
  local script="$1" out="$RV_TMP/$title-ask" rc
  shift
  env -u VIRTUAL_ENV uv run --frozen --group e2e python "$RV_BIN/$script" "$@" > "$out" 2>&1
  rc=$?
  grep -v "^$title-$1: " "$out"
  [ "$rc" = 0 ] || failed=1
  return "$rc"
}

houndarr() {
  local name="$1" alias="$2" volume="$3" image="$4"
  shift 4
  rv_run "$name" --network "$net" --network-alias "$alias" -e TZ=UTC -v "$volume:/data" \
    "$@" "$image" > /dev/null
}

started() {
  local since=""
  [ ! -f "$RV_TMP/since-$1" ] || since="$(rv_since "$1")"
  rv_wait "$1" 'Application startup complete' 90 "$since" > /dev/null \
    || setup_failed "$1 did not start"
}

remove() {
  local kind="$1" name
  shift
  for name in "$@"; do
    docker "$kind" inspect "$name" > /dev/null 2>&1 || continue
    if ! grep -qxF "$kind $name" "$RV_CREATED"; then
      say 1 "$kind $name is this run's" "not in created.txt, left alone"
      continue
    fi
    case "$kind" in
      container) docker rm -f -v "$name" > /dev/null ;;
      *) docker "$kind" rm "$name" > /dev/null ;;
    esac || say 1 "$kind $name is removed"
  done
}

stop_clean() {
  local from took code
  from="$(date -u +%s)"
  docker stop -t 30 "$1" > /dev/null
  took=$(($(date -u +%s) - from))
  code="$(docker inspect -f '{{.State.ExitCode}}' "$1")"
  if [ "$code" = 0 ] && [ "$took" -le 12 ]; then
    say 0 "$1 stops by itself" "exit $code after ${took} s"
  else
    say 1 "$1 stops by itself" "exit $code after ${took} s"
  fi
}
