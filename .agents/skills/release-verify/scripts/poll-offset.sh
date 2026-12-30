#!/usr/bin/env bash
# Full tier (engine rotation): poll one instance's upgrade offsets and print each change with its
# UTC time, to see how far the series window moves per cycle.
# Usage: RV_AGENT_ID=<caller's agent id> bash poll-offset.sh CONTAINER INSTANCE_ID \
#          [POLLS [INTERVAL_SECONDS]]
#   It sources rv.sh itself, as that agent (default poll), so it needs no prefix.
#   It ends after POLLS x INTERVAL_SECONDS by the clock, 540 s at most; the defaults, 150 and 2,
#   give 5 minutes. Start it with run_in_background: a foreground call ends at about 170 s.
# Prints "<HH:MM:SS> {"so":<upgrade_series_offset>,"w":<window>,"io":<upgrade_item_offset>}" at
# the first poll and at every change, and a last line poll-offset: <n> changes in <s> s.
# Stops early when the container stops. Exit: 0 done, 1 the container stopped, 2 bad usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-poll}" || exit 1

ctr="${1:-}"
id="${2:-}"
polls="${3:-150}"
every="${4:-2}"
usage="usage: RV_AGENT_ID=<agent> bash poll-offset.sh CONTAINER INSTANCE_ID [POLLS [INTERVAL_SECONDS]]"
[ -n "$ctr" ] || { echo "$usage" >&2; exit 2; }
for v in "$id" "$polls" "$every"; do
  case "$v" in '' | *[!0-9]*) echo "$usage" >&2; exit 2 ;; esac
done
[ "$every" -ge 1 ] || every=1
cap=$((polls * every))
[ "$cap" -le 540 ] || { cap=540; echo "capped at $cap s"; }

t0="$(date -u +%s)"
last=""
changes=0
while [ $(($(date -u +%s) - t0)) -lt "$cap" ]; do
  if [ "$(docker inspect -f '{{.State.Status}}' "$ctr" 2> /dev/null)" != running ]; then
    echo "poll-offset: $ctr stopped: $(rv_exit "$ctr")"
    exit 1
  fi
  now="$(rv_q "$ctr" "SELECT upgrade_series_offset AS so, upgrade_series_window_size AS w, upgrade_item_offset AS io FROM instances WHERE id = $id" 2> /dev/null | jq -c '.[0]')"
  if [ "$now" != "$last" ]; then
    echo "$(date -u +%H:%M:%S) $now"
    [ -n "$last" ] && changes=$((changes + 1))
    last="$now"
  fi
  sleep "$every"
done
echo "poll-offset: $changes changes in $(($(date -u +%s) - t0)) s"
