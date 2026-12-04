# Real Sonarr 3 and 4

| Field | Value |
|---|---|
| Id | `real-sonarr` |
| Runs | when `select.sh "$RV_RANGE"` prints `real-sonarr` on its `FULL:` line (the `full:real-sonarr` globs in `scripts/triggers.tsv`: `src/houndarr/clients/sonarr.py`, `src/houndarr/clients/_wire_models/*`, `src/houndarr/engine/adapters/sonarr.py`), or when the matrix gives it a row that depends on a real Sonarr build; and only after the user's yes to start real Sonarr containers and to pull any image that is not local |
| Inputs from other scenarios | the user's yes, through the main session, naming the two Sonarr images |
| Port offsets | 17 for Houndarr: curl uses `$(rv_url 17)`, a browser `$(rv_bhost rs 17)` (host label `rs`). The Sonarr containers publish no port |
| Network and mocks | `$(rv_n rs-net)`, with `$(rv_n rs-sonarr3)` (alias `rs-sonarr3`) and `$(rv_n rs-sonarr4)` (alias `rs-sonarr4`); no mock |
| Volumes and fixtures | `$(rv_n rs)`, new, for Houndarr. Each Sonarr image declares `VOLUME /config`, so its anonymous volume goes with `docker rm -f -v` at cleanup. The keys live in `$RV_TMP/rs-sonarr3.key` and `$RV_TMP/rs-sonarr4.key` at mode 600 and go with `tmp/` |
| Locks | none |
| Time | about 25 minutes once the images are local: two Sonarr starts under a minute, cycles 5, the probe 1, the outage 4, the key rotation 4, reading 8. 1.14.0 run: 19 minutes; the linuxserver images wrote `config.xml` in 5 s and served the API in 12 s |
| Stop conditions | the Houndarr container exits, restarts or never logs `Application startup complete`; a Sonarr API key in Houndarr's log, its rows or `/api/status` (a credential leak) |
| Bullet rows | what the Sonarr client sends on wanted-list reads (sort key and direction, `includeSeries`) and how a real build answers; Sonarr wire models; the rows a real rejected key and a real outage write; anything the mock cannot answer the way a real build does |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout; `up C` is true while container C runs, so every wait below also ends when the container it reads stops):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh real-sonarr || exit 1; c="$(rv_n rs)"; base="$(rv_url 17)"; jar="$(rv_jar rs)"; s3="$(rv_n rs-sonarr3)"; s4="$(rv_n rs-sonarr4)"; up() { [ "$(docker inspect -f '{{.State.Status}}' "$1" 2> /dev/null)" = running ]; }; . "$RV_BIN/form.sh" "$c" "$base" "$jar";
```

Real Sonarr containers with empty libraries and no indexers cannot download anything, and they answer a wrong key and a sort request the way a real install does. Houndarr runs at the default log level here: at debug level its log would repeat the stored values, real keys included. Never print a key: it goes from `config.xml` into a 600-mode file, reaches Houndarr through `field@FILE`, and is counted with `grep -cF -f`.

## 1. Images and the user's yes

Pick a Sonarr 3 build, 3.0.10.1567 while the client's docstring in `clients/base.py` still names it as the build whose cutoff list answers 500 without a sort key, and a current Sonarr 4 build. The 1.14.0 run used `lscr.io/linuxserver/sonarr:3.0.10.1567-ls218` and `lscr.io/linuxserver/sonarr:4.0.20.3014-ls6`.

```bash
docker image inspect -f '{{.Id}}' <sonarr3-image> <sonarr4-image>
```

Return NEEDS_USER with both image references, whether each is local, and the reason (the clients changed in this range). Start nothing before the yes, and pull nothing that is not local without it. Below, `<sonarr3-image>` and `<sonarr4-image>` are the approved references.

## 2. Start Sonarr and read its keys

```bash
net="$(rv_n rs-net)"
rv_net "$net" || exit 1
rv_run "$s3" --network "$net" --network-alias rs-sonarr3 -e TZ=UTC <sonarr3-image> > /dev/null || exit 1
rv_run "$s4" --network "$net" --network-alias rs-sonarr4 -e TZ=UTC <sonarr4-image> > /dev/null || exit 1
for s in "$s3" "$s4"; do
  code=""
  for i in $(seq 1 60); do
    up "$s" || { echo "$s stopped: $(rv_exit "$s")"; break; }
    code="$(docker exec "$s" curl -s -o /dev/null -w '%{http_code}' http://localhost:8989/api/v3/system/status 2> /dev/null)"
    [ "$code" = 401 ] && break
    sleep 2
  done
  echo "$s: system/status $code after about $((i * 2)) s"
done
(umask 077 && docker exec "$s3" cat /config/config.xml | sed -n 's/.*<ApiKey>\(.*\)<\/ApiKey>.*/\1/p' | tr -d '\n' > "$RV_TMP/rs-sonarr3.key")
(umask 077 && docker exec "$s4" cat /config/config.xml | sed -n 's/.*<ApiKey>\(.*\)<\/ApiKey>.*/\1/p' | tr -d '\n' > "$RV_TMP/rs-sonarr4.key")
wc -c < "$RV_TMP/rs-sonarr3.key"; wc -c < "$RV_TMP/rs-sonarr4.key"
```

Expect: `system/status` answers 401 on both (up, and refusing a request with no key), and each key file holds 32 bytes.

## 3. Houndarr and four instances

```bash
net="$(rv_n rs-net)"
rv_vol "$c" || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 17):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 120 || exit 1
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
rv_form_add Real3 sonarr http://rs-sonarr3:8989 "api_key@$RV_TMP/rs-sonarr3.key" search_order=chronological
rv_form_add Real4 sonarr http://rs-sonarr4:8989 "api_key@$RV_TMP/rs-sonarr4.key" search_order=chronological
rv_form_add 'Real3 Up' sonarr http://rs-sonarr3:8989 "api_key@$RV_TMP/rs-sonarr3.key" search_order=chronological missing_enabled=off cutoff_enabled=off
rv_form_add 'Real4 Up' sonarr http://rs-sonarr4:8989 "api_key@$RV_TMP/rs-sonarr4.key" search_order=chronological missing_enabled=off cutoff_enabled=off
```

`rv_form_add` sends every pass on unless told otherwise, Sleep 1 and small batches (unsent checkboxes would be off), and `connection_verified=true`, so the server tests the connection before it saves.

Expect: each add answers 200 and prints the new row; a 422 carries the connection test's reason in `$RV_BODY`.

## 4. Cycles against both builds

Give each instance two cycles (the first starts 10 s after its add, then every minute plus the cycle):

```bash
for n in Real3 Real4 'Real3 Up' 'Real4 Up'; do
  for i in $(seq 1 30); do up "$c" || break; [ "$(rv_count "$c" "[$n] starting search cycle")" -ge 2 ] && break; sleep 4; done
  echo "$n: $(rv_count "$c" "[$n] starting search cycle") cycles"
done
rv_exit "$c"
rv_q "$c" "SELECT i.name, s.action, s.reason, COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id GROUP BY 1, 2, 3 ORDER BY 1, 2" | jq -c '.[]'
docker logs "$c" 2>&1 | grep -cF 'came back sorted by'
docker logs "$c" 2>&1 | grep -F 'HTTP Request:' | grep -cF 'HTTP/1.1 500'
docker logs "$c" 2>&1 | grep -F 'rs-sonarr3:8989/api/v3/wanted/cutoff' | grep -cF '200 OK'
docker logs "$c" 2>&1 | grep -F 'rs-sonarr4:8989/api/v3/wanted/cutoff' | grep -cF '200 OK'
```

Expect: `rv_exit` prints `running 0 restarts=0`; 0 error rows; 0 `"came back sorted by"` lines; 0 `HTTP/1.1 500` request lines; beside the positive controls of at least 2 cycle starts per instance and at least one `wanted/cutoff` request answered `200 OK` per build. Read the sort parameters those request lines carry against Sonarr's `_WANTED_SORT_KEY` and `_WANTED_SORT_DIRECTION` in the clients. In 1.14.0 both builds answered every sorted request with no 500 and no sort warning, which settled what the plan had left open.

## 5. Probe each build directly

```bash
rv_rec real-sonarr-probe-3 bash "$RV_BIN/sonarr-probe.sh" "$s3"
rv_rec real-sonarr-probe-4 bash "$RV_BIN/sonarr-probe.sh" "$s4"
```

Expect: `sonarr-probe: PASS` on both (the sorted cutoff and missing requests answer 200 and echo the key and `ascending`). Record what the unsorted requests return on each build; on 3.0.10.1567 the unsorted cutoff list is the case the client's docstring guards against, and an empty library may answer it without the 500.

## 6. No key in Houndarr's surfaces

```bash
for k in rs-sonarr3 rs-sonarr4; do
  f="$RV_TMP/$k.key"
  echo "$k: log $(docker logs "$c" 2>&1 | grep -cF -f "$f") rows $(rv_q "$c" 'SELECT * FROM search_log' | grep -cF -f "$f")"
  rv_req GET "$base" "$jar" /api/status > /dev/null
  echo "$k: /api/status $(grep -cF -f "$f" "$RV_BODY")"
  echo "$k: control, config.xml $(docker exec "$(rv_n "$k")" cat /config/config.xml | grep -cF -f "$f")"
done
```

Expect: 0 on the log, the rows and `/api/status` for both keys, beside the control: 1 in the Sonarr container's own `config.xml`, which shows the key file holds a pattern that can match. Any nonzero count on a Houndarr surface is a P0 stop.

## 7. A real outage

Before rotating any key, stop Sonarr 4 long enough for several retries (a 4 s restart falls between cycles and shows nothing):

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/rs-7-max"
docker stop -t 30 "$s4" > /dev/null; rv_now > "$RV_TMP/rs-7-stopped"
for i in $(seq 1 30); do up "$c" || break; [ "$(rv_q "$c" "SELECT COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Real4%' AND s.message LIKE 'Could not reach%' AND s.id > $(cat "$RV_TMP/rs-7-max")" | jq -r '.[0].n')" -ge 2 ] && break; sleep 4; done
end=$(($(date -u +%s) + 70)); while up "$c" && [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
rv_start "$s4"
for i in $(seq 1 60); do up "$s4" || break; [ "$(docker exec "$s4" curl -s -o /dev/null -w '%{http_code}' http://localhost:8989/api/v3/system/status 2> /dev/null)" = 401 ] && break; sleep 2; done
for i in $(seq 1 30); do up "$c" || break; [ "$(rv_q "$c" "SELECT COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Real4%' AND s.message LIKE '%reachable again%' AND s.id > $(cat "$RV_TMP/rs-7-max")" | jq -r '.[0].n')" -ge 2 ] && break; sleep 4; done
echo "houndarr $(rv_exit "$c"); sonarr 4 $(rv_exit "$s4")"
rv_q "$c" "SELECT s.id, i.name, s.action, s.cycle_trigger, s.timestamp, replace(s.message, char(10), '\n') AS message FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE s.id > $(cat "$RV_TMP/rs-7-max") AND s.action IN ('error', 'info') ORDER BY s.id" | jq -c '.[]' | tee "$RV_ART/logs/real-sonarr-7-outage-rows.txt"
docker logs --since "$(cat "$RV_TMP/rs-7-stopped")" "$c" 2>&1 | grep -cF 'Supervisor: could not reach'
```

The 70 s loop keeps Sonarr down across at least two 30 s retries after the first outage row. The last line shows Houndarr still `running` and Sonarr 4 `running` again; a stopped Houndarr ends every wait early and is a stop condition.

Expect, from `_run_search_cycle`, `_close_outage` and `_reachable_again` in `engine/supervisor.py`: exactly one `"Could not reach "` error row per Sonarr 4 instance for the whole outage, though the log shows several retries (the positive control: at least two `"Supervisor: could not reach "` WARNING lines since the stop); after the restart, one `"is reachable again"` row per instance, after the recovery cycle's own rows (25 to 49 s after the reconnect in 1.14.0); Real3 and Real3 Up write no error row in the window.

## 8. A rejected key

Rotate Sonarr 4's key the way regenerating it in Sonarr would, without the key touching the host:

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/rs-8-max"
docker exec -u abc "$s4" sh -c 'NEW=$(cat /proc/sys/kernel/random/uuid | tr -d -); sed -i "s|<ApiKey>[^<]*</ApiKey>|<ApiKey>$NEW</ApiKey>|" /config/config.xml'
docker restart -t 30 "$s4" > /dev/null
for i in $(seq 1 60); do up "$s4" || break; [ "$(docker exec "$s4" curl -s -o /dev/null -w '%{http_code}' http://localhost:8989/api/v3/system/status 2> /dev/null)" = 401 ] && break; sleep 2; done
for i in $(seq 1 60); do up "$c" || break; [ "$(rv_q "$c" "SELECT COUNT(DISTINCT s.instance_id) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Real4%' AND s.action = 'error' AND s.id > $(cat "$RV_TMP/rs-8-max")" | jq -r '.[0].n')" -ge 2 ] && break; sleep 4; done
end=$(($(date -u +%s) + 75)); while up "$c" && [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
echo "houndarr $(rv_exit "$c"); sonarr 4 $(rv_exit "$s4")"
rv_q "$c" "SELECT s.id, i.name, s.action, s.search_kind, s.cycle_trigger, replace(s.message, char(10), '\n') AS message FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE s.id > $(cat "$RV_TMP/rs-8-max") AND s.action IN ('error', 'info') ORDER BY s.id" | jq -c '.[]' | tee "$RV_ART/logs/real-sonarr-8-key-rows.txt"
echo "Traceback x$(rv_count "$c" Traceback); control x$(rv_count "$c" 'Application startup complete')"
```

Expect: no `"Could not reach "` row for the rotation; each Sonarr 4 instance writes an error row on every failing cycle (a rejected key fails each cycle, unlike an outage's single row), at least two each after the extra minute; Real3 and Real3 Up keep cycling with no error row. Record the exact row text for the all-passes instance and for the upgrade-only one, and find in the code where each comes from (the client's error path in `clients/base.py`, the engine's wrap in `engine/search_loop.py`, the supervisor's row). A text that names the URL with a password or the key is a P0 stop. A text an open issue describes (check with `gh issue view <n> -R av1155/houndarr --json state -q .state`) is recorded KNOWN #<n>; the open issue holds the bump, so the verdict is NO-GO while it stays open, and the row becomes FAIL once the issue is closed. A text no issue describes is an observation, classified under the release bar in this run. The startup count is the control for the `Traceback` count; pair any `Traceback` with its ERROR line through `rv_pair_errors` on the saved log in step 10 and explain it.

## 9. The previous release against Sonarr 3 (optional)

Only when the age of a behaviour decides something (a finding's release-bar class): stop Houndarr first (`docker stop -t 30 "$c"`), run `RV_PREV_IMAGE` as `$(rv_n rs-prev)` on a new volume of that name, on offset 17 and the same network, set it up, log in with a new jar (`$(rv_jar rs-prev)`), source `form.sh` again with that container, `$(rv_url 17)` and that jar, add Real3 the same way with Cutoff on (an older release ignores form fields it does not know), and record whether its cutoff request draws a 500 or a sort warning. Stop it with `docker stop -t 30` afterwards.

## 10. Close

Stop Houndarr before the Sonarr containers, so no outage row lands on top of the rows step 8 recorded:

```bash
docker stop -t 30 "$c" > /dev/null
rv_logs "$c" real-sonarr
for k in rs-sonarr3 rs-sonarr4; do echo "$k: saved log $(grep -cF -f "$RV_TMP/$k.key" "$RV_ART/logs/real-sonarr.log")"; done
echo "control: startup lines in the saved log x$(grep -cF 'Application startup complete' "$RV_ART/logs/real-sonarr.log")"
docker stop -t 30 "$s3" "$s4" > /dev/null
```

Expect: 0 key matches in the saved log (it is default level, so `rv_logs` saves it), beside a startup count of at least 1, which shows the file is this container's log; step 6's `config.xml` control already showed each key file can match. Containers, their volumes and the network stay until cleanup.

## Evidence to save

`$RV_ART/evidence/real-sonarr.md` with one row per expectation, the approved image references and ids, `$RV_ART/logs/real-sonarr-probe-*.txt`, `real-sonarr-7-outage-rows.txt`, `real-sonarr-8-key-rows.txt`, `real-sonarr.log`, and the counts from steps 4 and 6 saved with `rv_rec`. Never a key, and never a Sonarr `config.xml`.

## Known limits

- Empty libraries: the builds answer the request shapes and the error paths, but no search is dispatched and no record shape beyond an empty page is parsed.
- Two Sonarr builds only; real Radarr, Lidarr, Readarr and Whisparr builds, and other Sonarr versions, stay with the mock and the API snapshots in `docs/api/`.
- No indexers or download clients, so queue reads stay empty.
- Over plain HTTP on a private network; TLS and a reverse proxy in front of Sonarr are not covered.
