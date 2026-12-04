# Outages, health rows and credential masking

| Field | Value |
|---|---|
| Id | `outages-masking` |
| Runs | every full run |
| Inputs from other scenarios | none. It needs setup's `RV_IMAGE` and, for step 14, the previous tag's fixture, which setup builds before any scenario starts ([setup.md](../setup.md), Fixtures) |
| Port offsets | 11 (outages and masking): curl uses `$(rv_url 11)`, playwright-cli opens `$(rv_bhost out 11)` (host label `out`). Step 14 reuses offset 11 after step 13 stopped the main container, under host label `prev` |
| Network and mocks | `$(rv_n out-net)`, with `rv_mock` mocks `$(rv_n out-mock)` (alias `out-mock`) and `$(rv_n out-tagged)` (alias `out-tagged`, used by one instance only, so its tags and queue are that instance's), and the `rv_faults` runner `$(rv_n out-faults)` (alias `out-faults`), all `--items 200 --seed 42`. Step 14: `$(rv_n out-prev-net)` with no mock, so every instance of the restored fixture is unreachable |
| Volumes and fixtures | `$(rv_n out)`, new. Step 14: `$(rv_n out-prev)`, restored from `$RV_FIXTURES/<RV_PREV_TAG>-lived.tgz`; its containers are `$(rv_n out-prev)` (image under test) and, only when the fixture stored no clear password, `$(rv_n out-prev-old)` (`$RV_PREV_IMAGE`) |
| Locks | none: playwright-cli and curl only. Step 14 only restores the fixture; when `fixture-restore.sh` finds none, return NEEDS_USER instead of building one here: a build takes port offset 3, which proxy-helm holds in the full tier ([setup.md](../setup.md), Ports) |
| Time | about 60 minutes: setup and clean cycles 8, outage with restart and Clear all logs 12, recovery and health rows 10, not-rechecked 6, info rows 8, upgrade and queue failures 12, Settings 3, previous-version rows 10. 1.14.0 run: 49 minutes for steps 1 to 11 (43 from the first container to the stop), mostly 60 s cycles, 30 s retries and restart staggers; step 14 is new |
| Stop conditions | the sentinel in the container log, in a row the image under test wrote, or in `/api/status`, `/logs` or `/api/logs` while the controls hold (a credential leak); the container exits, restarts on its own or misses `Application startup complete` within the cap; a restart during an outage that loses rows Clear all logs did not remove; the image under test failing to start on the previous tag's database in step 14 |
| Bullet rows | outage and health rows (`"Could not reach"`, reachable again, healthy again, the not-rechecked error) and the 30 s retry; Logs cards for errors and the dashboard's links to them; failing marks on the dashboard and Settings; upgrade-list and queue-status failure handling; information rows held back under an open error; URL-password masking in the log, the rows and every page. A bullet that names another fault shape adds a case to step 9, 10 or 12, built from the fault rules below |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh outages-masking || exit 1; c="$(rv_n out)"; net="$(rv_n out-net)"; mock="$(rv_n out-mock)"; faults="$(rv_n out-faults)"; tagged="$(rv_n out-tagged)"; base="$(rv_url 11)"; web="$(rv_bhost out 11)"; jar="$(rv_jar out)"; S="$(cat "$RV_TMP/out-sentinel" 2> /dev/null)"; . "$RV_BIN/edit.sh"; . "$RV_BIN/logs-cards.sh"; alive() { [ "$(docker inspect -f '{{.State.Status}}' "$1" 2> /dev/null)" = running ] || { echo "$1 is not running: $(rv_exit "$1")"; return 1; }; };
```

`S` is a random sentinel password written in step 1; it is a test value, so printing it is fine, and it is what every leak count looks for. `alive <container>` ends each polling loop early once the container has stopped, and says so; a stopped container is a stop condition. `rv_edit` (scripts/edit.sh) drives one Edit dialog and `rv_logs_cards` (scripts/logs-cards.sh) reads Logs cards; both open playwright-cli session `$RV_SESSION` on first use, log in themselves and leave the session open for the next call. Close it at the end, and before returning early: `(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)`. Save reruns the connection test on the server, so no rule may match `/system/status` while you save. An edit takes effect after the instance's current sleep, so every instance keeps Sleep 1.

## Instances

On a new volume the ids follow the add order:

| Id | Name | Type | URL (`S` is the sentinel) | Notes |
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

One credential URL per instance type closes the 1.14.0 run's gap (Sonarr and Radarr only). After a restart, first cycles come 10 s plus 30 s per start index after boot (`"startup grace for instance id="` in the log gives each), so Tagged's comes at 70 s and Creds At's at 250 s.

## Fault rules

`$(rv_n out-faults)` runs `scripts/fault_runner.py` through `rv_faults`: the seeded mock, with the mock's own flags and every mock route (`/__commands__`, `/__tags__`, `/__queue__`, `/__page_log__`), plus `/__rules__`. Arm rules with `rv_mcall "$faults" PUT /__rules__ '<JSON list>'`, which replaces the whole list and answers it with hit counts (for a rule the runner cannot use, `rv_mcall` fails with `HTTP Error 400` and the old list stays); read the hit counts with `rv_mcall "$faults" GET /__rules__`; clear with `'[]'`. A rule is an object with `match` (a regular expression searched in the request's path and query) and any of `method`, `status`, `body`, `content_type`, `location` (the redirect target for a 3xx status), `delay` (seconds to wait first; with no status or body the mock then answers), `rewrite` (keys merged into the mock's JSON answer) and `times` (a hit limit). The runner's header documents each field. A rule applies to every app on the runner, so match on the app's path. `rv_mcall` goes through `docker exec`: it works while the runner is disconnected and fails while it is paused. Write down each rule with the time it was armed and cleared.

## Leak count

Run this block where a step says "leak count", with `step` set to that step's number. It saves its output to `$RV_ART/logs/out-leak-<step>.txt`.

```bash
step=<N>; {
echo "leak count after step $step at $(rv_now)"
echo "control, instances.url holding the sentinel: $(rv_q "$c" "SELECT COUNT(*) n FROM instances WHERE instr(url, '$S') > 0" | jq -r '.[0].n')"
echo "container log: sentinel $(docker logs "$c" 2>&1 | grep -cF -- "$S"); control, lines with [secure] $(docker logs "$c" 2>&1 | grep -cF '[secure]')"
echo "search_log: sentinel $(rv_q "$c" "SELECT * FROM search_log" | grep -oF -- "$S" | grep -c .); control, rows $(rv_q "$c" "SELECT COUNT(*) n FROM search_log" | jq -r '.[0].n')"
for u in /api/status '/logs?hide_system=false' '/api/logs?limit=5000&hide_system=false' /settings; do
  h="$(rv_req GET "$base" "$jar" "$u")"
  echo "$u: http $h, sentinel $(grep -oF -- "$S" "$RV_BODY" | grep -c .), Could not reach $(grep -oF 'Could not reach' "$RV_BODY" | grep -c .), [secure] $(grep -oF '[secure]' "$RV_BODY" | grep -c .)"
done; } | tee "$RV_ART/logs/out-leak-$step.txt"
```

Expect, every time: 8 instances hold the sentinel (all but Tagged), so the count can find it; the container log, `search_log`, `/api/status`, `/logs` and `/api/logs` count it 0, with `"[secure]"` in the log as the positive control (the root handler formats every line, tracebacks included, through `redact_url_credentials` in `errors.py`, and `search_log` masks each message at insert). From step 3 on, `/logs` and `/api/logs` also show `"Could not reach"` with `[secure]`, the control that they list the outage rows; `/api/status` shows them only while an instance's newest row is one.

`/settings` prints each instance's URL column. Read `templates/_macros/instances.html` at the commit: when the column goes through `redact_url_credentials` (or a filter that wraps it), `/settings` must count 0 like the rest. When it prints `instance.core.url` as stored, the count equals the instances whose URL holds the sentinel, which is the failure #955 describes. Check the issue on a line of its own, `gh issue view 955 -R av1155/houndarr --json state -q .state`: while it prints `OPEN`, record the row KNOWN #955; the open issue holds the bump, so the verdict is NO-GO while it stays open, and the row is a FAIL once the issue is closed.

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
rv_mcall "$tagged" PUT /__tags__/sonarr '{"tags":[{"id":9,"label":"rv-x"}],"items":{}}' > /dev/null
echo "1 $(rv_add "$base" "$jar" 'Creds Sonarr' sonarr "http://rvuser:$S@out-mock:9100/sonarr" random)"
echo "2 $(rv_add "$base" "$jar" 'Creds Radarr' radarr "http://:$S@out-faults:9100/radarr" random)"
echo "3 $(rv_add "$base" "$jar" Tagged sonarr http://out-tagged:9100/sonarr random)"
echo "4 $(rv_add "$base" "$jar" Queue sonarr "http://rvuser:$S@out-faults:9100/sonarr" random)"
echo "5 $(rv_add "$base" "$jar" 'Creds Lidarr' lidarr "http://rvuser:$S@out-mock:9100/lidarr" random)"
echo "6 $(rv_add "$base" "$jar" 'Creds Readarr' readarr "http://rvuser:$S@out-mock:9100/readarr" random)"
echo "7 $(rv_add "$base" "$jar" 'Creds Whisparr v2' whisparr_v2 "http://:$S@out-mock:9100/whisparr_v2" random)"
echo "8 $(rv_add "$base" "$jar" 'Creds Whisparr v3' whisparr_v3 "http://rvuser:$S@out-mock:9100/whisparr_v3" random)"
echo "9 $(rv_add "$base" "$jar" 'Creds At' sonarr "http://rvuser:rv@$S@out-mock:9100/sonarr" random)"
rv_rec out-1-instances rv_q "$c" "SELECT id, name, type, instr(url, '$S') > 0 AS has_sentinel FROM instances ORDER BY id"
rv_edit out-1-upgrade-only "$(jq -cn --arg b "$web" '{base: $b, id: 2, checks: {missing_enabled: false, cutoff_enabled: false, upgrade_enabled: true}, shot: "out-1-upgrade-only.png"}')"
rv_edit out-1-tag-exclude "$(jq -cn --arg b "$web" '{base: $b, id: 3, inputs: {tag_filter_missing_exclude: "rv-x"}}')"
```

Expect: the container, both mocks and the runner log their startup line; each add answers 200 (any other code is a refusal whose text is in `$RV_BODY`), the ids and names match the table, and `has_sentinel` is 1 for every instance but Tagged. Both edits return `ok` true with Test Connection 200 and Save 200, no dialog left open. If Creds At's add is refused, record the code and text, add it as `http://rvuser:rvplain@out-mock:9100/sonarr`, then plant its URL in the stopped volume and start again:

```bash
docker stop -t 30 "$c" > /dev/null
rv_vx "$c" "UPDATE instances SET url = 'http://rvuser:rv@$S@out-mock:9100/sonarr' WHERE id = 9"
rv_start "$c"; rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
```

## 2. Clean cycles and the masking controls

```bash
for _ in $(seq 1 60); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE instance_id IS NOT NULL" | jq -r '.[0].n')"; [ "$n" -ge 9 ] && break; sleep 5; done; echo "instances with rows: $n of 9 at $(rv_now)"
```

Then the leak count with `step=2`.

Expect: 9 of 9 within the cap. httpx's `HTTP Request:` lines name every request URL, so the `[secure]` control is well above 0 (Creds At's `rv@<sentinel>` masked whole: the pattern runs to the last `@` before the host); the sentinel counts 0 everywhere but `/settings` (see the leak count's rule).

## 3. Outage by network disconnect

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
for m in "$mock" "$faults" "$tagged"; do docker network disconnect "$net" "$m" || exit 1; done; rv_now > "$RV_TMP/out-down"; echo "disconnected at $(cat "$RV_TMP/out-down")"
for _ in $(seq 1 60); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND message LIKE 'Could not reach %'" | jq -r '.[0].n')"; [ "$n" -ge 9 ] && break; sleep 5; done; echo "instances down: $n of 9 at $(rv_now)"
rv_rec out-3-outage-rows rv_q "$c" "SELECT instance_id, COUNT(*) n, MAX(replace(message, char(10), ' ')) AS message FROM search_log WHERE message LIKE 'Could not reach %' GROUP BY 1 ORDER BY 1"
echo "retry warnings: $(docker logs --since "$(cat "$RV_TMP/out-down")" "$c" 2>&1 | grep -cF 'Supervisor: could not reach ')"
rv_logs_cards out-3-outage "$web" '/logs?hide_system=false' out-3-outage-logs.png
```

Then the leak count with `step=3`.

Expect:

- One `"Could not reach "` row per instance (`n` 1 for each), every URL with its password replaced by `"[secure]"`: `http://rvuser:[secure]@out-mock:9100/sonarr`, `http://:[secure]@out-faults:9100/radarr`, and Creds At's whole `rv@<sentinel>` masked into `http://rvuser:[secure]@out-mock:9100/sonarr`. Creds Radarr, upgrade-only, gets the same row and retry.
- The WARNING `"Supervisor: could not reach "` with the instance's name and masked URL, `"retrying in "` 30 s (`_CONNECT_RETRY_SECS`), repeats for each instance; run the count again a minute later and it grows.
- Logs cards: two or more cycleless error rows of one type fold into one expanded card with class `"cycle--error-group"`, labelled with the type, its `"outcome-pill--error"` pill counting the rows; a type with one such row keeps its own card with a `1 error` pill. Here that is one Sonarr card for Creds Sonarr, Tagged, Queue and Creds At, and single cards for the other five types. The fold rule is in `templates/partials/log_rows.html`; read it at the commit. No card entry holds the sentinel.

Still mid-outage, restart the container:

```bash
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'Application startup complete' 120 "$T"
for _ in $(seq 1 66); do alive "$c" || break; n="$(docker logs --since "$T" "$c" 2>&1 | grep -F 'Supervisor: could not reach ' | grep -o "'[^']*'" | sort -u | grep -c .)"; [ "$n" -ge 9 ] && break; sleep 5; done; echo "instances retrying since the restart: $n of 9"
rv_rec out-3-after-restart rv_q "$c" "SELECT instance_id, COUNT(*) n FROM search_log WHERE message LIKE 'Could not reach %' GROUP BY 1 ORDER BY 1"
```

Expect: all 9 instances ran a cycle since the restart (the control), and each still has exactly one `"Could not reach"` row: a cycle writes one only when the instance's newest row is not one already (`_is_unreachable` in `engine/supervisor.py`).

Then Clear all logs, still mid-outage:

```bash
echo "clear-logs $(rv_req POST "$base" "$jar" /settings/admin/clear-logs)"; grep -oE 'Cleared [0-9]+ log rows?' "$RV_BODY"
for _ in $(seq 1 30); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE message LIKE 'Could not reach %'" | jq -r '.[0].n')"; [ "$n" -ge 9 ] && break; sleep 5; done; echo "Could not reach rows back for $n of 9 at $(rv_now)"
rv_q "$c" "SELECT action, cycle_trigger, message FROM search_log WHERE message LIKE 'Audit log cleared by admin%'" | jq -c '.[]'
```

Expect: 200 with `"Cleared "`, one `"Audit log cleared by admin"` row (trigger `system`), and every instance's `"Could not reach"` row back at its next retry, about 30 s plus the cycle.

## 4. Recovery

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
docker network connect --alias out-mock "$net" "$mock" && docker network connect --alias out-faults "$net" "$faults" && docker network connect --alias out-tagged "$net" "$tagged"; echo "reconnected at $(rv_now)"
for _ in $(seq 1 36); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND message LIKE '%is reachable again%'" | jq -r '.[0].n')"; [ "$n" -ge 9 ] && break; sleep 5; done; echo "reachable again: $n of 9 at $(rv_now)"
rv_rec out-4-recovery rv_q "$c" "SELECT id, instance_id, action, cycle_trigger, replace(message, char(10), ' ') AS message FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND (message LIKE '%reachable again%' OR action = 'error') ORDER BY id"
rv_rows "$c" 1 6
```

Reconnect with `--alias`: a disconnect drops the alias, and without it the instances stay unreachable. Then the leak count with `step=4`.

Expect: one `'<name>' (<url>) is reachable again` row per instance (`"is reachable again"`), its URL masked with `[secure]`, written after that cycle's own rows (in `rv_rows` the reachable row has the highest id of its cycle). In the 1.14.0 run they landed 25 to 49 s after the reconnect. No error row: the mocks answer normally, so every closing cycle runs its passes cleanly.

## 5. Healthy again, on Tagged

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
rv_mcall "$tagged" PUT /__tags__/sonarr '{"status":503}' > /dev/null
for _ in $(seq 1 30); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 3 AND action = 'error'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done; rv_rows "$c" 3 4
```

Expect: Tagged's next cycle writes the info row `"tag filter (fetch failed)"` (`"tag filter unavailable, skipping the "` missing pass) and then an error row, newest: the cycle raises the `/tag` error once the passes without labels have run. Then restore `/tag`:

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
rv_mcall "$tagged" PUT /__tags__/sonarr '{"tags":[{"id":9,"label":"rv-x"}],"items":{}}' > /dev/null
for _ in $(seq 1 30); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 3 AND message LIKE '%is healthy again'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done; rv_rows "$c" 3 6
rv_rec out-5-healthy-after rv_q "$c" "SELECT SUM(message LIKE '%is healthy again') AS healthy, SUM(message LIKE '%is healthy again' AND (prev LIKE 'Could not reach %' OR prev LIKE 'API key cannot be decrypted with the current master key%')) AS closed_wrong FROM (SELECT message, LAG(message) OVER (PARTITION BY instance_id ORDER BY id) AS prev FROM search_log)"
```

Expect: `'Tagged' is healthy again` (`"is healthy again"`) after the clean cycle's own rows; `healthy` at least 1 and `closed_wrong` 0: `"is healthy again"` never directly follows a `"Could not reach"` row or the key error (`"API key cannot be decrypted with the current master key"`), since `_settle_cycle` closes an outage with `"is reachable again"` instead.

## 6. An error on the first cycle back, on Creds Radarr

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
docker network disconnect "$net" "$faults" || exit 1
for _ in $(seq 1 30); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 2 AND message LIKE 'Could not reach %'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done; echo "Creds Radarr down: $n"
rv_mcall "$faults" PUT /__rules__ '[{"match": "/radarr/", "status": 401, "body": "{\"message\":\"Unauthorized\"}"}]'
docker network connect --alias out-faults "$net" "$faults"; echo "reconnected at $(rv_now)"
for _ in $(seq 1 30); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 2 AND message LIKE 'upgrade pool fetch failed%'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done
rv_rows "$c" 2 4; rv_rows "$c" 4 4
rv_req GET "$base" "$jar" /settings > /dev/null; for i in 2 4; do echo "Settings row $i: $(awk "/id=\"instance-row-$i\"/,/<\/tr>/" "$RV_BODY" | grep -oE 'status-pill--(error|active|disabled)' | head -1)"; done
rv_req GET "$base" "$jar" /api/status > /dev/null; jq -c '[.. | objects | select(has("failures_count"))]' "$RV_BODY"
```

Expect: Creds Radarr's newest row is that cycle's error, `"upgrade pool fetch failed: "` followed by HTTP 401 and the request path (as `_upgrade_pool_failure` in `engine/search_loop.py` formats it), with no `"is reachable again"` after its outage row: `_settle_cycle` leaves a failed cycle's error newest. Settings marks row 2 `"status-pill--error"` and `/api/status` lists it as an active error; Queue, on the same runner, writes its `"is reachable again"` and reads active (the control). Keep the rule for step 9.

## 7. Not rechecked yet, on Tagged

```bash
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
rv_mcall "$tagged" PUT /__tags__/sonarr '{"status":503}' > /dev/null
for _ in $(seq 1 30); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 3 AND action = 'error'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done; echo "Tagged error rows: $n"
docker network disconnect "$net" "$tagged" || exit 1
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-mark"
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'Application startup complete' 120 "$T"
for _ in $(seq 1 36); do alive "$c" || break; n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/out-mark") AND instance_id = 3 AND message LIKE 'Could not reach %'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done; echo "Tagged down after the restart: $n"
```

Then reconnect, restart again, and read the row while it is newest. It is newest only from the prime refresh, about a second after start, until Tagged's first cycle (its startup grace, 70 s), so run this block in one call:

```bash
docker network connect --alias out-tagged "$net" "$tagged"
T="$(rv_now)"; docker restart -t 30 "$c" > /dev/null; rv_wait "$c" 'Application startup complete' 120 "$T"
for _ in $(seq 1 60); do alive "$c" || break; r="$(rv_q "$c" "SELECT id, action, cycle_trigger, cycle_id, replace(message, char(10), ' ') AS message FROM search_log WHERE id = (SELECT MAX(id) FROM search_log WHERE instance_id = 3) AND message LIKE '%has not been rechecked yet%'" | jq -c '.[0] // empty')"; [ -n "$r" ] && break; sleep 1; done; echo "newest at $(rv_now): $r"
rv_logs_cards out-7-not-rechecked "$web" '/logs?instance_id=3&action=error&hide_system=false' out-7-not-rechecked.png dashboard
```

Expect: within seconds of the restart (the prime refresh that every instance start runs; the 20 s refresh comes later), Tagged's newest row is the error `'Tagged' (http://out-tagged:9100/sonarr) is reachable again, but its last error has not been rechecked yet: <the /tag error>` (`"but its last error has not been rechecked yet"`), with trigger `system` and no cycle id. The dashboard's links for Tagged read `/logs?instance_id=3&action=error&hide_system=false` (`"action=error&hide_system=false"`, built in `static/js/dashboard.js`), the Logs page there reports Hide system off (`hideSystem` false), and a card entry holds the not-rechecked text. The key error has no trigger and shows with Hide system on or off, so this row is the case that tells the link's switch apart. Restore `/tag` afterwards with `rv_mcall "$tagged" PUT /__tags__/sonarr '{"tags":[{"id":9,"label":"rv-x"}],"items":{}}'`.

## 8. Information rows never cover an open error, on Tagged

Arm `/tag` 503 again and wait for Tagged's error row as in step 5; record its id as `E` (`rv_rows "$c" 3 1`). Run the three cases one at a time. Each needs a scheduled cycle, since Run now skips the allowed-window gate on purpose: after each change wait for Tagged's next cycle (Sleep 1, so about 70 s), then read what landed above `E`:

```bash
rv_q "$c" "SELECT id, action, reason, cycle_trigger, replace(message, char(10), ' ') AS message FROM search_log WHERE instance_id = 3 AND id > <E> ORDER BY id" | jq -c '.[]'
docker logs --since "<time of the change>" "$c" 2>&1 | grep -F '[Tagged] skipping cycle: ' | tail -2
```

a. An allowed window that excludes now:

```bash
w="$(date -u -v+6H +%H):00-$(date -u -v+7H +%H):00"
rv_edit out-8-window "$(jq -cn --arg b "$web" --arg w "$w" '{base: $b, id: 3, inputs: {allowed_time_window: $w}}')"
```

Expect: no row above `E` with reason `"outside allowed time window"`, while the log shows the gate ran (`"skipping cycle: "` with that reason); `E` stays newest (`_newest_row_is_error` in `engine/search_loop.py`). Clear the window (`allowed_time_window: ""`).

b. Queue backpressure:

```bash
rv_mcall "$tagged" PUT /__queue__/sonarr '[1,2,3,4,5,6]' > /dev/null
rv_edit out-8-queue "$(jq -cn --arg b "$web" '{base: $b, id: 3, inputs: {queue_limit: 5}}')"
```

Expect: no row above `E` with reason `"queue backpressure ("`, while the log shows `[Tagged] skipping cycle: queue backpressure (6/5)`; `E` stays newest. Then `rv_mcall "$tagged" PUT /__queue__/sonarr '[]'` and Queue Limit back to 0.

c. A misspelled label, with `/tag` answering again:

```bash
rv_mcall "$tagged" PUT /__tags__/sonarr '{"tags":[{"id":9,"label":"rv-x"}],"items":{}}' > /dev/null
rv_edit out-8-typo "$(jq -cn --arg b "$web" '{base: $b, id: 3, inputs: {tag_filter_missing_exclude: "rv-typo"}}')"
```

Expect: an unknown label is dropped for the cycle and leaves its pass running, so the cycle runs cleanly and ends with `'Tagged' is healthy again`; no row with reason `"tag filter (unknown label)"` lands between `E` and that healthy row, since the info row is held back while the newest row is an error. The log shows the label was seen (`"tag filter: unknown label(s) on "`). Later cycles may write the unknown-label row on top of the healthy row; that is expected. Put the exclude back to `rv-x`.

## 9. Upgrade-list failures, on Creds Radarr (upgrade-only)

One rule at a time on the runner. For each, arm it, wait for Creds Radarr's next cycle, and read:

```bash
T="$(rv_now)"; rv_mcall "$faults" PUT /__rules__ '<rule>'
for _ in $(seq 1 30); do alive "$c" || break; n="$(docker logs --since "$T" "$c" 2>&1 | grep -cF '[Creds Radarr] upgrade pool fetch')"; [ "$n" -ge 1 ] && break; sleep 5; done
docker logs --since "$T" "$c" 2>&1 | grep -F '[Creds Radarr] upgrade pool fetch' | head -2; rv_rows "$c" 2 3
rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'
```

The rule's `hits` above 0 is the control that the cycle's request reached it.

| Rule | Expect |
|---|---|
| `[{"match": "/radarr/api/v3/movie", "status": 401}]` | error row `"upgrade pool fetch failed: "` with HTTP 401 and the path, no query; the card and Settings read failing |
| `[{"match": "/radarr/api/v3/movie", "status": 302, "location": "/login"}]` | error row `"upgrade pool fetch failed: "` with HTTP 302: the client never follows redirects |
| `[{"match": "/radarr/api/v3/movie", "status": 503}]` | WARNING `"upgrade pool fetch deferred: "`, no new row: the 302 error stays newest, since a deferred cycle proves only that the *arr answers |
| `[{"match": "/radarr/api/v3/movie", "delay": 35}]` | the same WARNING with `ReadTimeout` after the 30 s read timeout, no row |

Then pause the runner for 40 s:

```bash
T="$(rv_now)"; rv_mcall "$faults" PUT /__rules__ '[]' > /dev/null; docker pause "$faults" && for _ in $(seq 1 8); do alive "$c" || break; sleep 5; done; docker unpause "$faults"
docker logs --since "$T" "$c" 2>&1 | grep -F 'upgrade pool fetch' | tail -3; rv_rows "$c" 2 3; rv_rows "$c" 4 3
```

Expect: connects succeed and reads time out at 30 s (settled live in the 1.14.0 run): `"upgrade pool fetch deferred: "` with `ReadTimeout` and no row for Creds Radarr. Queue, on the same runner, may write a `"Could not reach"` row and later its `"is reachable again"`; record what it writes. Leave the rules empty.

## 10. Queue-status failures and a URL in a traceback, on Queue

```bash
rv_edit out-10-queue-limit "$(jq -cn --arg b "$web" '{base: $b, id: 4, inputs: {queue_limit: 5}}')"
before="$(rv_mcall "$faults" GET /__commands__/sonarr | jq '.commands | length')"; T="$(rv_now)"
rv_mcall "$faults" PUT /__rules__ '[{"match": "/sonarr/api/v3/queue/status", "body": "<html>login</html>", "content_type": "text/html"}]'
for _ in $(seq 1 30); do alive "$c" || break; n="$(docker logs --since "$T" "$c" 2>&1 | grep -cF '[Queue] queue status check failed')"; [ "$n" -ge 1 ] && break; sleep 5; done
for _ in $(seq 1 4); do alive "$c" || break; sleep 5; done; echo "commands $before -> $(rv_mcall "$faults" GET /__commands__/sonarr | jq '.commands | length')"; rv_rows "$c" 4 3
```

Expect: the WARNING `"queue status check failed; proceeding with search"` with a traceback, the cycle still searches (the command count grows) and no error row. This traceback holds no URL, so arm a 503 for one cycle to get one that does:

```bash
T="$(rv_now)"; rv_mcall "$faults" PUT /__rules__ '[{"match": "/sonarr/api/v3/queue/status", "status": 503}]'
for _ in $(seq 1 30); do alive "$c" || break; n="$(docker logs --since "$T" "$c" 2>&1 | grep -cF '[Queue] queue status check failed')"; [ "$n" -ge 1 ] && break; sleep 5; done
echo "httpx error lines with [secure]: $(docker logs --since "$T" "$c" 2>&1 | grep -F "for url '" | grep -cF '[secure]'); with the sentinel: $(docker logs --since "$T" "$c" 2>&1 | grep -cF -- "$S")"
rv_mcall "$faults" PUT /__rules__ '[]' > /dev/null
```

Expect: at least 1 traceback line holding httpx's `for url '` with `[secure]` (the formatter masks tracebacks too) and 0 sentinel. Set Queue Limit back to 0 with `rv_edit`.

## 11. Settings stays failing on an old error, on Creds Radarr

Arm `[{"match": "/radarr/api/v3/movie", "status": 401}]`, wait for Creds Radarr's error row (step 9's loop), then give it an allowed window that excludes now, so no later cycle writes over the error:

```bash
w="$(date -u -v+6H +%H):00-$(date -u -v+7H +%H):00"
rv_edit out-11-window "$(jq -cn --arg b "$web" --arg w "$w" '{base: $b, id: 2, inputs: {allowed_time_window: $w}}')"
docker stop -t 30 "$c" > /dev/null
rv_vx "$c" "UPDATE search_log SET timestamp = strftime('%Y-%m-%dT%H:%M:%fZ', timestamp, '-3 days') WHERE instance_id = 2"
rv_start "$c"; rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
rv_rows "$c" 2 2
rv_req GET "$base" "$jar" /settings > /dev/null; for i in 1 2; do echo "Settings row $i: $(awk "/id=\"instance-row-$i\"/,/<\/tr>/" "$RV_BODY" | grep -oE 'status-pill--(error|active|disabled)' | head -1)"; done
rv_logs_cards out-11-settings "$web" /settings out-11-settings.png
```

Back-date every row of the instance: Settings reads the newest row by time, so back-dating only the newest would leave an older row on top.

Expect: the back-dated error is still newest; Settings marks row 2 `"status-pill--error"` beside row 1's `"status-pill--active"` (the control), since `fetch_active_error_instance_ids` in `repositories/search_log.py` applies no time window; the screenshot shows the same. Then clear the window and the rules.

## 12. Optional: paged and per-item fetch failures

Run this when a bullet or the diff changes how a list walk handles a failing page or item. Two cases, built from the fault rules:

- One series' episode fetch failing: Queue (Sonarr, upgrade on, on the runner) with `[{"match": "/sonarr/api/v3/episode", "method": "GET", "status": 500}]`, then a refresh (a restart). Expect the WARNING `"failed to fetch episodes for series "` naming the series, then the upgrade list's incomplete WARNING, and the rule's `hits` above 0. Clear the rule.
- A failing second page. Lidarr's cutoff list must span two pages of 250, and step 1's `--items 200` gives it 120 rows, so recreate the runner with more items and other ratios (the partition is `partition_leaf_ids` in `tests/mock_arr/_common.py`). Creds Radarr and Queue point at the runner, so they log an outage while it is down. Arm the rule before adding a Lidarr with Missing and Cutoff off (with Cutoff on, its cutoff pass meets the page-2 rule first), so its first cycle, 10 s after the add, reads behind the rule:

```bash
docker rm -f -v "$faults" > /dev/null; rv_faults "$faults" "$net" out-faults --items 500 --seed 42 --missing-ratio 0.2 --cutoff-ratio 0.6 > /dev/null || exit 1
rv_wait "$faults" 'Application startup complete' 60 || exit 1
echo "Lidarr cutoff rows: $(rv_mcall "$faults" GET '/lidarr/api/v1/wanted/cutoff?page=1&pageSize=1' | jq .totalRecords)"
T="$(rv_now)"; rv_mcall "$faults" PUT /__rules__ '[{"match": "/lidarr/api/v1/wanted/cutoff\\?.*page=2", "status": 503}]'
. "$RV_BIN/form.sh" "$c" "$base" "$jar"; rv_form_add 'Paged Lidarr' lidarr http://out-faults:9100/lidarr missing_enabled=off cutoff_enabled=off
for _ in $(seq 1 30); do alive "$c" || break; n="$(docker logs --since "$T" "$c" 2>&1 | grep -cF '[Paged Lidarr] upgrade pool fetch')"; [ "$n" -ge 1 ] && break; sleep 5; done
docker logs --since "$T" "$c" 2>&1 | grep -F '[Paged Lidarr] upgrade pool fetch' | head -2; rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'
```

Expect: about 300 cutoff rows (more than 250), the rule's `hits` above 0 (the page-2 request reached it), no Lidarr upgrade search that cycle and `"upgrade pool fetch deferred: "`; with 401 instead of 503, an error row. Then clear the rules and recreate the runner with step 1's flags (`--items 200 --seed 42`) the same way.

## 13. Final leak count and stop

Run the leak count with `step=13`, then:

```bash
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" outages-masking
L="$RV_ART/logs/outages-masking.log"; echo "sentinel $(grep -cF -- "$S" "$L"); [secure] $(grep -cF '[secure]' "$L"); shutdown $(grep -cF 'Houndarr shutting down' "$L"); Traceback $(grep -cF Traceback "$L")"
```

Expect: exit 0; the sentinel 0 in the whole saved log beside a large `[secure]` count; `"Houndarr shutting down"` once per stop or restart; each `Traceback` belongs to a rule this scenario armed (read them; `rv_pair_errors` pairs an ERROR line with its exception).

## 14. Rows written by the previous version

Older releases masked URL passwords with a narrower pattern, so rows they stored can hold a password in clear, and the image under test shows stored rows on the Logs page, `/api/logs`, the dashboard banner and `/api/status`. This step looks for such a row in the previous tag's fixture, or has the previous tag write one, then boots the image under test on it with every *arr still unreachable, so the outage spans the upgrade.

```bash
pv="$(rv_n out-prev)"; pnet="$(rv_n out-prev-net)"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/fixture-restore.sh" "$pv" || exit 1
rv_net "$pnet" || exit 1
rv_vq "$pv" "SELECT id, name, type, enabled, instr(url, 'rvfixture') > 0 AS has_password FROM instances ORDER BY id" | jq -c '.[]'
cname='Creds Empty'; [ "$(rv_vq "$pv" "SELECT COUNT(*) n FROM instances WHERE name = 'Creds Empty'" | jq -r '.[0].n')" = 1 ] || cname=Creds; printf '%s\n' "$cname" > "$RV_TMP/out-prev-cname"; echo "empty-user instance: $cname"
echo "rows holding rvfixture: $(rv_vq "$pv" "SELECT COUNT(*) n FROM search_log WHERE instr(message, 'rvfixture') > 0" | jq -r '.[0].n')"
rv_vq "$pv" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-prev-mark"
```

`rvfixture` is the password `fixture-build.sh` gives both credential instances in the fixture: `Creds` (user `rvuser`) and `Creds Empty` (Radarr, an empty user name, the shape older releases stored in clear, as #955 describes). Read its `start` phase if that changed. A fixture built before `Creds Empty` was added lacks it, and `cname` falls back to `Creds`. If `fixture-restore.sh` warned that this run's `RV_PASS` differs from the one the fixture was built with, return NEEDS_USER now: every login below would fail.

When the row count is 1 or more, go to the boot. When it is 0 (the fixture's outage ended before that instance's cycle, or the previous tag masks the shape), have the previous tag write one first. With `cname` at `Creds`, the block first gives it the empty-user shape:

```bash
pv="$(rv_n out-prev)"; pnet="$(rv_n out-prev-net)"; old="$(rv_n out-prev-old)"; cname="$(cat "$RV_TMP/out-prev-cname")"
[ "$cname" = Creds ] && rv_vx "$pv" "UPDATE instances SET url = 'http://:rvfixture@fixture-mock:9100/sonarr' WHERE name = 'Creds'"
rv_run "$old" --network "$pnet" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$pv:/data" "$RV_PREV_IMAGE" > /dev/null || exit 1
rv_wait "$old" 'Application startup complete' 120 || exit 1
cid="$(rv_q "$old" "SELECT id FROM instances WHERE name = '$cname'" | jq -r '.[0].id')"; mark="$(cat "$RV_TMP/out-prev-mark")"
for _ in $(seq 1 60); do alive "$old" || break; n="$(rv_q "$old" "SELECT COUNT(*) n FROM search_log WHERE id > $mark AND instance_id = $cid AND message LIKE 'Could not reach %'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 5; done; echo "previous tag's Could not reach rows for $cname: $n"
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"
echo "rows holding rvfixture in clear: $(rv_vq "$pv" "SELECT COUNT(*) n FROM search_log WHERE instr(message, 'rvfixture') > 0" | jq -r '.[0].n')"
rv_vq "$pv" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/out-prev-mark"
```

If that count is also 0, the previous tag masks this shape: record the display part of this step NOT RUN ("the previous tag stored no clear password") and still run the boot for the log count.

Boot the image under test on the volume, on the network with no mock:

```bash
pv="$(rv_n out-prev)"; pnet="$(rv_n out-prev-net)"; pjar="$(rv_jar out-prev)"; cname="$(cat "$RV_TMP/out-prev-cname")"
rv_run "$pv" --network "$pnet" -p "$(rv_port 11):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$pv:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$pv" 'Application startup complete' 120 || exit 1
echo "login $(rv_login "$base" "$pjar")"
cid="$(rv_q "$pv" "SELECT id FROM instances WHERE name = '$cname'" | jq -r '.[0].id')"; echo "$cid" > "$RV_TMP/out-prev-cid"
echo "refresh warnings: $(docker logs "$pv" 2>&1 | grep -cF 'Supervisor: snapshot refresh failed for '); control, enabled instances: $(rv_q "$pv" "SELECT COUNT(*) n FROM instances WHERE enabled = 1" | jq -r '.[0].n')"
docker logs "$pv" 2>&1 | grep -F "startup grace for instance id=$cid"
```

Expect: startup on the previous tag's database (with the migration line when the schema changed), one `"Supervisor: snapshot refresh failed for "` WARNING per enabled instance (the count equals the control), and login 303. Any other login code means the fixture was built with another `RV_PASS`: return NEEDS_USER.

After that instance's first cycle (its grace from the last line above, plus a cycle; cap 5 minutes):

```bash
pv="$(rv_n out-prev)"; pjar="$(rv_jar out-prev)"; P=rvfixture; cname="$(cat "$RV_TMP/out-prev-cname")"; cid="$(cat "$RV_TMP/out-prev-cid")"; mark="$(cat "$RV_TMP/out-prev-mark")"
for _ in $(seq 1 60); do alive "$pv" || break; n="$(docker logs "$pv" 2>&1 | grep -cF "Supervisor: could not reach '$cname'")"; [ "$n" -ge 1 ] && break; sleep 5; done; echo "$cname cycles since the upgrade: $n"
echo "new Could not reach rows for $cname: $(rv_q "$pv" "SELECT COUNT(*) n FROM search_log WHERE id > $mark AND instance_id = $cid AND message LIKE 'Could not reach %'" | jq -r '.[0].n')"
{ echo "previous-version rows at $(rv_now)"
  echo "control, rows holding it: $(rv_q "$pv" "SELECT * FROM search_log" | grep -oF -- "$P" | grep -c .)"
  echo "container log: $(docker logs "$pv" 2>&1 | grep -cF -- "$P"); control, [secure] $(docker logs "$pv" 2>&1 | grep -cF '[secure]')"
  for u in /api/status '/logs?hide_system=false' '/api/logs?limit=5000&hide_system=false' /settings; do
    h="$(rv_req GET "$base" "$pjar" "$u")"
    echo "$u: http $h, old password $(grep -oF -- "$P" "$RV_BODY" | grep -c .), Could not reach $(grep -oF 'Could not reach' "$RV_BODY" | grep -c .), [secure] $(grep -oF '[secure]' "$RV_BODY" | grep -c .)"
  done; } | tee "$RV_ART/logs/out-leak-prev.txt"
rv_logs_cards out-14-prev "$(rv_bhost prev 11)" '/logs?hide_system=false' out-14-prev-logs.png dashboard
```

Expect:

- When the previous tag's `"Could not reach"` row for that instance was its newest row at the upgrade, the image under test writes no second one (0 new: `_is_unreachable` reads the stored row as the open outage), so that row stays newest and feeds the banner (`bannerRows` from `rv_logs_cards`) and `/api/status`.
- The container log counts the old password 0: the image under test masks every line it prints.
- `/api/status`, `/logs`, `/api/logs`, `/settings` and the banner rows: read the display paths at the commit (`services/metrics.py`, `services/log_query.py`, `routes/api/logs.py`, `templates/partials/log_rows.html`, `templates/_macros/instances.html`). When they apply `redact_url_credentials` to stored text, each counts 0 and shows `[secure]` in its place, and a nonzero count is a FAIL with a P0 shape. When they print stored text as is, a nonzero count is the failure #955 describes: while `gh issue view 955 -R av1155/houndarr --json state -q .state` prints `OPEN`, record each such row KNOWN #955; the open issue holds the bump, so the verdict is NO-GO while it stays open, and each such row is a FAIL once the issue is closed.

Then stop and save:

```bash
pv="$(rv_n out-prev)"; docker stop -t 30 "$pv" > /dev/null; rv_exit "$pv"; rv_logs "$pv" out-prev
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)
```

## Evidence to save

- `$RV_ART/logs/out-leak-<step>.txt` and `out-leak-prev.txt`: every leak count with its controls.
- `rv_rec` reads: `out-1-instances`, `out-3-outage-rows`, `out-3-after-restart`, `out-4-recovery`, `out-5-healthy-after`; paste each `rv_rows` read the Expect lines judge into the evidence file or save it with `rv_rec`.
- `$RV_ART/logs/edit-out-*.json` (each dialog edit) and `logs-out-*.json` (Logs cards, dashboard links and banner rows), with their screenshots in `$RV_ART/shots/out-*.png` and `dashboard-out-*.png`.
- The container logs `outages-masking.log` and `out-prev.log`, saved after each `docker stop`.
- The rules armed in steps 6 and 9 to 12, with the time each was armed and cleared.

## Known limits

- The key-error half of "healthy again never closes an open error" is not exercised: no instance here has an unreadable key. Running step 5 on key-loss's mixed state, where one instance's key is unreadable, would close it.
- Back-dating SQL stands in for elapsed time in step 11; cooldown expiry, hourly windows and retention purges in a running server stay untested.
- The mock never completes a search or honours `monitored`, and it reports one version per app.
- Credentials travel over plain HTTP between containers; TLS to an *arr is not exercised. A password holding `/`, `?` or `#`, where `redact_url_credentials`'s pattern stops, is not tried.
- Browser reads are headless playwright-cli. The 1.14.0 run's Claude in Chrome screenshots failed, so the visual record is the playwright-cli screenshots.
- Step 14 depends on the fixture's admin password being this run's `RV_PASS` (`fixture-restore.sh` warns when the hashes differ; `run.env` keeps `RV_PASS` the same across runs for that reason) and on what the previous tag stores; when it stores no clear password, rows from older tags with that shape are untested.
