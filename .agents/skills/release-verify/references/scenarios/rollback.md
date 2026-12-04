# Rollback to the previous tag and forward again

| Field | Value |
|---|---|
| Id | `rollback` |
| Runs | every full run, after the upgrade scenario |
| Inputs from other scenarios | the upgrade scenario's final volume `$(rv_n up-upgraded)`, stopped; this scenario only copies it |
| Port offsets (with browser host labels) | 7 `rbrel`: the release on the upgraded copy (step 2). 6 `rbold`: the previous tag on it (step 3). 7 `rbfwd`: the release forward again (step 4). Step 5 reuses 7 `rbnew`, 6 `rbfreshold` and 7 `rbfreshfwd`. One container per offset at a time |
| Network and mocks | network `$(rv_n rb-net)`; mock `$(rv_n rb-mock)` under the alias `fixture-mock` with `--items 200 --seed 42`, so the upgraded instances' URLs resolve |
| Volumes and fixtures | `$(rv_n rb-up)` (a copy of the upgraded volume), `$(rv_n rb-fresh)` (a database the release creates in step 5). No fixture is restored here |
| Locks | none; `chrome` only around a Claude in Chrome walk |
| Time | about 35 minutes, a third of it waiting for cycles and startup grace. 1.14.0 run: 34 minutes, 12 of them waiting (two cycles, 4.5 minutes of previous-tag cycles, a 220 s startup grace) |
| Stop conditions | the previous tag fails to start, exits or crashes on the release's database, or logs a schema error; it lowers `schema_version` or migrates; it drops or rewrites a table, column, index or trigger the release made; one of its saves or adds fails with a database error; rows or values are lost beyond the runtime columns; the forward boot migrates, reruns a one-time pass or fails; `integrity_check` not `ok` or a non-empty `foreign_key_check` after any step; an instance key that no longer decrypts |
| Bullet rows | schema changes; columns and settings keys the release adds; new or tightened limits (a value saved under the previous tag after a rollback); one-time markers; stored formats the previous tag reads back (row texts, settings values, any JSON or list column) |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh rollback || exit 1;`, which every Bash call needs. Each block sets the names it uses. Save decisive reads with `rv_rec <label> <command>`.

## Steps

### 1. Predict

```bash
git -C "$RV_WT" diff "$RV_PREV_TAG" HEAD -- src/houndarr/database.py
git -C "$RV_WT" show "${RV_PREV_TAG}:src/houndarr/database.py" > "$RV_TMP/rollback-prev-database.py"
grep -n -E 'SCHEMA_VERSION = |def _init_db_migrations|if current < SCHEMA_VERSION' "$RV_TMP/rollback-prev-database.py"
grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u
```

Write into `$RV_ART/evidence/rollback.md`, before any container starts, what the previous tag meets on the release's database:

- What it does with a stored `schema_version` above its own. At `RV_SHA` the code migrates only while the stored version is below its `SCHEMA_VERSION` and never lowers it; confirm the previous tag's copy says the same.
- Which of its own self-heal steps can act on the release's tables. A rebuild that looks for CHECK text the release changed would rebuild the table without the release's new columns; the snapshot compares below catch it as `columns_removed`.
- Whether each column the release adds has a default the previous tag's `INSERT` can rely on (a `NOT NULL` column without one breaks its instance add), and which of its saves a new CHECK could refuse.
- The one-time markers the release writes (the grep above), and the one-time migration and repair lines the release logs, read from `database.py` at `RV_SHA` (`grep -n -E 'logger\.(info|warning)\(' "$RV_WT/src/houndarr/database.py"` and the message text each call passes), for step 4.
- The errors the previous tag logs against the mock that the release fixed: list each from the upgrade scenario's A side and the `[Unreleased]` block's Fixed bullets, with its cause. Step 3 pairs every ERROR line the previous tag logs with one of these; an ERROR this list does not explain is a rollback failure.
- The plant, when the release adds or tightens a limit: a field, an instance and a value the previous tag stores but the release refuses.

### 2. Release-only values on a copy of the upgraded volume

```bash
net=$(rv_n rb-net); mock=$(rv_n rb-mock); vrb=$(rv_n rb-up); rel=$(rv_n rb-rel)
docker inspect -f '{{.State.Status}}' "$(rv_n up-new)"
rv_net "$net" && rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null
rv_vcopy "$(rv_n up-upgraded)" "$vrb"
rv_run "$rel" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vrb:/data" "$RV_IMAGE" > /dev/null
rv_wait "$rel" 'Application startup complete' 120
echo "login $(rv_login "$(rv_url 7)" "$(rv_jar rbrel)")"
```

Expect the upgrade scenario's container `exited` (never copy a volume a running container writes), and login 303.

Give the release a value the previous tag does not know: a column or settings key the release adds, set through the release's own dialog, one call per value:

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" rbrel 7 <id> <new field> <value> "$(rv_n rb-rel)"
```

Make its effect visible before relying on it. For an exclude-style setting, tag in the mock what it should skip: every movie (`rv_tag_all "$mock" radarr <label>`), or every episode of one series (`rv_tag_all "$mock" sonarr <label> <series id>`). Then run that instance twice, about 75 s apart (two Run nows in a row give one cycle), and read its rows by reason: at least one `skipped` row with reason `"tag filter (excluded tag)"`, and no `searched` row for a tagged item. If the release adds no such value, record N/A and go on.

Run every enabled instance once so the release writes rows the previous tag will read:

```bash
rel=$(rv_n rb-rel); base=$(rv_url 7); jar=$(rv_jar rbrel)
s0=$(rv_q "$rel" "SELECT MAX(id) AS m FROM search_log" | jq -r '.[0].m')
for id in $(rv_q "$rel" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'); do
  echo "run-now $id: $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"
done
sleep 90
rv_q "$rel" "SELECT instance_id, action, COUNT(*) AS n FROM search_log WHERE id > $s0 GROUP BY 1, 2" | jq -c '.[]'
```

Expect run-now 202 for each and recent `searched` rows. Then stop and snapshot:

```bash
rel=$(rv_n rb-rel); vrb=$(rv_n rb-up)
docker stop -t 30 "$rel" > /dev/null; rv_exit "$rel"; rv_logs "$rel" rollback-release
rv_snap "$vrb" rollback-0-release
rv_vq "$vrb" "SELECT MAX(id) AS r0 FROM search_log" > "$RV_ART/logs/rollback-r0.json"
jq -c '{integrity, foreign_key_check, orphans, markers: (.settings | with_entries(select(.key | test("^(schema_version|v[0-9]+_.*_complete)$"))))}' "$RV_ART/snap/rollback-0-release.json"
```

Expect integrity `["ok"]`, an empty foreign key check, and every marker the release writes at 1.

### 3. The previous tag on the release's database

```bash
net=$(rv_n rb-net); vrb=$(rv_n rb-up); old=$(rv_n rb-old); base=$(rv_url 6); jar=$(rv_jar rbold)
rv_run "$old" --network "$net" -p "$(rv_port 6):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vrb:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$old" 'Application startup complete' 120
echo "health $(curl -s -o /dev/null -w '%{http_code}' "$base/api/health") login $(rv_login "$base" "$jar")"
docker logs "$old" 2>&1 | grep -n -E 'Migrated database|CRITICAL|Application startup failed|no such column|no such table|OperationalError|IntegrityError|Exception in ASGI application'
```

Expect health 200, login 303, and the grep prints nothing. Then run every enabled instance and wait for the previous tag's own searches (cap 6 minutes):

```bash
old=$(rv_n rb-old); mock=$(rv_n rb-mock); base=$(rv_url 6); jar=$(rv_jar rbold); r0=$(jq -r '.[0].r0' "$RV_ART/logs/rollback-r0.json")
n0=$(rv_mcall "$mock" GET /__commands__/sonarr | jq '.commands | length')
for id in $(rv_q "$old" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'); do
  echo "run-now $id: $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"
done
want=$(rv_q "$old" "SELECT COUNT(*) AS n FROM instances WHERE enabled = 1" | jq -r '.[0].n'); i=0; n=0
while [ "$i" -lt 36 ]; do
  [ "$(docker inspect -f '{{.State.Status}}' "$old")" = running ] || { echo "stopped: $(rv_exit "$old")"; break; }
  n=$(rv_q "$old" "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $r0 AND action = 'searched'" | jq -r '.[0].n')
  [ "$n" -ge "$want" ] && break
  sleep 10; i=$((i + 1))
done
echo "instances searching under the previous tag: $n of $want; new sonarr commands: $(($(rv_mcall "$mock" GET /__commands__/sonarr | jq '.commands | length') - n0))"
```

Expect every enabled instance searching and new commands in the mock. Read the ERROR lines once a few cycles have run:

```bash
old=$(rv_n rb-old)
rv_logs "$old" rollback-old-running
grep -n '^ERROR:' "$RV_ART/logs/rollback-old-running.log" | cut -c1-220
rv_pair_errors '^ERROR:' "$RV_ART/logs/rollback-old-running.log"
```

Expect every `ERROR:` line, and the exception its traceback ends with, to match an error step 1 listed with its cause. Any other ERROR line is a rollback failure.

The database through the previous tag. The settings query names its keys: `schema_version` and each marker step 1's grep printed, as an `IN` list:

```bash
old=$(rv_n rb-old)
keys=$(grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u | paste -sd, -); echo "markers: $keys"
rv_q "$old" "SELECT key, value FROM settings WHERE key IN ('schema_version'${keys:+, $keys})" | jq -c '.[]'
rv_q "$old" "SELECT * FROM instances ORDER BY id" | jq -c 'map(del(.encrypted_api_key)) | .[]' > "$RV_ART/logs/rollback-old-instances.jsonl"
```

Expect `schema_version` still the release's `SCHEMA_VERSION`, every marker still 1, and step 2's release-only values still stored.

Saves through the previous tag, the plant last and step 4 right after it (any Edit save also resets that instance's missing and cutoff page offsets to 1):

```bash
old=$(rv_n rb-old); base=$(rv_url 6); jar=$(rv_jar rbold)
for p in / /logs /settings; do echo "GET $p $(rv_req GET "$base" "$jar" "$p")"; done
echo "Logs with the release's rows: $(rv_req GET "$base" "$jar" '/logs?action=info&hide_system=false') $(grep -cF 'is reachable again' "$RV_BODY")"
echo "add $(rv_add "$base" "$jar" 'Added on rollback' sonarr http://fixture-mock:9100/sonarr random)"
rv_q "$old" "SELECT * FROM instances WHERE name = 'Added on rollback'" | jq -c 'map(del(.encrypted_api_key))'
```

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" rbold 6 <id> sleep_interval_mins <its current value> "$(rv_n rb-old)"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" rbold 6 <id> <plant field> <plant value> "$(rv_n rb-old)"
```

Expect: each page 200; the Logs page lists rows the release wrote (a count above 0 of `"is reachable again"` from the upgrade; the previous tag lists newest first and may hide system rows, so filter as above or by `instance_id`); the add answers 200 and its row holds the release's default in every column the previous tag does not know; each `maxless.sh` call prints `maxless: SAVED` (the plant's only when step 1 planned one). Then stop at once and save the log after the stop:

```bash
old=$(rv_n rb-old); vrb=$(rv_n rb-up); s="$RV_ART/snap"
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"; rv_logs "$old" rollback-old
echo "ASGI exceptions: $(rv_count "$old" 'Exception in ASGI application')"
rv_snap "$vrb" rollback-1-old
jq -n --slurpfile a "$s/rollback-0-release.json" --slurpfile b "$s/rollback-1-old.json" -f "$RV_BIN/snap-compare.jq" > "$RV_ART/logs/rollback-compare-old.json"
jq -c '{integrity_after, foreign_key_check_after, orphans, tables, removed: [.changed_tables[] | select(.columns_removed != [] or .sql_same == false) | .table], indexes, triggers, settings}' "$RV_ART/logs/rollback-compare-old.json"
```

Expect 0 ASGI exceptions beside the requests this step served (the pages and the add answered, the saves printed SAVED), integrity `["ok"]`, an empty foreign key check, no orphans; no table, column, index or trigger removed or changed (`removed` empty, `indexes` and `triggers` with nothing removed or changed); `schema_version` and every marker unchanged in `settings`; `instance_diffs` limited to runtime columns (offsets, snapshot columns, timestamps) and the saves, with the added instance new in `instance_ids`; release-only values unchanged; `search_log` and `cooldowns` grew.

### 4. Forward again

```bash
net=$(rv_n rb-net); vrb=$(rv_n rb-up); fwd=$(rv_n rb-fwd)
rv_vq "$vrb" "SELECT MAX(id) AS f0 FROM search_log" > "$RV_ART/logs/rollback-f0.json"
rv_run "$fwd" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vrb:/data" "$RV_IMAGE" > /dev/null
rv_wait "$fwd" 'Application startup complete' 120
echo "migration lines: $(rv_count "$fwd" 'Migrated database from schema version'); ready: $(rv_count "$fwd" 'Database ready at')"
docker logs "$fwd" 2>&1 | grep -n -F -e '<one-time prefix 1>' -e '<one-time prefix 2>'
docker logs "$fwd" 2>&1 | grep -nF 'Supervisor: started task for instance'
```

Use the one-time migration and repair lines step 1 read from `database.py` at `RV_SHA`, each as a literal prefix up to its first format placeholder. Expect 0 migration lines beside `"Database ready at"` once, no one-time line (the markers are set), and a `"Supervisor: started task for instance"` line for `Added on rollback`. Then:

```bash
fwd=$(rv_n rb-fwd); base=$(rv_url 7); jar=$(rv_jar rbfwd); f0=$(jq -r '.[0].f0' "$RV_ART/logs/rollback-f0.json")
echo "login $(rv_login "$base" "$jar")"
id=$(rv_q "$fwd" "SELECT id FROM instances WHERE name = 'Added on rollback'" | jq -r '.[0].id')
echo "run-now $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"; sleep 75
rv_q "$fwd" "SELECT action, COUNT(*) AS n FROM search_log WHERE instance_id = $id AND id > $f0 GROUP BY 1" | jq -c '.[]'
rv_q "$fwd" "SELECT id, <plant field> FROM instances WHERE id = <plant id>" | jq -c '.[]'
```

Expect `searched` rows for the instance added under the previous tag. When step 1 planned a plant, it is still stored: the release's one-time reset does not run again. Then show the release refusing that instance until the value is lowered, and the stored value unchanged:

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" rbfwd 7 <plant id> <plant field> <plant value> "$(rv_n rb-fwd)"
```

Expect `maxless: REFUSED` (exit 3) with the code's limit message among `messages` (`"or less."`, `"must be 0 or greater."` or `"must be at least "`). Record as an observation whether the `[Unreleased]` block tells operators that a value saved during a rollback survives the next upgrade and blocks that instance's saves until lowered; if it does not, propose a release-note line.

If step 2 set a release-only exclude, it still holds: Run now that instance twice, about 75 s apart, and expect skips with reason `"tag filter (excluded tag)"` and no search of a tagged item; then lift it in the mock (`rv_tag_clear "$mock" <app> <label>`), Run now once more and expect that instance to search again (the guard that the skips came from the setting).

Stop, snapshot and compare:

```bash
fwd=$(rv_n rb-fwd); vrb=$(rv_n rb-up); s="$RV_ART/snap"
docker stop -t 30 "$fwd" > /dev/null; rv_exit "$fwd"; rv_logs "$fwd" rollback-fwd
rv_snap "$vrb" rollback-2-fwd
jq -n --slurpfile a "$s/rollback-1-old.json" --slurpfile b "$s/rollback-2-fwd.json" -f "$RV_BIN/snap-compare.jq" > "$RV_ART/logs/rollback-compare-fwd.json"
jq -c '{integrity_after, foreign_key_check_after, orphans, tables, indexes, triggers, settings}' "$RV_ART/logs/rollback-compare-fwd.json"
rv_keys "$vrb"
```

Expect exit 0, integrity `["ok"]`, an empty foreign key check, no orphans, no structural change, `schema_version` and markers unchanged, and every key `ok`.

### 5. A fresh database rolled back

The release creates the database, the previous tag runs on it, then the release again:

```bash
net=$(rv_n rb-net); vf=$(rv_n rb-fresh); c=$(rv_n rb-new); base=$(rv_url 7); jar=$(rv_jar rbnew)
rv_vol "$vf"
rv_run "$c" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -v "$vf:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
echo "add $(rv_add "$base" "$jar" 'Fresh Sonarr' sonarr http://fixture-mock:9100/sonarr chronological)"
echo "add $(rv_add "$base" "$jar" 'Fresh Radarr' radarr http://fixture-mock:9100/radarr random)"
for id in $(rv_q "$c" "SELECT id FROM instances ORDER BY id" | jq -r '.[].id'); do echo "run-now $id: $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"; done
sleep 75
rv_q "$c" "SELECT instance_id, action, COUNT(*) AS n FROM search_log GROUP BY 1, 2" | jq -c '.[]'
echo "initialized: $(rv_count "$c" 'Database initialized at schema version')"
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" rollback-fresh-new
rv_snap "$vf" rollback-fresh-0
jq -c '{integrity, markers: (.settings | with_entries(select(.key | test("^(schema_version|v[0-9]+_.*_complete)$"))))}' "$RV_ART/snap/rollback-fresh-0.json"
```

Expect setup 303, both adds 200, `searched` rows for both, `"Database initialized at schema version"` once, and every marker the fresh path writes at 1.

Then the previous tag on it, judged as in step 3 (the log grep, the paired ERROR lines, searches, a save unchanged through `maxless.sh rbfreshold 6 ...` and one `rv_add`), with `c=$(rv_n rb-fresh-old)` on offset 6 and the base `$(rv_url 6)`. Every one-time pass the previous tag has must find its marker on the fresh database or run without changing a value: read each of its database lines. Stop it, `rv_snap "$vf" rollback-fresh-1`, and compare with `rollback-fresh-0` by step 3's rules.

Then the release again with `c=$(rv_n rb-fresh-fwd)` on offset 7: no migration and no one-time line beside `"Database ready at"` once, a started task for every enabled instance including the one the previous tag added, and `searched` rows from it after a Run now. Stop, `rv_snap "$vf" rollback-fresh-2`, compare with `rollback-fresh-1` by step 4's rules, and `rv_keys "$vf"`.

### 6. Clean up what only this scenario reads

`maxless.sh` closes the sessions it opens; still close every session this scenario used by name, from `$RV_PW`, and record what each close prints:

```bash
for s in rbrel rbold rbfwd rbfreshold; do (cd "$RV_PW" && playwright-cli -s="$RV_SESSION-$s" close); done
```

Leave the containers, volumes, network and mock for `rv_cleanup` at the end of the run, so the audit can read them.

## Evidence to save

- `$RV_ART/evidence/rollback.md`: the predictions, every check row, the plant and the observation on whether the release notes mention it.
- Logs, each saved after its container stopped: `rollback-release.log`, `rollback-old.log` (and `rollback-old-running.log`, read for the ERROR pairing), `rollback-fwd.log`, `rollback-fresh-*.log`; the `r0` and `f0` files; `rollback-old-instances.jsonl`.
- Snapshots `rollback-0-release`, `rollback-1-old`, `rollback-2-fwd`, `rollback-fresh-0`, `-1`, `-2`, and the compares `rollback-compare-old.json`, `rollback-compare-fwd.json` and the fresh pair's.
- Every `maxless.sh` JSON line, the `rv_keys` output, and the integrity and foreign-key reads after each step.
- `### Debrief notes`: commands that needed changes and their working form, traps hit, timings per step.

## Known limits

- The previous tag runs for minutes: its 600 s refresh loop, cooldown expiry, hourly windows and the retention purge (off here) are not exercised on the release's database.
- One step back only: a rollback to an older tag, or across two releases, is not run.
- Docker only: a native install's rollback and a Helm rollback onto the same volume claim are not run.
- The mock serves one *arr version per app and never completes a search, so the previous tag's searches show only that it reads and writes the release's tables.
