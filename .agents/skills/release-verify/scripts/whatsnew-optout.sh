#!/usr/bin/env bash
# Full tier, whatsnew: What's new for someone who skipped a release, Don't show again, and the
# switch in Settings, under a URL base, in headless Chromium.
# Usage: RV_AGENT_ID=<caller's agent id> bash whatsnew-optout.sh VOLUME NETWORK   (about 1 minute)
#   VOLUME   a stopped Houndarr volume whose admin has RV_PASS; its last seen version and its
#            Don't show again setting are changed
#   NETWORK  the network with the mock its instances point at
# Runs $RV_IMAGE-preview (VERSION and CHANGELOG.md as the bump will write them) on offset 16 with
# HOUNDARR_URL_BASE=/houndarr.
# Pass: with the release before the previous one as the last seen, the window shows both newer
# releases with all their bullets, the older one folded; Don't show again closes it, is stored, and
# the next version stays quiet and counts as seen; the switch turns the window on again, and it opens
# (the control for the quiet load); with no last seen version stored, as on an older install with
# proxy sign-in, the running release shows alone.
# Last line: whatsnew-optout: PASS|FAIL|INCONCLUSIVE.
# Exit: 0 PASS, 1 FAIL, 2 usage, 3 INCONCLUSIVE (the preview or the browser did not start).

# shellcheck disable=SC2016  # the $names in the filters are jq's
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-whatsnew}" || exit 1

vol="${1:-}"
net="${2:-}"
[ -n "$vol" ] && [ -n "$net" ] && [ -n "$RV_TARGET_VERSION" ] || {
  echo "usage: bash whatsnew-optout.sh VOLUME NETWORK (with RV_TARGET_VERSION in run.env)" >&2
  exit 2
}
prev="${RV_PREV_TAG#v}"
older="$(sed -n 's/^## \[\([0-9.]*\)\].*/\1/p' "$RV_WT/CHANGELOG.md" | awk -v p="$prev" 'f {print; exit} $0 == p {f = 1}')"
bullets() {  # bullets HEADING: how many entries the block has in CHANGELOG.md
  awk -v h="## [$1]" 'index($0, h) == 1 {f = 1; next} f && (/^---/ || /^## \[/) {exit} f && /^- /' "$RV_WT/CHANGELOG.md" | grep -c .
}
both=$(($(bullets Unreleased) + $(bullets "$prev")))
c="$(rv_n wn-base)"
base=/houndarr
sess="$RV_SESSION-optout"
shots="$RV_ART/shots/whatsnew-optout"
code="$RV_TMP/whatsnew-optout.js"
raw="$RV_TMP/whatsnew-optout.out"
mkdir -p "$shots"
fails=0

browser() { (cd "$RV_PW" && playwright-cli -s="$sess" "$@"); }
unproven() {
  echo "whatsnew-optout: INCONCLUSIVE ($1)"
  exit 3
}
finish() {
  browser close > /dev/null 2>&1
  docker stop -t 30 "$c" > /dev/null 2>&1
  rm -f "$code" "$raw"
}
run() {  # run FILE STEP: one run-code call; its JSON goes to $out and to $RV_ART/logs
  (
    umask 077
    WN_PASS="$RV_PASS" jq -rn --arg step "$2" --arg shots "$shots" --arg version "$RV_TARGET_VERSION" \
      --arg base "$(rv_bhost preview 16)$base" '"P = " + ({step: $step, base: $base, shots: $shots,
        version: $version, pass: $ENV.WN_PASS} | tojson) + ","' > "$code"
    cat "$RV_BIN/$1" >> "$code"
  )
  browser --raw run-code --filename="$code" > "$raw" 2>&1
  rm -f "$code"
  out="$(jq -c 'if type == "string" then fromjson else . end' "$raw" 2> /dev/null)"
  case "$out" in
    '{'*) printf '%s\n' "$out" > "$RV_ART/logs/whatsnew-optout-$2.json" ;;
    *)
      WN_PASS="$RV_PASS" awk 'index($0, ENVIRON["WN_PASS"]) == 0' "$raw" | tail -8 | cut -c1-300
      [ "$fails" -eq 0 ] || { echo "whatsnew-optout: FAIL ($fails, and step $2 broke off)"; exit 1; }
      unproven "step $2 broke off"
      ;;
  esac
}
check() {  # check NAME FILTER JSON: PASS when the jq filter holds
  if jq -e --arg target "$RV_TARGET_VERSION" --arg prev "$prev" --arg older "$older" --argjson both "$both" \
    "$2" <<< "$3" > /dev/null; then
    echo "PASS  $1: $3"
  else
    echo "FAIL  $1: $3"
    fails=$((fails + 1))
  fi
}
stored() {  # stored: the two settings as one object
  rv_q "$c" "SELECT key, value FROM settings WHERE key IN ('changelog_last_seen_version', 'changelog_popups_disabled')" \
    | jq -c 'map({(.key): .value}) | add // {}'
}
seen_back() {
  rv_x "$c" "UPDATE settings SET value = '$prev' WHERE key = 'changelog_last_seen_version'" > /dev/null
}

[ -n "$older" ] || unproven "CHANGELOG.md names no release before $prev"
docker volume inspect "$vol" > /dev/null 2>&1 || unproven "no volume $vol"
rv_vx "$vol" "UPDATE settings SET value = '$older' WHERE key = 'changelog_last_seen_version'; DELETE FROM settings WHERE key = 'changelog_popups_disabled';" > /dev/null || unproven "the volume was not written"
rv_run "$c" --network "$net" -p "$(rv_port 16):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -e "HOUNDARR_URL_BASE=$base" -v "$vol:/data" "$RV_IMAGE-preview" > /dev/null || unproven "container"
trap finish EXIT
rv_wait "$c" 'Application startup complete' 120 || unproven "no startup"
check "last seen before the first visit" '.changelog_last_seen_version == $older' "$(stored)"
browser open > /dev/null 2>&1 || unproven "playwright-cli could not open a session"

run whatsnew-login.js login
check "both releases, all $both bullets" '.path == "/" and .opened and .subtitle == "Since v" + $older
  and .releases == [$target, $prev] and .li == $both' \
  "$(jq -c '{path, opened, subtitle, releases, li}' <<< "$out")"
run whatsnew-optout.js older
check "the older one unfolds" '.label == "Show older releases (1)" and .opened' "$out"
run whatsnew-optout.js disable
check "Don't show again closes the window" '.method == "POST" and .status == 204 and .open == [] and .slot == 1' "$out"
check "and is stored" '.changelog_last_seen_version == $target and .changelog_popups_disabled == "1"' "$(stored)"

seen_back
run whatsnew-optout.js load
check "the next version stays quiet" '.status == 200 and .open == [] and .slot == 1' "$out"
check "and counts as seen" '.changelog_last_seen_version == $target' "$(stored)"

run whatsnew-optout.js switch
check "the switch in Settings turns it on again" '(.before | not) and .status == 204 and .after' "$out"
seen_back
run whatsnew-optout.js load
check "control: then the same version opens the window" '.open == ["changelog-modal"] and .releases == [$target]' "$out"

rv_x "$c" "DELETE FROM settings WHERE key = 'changelog_last_seen_version'" > /dev/null
run whatsnew-optout.js load
check "no last seen version: the running release alone" \
  '.open == ["changelog-modal"] and .releases == [$target] and .subtitle == null' "$out"

docker stop -t 30 "$c" > /dev/null
rv_logs "$c" whatsnew-optout
errors="$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/whatsnew-optout.log")"
[ "$errors" = 0 ] || { echo "FAIL  error lines in $RV_ART/logs/whatsnew-optout.log: $errors"; fails=$((fails + 1)); }
echo "$(rv_exit "$c"), error lines x$errors, started x$(rv_count "$c" 'Application startup complete'); pictures: $shots"
[ "$fails" -eq 0 ] || { echo "whatsnew-optout: FAIL ($fails)"; exit 1; }
echo "whatsnew-optout: PASS"
