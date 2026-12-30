# release-verify functions of the real-sonarr scenario, for zsh and bash. Source it after rv.sh and
# form.sh, never execute it:   . "$RV_BIN/real-sonarr.sh"
# Sonarr is asked from inside its own container with the key from its config.xml, so no key reaches
# an argument list, a file or the output. rs_key alone copies one, into a 600-mode file.
#   rs_api CONTAINER METHOD PATH [-]   one request to /api/v3/PATH; "-" sends stdin as the JSON body,
#                                      every other call needs < /dev/null
#   rs_up CONTAINER                    wait up to 90 s until Sonarr answers with its own key
#   rs_page CONTAINER                  PASS when the version that runs is the compatibility page's
#   rs_key CONTAINER FILE              save the key to FILE; prints its length
#   rs_new_key CONTAINER               give Sonarr a new key in config.xml and restart it
#   rs_allow CONTAINER HOSTS           set Allowed Hosts through Sonarr's API and restart it
#   rs_ask TYPE URL KEYFILE            Houndarr's connection test; prints status and text
#   rs_till SECONDS COMMAND...         run COMMAND every 4 s until it succeeds (150 at most a call)
#   rs_cycles N NAME...                true once every NAME has started N cycles
#   rs_rows AFTER                      error and info rows newer than row AFTER, one line per text,
#                                      with the place of a line break and of an address (0: none)
#   rs_max                             the newest search_log id
#   rs_id NAME                         an instance's id
#   rs_seen N AFTER TEXT [TIMES]       true once N instances have TIMES (1) rows LIKE TEXT newer than AFTER
#   rs_found                           what the Lib and Tag instances searched, and their cooldowns
#   rs_show CONTAINER                  add one ended show of five episodes, tagged rv-skip, no search.
#                                      Sonarr reads its details from its own metadata service
#   rs_seed CONTAINER                  stop Sonarr, run real-sonarr-seed.py on its database, start it
#   rs_lists CONTAINER                 Sonarr's own episode, file, missing and cutoff counts
#   rs_commands CONTAINER              the search commands Sonarr holds, one line each
#   rs_leak KEYFILE...                 lines holding each key, on every page, in the log and the rows
# They read the Houndarr container, base URL and jar that form.sh was given.

rs_api() {
  docker exec -i "$1" sh -c 'k=$(sed -n "s/.*<ApiKey>\(.*\)<\/ApiKey>.*/\1/p" /config/config.xml)
    if [ "$3" = - ]; then
      curl -s -X "$1" -H "X-Api-Key: $k" -H "Content-Type: application/json" --data-binary @- "http://localhost:8989/api/v3/$2"
    else
      curl -s -X "$1" -H "X-Api-Key: $k" "http://localhost:8989/api/v3/$2"
    fi' sh "$2" "$3" "${4:-}"
}

rs_up() {
  local _s_end=$(($(date -u +%s) + 90)) _s_v
  while [ "$(date -u +%s)" -lt "$_s_end" ]; do
    _s_v="$(rs_api "$1" GET system/status < /dev/null 2> /dev/null | jq -r '.version // empty' 2> /dev/null)"
    [ -z "$_s_v" ] || { echo "$1 up, version $_s_v"; return 0; }
    sleep 2
  done
  echo "$1 did not answer within 90 s: $(rv_exit "$1")"
  return 1
}

rs_page() {
  local _s_v _s_page
  _s_v="$(rs_api "$1" GET system/status < /dev/null | jq -r '.version // empty')"
  _s_page="$(sed -n 's/^| Sonarr |[^|]*|\(.*\)|$/\1/p' "$RV_DOCS/reference/compatibility.md" | grep -oE '[0-9]+(\.[0-9]+)+')"
  # The page may leave out the last numbers of a version.
  case "$_s_v." in
    "${_s_page:-none}."*) echo "PASS  the compatibility page names the Sonarr that runs: $_s_v" ;;
    *) echo "FAIL  the compatibility page names Sonarr ${_s_page:-none}, and ${_s_v:-none} runs"; return 1 ;;
  esac
}

rs_key() {
  (umask 077 && docker exec "$1" sed -n 's/.*<ApiKey>\(.*\)<\/ApiKey>.*/\1/p' /config/config.xml | tr -d '\r\n' > "$2")
  echo "$1: key of $(wc -c < "$2" | tr -d ' ') bytes"
}

rs_new_key() {
  docker exec -u abc "$1" sh -c 'n=$(tr -d - < /proc/sys/kernel/random/uuid); sed -i "s|<ApiKey>[^<]*</ApiKey>|<ApiKey>$n</ApiKey>|" /config/config.xml'
  docker restart -t 30 "$1" > /dev/null
  rs_up "$1"
}

rs_allow() {
  rs_api "$1" GET config/host < /dev/null | jq --arg h "$2" '.allowedHosts = $h' | rs_api "$1" PUT config/host/1 - \
    | jq -c 'if type == "array" then {refused: map(.errorMessage)} else {allowedHosts} end'
  docker restart -t 30 "$1" > /dev/null
  rs_up "$1"
}

rs_ask() {
  local _s_h
  _s_h="$(rv_req POST "$RV_FORM_BASE" "$RV_FORM_JAR" /settings/instances/test-connection --data-urlencode "type=$1" --data-urlencode "url=$2" --data-urlencode "api_key@$3")"
  echo "$1: $_s_h $("$RV_WT/.venv/bin/python" -c 'import html, re, sys; print(" ".join(html.unescape(re.sub("<[^>]*>", " ", sys.stdin.read())).split()))' < "$RV_BODY")"
}

rs_till() {
  local _s_end=$(($(date -u +%s) + $1))
  shift
  until "$@"; do
    rv_alive "$RV_FORM_CTR" || return 1
    [ "$(date -u +%s)" -lt "$_s_end" ] || { echo "rs_till: not met in time: $*"; return 1; }
    sleep 4
  done
}

rs_cycles() {
  local _s_n="$1" _s_i
  shift
  for _s_i in "$@"; do
    [ "$(rv_count "$RV_FORM_CTR" "[$_s_i] starting search cycle")" -ge "$_s_n" ] || return 1
  done
}

rs_max() { rv_q "$RV_FORM_CTR" "SELECT COALESCE(MAX(id), 0) n FROM search_log" | jq -r '.[0].n'; }

rs_id() { rv_q "$RV_FORM_CTR" "SELECT id FROM instances WHERE name = '$1'" | jq -r '.[0].id'; }

rs_seen() {
  [ "$(rv_q "$RV_FORM_CTR" "SELECT COUNT(*) n FROM (SELECT instance_id FROM search_log WHERE message LIKE '$3' AND id > $2 GROUP BY 1 HAVING COUNT(*) >= ${4:-1})" | jq -r '.[0].n')" -ge "$1" ]
}

rs_found() {
  rv_q "$RV_FORM_CTR" "SELECT i.name, s.search_kind, s.item_id, s.action, COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE (i.name LIKE 'Lib%' OR i.name LIKE 'Tag%') AND s.action IN ('searched', 'error') GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3" | jq -c '.[]'
  rv_q "$RV_FORM_CTR" "SELECT i.name, k.search_kind, k.item_id, k.searched_at FROM cooldowns k JOIN instances i ON i.id = k.instance_id WHERE i.name LIKE 'Lib%' OR i.name LIKE 'Tag%' ORDER BY 1, 2, 3" | jq -c '.[]'
}

rs_rows() {
  rv_q "$RV_FORM_CTR" "SELECT i.name, s.action, s.search_kind, COUNT(*) n, instr(s.message, char(10)) AS line_break, instr(s.message, '://') AS address, s.message FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE s.id > $1 AND s.action IN ('error', 'info') GROUP BY 1, 2, 3, 7 ORDER BY MIN(s.id)" | jq -c '.[]'
}

rs_show() {
  local _s_tag
  docker exec "$1" sh -c 'mkdir -p /config/media && chmod 777 /config/media'
  echo '{"path": "/config/media"}' | rs_api "$1" POST rootfolder - > /dev/null
  _s_tag="$(echo '{"label": "rv-skip"}' | rs_api "$1" POST tag - | jq .id)"
  rs_api "$1" GET qualityprofile/4 < /dev/null | jq '.upgradeAllowed = true' | rs_api "$1" PUT qualityprofile/4 - | jq -c '{profile: .name, upgradeAllowed}'
  rs_api "$1" GET 'series/lookup?term=tvdb:360893' < /dev/null \
    | jq --argjson tag "$_s_tag" '.[0] | .seasons |= map(.monitored = (.seasonNumber > 0))
        | . + {qualityProfileId: 4, languageProfileId: 1, rootFolderPath: "/config/media", monitored: true,
               seasonFolder: true, tags: [$tag],
               addOptions: {monitor: "all", searchForMissingEpisodes: false, searchForCutoffUnmetEpisodes: false}}' \
    | rs_api "$1" POST series - | jq -c 'if type == "array" then map(.errorMessage) else {id, title, monitored, tags} end'
}

rs_seed() {
  docker stop -t 30 "$1" > /dev/null
  docker run --rm -i --volumes-from "$1" --entrypoint python "$RV_IMAGE" - < "$RV_BIN/real-sonarr-seed.py"
  docker start "$1" > /dev/null
  rs_up "$1"
}

rs_lists() {
  local _s_k
  rs_api "$1" GET 'episode?seriesId=1' < /dev/null \
    | jq -c '[.[] | select(.monitored and .seasonNumber == 1)] | {episodes: length, with_file: map(select(.hasFile)) | length, ids: map(.id)}'
  for _s_k in missing cutoff; do
    echo "$_s_k $(rs_api "$1" GET "wanted/$_s_k?page=1&pageSize=1&monitored=true&sortKey=airDateUtc&sortDirection=ascending" < /dev/null | jq -c .totalRecords)"
  done
}

rs_commands() {
  rs_api "$1" GET command < /dev/null \
    | jq -c '[.[] | select(.name | test("^(Episode|Season|Series)Search$"))] | sort_by(.id)[]
        | {name, status, episodeIds: .body.episodeIds, seriesId: .body.seriesId, seasonNumber: .body.seasonNumber}'
}

rs_leak() {
  local _s_p _s_h _s_k _s_n
  for _s_p in / /settings /logs '/api/logs?limit=5000' /api/status \
    $(rv_q "$RV_FORM_CTR" 'SELECT id FROM instances ORDER BY id' | jq -r '.[] | "/settings/instances/\(.id)/edit"'); do
    _s_h="$(rv_req GET "$RV_FORM_BASE" "$RV_FORM_JAR" "$_s_p")"
    _s_n=0
    for _s_k in "$@"; do _s_n=$((_s_n + $(grep -cF -f "$_s_k" "$RV_BODY"))); done
    echo "$_s_h $_s_p keys=$_s_n names=$(grep -cE 'Real[34]|Lib[34]|Tag[34]' "$RV_BODY") hidden=$(grep -cF __UNCHANGED__ "$RV_BODY")"
  done
  for _s_k in "$@"; do
    echo "$(basename "$_s_k"): log $(docker logs "$RV_FORM_CTR" 2>&1 | grep -cF -f "$_s_k") rows $(rv_q "$RV_FORM_CTR" 'SELECT * FROM search_log' | grep -cF -f "$_s_k")"
  done
}
