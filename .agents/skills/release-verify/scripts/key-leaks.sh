#!/usr/bin/env bash
# Full tier (key-loss): does a secret show in a container's log, its log rows or its pages?
# Usage: RV_AGENT_ID=<caller's agent id> bash key-leaks.sh CONTAINER [BASE]
#   CONTAINER  a running Houndarr whose volume has its name; run it before the volume's key file
#              is replaced, since it looks for the key the file holds now
#   BASE       rv_url OFFSET: read the pages, the API and every Edit form too, signed in with
#              RV_PASS
# Looks for the volume's master key (inside a helper container, never on this host), the fixture's
# API keys (rv-<type>-key) and, when $RV_TMP/key-widget holds one, the widget key.
# Pass rule: 0 of each in every source, and 1 once the secret is added to the same text, which
# shows that the text arrived and that the search can see it. Every page answers 200, and at
# least one Edit form holds the mark of a stored key it could read (__UNCHANGED__).
# Prints counts only. Exit: 0 PASS, 1 FAIL, 2 bad usage. Last line: key-leaks: PASS|FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-key-leaks}" || exit 1

c="${1:-}"
base="${2:-}"
[ -n "$c" ] || { echo "usage: bash key-leaks.sh CONTAINER [BASE]" >&2; exit 2; }
rv_alive "$c" || exit 1
fails=0
dir="$(mktemp -d "$RV_TMP/key-leaks.XXXXXX")"
trap 'rm -rf "$dir"' EXIT

judge() {  # judge NAME YES|NO OBSERVED
  if [ "$2" = YES ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
look() {  # look SOURCE FILE: "<found> <found with the secret added>" for each secret
  local lines master keys widget="no key held"
  lines="$(grep -c . "$2")"
  master="$(docker run --rm -i -v "$c:/k:ro" --entrypoint sh "$RV_IMAGE" -c 'k=/k/houndarr.masterkey; cat > /tmp/t; echo "$(grep -cFf $k /tmp/t) $({ cat /tmp/t; echo; cat $k; } | grep -cFf $k)"' < "$2")"
  keys="$(grep -cE "$pattern" "$2") $({ cat "$2"; echo; echo rv-sonarr-key; } | grep -cE "$pattern")"
  [ ! -s "$RV_TMP/key-widget" ] || widget="$(grep -cFf "$RV_TMP/key-widget" "$2") $({ cat "$2"; echo; cat "$RV_TMP/key-widget"; } | grep -cFf "$RV_TMP/key-widget")"
  judge "$1" "$([ "$lines" -gt 0 ] && [ "$master|$keys" = "0 1|0 1" ] && { [ "$widget" = "0 1" ] || [ "$widget" = "no key held" ]; } && echo YES || echo NO)" \
    "$lines lines; found, and found once added: master key $master, API keys $keys, widget key $widget"
}
pattern='rv-(sonarr|radarr|lidarr|readarr|whisparr_v2|whisparr_v3)-key'

docker logs "$c" > "$dir/log" 2>&1
rv_q "$c" 'SELECT * FROM search_log' > "$dir/rows"
look "log" "$dir/log"
look "log rows" "$dir/rows"
if [ -n "$base" ]; then
  jar="$(rv_jar leaks)"
  login="$(rv_login "$base" "$jar")"
  answers=""
  for p in / /settings /logs '/api/logs?limit=5000' /api/status '/api/status?v=2' \
    $(rv_q "$c" 'SELECT id FROM instances ORDER BY id' | jq -r '.[] | "/settings/instances/\(.id)/edit"'); do
    answers="$answers $(curl -s -b "$jar" -o "$dir/page" -w '%{http_code}' "$base$p")"
    { cat "$dir/page"; echo; } >> "$dir/pages"
  done
  judge "pages read" "$([ "$login" = 303 ] && [ -z "$(printf '%s' "$answers" | sed 's/ 200//g')" ] && echo YES || echo NO)" \
    "sign-in $login, answers$answers"
  marks="$(grep -o '__UNCHANGED__' "$dir/pages" | grep -c .)"
  judge "Edit forms with a key they could read" "$([ "$marks" -gt 0 ] && echo YES || echo NO)" "$marks"
  look "pages" "$dir/pages"
fi

if [ "$fails" -gt 0 ]; then
  echo "key-leaks: FAIL ($fails)"
  exit 1
fi
echo "key-leaks: PASS"
