# release-verify Logs-card reader, for zsh and bash. Source it after rv.sh, never execute it:
#   . "$RV_BIN/logs-cards.sh"; rv_logs_cards LABEL BASE 'PATH?QUERY' [SHOT [dashboard]]
# It defines rv_logs_cards only and sets no shell option. Full tier only: a session isolated in
# a worktree refuses most calls that source a file.
#   LABEL  lowercase letters, digits and dashes; names the result $RV_ART/logs/logs-LABEL.json
#   BASE   the server's browser URL, from rv_bhost LABEL OFFSET
#   PATH   the Logs page path and query, such as '/logs?hide_system=false'
#   SHOT   full-page PNG name under $RV_ART/shots ('' for none)
#   dashboard  first open the dashboard: its banner rows and every link to /logs are reported,
#          and with SHOT it is saved as dashboard-SHOT
# Reports each card (class, outcome, trigger, label, meta, pill, up to 30 entries), the Hide
# system switch and the final URL. Runs playwright-cli session $RV_SESSION from $RV_PW, opening
# it on first use and logging in as admin with RV_PASS when the server asks. The session stays
# open for the next call (rv_edit shares it); the caller closes it when done, early stops included:
#   (cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)
# The parameter file holds the test password: it is written at mode 600 and removed after the
# call. About 3 to 8 s.
# Returns 0 when the page was read (judge the JSON), 1 when it could not be, 2 on bad arguments.

rv_logs_cards() {  # rv_logs_cards LABEL BASE PATH [SHOT [dashboard]]
  local _rv_label="$1" _rv_base="${2:-}" _rv_upath="${3:-}" _rv_shot="${4:-}" _rv_dash=false
  local _rv_code _rv_raw _rv_res _rv_rc
  case "$_rv_label" in
    '' | *[!a-z0-9-]*) echo "rv_logs_cards: LABEL must be lowercase letters, digits and dashes" >&2; return 2 ;;
  esac
  case "$_rv_upath" in
    /*) ;;
    *) echo "rv_logs_cards: PATH must start with /" >&2; return 2 ;;
  esac
  [ -n "$_rv_base" ] || { echo "rv_logs_cards: BASE is empty (rv_bhost LABEL OFFSET)" >&2; return 2; }
  [ "${5:-}" = dashboard ] && _rv_dash=true
  [ -f "$RV_BIN/logs-cards.js" ] || { echo "rv_logs_cards: no $RV_BIN/logs-cards.js" >&2; return 1; }
  _rv_code="$RV_TMP/logs-$RV_AGENT-$_rv_label.js"
  _rv_raw="$RV_TMP/logs-$RV_AGENT-$_rv_label.out"
  # run-code evaluates the file inside parentheses, where a const statement is a syntax error.
  (
    umask 077
    {
      jq -rn --arg base "$_rv_base" --arg path "$_rv_upath" --arg shot "$_rv_shot" \
        --arg shots "$RV_ART/shots" --argjson dashboard "$_rv_dash" \
        '"P = " + ({base: $base, path: $path, shot: $shot, shots: $shots, dashboard: $dashboard,
          user: "admin", pass: $ENV.RV_PASS} | tojson) + ","'
      cat "$RV_BIN/logs-cards.js"
    } > "$_rv_code"
  ) || { rm -f "$_rv_code"; echo "rv_logs_cards: could not write $_rv_code" >&2; return 1; }
  (builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" --raw run-code --filename="$_rv_code") > "$_rv_raw" 2>&1
  _rv_rc=$?
  if grep -qF 'is not open' "$_rv_raw"; then
    (builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" open > /dev/null 2>&1) \
      || { rm -f "$_rv_code"; echo "rv_logs_cards: could not open playwright-cli session $RV_SESSION" >&2; return 1; }
    (builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" --raw run-code --filename="$_rv_code") > "$_rv_raw" 2>&1
    _rv_rc=$?
  fi
  rm -f "$_rv_code"
  _rv_res="$(jq -c 'if type == "string" then fromjson else . end' "$_rv_raw" 2> /dev/null | head -1)"
  case "$_rv_res" in
    '{'*) ;;
    *)
      echo "rv_logs_cards: no JSON result (playwright-cli exit $_rv_rc); last lines:" >&2
      tail -5 "$_rv_raw" | grep -vF -f <(printf '%s\n' "$RV_PASS") >&2
      return 1
      ;;
  esac
  rm -f "$_rv_raw"
  printf '%s\n' "$_rv_res" | jq . | tee "$RV_ART/logs/logs-$_rv_label.json"
}
