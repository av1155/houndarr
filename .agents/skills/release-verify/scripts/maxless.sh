#!/usr/bin/env bash
# Full tier: set one field in a server's instance Edit dialog with the input's HTML min and max
# removed, then Test Connection and Save, through playwright-cli. Plants values a release's new
# limits refuse through an old version's own dialog (upgrade, rollback, long-jump), saves an
# instance unchanged, or shows the release refusing a value past its limits.
# Usage: RV_AGENT_ID=<caller's agent id> bash ~/houndarr-verify/<run>/bin/maxless.sh LABEL OFFSET ID
#          FIELD VALUE [CONTAINER]   (or bash "$RV_BIN/maxless.sh" ... after the rv.sh prefix)
#   LABEL OFFSET  the server's browser host label and port offset (rv_bhost LABEL OFFSET)
#   ID            the instance id; FIELD the input's name attribute (a-z, 0-9, _); VALUE as typed
#   CONTAINER     optional: read the stored value back with rv_q and compare it with VALUE
# Sources rv.sh itself as agent RV_AGENT_ID. Runs playwright-cli session $RV_SESSION-LABEL from
# $RV_PW, logging in as admin with RV_PASS when the server asks. When the session is not open it
# opens it and closes it again before exiting; a session the caller opened stays open. The mock
# behind the instance must answer, since Save stays off until Test Connection passes. The parameter
# file holds the test password: it is written at mode 600 and removed after the call.
# Prints the dialog's JSON result (fields before and after, limits, test, save_status, dialog,
# messages), then maxless: SAVED|REFUSED|FAIL.
# Exit: 0 saved (and stored as VALUE when CONTAINER is given); 1 failed (login, row, dialog, field,
# Test Connection, browser, or a stored value that differs); 2 usage; 3 refused (the save answered
# an error status, or the dialog stayed open with a message).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-maxless}" || exit 1

usage() {
  echo "usage: RV_AGENT_ID=<agent> bash maxless.sh LABEL OFFSET ID FIELD VALUE [CONTAINER]" >&2
  exit 2
}
[ "$#" -ge 5 ] || usage
label="$1"
offset="$2"
id="$3"
field="$4"
value="$5"
ctr="${6:-}"
case "$label" in '' | *[!a-z0-9-]*) usage ;; esac
case "$offset" in '' | *[!0-9]*) usage ;; esac
case "$id" in '' | *[!0-9]*) usage ;; esac
case "$field" in '' | *[!a-z0-9_]*) usage ;; esac

tpl="$RV_BIN/maxless.js"
[ -f "$tpl" ] || { echo "maxless: FAIL (no $tpl)"; exit 1; }
base="$(rv_bhost "$label" "$offset")"
sess="$RV_SESSION-$label"
code="$RV_TMP/maxless-$RV_AGENT-$label.js"
out="$RV_TMP/maxless-$RV_AGENT-$label.out"

umask 077
# run-code evaluates the file inside parentheses, so a const statement there is a syntax error.
{
  jq -rn --arg base "$base" --argjson id "$id" --arg field "$field" --arg value "$value" \
    '"P = " + ({base: $base, id: $id, field: $field, value: $value, user: "admin", pass: $ENV.RV_PASS} | tojson) + ","'
  cat "$tpl"
} > "$code" || { rm -f "$code"; echo "maxless: FAIL (could not write the parameter file)"; exit 1; }

cd "$RV_PW" || { rm -f "$code"; exit 1; }
opened=0
close_opened() {
  rm -f "$code"
  # Quiet, so the result line stays the last line printed.
  if [ "$opened" = 1 ]; then
    playwright-cli -s="$sess" close > /dev/null 2>&1
  fi
}
trap close_opened EXIT
playwright-cli -s="$sess" --raw run-code --filename="$code" > "$out" 2>&1
rc=$?
if grep -qF 'is not open' "$out"; then
  opened=1
  if ! playwright-cli -s="$sess" open "$base/login" > /dev/null 2>&1; then
    echo "maxless: FAIL (could not open playwright-cli session $sess)"
    exit 1
  fi
  echo "opened playwright-cli session $sess at $base (closed again on exit)"
  playwright-cli -s="$sess" --raw run-code --filename="$code" > "$out" 2>&1
  rc=$?
fi
rm -f "$code"

res="$(jq -c 'if type == "string" then fromjson else . end' "$out" 2> /dev/null | head -1)"
case "$res" in
  '{'*) ;;
  *)
    echo "playwright-cli exit $rc; last lines:"
    tail -5 "$out" | grep -vF -f <(printf '%s\n' "$RV_PASS") | sed 's/^/      /'
    echo "maxless: FAIL (no JSON result from the dialog)"
    exit 1
    ;;
esac
printf '%s\n' "$res"

if [ "$(printf '%s' "$res" | jq -r '.ok')" != true ]; then
  step="$(printf '%s' "$res" | jq -r '.step // "unknown"')"
  if [ "$step" = save ]; then
    echo "maxless: REFUSED (save answered $(printf '%s' "$res" | jq -r '.save_status'), dialog $(printf '%s' "$res" | jq -r '.dialog'))"
    exit 3
  fi
  echo "maxless: FAIL (step $step: $(printf '%s' "$res" | jq -r '.error // ""'))"
  exit 1
fi

if [ -n "$ctr" ]; then
  stored="$(rv_q "$ctr" "SELECT $field AS v FROM instances WHERE id = $id" | jq -r '.[0].v | tostring' 2> /dev/null)"
  echo "stored $field on instance $id: ${stored:-unreadable}"
  if [ "$stored" != "$value" ]; then
    echo "maxless: FAIL (the dialog saved; the database holds '${stored:-unreadable}' where '$value' was sent)"
    exit 1
  fi
fi
echo "maxless: SAVED"
