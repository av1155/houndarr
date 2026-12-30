# release-verify functions of the engine scenario's steps, for zsh and bash. Source it after rv.sh
# and form.sh, never execute it:
#   . "$RV_BIN/engine-steps.sh"
# It works on the container form.sh was given ($RV_FORM_CTR) and on engine's own mocks, which step 0
# starts. Every function prints what it read; run the eng_* checks through rv_rec to keep it.
# A verdict line reads "<check>: PASS" or "<check>: FAIL"; the function's exit code says the same.
# Small reads:
#   eng_id NAME                  an instance's id
#   eng_max                      the newest search_log id
#   eng_until COUNT TEXT CAP     wait until TEXT is in the log COUNT times (CAP seconds of wall clock)
#   eng_run NAME                 one Run now, followed to the cycle's last line
#   eng_series NAME HOST/APP     the series each upgrade pass read, one line per cycle. httpx's lines
#                                carry no instance name: no other instance may use that mock app
#   eng_plant ID TYPE KIND ITEM...   plant cooldowns dated now. Item 9999001 is on no list, so the
#                                next refresh must delete it: the control that it judged them
#   eng_cooldowns ID             the item ids of its cooldowns
# Checks:
#   eng_order TYPE               'Chrono TYPE' searches oldest first and asks for that order
#   eng_limit NAME TYPE          a cycle that starts with the hourly limit used up keeps its series
#   eng_limit_empty TYPE         the same with nothing to upgrade in the group: it moves on
#   eng_grouped                  searches by season, artist and author: one cooldown for both passes,
#                                kept through a refresh
#   eng_import                   an imported item waits out the upgrade cooldown
#   eng_readarr_tags             Readarr's tag filters on the upgrade pass
#   eng_whisparr3_order          Whisparr v3's cutoff searches, oldest first
#   eng_budget_add               the four instances of eng_budget
#   eng_budget BROWSER_BASE      the dashboard's Hourly budget bar
#   eng_totals LOGFILE           each "cycle complete" against the passes of its cycle

eng_id() { rv_q "$RV_FORM_CTR" "SELECT id FROM instances WHERE name = '$1'" | jq -r '.[0].id'; }

eng_max() { rv_q "$RV_FORM_CTR" "SELECT COALESCE(MAX(id), 0) n FROM search_log" | jq -r '.[0].n'; }

eng_until() {
  local _e_end=$(($(date -u +%s) + $3))
  while [ "$(rv_count "$RV_FORM_CTR" "$2")" -lt "$1" ]; do
    rv_alive "$RV_FORM_CTR" || return 1
    [ "$(date -u +%s)" -lt "$_e_end" ] || { echo "eng_until: '$2' not seen $1 times in $3 s"; return 1; }
    sleep 1
  done
}

eng_run() {
  local _e_n _e_code
  _e_n="$(rv_count "$RV_FORM_CTR" "[$1] cycle complete")"
  _e_code="$(rv_form_run "$(eng_id "$1")")"
  [ "$_e_code" = 202 ] || { echo "eng_run: Run now on $1 answered $_e_code"; return 1; }
  eng_until $((_e_n + 1)) "[$1] cycle complete" 60 || return 1
  # A Run now joins a manual cycle that has logged its last line but not ended yet.
  sleep 1
}

eng_series() {
  docker logs "$RV_FORM_CTR" 2>&1 | awk -v n="[$1] " -v u="$2/api/v3/episode?" '
    index($0, n "starting upgrade pass") { on = 1; s = "" }
    on && index($0, u) && match($0, /seriesId=[0-9]+/) { s = s " " substr($0, RSTART + 9, RLENGTH - 9) }
    index($0, n "upgrade pass complete") { if (on) print "cycle series:" s; on = 0 }'
}

eng_plant() {
  local _e_id="$1" _e_type="$2" _e_kind="$3" _e_item
  shift 3
  for _e_item in "$@"; do
    rv_x "$RV_FORM_CTR" "INSERT OR IGNORE INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at) VALUES ($_e_id, $_e_item, '$_e_type', '$_e_kind', strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')" > /dev/null
  done
}

eng_cooldowns() { _eng_cooldowns "$1" | jq -c 'map(.i)'; }

_eng_rows() {  # _eng_rows ID AFTER_ROW [KIND]: item rows as JSON, oldest first
  rv_q "$RV_FORM_CTR" "SELECT item_id AS i, search_kind AS k, action AS a, reason AS r FROM search_log WHERE instance_id = $1 AND id > $2 AND item_id IS NOT NULL ${3:+AND search_kind = '$3'} ORDER BY id"
}

_eng_cooldowns() {  # _eng_cooldowns ID: its cooldowns as JSON
  rv_q "$RV_FORM_CTR" "SELECT item_id AS i, search_kind AS k, searched_at AS t FROM cooldowns WHERE instance_id = $1 ORDER BY item_id"
}

_eng_offset() {  # _eng_offset ID: upgrade_series_offset
  rv_q "$RV_FORM_CTR" "SELECT upgrade_series_offset so FROM instances WHERE id = $1" | jq -r '.[0].so'
}

_eng_refresh() {  # _eng_refresh ID: Disable and Enable, which refreshes at once and starts a cycle 10 s later
  local _e_n
  _e_n="$(rv_count "$RV_FORM_CTR" "reconciled cooldowns for instance $1:")"
  echo "toggles $(rv_form_toggle "$1") $(rv_form_toggle "$1")"
  eng_until $((_e_n + 1)) "reconciled cooldowns for instance $1:" 30 || return 1
  docker logs "$RV_FORM_CTR" 2>&1 | grep -F "reconciled cooldowns for instance $1:" | tail -1
}

_eng_verdict() {  # _eng_verdict CHECK GOT WANT
  if [ "$2" = "$3" ]; then
    echo "$1: PASS"
  else
    printf '%s: FAIL\n  got  %s\n  want %s\n' "$1" "$2" "$3"
    return 1
  fi
}

eng_order() {
  local _e_key _e_v=3 _e_m _e_got _e_asked
  case "$1" in lidarr | readarr) _e_v=1 ;; esac
  _e_m="$(rv_n engine-mock)"
  _e_key="$(sed -n 's/.*_WANTED_SORT_KEY: ClassVar\[str\] = "\([^"]*\)".*/\1/p' "$RV_WT/src/houndarr/clients/$1.py")"
  _eng_rows "$(eng_id "Chrono $1")" 0 cutoff > "$RV_TMP/eng-order-rows"
  rv_mcall "$_e_m" GET "/$1/api/v$_e_v/wanted/cutoff?page=1&pageSize=2000&sortKey=$_e_key&sortDirection=ascending" | jq -c '[.records[].id]' > "$RV_TMP/eng-order-list"
  # Houndarr's requests for the list, without the read above, and those with another key or direction.
  _e_asked="$(docker logs "$_e_m" 2>&1 | grep -oE "/$1/api/v$_e_v/wanted/cutoff\?[^ ]*" | grep -vF 'pageSize=2000&' | awk -v k="sortKey=$_e_key&" '{n++; if (!index($0 "&", k) || !index($0, "sortDirection=ascending")) bad++} END {printf "%d of %d", bad, n}')"
  _e_got="$(jq -cn --slurpfile r "$RV_TMP/eng-order-rows" --slurpfile l "$RV_TMP/eng-order-list" '
    [$r[0][] | select(.a == "searched") | .i] as $s | [$r[0][].i] as $all | ($l[0] | sort) as $plain
    | {searched: $s, in_list_order: ($all == $l[0][:($all | length)]), by_id: ($s == $plain[:($s | length)])}')"
  echo "$1: $_e_got; requests without $_e_key ascending: $_e_asked"
  case "$_e_asked" in '0 of 0') echo "eng_order $1: FAIL, no request seen"; return 1 ;; esac
  _eng_verdict "eng_order $1" "$(printf '%s' "$_e_got" | jq -c '[(.searched | length), .in_list_order, .by_id]') ${_e_asked%% *}" '[5,true,false] 0'
}

eng_limit() {
  local _e_id _e_k _e_got=""
  rv_form_add "$1" "$2" "http://engine-tags:9100/$2" search_order=chronological missing_enabled=off cutoff_enabled=off \
    upgrade_batch_size=1 upgrade_hourly_cap=1 upgrade_series_window_size=3 sleep_interval_mins=60
  eng_until 1 "[$1] cycle complete" 60 || return 1
  _e_id="$(eng_id "$1")"
  for _e_k in 1 2 3 4; do
    if [ "$_e_k" -gt 1 ]; then
      [ "$_e_k" -ne 4 ] || echo "limit off: $(rv_form_upd "$_e_id" upgrade_hourly_cap=0)"
      eng_run "$1" || return 1
    fi
    _e_got="$_e_got$(_eng_offset "$_e_id") "
  done
  eng_series "$1" "engine-tags:9100/$2"
  _e_got="$_e_got$(_eng_rows "$_e_id" 0 | jq -r '[.[] | .a + (if .r then " (" + .r + ")" else "" end)] | join(", ")')"
  _eng_verdict "eng_limit $2" "$_e_got" \
    "3 3 3 6 searched, skipped (upgrade hourly limit reached (1/hr)), skipped (upgrade hourly limit reached (1/hr)), searched"
}

eng_limit_empty() {
  local _e_name="Limit Empty $1" _e_id _e_k _e_got=""
  rv_form_add "$_e_name" "$1" "http://engine-sparse:9100/$1" search_order=chronological missing_enabled=off \
    cutoff_enabled=off upgrade_batch_size=1 upgrade_hourly_cap=1 upgrade_series_window_size=3 sleep_interval_mins=60
  eng_until 1 "[$_e_name] cycle complete" 60 || return 1
  _e_id="$(eng_id "$_e_name")"
  # Nothing on this mock can be upgraded, so the search that uses up the limit has to be planted.
  rv_x "$RV_FORM_CTR" "INSERT INTO search_log (instance_id, item_id, item_type, search_kind, action, cycle_trigger) VALUES ($_e_id, 1, 'episode', 'upgrade', 'searched', 'scheduled')"
  for _e_k in 1 2 3; do
    [ "$_e_k" -eq 1 ] || eng_run "$_e_name" || return 1
    _e_got="$_e_got$(_eng_offset "$_e_id") "
  done
  _e_got="${_e_got}empty x$(rv_count "$RV_FORM_CTR" "[$_e_name] upgrade pool empty, nothing to upgrade")"
  _eng_verdict "eng_limit_empty $1" "$_e_got" "3 6 9 empty x3"
}

eng_grouped() {
  local _e_t _e_mode _e_type _e_id _e_m _e_bad=0 _e_f
  _e_m="$(rv_n engine-tags)"
  _e_f="$RV_TMP/eng-grouped"
  for _e_t in sonarr lidarr readarr; do
    case "$_e_t" in sonarr) _e_mode=season_context ;; lidarr) _e_mode=artist_context ;; *) _e_mode=author_context ;; esac
    rv_mcall "$_e_m" GET "/__commands__/$_e_t" | jq '.commands | length' > "$_e_f-$_e_t-n"
    rv_form_add "Grouped $_e_t" "$_e_t" "http://engine-tags:9100/$_e_t" search_order=chronological upgrade_enabled=off \
      batch_size=3 cutoff_batch_size=3 sleep_interval_mins=60 "${_e_t}_search_mode=$_e_mode" "cutoff_${_e_t}_search_mode=$_e_mode"
  done
  for _e_t in sonarr lidarr readarr; do
    eng_until 1 "[Grouped $_e_t] cycle complete" 60 || return 1
    _e_id="$(eng_id "Grouped $_e_t")"
    _eng_rows "$_e_id" 0 > "$_e_f-$_e_t-first"
    eng_max > "$_e_f-$_e_t-max"
    # An Edit save starts both lists over. Without it a Chronological pass goes past what it has just
    # searched, cooldown or not, and a refresh that lost the cooldowns would not show.
    echo "== $_e_t, edit $(rv_form_upd "$_e_id")"
    _eng_cooldowns "$_e_id" > "$_e_f-$_e_t-kept"
    case "$_e_t" in sonarr) _e_type=episode ;; lidarr) _e_type=album ;; *) _e_type=book ;; esac
    eng_plant "$_e_id" "$_e_type" cutoff 9999001
    _eng_refresh "$_e_id" || return 1
    _eng_cooldowns "$_e_id" > "$_e_f-$_e_t-after"
  done
  for _e_t in sonarr lidarr readarr; do
    eng_until 2 "[Grouped $_e_t] cycle complete" 60 || return 1
    _e_id="$(eng_id "Grouped $_e_t")"
    _eng_rows "$_e_id" "$(cat "$_e_f-$_e_t-max")" > "$_e_f-$_e_t-second"
    rv_mcall "$_e_m" GET "/__commands__/$_e_t" | jq -c --argjson n "$(cat "$_e_f-$_e_t-n")" '[.commands[$n:][].name] | unique' > "$_e_f-$_e_t-cmds"
    jq -cn --slurpfile a "$_e_f-$_e_t-first" --slurpfile b "$_e_f-$_e_t-second" --slurpfile k "$_e_f-$_e_t-kept" \
      --slurpfile r "$_e_f-$_e_t-after" --slurpfile c "$_e_f-$_e_t-cmds" '
      def got($k): [.[] | select(.k == $k and .a == "searched") | .i];
      ($a[0] | got("missing")) as $m | ($a[0] | got("cutoff")) as $c1 | ($b[0] | got("missing") + got("cutoff")) as $s2
      | [$a[0][] | select(.k == "cutoff" and .a == "skipped") | .i] as $sk
      | {missing: $m, cutoff: $c1, met_and_skipped: ($sk - ($sk - $m)), twice: ($c1 - ($c1 - $m)),
         kept: ($k[0] == $r[0]), again: ($s2 - ($s2 - ($m + $c1))), next: $s2, commands: $c[0]}
      | . + {ok: (($m | length) == 3 and ($c1 | length) == 3 and ($m + $c1 | all(. < 0)) and (.met_and_skipped | length) > 0
          and .twice == [] and .kept and .again == [] and ($s2 | length) > 0 and ($c[0] | length) == 1)}' | tee "$_e_f-$_e_t-verdict"
    jq -e .ok "$_e_f-$_e_t-verdict" > /dev/null || _e_bad=1
  done
  [ "$_e_bad" = 0 ] && echo "eng_grouped: PASS" || { echo "eng_grouped: FAIL"; return 1; }
}

eng_import() {
  local _e_m _e_id _e_movie _e_place _e_before _e_got
  _e_m="$(rv_n engine-tags)"
  rv_form_add 'Import Radarr' radarr http://engine-tags:9100/radarr search_order=chronological cutoff_enabled=off \
    batch_size=1 upgrade_batch_size=1 upgrade_hourly_cap=0 sleep_interval_mins=60
  eng_until 1 '[Import Radarr] cycle complete' 60 || return 1
  _e_id="$(eng_id 'Import Radarr')"
  _e_movie="$(_eng_rows "$_e_id" 0 missing | jq -r '[.[] | select(.a == "searched")][0].i')"
  # At page size 1 the fault "leave" on page 2 moves the first missing movie to the finished ones.
  rv_mcall "$_e_m" PUT /__faults__/radarr '{"faults": [{"kind": "missing", "page": 2, "page_size": 1, "op": "leave"}]}' > /dev/null
  rv_mcall "$_e_m" GET '/radarr/api/v3/wanted/missing?page=2&pageSize=1&sortKey=movieMetadata.inCinemas&sortDirection=ascending' > /dev/null
  echo "searched $_e_movie, imported $(rv_mcall "$_e_m" GET /__faults__/radarr | jq -c '[.fired[].left]')"
  _e_place="$(rv_mcall "$_e_m" GET /radarr/api/v3/movie | jq --argjson m "$_e_movie" '[.[] | select(.hasFile and (.movieFile.qualityCutoffNotMet | not)) | .id] | sort | index($m)')"
  rv_x "$RV_FORM_CTR" "UPDATE instances SET upgrade_item_offset = $_e_place WHERE id = $_e_id"
  _e_before="$(_eng_cooldowns "$_e_id" | jq -c --argjson m "$_e_movie" '.[] | select(.i == $m)')"
  eng_max > "$RV_TMP/eng-import-max"
  _eng_refresh "$_e_id" || return 1
  echo "cooldown before $_e_before, after $(_eng_cooldowns "$_e_id" | jq -c --argjson m "$_e_movie" '.[] | select(.i == $m)')"
  _e_got="$(_eng_cooldowns "$_e_id" | jq -c --argjson m "$_e_movie" --argjson b "$_e_before" '.[] | select(.i == $m) | [$b.k, .k, .t == $b.t]')"
  eng_until 2 '[Import Radarr] cycle complete' 60 || return 1
  _e_got="$_e_got $(_eng_rows "$_e_id" "$(cat "$RV_TMP/eng-import-max")" upgrade | jq -c --argjson m "$_e_movie" '[(map(select(.i == $m)) | .[] | .a, .r), (map(select(.a == "searched")) | length)]')"
  _eng_verdict eng_import "$_e_got" '["missing","upgrade",true] ["skipped","on upgrade cooldown (90d)",1]'
}

eng_readarr_tags() {
  local _e_m _e_k _e_id _e_got=""
  _e_m="$(rv_n engine-tags)"
  rv_mcall "$_e_m" PUT /__tags__/readarr "$(rv_mcall "$_e_m" GET /readarr/api/v1/book \
    | jq -c '{tags: [{id: 9, label: "rv-skip"}], items: (map(select(.authorId == 1)) | map({key: (.id | tostring), value: [9]}) | from_entries)}')" > /dev/null
  rv_form_add 'Tag Readarr Out' readarr http://engine-tags:9100/readarr search_order=chronological missing_enabled=off \
    cutoff_enabled=off upgrade_batch_size=5 upgrade_hourly_cap=0 sleep_interval_mins=60 tag_filter_upgrade_exclude=rv-skip
  rv_form_add 'Tag Readarr In' readarr http://engine-tags:9100/readarr search_order=chronological missing_enabled=off \
    cutoff_enabled=off upgrade_batch_size=5 upgrade_hourly_cap=0 sleep_interval_mins=60 tag_filter_include=rv-skip
  # The mock gives author 1 the five books with the lowest ids.
  for _e_k in Out In; do
    eng_until 1 "[Tag Readarr $_e_k] cycle complete" 60 || return 1
    _e_id="$(eng_id "Tag Readarr $_e_k")"
    _eng_rows "$_e_id" 0 | jq -c --arg k "$_e_k" '{filter: $k, searched: [.[] | select(.a == "searched") | .i], skipped: [.[] | select(.a == "skipped") | [.i, .r]]}'
    _e_got="$_e_got$(_eng_rows "$_e_id" 0 | jq -c '[.[] | {a, r, tagged: (.i < 5005)}] | unique | map([.a, .r, .tagged])') "
  done
  _eng_verdict eng_readarr_tags "$_e_got" \
    '[["searched",null,false],["skipped","tag filter (excluded tag)",true]] [["searched",null,true],["skipped","tag filter (no included tag)",false]] '
}

eng_whisparr3_order() {
  local _e_got _e_want _e_plain
  rv_form_add 'Chrono Whisparr3' whisparr_v3 http://engine-mock:9100/whisparr_v3 search_order=chronological \
    missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60
  eng_until 1 '[Chrono Whisparr3] cycle complete' 60 || return 1
  _e_got="$(_eng_rows "$(eng_id 'Chrono Whisparr3')" 0 | jq -c 'map(select(.a == "searched") | .i)')"
  rv_mcall "$(rv_n engine-mock)" GET /whisparr_v3/api/v3/movie | jq -c '[.[] | select(.hasFile and .movieFile.qualityCutoffNotMet)]' > "$RV_TMP/eng-v3"
  _e_want="$(jq -c 'sort_by(.releaseDate, .id) | map(.id)[:5]' "$RV_TMP/eng-v3")"
  _e_plain="$(jq -c 'map(.id)[:5]' "$RV_TMP/eng-v3")"
  echo "searched $_e_got, oldest first $_e_want, library order $_e_plain"
  [ "$_e_want" != "$_e_plain" ] || { echo "eng_whisparr3_order: INCONCLUSIVE, the library is in date order"; return 1; }
  _eng_verdict eng_whisparr3_order "$_e_got" "$_e_want"
}

eng_budget_add() {
  local _e_url=http://engine-small:9100/radarr _e_s='sleep_interval_mins=60'
  rv_form_add 'Budget Sum' radarr "$_e_url" "$_e_s" batch_size=1 hourly_cap=4 cutoff_batch_size=1 cutoff_hourly_cap=1 upgrade_batch_size=1 upgrade_hourly_cap=9
  rv_form_add 'Budget None' radarr "$_e_url" "$_e_s" missing_enabled=off hourly_cap=4 cutoff_batch_size=1 cutoff_hourly_cap=0 upgrade_enabled=off
  rv_form_add 'Budget Missing' radarr "$_e_url" "$_e_s" batch_size=1 hourly_cap=0 cutoff_enabled=off upgrade_enabled=off
  rv_form_add 'Budget Off' radarr "$_e_url" "$_e_s" missing_enabled=off hourly_cap=4 cutoff_enabled=off upgrade_enabled=off
  eng_until 1 '[Budget None] cutoff pass complete' 60 && eng_until 1 '[Budget Sum] cycle complete' 60
}

eng_budget() {  # eng_budget BROWSER_BASE
  local _e_f="$RV_ART/logs/engine-budget-cards.txt" _e_got
  RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/page-read.sh" engine-budget "$1" / cards article > "$_e_f" 2>&1 || { tail -3 "$_e_f"; return 1; }
  _e_got="$(sed '/^page-read: /d' "$_e_f" | jq -r '[.cards[].text | capture("(?<n>Budget (Sum|None|Missing|Off)) .*Hourly budget (?<b>Unlimited|Off|[0-9]+ / [0-9]+)")] | sort_by(.n) | map("\(.n | ltrimstr("Budget ")): \(.b)") | join(", ")')"
  _eng_verdict eng_budget "$_e_got" 'Missing: Unlimited, None: Unlimited, Off: Off, Sum: 3 / 10'
}

eng_totals() {
  awk '
    /^INFO: +\[/ {
      name = $0; sub(/^INFO: +\[/, "", name); sub(/\] .*/, "", name)
      text = $0; sub(/^INFO: +\[[^]]*\] /, "", text)
      if (text ~ /^starting search cycle/) { open[name] = 1; sum[name] = 0; starts++ }
      else if (text ~ /^(missing|cutoff|upgrade) pass complete: [0-9]+ searched/) {
        split(text, w, " ")
        if (open[name]) sum[name] += w[4]; else late++
      }
      else if (text ~ /^cycle complete: [0-9]+ searched/) {
        split(text, w, " ")
        if (sum[name] == w[3]) ok++; else wrong++
        open[name] = 0
      }
    }
    END {
      printf "cycles started %d, total equals its passes %d, differs %d, passes that end after the total %d\n", starts, ok, wrong, late
      exit !(ok > 0 && wrong == 0 && late == 0)
    }' "$1"
}
