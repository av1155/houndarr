# Upgrade from the previous tag, with A/B

| Field | Value |
|---|---|
| Id | `upgrade` |
| Runs | every full run; step 16 only when `RV_OLDER_TAG` is set in `run.env`, with `RV_OLDER_IMAGE` (an older stable tag whose schema or migration path differs from the previous tag's) |
| Inputs from other scenarios | none. Needs the previous tag's fixture (`$RV_FIXTURES/$RV_PREV_TAG-lived.json`), and for step 16 the older tag's (`$RV_FIXTURES/$RV_OLDER_TAG-lived.json`); setup builds every fixture ([setup.md](../setup.md), Fixtures) before any scenario holds offset 3 |
| Port offsets (with browser host labels) | 6 `old`: the previous tag on the restored fixture. 7 `up`: the release on the upgraded copy. Step 16 reuses 7 as `olderup` after step 15 |
| Network and mocks | network `$(rv_n up-net)`; mock `$(rv_n up-mock)` under the alias `fixture-mock` with `--items 200 --seed 42` (the fixture manifest's `mock_flags`); nothing else joins this network |
| Volumes and fixtures | `$(rv_n up-fixture)` (restored, the previous tag runs on it), `$(rv_n up-base)` (baseline copy, never booted), `$(rv_n up-dry)`, `$(rv_n up-fresh)`, `$(rv_n up-upgraded)` (the real boot; the rollback scenario's input, keep it). Step 16: `$(rv_n up-older)`, `$(rv_n up-older-dry)`, `$(rv_n up-older-up)` |
| Locks | none. `fixture-<tag>` only while building a missing fixture (fixture-build.sh takes it); `chrome` only around a Claude in Chrome walk |
| Time | about 50 minutes: 6 on the previous tag, 4 for the outage boot, a 10-minute overlap window, 5 for the exclude check, the rest reads. Step 16 about 12. 1.14.0 run: 40 minutes (14 building and running the previous tag, a 10-minute overlap window), the older tag 31, and a 7-minute repair of the exclude check |
| Stop conditions | a dry run or the real boot exits non-zero, logs `Traceback`, `CRITICAL` or `Application startup failed`, or never reaches `Application startup complete`; rows, instances, settings or keys lost or changed beyond the predicted resets; `integrity_check` not `ok` or a non-empty `foreign_key_check` after any step; an instance key that no longer decrypts; the fixture's credential password in a row or log line the release wrote |
| Bullet rows | migrations and schema changes; new or tightened limits and the resets they bring; new settings and their defaults on existing instances; health and outage rows across the upgrade; credential masking in new rows and log lines; engine, dashboard or widget changes visible on a lived-in database (each as an A/B pair); sessions across the upgrade |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh upgrade || exit 1;`, which every Bash call needs. Each block sets the names it uses, since every call is a new shell. Save decisive reads with `rv_rec <label> <command>`. The fixture's instances, ids and names are in its manifest (`jq -c '.instances[]' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"`). `scripts/fixture-build.sh` adds nine: one per type, the two credential shapes with the password `rvfixture` (`Creds`, a Sonarr whose URL names the user `rvuser`; `Creds Empty`, a Radarr whose URL has an empty user name) and a disabled Radarr named `Disabled`. A fixture built before `Creds Empty` was added lacks it; the blocks below look every id up by name and skip what the manifest does not list. When this run's `RV_PASS` is not the one the fixture was set up with, `fixture-restore.sh` prints a `WARNING` saying so; then return NEEDS_USER (step 3). Its other `WARNING`, that the manifest records no `admin_password_sha256`, leaves the login in step 3 to decide.

## Steps

### 1. Predict

```bash
bash "$RV_BIN/upgrade-dry.sh" predict
git -C "$RV_WT" diff "$RV_PREV_TAG" HEAD -- src/houndarr/database.py
awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f' "$RV_WT/CHANGELOG.md"
```

Write into `$RV_ART/evidence/upgrade.md`, before any container starts:

- The schema step (fixture schema to the code's `SCHEMA_VERSION`) and every line the migrations and the self-heal pass will print for this fixture: the migration line, each rebuild, reset or repair line with the ids, names and old values it names, and the one-time markers the release writes (`grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u`).
- The structural changes: tables, columns (new columns land at the end of an existing table), CHECKs, indexes, triggers, settings keys.
- The plant table, when the release adds or tightens a limit (a CHECK, a reset bound, a save validation): one row per limit, with the instance, a value the previous tag stores but the release refuses (one above the new maximum, and one below the minimum where the previous tag allows it), the route (the previous tag's dialog through `maxless.sh`, or SQL when that dialog refuses it), and the reset line the code prints for it. Spread the plants over instances so one save never carries two of them.
- The A/B list: every matrix row of this scenario in `$RV_ART/matrix.md` that changes behaviour on an existing database, each with what the previous tag shows (A), what the release must show (B, from the bullet and the code at `RV_SHA`), and the read that tells them apart.

### 2. Network, mock and fixture

```bash
net=$(rv_n up-net); mock=$(rv_n up-mock); vold=$(rv_n up-fixture)
jq -c '{tag, schema, built_at, image_id: .image_id[7:19], mock_flags, counts}' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"
docker image inspect -f '{{.Id}}' "$RV_PREV_IMAGE" | cut -c8-19
rv_net "$net" && rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null
bash "$RV_BIN/fixture-restore.sh" "$vold"
```

Expect: the manifest's image id equals the local previous image's; its `counts` show rows in `instances`, `search_log` and `cooldowns` (the positive control for every "rows unchanged" claim below); the restore prints `restored` and no `WARNING` that this run's `RV_PASS` is not the fixture's.

### 3. Boot the previous tag on the fixture

```bash
net=$(rv_n up-net); vold=$(rv_n up-fixture); old=$(rv_n up-old)
rv_run "$old" --network "$net" -p "$(rv_port 6):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vold:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$old" 'Application startup complete' 120
echo "login $(rv_login "$(rv_url 6)" "$(rv_jar old)")"
rv_q "$old" "SELECT MAX(id) AS a0 FROM search_log" > "$RV_ART/logs/upgrade-a0.json"
rv_count "$old" 'Migrated database from schema version'
```

Expect: startup within 120 s; login 303; 0 migration lines (the fixture is at the previous tag's own schema). A login other than 303, or step 2's `WARNING` that `RV_PASS` is not the fixture's, means this run's `RV_PASS` differs from the run that built the fixture. Return NEEDS_USER with the recommendation to set `RV_PASS` back to the fixture's (setup.md keeps it the same across runs); a rebuild mid-run would take offset 3 and rewrite a tarball other lanes restore, so it waits until no lane holds offset 3 and runs with `REBUILD=1`.

### 4. A side on the previous tag

Run every enabled instance once, then wait for searches:

```bash
old=$(rv_n up-old); base=$(rv_url 6); jar=$(rv_jar old); m="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
for id in $(jq -r '.instances[] | select(.enabled == 1) | .id' "$m"); do
  echo "run-now $id: $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"
done
a0=$(jq -r '.[0].a0' "$RV_ART/logs/upgrade-a0.json"); want=$(jq '[.instances[] | select(.enabled == 1)] | length' "$m"); i=0; n=0
while [ "$i" -lt 36 ]; do
  [ "$(docker inspect -f '{{.State.Status}}' "$old")" = running ] || { echo "stopped: $(rv_exit "$old")"; break; }
  n=$(rv_q "$old" "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $a0 AND action = 'searched'" | jq -r '.[0].n')
  [ "$n" -ge "$want" ] && break
  sleep 10; i=$((i + 1))
done
echo "instances with searches since the boot: $n of $want"
rv_q "$old" "SELECT instance_id, action, COUNT(*) AS n FROM search_log WHERE id > $a0 GROUP BY 1, 2 ORDER BY 1, 2" | jq -c '.[]'
curl -s -b "$jar" "$base/api/status" > "$RV_ART/logs/upgrade-a-status.json"
```

Expect: run-now answers 202 for each; every enabled instance has `searched` rows since `a0`. An instance with none after the cap goes to the evidence file with its newest rows (`rv_rows "$old" <id> 12`) before anything is judged on it.

Then record the A side of each A/B row from step 1 with the read it names: rows (`rv_rows`, `rv_newest`), `/api/status`, a page through playwright-cli, the widget (its key in a 600-mode file, never printed), or a log count. If an A side needs a state this container cannot reach, note it; W-verify can start the previous image on another copy of the fixture at offset 6 after step 6.

### 5. Plants and the exclude setting, through the previous tag's dialog

The mock must answer: Save stays off until Test Connection passes. Run each plant from step 1's table, one call each, plants last and straight into step 6 so they run for only a few minutes (any Edit save also resets that instance's missing and cutoff page offsets to 1):

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" old 6 <id> <field> <value> "$(rv_n up-old)"
```

Before the plants, set the general tag exclude of the instance named `Radarr`, which step 14 uses (the tags go on in the mock later, so nothing is excluded yet):

```bash
rid=$(jq -r '.instances[] | select(.name == "Radarr") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"); echo "Radarr is $rid"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" old 6 "$rid" tag_filter_exclude rv-keep "$(rv_n up-old)"
```

`maxless.sh` opens playwright-cli session `$RV_SESSION-old` when it is not open, logs in, and closes it again before it exits.

Expect: `maxless: SAVED` with the stored value read back. `REFUSED` or a Test Connection the previous tag demands again means its dialog cannot store that value: record the JSON line and plant it by SQL in step 7. A field the previous tag's dialog lacks (`field` step) is planted by SQL too, and only if a database written by the previous tag could hold it.

### 6. Ledgers, outage, stop

```bash
net=$(rv_n up-net); mock=$(rv_n up-mock); old=$(rv_n up-old)
for a in sonarr radarr lidarr readarr whisparr_v2 whisparr_v3; do
  rv_mcall "$mock" GET "/__commands__/$a" > "$RV_ART/snap/upgrade-cmds-$a-before.json"
done
rv_q "$old" "SELECT MAX(id) AS c0 FROM search_log" > "$RV_ART/logs/upgrade-c0.json"
docker network disconnect "$net" "$mock" && echo "mock disconnected at $(rv_now)"
```

Wait for one outage row per enabled instance (cap 5 minutes):

```bash
old=$(rv_n up-old); c0=$(jq -r '.[0].c0' "$RV_ART/logs/upgrade-c0.json")
want=$(jq '[.instances[] | select(.enabled == 1)] | length' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"); i=0; n=0
while [ "$i" -lt 30 ]; do
  [ "$(docker inspect -f '{{.State.Status}}' "$old")" = running ] || { echo "stopped: $(rv_exit "$old")"; break; }
  n=$(rv_q "$old" "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $c0 AND action = 'error' AND message LIKE 'Could not reach %'" | jq -r '.[0].n')
  [ "$n" -ge "$want" ] && break
  sleep 10; i=$((i + 1))
done
echo "instances with an outage row: $n of $want"
rv_q "$old" "SELECT instance_id, instr(message, 'rvfixture') > 0 AS has_password, instr(message, '[secure]') > 0 AS masked FROM search_log WHERE id > $c0 AND message LIKE 'Could not reach %' ORDER BY id" | jq -c '.[]'
echo "fixture password in the previous tag's log: $(rv_count "$old" rvfixture); Creds user named: $(rv_count "$old" 'rvuser'); empty-user URLs: $(rv_count "$old" '//:rvfixture@')"
```

The outage row need not be an instance's newest: in the 1.14.0 run the previous tag wrote an info row on top at each retry, so the query counts any outage row since `c0`. Record the masking columns and the counts as the A side for masking, per credential shape: `Creds` (a user name) and `Creds Empty` (an empty user name), when the manifest lists it. Then stop and save the log after the stop, so it holds the shutdown lines:

```bash
old=$(rv_n up-old)
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"; rv_logs "$old" upgrade-old
```

Leave the mock disconnected.

### 7. SQL plants and the baseline

One statement per call, so a refusal names its value:

```bash
rv_vx "$(rv_n up-fixture)" "UPDATE instances SET <column> = <value> WHERE id = <id>;"
```

Expect `total_changes 1` for each. A statement that fails on a CHECK the previous tag's table already has shows that version could never store the value: record it and drop that plant. Then copy and snapshot the baseline:

```bash
vold=$(rv_n up-fixture); vbase=$(rv_n up-base)
rv_vcopy "$vold" "$vbase"
rv_snap "$vbase" upgrade-base
rv_vq "$vbase" "SELECT MAX(id) AS b0 FROM search_log" > "$RV_ART/logs/upgrade-b0.json"
jq -c '{integrity, foreign_key_check, orphans, counts: (.tables | map_values(.count))}' "$RV_ART/snap/upgrade-base.json"
```

Expect: every planted value is stored in `upgrade-base.json`'s `instances` (a plant that did not land cannot prove its reset); `integrity` `["ok"]`.

### 8. Dry run and snapshot compare

The same reads `upgrade-dry.sh run` makes, on this baseline instead of a fresh restore (the fresh reference migrates twice, as a server's first boot does):

```bash
vbase=$(rv_n up-base); vdry=$(rv_n up-dry); vfresh=$(rv_n up-fresh); s="$RV_ART/snap"; l="$RV_ART/logs"
rv_vcopy "$vbase" "$vdry"
rv_dry "$vdry" > "$l/upgrade-dry-1.log" 2>&1; echo "dry run 1 exit $?"
rv_snap "$vdry" upgrade-dry-1
rv_vol "$vfresh" && rv_dry "$vfresh" > "$l/upgrade-fresh.log" 2>&1 && rv_dry "$vfresh" >> "$l/upgrade-fresh.log" 2>&1
rv_snap "$vfresh" upgrade-fresh
jq -n --slurpfile a "$s/upgrade-base.json" --slurpfile b "$s/upgrade-dry-1.json" \
  --slurpfile fresh "$s/upgrade-fresh.json" -f "$RV_BIN/snap-compare.jq" > "$l/upgrade-compare.json"
rv_dry "$vdry" > "$l/upgrade-dry-2.log" 2>&1; echo "dry run 2 exit $?"
rv_snap "$vdry" upgrade-dry-2
jq -n --slurpfile a "$s/upgrade-dry-1.json" --slurpfile b "$s/upgrade-dry-2.json" \
  -f "$RV_BIN/snap-compare.jq" > "$l/upgrade-compare-again.json"
grep -E '^(INFO|WARNING|ERROR|CRITICAL) houndarr' "$l/upgrade-dry-1.log"
grep -cE 'Traceback|^(ERROR|CRITICAL)' "$l/upgrade-dry-1.log"; grep -c 'bootstrap finished' "$l/upgrade-dry-1.log"
grep -cE 'Traceback|^(ERROR|CRITICAL)' "$l/upgrade-dry-2.log"; grep -c 'bootstrap finished' "$l/upgrade-dry-2.log"
jq -c '{difference_count, seq_changed}' "$l/upgrade-compare-again.json"
rv_keys "$vdry"; echo "rv_keys exit $?"
```

Expect, judged against the code at `RV_SHA`:

- Dry run 1 exits 0 with one `bootstrap finished` and 0 `Traceback`, `ERROR` or `CRITICAL` lines. Exactly one `"Migrated database from schema version"` line when the fixture's schema is below `SCHEMA_VERSION`, none when they are equal. Every other `houndarr.database` line is one step 1 predicted, and each plant appears in its reset line with its id, name and old value. `rv_dry` also writes a master key when none exists, runs the schema DDL and the boot purge (off here); on this volume its database effects equal a boot's.
- `upgrade-compare.json`: `integrity_after` `["ok"]` and an empty `foreign_key_check_after`. Every entry under `tables`, `changed_tables`, `indexes`, `triggers`, `settings` and `seq_changed` matches a prediction. `instance_diffs` holds only planted cells moving to their defaults and new columns at their defaults: offsets, snapshot columns and timestamps stay, since a dry run runs no cycle. `search_log` and `cooldowns` keep `rows_same: true` unless the release migrates them (with the purge off, a count drop is a failure). Every difference under `vs_fresh` has an explanation (columns added by `ALTER TABLE` sit at the end, where a fresh table may order them otherwise).
- Dry run 2 exits 0 with one `bootstrap finished` and 0 `Traceback`, `ERROR` or `CRITICAL` lines, prints no migration and no reset line, and `upgrade-compare-again.json` lists no difference (`difference_count` 0).
- `rv_keys`: exit 0, every instance `ok`.

### 9. Real boot during the outage

```bash
net=$(rv_n up-net); vbase=$(rv_n up-base); vup=$(rv_n up-upgraded); new=$(rv_n up-new)
rv_vcopy "$vbase" "$vup"
rv_run "$new" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vup:/data" "$RV_IMAGE" > /dev/null
rv_wait "$new" 'Application startup complete' 120
sed -n 's/^[A-Z]* houndarr\.database: //p' "$RV_ART/logs/upgrade-dry-1.log" | while IFS= read -r m; do
  echo "x$(docker logs "$new" 2>&1 | grep -cF -- "$m") at line $(docker logs "$new" 2>&1 | grep -nF -- "$m" | head -1 | cut -d: -f1): $(printf '%s' "$m" | cut -c1-90)"
done
docker logs "$new" 2>&1 | grep -n -E 'Auth mode|Started server process|Master key loaded|retention|Database ready|started task|startup grace|snapshot refresh failed|Application startup'
```

The container log prints `LEVEL:     message` with no logger name, so the loop matches each of the dry run's database messages by its text. Expect, in this order: each of those messages once (the CLI bootstrap migrates before uvicorn starts, and the app's own pass finds nothing left to do); `"Auth mode: builtin"`; `Started server process`; `"Master key loaded from"`; `"Search log retention disabled (HOUNDARR_LOG_RETENTION_DAYS=0)"`; `"Database ready at"`; one `"Supervisor: started task for instance"` per enabled instance; `Application startup complete`. With the mock away, one `"startup grace for instance id="` line per enabled instance and one `"Supervisor: snapshot refresh failed for "` WARNING per enabled instance from the start's prime refresh. Never `Traceback`, `CRITICAL`, `Application startup failed` or `"cannot be decrypted with"`.

Then, over about 4 minutes:

```bash
new=$(rv_n up-new); b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json")
echo "could-not-reach WARNINGs: $(rv_count "$new" 'Supervisor: could not reach ')"
rv_q "$new" "SELECT instance_id, COUNT(*) AS n FROM search_log WHERE id > $b0 AND action = 'error' AND message LIKE 'Could not reach %' GROUP BY 1" | jq -c '.[]'
echo "fixture password in the release's log: $(rv_count "$new" rvfixture); masked Creds lines: $(rv_count "$new" 'rvuser:[secure]@'); masked empty-user lines: $(rv_count "$new" '//:[secure]@')"
rv_q "$new" "SELECT COUNT(*) AS n FROM search_log WHERE id > $b0 AND instr(message, 'rvfixture') > 0" | jq -c '.[0]'
rv_q "$new" "SELECT name, instr(url, 'rvfixture') > 0 AS stored FROM instances WHERE name IN ('Creds', 'Creds Empty') ORDER BY name" | jq -c '.[]'
```

Expect: the `"Supervisor: could not reach "` WARNINGs keep coming (a count above 0 that grows between two reads) while the outage-row count stays flat. The release writes a `"Could not reach "` row only for an instance whose newest row in `upgrade-base.json`'s time was not already one, since the supervisor treats any row starting with that prefix as the open outage, whichever version wrote it; at most one per instance. The fixture password counts 0 in the log and in rows since `b0`, beside the positive controls: masked lines above 0 for each credential shape the manifest lists (`"[secure]"` replaces the password and keeps the user name, empty or not; `redact_url_credentials` in `errors.py`) and the password still stored in `instances.url` for each.

### 10. Sessions across the upgrade

```bash
echo "previous tag's session on the release: $(curl -s -o /dev/null -w '%{http_code}' -b "$(rv_jar old)" "$(rv_url 7)/api/status")"
git -C "$RV_WT" diff --stat "$RV_PREV_TAG" HEAD -- src/houndarr/auth/
```

Expect 200: sessions are signed with the stored `"session_secret"` setting, which the upgrade keeps. A 302 to `/login` passes only when the auth diff explains it; record which happened either way.

### 11. Reconnect and close the outage

```bash
net=$(rv_n up-net); mock=$(rv_n up-mock); new=$(rv_n up-new); b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json")
docker network connect --alias fixture-mock "$net" "$mock" && echo "mock reconnected at $(rv_now)"
want=$(jq '[.instances[] | select(.enabled == 1)] | length' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"); i=0; n=0
while [ "$i" -lt 18 ]; do
  [ "$(docker inspect -f '{{.State.Status}}' "$new")" = running ] || { echo "stopped: $(rv_exit "$new")"; break; }
  n=$(rv_q "$new" "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $b0 AND message LIKE '%is reachable again%'" | jq -r '.[0].n')
  [ "$n" -ge "$want" ] && break
  sleep 10; i=$((i + 1))
done
rv_q "$new" "SELECT id, instance_id, action, cycle_trigger, replace(replace(message, 'rvfixture', 'FIXTUREPASSWORD'), char(10), '\n') AS message FROM search_log WHERE id > $b0 AND message LIKE '%is reachable again%' ORDER BY id" | jq -c '.[]'
```

Expect one closing row per enabled instance, landing after the recovery cycle's own rows (25 to 49 s after the reconnect in the 1.14.0 run). Each is an info row ending in `"is reachable again"`, or an error row that carries `"but its last error has not been rechecked yet"` when the row under the outage was an error and the closing cycle did not run cleanly. The rows of `Creds` and `Creds Empty` show `[secure]` when they carry the URL, and never `FIXTUREPASSWORD`.

### 12. A/B, B side

For each A/B row of step 1, make the read that names it on `new` and put A and B side by side in the evidence file. Counts that come from the snapshot refresh need a refresh after the reconnect: read them after step 14's restart, or after the 600 s cycle. Pass: B shows what the bullet and the code promise, and A differs as the bullet says. When both sides look the same the pair proves nothing: mark it INCONCLUSIVE and find a case that tells them apart (in the 1.14.0 run a WARNING separated two versions whose counts could not).

Then the release's own pages and dialog on the upgraded data:

```bash
new=$(rv_n up-new); base=$(rv_url 7); jar=$(rv_jar up); m="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
echo "login $(rv_login "$base" "$jar")"
for p in / /logs /settings; do echo "GET $p $(rv_req GET "$base" "$jar" "$p")"; done
for name in Creds 'Creds Empty'; do
  cid=$(jq -r --arg n "$name" '.instances[] | select(.name == $n) | .id' "$m")
  [ -n "$cid" ] || { echo "$name: not in this fixture"; continue; }
  echo "$name ($cid) outage rows on Logs: $(rv_req GET "$base" "$jar" "/logs?instance_id=$cid&action=error&hide_system=false") $(grep -cF 'Could not reach' "$RV_BODY") password: $(grep -cF rvfixture "$RV_BODY")"
done
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" up 7 <id> sleep_interval_mins <its current value> "$new"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" up 7 <id> <limited field> <value past the release's limit> "$new"
rv_q "$new" "SELECT id, <limited field> FROM instances WHERE id = <id>" | jq -c '.[]'
```

Then the dashboard cards, through `page-read.sh`, which logs in itself:

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/page-read.sh" updash "$(rv_bhost up 7)" / cards article > /dev/null; echo "page-read exit $?"
jq -c '{cards: (.cards | length), headings: [.cards[].heading]}' "$(ls -t "$RV_ART"/logs/page-read-updash-*.json | head -1)"
jq -c '[.instances[] | {id, name, enabled}]' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"
```

Expect each page 200; each credential instance's filter listing outage rows (a count above 0: the previous tag wrote them, since the release adds none while the newest row is already one), with the password count 0, and a stored unmasked row from an older tag that the page prints is a finding unless an open issue covers it; the unchanged save `maxless: SAVED`; for each limit the release adds, the past-limit save `maxless: REFUSED` (exit 3) with the code's message among `messages` (`"or less."`, `"must be 0 or greater."` or `"must be at least "`) and the stored value unchanged; `page-read.sh` exit 0 with one dashboard card (`article`) per manifest instance, headed by its name, and the `Disabled` card's text showing it disabled (read it in the saved JSON).

### 13. Overlap window

After at least 10 minutes of cycles on `new` since the reconnect:

```bash
mock=$(rv_n up-mock); new=$(rv_n up-new); m="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
a0=$(jq -r '.[0].a0' "$RV_ART/logs/upgrade-a0.json"); b0=$(jq -r '.[0].b0' "$RV_ART/logs/upgrade-b0.json")
echo "shared ledgers: $(jq -c '[.instances[] | select(.enabled == 1) | .type] | group_by(.) | map(select(length > 1) | .[0])' "$m")"
for a in $(jq -r '[.instances[] | select(.enabled == 1) | .type] | group_by(.) | map(select(length == 1) | .[0]) | .[]' "$m"); do
  echo "$a $(rv_overlap "$mock" "$a" "$RV_ART/snap/upgrade-cmds-$a-before.json" | jq -c .)"
done
rv_q "$new" "SELECT b.instance_id, b.search_kind, COUNT(DISTINCT b.item_id) AS overlap FROM search_log b WHERE b.action = 'searched' AND b.id > $b0 AND EXISTS (SELECT 1 FROM search_log a WHERE a.instance_id = b.instance_id AND a.item_id = b.item_id AND a.action = 'searched' AND a.id > $a0 AND a.id <= $b0) GROUP BY 1, 2" | jq -c '.[]'
rv_q "$new" "SELECT instance_id, SUM(id > $a0 AND id <= $b0) AS a_side, SUM(id > $b0) AS b_side FROM search_log WHERE action = 'searched' GROUP BY 1" | jq -c '.[]'
```

A mock ledger counts commands per app, never per instance. The Sonarr ledger serves `Sonarr` and `Creds`, and the Radarr ledger serves `Radarr` and `Creds Empty` when the fixture has it, so a shared ledger's overlap comes from the `search_log` query, per instance; `rv_overlap` runs only for apps with one enabled instance. The loop iterates over a command substitution, which zsh splits as bash does; a variable holding the same list would not split in zsh.

Expect `overlap: []` for each app with `before` and `after` both above 0, and no row from the overlap query, beside `a_side` and `b_side` above 0 for every enabled instance (what the previous tag searched is still cooling down). An `after` of 0 makes that app's check vacuous: record it INCONCLUSIVE. An overlap passes only through a documented re-search path (a hot retry window, a cooldown of 0, a pass with its own cooldown kind); take any other to the verify-algorithms skill before calling it a bug.

### 14. Exclude check with its vacuity guard, then a restart

The exclude set in step 5 meets no tagged movie yet. Tag every movie, so the excluded set is the whole candidate set, and run three spaced cycles (two Run nows in a row give one cycle). Every other enabled Radarr-type instance (`Creds Empty`) shares the Radarr ledger and has no exclude, so turn it off for the check and on again after:

```bash
mock=$(rv_n up-mock); new=$(rv_n up-new); base=$(rv_url 7); jar=$(rv_jar up); m="$RV_FIXTURES/$RV_PREV_TAG-lived.json"
id=$(jq -r '.instances[] | select(.name == "Radarr") | .id' "$m"); echo "Radarr is $id"
echo "login $(rv_login "$base" "$jar")"
: > "$RV_TMP/upgrade-paused"
for o in $(jq -r '.instances[] | select(.enabled == 1 and .type == "radarr" and .name != "Radarr") | .id' "$m"); do
  echo "turn off $o: $(rv_req POST "$base" "$jar" "/settings/instances/$o/toggle-enabled")"; echo "$o" >> "$RV_TMP/upgrade-paused"
done
rv_q "$new" "SELECT id, name, enabled FROM instances WHERE type = 'radarr' ORDER BY id" | jq -c '.[]'
rv_tag_all "$mock" radarr rv-keep > /dev/null
sleep 10
n0=$(rv_mcall "$mock" GET /__commands__/radarr | jq '.commands | length')
r0=$(rv_q "$new" "SELECT MAX(id) AS m FROM search_log" | jq -r '.[0].m')
for k in 1 2 3; do echo "run-now $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"; sleep 75; done
echo "radarr commands during the exclude: $(($(rv_mcall "$mock" GET /__commands__/radarr | jq '.commands | length') - n0))"
rv_q "$new" "SELECT search_kind, action, reason, COUNT(*) AS n FROM search_log WHERE instance_id = $id AND id > $r0 GROUP BY 1, 2, 3" | jq -c '.[]'
```

Then lift it, show commands resume, and turn the other Radarr-type instances back on:

```bash
mock=$(rv_n up-mock); new=$(rv_n up-new); base=$(rv_url 7); jar=$(rv_jar up)
id=$(jq -r '.instances[] | select(.name == "Radarr") | .id' "$RV_FIXTURES/$RV_PREV_TAG-lived.json")
rv_tag_clear "$mock" radarr rv-keep > /dev/null
n1=$(rv_mcall "$mock" GET /__commands__/radarr | jq '.commands | length')
echo "run-now $(rv_req POST "$base" "$jar" "/api/instances/$id/run-now")"; sleep 75
echo "radarr commands after the tags came off: $(($(rv_mcall "$mock" GET /__commands__/radarr | jq '.commands | length') - n1))"
for o in $(cat "$RV_TMP/upgrade-paused"); do echo "turn on $o: $(rv_req POST "$base" "$jar" "/settings/instances/$o/toggle-enabled")"; done
rv_q "$new" "SELECT id, name, enabled FROM instances WHERE type = 'radarr' ORDER BY id" | jq -c '.[]'
```

Expect each toggle 200 and the turned-off instances `enabled` 0 during the check and 1 after it, as in the manifest; 0 commands over the three cycles, with `skipped` rows whose reason is `"tag filter (excluded tag)"` on every enabled pass and no `searched` row; then more than 0 commands from the next Run now. The skip throttle lives in memory, so count rows by reason, never raw totals. The same guard holds for any other exclude-style check this scenario runs: make the excluded set the whole candidate set, or show the excluded items reach the pass, and show the searches return once the exclusion is lifted.

Restart once, for the counts that need a prime refresh (step 12) and for idempotency:

```bash
new=$(rv_n up-new)
echo "migration lines before the restart: $(rv_count "$new" 'Migrated database from schema version')"
docker stop -t 30 "$new" > /dev/null; rv_start "$new"
rv_wait "$new" 'Application startup complete' 120 "$(rv_since "$new")"
sed -n 's/^[A-Z]* houndarr\.database: //p' "$RV_ART/logs/upgrade-dry-1.log" | while IFS= read -r m; do
  docker logs --since "$(rv_since "$new")" "$new" 2>&1 | grep -cF -- "$m"
done | sort | uniq -c
docker logs --since "$(rv_since "$new")" "$new" 2>&1 | grep -cF 'Migrated database from schema version'
docker logs --since "$(rv_since "$new")" "$new" 2>&1 | grep -cF 'Database ready at'
```

Expect 1 migration line before the restart when the schema changed (0 when it did not); after it, 0 migration lines and 0 for every database message of the first boot except any the second dry run also printed, beside `"Database ready at"` once (the positive control).

### 15. Stop and hand over

```bash
new=$(rv_n up-new); vup=$(rv_n up-upgraded)
docker stop -t 30 "$new" > /dev/null; rv_exit "$new"; rv_logs "$new" upgrade-new
rv_count "$new" 'Houndarr shutting down'
rv_snap "$vup" upgrade-final
jq -c '{integrity, foreign_key_check, orphans, counts: (.tables | map_values(.count))}' "$RV_ART/snap/upgrade-final.json"
```

Expect exit 0; `"Houndarr shutting down"` once per boot (2); integrity `["ok"]`, an empty foreign key check and no orphans. `$(rv_n up-upgraded)` is the rollback scenario's input: leave it stopped and unchanged. Helper scripts close the sessions they open; still close every session this scenario used by name, from `$RV_PW`, and record what each close prints:

```bash
for s in old up updash; do (cd "$RV_PW" && playwright-cli -s="$RV_SESSION-$s" close); done
```

### 16. Older stable tag (only when `RV_OLDER_TAG` is set)

After step 15, with `new` stopped, so offset 7 is free. The tag is `RV_OLDER_TAG` and its image `RV_OLDER_IMAGE`, both from `run.env`. Predict as in step 1 from `git -C "$RV_WT" diff "$RV_OLDER_TAG" HEAD -- src/houndarr/database.py`, then:

```bash
vo=$(rv_n up-older); vod=$(rv_n up-older-dry); s="$RV_ART/snap"; l="$RV_ART/logs"
bash "$RV_BIN/fixture-restore.sh" "$vo" "$RV_OLDER_TAG"
rv_snap "$vo" upgrade-older-base
rv_vcopy "$vo" "$vod"
rv_dry "$vod" > "$l/upgrade-older-dry-1.log" 2>&1; echo "dry run 1 exit $?"
rv_snap "$vod" upgrade-older-dry-1
jq -n --slurpfile a "$s/upgrade-older-base.json" --slurpfile b "$s/upgrade-older-dry-1.json" \
  --slurpfile fresh "$s/upgrade-fresh.json" -f "$RV_BIN/snap-compare.jq" > "$l/upgrade-older-compare.json"
rv_dry "$vod" > "$l/upgrade-older-dry-2.log" 2>&1; grep -cF 'Migrated database from schema version' "$l/upgrade-older-dry-2.log"
rv_keys "$vod"
```

Then a real boot on a fresh copy, with the mock connected:

```bash
net=$(rv_n up-net); vo=$(rv_n up-older); vou=$(rv_n up-older-up); c=$(rv_n up-older-new)
rv_vcopy "$vo" "$vou"
rv_run "$c" --network "$net" -p "$(rv_port 7):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$vou:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
rv_q "$c" "SELECT key, value FROM settings WHERE key IN ('schema_version', 'changelog_last_seen_version')" | jq -c '.[]'
cat "$RV_WT/VERSION"
```

Expect step 8's rules for both dry runs and the compare, and step 9's boot lines (with the mock up: no outage lines, and `searched` rows within a few minutes of a Run now). The What's-new modal opens on the release only when the stored `"changelog_last_seen_version"` is below the running `VERSION`: an older tag's database opens it, the previous tag's does not. Read it through an unchanged save, whose JSON line carries `dismissed_whats_new: true` when the modal was open (the save dismisses it):

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" olderup 7 <id> sleep_interval_mins <its current value> "$(rv_n up-older-new)"
```

Then stop it, save its log after the stop, and close the session by name:

```bash
c=$(rv_n up-older-new)
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" upgrade-older-new
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION-olderup" close)
```

## Evidence to save

- `$RV_ART/evidence/upgrade.md`: the predictions, the plant table, the A/B table (A, B, read, verdict) and every check row.
- Logs: `upgrade-old.log` and `upgrade-new.log` (both saved after their stop), `upgrade-dry-*.log`, `upgrade-fresh.log`, the step 16 logs, `upgrade-a-status.json`, the `a0`, `b0` and `c0` files.
- Snapshots: `upgrade-base`, `upgrade-dry-1`, `upgrade-dry-2`, `upgrade-fresh`, `upgrade-final` and the older tag's; compares: `upgrade-compare.json`, `upgrade-compare-again.json`, `upgrade-older-compare.json`.
- The ledgers `upgrade-cmds-<app>-before.json`, the overlap and exclude outputs, every `maxless.sh` JSON line, and screenshots under `$RV_ART/shots/`.
- `### Debrief notes`: commands that needed changes and their working form, traps hit, timings per step.

## Known limits

- The mock never completes a search and ignores `monitored`, so the overlap and the A/B see only what Houndarr sent, never the *arr's result.
- One *arr version per app in the mock; the fixture's credential URLs are a Sonarr's (`Creds`) and a Radarr's (`Creds Empty`) only, so masking on Lidarr, Readarr and Whisparr URLs stays untested here.
- Clock-driven behaviour in a running server (cooldown expiry, hourly windows, retention purges) is not exercised: the purge is off on every fixture boot, and the overlap covers only cooldowns set minutes earlier.
- The fixture holds the previous tag's own short history (setup, about three cycles, one outage); databases with years of edits are the long-jump scenario's ground.
- `VERSION` is not bumped at the release commit, so the new release's What's-new modal and update card never show on the upgraded database.
- One Linux VM: amd64 images and NAS, Unraid or Synology file ownership across an upgrade stay with CI and real hardware.
