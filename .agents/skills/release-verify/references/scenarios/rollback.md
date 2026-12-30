# Rollback to the previous tag and forward again

| Field | Value |
|---|---|
| Id | `rollback` |
| Runs | every full run, after the upgrade scenario |
| Inputs from other scenarios | the upgrade scenario's final volume `$(rv_n up-upgraded)`, stopped; this scenario only copies it |
| Port offsets (with browser host labels) | 7 `rbrel`: the release on the upgraded copy (step 2). 6 `rbold`: the previous tag on it (step 3). 7: the release again (step 4). Step 5 uses 7, 6 `rbfreshold` and 7. One container per offset at a time |
| Network and mocks | network `$(rv_n rb-net)`; mock `$(rv_n rb-mock)` under the alias `fixture-mock` with `--items 200 --seed 42`, so the upgraded instances' URLs resolve |
| Volumes and fixtures | `$(rv_n rb-start)` (the upgraded volume with step 2's plants, never booted), `$(rv_n rb-up)` (every container of steps 2 to 4 runs on it), `$(rv_n rb-mid)` (a copy of it between the two versions), `$(rv_n rb-fresh)` (a database the release creates in step 5) with its copies `-0` and `-1`. No fixture is restored here |
| Locks | none; `chrome` only around a Claude in Chrome walk |
| Time | about 25 minutes, 12 of them the previous tag's run in step 3; step 5 can start beside it |
| Stop conditions | the previous tag fails to start, exits or crashes on the release's database, or logs a schema error; it lowers `schema_version` or migrates; it drops or rewrites a table, column, index or trigger the release made; one of its saves or adds fails with a database error; a log row, a setting, a stored key's value or a cooldown is lost beyond what step 1 predicts; the forward boot migrates, reruns a one-time pass or fails; `integrity_check` not `ok` or a non-empty `foreign_key_check` after any step; an instance key that no longer decrypts |
| Bullet rows | schema changes; columns and settings keys the release adds; new or tightened limits (a value saved under the previous tag after a rollback); one-time markers; stored formats the previous tag reads back (row texts, settings values, any JSON or list column) |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh rollback || exit 1; export RV_AGENT_ID="$RV_AGENT";`, which every Bash call needs. Each block sets the names it uses. Save decisive reads with `rv_rec <label> <command>`.

## Steps

### 1. Predict

```bash
git -C "$RV_WT" diff "$RV_PREV_TAG" HEAD -- src/houndarr/database.py src/houndarr/services/cooldown_reconcile.py
git -C "$RV_WT" show "${RV_PREV_TAG}:src/houndarr/database.py" | grep -n -E 'SCHEMA_VERSION = |def _init_db_migrations|if current < SCHEMA_VERSION'
grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u
limits() { sed -n '/^# Upper limits/,/^# These bounds are defense/p'; }
diff <(git -C "$RV_WT" show "${RV_PREV_TAG}:src/houndarr/services/instance_validation.py" | limits) <(limits < "$RV_WT/src/houndarr/services/instance_validation.py") && echo "limits same"
limits < "$RV_WT/src/houndarr/services/instance_validation.py" | grep -c .
```

`limits same` needs a count above 0 beside it: two empty ranges are equal too. Write into `$RV_ART/logs/rollback-predict.md`, before any container starts, what the previous tag meets on the release's database:

- What it does with a stored `schema_version` above its own. At `RV_SHA` the code migrates only while the stored version is below its `SCHEMA_VERSION` and never lowers it; confirm the previous tag's copy says the same.
- Which of its own self-heal steps can act on the release's tables. A rebuild that looks for CHECK text the release changed would rebuild the table without the release's new columns; step 3's compare catches it as `columns_removed`.
- Whether each column the release adds has a default the previous tag's `INSERT` can rely on (a `NOT NULL` column without one breaks its instance add), and which of its saves a new CHECK could refuse.
- Which cooldowns the previous tag's refresh deletes. It runs right after every boot and drops each cooldown that is on none of the lists it builds, so every way of searching it does not know costs its cooldowns. v1.14.0 knows no cutoff search by season, artist or author: there the outcome reads "nothing lost except season, artist and author cooldowns", with their number, and the release may search those once more after the way back.
- The errors the previous tag logs against the mock that the release fixed: from the upgrade scenario's A side and the matrix's rows for the Fixed section, each with its cause. An ERROR line of step 3 that this list does not explain is a rollback failure. Expect an empty list when the A side showed none.
- The plant, only when the release adds or tightens a limit: a field, an instance and a value the previous tag stores but the release refuses.

### 2. The release's own values, on a copy of the upgraded volume

Two plants first. Old missing and cutoff cooldowns, as in a database months in use, give every instance something to search under both versions. A missing cooldown on a movie that is finished makes the release move it to the upgrade search, and the previous tag has to keep that row:

```bash
net=$(rv_n rb-net); mock=$(rv_n rb-mock); vs=$(rv_n rb-start); ago="strftime('%Y-%m-%dT%H:%M:%f', 'now'"
docker inspect -f '{{.State.Status}}' "$(rv_n up-new)"
rv_net "$net" && rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null && rv_wait "$mock" 'Application startup complete' 60
rv_vcopy "$(rv_n up-upgraded)" "$vs"
rv_vx "$vs" "UPDATE cooldowns SET searched_at = $ago, '-60 days') || '000Z' WHERE search_kind IN ('missing', 'cutoff');"
held=$(rv_vq "$vs" "SELECT item_id FROM cooldowns WHERE instance_id = (SELECT id FROM instances WHERE name = 'Creds Empty')" | jq -c 'map(.item_id)')
rv_mcall "$mock" GET /radarr/api/v3/movie | jq --argjson h "$held" '[.[] | select(.movieFile != null and .movieFile.qualityCutoffNotMet == false) | .id] - $h | .[0]' > "$RV_TMP/rollback-moved"
rv_vx "$vs" "INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at) SELECT id, $(cat "$RV_TMP/rollback-moved"), 'movie', 'missing', $ago, '-5 days') || '000Z' FROM instances WHERE name = 'Creds Empty';"
rv_vcopy "$vs" "$(rv_n rb-up)"
```

Expect the upgrade scenario's container `exited` (never copy a volume a running container writes), `total_changes` above 100, then 1.

```bash
net=$(rv_n rb-net); vrb=$(rv_n rb-up); rel=$(rv_n rb-rel)
rv_run "$rel" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vrb:/data" "$RV_IMAGE" > /dev/null
rv_wait "$rel" 'Application startup complete' 120
echo "login $(rv_login "$(rv_url 7)" "$(rv_jar rbrel)")"
```

Give the release each value the previous tag does not know: a column or settings key the release adds, one through the release's own dialog and the others through the same route with `form.sh`. `rv_edit` sets text fields, drop-downs and checkboxes; `maxless.sh` finds text fields only.

`<new field>` is a column the release adds to `instances`: the upgrade scenario's `upgrade-same.txt` lists them under `only_in_b`. Give it to an instance of the app it names, with a `<value>` other than its default (the CHECK in step 1's diff lists what it takes). After v1.14.0 they are the three cutoff search modes: `cutoff_sonarr_search_mode=season_context`, `cutoff_lidarr_search_mode=artist_context` and `cutoff_readarr_search_mode=author_context`. `<id>`, `<new fields>` and `<ids with a new value>` in this file mean these instances and columns.

```bash
rel=$(rv_n rb-rel); . "$RV_BIN/edit.sh"; . "$RV_BIN/form.sh" "$rel" "$(rv_url 7)" "$(rv_jar rbrel)"
rv_edit rbrel "$(jq -cn --arg b "$(rv_bhost rbrel 7)" '{base: $b, id: <id>, inputs: {"<new field>": "<value>"}, read: ["<new field>"]}')"
echo "next instance: $(rv_form_upd <id> <new field>=<value>)"
rv_rec rollback-values-release rv_q "$rel" "SELECT id, name, <new fields> FROM instances ORDER BY id"
(builtin cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)
sleep 45
```

Expect the result `saved`, 200, and the values stored on those ids alone. The 45 s let a cycle end that began with the old values. If the release adds no such value, record N/A and go on. Then run every enabled instance, show each value's effect, and stop:

```bash
rel=$(rv_n rb-rel); base=$(rv_url 7); jar=$(rv_jar rbrel)
s0=$(rv_q "$rel" "SELECT MAX(id) AS m FROM search_log" | jq -r '.[0].m'); echo "$s0" > "$RV_TMP/rollback-s0"
for id in $(rv_q "$rel" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'); do rv_req POST "$base" "$jar" "/api/instances/$id/run-now"; done | sort | uniq -c
bash "$RV_BIN/wait-rows.sh" "$rel" "$(rv_q "$rel" "SELECT SUM(missing_enabled + cutoff_enabled) AS n FROM instances WHERE enabled = 1" | jq -r '.[0].n')" 120 \
  "SELECT COUNT(DISTINCT instance_id || search_kind) AS n FROM search_log WHERE id > $s0 AND action = 'searched' AND search_kind IN ('missing', 'cutoff')"
sleep 20
rv_rec rollback-effect-release rv_q "$rel" "SELECT instance_id, search_kind, item_id < 0 AS grouped, action, reason, COUNT(*) AS n FROM search_log WHERE id > $s0 AND instance_id IN (<ids with a new value>) GROUP BY 1, 2, 3, 4, 5"
docker stop -t 30 "$rel" > /dev/null; rv_exit "$rel"; rv_logs "$rel" rollback-release
grep -F 'to the upgrade cooldown' "$RV_ART/logs/rollback-release.log"
rv_vcopy "$(rv_n rb-up)" "$(rv_n rb-mid)"
rv_snap "$(rv_n rb-mid)" rollback-0-release
rv_vq "$(rv_n rb-mid)" "SELECT MAX(id) AS r0 FROM search_log" > "$RV_ART/logs/rollback-r0.json"
jq -c '{integrity, foreign_key_check, orphans, markers: (.settings | with_entries(select(.key | test("^(schema_version|v[0-9]+_.*_complete)$"))))}' "$RV_ART/snap/rollback-0-release.json"
```

Expect 202 for all and a search from every missing and cutoff list; the effect of each new value in the rows (a search mode shows as `grouped` 1 on that search and no 0, an exclude as skips with their reason); one refresh line that `moved 1 to the upgrade cooldown`; exit 0, integrity `["ok"]`, an empty foreign key check, no orphans, and every marker the release writes at 1. A value without a visible effect proves nothing in step 3.

### 3. The previous tag on the release's database

```bash
net=$(rv_n rb-net); vrb=$(rv_n rb-up); old=$(rv_n rb-old); base=$(rv_url 6); jar=$(rv_jar rbold); r0=$(jq -r '.[0].r0' "$RV_ART/logs/rollback-r0.json")
rv_run "$old" --network "$net" -p "$(rv_port 6):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vrb:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$old" 'Application startup complete' 120
echo "health $(curl -s -o /dev/null -w '%{http_code}' "$base/api/health") login $(rv_login "$base" "$jar")"
for id in $(rv_q "$old" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'); do rv_req POST "$base" "$jar" "/api/instances/$id/run-now"; done | sort | uniq -c
bash "$RV_BIN/wait-rows.sh" "$old" "$(rv_q "$old" "SELECT SUM(missing_enabled + cutoff_enabled) AS n FROM instances WHERE enabled = 1" | jq -r '.[0].n')" 120 \
  "SELECT COUNT(DISTINCT instance_id || search_kind) AS n FROM search_log WHERE id > $r0 AND action = 'searched' AND search_kind IN ('missing', 'cutoff')"
```

Expect health 200, login 303, 202 for all, and searches from every list. With step 2's plant an instance that finds nothing is a finding to explain.

The stored values, the pages, an add and a save through the previous tag. The save changes a value, since `updated_at` alone moves with every cycle, and it goes to an instance that holds a release-only value; a second one to each other such instance:

```bash
old=$(rv_n rb-old); base=$(rv_url 6); jar=$(rv_jar rbold)
keys=$(grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u | paste -sd, -)
rv_rec rollback-version-old rv_q "$old" "SELECT key, value FROM settings WHERE key IN ('schema_version'${keys:+, $keys})"
for p in / /logs /settings /api/status; do echo "GET $p $(rv_req GET "$base" "$jar" "$p")"; done
echo "add $(rv_add "$base" "$jar" 'Added on rollback' sonarr http://fixture-mock:9100/sonarr random)"
bash "$RV_BIN/maxless.sh" rbold 6 <id> batch_size 6 "$old" | tail -1
rv_rec rollback-values-old rv_q "$old" "SELECT id, name, batch_size, <new fields> FROM instances ORDER BY id"
bash "$RV_BIN/page-read.sh" rbdash "$(rv_bhost rbold 6)" / cards .dash-card__name > /dev/null
jq -c '[.cards[].text]' "$(/bin/ls -t "$RV_ART"/logs/page-read-rbdash-*.json | head -1)"
```

Expect `schema_version` still the release's, every marker still 1; each page 200; the add 200, and its row with the release's default in every column the previous tag does not know; `maxless: SAVED`; the release-only values as step 2 stored them; and a dashboard with the name of every instance, the added one included. When step 1 planned a plant, save it through the same dialog now.

Leave it running until 12 minutes after its boot, so that its 10-minute refresh repeats once on this database (the 10 minutes count from the end of the first refresh, which waits for running cycles). Step 5's first block can run meanwhile, since offset 7 is free. Then stop and compare:

```bash
old=$(rv_n rb-old); vrb=$(rv_n rb-up); s="$RV_ART/snap"; r0=$(jq -r '.[0].r0' "$RV_ART/logs/rollback-r0.json")
rv_rec rollback-effect-old rv_q "$old" "SELECT instance_id, search_kind, item_id < 0 AS grouped, action, reason, COUNT(*) AS n FROM search_log WHERE id > $r0 AND instance_id IN (<ids with a new value>) GROUP BY 1, 2, 3, 4, 5"
rv_rec rollback-refresh rv_q "$old" "SELECT MIN(snapshot_refreshed_at) AS oldest_refresh, strftime('%Y-%m-%dT%H:%M:%fZ', 'now') AS now FROM instances WHERE enabled = 1"
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"; rv_logs "$old" rollback-old
echo "bad lines $(grep -cE 'Migrated database|CRITICAL|Application startup failed|no such (column|table)|OperationalError|IntegrityError|Exception in ASGI application' "$RV_ART/logs/rollback-old.log"), ERROR lines $(grep -c '^ERROR:' "$RV_ART/logs/rollback-old.log"), INFO lines $(grep -c '^INFO:' "$RV_ART/logs/rollback-old.log")"
rv_pair_errors . "$RV_ART/logs/rollback-old.log"
grep -F 'reconciled cooldowns for instance' "$RV_ART/logs/rollback-old.log"
rv_snap "$vrb" rollback-1-old
jq -n --slurpfile a "$s/rollback-0-release.json" --slurpfile b "$s/rollback-1-old.json" -f "$RV_BIN/snap-compare.jq" > "$RV_ART/logs/rollback-compare-old.json"
jq -c '{integrity_after, foreign_key_check_after, orphans, tables, removed: [.changed_tables[] | select(.columns_removed != [] or .sql_same == false) | .table], indexes, triggers, settings}' "$RV_ART/logs/rollback-compare-old.json"
bash "$RV_BIN/db-same.sh" "$(rv_n rb-mid)" "$vrb" rollback-same-old
```

Expect:

- the new values do nothing here: every row of those searches as the previous tag makes it (a grouped search mode shows as `grouped` 0 only), beside step 2's rows as the control;
- `oldest_refresh` within the last 3 minutes, exit 0, 0 bad lines, and 0 ERROR lines beside INFO lines, or each one paired with an error step 1 listed;
- integrity `["ok"]`, an empty foreign key check, no orphans; no table, column, index or trigger removed or changed (`removed` empty); `settings` with nothing added, removed or changed;
- `db-same`: no log row gone or changed; `gone` cooldowns only as step 1 predicted, all `grouped`, and as many as the `removed N stale row(s)` lines add up to; `kind_changed` and `date_changed` 0, so the moved cooldown is still there as the release left it; under `instances`, `new` with the added id and `changed` with the saved fields only; every key the same, with the saved ids under `written_again`.

A `single` cooldown that is gone, or one more than the lines count, is a loss: stop.

### 4. Forward again

While the previous tag ran, a short list such as Whisparr v2's (50 missing, 20 cutoff) can go on cooldown as a whole, and then nothing is left for the release to search. So the cooldowns that steps 2 and 3 wrote are aged first, as step 2 aged the older ones; `db-same` leaves out every item searched since the start, so its counts stay as they were:

```bash
net=$(rv_n rb-net); vrb=$(rv_n rb-up); ago="strftime('%Y-%m-%dT%H:%M:%f', 'now'"
rv_vq "$vrb" "SELECT MAX(id) AS f0 FROM search_log" > "$RV_ART/logs/rollback-f0.json"
rv_vx "$vrb" "UPDATE cooldowns SET searched_at = $ago, '-60 days') || '000Z' WHERE search_kind IN ('missing', 'cutoff') AND searched_at > $ago, '-1 day');"
bash "$RV_BIN/start-check.sh" rb-fwd 7 "$vrb" "$net"
f0=$(jq -r '.[0].f0' "$RV_ART/logs/rollback-f0.json")
rv_rec rollback-effect-fwd rv_vq "$vrb" "SELECT instance_id, search_kind, item_id < 0 AS grouped, action, reason, COUNT(*) AS n FROM search_log WHERE id > $f0 AND instance_id IN (<ids with a new value>) GROUP BY 1, 2, 3, 4, 5"
rv_rec rollback-added-fwd rv_vq "$vrb" "SELECT search_kind, action, COUNT(*) AS n FROM search_log WHERE id > $f0 AND instance_id = (SELECT id FROM instances WHERE name = 'Added on rollback') GROUP BY 1, 2"
bash "$RV_BIN/db-same.sh" "$(rv_n rb-start)" "$vrb" rollback-same-round
```

Expect `total_changes` above 100, then `start-check rb-fwd: PASS` with no `first start:` line: nothing migrates and no one-time pass runs again, though the previous tag had the database. The new values work again as in step 2, and the instance added under the previous tag searches. `db-same` over the whole round trip: every log row unchanged; no cooldown of the start gone, `kind_changed` 1 (the moved one) and `date_changed` 0; `changed` naming only what steps 2 and 3 saved; every key opens to the value it had before both versions wrote some of them again.

When step 1 planned a plant, it is still stored, since the one-time reset does not run again. Start `$(rv_n rb-fwd)` once more and show the release refusing that instance until the value is lowered (`bash "$RV_BIN/maxless.sh" rbfwd 7 <plant id> <plant field> <plant value> "$(rv_n rb-fwd)"`: `maxless: REFUSED`, exit 3, the code's limit message, the stored value unchanged). Record as an observation whether the `[Unreleased]` block tells operators so; if not, propose a release-note line.

### 5. A new database rolled back

The release creates the database, with one release-only value when step 2 had any (`cutoff_lidarr_search_mode=artist_context` after v1.14.0, on the Lidarr below):

```bash
net=$(rv_n rb-net); vf=$(rv_n rb-fresh); c=$(rv_n rb-new); base=$(rv_url 7); jar=$(rv_jar rbnew)
rv_vol "$vf"
rv_run "$c" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -v "$vf:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
. "$RV_BIN/form.sh" "$c" "$base" "$jar"
rv_form_add 'Fresh Sonarr' sonarr http://fixture-mock:9100/sonarr search_order=chronological
rv_form_add 'Fresh Radarr' radarr http://fixture-mock:9100/radarr
rv_form_add 'Fresh Lidarr' lidarr http://fixture-mock:9100/lidarr <new field>=<value>
for id in 1 2 3; do echo "run-now $id: $(rv_form_run "$id")"; done
bash "$RV_BIN/wait-rows.sh" "$c" 9 120 "SELECT COUNT(DISTINCT instance_id || search_kind) AS n FROM search_log WHERE action = 'searched'"
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" rollback-fresh-new
grep -cF 'Database initialized at schema version' "$RV_ART/logs/rollback-fresh-new.log"
rv_vcopy "$vf" "$vf-0"; rv_snap "$vf-0" rollback-fresh-0
jq -c '{integrity, markers: (.settings | with_entries(select(.key | test("^(schema_version|v[0-9]+_.*_complete)$"))))}' "$RV_ART/snap/rollback-fresh-0.json"
```

Expect setup 303, login 303, three adds of 200, searches of all three kinds from each, 1 initialized line, and every marker the fresh path writes at 1. Then the previous tag, once offset 6 is free:

```bash
net=$(rv_n rb-net); vf=$(rv_n rb-fresh); c=$(rv_n rb-fresh-old); base=$(rv_url 6); jar=$(rv_jar rbfreshold)
rv_run "$c" --network "$net" -p "$(rv_port 6):8877" -e TZ=UTC -v "$vf:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
echo "wrong password $(rv_login "$base" "$jar" wrong-password) right one $(rv_login "$base" "$jar")"
echo "add $(rv_add "$base" "$jar" 'Added on rollback' sonarr http://fixture-mock:9100/sonarr random)"
bash "$RV_BIN/maxless.sh" rbfreshold 6 3 batch_size 6 "$c" | tail -1
popup() {
  for v in "$RV_TARGET_VERSION" 1.0.0 "$(cat "$RV_WT/VERSION")"; do
    rv_x "$c" "UPDATE settings SET value = '$v' WHERE key = 'changelog_last_seen_version'" > /dev/null
    echo "last seen $v: $(rv_req GET "$base" "$jar" /settings/changelog/popup) window $(grep -c changelog-modal "$RV_BODY")"
  done
}
rv_rec rollback-fresh-popup popup
f=$(rv_q "$c" "SELECT MAX(id) AS m FROM search_log" | jq -r '.[0].m')
for id in 1 2 3 4; do echo "run-now $id: $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"; done
bash "$RV_BIN/wait-rows.sh" "$c" 8 120 "SELECT COUNT(DISTINCT instance_id || search_kind) AS n FROM search_log WHERE id > $f AND action = 'searched' AND search_kind IN ('missing', 'cutoff')"
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" rollback-fresh-old
echo "bad lines $(grep -cE 'Migrated database|CRITICAL|no such (column|table)|OperationalError|IntegrityError|Exception in ASGI application' "$RV_ART/logs/rollback-fresh-old.log"), ERROR lines $(grep -c '^ERROR:' "$RV_ART/logs/rollback-fresh-old.log"), INFO lines $(grep -c '^INFO:' "$RV_ART/logs/rollback-fresh-old.log")"
grep -E 'Schema v[0-9]+|reconciled cooldowns' "$RV_ART/logs/rollback-fresh-old.log"
bash "$RV_BIN/db-same.sh" "$vf-0" "$vf" rollback-same-fresh-old
rv_vcopy "$vf" "$vf-1"
```

Expect 401, then 303: the previous tag reads the password hash the release wrote. The add 200 and `maxless: SAVED`. The What's-new window stays away for the release's version (`window` 0), which the previous tag has never heard of, and shows for 1.0.0, the control. Then step 3's rules for the log and for `db-same`: every one-time pass the previous tag has finds its marker on the new database, or changes no value.

```bash
vf=$(rv_n rb-fresh)
bash "$RV_BIN/start-check.sh" rb-fresh-fwd 7 "$vf" "$(rv_n rb-net)"
bash "$RV_BIN/db-same.sh" "$vf-1" "$vf" rollback-same-fresh-fwd
```

Expect PASS with no `first start:` line, and `db-same: SAME`.

Leave the containers, volumes, network and mock for `rv_cleanup` at the end of the run, so the audit can read them.

## Evidence to save

- `$RV_ART/evidence/rollback.md`: every check row with the file that holds its value, and one result line that names what was lost and how many (or "nothing lost").
- Logs: `rollback-predict.md`, `rollback-release.log`, `rollback-old.log`, `rb-fwd.log`, `rollback-fresh-new.log`, `rollback-fresh-old.log`, `rb-fresh-fwd.log`, each saved after its container stopped; the `rv_rec` files above; the `rollback-same-*.txt` files, the snapshots and `rollback-compare-old.json`; every `maxless.sh` JSON line.
- `### Debrief notes`: commands that needed changes and their working form, traps hit, timings per step.

## Known limits

- The previous tag runs for 12 minutes: cooldown expiry, hourly windows and the retention purge (off here) are not exercised on the release's database.
- One step back only: a rollback to an older tag, or across two releases, is not run.
- Docker only: a native install's rollback and a Helm rollback onto the same volume claim are not run.
- The mock serves one *arr version per app, accepts any API key and never completes a search, so the previous tag's searches show only that it reads and writes the release's tables; `db-same` is what shows the keys.
