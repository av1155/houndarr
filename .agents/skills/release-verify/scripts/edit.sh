# release-verify Edit-dialog helper, for zsh and bash. Source it after rv.sh, never execute it:
#   . "$RV_BIN/edit.sh"; rv_edit LABEL 'JSON'
# It defines rv_edit only and sets no shell option. Full tier only: a session isolated in a
# worktree refuses most calls that source a file.
# rv_edit drives one instance Edit dialog through playwright-cli: open the dialog from Settings,
# set fields, Test Connection, Save, and a screenshot after the test.
#   LABEL  lowercase letters, digits and dashes; names the result $RV_ART/logs/edit-LABEL.json
#   JSON   an object, best built with jq -cn so values stay quoted:
#     base    the server's browser URL, from rv_bhost LABEL OFFSET (required)
#     id      the instance id (required)
#     checks  {"missing_enabled": false, ...}   checkbox name to state
#     inputs  {"batch_size": 7, "type": "radarr", ...}   field name to value; a <select> gets
#             selectOption; url and api_key values are set but never echoed back
#     read    ["missing_enabled", ...]   field values to report, read after the changes
#     test    false to skip Test Connection (default true); save false to stop before Save
#     shot    PNG file name under $RV_ART/shots, taken after Test Connection
# Runs playwright-cli session $RV_SESSION from $RV_PW, opening it on first use and logging in as
# admin with RV_PASS when Settings redirects to /login. The session stays open for the next call
# (rv_logs_cards shares it); the caller closes it when done, early stops included:
#   (cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)
# Save stays off until Test Connection
# passes, and Save runs the connection test again on the server, so a fault rule on
# /system/status blocks both. An edit takes effect after the instance's current sleep.
# The parameter file holds the test password: it is written at mode 600 and removed after the call.
# Prints the result JSON (test status and text, saveDisabled, save status and open dialogs).
# Returns 0 when the dialog ran (judge the JSON), 1 when it could not run, 2 on bad arguments.

rv_edit() {  # rv_edit LABEL 'JSON'
  local _rv_label="$1" _rv_json="${2:-}" _rv_code _rv_raw _rv_res _rv_rc
  case "$_rv_label" in
    '' | *[!a-z0-9-]*) echo "rv_edit: LABEL must be lowercase letters, digits and dashes" >&2; return 2 ;;
  esac
  if ! printf '%s' "$_rv_json" | jq -e '(.base | type) == "string" and (.id | type) == "number"' > /dev/null 2>&1; then
    echo "rv_edit: JSON needs base (rv_bhost) and a numeric id" >&2
    return 2
  fi
  [ -f "$RV_BIN/edit-template.js" ] || { echo "rv_edit: no $RV_BIN/edit-template.js" >&2; return 1; }
  _rv_code="$RV_TMP/edit-$RV_AGENT-$_rv_label.js"
  _rv_raw="$RV_TMP/edit-$RV_AGENT-$_rv_label.out"
  # run-code evaluates the file inside parentheses, where a const statement is a syntax error.
  (
    umask 077
    {
      printf '%s' "$_rv_json" | jq -r --arg shots "$RV_ART/shots" \
        '"P = " + (. + {shots: $shots, user: "admin", pass: $ENV.RV_PASS} | tojson) + ","'
      cat "$RV_BIN/edit-template.js"
    } > "$_rv_code"
  ) || { rm -f "$_rv_code"; echo "rv_edit: could not write $_rv_code" >&2; return 1; }
  (builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" --raw run-code --filename="$_rv_code") > "$_rv_raw" 2>&1
  _rv_rc=$?
  if grep -qF 'is not open' "$_rv_raw"; then
    (builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" open > /dev/null 2>&1) \
      || { rm -f "$_rv_code"; echo "rv_edit: could not open playwright-cli session $RV_SESSION" >&2; return 1; }
    (builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" --raw run-code --filename="$_rv_code") > "$_rv_raw" 2>&1
    _rv_rc=$?
  fi
  rm -f "$_rv_code"
  _rv_res="$(jq -c 'if type == "string" then fromjson else . end' "$_rv_raw" 2> /dev/null | head -1)"
  case "$_rv_res" in
    '{'*) ;;
    *)
      echo "rv_edit: no JSON result (playwright-cli exit $_rv_rc); last lines:" >&2
      tail -5 "$_rv_raw" | grep -vF -f <(printf '%s\n' "$RV_PASS") >&2
      return 1
      ;;
  esac
  rm -f "$_rv_raw"
  printf '%s\n' "$_rv_res" | jq . | tee "$RV_ART/logs/edit-$_rv_label.json"
}
