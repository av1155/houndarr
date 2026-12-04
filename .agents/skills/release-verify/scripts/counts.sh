#!/usr/bin/env bash
# Full tier (engine): each instance's Gated and Eligible from /api/status beside the widget's
# totals from /api/v1/widget, to check that the two surfaces agree.
# Usage: RV_AGENT_ID=<caller's agent id> bash counts.sh BASE JAR LABEL [KEYFILE]
#   It sources rv.sh itself, as that agent (default counts), so it needs no prefix.
#   BASE     the container's rv_url; JAR a cookie jar logged in to it (rv_login)
#   LABEL    names the saved responses $RV_ART/logs/counts-LABEL-status.json and -widget.json
#   KEYFILE  holds the widget key (default $RV_TMP/widget-key-<agent id>). When it is missing, the
#            script generates a key through Admin > API Key (replacing any active one) and keeps
#            it there at mode 600; the key is never printed or saved under $RV_ART.
# Per instance, as services/widget_metrics.py computes it: Gated = the missing and cutoff
# cooldowns still inside their window (cooldown_breakdown), Eligible = max(0, monitored_total -
# Gated - unreleased_count). The widget sums enabled instances with no active error.
# Prints one JSON line per instance, the sums, the widget totals and a last line
# counts: PASS|FAIL. Pass: the widget's gated and eligible equal the sums.
# Exit: 0 PASS, 1 FAIL, 2 bad usage or a failed request.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-counts}" || exit 1

base="${1:-}"
jar="${2:-}"
label="${3:-}"
keyfile="${4:-$RV_TMP/widget-key-$RV_AGENT}"
if [ -z "$base" ] || [ -z "$jar" ] || [ -z "$label" ]; then
  echo "usage: RV_AGENT_ID=<agent> bash counts.sh BASE JAR LABEL [KEYFILE]" >&2
  exit 2
fi
status_json="$RV_ART/logs/counts-$label-status.json"
widget_json="$RV_ART/logs/counts-$label-widget.json"

if [ ! -s "$keyfile" ]; then
  code="$(rv_req POST "$base" "$jar" /settings/api-key/generate)"
  (umask 077 && sed -n 's/.*id="houndarr-api-key-token"[^>]*>\([^<]*\)<.*/\1/p' "$RV_BODY" | head -1 | tr -d '\n' > "$keyfile")
  : > "$RV_BODY"
  if [ "$code" != 200 ] || [ ! -s "$keyfile" ]; then
    echo "counts: could not generate a widget key (HTTP $code)" >&2
    exit 2
  fi
  echo "generated a widget key into $keyfile (mode 600)"
fi

code="$(curl -s -o "$status_json" -w '%{http_code}' -b "$jar" "$base/api/status")"
[ "$code" = 200 ] || { echo "counts: /api/status answered $code" >&2; exit 2; }
# A header file keeps the key out of curl's argv, which ps shows.
hdr="$RV_TMP/widget-hdr-$RV_AGENT"
(umask 077 && printf 'X-Api-Key: %s\n' "$(cat "$keyfile")" > "$hdr")
code="$(curl -s -o "$widget_json" -w '%{http_code}' -H "@$hdr" "$base/api/v1/widget")"
rm -f "$hdr"
[ "$code" = 200 ] || { echo "counts: /api/v1/widget answered $code" >&2; exit 2; }

jq -c '.instances[]
  | {id, name, enabled, err: (.active_error != null), monitored: .monitored_total,
     unreleased: .unreleased_count, missing: (.cooldown_breakdown.missing // 0),
     cutoff: (.cooldown_breakdown.cutoff // 0)}
  | .gated = (.missing + .cutoff)
  | .eligible = ([0, .monitored - .gated - .unreleased] | max)' "$status_json"
sums="$(jq -c '[.instances[]
  | select(.enabled and .active_error == null)
  | ((.cooldown_breakdown.missing // 0) + (.cooldown_breakdown.cutoff // 0)) as $g
  | {gated: $g, eligible: ([0, .monitored_total - $g - .unreleased_count] | max)}]
  | {gated: (map(.gated) | add // 0), eligible: (map(.eligible) | add // 0)}' "$status_json")"
widget="$(jq -c '.totals | {gated, eligible}' "$widget_json")"
echo "sums over enabled instances with no active error: $sums"
echo "widget totals: $(jq -c '.totals' "$widget_json")"
if [ "$sums" = "$widget" ]; then
  echo "counts: PASS"
  exit 0
fi
echo "counts: FAIL (sums $sums, widget $widget)"
exit 1
