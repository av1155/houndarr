#!/usr/bin/env bash
# Full tier (real-sonarr): send sorted and unsorted wanted-list requests from inside a real Sonarr
# container with its own API key, to see how that build answers the requests Houndarr sends.
# Usage: bash sonarr-probe.sh CONTAINER [SORT_KEY]
#   SORT_KEY defaults to the _WANTED_SORT_KEY of $RV_WT/src/houndarr/clients/sonarr.py.
# The key is read from /config/config.xml and used inside the container, on Sonarr's own port
# 8989; it never reaches a host process's argv, the output or a file on the host.
# Prints the build's version, then one line per request: HTTP status, the query, and the sort and
# total the body echoes (or the body's size when it is not JSON).
# Pass: both sorted requests answer 200 and echo the sort key (its last dotted part, any case)
# with sortDirection ascending, as clients/base.py checks; a build that swaps a key it rejects
# for its default still answers 200. The unsorted ones are recorded only: some builds answer
# 500 on an unsorted cutoff list, which is why Houndarr always sends a sort key.
# Exit: 0 PASS, 1 FAIL, 2 bad usage or no running container.

ctr="${1:-}"
[ -n "$ctr" ] || { echo "usage: bash sonarr-probe.sh CONTAINER [SORT_KEY]" >&2; exit 2; }
[ "$(docker inspect -f '{{.State.Status}}' "$ctr" 2> /dev/null)" = running ] \
  || { echo "sonarr-probe: $ctr is not running" >&2; exit 2; }
sort_key="${2:-$(sed -n 's/.*_WANTED_SORT_KEY: ClassVar\[str\] = "\([^"]*\)".*/\1/p' \
  "${RV_WT:-.}/src/houndarr/clients/sonarr.py" 2> /dev/null)}"
[ -n "$sort_key" ] || { echo "sonarr-probe: no sort key given or found in clients/sonarr.py" >&2; exit 2; }

probe() {  # probe API_PATH: prints the body, then the status on its own last line
  docker exec "$ctr" sh -c 'k=$(sed -n "s/.*<ApiKey>\(.*\)<\/ApiKey>.*/\1/p" /config/config.xml)
    curl -s -w "\n%{http_code}" -H "X-Api-Key: $k" "http://localhost:8989/api/v3/$1"' sh "$1"
}

echo "version: $(probe system/status | sed '$d' | jq -r '.version // "unknown"' 2> /dev/null)"
fails=0
common="page=1&pageSize=5&monitored=true&includeSeries=true"
for spec in "sorted wanted/cutoff?$common&sortKey=$sort_key&sortDirection=ascending" \
  "unsorted wanted/cutoff?$common" \
  "sorted wanted/missing?$common&sortKey=$sort_key&sortDirection=ascending" \
  "unsorted wanted/missing?$common"; do
  kind="${spec%% *}"
  query="${spec#* }"
  out="$(probe "$query")"
  code="$(printf '%s\n' "$out" | tail -1)"
  body="$(printf '%s\n' "$out" | sed '$d')"
  summary="$(printf '%s' "$body" | jq -r '"sortKey=\(.sortKey) sortDirection=\(.sortDirection) totalRecords=\(.totalRecords)"' 2> /dev/null)"
  [ -n "$summary" ] || summary="body of $(printf '%s' "$body" | wc -c | tr -d ' ') bytes, not a wanted page"
  echo "$code $kind $query => $summary"
  [ "$kind" = sorted ] || continue
  echoed="$(printf '%s' "$body" | jq -r --arg k "$sort_key" '
    ((.sortKey // "") | split(".") | last | ascii_downcase) == ($k | split(".") | last | ascii_downcase)
    and ((.sortDirection // "") | ascii_downcase) == "ascending"' 2> /dev/null)"
  if [ "$code" != 200 ] || [ "$echoed" != true ]; then
    echo "      not accepted: want 200 and the body echoing $sort_key ascending"
    fails=$((fails + 1))
  fi
done
if [ "$fails" -eq 0 ]; then
  echo "sonarr-probe: PASS"
  exit 0
fi
echo "sonarr-probe: FAIL ($fails sorted request(s) not 200 with the sort echoed)"
exit 1
