#!/usr/bin/env bash
# Full tier (engine): how long does each series wait for its first upgrade search, on the image
# under test and on the previous release? engine-turns.py runs in both images, without a server.
# Usage: RV_AGENT_ID=engine bash engine-turns.sh [CASE ...]     default: every case
#   Cases: even uneven odd whisparr seasons batch2 batch5 airing tags tags-whisparr random after
#   uneven has series of 1 to 120 episodes, odd a number of series the group size doesn't divide,
#   seasons and batch2 several seasons a series searched by season, airing a series whose new
#   episodes the missing pass finds, tags a filter that lets only the last 5 of 50 series through.
#   after starts both images from a database the previous release worked on for 1,200 cycles.
# The control is v1.14.0, which keeps some series waiting: the case control must fail on it.
# RV_CONTROL_IMAGE changes it. It has to be local; the script pulls nothing.
# Run it in the background: about 2 minutes, more than a foreground call allows on a busy machine.
# The JSON of each run lands in $RV_ART/logs/engine-turns/, with the verdicts in verdicts.txt.
# Exit: 0 every case PASS and the control FAIL, 1 a case FAIL, 2 bad usage or a run that broke,
# 4 INCONCLUSIVE (no control image, or the control passed).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-turns}" || exit 1

control="${RV_CONTROL_IMAGE:-ghcr.io/av1155/houndarr:v1.14.0}"
out="$RV_ART/logs/engine-turns"
mkdir -p "$out"
work="$(mktemp -d "$RV_TMP/engine-turns.XXXXXX")" || exit 2
trap 'rm -rf "$work"' EXIT

args_of() {
  case "$1" in
    even) echo --library 105x30 ;;
    uneven) echo --library uneven:100:7 ;;
    odd) echo --library 97x30 ;;
    whisparr) echo --app whisparr_v2 --library uneven:20:3 ;;
    seasons) echo --library uneven:105:7 --season-length 10 ;;
    batch2) echo --library uneven:105:7 --season-length 10 --batch 2 ;;
    batch5) echo --library 97x30 --batch 5 ;;
    airing) echo --library 60x30 --airing 3 ;;
    tags) echo --library 50x10 --allow-last 5 ;;
    tags-whisparr) echo --app whisparr_v2 --library 50x10 --allow-last 5 ;;
    random) echo --library 97x30 --order random ;;
    after) echo --library 105x30 --state /state ;;
    control) echo --library 20x30 ;;
    *) return 1 ;;
  esac
}

simulate() {  # simulate SIDE IMAGE CASE STATE_DIR [flags]: one run; its JSON goes to $out
  local side="$1" image="$2" name="$3" state="$4" ctr
  shift 4
  ctr="$(rv_n "turns-$name-$side-$$")"
  rv_track container "$ctr"
  mkdir -p "$state"
  # shellcheck disable=SC2046
  docker run --rm --name "$ctr" -v "$RV_WT/tests:/mock/tests:ro" -v "$RV_BIN:/rv:ro" \
    -v "$state:/state" -e PYTHONPATH=/mock:/app/src --entrypoint python "$image" \
    /rv/engine-turns.py run --label "$side" $(args_of "$name") "$@" \
    > "$out/$name-$side.json" 2> "$out/$name-$side.err" && rm -f "$out/$name-$side.err"
}

judge() { "$RV_WT/.venv/bin/python" "$RV_BIN/engine-turns.py" judge "$@"; }

[ "$#" -gt 0 ] || set -- even uneven odd whisparr seasons batch2 batch5 airing tags tags-whisparr random after
for name in "$@"; do
  args_of "$name" > /dev/null || { echo "engine-turns: no case $name; see the header" >&2; exit 2; }
done

run_cases() {
  local name side broken=0 failed=0 rc
  for name in "$@"; do
    if [ "$name" = after ]; then
      simulate old "$RV_PREV_IMAGE" after "$work/before" --hours 600 --full || broken=1
      cp -R "$work/before" "$work/after-new"
      cp -R "$work/before" "$work/after-old"
    fi
    simulate new "$RV_IMAGE" "$name" "$work/$name-new" &
    simulate old "$RV_PREV_IMAGE" "$name" "$work/$name-old" &
    wait
    for side in new old; do
      [ ! -f "$out/$name-$side.err" ] || { echo "$name, $side: broke, see $out/$name-$side.err"; broken=1; }
    done
    echo "== $name"
    judge "$out/$name-new.json" "$out/$name-old.json"
    rc=$?
    [ "$rc" -ne 1 ] || failed=1
    [ "$rc" -le 1 ] || broken=1
  done
  [ "$broken" = 0 ] || return 2
  [ "$failed" = 0 ] || return 1
  echo "== control on $control, which must fail"
  if ! docker image inspect "$control" > /dev/null 2>&1; then
    echo "engine-turns: INCONCLUSIVE, $control is not local"
    return 4
  fi
  simulate control "$control" control "$work/control" || return 2
  judge "$out/control-control.json"
  rc=$?
  [ "$rc" = 1 ] || { echo "engine-turns: INCONCLUSIVE, the control did not fail"; return 4; }
  echo "engine-turns: every case PASS, the control FAIL as it must"
}

run_cases "$@" 2>&1 | tee "$out/verdicts.txt"
exit "${PIPESTATUS[0]}"
