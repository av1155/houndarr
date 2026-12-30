#!/usr/bin/env bash
# Full tier (debug-level, and the close): is any part of a debug-level log saved in the run folder?
# Usage: bash debug-scan.sh     a few seconds; run it bare, after every other agent's last write
# Looks for uvicorn's and Houndarr's DEBUG format at a line's start or after a space, a colon or a
# bar (a log saved with timestamps, a pod's name or line numbers in front), and anywhere in a line
# for httpcore's words and aiosqlite's statement form. Prints paths only. As its control it first
# finds a planted file, once per pattern.
# Pass: the planted file found three times, and no other path.
# Exit: 0 PASS, 1 a path was found, 4 INCONCLUSIVE (the control was not found).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-debug}" || exit 1

plant="$RV_TMP/debug-scan-control"
trap 'rm -f "$plant"' EXIT
# /usr/bin/grep: a shell's grep wrapper may skip binary and ignored files. The words are joined from
# halves, so neither this script nor a file that quotes it matches itself.
scan() {
  /usr/bin/grep -rlaE '(^|[[:space:]:|])DEBUG: {4,5}[^ ]' "$RV_HOME"
  /usr/bin/grep -rlaE 'receive_response_headers\.(started|comp''lete)|connect_tcp\.(started|comp''lete)' "$RV_HOME"
  /usr/bin/grep -rlaF "functools.partial""(<" "$RV_HOME"
}
word=complete
printf 'pod-0 DEBUG:''     planted\n\0pod-0 connect_tcp.%s\nexecuting functools.partial''(<planted\n' "$word" > "$plant"
found="$(scan 2> /dev/null)"
hits="$(printf '%s\n' "$found" | grep -cxF -- "$plant")"
others="$(printf '%s\n' "$found" | grep -vxF -- "$plant" | sort -u | sed '/^$/d')"
echo "planted file found $hits of 3 times; files in the run folder $(find "$RV_HOME" -type f | wc -l | tr -d ' ')"
if [ "$hits" != 3 ]; then echo "debug-scan: INCONCLUSIVE"; exit 4; fi
if [ -n "$others" ]; then printf '%s\ndebug-scan: FAIL, read none of them; report the paths\n' "$others"; exit 1; fi
echo "debug-scan: PASS"
