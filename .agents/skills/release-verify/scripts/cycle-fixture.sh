#!/usr/bin/env bash
# Full tier (midcycle): add or re-save the race fixture, one Chronological Sonarr whose cycles run
# long enough to act inside them: Batch Size 20 at 3 s a search, Hourly Cap 1000, Cutoff and
# Upgrade on, Sleep 60 so only Run now starts a cycle after the first.
# Usage, with RV_AGENT_ID=<caller's agent id> before bash (it sources rv.sh itself):
#   bash cycle-fixture.sh add CONTAINER BASE JAR NAME URL
#   bash cycle-fixture.sh set CONTAINER BASE JAR ID [COOLDOWN [UPGRADE [UPGRADE_CAP]]]
#   BASE is the container's rv_url and JAR a cookie jar logged in to it (rv_login).
#   COOLDOWN (days) defaults to 1: at 0 every item stays eligible and the walk never leaves page 1.
#   UPGRADE on|off defaults to on. UPGRADE_CAP defaults to 0, no cap: a cap of 5 is spent in minutes.
# set is an Edit save: it resets the missing and cutoff page offsets to 1, and saving Upgrade off
# resets both upgrade offsets to 0.
# Prints the HTTP status and the stored fixture row. Exit: 0 saved, 1 refused, 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-cyclefix}" || exit 1

mode="${1:-}"
usage="usage: bash cycle-fixture.sh add CONTAINER BASE JAR NAME URL | set CONTAINER BASE JAR ID [COOLDOWN [UPGRADE [UPGRADE_CAP]]]"
case "$mode:$#" in add:6 | set:[5-8]) ;; *) echo "$usage" >&2; exit 2 ;; esac
. "$here/form.sh" "$2" "$3" "$4"

case "$mode" in
  add)
    out="$(rv_form_add "$5" sonarr "$6" search_order=chronological sonarr_search_mode=episode \
      missing_enabled=on cutoff_enabled=on upgrade_enabled=on batch_size=20 hourly_cap=1000 \
      cooldown_days=1 cutoff_batch_size=3 cutoff_hourly_cap=0 upgrade_batch_size=3 \
      upgrade_hourly_cap=0 sleep_interval_mins=60)"
    echo "$out"
    id="$(printf '%s\n' "$out" | sed -n 2p | jq -r '.id // empty' 2> /dev/null)"
    [ "$(printf '%s\n' "$out" | head -1)" = 200 ] && [ -n "$id" ] || exit 1
    ;;
  set)
    id="$5"
    case "$id" in '' | *[!0-9]*) echo "$usage" >&2; exit 2 ;; esac
    up="${7:-on}"
    case "$up" in on | off) ;; *) echo "$usage" >&2; exit 2 ;; esac
    code="$(rv_form_upd "$id" search_order=chronological missing_enabled=on cutoff_enabled=on \
      "upgrade_enabled=$up" batch_size=20 hourly_cap=1000 "cooldown_days=${6:-1}" \
      sleep_interval_mins=60 "upgrade_hourly_cap=${8:-0}")"
    echo "$code"
    [ "$code" = 200 ] || exit 1
    ;;
esac
rv_form_inst "WHERE id = $id"
