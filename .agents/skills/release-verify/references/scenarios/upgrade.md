# Upgrade from the previous tag, with A/B

| Field | Value |
|---|---|
| Id | `upgrade` |
| Runs | every full run; step 16 only when `RV_OLDER_TAG` is set in `run.env`, with `RV_OLDER_IMAGE` (an older stable tag whose schema or migration path differs from the previous tag's) |
| Inputs from other scenarios | none. Needs the previous tag's fixture (`$RV_FIXTURES/$RV_PREV_TAG-lived.json`), and for step 16 the older tag's (`$RV_FIXTURES/$RV_OLDER_TAG-lived.json`); setup builds every fixture ([setup.md](../setup.md), Fixtures) before any scenario holds offset 3 |
| Port offsets (with browser host labels) | 6 `old`: the previous tag on the restored fixture. 7 `up`: the release on the upgraded copy. Step 16 reuses 7 after step 15 |
| Network and mocks | network `$(rv_n up-net)`; mock `$(rv_n up-mock)` under the alias `fixture-mock` with `--items 200 --seed 42` (the fixture manifest's `mock_flags`); nothing else joins this network |
| Volumes and fixtures | `$(rv_n up-fixture)` (restored, the previous tag runs on it), `$(rv_n up-base)` (baseline copy, never booted) and its `-dry` copy, `$(rv_n upgrade-fresh)`, `$(rv_n up-upgraded)` (the real boot; the rollback scenario's input, keep it). Step 16: `$(rv_n up-older)`, its `-dry` copy, `$(rv_n up-older-up)` |
| Locks | none. `fixture-<tag>` only while building a missing fixture (fixture-build.sh takes it); `chrome` only around a Claude in Chrome walk |
| Time | about 25 minutes: 3 on the previous tag, 3 for its outage, 1 for baseline and dry runs, 3 for the outage boot, and at least 10 of cycles after the reconnect, which steps 12 and 13 fill. Step 16 about 2 |
| Stop conditions | a dry run or the real boot exits non-zero, logs `Traceback`, `CRITICAL` or `Application startup failed`, or never reaches `Application startup complete`; rows, instances, settings or keys lost or changed beyond the predicted resets; `integrity_check` not `ok` or a non-empty `foreign_key_check` after any step; an instance key that no longer decrypts; the fixture's credential password in a row or log line the release wrote, or on a page |
| Bullet rows | migrations and schema changes; new or tightened limits and the resets they bring; new settings and their defaults on existing instances; health and outage rows across the upgrade; credential masking in new rows and log lines; engine, dashboard or widget changes visible on a lived-in database (each as an A/B pair); sessions across the upgrade |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh upgrade || exit 1; export RV_AGENT_ID="$RV_AGENT";`, which every Bash call needs. Each block sets the names it uses, since every call is a new shell. Save decisive reads with `rv_rec <label> <command>`.

The fixture has nine instances (`jq -c '.instances[]' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"`): one per type, the two credential shapes with the password `rvfixture` (`Creds`, a Sonarr whose URL names the user `rvuser`; `Creds Empty`, a Radarr whose URL has an empty user name) and a disabled Radarr named `Disabled`. The blocks look ids up by name.

## Steps

### 1. Predict

```bash
bash "$RV_BIN/upgrade-dry.sh" predict
git -C "$RV_WT" diff "$RV_PREV_TAG" HEAD -- src/houndarr/database.py
awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f' "$RV_WT/CHANGELOG.md"
```

Write into `$RV_ART/logs/upgrade-predict.md`, before any container starts:

- The schema step (fixture schema to the code's `SCHEMA_VERSION`) and every line the migrations and the self-heal pass will print for this fixture: the migration line, each rebuild, reset or repair line with the ids, names and old values it names, and the one-time markers the release writes (`grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u`).
- The structural changes: tables, columns (new columns land at the end of an existing table), CHECKs, indexes, triggers, settings keys.
- The plant table, only when the release adds or tightens a limit on a stored setting (a CHECK, a reset bound, a save validation): one row per limit, with the instance, a value the previous tag stores but the release refuses, the route (the previous tag's dialog through `maxless.sh`, or SQL when that dialog refuses it), and the reset line the code prints for it. Spread the plants over instances so one save never carries two of them.
- The A/B list: every matrix row of this scenario in `$RV_ART/matrix.md` that changes behaviour on an existing database, each with what the previous tag shows (A), what the release must show (B, from the bullet and the code at `RV_SHA`), and the read that tells them apart.

### 2. Network, mock and fixture

```bash
net=$(rv_n up-net); mock=$(rv_n up-mock); vold=$(rv_n up-fixture)
jq -c '{tag, schema, built_at, image_id: .image_id[7:19], mock_flags, counts}' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"
docker image inspect -f '{{.Id}}' "$RV_PREV_IMAGE" | cut -c8-19
rv_net "$net" && rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null
bash "$RV_BIN/fixture-restore.sh" "$vold"
```

Expect: the manifest's image id equals the local previous image's; its `counts` show rows in `instances`, `search_log` and `cooldowns`; the restore prints `restored` and no `WARNING` that this run's `RV_PASS` is not the fixture's.

### 3. Boot the previous tag on the fixture

```bash
net=$(rv_n up-net); vold=$(rv_n up-fixture); old=$(rv_n up-old)
rv_run "$old" --network "$net" -p "$(rv_port 6):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vold:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$old" 'Application startup complete' 120
rv_rec upgrade-login-old rv_login "$(rv_url 6)" "$(rv_jar old)"
rv_q "$old" "SELECT MAX(id) AS a0 FROM search_log" > "$RV_ART/logs/upgrade-a0.json"
echo "migrated $(rv_count "$old" 'Migrated database from schema version'), ready $(rv_count "$old" 'Database ready at')"
```

Expect: login 303; 0 migration lines beside 1 ready line (the fixture is at the previous tag's own schema). A login of 401 beside step 2's `WARNING` means this run's `RV_PASS` differs from the run that built the fixture: return NEEDS_USER with the recommendation to set `RV_PASS` back (setup.md keeps it the same across runs). A rebuild mid-run would take offset 3 and rewrite a tarball other lanes restore, so it waits until no lane holds offset 3 and runs with `REBUILD=1`.

### 4. A side on the previous tag

```bash
old=$(rv_n up-old); base=$(rv_url 6); jar=$(rv_jar old); m="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
for id in $(jq -r '.instances[] | select(.enabled == 1) | .id' "$m"); do
  echo "run-now $id: $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"
done
a0=$(jq -r '.[0].a0' "$RV_ART/logs/upgrade-a0.json")
bash "$RV_BIN/wait-rows.sh" "$old" "$(jq '[.instances[] | select(.enabled == 1)] | length * 3' "$m")" 140 \
  "SELECT COUNT(DISTINCT instance_id || search_kind) AS n FROM search_log WHERE id > $a0 AND action = 'searched'"
rv_rec upgrade-a-rows rv_q "$old" "SELECT instance_id, search_kind, action, COUNT(*) AS n FROM search_log WHERE id > $a0 GROUP BY 1, 2, 3"
curl -s -b "$jar" "$base/api/status" > "$RV_ART/logs/upgrade-a-status.json"
```

Expect: run-now answers 202 for each; every enabled instance has `searched` rows since `a0` from all three searches (missing, cutoff, upgrade). An instance without them gets its newest rows read (`rv_rows "$old" <id> 12`) before anything is judged on it.

Then record the A side of each A/B row from step 1 with the read it names. If an A side needs a state this container cannot reach, note it; W-verify can start the previous image on another copy of the fixture at offset 6 after step 6.

### 5. The exclude and the plants, through the previous tag's dialog

Set the general tag exclude of the instance named `Radarr`, which step 13 uses (no movie carries the tag yet, so nothing is excluded):

```bash
rid=$(jq -r '.instances[] | select(.name == "Radarr") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"); echo "Radarr is $rid"
bash "$RV_BIN/maxless.sh" old 6 "$rid" tag_filter_exclude rv-keep "$(rv_n up-old)"
```

Then each plant of step 1's table, one call each, last, so they run for only a few minutes:

```bash
bash "$RV_BIN/maxless.sh" old 6 <id> <field> <value> "$(rv_n up-old)"
```

Expect: `maxless: SAVED` with the stored value read back. `REFUSED` means that dialog cannot store the value: record the JSON line and plant it by SQL in step 7. A field the dialog lacks (`field` step) is planted by SQL too, and only if a database written by the previous tag could hold it.

### 6. Outage and stop

```bash
net=$(rv_n up-net); mock=$(rv_n up-mock); old=$(rv_n up-old)
rv_q "$old" "SELECT MAX(id) AS c0 FROM search_log" > "$RV_ART/logs/upgrade-c0.json"
docker network disconnect "$net" "$mock" && echo "mock disconnected at $(rv_now)"
c0=$(jq -r '.[0].c0' "$RV_ART/logs/upgrade-c0.json")
want=$(jq '[.instances[] | select(.enabled == 1)] | length' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
bash "$RV_BIN/wait-rows.sh" "$old" "$want" 140 \
  "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $c0 AND action = 'error' AND message LIKE 'Could not reach %'"
```

Expect one outage row per enabled instance, within about 3 minutes: when the wait gives up before that, run the block again without its `MAX(id)` and `disconnect` lines. When the mock goes away inside a cycle, failed-search rows come with them. Then the masking as the previous tag has it, and the stop:

```bash
old=$(rv_n up-old); c0=$(jq -r '.[0].c0' "$RV_ART/logs/upgrade-c0.json")
rv_rec upgrade-a-masking rv_q "$old" "SELECT instance_id, instr(message, 'rvfixture') > 0 AS has_password, instr(message, '[secure]') > 0 AS masked FROM search_log WHERE id > $c0 AND message LIKE 'Could not reach %' ORDER BY id"
echo "in the log: password $(rv_count "$old" rvfixture), masked $(rv_count "$old" ':[secure]@')"
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"; rv_logs "$old" upgrade-old
```

Expect 0 `has_password`, `masked` 1 for `Creds` and `Creds Empty`; in the log 0 beside a count above 0. Masking reads the same on both sides, so it is a regression check and never an A/B pair. Leave the mock disconnected.

### 7. Plants in the stopped database, and the baseline

Give `Disabled` a value of its own in every setting, so that a value the migration drops or copies from the wrong column can show; most settings hold their default on all nine rows. Then prepare the outage: `Creds` loses its open outage row, so the release has to write one itself, and `Creds Empty` gets one with the password in clear, as older releases stored it, so the pages have something to mask:

```bash
v=$(rv_n up-fixture); c0=$(jq -r '.[0].c0' "$RV_ART/logs/upgrade-c0.json")
docker run --rm -i -v "$v:/data" --entrypoint python "$RV_IMAGE" - Disabled < "$RV_BIN/plant-settings.py" | tee "$RV_ART/logs/upgrade-planted.txt"
rv_vx "$v" "DELETE FROM search_log WHERE id > $c0 AND message LIKE 'Could not reach %' AND instance_id IN (SELECT id FROM instances WHERE name = 'Creds'); INSERT INTO search_log (instance_id, action, cycle_trigger, message) SELECT id, 'error', 'scheduled', 'Could not reach http://:rvfixture@fixture-mock:9100/radarr' FROM instances WHERE name = 'Creds Empty';"
```

Expect every setting `planted` and `total_changes 2`. A plant of step 1's table that the dialog refused goes in now, one statement per call (`rv_vx "$(rv_n up-fixture)" "UPDATE instances SET <column> = <value> WHERE id = <id>;"`, `total_changes 1`); one that fails on a CHECK the previous tag's table already has shows that version could never store the value: record it and drop that plant.

```bash
v=$(rv_n up-fixture); vbase=$(rv_n up-base)
rv_vcopy "$v" "$vbase"
rv_vq "$vbase" "SELECT MAX(id) AS b0 FROM search_log" > "$RV_ART/logs/upgrade-b0.json"
```

### 8. Dry runs and compare

```bash
bash "$RV_BIN/dry-pair.sh" "$(rv_n up-base)" upgrade
```

It migrates a copy twice with no server and compares it with the baseline and with a new database; [long-jump](long-jump.md)'s step 3 shows it fail on a broken database. Expect `dry-pair upgrade: PASS`, and for the REVIEW lines, judged against the code at `RV_SHA` and step 1:

- every database line of run 1 is predicted, and each plant appears in its reset line with its id, name and old value;
- the structure changed as predicted and nowhere else; `search_log` and `cooldowns` keep `rows_same: true` unless the release migrates them;
- `changed` lists only planted limits going back to their defaults, `gone` is empty or renamed, and each `new` column holds its default for all nine ids, `Disabled` too (its planted search modes must not show up in a new column);
- against a new database: `definitions_differ` empty, and `only_this` holds the settings an install in use has. Columns added by `ALTER TABLE` sit at the end, so an older table's order may differ.

### 9. Real boot during the outage

```bash
net=$(rv_n up-net); vbase=$(rv_n up-base); vup=$(rv_n up-upgraded); new=$(rv_n up-new)
rv_vcopy "$vbase" "$vup"
rv_run "$new" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vup:/data" "$RV_IMAGE" > /dev/null
rv_wait "$new" 'Application startup complete' 120
sed -n 's/^[A-Z]* houndarr\.database: //p' "$RV_ART/logs/upgrade-dry-1.log" | while IFS= read -r m; do
  echo "x$(rv_count "$new" "$m") at line $(docker logs "$new" 2>&1 | grep -nF -- "$m" | head -1 | cut -d: -f1): $(printf '%s' "$m" | cut -c1-90)"
done
docker logs "$new" 2>&1 | grep -n -E 'Auth mode|Started server process|Master key loaded|retention|Database ready|started task|startup grace|snapshot refresh failed|Application startup'
echo "bad lines: $(docker logs "$new" 2>&1 | grep -cE 'Traceback|CRITICAL|Application startup failed|cannot be decrypted with')"
```

The container log prints `LEVEL:     message` with no logger name, so the loop matches each of the dry run's database messages by its text. Expect, in this order: each of those messages once (the CLI bootstrap migrates before uvicorn starts, and the app's own pass finds nothing left to do); `"Auth mode: builtin"`; `Started server process`; `"Master key loaded from"`; `"Search log retention disabled (HOUNDARR_LOG_RETENTION_DAYS=0)"`; `"Database ready at"`; one `"Supervisor: started task for instance"` per enabled instance; `Application startup complete`. With the mock away, one `"startup grace for instance id="` line and one `"Supervisor: snapshot refresh failed for "` WARNING per enabled instance. 0 bad lines.

Two rounds of Run now meet the outage at once; a scheduled first cycle would take up to 4 minutes:

```bash
new=$(rv_n up-new); base=$(rv_url 7); jar=$(rv_jar up); m="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json"); echo "login $(rv_login "$base" "$jar")"
for round in 1 2; do
  for id in $(jq -r '.instances[] | select(.enabled == 1) | .id' "$m"); do rv_req POST "$base" "$jar" "/api/instances/$id/run-now"; done | sort | uniq -c
  sleep 15
  echo "could-not-reach WARNINGs after round $round: $(rv_count "$new" 'Supervisor: could not reach ')"
done
rv_rec upgrade-outage-rows rv_q "$new" "SELECT i.name, COUNT(*) AS n, SUM(instr(s.message, 'rvfixture') > 0) AS with_password, SUM(instr(s.message, '[secure]') > 0) AS masked FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE s.id > $b0 AND s.message LIKE 'Could not reach %' GROUP BY 1"
echo "in the log: password $(rv_count "$new" rvfixture), masked Creds $(rv_count "$new" 'rvuser:[secure]@'), masked Creds Empty $(rv_count "$new" '//:[secure]@')"
```

Expect 202 for all, and WARNINGs that rise by at least one per enabled instance and round. Exactly one row, `Creds` with `n` 1, `with_password` 0 and `masked` 1: the release writes one row per outage, and takes an open one another version wrote as its own. In the log 0 beside two counts above 0.

The pages, while the outage is open:

```bash
new=$(rv_n up-new); base=$(rv_url 7); jar=$(rv_jar up); cid=$(jq -r '.instances[] | select(.name == "Creds Empty") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
pages() {
  for p in /api/status / /settings "/logs?instance_id=$cid&action=error&hide_system=false"; do
    echo "$p $(rv_req GET "$base" "$jar" "$p") password $(grep -oF rvfixture "$RV_BODY" | grep -c .) masked $(grep -oF ':[secure]@' "$RV_BODY" | grep -c .)"
  done
  rv_q "$new" "SELECT COUNT(*) AS stored_in_clear FROM search_log WHERE instr(message, 'rvfixture') > 0" | jq -c '.[0]'
}
rv_rec upgrade-outage-pages pages
```

Expect each 200 with password 0 and masked above 0, beside `stored_in_clear` 1. A password on a page is a P0 finding.

### 10. Sessions across the upgrade

```bash
sessions() {
  echo "previous tag's cookie: $(rv_hdr -b "$(rv_jar old)" "$(rv_url 7)/api/status")"
  sed -E $'s/(houndarr_session\t).{4}/\\1XXXX/' "$(rv_jar old)" > "$(rv_jar changed)"
  echo "the same with 4 characters changed: $(rv_hdr -b "$(rv_jar changed)" "$(rv_url 7)/api/status")"
}
rv_rec upgrade-sessions sessions
git -C "$RV_WT" diff --stat "$RV_PREV_TAG" HEAD -- src/houndarr/auth/session.py
```

Expect 200, then 302 to `/login`: sessions are signed with the stored `"session_secret"` setting, which the upgrade keeps. A 302 for the first passes only when `session.py` changed in the range and explains it.

### 11. Reconnect and close the outage

```bash
net=$(rv_n up-net); mock=$(rv_n up-mock); new=$(rv_n up-new); b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json")
docker network connect --alias fixture-mock "$net" "$mock" && rv_now | tee "$RV_ART/logs/upgrade-reconnect.txt"
want=$(jq '[.instances[] | select(.enabled == 1)] | length' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
bash "$RV_BIN/wait-rows.sh" "$new" "$want" 140 "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $b0 AND message LIKE '%is reachable again%'"
rv_rec upgrade-closing rv_q "$new" "SELECT id, timestamp, instance_id, action, cycle_trigger, replace(message, 'rvfixture', 'FIXTUREPASSWORD') AS message FROM search_log WHERE id > $b0 AND message LIKE '%is reachable again%' ORDER BY id"
```

Expect one closing row per enabled instance, each after its cycle's own rows. The loops start 30 s apart and retry every 30 s, so the last one closes about 5 minutes after the boot: repeat the call until then. A row from the 10-minute refresh (`cycle_trigger` `system`, no cycle before it) is right too. Each is an info row ending in `"is reachable again"`, or an error row that carries `"but its last error has not been rechecked yet"` when the row under the outage was an error and the closing cycle did not run cleanly. `Creds` and `Creds Empty` show `[secure]`, never `FIXTUREPASSWORD`.

### 12. A/B, B side, and the release's own pages

For each A/B row of step 1, make the read that names it on `new` and put A and B side by side in the evidence file. Counts that come from the snapshot refresh need a refresh after the reconnect: read them after step 15's restart, or after the 600 s cycle. Pass: B shows what the bullet and the code promise, and A differs as the bullet says. When both sides look the same the pair proves nothing: mark it INCONCLUSIVE and find a case that tells them apart.

Then a save through the release's dialog, which changes one value (`updated_at` alone proves nothing, since a cycle moves it too), and for each limit the release adds a value past it:

```bash
new=$(rv_n up-new); sid=$(jq -r '.instances[] | select(.name == "Sonarr") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
cid=$(jq -r '.instances[] | select(.name == "Creds") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
for id in "$sid" "$cid"; do bash "$RV_BIN/maxless.sh" up 7 "$id" sleep_interval_mins 2 "$new" | tail -1; done
bash "$RV_BIN/maxless.sh" up 7 <id> <limited field> <value past the release's limit> "$new"
```

Expect `maxless: SAVED` twice; `REFUSED` (exit 3) for a past-limit value, with the code's message among `messages` (`"or less."`, `"must be 0 or greater."` or `"must be at least "`). Step 15 shows that nothing else changed.

```bash
page() { bash "$RV_BIN/page-read.sh" "$1" "$(rv_bhost up 7)" / cards "$2" > /dev/null; /bin/ls -t "$RV_ART"/logs/page-read-"$1"-*.json | head -1; }
jq -c '[.cards[].text]' "$(page upnames .dash-card__name)"
jq -c '[.cards[] | {text: .text[0:60], buttons}]' "$(page upoff 'article.dash-card[data-disabled="true"]')"
```

Expect the manifest's nine names, and one disabled card, `Disabled`, whose Run now button is off.

### 13. The stored exclude still holds

```bash
rid=$(jq -r '.instances[] | select(.name == "Radarr") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
rv_rec upgrade-exclude bash "$RV_BIN/exclude-check.sh" "$(rv_n up-new)" "$(rv_n up-mock)" 7 "$rid" rv-keep
```

Expect `exclude-check: PASS`: with every movie tagged, no search and a row `"tag filter (excluded tag)"` for the movies it met; with the tags off, searches again. INCONCLUSIVE means every missing movie was on cooldown: never call that a failed exclude. The same guard holds for any other exclude-style check: make the excluded set all the instance could search, and show the searches return.

### 14. Nothing searched twice

At least 10 minutes after the time in `upgrade-reconnect.txt`:

```bash
new=$(rv_n up-new); a0=$(jq -r '.[0].a0' "$RV_ART/logs/upgrade-a0.json"); b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json")
rv_rec upgrade-overlap rv_q "$new" "SELECT b.instance_id, COUNT(DISTINCT CASE WHEN b.action = 'searched' THEN b.item_id END) AS again, COUNT(DISTINCT CASE WHEN b.action = 'skipped' AND b.reason LIKE '%cooldown%' THEN b.item_id END) AS held FROM search_log b WHERE b.id > $b0 AND EXISTS (SELECT 1 FROM search_log a WHERE a.instance_id = b.instance_id AND a.item_type = b.item_type AND a.item_id = b.item_id AND a.action = 'searched' AND a.id > $a0 AND a.id <= $b0) GROUP BY 1"
rv_rec upgrade-sides rv_q "$new" "SELECT instance_id, SUM(id > $a0 AND id <= $b0) AS a_side, SUM(id > $b0) AS b_side FROM search_log WHERE action = 'searched' GROUP BY 1"
```

Expect `a_side` and `b_side` above 0 for every enabled instance, `again` 0 in every row, and `held` above 0 in some: the release met items the previous tag had searched and left them alone, which is the control for the zeros. Rows up to `a0` don't count: the fixture's own cooldowns may have run out since it was built. An item searched again passes only through a documented path (a hot retry window, a cooldown of 0); take any other to the verify-algorithms skill before calling it a bug.

### 15. Restart, stop and hand over

```bash
new=$(rv_n up-new)
docker stop -t 30 "$new" > /dev/null; rv_exit "$new"; rv_start "$new"
rv_wait "$new" 'Application startup complete' 120 "$(rv_since "$new")"
again() {
  for m in 'Migrated database from schema version' 'Schema v' 'Database ready at'; do
    echo "$m: both boots $(rv_count "$new" "$m"), second $(docker logs --since "$(rv_since "$new")" "$new" 2>&1 | grep -cF -- "$m")"
  done
}
rv_rec upgrade-restart again
```

Expect exit 0, and in the second boot 0 migration and 0 `Schema v` lines beside `"Database ready at"` once. Read the snapshot counts step 12 left open, then:

```bash
new=$(rv_n up-new); vup=$(rv_n up-upgraded); b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json")
docker stop -t 30 "$new" > /dev/null; rv_exit "$new"; rv_logs "$new" upgrade-new
rv_snap "$vup" upgrade-final
jq -c '{integrity, foreign_key_check, orphans, counts: (.tables | map_values(.count))}' "$RV_ART/snap/upgrade-final.json"
bash "$RV_BIN/db-same.sh" "$(rv_n up-base)" "$vup" upgrade-same
rv_rec upgrade-password rv_vq "$vup" "SELECT COUNT(*) AS written, SUM(instr(COALESCE(message, '') || COALESCE(reason, '') || COALESCE(item_label, ''), 'rvfixture') > 0) AS with_password, SUM(instr(COALESCE(message, ''), '[secure]') > 0) AS masked FROM search_log WHERE id > $b0"
echo "saved log: password $(grep -cF rvfixture "$RV_ART/logs/upgrade-new.log"), masked $(grep -cF ':[secure]@' "$RV_ART/logs/upgrade-new.log"), shutdowns $(grep -cF 'Houndarr shutting down' "$RV_ART/logs/upgrade-new.log")"
```

Expect:

- exit 0, integrity `["ok"]`, an empty foreign key check, no orphans, 2 shutdowns;
- `db-same`: every log row and cooldown of the baseline still there and unchanged (`gone` empty, `changed` 0, `kind_changed` 0), no setting gone, and as differences only `sleep_interval_mins` on the two ids step 12 saved and any limit step 8 reset. `api_keys`: the same for all nine, with the two saved ids under `written_again`. A group under `sharing_a_key` comes from a fixture built before each instance had its own key: a swap inside it could not show;
- in the rows since `b0`, `with_password` 0 beside `written` above 100 and `masked` at least 3 (the outage row of `Creds` and two closing rows); in the saved log 0 beside a count above 0.

`$(rv_n up-upgraded)` is the rollback scenario's input: leave it stopped and unchanged. `Disabled` carries the planted settings in it, `Radarr` the exclude.

### 16. Older stable tag (only when `RV_OLDER_TAG` is set)

After step 15, with `new` stopped, so offset 7 is free. Predict as in step 1 from `git -C "$RV_WT" diff "$RV_OLDER_TAG" HEAD -- src/houndarr/database.py`. When the path runs the one-time range reset (a schema below 23), plant a value past its limit, or the reset has nothing to show:

```bash
vo=$(rv_n up-older)
bash "$RV_BIN/fixture-restore.sh" "$vo" "$RV_OLDER_TAG"
rv_vx "$vo" "UPDATE instances SET cooldown_days = 5000 WHERE name = 'Disabled';"
bash "$RV_BIN/dry-pair.sh" "$vo" upgrade-older
rv_vcopy "$vo" "$(rv_n up-older-up)" && bash "$RV_BIN/start-check.sh" up-older-new 7 "$(rv_n up-older-up)" "$(rv_n up-net)"
bash "$RV_BIN/db-same.sh" "$vo" "$(rv_n up-older-up)" upgrade-older-same
```

Expect step 8's rules for the dry runs, with a `"Schema v23: reset "` line for `cooldown_days` that names `Disabled` and 5000, and that cell the only `changed` value; `start-check up-older-new: PASS`, its first start printing the same database lines as the dry run; and from `db-same` no lost row, cooldown, setting or key, with that one cell as the difference.

## Evidence to save

- `$RV_ART/evidence/upgrade.md`: the plant table, the A/B table (A, B, read, verdict) and every check row, each with the file that holds its value.
- Logs: `upgrade-predict.md`, `upgrade-old.log` and `upgrade-new.log` (both saved after their stop), the `rv_rec` files above, `upgrade-dry-pair.txt`, `upgrade-same.txt` and step 16's `upgrade-older-*.txt` and `up-older-new-start-check.txt`, the `a0`, `b0` and `c0` files.
- `### Debrief notes`: commands that needed changes and their working form, traps hit, timings per step.

## Known limits

- The mock never completes a search and ignores `monitored`, so the checks see only what Houndarr sent, never the *arr's result.
- One *arr version per app in the mock; the fixture's credential URLs are a Sonarr's (`Creds`) and a Radarr's (`Creds Empty`) only, so masking on Lidarr, Readarr and Whisparr URLs stays untested here.
- Clock-driven behaviour in a running server (cooldown expiry, hourly windows, retention purges) is not exercised: the purge is off on every fixture boot.
- The fixture holds the previous tag's own short history (about five cycles, one outage); older databases are the long-jump scenario's ground.
- `VERSION` is not bumped at the release commit, so the new release's What's-new modal and update card never show on the upgraded database; whatsnew covers them.
- One Linux VM: amd64 images and NAS, Unraid or Synology file ownership across an upgrade stay with CI and the setup scenarios.
