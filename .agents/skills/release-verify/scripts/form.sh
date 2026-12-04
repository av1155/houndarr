# release-verify instance form helpers, for zsh and bash. Source it after rv.sh, never execute it:
#   . "$RV_BIN/form.sh" CONTAINER BASE JAR
# Full tier only: a session isolated in a worktree refuses most calls that source a file.
# CONTAINER is a Houndarr container, BASE its rv_url, JAR a cookie jar logged in to it (rv_login).
# They stay in RV_FORM_CTR, RV_FORM_BASE and RV_FORM_JAR; give all three every time you source it.
# Defines:
#   rv_form_add NAME TYPE URL [field=value|field@FILE ...]  add an instance with any form field;
#                                prints the HTTP status (200 saved, 422 refused), then its id and name
#   rv_form_upd ID [field=value|field@FILE ...]  save the stored row back through Edit with the
#                                changes; prints the status
#   rv_form_run ID               Run now; prints the status (202 accepted)
#   rv_form_toggle ID            flip Enabled; prints the status
#   rv_form_inst [WHERE]         one compact JSON line per instance: passes, batches, sleep,
#                                cooldown, order, offsets and tag excludes
# form.py builds each body from the route's own Form() fields at the commit under test; booleans
# take on/off, and field@FILE reads a value such as a real API key from a file. An add starts from
# rv_add's fast-cycle values. Every save sends connection_verified=true, so the server tests the
# connection first. An Edit save resets the missing and cutoff page offsets to 1 and neither
# restarts the instance's loop nor runs a prime refresh; Enable does both. The body file is
# deleted after each POST.

if [ "$#" -ge 3 ]; then
  RV_FORM_CTR="$1"
  RV_FORM_BASE="$2"
  RV_FORM_JAR="$3"
fi

_rv_form_ready() {
  if [ -z "${RV_FORM_CTR:-}" ] || [ -z "${RV_FORM_BASE:-}" ] || [ -z "${RV_FORM_JAR:-}" ]; then
    echo "form.sh: source it as . \"\$RV_BIN/form.sh\" CONTAINER BASE JAR" >&2
    return 1
  fi
}

_rv_form_post() {  # _rv_form_post URL_PATH BODY_FILE
  rv_req POST "$RV_FORM_BASE" "$RV_FORM_JAR" "$1" \
    -H 'Content-Type: application/x-www-form-urlencoded' --data-binary "@$2"
  rm -f "$2"
}

rv_form_add() {
  _rv_form_ready || return 1
  local _rv_f="$RV_TMP/form-$RV_AGENT.txt" _rv_name
  _rv_name="$(printf '%s' "$1" | sed "s/'/''/g")"
  "$RV_WT/.venv/bin/python" "$RV_BIN/form.py" add "$@" > "$_rv_f" || { rm -f "$_rv_f"; return 1; }
  _rv_form_post /settings/instances "$_rv_f"
  rv_q "$RV_FORM_CTR" "SELECT id, name FROM instances WHERE name = '$_rv_name'" | jq -c '.[]'
}

rv_form_upd() {
  _rv_form_ready || return 1
  local _rv_f="$RV_TMP/form-$RV_AGENT.txt" _rv_id="$1"
  shift
  rv_q "$RV_FORM_CTR" "SELECT * FROM instances WHERE id = $_rv_id" \
    | "$RV_WT/.venv/bin/python" "$RV_BIN/form.py" upd "$@" > "$_rv_f" || { rm -f "$_rv_f"; return 1; }
  _rv_form_post "/settings/instances/$_rv_id" "$_rv_f"
}

rv_form_run() {
  _rv_form_ready || return 1
  rv_req POST "$RV_FORM_BASE" "$RV_FORM_JAR" "/api/instances/$1/run-now"
}

rv_form_toggle() {
  _rv_form_ready || return 1
  rv_req POST "$RV_FORM_BASE" "$RV_FORM_JAR" "/settings/instances/$1/toggle-enabled"
}

rv_form_inst() {
  _rv_form_ready || return 1
  rv_q "$RV_FORM_CTR" "SELECT id, name, type, enabled, search_order AS ord, missing_enabled AS m, cutoff_enabled AS c, upgrade_enabled AS u, batch_size AS b, cutoff_batch_size AS cb, upgrade_batch_size AS ub, sleep_interval_mins AS sl, cooldown_days AS cd, upgrade_series_window_size AS w, missing_page_offset AS mpo, cutoff_page_offset AS cpo, upgrade_item_offset AS io, upgrade_series_offset AS so, tag_filter_missing_exclude AS tme, tag_filter_cutoff_exclude AS tce, tag_filter_upgrade_exclude AS tue, url FROM instances ${1:-} ORDER BY id" \
    | jq -c '.[]'
}
