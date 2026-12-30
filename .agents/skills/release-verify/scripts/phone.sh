#!/usr/bin/env bash
# Full tier: one throwaway simulated iPhone for the phone scenario, driven by the AXe CLI.
# Usage: bash phone.sh up [DEVICE [IOS]]   create and boot it, on-screen keyboard on (about 1 minute,
#                                          up to 8 on a busy Mac: start it with run_in_background)
#        bash phone.sh down                delete it and release the simulator lock
#        bash phone.sh list                name this run's phone, if there is one
#   DEVICE defaults to "iPhone SE (3rd generation)", the smallest screen; IOS to the newest runtime.
# up prints the UDID on its last line and keeps it in $RV_TMP/phone-udid. It holds the simulator
# lock until down; cleanup.sh --do runs down for a phone left up. down finds the phone by its name,
# so also one a killed up left behind, and is content with one that is gone. One phone at a time: three
# booting at once took a 16-core machine's load to 700. It never opens, quits or steers the
# Simulator app, and leaves every phone it did not create alone.
# Exit: 0 done, 1 failed, 2 usage, 4 NOT RUN (no Xcode simulator or no AXe), 5 lock held.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-phone}" || exit 1
kept="$RV_TMP/phone-udid"
name="$(rv_n "phone-$RV_RUN")"

mine() {  # this run's phones, by the name up gives them; with one on record, fails if it can't ask
  local devices
  xcrun simctl help > /dev/null 2>&1 || [ -f "$kept" ] || return 0
  devices="$(xcrun simctl list devices -j)" || return 1
  jq -r --arg n "$name" '.devices[][] | select(.name == $n) | .udid' <<< "$devices"
}

boot() {
  SECONDS=0
  xcrun simctl bootstatus "$1" -b > /dev/null &
  while kill -0 "$!" 2> /dev/null && [ "$SECONDS" -lt 240 ]; do
    sleep 1
  done
  kill "$!" 2> /dev/null
  wait "$!" || broken "$1 did not boot (waited ${SECONDS}s)"
}

broken() {
  echo "phone.sh: $1; phone.sh down deletes the phone" >&2
  exit 1
}

up() {
  local device="${1:-iPhone SE (3rd generation)}" ios="${2:-}" runtime udid domain key
  command -v axe > /dev/null && xcrun simctl help > /dev/null 2>&1 || {
    echo "phone: NOT RUN (needs Xcode's simulator and the AXe CLI)"
    exit 4
  }
  udid="$(mine)" || exit 1
  [ -z "$udid" ] || { echo "phone.sh: a phone is up already: $udid" >&2; exit 1; }
  runtime="$(xcrun simctl list runtimes -j | jq -r --arg v "$ios" \
    '[.runtimes[] | select(.platform == "iOS" and .isAvailable
      and ($v == "" or .version == $v or .name == "iOS " + $v))][-1].identifier // ""')"
  [ -n "$runtime" ] || { echo "phone: NOT RUN (no iOS $ios runtime installed)"; exit 4; }
  rv_lock simulator || { echo "phone: LOCKED"; exit 5; }
  udid="$(xcrun simctl create "$name" "$device" "$runtime")" || {
    rv_unlock simulator
    exit 1
  }
  echo "$udid" > "$kept"
  boot "$udid"
  # iOS hides its keyboard once it has seen a hardware one, and offers to save every password.
  for key in AutomaticMinimizationEnabled HardwareKeyboardLastSeen; do
    xcrun simctl spawn "$udid" defaults write com.apple.keyboard.preferences "$key" -int 0 \
      || broken "the keyboard setting was not written"
  done
  for domain in com.apple.mobilesafari com.apple.WebUI; do
    xcrun simctl spawn "$udid" defaults write "$domain" AutoFillPasswords -bool false \
      || broken "the password setting was not written"
  done
  # An immediate restart loses what was just written.
  sleep 4
  xcrun simctl shutdown "$udid" || broken "$udid did not restart"
  boot "$udid"
  echo "phone: $device, ${runtime##*.}, $(uptime | sed 's/.*load/load/')"
  echo "$udid"
}

down() {
  local phones udid run
  phones="$(mine)" || { echo "phone.sh: the simulator can't be asked; nothing deleted" >&2; exit 1; }
  for udid in $phones; do
    xcrun simctl shutdown "$udid" 2> /dev/null
    xcrun simctl delete "$udid" || exit 1
    echo "phone: deleted $udid"
  done
  rm -f "$kept" "$RV_TMP/phone-image"
  # The lock belongs to the agent id that ran up, and rv_unlock goes by RV_AGENT.
  # shellcheck disable=SC2034
  read -r run RV_AGENT _ 2> /dev/null < "$RV_LOCKS/simulator/owner"
  if [ "$run" = "$RV_RUN" ]; then
    rv_unlock simulator
  elif [ -z "$phones" ]; then
    echo "phone: none of this run is up"
  fi
}

case "${1:-}" in
  up) shift; up "$@" ;;
  down) down ;;
  list) for udid in $(mine); do echo "present  phone $udid"; done ;;
  *) echo "usage: bash phone.sh up [DEVICE [IOS]] | down | list" >&2; exit 2 ;;
esac
