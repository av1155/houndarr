# release-verify names and functions of the outages-masking scenario, for zsh and bash. Source it
# after rv.sh, never execute it:   . "$RV_BIN/outages.sh"
# It sets the scenario's names ($c, $net, $mock, $faults, $tagged, $base, $web, $jar and the
# sentinel $S), loads edit.sh, logs-cards.sh and form.sh for $c, and defines:
#   out_max                          the newest search_log id
#   out_rows N SQL                   wait until SQL's column n reaches N, 145 s at most
#   out_log N TEXT SINCE             the same for TEXT in the container log since SINCE
#   out_since                        a start time for out_log that no earlier line shares
#   out_down N                       wait until N instances wrote an outage row after $RV_TMP/out-mark
#   out_retrying N SINCE             wait until N instances found their app unreachable since SINCE
#   out_rules 'JSON'                 replace the runner's fault rules, with the time
#   out_hits                         the rules with their hit counts, the control that they were met
#   out_tag STATUS                   Tagged's /tag answers STATUS; 200 restores its label
#   out_pill ID                      the status pill of one row of the Settings page
#   out_above ID                     Tagged's rows newer than row ID
#   out_leak LABEL [CONTAINER JAR WORD [stored]]   how often WORD (default the sentinel) and [secure]
#                                    show on every surface that prints a row or an address. With
#                                    "stored" the table holds WORD on purpose and is the control.
#                                    Saved as $RV_ART/logs/out-leak-LABEL.txt; exit 1 when WORD shows
#                                    or a surface was not read
#   out_refuse LABEL RULES           arm RULES, one Run now (on Queue, id 4), then its error rows and
#                                    what the container log got
# out_rows, out_log, out_down and out_retrying return 1 at the cap: call them again until they
# reach N.

# shellcheck shell=bash disable=SC1091,SC2034
c="$(rv_n out)"
net="$(rv_n out-net)"
mock="$(rv_n out-mock)"
faults="$(rv_n out-faults)"
tagged="$(rv_n out-tagged)"
base="$(rv_url 11)"
web="$(rv_bhost out 11)"
jar="$(rv_jar out)"
# Missing before step 1 has written it.
S="$(cat "$RV_TMP/out-sentinel" 2> /dev/null)"
. "$RV_BIN/edit.sh"
. "$RV_BIN/logs-cards.sh"
. "$RV_BIN/form.sh" "$c" "$base" "$jar"

out_max() { rv_q "$c" "SELECT COALESCE(MAX(id), 0) n FROM search_log" | jq -r '.[0].n'; }

out_rows() {
  local _o_end=$(($(date -u +%s) + 145)) _o_n
  while :; do
    _o_n="$(rv_q "$c" "$2" | jq -r '.[0].n // 0')"
    [ "${_o_n:-0}" -lt "$1" ] || break
    rv_alive "$c" || return 1
    [ "$(date -u +%s)" -lt "$_o_end" ] || break
    sleep 3
  done
  echo "$_o_n of $1 at $(rv_now)"
  [ "${_o_n:-0}" -ge "$1" ]
}

out_log() {
  local _o_end=$(($(date -u +%s) + 145)) _o_n
  while :; do
    _o_n="$(docker logs --since "$3" "$c" 2>&1 | grep -cF -- "$2")"
    [ "$_o_n" -lt "$1" ] || break
    rv_alive "$c" || return 1
    [ "$(date -u +%s)" -lt "$_o_end" ] || break
    sleep 3
  done
  echo "log '$2' x$_o_n, want $1, at $(rv_now)"
  [ "$_o_n" -ge "$1" ]
}

# docker logs --since goes by the second.
out_since() {
  sleep 1
  rv_now
}

out_down() { out_rows "$1" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND message LIKE 'Could not reach %'"; }

out_retrying() {
  local _o_end=$(($(date -u +%s) + 145)) _o_n
  while :; do
    _o_n="$(docker logs --since "$2" "$c" 2>&1 | grep -F 'Supervisor: could not reach ' | grep -o "'[^']*'" | sort -u | grep -c .)"
    [ "$_o_n" -lt "$1" ] || break
    rv_alive "$c" || return 1
    [ "$(date -u +%s)" -lt "$_o_end" ] || break
    sleep 5
  done
  echo "$_o_n of $1 instances retried since $2, at $(rv_now)"
  [ "$_o_n" -ge "$1" ]
}

out_rules() {
  echo "rules at $(rv_now): $1"
  rv_mcall "$faults" PUT /__rules__ "$1" > /dev/null
}

out_hits() { rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; }

out_tag() {
  if [ "$1" = 200 ]; then
    rv_mcall "$tagged" PUT /__tags__/sonarr '{"tags": [{"id": 9, "label": "rv-x"}], "items": {}}' > /dev/null
  else
    rv_mcall "$tagged" PUT /__tags__/sonarr "{\"status\": $1}" > /dev/null
  fi
  echo "/tag answers $1 at $(rv_now)"
}

out_pill() {
  rv_req GET "$base" "$jar" /settings > /dev/null
  awk -v id="id=\"instance-row-$1\"" 'index($0, id) {f = 1; next} f && /id="instance-row-/ {exit}
    f && match($0, /status-pill--(error|active|disabled)/) {print substr($0, RSTART, RLENGTH); exit}' "$RV_BODY"
}

out_above() {
  rv_q "$c" "SELECT id, action, reason, message FROM search_log WHERE instance_id = 3 AND id > $1 ORDER BY id" | jq -c '.[]'
}

out_leak() {
  local _o_c="${2:-$c}" _o_j="${3:-$jar}" _o_w="${4:-$S}" _o_kept="${5:-}" _o_u _o_h _o_n _o_sum=0 _o_blind=0 _o_f="$RV_ART/logs/out-leak-$1.txt"
  [ -n "$_o_w" ] || { echo "out_leak: no word to count"; return 1; }
  {
    echo "leak count $1 at $(rv_now), counting the test password"
    echo "control, stored addresses that hold it: $(rv_q "$_o_c" "SELECT COUNT(*) n FROM instances WHERE instr(url, '$_o_w') > 0" | jq -r '.[0].n')"
  } > "$_o_f"
  for _o_u in log rows / /api/status '/logs?hide_system=false' '/api/logs/partial?hide_system=false' '/api/logs?limit=5000&hide_system=false' /settings; do
    _o_h=""
    case "$_o_u" in
      log) docker logs "$_o_c" > "$RV_BODY" 2>&1 || _o_blind=1 ;;
      rows) rv_q "$_o_c" "SELECT * FROM search_log" > "$RV_BODY" || _o_blind=1 ;;
      *) _o_h="$(rv_req GET "$base" "$_o_j" "$_o_u")"; [ "$_o_h" = 200 ] || _o_blind=1; _o_h=" http $_o_h" ;;
    esac
    _o_n="$(grep -oF -- "$_o_w" "$RV_BODY" | grep -c .)"
    if [ "$_o_u" = rows ] && [ "$_o_kept" = stored ]; then
      echo "control, the password in the stored rows: $_o_n" >> "$_o_f"
      [ "$_o_n" -gt 0 ] || { echo "out_leak: the control holds no password"; return 1; }
      continue
    fi
    _o_sum=$((_o_sum + _o_n))
    echo "$_o_u:$_o_h password $_o_n, [secure] $(grep -oF '[secure]' "$RV_BODY" | grep -c .)" >> "$_o_f"
  done
  cat "$_o_f"
  [ "$_o_sum" -eq 0 ] || { echo "out_leak: FAIL, the password shows"; return 1; }
  [ "$_o_blind" = 0 ] || { echo "out_leak: a surface was not read: log in and repeat it"; return 1; }
}

out_refuse() {
  local _o_m _o_t
  _o_t="$(out_since)"
  _o_m="$(out_max)"
  out_rules "$2"
  echo "== $1: run now $(rv_form_run 4)"
  out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $_o_m AND instance_id = 4 AND action = 'error'"
  sleep 1
  rv_q "$c" "SELECT search_kind, COUNT(*) n, MAX(instr(message, char(10))) AS line_break, message FROM search_log WHERE id > $_o_m AND instance_id = 4 AND action = 'error' GROUP BY 1, 4" | jq -c '.[]'
  docker logs --since "$_o_t" "$c" 2>&1 | grep -vE '^(INFO|DEBUG):' | cut -c1-240 | sort | uniq -c | head -12
  echo "log lines without a level x$(docker logs --since "$_o_t" "$c" 2>&1 | grep -vcE '^(INFO|WARNING|ERROR|DEBUG|CRITICAL):'), rules $(out_hits)"
}
