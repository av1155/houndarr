#!/usr/bin/env bash
# Log in through playwright-cli in a named session, open one page and print its cards,
# headings or text as JSON. Use it for any one-page read instead of a one-off run-code file.
# Usage: RV_AGENT_ID=<caller's agent id> bash page-read.sh LABEL BASE PAGE [MODE [SELECTOR [SHOT]]]
#   (a few seconds; it sources rv.sh itself, so it needs no prefix)
#   LABEL     session label: the session is $RV_SESSION-LABEL, under the caller's agent id. A
#             session this call opens is closed before it exits; one the caller opened stays open
#   BASE      browser base URL with any URL base, e.g. "$(rv_bhost pass 18)/houndarr"
#   PAGE      path and query under BASE, e.g. /logs?hide_system=false
#   MODE      cards (default: every SELECTOR element, default article: heading, text, links,
#             buttons), headings (h1 to h4 under SELECTOR, default #app-content) or text
#             (the visible text under SELECTOR, as innerText shows it)
#   SHOT      file name for a full-page screenshot in $RV_ART/shots (optional)
# When the page redirects to /login it logs in as admin with RV_PASS (PAGE_READ_PASS overrides
# it, for example after a password change). The password reaches playwright-cli only in a
# 600-mode file in $RV_TMP, removed when the call ends, and is never printed.
# Every result also carries the path, title, page key, shell elements and open dialogs.
# Saves the JSON to $RV_ART/logs/page-read-LABEL-<UTC time>.json and prints it.
# Exit: 0 read, 1 read failed (login refused, timeout, script error), 2 usage,
# 3 playwright-cli missing or the session would not open.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-pages}" || exit 1

usage() {
  echo "usage: bash page-read.sh LABEL BASE PAGE [cards|headings|text [SELECTOR [SHOT]]]" >&2
  exit 2
}
label="${1:-}"
base="${2:-}"
page_path="${3:-}"
mode="${4:-cards}"
sel="${5:-}"
shot="${6:-}"
case "$label" in '' | *[!a-z0-9-]*) usage ;; esac
[ -n "$base" ] && [ -n "$page_path" ] || usage
case "$mode" in cards | headings | text) ;; *) usage ;; esac
command -v playwright-cli > /dev/null 2>&1 || { echo "page-read: playwright-cli is not on PATH"; exit 3; }

sess="$RV_SESSION-$label"
out="$RV_ART/logs/page-read-$label-$(date -u +%H%M%S).json"
code="$RV_TMP/page-read-$RV_AGENT-$label.js"
raw="$RV_TMP/page-read-$RV_AGENT-$label.out"
shot_path=""
[ -z "$shot" ] || shot_path="$RV_ART/shots/$shot"
max=400
[ "$mode" != text ] || max=4000
opened=0
finish() {
  rm -f "$code"
  if [ "$opened" = 1 ]; then
    (cd "$RV_PW" && playwright-cli -s="$sess" close > /dev/null 2>&1)
  fi
}
trap finish EXIT

(
  umask 077
  params="$(PAGE_READ_PW="${PAGE_READ_PASS:-$RV_PASS}" jq -cn \
    --arg label "$label" --arg base "$base" --arg page "$page_path" --arg mode "$mode" \
    --arg selector "$sel" --arg shot "$shot_path" --argjson max "$max" \
    '{label: $label, base: $base, page: $page, mode: $mode, selector: $selector,
      shot: $shot, max: $max, user: "admin", password: $ENV.PAGE_READ_PW}')"
  # run-code evaluates the file inside parentheses, so P is set by a comma expression.
  printf 'P = %s,\n' "$params" > "$code"
  cat "$RV_BIN/page-read.js" >> "$code"
)

cd "$RV_PW" || exit 1
run_read() { playwright-cli -s="$sess" --raw run-code --filename="$code" > "$raw" 2>&1; }
run_read
if grep -qF 'is not open' "$raw"; then
  if ! playwright-cli -s="$sess" open > /dev/null 2>&1; then
    echo "page-read: playwright-cli could not open session $sess"
    exit 3
  fi
  opened=1
  run_read
fi
rm -f "$code"

if jq -e 'if type == "string" then fromjson else . end | type == "object"' "$raw" > /dev/null 2>&1; then
  jq 'if type == "string" then fromjson else . end' "$raw" > "$out"
else
  echo "page-read: run-code returned no JSON; last lines:"
  tail -8 "$raw" | grep -vF -f <(printf '%s\n' "${PAGE_READ_PASS:-$RV_PASS}")
  exit 1
fi
rm -f "$raw"
cat "$out"
echo "page-read: saved $out (session $sess $([ "$opened" = 1 ] && echo 'opened and closed' || echo 'stays open'))"
if jq -e 'has("error")' "$out" > /dev/null; then
  echo "page-read: $(jq -r .error "$out")"
  exit 1
fi
