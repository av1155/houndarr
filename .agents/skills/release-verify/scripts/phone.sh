#!/usr/bin/env bash
# Full tier: one throwaway simulated iPhone for the phone scenario, driven by the AXe CLI.
# Usage: bash phone.sh up [DEVICE [IOS]]   create and boot it, on-screen keyboard on (about 1.5 minutes)
#        bash phone.sh down                delete it and release the simulator lock
#   DEVICE defaults to "iPhone SE (3rd generation)", the smallest screen; IOS to the newest runtime.
# up prints the UDID on its last line and keeps it in $RV_TMP/phone-udid. It holds the simulator
# lock until down; cleanup.sh --do runs down for a phone left up. One phone at a time: three
# booting at once took a 16-core machine's load to 700. It never opens, quits or steers the
# Simulator app, and leaves every phone it did not create alone.
# Exit: 0 done, 1 failed, 2 usage, 4 NOT RUN (no Xcode simulator or no AXe), 5 lock held.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-phone}" || exit 1
kept="$RV_TMP/phone-udid"

boot() {
  xcrun simctl bootstatus "$1" -b > /dev/null || {
    echo "phone.sh: $1 did not boot; phone.sh down deletes it" >&2
    exit 1
  }
}

up() {
  local device="${1:-iPhone SE (3rd generation)}" ios="${2:-}" runtime udid domain key
  command -v axe > /dev/null && xcrun simctl help > /dev/null 2>&1 || {
    echo "phone: NOT RUN (needs Xcode's simulator and the AXe CLI)"
    exit 4
  }
  [ ! -f "$kept" ] || { echo "phone.sh: a phone is up already: $(cat "$kept")" >&2; exit 1; }
  runtime="$(xcrun simctl list runtimes -j | jq -r --arg v "$ios" \
    '[.runtimes[] | select(.platform == "iOS" and .isAvailable and ($v == "" or .version == $v))][-1].identifier // ""')"
  [ -n "$runtime" ] || { echo "phone: NOT RUN (no iOS $ios runtime installed)"; exit 4; }
  rv_lock simulator || { echo "phone: LOCKED"; exit 5; }
  udid="$(xcrun simctl create "$(rv_n phone)" "$device" "$runtime")" || {
    rv_unlock simulator
    exit 1
  }
  echo "$udid $RV_AGENT" > "$kept"
  boot "$udid"
  # iOS hides its keyboard once it has seen a hardware one, and offers to save every password.
  for key in AutomaticMinimizationEnabled HardwareKeyboardLastSeen; do
    xcrun simctl spawn "$udid" defaults write com.apple.keyboard.preferences "$key" -int 0
  done
  for domain in com.apple.mobilesafari com.apple.WebUI; do
    xcrun simctl spawn "$udid" defaults write "$domain" AutoFillPasswords -bool false
  done
  # An immediate restart loses what was just written.
  sleep 4
  xcrun simctl shutdown "$udid"
  boot "$udid"
  echo "phone: $device, ${runtime##*.}, $(uptime | sed 's/.*load/load/')"
  echo "$udid"
}

down() {
  [ -f "$kept" ] || { echo "phone.sh: no phone of this run is up"; exit 0; }
  local udid
  read -r udid RV_AGENT < "$kept"
  xcrun simctl shutdown "$udid" 2> /dev/null
  xcrun simctl delete "$udid" || exit 1
  rm "$kept"
  echo "phone: deleted $udid"
  rv_unlock simulator
}

case "${1:-}" in
  up) shift; up "$@" ;;
  down) down ;;
  *) echo "usage: bash phone.sh up [DEVICE [IOS]] | down" >&2; exit 2 ;;
esac
