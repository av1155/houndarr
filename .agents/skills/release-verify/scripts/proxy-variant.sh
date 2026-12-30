#!/usr/bin/env bash
# proxy-helm: the per-variant checks through one Traefik entrypoint, run after both smoke
# scripts (they create the admin account) and at least 60 s after the last security smoke.
# Usage: RV_AGENT_ID=<caller's agent id> bash proxy-variant.sh LABEL ENTRY_OFFSET DIRECT_OFFSET
#   (about 10 seconds; it sources rv.sh itself, so its jar and body file are the caller's)
#   LABEL          pass or strip: names the cookie jar and the key file
#   ENTRY_OFFSET   the Traefik entrypoint's port offset (18 pass-through, 19 strip)
#   DIRECT_OFFSET  the same container's direct port offset (3 pass, 4 strip)
# Needs RV_PX_BASE, the URL base, from the scenario's env file (set -a before running it).
# Generates a widget API key, keeps it in a 600-mode header file in $RV_TMP and never prints
# it; the response body that carried it is emptied at once.
# Pass: outside the base every path is 404 (no router); inside it the routes answer as the
# code routes them, and every Location is the exact base-prefixed path with no scheme or host;
# the dashboard carries the base in basePath and the CSS link; the bundle served under the
# base defines both connection colors; an HX request gets a fragment; on the direct port doubled
# slashes still reach the sign-in page, which a page that is not public (nologin) does not show,
# and X-Forwarded-Prefix changes nothing; the widget answers with the key (schema as
# routes/api/widget.py sets it) through the proxy and on the direct port without the base, and
# refuses without it; logout ends the session, and a menu click after it gets HX-Redirect to the
# sign-in page under the base, a page restored by Back a redirect.
# Last line: proxy-LABEL: PASS|FAIL. Exit: 0 PASS, 1 FAIL, 2 usage.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxy}" || exit 1

usage() {
  echo "usage: bash proxy-variant.sh pass|strip ENTRY_OFFSET DIRECT_OFFSET (with RV_PX_BASE set)" >&2
  exit 2
}
label="${1:-}"
eoff="${2:-}"
doff="${3:-}"
b="${RV_PX_BASE:-}"
case "$label" in pass | strip) ;; *) usage ;; esac
case "$eoff" in '' | *[!0-9]*) usage ;; esac
case "$doff" in '' | *[!0-9]*) usage ;; esac
[ -n "$b" ] || usage

p="$(rv_url "$eoff")"
d="$(rv_url "$doff")"
jar="$(rv_jar "px-$label")"
djar="$(rv_jar "px-$label-direct")"
hdr="$RV_TMP/px-key-$label.hdr"
css="$RV_ART/logs/px-$label-app.built.css"
want_schema="$(sed -n 's/.*"schema": \([0-9][0-9]*\),.*/\1/p' "$RV_WT/src/houndarr/routes/api/widget.py" | head -1)"
fails=0
judge() {  # judge NAME OK|NO OBSERVED
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
expect() {  # expect NAME WANT_CODE WANT_LOCATION|- [curl args] URL
  local name="$1" want="$2" wloc="$3" got code loc
  shift 3
  got="$(rv_hdr "$@")"
  code="${got%% *}"
  loc="${got#* }"
  if [ "$code" = "$want" ] && { [ "$wloc" = - ] || [ "$loc" = "$wloc" ]; }; then
    judge "$name" OK "$got"
  else
    judge "$name" NO "$got (want $want$([ "$wloc" = - ] || echo " $wloc"))"
  fi
}

echo "== $label: proxy $p$b, direct $d, at $(rv_now)"
expect base-bare 302 "$b/login" "$p$b"
expect base-slash 302 "$b/login" "$p$b/"
expect health 200 - "$p$b/api/health"
expect widget-without-key 401 - "$p$b/api/v1/widget"
expect css 200 - "$p$b/static/css/app.built.css"
expect outside-health 404 - "$p/api/health"
expect outside-sibling 404 - "$p$b-other"
expect outside-suffix 404 - "$p${b}x/api/health"
expect outside-root 404 - "$p/"

curl -s -o "$css" "$p$b/static/css/app.built.css"
green="$(grep -oF '.text-green-400' "$css" | grep -c .)"
red="$(grep -oF '.text-red-400' "$css" | grep -c .)"
judge css-colors "$([ "$green" -ge 1 ] && [ "$red" -ge 1 ] && echo OK || echo NO)" \
  ".text-green-400 x$green, .text-red-400 x$red in the bundle served under the base"

rm -f "$jar"
login="$(curl -s -o /dev/null -w '%{http_code} %header{location}\n' -b "$jar" -c "$jar" -X POST \
  "$p$b/login" --data-urlencode username=admin --data-urlencode "password=$RV_PASS")"
judge login "$([ "$login" = "303 $b/" ] && echo OK || echo NO)" "$login (want 303 $b/)"
direct="$(rv_login "$d$b" "$djar")"
judge direct-login "$([ "$direct" = 303 ] && echo OK || echo NO)" "$direct on $d$b/login"

curl -s -b "$jar" -o "$RV_BODY" "$p$b/"
bp="$(grep -cF "basePath: \"$b\"" "$RV_BODY")"
link="$(grep -cF "href=\"$b/static/css/app.built.css" "$RV_BODY")"
judge base-in-page "$([ "$bp" -ge 1 ] && [ "$link" -ge 1 ] && echo OK || echo NO)" \
  "basePath \"$b\" x$bp, prefixed CSS link x$link"
expect settings-slash 307 "$b/settings" -b "$jar" "$p$b/settings/"

curl -s -b "$jar" -H 'HX-Request: true' -o "$RV_BODY" "$p$b/logs"
html="$(grep -ci '<html' "$RV_BODY")"
marker="$(grep -cF 'data-page-key="logs"' "$RV_BODY")"
judge hx-fragment "$([ "$html" = 0 ] && [ "$marker" -ge 1 ] && echo OK || echo NO)" \
  "<html x$html (control: the logs page key x$marker)"
expect api-status 200 - -b "$jar" "$p$b/api/status"

# Traefik drops X-Forwarded-Prefix and tidies doubled slashes, so Houndarr meets both only here.
expect direct-slashes 200 - "$d//login"
expect direct-slashes-in-base 200 - "$d$b//login"
expect direct-no-such-page 302 "$b/login" "$d$b/nologin"
curl -s -b "$djar" -H 'X-Forwarded-Prefix: /evil' -o "$RV_BODY" "$d$b/"
evil="$(grep -cF '/evil' "$RV_BODY")"
bp="$(grep -cF "basePath: \"$b\"" "$RV_BODY")"
judge direct-forwarded-prefix "$([ "$evil" = 0 ] && [ "$bp" -ge 1 ] && echo OK || echo NO)" \
  "/evil x$evil (control: basePath \"$b\" x$bp)"

gen="$(rv_req POST "$p$b" "$jar" /settings/api-key/generate)"
(
  umask 077
  sed -n 's/.*id="houndarr-api-key-token"[^>]*>\([^<]*\)<.*/X-Api-Key: \1/p' "$RV_BODY" | head -1 > "$hdr"
)
: > "$RV_BODY"
klen="$(sed -n 's/^X-Api-Key: //p' "$hdr" | tr -d '\n' | wc -c | tr -d ' ')"
judge key-generate "$([ "$gen" = 200 ] && [ "$klen" -gt 0 ] && echo OK || echo NO)" \
  "POST /settings/api-key/generate $gen; key of $klen chars in a 600-mode file (not printed)"

wcode="$(curl -s -H "@$hdr" -o "$RV_BODY" -w '%{http_code}' "$p$b/api/v1/widget")"
schema="$(jq -r '.schema // empty' "$RV_BODY" 2> /dev/null)"
judge widget-proxy "$([ "$wcode" = 200 ] && [ -n "$schema" ] && [ "$schema" = "$want_schema" ] && echo OK || echo NO)" \
  "$wcode, schema ${schema:-none} (code sets ${want_schema:-unknown})"
dcode="$(curl -s -H "@$hdr" -o /dev/null -w '%{http_code}' "$d/api/v1/widget")"
judge widget-direct "$([ "$dcode" = 200 ] && echo OK || echo NO)" "$dcode on $d/api/v1/widget, no base"
expect widget-without-key-again 401 - "$p$b/api/v1/widget"

expect logout 303 "$b/login" -b "$jar" -c "$jar" -X POST -H "X-CSRF-Token: $(rv_csrf "$jar")" "$p$b/logout"
expect after-logout 302 "$b/login" -b "$jar" "$p$b/"
click="$(curl -s -o /dev/null -w '%{http_code} %header{hx-redirect} %header{cache-control}' -H 'HX-Request: true' "$p$b/logs")"
judge menu-click-signed-out "$([ "$click" = "204 $b/login no-store" ] && echo OK || echo NO)" \
  "$click (want 204 $b/login no-store)"
expect back-signed-out 302 "$b/login" -H 'HX-Request: true' -H 'HX-History-Restore-Request: true' "$p$b/logs"
rm -f "$djar"

echo "proxy-$label: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
[ "$fails" -eq 0 ]
