#!/usr/bin/env bash
# Full tier, whatsnew: does every link in the What's-new window open a new tab, and does each page
# it leads to exist, with the heading its address names?
# Usage: RV_AGENT_ID=<caller's agent id> bash whatsnew-links.sh LINKS_JSON   (a few seconds)
#   LINKS_JSON  what whatsnew-links.js read in the window
# Asks each public page once. Issue links are left out: whatsnew-compare.py checks that each goes to
# its own number.
# Last line: whatsnew-links: PASS|FAIL. Exit: 0 PASS, 1 FAIL, 2 usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-whatsnew}" || exit 1

links="${1:-}"
jq -e 'length > 0' "$links" > /dev/null 2>&1 || {
  echo "usage: bash whatsnew-links.sh LINKS_JSON (a list that holds links)" >&2
  exit 2
}
fails=0
total="$(jq length "$links")"
tabs="$(jq 'map(select(.newTab)) | length' "$links")"
if [ "$tabs" = "$total" ]; then
  echo "PASS  links that open a new tab: $tabs of $total"
else
  echo "FAIL  links that open a new tab: $tabs of $total"
  fails=1
fi
page="$RV_TMP/whatsnew-page.html"
while read -r url; do
  # osv.dev answers 200 for a number it doesn't know; its API doesn't.
  asked="${url/#https:\/\/osv.dev\/vulnerability\//https://api.osv.dev/v1/vulns/}"
  code="$(curl -sL -m 20 -o "$page" -w '%{http_code}' "$asked")"
  id="${url#*#}"
  heading="none asked for"
  if [ "$id" != "$url" ]; then
    heading="missing"
    grep -qE "id=\"?${id}[\" >]" "$page" && heading="there"
  fi
  if [ "$code" = 200 ] && [ "$heading" != missing ]; then
    echo "PASS  $code, heading $heading: $url"
  else
    echo "FAIL  $code, heading $heading: $url"
    fails=$((fails + 1))
  fi
done < <(jq -r '.[].href' "$links" | grep -vE '/issues/[0-9]+$' | sort -u)
rm -f "$page"
[ "$fails" -eq 0 ] || { echo "whatsnew-links: FAIL ($fails)"; exit 1; }
echo "whatsnew-links: PASS"
