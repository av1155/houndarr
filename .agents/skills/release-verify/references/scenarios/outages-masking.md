# Outages, health rows and credential masking

| Field | Value |
|---|---|
| Id | `outages-masking` |
| Runs | every full run |
| Inputs from other scenarios | none. It needs setup's `RV_IMAGE` and, for step 15, the previous tag's fixture, which setup builds before any scenario starts ([setup.md](../setup.md), Fixtures) |
| Port offsets | 11: curl uses `$(rv_url 11)`, playwright-cli opens `$(rv_bhost out 11)` (host label `out`). Step 15 reuses it after step 14 stopped the main container, under host label `prev` |
| Network and mocks | `$(rv_n out-net)`, with `rv_mock` mocks `$(rv_n out-mock)` (alias `out-mock`) and `$(rv_n out-tagged)` (alias `out-tagged`, used by one instance only, so its tags and queue are that instance's), and the `rv_faults` runner `$(rv_n out-faults)` (alias `out-faults`), all `--items 200 --seed 42`; step 12's runner `$(rv_n out-pages)` (alias `out-pages`). Step 15: `$(rv_n out-prev-net)` with no mock, so every instance of the restored fixture is unreachable |
| Volumes and fixtures | `$(rv_n out)`, new. Step 15: `$(rv_n out-prev)`, restored from `$RV_FIXTURES/<RV_PREV_TAG>-lived.tgz` |
| Locks | none: playwright-cli and curl only. When `fixture-restore.sh` finds no fixture, return NEEDS_USER instead of building one here: a build takes port offset 3, which proxy-helm holds in the full tier ([setup.md](../setup.md), Ports) |
| Time | about 40 minutes, mostly 60 s cycles, 30 s retries and restart staggers: steps 1 and 2 2, step 3 8, step 4 2, steps 5 to 7 8, steps 8 and 9 side by side 7, steps 10 to 14 9, step 15 5 |
| Stop conditions | the test password in the container log, in a row or on a page while its control holds (a credential leak); the container exits, restarts on its own or misses `Application startup complete` within the cap; a restart during an outage that loses rows Clear all logs did not remove; the image under test failing to start on the previous tag's database in step 15 |
| Bullet rows | outage and health rows (`"Could not reach"`, reachable again, healthy again, the not-rechecked error) and the 30 s retry; Logs cards for errors and the dashboard's links to them; failing marks on the dashboard and Settings; one short line for a refused request; upgrade-list and queue-status failures; information rows held back under an open error; which cooldowns an unread list keeps; URL-password masking in the log, the rows and every page. A bullet that names another fault shape adds a case to step 9 or 11, built from the fault rules below |

Code blocks leave out this prefix, which every Bash call needs:

```bash
. ~/houndarr-verify/<run>/bin/rv.sh outages-masking || exit 1; . "$RV_BIN/outages.sh";
```

`outages.sh` sets the names used throughout (`$c`, `$net`, `$mock`, `$faults`, `$tagged`, `$base`, `$web`, `$jar`) and holds the `out_*` functions; its header says what each does. `$S` is a random test password written in step 1: it may be printed, and it is what every leak count looks for. A wait that prints fewer than it wants has met the end of its call: run it again.

`rv_edit` (scripts/edit.sh) drives one Edit dialog and `rv_logs_cards` (scripts/logs-cards.sh) reads Logs cards; both share playwright-cli session `$RV_SESSION` and leave it open. Close it at the end, and before returning early: `(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)`. Every save tests the connection on the server, so no rule may match `/system/status` meanwhile. An edit takes effect after the instance's current sleep, so every instance keeps Sleep 1.

## Instances

On a new volume the ids follow the add order:

| Id | Name | Type | URL (`S` is the test password) | Notes |
|---|---|---|---|---|
| 1 | Creds Sonarr | sonarr | `http://rvuser:S@out-mock:9100/sonarr` | |
| 2 | Creds Radarr | radarr | `http://:S@out-faults:9100/radarr` | empty user name; made upgrade-only in step 1 |
| 3 | Tagged | sonarr | `http://out-tagged:9100/sonarr` | Missing Tag Exclude `rv-x`; no password |
| 4 | Queue | sonarr | `http://rvuser:S@out-faults:9100/sonarr` | |
| 5 | Creds Lidarr | lidarr | `http://rvuser:S@out-mock:9100/lidarr` | |
| 6 | Creds Readarr | readarr | `http://rvuser:S@out-mock:9100/readarr` | |
| 7 | Creds Whisparr v2 | whisparr_v2 | `http://:S@out-mock:9100/whisparr_v2` | empty user name |
| 8 | Creds Whisparr v3 | whisparr_v3 | `http://rvuser:S@out-mock:9100/whisparr_v3` | |
| 9 | Creds At | sonarr | `http://rvuser:rv@S@out-mock:9100/sonarr` | an `@` inside the password |

After a restart, first cycles come 10 s plus 30 s per start index after boot, so Tagged's comes at 70 s and Creds At's at 250 s.

## Fault rules

`$faults` runs `scripts/fault_runner.py`: the seeded mock with every mock route, plus `/__rules__`. `out_rules '<JSON list>'` replaces the whole list and prints the time, `out_hits` reads the hit counts, `out_rules '[]'` clears. A rule is an object with `match` (a regular expression searched in the request's path and query) and any of `method`, `status`, `body`, `content_type`, `location`, `delay`, `rewrite` and `times`; the runner's header documents each. A rule applies to every app on the runner, so match on the app's path. The runner answers `rv_mcall` while it is disconnected, not while it is paused.

## Leak count

`out_leak <label>` counts the test password in the container log, in every column of `search_log`, on `/`, `/api/status`, `/logs`, `/api/logs/partial`, `/api/logs` and `/settings`, with `[secure]` beside it.

Expect, every time: `password 0` on every line, http 200, and as the control as many stored addresses that hold it as there are instances with a password (8 until step 14). A 0 proves something only where `[secure]` is above 0: the log always, `/settings` always, the rows and the other pages while an outage row is among the newest, as in step 3. A line with http 204 was signed out and counted nothing: log in and repeat it.

Every row is masked before it is stored (step 11 tests that), so on this volume the pages can't show a broken mask at reading; step 15 plants clear rows for that. One place holds the password by design: the URL field of an instance's own Edit dialog.

## 1. Start, set up and add the instances

```bash
rv_net "$net" || exit 1
rv_mock "$mock" "$net" out-mock --items 200 --seed 42 > /dev/null || exit 1
rv_faults "$faults" "$net" out-faults --items 200 --seed 42 > /dev/null || exit 1
rv_mock "$tagged" "$net" out-tagged --items 200 --seed 42 > /dev/null || exit 1
rv_vol "$c" || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 11):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 120 || exit 1
for m in "$mock" "$faults" "$tagged"; do rv_wait "$m" 'Application startup complete' 60 || exit 1; done
printf 'rvs%s\n' "$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" > "$RV_TMP/out-sentinel"
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
```

Then, in a new call so the prefix reads `S`:

```bash
out_tag 200
echo "1 $(rv_add "$base" "$jar" 'Creds Sonarr' sonarr "http://rvuser:$S@out-mock:9100/sonarr" random)"
echo "2 $(rv_add "$base" "$jar" 'Creds Radarr' radarr "http://:$S@out-faults:9100/radarr" random)"
echo "3 $(rv_add "$base" "$jar" Tagged sonarr http://out-tagged:9100/sonarr random)"
echo "4 $(rv_add "$base" "$jar" Queue sonarr "http://rvuser:$S@out-faults:9100/sonarr" random)"
echo "5 $(rv_add "$base" "$jar" 'Creds Lidarr' lidarr "http://rvuser:$S@out-mock:9100/lidarr" random)"
echo "6 $(rv_add "$base" "$jar" 'Creds Readarr' readarr "http://rvuser:$S@out-mock:9100/readarr" random)"
echo "7 $(rv_add "$base" "$jar" 'Creds Whisparr v2' whisparr_v2 "http://:$S@out-mock:9100/whisparr_v2" random)"
echo "8 $(rv_add "$base" "$jar" 'Creds Whisparr v3' whisparr_v3 "http://rvuser:$S@out-mock:9100/whisparr_v3" random)"
echo "9 $(rv_add "$base" "$jar" 'Creds At' sonarr "http://rvuser:rv@$S@out-mock:9100/sonarr" random)"
rv_rec out-1-instances rv_q "$c" "SELECT id, name, type, instr(url, '$S') > 0 AS has_password FROM instances ORDER BY id"
rv_edit out-1-upgrade-only "$(jq -cn --arg b "$web" '{base: $b, id: 2, checks: {missing_enabled: false, cutoff_enabled: false, upgrade_enabled: true}, shot: "out-1-upgrade-only.png"}')"
rv_edit out-1-tag-exclude "$(jq -cn --arg b "$web" '{base: $b, id: 3, inputs: {tag_filter_missing_exclude: "rv-x"}}')"
```

Expect: setup and login 303, nine times 200, ids and names as in the table, `has_password` 1 for all but Tagged; both edits with test 200 and save 200 and no dialog left open.

## 2. Clean cycles

```bash
out_rows 9 "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE instance_id IS NOT NULL"
out_leak 2
```

Expect: 9 of 9. httpx's `HTTP Request:` lines name every request URL, so `[secure]` in the log is well above 0, Creds At's `rv@<password>` masked whole among them.

## 3. Outage by network disconnect

```bash
out_max > "$RV_TMP/out-mark"
for m in "$mock" "$faults" "$tagged"; do docker network disconnect "$net" "$m" || exit 1; done; rv_now > "$RV_TMP/out-down-at"
out_down 9
```

```bash
rv_rec out-3-rows rv_q "$c" "SELECT instance_id, COUNT(*) n, MAX(message) AS message FROM search_log WHERE message LIKE 'Could not reach %' GROUP BY 1 ORDER BY 1"
out_log 18 'Supervisor: could not reach ' "$(cat "$RV_TMP/out-down-at")"
rv_logs_cards out-3-outage "$web" '/logs?hide_system=false' out-3-outage-logs.png dashboard
out_leak 3
```

Expect:

- One `"Could not reach "` row per instance (`n` 1), upgrade-only Creds Radarr included, every address with its password as `"[secure]"`: `http://rvuser:[secure]@out-mock:9100/sonarr`, `http://:[secure]@out-faults:9100/radarr`, and Creds At's whole password masked.
- The WARNING `"Supervisor: could not reach "` repeats every 30 s (`_CONNECT_RETRY_SECS`) while the rows stay at one each.
- Two or more such rows of one type fold into one card (class `"cycle--error-group"`); here that is one Sonarr card for four instances and a card with `1 error` for each of the other five types. The rule is in `templates/partials/log_rows.html`. The dashboard's banner counts 9 instances, and its links end in `action=error&hide_system=false`.
- The leak count with `[secure]` above 0 on every line. This is the step where each surface has its control.

Still in the outage, restart the container:

```bash
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'Application startup complete' 120 "$T"
docker logs -t --since "$T" "$c" 2>&1 | grep -F 'Started server process' | tail -1 | awk '{print $1}' > "$RV_TMP/out-boot"
```

```bash
out_retrying 9 "$(cat "$RV_TMP/out-boot")"
rv_rec out-3-after-restart rv_q "$c" "SELECT instance_id, COUNT(*) n FROM search_log WHERE message LIKE 'Could not reach %' GROUP BY 1 ORDER BY 1"
```

Count from the new process's own first line: the second of the restart still holds lines of the old one. The last instance starts after 250 s, so repeat the first line until it says 9.

Expect: 9 of 9 tried again since the restart (the control), and still one row each: a cycle writes one only when the instance's newest row is not one already (`_is_unreachable` in `engine/supervisor.py`).

Then Clear all logs:

```bash
echo "clear-logs $(rv_req POST "$base" "$jar" /settings/admin/clear-logs)"; grep -oE 'Cleared [0-9]+ log rows?' "$RV_BODY"
echo 0 > "$RV_TMP/out-mark"; out_down 9
rv_q "$c" "SELECT action, cycle_trigger, message FROM search_log WHERE message LIKE 'Audit log cleared by admin%'" | jq -c '.[]'
```

Expect: 200 with `"Cleared "`, one `"Audit log cleared by admin"` row (trigger `system`), and every instance's outage row back at its next retry.

## 4. Recovery

```bash
out_max > "$RV_TMP/out-mark"
docker network connect --alias out-mock "$net" "$mock" && docker network connect --alias out-faults "$net" "$faults" && docker network connect --alias out-tagged "$net" "$tagged"; echo "reconnected at $(rv_now)"
out_rows 9 "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND message LIKE '%is reachable again%'"
sleep 40
rv_rec out-4-recovery rv_q "$c" "SELECT id, instance_id, action, cycle_trigger, timestamp, message FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND (message LIKE '%reachable again%' OR action = 'error') ORDER BY id"
rv_rec out-4-order rv_q "$c" "SELECT r.instance_id, (SELECT COUNT(*) FROM search_log s WHERE s.instance_id = r.instance_id AND s.cycle_id = p.cycle_id AND s.id < r.id) AS before, (SELECT COUNT(*) FROM search_log s WHERE s.instance_id = r.instance_id AND s.cycle_id = p.cycle_id AND s.id > r.id) AS after FROM search_log r JOIN search_log p ON p.id = (SELECT MAX(id) FROM search_log WHERE instance_id = r.instance_id AND id < r.id) WHERE r.id > $(cat "$RV_TMP/out-mark") AND r.message LIKE '%is reachable again' ORDER BY 1"
out_leak 4
```

Reconnect with `--alias`: a disconnect drops the alias, and without it the instances stay unreachable.

Expect: one `'<name>' (<address>) is reachable again` row per instance (`"is reachable again"`), masked, 25 to 60 s after the reconnect, and no error row. `after` 0 for each: the row comes after its cycle's own rows, of which `before` counts at least one. A row with trigger `system` came from the snapshot refresh instead and has no cycle.

## 5. Healthy again, on Tagged

```bash
m="$(out_max)"; out_tag 503
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $m AND instance_id = 3 AND action = 'error'"; rv_rows "$c" 3 4
```

Expect: the info row `"tag filter (fetch failed)"` (`"tag filter unavailable, skipping the "` missing pass), searches of the two other passes, then the error `tag list: HTTP 503 from /api/v3/tag`, newest.

```bash
m="$(out_max)"; out_tag 200
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $m AND instance_id = 3 AND message LIKE '%is healthy again'"; rv_rows "$c" 3 6
rv_rec out-5-healthy rv_q "$c" "SELECT SUM(message LIKE '%is healthy again') AS healthy, SUM(message LIKE '%is healthy again' AND (prev LIKE 'Could not reach %' OR prev LIKE 'API key cannot be decrypted with the current master key%')) AS closed_wrong FROM (SELECT message, LAG(message) OVER (PARTITION BY instance_id ORDER BY id) AS prev FROM search_log)"
```

Expect: `'Tagged' is healthy again` (`"is healthy again"`) after the clean cycle's own rows; `healthy` at least 1 and `closed_wrong` 0: an outage closes with `"is reachable again"` instead.

## 6. An error on the first cycle back, on Creds Radarr

```bash
out_max > "$RV_TMP/out-mark"; docker network disconnect "$net" "$faults" || exit 1
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 2 AND message LIKE 'Could not reach %'"
```

```bash
out_rules '[{"match": "/radarr/", "status": 401, "body": "{\"message\":\"Unauthorized\"}"}]'
docker network connect --alias out-faults "$net" "$faults"; echo "reconnected at $(rv_now)"
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 2 AND message LIKE 'upgrade pool fetch failed%'"
rv_rows "$c" 2 3
sleep 31; rv_rows "$c" 4 3; for i in 2 4; do echo "Settings row $i: $(out_pill "$i")"; done
rv_req GET "$base" "$jar" /api/status > /dev/null; jq -c '[.instances[] | select(.active_error != null) | .id]' "$RV_BODY"
```

Expect: Creds Radarr's newest row is that cycle's error, `upgrade pool fetch failed: HTTP 401 from /radarr/api/v3/movie`, with no `"is reachable again"` after its outage row: a failed cycle leaves its error newest. Settings marks row 2 `"status-pill--error"` and `/api/status` lists 2 alone (it is cached for 20 s). Queue, on the same runner, is the control: `is reachable again`, and an active pill. Keep the rule for step 9.

## 7. Not rechecked yet, on Tagged

```bash
m="$(out_max)"; out_tag 503
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $m AND instance_id = 3 AND action = 'error'"
out_max > "$RV_TMP/out-mark"; docker network disconnect "$net" "$tagged" || exit 1
```

```bash
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'Application startup complete' 120 "$T"
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 3 AND message LIKE 'Could not reach %'"
```

Reconnect, restart again, and read the row while it is newest, from about a second after the start until Tagged's first cycle at 70 s. Keep this block in one call:

```bash
docker network connect --alias out-tagged "$net" "$tagged"
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'Application startup complete' 120 "$T"
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE id = (SELECT MAX(id) FROM search_log WHERE instance_id = 3) AND message LIKE '%has not been rechecked yet%'"
rv_rec out-7-row rv_q "$c" "SELECT action, cycle_trigger, cycle_id, message FROM search_log WHERE instance_id = 3 ORDER BY id DESC LIMIT 1"
rv_logs_cards out-7-not-rechecked "$web" '/logs?instance_id=3&action=error&hide_system=false' out-7-not-rechecked.png dashboard
rv_logs_cards out-7-hidden "$web" '/logs?instance_id=3&action=error&hide_system=true' | jq '[.cards[].entries[]? | tostring | select(contains("rechecked"))] | length'
out_tag 200
```

Expect: the newest row is the error `'Tagged' (http://out-tagged:9100/sonarr) is reachable again, but its last error has not been rechecked yet: <the /tag error>` (`"but its last error has not been rechecked yet"`), trigger `system`, no cycle id. The dashboard's links for Tagged read `/logs?instance_id=3&action=error&hide_system=false` (`"action=error&hide_system=false"`), and the page there holds the text; the control with `hide_system=true` counts 0, so the link's switch is what shows it.

## 8. Information rows never cover an open error, on Tagged

This step and step 9 use different instances and mocks, so run them side by side: start one step's case, read the other's.

Open the error first: `out_tag 503`, wait for Tagged's error row as in step 5, and keep its id in `$RV_TMP/out-E`. Each case needs a scheduled cycle, since Run now skips the allowed window on purpose. Set each case in one save: a cycle between two saves would add an error of its own. After each save wait for Tagged's next `skipping cycle` or `cycle complete` line, about 70 s, then read what landed above the error:

```bash
out_above "$(cat "$RV_TMP/out-E")"
```

| Case | The save and what goes with it | Log line since the save | Rows above the error |
|---|---|---|---|
| a, outside the window | `rv_form_upd 3 "allowed_time_window=$(date -u -v+6H +%H):00-$(date -u -v+7H +%H):00"` | `[Tagged] skipping cycle: outside allowed time window` | none |
| b, a full queue | `rv_mcall "$tagged" PUT /__queue__/sonarr '[1,2,3,4,5,6]'`, then `rv_form_upd 3 allowed_time_window= queue_limit=5` | `[Tagged] skipping cycle: queue backpressure (6/5)` | none |
| c, a misspelled label | `rv_form_upd 3 queue_limit=0 tag_filter_missing_exclude=rv-typo`, then `out_tag 200` and `rv_mcall "$tagged" PUT /__queue__/sonarr '[]'` | `"tag filter: unknown label(s) on "` Tagged | the cycle's own rows, then `'Tagged' is healthy again`; no `"tag filter (unknown label)"` row before it |

In case c save first: with `/tag` restored first, a cycle in between closes the error and the case is not tested.

Then the controls, now that no error is open. The next cycle writes the `"tag filter (unknown label)"` row; repeat a and b, and each writes its row, with reason `"outside allowed time window"` and `"queue backpressure ("`. A release that never wrote them would have passed the table above. Put the settings back: `rv_form_upd 3 allowed_time_window= queue_limit=0 tag_filter_missing_exclude=rv-x`, queue `'[]'`.

## 9. Upgrade-list failures, on Creds Radarr (upgrade-only)

One rule at a time. For each, arm it, wait for Creds Radarr's next cycle, and read:

```bash
T="$(out_since)"; out_rules '<rule>'
out_log 1 '[Creds Radarr] upgrade pool fetch' "$T"; docker logs --since "$T" "$c" 2>&1 | grep -F '[Creds Radarr] upgrade pool fetch' | head -2; rv_rows "$c" 2 2; out_hits
```

The rule's `hits` above 0 is the control that the cycle's request reached it.

| Rule | Expect |
|---|---|
| `[{"match": "/radarr/api/v3/movie", "status": 401}]` | error row `"upgrade pool fetch failed: "` with HTTP 401 and the path |
| `[{"match": "/radarr/api/v3/movie", "status": 302, "location": "/login"}]` | the same with HTTP 302: the client never follows redirects |
| `[{"match": "/radarr/api/v3/movie", "status": 503}]` | WARNING `"upgrade pool fetch deferred: "`, no new row: the 302 error stays newest, since a deferred cycle proves only that the app answers |
| `[{"match": "/radarr/api/v3/movie", "delay": 35}]` | the same WARNING with `ReadTimeout` after the 30 s read timeout, no row |

Then pause the runner across the next cycle, which comes 60 s after that `ReadTimeout` line:

```bash
out_rules '[]'
L="$(docker logs -t "$c" 2>&1 | grep -F '[Creds Radarr] upgrade pool fetch deferred: ReadTimeout' | tail -1 | cut -c1-19)"; t0="$(date -j -u -f '%Y-%m-%dT%H:%M:%S' "$L" +%s)"
while [ "$(date -u +%s)" -lt $((t0 + 54)) ]; do sleep 1; done
T="$(rv_now)"; docker pause "$faults" > /dev/null; sleep 40; docker unpause "$faults" > /dev/null
docker logs --since "$T" "$c" 2>&1 | grep -F 'upgrade pool fetch' | tail -3; rv_rows "$c" 2 2
```

Expect: connects succeed and reads time out, so `"upgrade pool fetch deferred: "` with `ReadTimeout` and no row for Creds Radarr. Queue may write an outage row and its closing one; record it. With the rules empty the next cycle ends with `'Creds Radarr' is healthy again`.

## 10. The queue status can't be read, on Queue

```bash
echo "limit $(rv_form_upd 4 queue_limit=5 cooldown_days=0)"; m="$(out_max)"
for r in '"body": "<html>login</html>", "content_type": "text/html"' '"status": 503'; do
  T="$(out_since)"; out_rules "[{\"match\": \"/sonarr/api/v3/queue/status\", $r}]"; rv_form_run 4
  out_log 1 '[Queue] queue status check failed; proceeding with search' "$T"; out_log 1 '[Queue] cycle complete' "$T"
  docker logs --since "$T" "$c" 2>&1 | grep -F '[Queue] queue status check failed'; out_hits
  echo "lines without a level x$(docker logs --since "$T" "$c" 2>&1 | grep -vcE '^(INFO|WARNING|ERROR|DEBUG|CRITICAL):')"
done
rv_q "$c" "SELECT action, COUNT(*) n FROM search_log WHERE instance_id = 4 AND id > $m GROUP BY 1" | jq -c '.[]'
```

Expect: one WARNING each, `"queue status check failed; proceeding with search"` and the reason on the same line (`queue status: non-JSON body from /api/v3/queue/status`, then `queue status: HTTP 503 from` the same path); the cycle searches all the same and writes no error row; 0 lines without a level. v1.14.0 is the control for that count: it logs about 24 such lines of a traceback, httpx's with the whole request address.

## 11. A refused request: one short line, and masked before it is stored

```bash
miss=/sonarr/api/v3/wanted/missing
rv_rec out-11-missing out_refuse '401, missing' "[{\"match\": \"$miss\", \"status\": 401}]"
rv_rec out-11-html out_refuse 'login page, missing' "[{\"match\": \"$miss\", \"body\": \"<title>Sign in</title>\", \"content_type\": \"text/html\"}]"
rv_rec out-11-shape out_refuse 'wrong shape, missing' "[{\"match\": \"$miss\", \"body\": \"{\\\"error\\\": \\\"private detail\\\"}\"}]"
rv_rec out-11-limit out_refuse '401 with a Queue Limit' '[{"match": "/sonarr/api/v3/(queue|wanted)", "status": 401}]'
rv_rec out-11-cutoff out_refuse '401, cutoff' '[{"match": "/sonarr/api/v3/wanted/cutoff", "status": 401}]'
sleep 21; rv_logs_cards out-11-cutoff "$web" '/logs?instance_id=4&action=error&hide_system=false' out-11-cutoff.png dashboard | jq -c '{bannerRows, first: .cards[0].entries[:1]}'
```

```bash
rv_rec out-11-search out_refuse '404, the search itself' '[{"match": "/sonarr/api/v3/command", "method": "POST", "status": 404}]'
sleep 21; rv_logs_cards out-11-search "$web" '/logs?instance_id=4&action=error&hide_system=false' out-11-search.png dashboard | jq -c '{bannerRows, first: .cards[0].entries[:1]}'
rv_rec out-11-insert out_refuse 'a search sent to a blocked address' "$(jq -cn --arg s "$S" '[{match: "/sonarr/api/v3/command", method: "POST", status: 302, location: ("http://rvuser:rv@" + $s + "@127.0.0.1:9/login")}]')"
out_rules '[]'; m="$(out_max)"; echo "restore $(rv_form_upd 4 queue_limit=0 cooldown_days=14) run now $(rv_form_run 4)"
out_rows 1 "SELECT COUNT(*) n FROM search_log WHERE instance_id = 4 AND id > $m AND message LIKE '%is healthy again'"
rv_q "$c" "SELECT SUM(instr(message, 'private detail') > 0) AS private, SUM(instr(message, char(10)) > 0) AS broken FROM search_log WHERE instance_id = 4 AND action = 'error'" | jq -c '.[0]'
out_leak 11
```

Expect, each time with `line_break` 0, 0 log lines without a level and the rule's hits above 0:

| Case | The row's whole text |
|---|---|
| 401, missing, also with the queue status refused | `missing list fetch failed: HTTP 401 from /sonarr/api/v3/wanted/missing` |
| login page | `missing list fetch failed: answer was not JSON, such as a login page` |
| wrong shape | `missing list fetch failed: answer did not have the expected shape` |
| 401, cutoff | `cutoff list fetch failed: HTTP 401 from /sonarr/api/v3/wanted/cutoff` |
| 404, the search | `HTTP 404 from /sonarr/api/v3/command`, once per item it tried |
| blocked address | `refusing redirect to blocked target 'http://rvuser:[secure]@127.0.0.1:9/login'` |

A refused list logs one ERROR with the same text, a refused search one WARNING per item. After a refused list the banner and the Logs entry show the same line, without an address. After the refused searches only the Logs entry does, and `bannerRows` is empty: the cycle goes on and ends with `upgrade hourly limit reached (5/hr)`, and the dashboard marks an instance only while its newest row is an error. `private` and `broken` 0. The last case is the test of the mask before the insert: its rule holds the password in clear, so the raw text did reach Houndarr. After the rules are cleared, `'Queue' is healthy again`.

The connection test builds its text from the failed request, so try it with an `@` inside the password:

```bash
out_rules '[{"match": "/sonarr/api/v3/system/status", "status": 400, "body": "Bad Request - Invalid Hostname"}]'
echo "test $(rv_req POST "$base" "$jar" /settings/instances/test-connection --data-urlencode type=sonarr --data-urlencode "url=http://rvuser:rv@$S@out-faults:9100/sonarr" --data-urlencode api_key=rv-sonarr-key)"
echo "refused hostname x$(grep -cF 'refused the hostname' "$RV_BODY"), password x$(grep -cF -- "$S" "$RV_BODY")"; out_hits; out_rules '[]'
```

Expect: 422, `refused the hostname` once (it names `out-faults` alone), password 0, hits 1.

## 12. A list read only in part

An upgrade list with failing series must keep its cooldowns, and a list whose second page fails must not start a search:

```bash
kinds() { rv_q "$c" "SELECT search_kind AS kind, COUNT(*) AS n FROM cooldowns WHERE instance_id = 4 GROUP BY 1 ORDER BY 1" | jq -c 'map({(.kind): .n}) | add'; }
x="$(rv_mcall "$faults" GET '/sonarr/api/v3/episode?seriesId=1' | jq 'map(select(.hasFile and (.episodeFile.qualityCutoffNotMet | not)) | .id)[0]')"
rv_x "$c" "INSERT OR IGNORE INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at) VALUES (4, $x, 'episode', 'upgrade', strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')" > /dev/null
rv_rec out-12-before kinds
out_rules '[{"match": "/sonarr/api/v3/episode", "method": "GET", "status": 500}]'
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" "'Queue' upgrade list incomplete" 60 "$T"; rv_rec out-12-kept kinds
out_rules '[{"match": "/sonarr/api/v3/episode", "method": "GET", "rewrite": {"monitored": false}}]'
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'reconciled cooldowns for instance 4: removed' 60 "$T"; rv_rec out-12-control kinds
out_rules '[]'
```

Expect: `upgrade` at least 1 before; after the failing walk no kind has fewer; after the last restart no `upgrade` is left, the control that this refresh does delete when the list reads in full.

```bash
p="$(rv_n out-pages)"; rv_faults "$p" "$net" out-pages --items 500 --seed 42 --missing-ratio 0.2 --cutoff-ratio 0.6 > /dev/null || exit 1
rv_wait "$p" 'Application startup complete' 60
paged() { rv_mcall "$p" GET /__commands__/lidarr | jq '.commands | length'; docker logs --since "$T" "$c" 2>&1 | grep -F '[Paged Lidarr] upgrade pool fetch'; rv_mcall "$p" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; }
arm() { rv_mcall "$p" PUT /__rules__ "$1" > /dev/null; T="$(out_since)"; }
echo "cutoff rows $(rv_mcall "$p" GET '/lidarr/api/v1/wanted/cutoff?page=1&pageSize=1' | jq .totalRecords)"
arm '[{"match": "/lidarr/api/v1/wanted/cutoff\\?.*page=2", "status": 503}]'
rv_form_add 'Paged Lidarr' lidarr http://out-pages:9100/lidarr missing_enabled=off cutoff_enabled=off sleep_interval_mins=60
out_log 1 '[Paged Lidarr] cycle complete' "$T"; rv_rec out-12-page2-503 paged
i="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Paged Lidarr'" | jq -r '.[0].id')"
arm '[{"match": "/lidarr/api/v1/wanted/cutoff\\?.*page=2", "status": 401}]'; rv_form_run "$i"; out_log 1 '[Paged Lidarr] cycle complete' "$T"; rv_rec out-12-page2-401 paged
arm '[]'; rv_form_run "$i"; out_log 1 '[Paged Lidarr] cycle complete' "$T"; rv_rec out-12-page2-control paged; rv_rows "$c" "$i" 6
```

Expect: 300 rows, more than one page of 250; with 503 `"upgrade pool fetch deferred: "`, 0 commands and no error row; with 401 `"upgrade pool fetch failed: "`, 0 commands and an error row; without a rule 3 commands and `is healthy again`, the control that the pass does search once the list reads.

## 13. Settings stays failing on an old error, on Creds Radarr

Open a 401 as in step 9, then give the instance an allowed window that excludes now, so no later cycle writes over it, and set its rows three days back:

```bash
T="$(out_since)"; out_rules '[{"match": "/radarr/api/v3/movie", "status": 401}]'; out_log 1 '[Creds Radarr] upgrade pool fetch failed' "$T"
echo "window $(rv_form_upd 2 "allowed_time_window=$(date -u -v+6H +%H):00-$(date -u -v+7H +%H):00")"
docker stop -t 30 "$c" > /dev/null
rv_vx "$c" "UPDATE search_log SET timestamp = strftime('%Y-%m-%dT%H:%M:%fZ', timestamp, '-3 days') WHERE instance_id = 2"
rv_start "$c"; rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
rv_rows "$c" 2 1; for i in 1 2; do echo "Settings row $i: $(out_pill "$i")"; done
rv_logs_cards out-13-settings "$web" /settings out-13-settings.png > /dev/null; out_rules '[]'
```

Expect: the back-dated error is still newest; Settings marks row 2 `"status-pill--error"` beside row 1's `"status-pill--active"`, since `fetch_active_error_instance_ids` in `repositories/search_log.py` applies no time window; the screenshot shows the same.

## 14. Odd passwords, the last leak count and the stop

```bash
o="$(rv_n out-odd)"; rv_mock "$o" "$net" out-odd --items 200 --seed 42 > /dev/null || exit 1; rv_wait "$o" 'Application startup complete' 60
for x in / '?' '#' ' ' %2F : '"'; do h="$(rv_add "$base" "$jar" "Odd $x" sonarr "http://rvuser:a$x$S@out-odd:9100/sonarr" random)"; echo "[$x] $h, password in the answer x$(grep -cF -- "$S" "$RV_BODY")"; done
sleep 15; out_max > "$RV_TMP/out-mark"; docker network disconnect "$net" "$o"; out_down 4
rv_rec out-14-rows rv_q "$c" "SELECT i.name, s.message FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Odd %' AND s.id > $(cat "$RV_TMP/out-mark") AND s.message LIKE 'Could not reach %'"
sleep 21; out_leak 14
```

Expect: `/`, `?` and `#` end an address, so those three are refused with 422 and nothing in the answer; a space, `%2F`, `:` and `"` are saved, and their outage rows read `http://rvuser:[secure]@out-odd:9100/sonarr`. The leak count now has 12 stored addresses as its control.

```bash
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" outages-masking
L="$RV_ART/logs/outages-masking.log"; echo "password $(grep -cF -- "$S" "$L"), [secure] $(grep -cF '[secure]' "$L"), starts $(grep -cF 'Started server process' "$L"), shutdowns $(grep -cF 'Houndarr shutting down' "$L"), Traceback $(grep -cF Traceback "$L")"; rv_pair_errors . "$L"
```

Expect: exit 0; password 0 beside a large `[secure]` count; as many `"Houndarr shutting down"` as starts; 0 Tracebacks; every ERROR entry belongs to a rule this scenario armed.

## 15. Rows written by an older version

Releases before 1.14.0 stored URL passwords in clear in some rows, and the image under test shows stored rows on the Logs page, the dashboard banner and in two APIs. This is the only step that tests the mask at reading. Restore the previous tag's fixture and plant four rows as such a release stored them:

```bash
pv="$(rv_n out-prev)"; RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/fixture-restore.sh" "$pv" || exit 1
rv_net "$(rv_n out-prev-net)" || exit 1
rv_vx "$pv" "DELETE FROM search_log WHERE message LIKE 'Could not reach %'"
rv_vx "$pv" "INSERT INTO search_log (instance_id, action, cycle_trigger, message) SELECT id, 'error', 'scheduled', 'unhandled error in search cycle for ''Creds'': Server error ''500 Internal Server Error'' for url ''http://:rvfixture@fixture-mock:9100/sonarr/api/v3/wanted/cutoff?page=1&pageSize=12''' FROM instances WHERE name = 'Creds'"
rv_vx "$pv" "INSERT INTO search_log (instance_id, action, cycle_trigger, message) SELECT id, 'info', 'scheduled', '''Creds'' (http://rvuser:rv fixture rvfixture@fixture-mock:9100/sonarr) is reachable again' FROM instances WHERE name = 'Creds'"
rv_vx "$pv" "INSERT INTO search_log (instance_id, action, cycle_trigger, message) SELECT id, 'error', 'scheduled', 'Could not reach http://rvuser:rv fixture rvfixture@fixture-mock:9100/sonarr' FROM instances WHERE name = 'Creds'"
rv_vx "$pv" "INSERT INTO search_log (instance_id, action, cycle_trigger, message) SELECT id, 'error', 'scheduled', 'Could not reach http://:rvfixture@fixture-mock:9100/radarr' FROM instances WHERE name = 'Creds Empty'"
rv_vq "$pv" "SELECT MAX(id) n, SUM(instr(message, 'rvfixture') > 0) clear FROM search_log" | tee "$RV_TMP/out-prev-mark"
```

`rvfixture` is the password `fixture-build.sh` gives `Creds` (user `rvuser`) and `Creds Empty` (no user name). When `fixture-restore.sh` warns that this run's `RV_PASS` differs from the fixture's, return NEEDS_USER now: every login below would fail.

Expect `total_changes 1` four times after the first line, and `clear` 4.

Boot the image under test on it, with every app away, and read before the first cycles write:

```bash
pv="$(rv_n out-prev)"; pj="$(rv_jar out-prev)"
rv_run "$pv" --network "$(rv_n out-prev-net)" -p "$(rv_port 11):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$pv:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$pv" 'Application startup complete' 120 || exit 1
echo "login $(rv_login "$base" "$pj"); stored in clear $(rv_q "$pv" "SELECT COUNT(*) n FROM search_log WHERE instr(message, 'rvfixture') > 0" | jq -r '.[0].n')"
out_leak prev "$pv" "$pj" rvfixture stored
rv_logs_cards out-15-prev "$(rv_bhost prev 11)" '/logs?hide_system=false' out-15-prev.png dashboard | jq -c '.bannerRows'
```

Expect: a migration line when the schema changed, login 303, 4 rows stored in clear, which is the control; then `password 0` on every other line, with `[secure]` at least 2 on each page. Any other password count is a P0 stop. The banner rows read `http://rvuser:[secure]@fixture-mock:9100/sonarr` and `http://:[secure]@fixture-mock:9100/radarr`.

```bash
pv="$(rv_n out-prev)"; m="$(jq '.[0].n' "$RV_TMP/out-prev-mark")"
rv_wait "$pv" "Supervisor: could not reach 'Creds Empty'" 145 && sleep 10
rv_rec out-15-new-rows rv_q "$pv" "SELECT i.name, COUNT(s.id) n FROM instances i LEFT JOIN search_log s ON s.instance_id = i.id AND s.id > $m AND s.message LIKE 'Could not reach %' WHERE i.enabled = 1 GROUP BY 1 ORDER BY 1"
echo "log: password x$(docker logs "$pv" 2>&1 | grep -cF rvfixture), [secure] x$(docker logs "$pv" 2>&1 | grep -cF '[secure]')"
```

`Creds Empty` is the last of the eight enabled instances and comes 220 s after the start, so run the block twice.

Expect: 0 new outage rows for `Creds` and `Creds Empty`, whose planted row is read as the open outage, and 1 for each of the others, whose stored outage row the first line deleted: that is the control. The log holds the password 0 times.

```bash
pv="$(rv_n out-prev)"; docker stop -t 30 "$pv" > /dev/null; rv_exit "$pv"; rv_logs "$pv" out-prev
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)
```

## Evidence to save

- `$RV_ART/logs/out-leak-<label>.txt`: every leak count with its controls.
- The `rv_rec` files `out-<step>-*.txt`; paste each `rv_rows` read the Expect lines judge into the evidence file.
- `edit-out-*.json` (each dialog edit) and `logs-out-*.json` (Logs cards, dashboard links and banner rows), with their screenshots in `$RV_ART/shots/`.
- The container logs `outages-masking.log` and `out-prev.log`, saved after each `docker stop`.
- The rules `out_rules` printed, with their times.

## Known limits

- The key-error half of "healthy again never closes an open error" is not exercised: no instance here has an unreadable key.
- Back-dating SQL stands in for elapsed time in step 13; hourly windows and retention purges in a running server stay untested.
- When every search of a pass is refused, one cycle still tries its whole scan budget, with one row each. That is older behaviour and no finding here.
- The mock ignores `monitored` and reports one version per app; refused lists are run live on Sonarr only.
- Credentials travel over plain HTTP between containers; TLS to an app is not exercised.
- Leak counts look for the URL password. API keys are key-loss's, real-sonarr's and debug-level's.
