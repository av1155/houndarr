# Long jump from the oldest kept tag

| Field | Value |
|---|---|
| Id | `long-jump` |
| Runs | steps 1 to 3 (the fixture and the direct dry run) every full run; steps 4 to 9 when the `full:long-jump` trigger fires (`select.sh "$RV_RANGE"` prints `long-jump` on its `FULL:` line: `database.py` or `bootstrap.py` changed since the previous tag) or the `[Unreleased]` block names a migration, rebuild or repair |
| Inputs from other scenarios | none. Needs `$RV_FIXTURES/$RV_LONG_TAG-lived.json` and the previous tag's image |
| Port offsets (with browser host labels) | 8, one container at a time: `longold` (the previous tag on the hop copy, step 4, and on the delete copy, step 5), then `longup` (the release on the jumped copy, step 7). A missing fixture builds on offset 3, in setup |
| Network and mocks | network `$(rv_n lj-net)`; mock `$(rv_n lj-mock)` under the alias `fixture-mock` with `--items 200 --seed 42`, for steps 4, 5 and 7 only (dry runs need no network) |
| Volumes and fixtures | the long tag's fixture, restored into `$(rv_n lj-direct)`, `$(rv_n lj-hop)` and `$(rv_n lj-orphan)`; copies `$(rv_n lj-direct-dry)`, `$(rv_n lj-hop-dry)`, `$(rv_n lj-orphan-dry)`, `$(rv_n lj-up)`, optional `$(rv_n lj-uidel)`; `$(rv_n lj-fresh)` for the fresh comparison |
| Locks | `fixture-<long tag>` only while building the fixture (fixture-build.sh takes it); `chrome` only around a Claude in Chrome walk |
| Time | steps 1 to 3 about 5 minutes on a built fixture (about 10 more to build it once); steps 4 to 9 about 25. 1.14.0 run, with no fixture: 33 minutes, 17 of them waiting (10 creating the database on the long tag, 7 running the previous tag) |
| Stop conditions | a dry run or boot exits non-zero, logs `Traceback` or `CRITICAL`, or never starts; rows lost or values changed beyond the predicted resets and repairs; `integrity_check` not `ok` or a non-empty `foreign_key_check` after any dry run or boot; orphans left after a repair the code promises; an instance key that no longer decrypts; the `instances` sequence going down, so a new instance could reuse a deleted id |
| Bullet rows | migrations and table rebuilds; orphan repair; back-fills and other one-time passes; branches only old databases reach; foreign-key enforcement after a rebuild |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh long-jump || exit 1;`, which every Bash call needs. Each block sets the names it uses. Save decisive reads with `rv_rec <label> <command>`. Before writing a query against a volume still at the long tag's schema, check its columns in a snapshot (`jq '.tables.cooldowns.columns | map(.[1])' <snapshot>`): old schemas lack later columns, as the 1.14.0 run's long tag lacked `cooldowns.search_kind`.

## Steps

### 1. Fixture

```bash
jq -c '{tag, schema, built_at, image_id: .image_id[7:19], instances, counts, integrity}' "$RV_FIXTURES/$RV_LONG_TAG-lived.json"
```

If it is missing, build it once ([setup.md](../setup.md), Fixtures), one call per phase, with the long tag and image on every phase:

```bash
bash "$RV_BIN/fixture-build.sh" start "$RV_LONG_TAG" "$RV_LONG_IMAGE"
```

and then `age`, `outage` and `export` with the same two arguments. Setup builds it before any scenario holds offset 3 (`fixture-build.sh` reads `RV_FIXTURE_OFFSET`, default 3); if it is still missing once the lanes run, return NEEDS_USER rather than build it beside proxy-helm. It needs `RV_LONG_IMAGE` local; pulling it needs the user's yes (return NEEDS_USER). If `outage` exits 1 because the long tag writes no `Could not reach` row, record that and run `export`: the fixture stays valid without an outage row.

Expect: the manifest's `schema` is below the code's `SCHEMA_VERSION`, its `counts` show rows in `instances`, `search_log` and `cooldowns` (the positive control for every "rows unchanged" claim), and its `integrity` is `["ok"]`.

### 2. Predict

```bash
awk -F' = ' '/^SCHEMA_VERSION = / {print $2}' "$RV_WT/src/houndarr/database.py"
grep -n -A3 -E '^async def _migrate_to_v[0-9]+|logger\.(info|warning)\(|RuntimeError' "$RV_WT/src/houndarr/database.py"
grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u
```

Write into `$RV_ART/evidence/long-jump.md`, from database.py at `RV_SHA`, what the release prints and changes on this fixture:

- One `"Migrated database from schema version"` line naming the fixture's schema and `SCHEMA_VERSION`: `_run_migrations` runs every step above the fixture's schema, then the self-heal pass reruns every idempotent migration.
- Each rebuild, reset, back-fill and repair line, with its counts: the one-time migration and repair lines, read from `database.py` at `RV_SHA` (the `logger.info` and `logger.warning` calls and the `RuntimeError` messages the grep above lists, with the text each passes; a message built from a module-level format string is read there), and for each the condition that makes it run on this fixture (a self-heal rebuild that looks for CHECK text, a repair that runs inside a rebuild, a one-time pass gated by its marker from the grep above).
- The instances after: new columns at their defaults, predicted resets, and, for every column a migration renames or copies, an instance whose fixture value differs from the column's default, so that "kept" can be told from "reset". The fixture's instances were added with values away from several defaults (`rv_add` sets the batch sizes, the sleep and the hourly caps).
- The differences from a fresh database at `SCHEMA_VERSION` (`vs_fresh`): a rebuilt table follows the code's column list and matches a fresh one; columns added by `ALTER TABLE` on other tables can sit in another order.

### 3. Direct dry run, straight to the release

```bash
vd=$(rv_n lj-direct); vdd=$(rv_n lj-direct-dry); vf=$(rv_n lj-fresh); s="$RV_ART/snap"; l="$RV_ART/logs"
bash "$RV_BIN/fixture-restore.sh" "$vd" "$RV_LONG_TAG"
rv_snap "$vd" lj-direct-base
rv_vcopy "$vd" "$vdd"
rv_dry "$vdd" > "$l/lj-direct-dry-1.log" 2>&1; echo "dry run 1 exit $?"
rv_snap "$vdd" lj-direct-dry-1
rv_vol "$vf" && rv_dry "$vf" > "$l/lj-fresh.log" 2>&1 && rv_dry "$vf" >> "$l/lj-fresh.log" 2>&1
rv_snap "$vf" lj-fresh
jq -n --slurpfile a "$s/lj-direct-base.json" --slurpfile b "$s/lj-direct-dry-1.json" \
  --slurpfile fresh "$s/lj-fresh.json" -f "$RV_BIN/snap-compare.jq" > "$l/lj-direct-compare.json"
rv_dry "$vdd" > "$l/lj-direct-dry-2.log" 2>&1; echo "dry run 2 exit $?"
rv_snap "$vdd" lj-direct-dry-2
jq -n --slurpfile a "$s/lj-direct-dry-1.json" --slurpfile b "$s/lj-direct-dry-2.json" \
  -f "$RV_BIN/snap-compare.jq" > "$l/lj-direct-compare-again.json"
grep -E '^(INFO|WARNING|ERROR|CRITICAL) houndarr' "$l/lj-direct-dry-1.log"
grep -cE 'Traceback|^(ERROR|CRITICAL)' "$l/lj-direct-dry-1.log"; grep -c 'bootstrap finished' "$l/lj-direct-dry-1.log"
grep -cE 'Traceback|^(ERROR|CRITICAL)' "$l/lj-direct-dry-2.log"; grep -c 'bootstrap finished' "$l/lj-direct-dry-2.log"
jq -c '{difference_count, seq_changed}' "$l/lj-direct-compare-again.json"
jq -c '{integrity_after, foreign_key_check_after, orphans, seq_changed, tables, settings}' "$l/lj-direct-compare.json"
rv_keys "$vdd"; echo "rv_keys exit $?"
```

Expect, judged against the code at `RV_SHA`:

- Dry run 1 exits 0 with one `bootstrap finished`, 0 `Traceback`, `ERROR` or `CRITICAL` lines, exactly one `"Migrated database from schema version"` line naming the fixture's schema and `SCHEMA_VERSION`, and every other `houndarr.database` line one that step 2 predicted.
- `lj-direct-compare.json`: `integrity_after` `["ok"]`, an empty `foreign_key_check_after`, every `orphans.after` count 0. `seq_changed` never lowers `instances` (the AUTOINCREMENT high-water mark survives a rebuild). `search_log` and `cooldowns` keep their counts (an unplanted fixture has no orphans to repair). `instance_diffs` holds only new columns at their defaults and predicted resets, and every renamed or copied value step 2 picked is kept. Every `tables`, `changed_tables`, `indexes`, `triggers` and `settings` entry, and every `vs_fresh` difference, has an explanation.
- Dry run 2 exits 0 with one `bootstrap finished` and 0 `Traceback`, `ERROR` or `CRITICAL` lines, prints no migration, rebuild, reset or repair line, and `lj-direct-compare-again.json` lists no difference (`difference_count` 0).
- `rv_keys`: exit 0, every instance `ok`.

Steps 4 to 9 run only when this scenario's trigger fires (see Runs).

### 4. Through the previous tag, the route most installs take

```bash
net=$(rv_n lj-net); mock=$(rv_n lj-mock); vh=$(rv_n lj-hop); old=$(rv_n lj-old)
rv_net "$net" && rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null
bash "$RV_BIN/fixture-restore.sh" "$vh" "$RV_LONG_TAG"
rv_run "$old" --network "$net" -p "$(rv_port 8):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vh:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$old" 'Application startup complete' 120
docker logs "$old" 2>&1 | grep -n -E 'Migrated database|Traceback|CRITICAL'
echo "login $(rv_login "$(rv_url 8)" "$(rv_jar longold)")"
```

Expect the previous tag's own migration line (the fixture's schema to the previous tag's) and no `Traceback` or `CRITICAL`; no `WARNING` from the restore that `RV_PASS` is not the fixture's, and login 303. That warning or any other code means the fixture was set up under another run's `RV_PASS`: return NEEDS_USER with the recommendation to keep `RV_PASS` the same across runs ([setup.md](../setup.md), Fixtures). Run every enabled instance once and wait until each has `searched` rows (cap 6 minutes), as the upgrade scenario's step 4 does. When the release adds or tightens a limit, plant through the previous tag's dialog, one call per value, plants last:

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/maxless.sh" longold 8 <id> <field> <value> "$(rv_n lj-old)"
```

Then stop, snapshot and dry run a copy:

```bash
old=$(rv_n lj-old); vh=$(rv_n lj-hop); vhd=$(rv_n lj-hop-dry); s="$RV_ART/snap"; l="$RV_ART/logs"
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"; rv_logs "$old" lj-old
rv_snap "$vh" lj-hop-base
rv_vcopy "$vh" "$vhd"
rv_dry "$vhd" > "$l/lj-hop-dry-1.log" 2>&1; echo "dry run 1 exit $?"
rv_snap "$vhd" lj-hop-dry-1
jq -n --slurpfile a "$s/lj-hop-base.json" --slurpfile b "$s/lj-hop-dry-1.json" \
  --slurpfile fresh "$s/lj-fresh.json" -f "$RV_BIN/snap-compare.jq" > "$l/lj-hop-compare.json"
rv_dry "$vhd" > "$l/lj-hop-dry-2.log" 2>&1; grep -cF 'Migrated database from schema version' "$l/lj-hop-dry-2.log"
grep -E '^(INFO|WARNING|ERROR|CRITICAL) houndarr' "$l/lj-hop-dry-1.log"
rv_keys "$vhd"; echo "rv_keys exit $?"
```

Expect step 3's rules, with the schema step from the previous tag's schema to `SCHEMA_VERSION` (no migration line when they are equal). A rebuild or one-time pass the previous tag already ran does not print again; each plant appears in its reset line. The second dry run prints no migration line.

### 5. The previous tag's own delete (optional: when the release changes foreign keys, deletes or the orphan repair)

On a separate copy, so the plants of step 6 never meet a delete that cascades:

```bash
net=$(rv_n lj-net); vh=$(rv_n lj-hop); vu=$(rv_n lj-uidel); c=$(rv_n lj-uidel-old); base=$(rv_url 8); jar=$(rv_jar longold)
rv_vcopy "$vh" "$vu"
rv_run "$c" --network "$net" -p "$(rv_port 8):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vu:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
echo "login $(rv_login "$base" "$jar") delete $(rv_req DELETE "$base" "$jar" /settings/instances/<id with rows>)"
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"
rv_snap "$vu" lj-uidel
jq -c '{orphans, foreign_key_check: (.foreign_key_check | length)}' "$RV_ART/snap/lj-uidel.json"
```

Record whether the previous tag's delete leaves orphans: it is the A side of the repair. In the 1.14.0 run the then-previous tag's own delete left orphans, and the release's rebuild repaired them on the next boot. When orphans appear, dry run a copy with the release and expect step 6's repair rules.

### 6. Orphan plants on a separate copy

Read in `database.py` at `RV_SHA` where the orphan repair runs (step 2). When it runs inside a table rebuild, as it did at 4f2098c, plant on a copy the release will rebuild: a fresh restore of the long tag's fixture. A copy the previous tag already rebuilt would go through another path; read the code before planting there.

```bash
vo=$(rv_n lj-orphan)
bash "$RV_BIN/fixture-restore.sh" "$vo" "$RV_LONG_TAG"
rv_vq "$vo" "SELECT instance_id, COUNT(*) AS n FROM cooldowns GROUP BY 1" | jq -c '.[]'
rv_vq "$vo" "SELECT instance_id, COUNT(*) AS n FROM search_log GROUP BY 1" | jq -c '.[]'
rv_vq "$vo" "SELECT MAX(id) AS max_id FROM instances" | jq -c '.[0]'
```

Pick one instance with both cooldowns and log rows, and the highest instance id (so the sequence check means something). The helper's connection leaves foreign keys off, so the delete leaves their rows behind:

```bash
vo=$(rv_n lj-orphan)
rv_vx "$vo" "DELETE FROM instances WHERE id IN (<id with rows>, <highest id>);"
rv_snap "$vo" lj-orphan-base
jq -c '{orphans, foreign_key_check: (.foreign_key_check | length), seq: .seq.instances, counts: (.tables | map_values(.count))}' "$RV_ART/snap/lj-orphan-base.json"
```

Expect `total_changes 2`, and `orphans.cooldowns` and `orphans.search_log` both above 0: a plant that leaves no orphan proves nothing about the repair. Then the dry run:

```bash
vo=$(rv_n lj-orphan); vod=$(rv_n lj-orphan-dry); s="$RV_ART/snap"; l="$RV_ART/logs"
rv_vcopy "$vo" "$vod"
rv_dry "$vod" > "$l/lj-orphan-dry.log" 2>&1; echo "dry run exit $?"
rv_snap "$vod" lj-orphan-dry
jq -n --slurpfile a "$s/lj-orphan-base.json" --slurpfile b "$s/lj-orphan-dry.json" \
  --slurpfile fresh "$s/lj-fresh.json" -f "$RV_BIN/snap-compare.jq" > "$l/lj-orphan-compare.json"
grep -E '^(INFO|WARNING|ERROR|CRITICAL) houndarr' "$l/lj-orphan-dry.log"
jq -c '{integrity_after, foreign_key_check_after, orphans, seq_changed, counts: [.changed_tables[] | {table, count}]}' "$l/lj-orphan-compare.json"
```

Expect, at `RV_SHA`, the repair lines step 2 read from `database.py`: the rebuild line; one line naming exactly the planted `orphans.cooldowns` count and one naming exactly the planted `orphans.search_log` count; never the line the repair raises when a foreign key check still fails after it. After: every orphan count 0, an empty foreign key check, integrity `["ok"]`; `cooldowns` down by exactly the planted count and `search_log` unchanged in count (its rows stay, with `instance_id` NULL); the `instances` sequence unchanged, so the deleted highest id is never reused.

### 7. Real boot on the jumped copy, and foreign keys on the app's connections

```bash
net=$(rv_n lj-net); vo=$(rv_n lj-orphan); vu=$(rv_n lj-up); c=$(rv_n lj-new); base=$(rv_url 8); jar=$(rv_jar longup)
rv_vcopy "$vo" "$vu"
rv_run "$c" --network "$net" -p "$(rv_port 8):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vu:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
sed -n 's/^[A-Z]* houndarr\.database: //p' "$RV_ART/logs/lj-orphan-dry.log" | while IFS= read -r m; do
  echo "x$(docker logs "$c" 2>&1 | grep -cF -- "$m"): $(printf '%s' "$m" | cut -c1-90)"
done
docker logs "$c" 2>&1 | grep -n -E 'Traceback|CRITICAL|Database ready|started task'
echo "login $(rv_login "$base" "$jar")"
```

The container log has no logger names, so the loop matches the dry run's database messages by text. Expect each once, `"Database ready at"`, one `"Supervisor: started task for instance"` per enabled instance left, and no `Traceback` or `CRITICAL`. Run each enabled instance once and expect `searched` rows and new commands in the mock within a few minutes.

Then show the app's connections enforce foreign keys after a rebuild boot:

```bash
c=$(rv_n lj-new); base=$(rv_url 8); jar=$(rv_jar longup); id=<an enabled instance with cooldowns and rows>
echo "add $(rv_add "$base" "$jar" 'Added after the jump' radarr http://fixture-mock:9100/radarr random)"
rv_q "$c" "SELECT MAX(id) AS max_id FROM instances" | jq -c '.[0]'
jq -c '.seq.instances' "$RV_ART/snap/lj-orphan-dry.json"
q="SELECT (SELECT COUNT(*) FROM cooldowns WHERE instance_id = $id) AS cooldowns, (SELECT COUNT(*) FROM search_log WHERE instance_id = $id) AS log_rows, (SELECT COUNT(*) FROM search_log) AS all_rows"
rv_q "$c" "$q" | jq -c '.[0]'
echo "delete $(rv_req DELETE "$base" "$jar" "/settings/instances/$id")"
rv_q "$c" "$q" | jq -c '.[0]'
```

Expect: the new instance's id is the sequence value plus 1, above every deleted id. Before the delete, `cooldowns` and `log_rows` above 0 (else pick another instance: the check would be vacuous); after it, both 0 while `all_rows` does not drop (the rows stay with `instance_id` NULL, and cycles add more meanwhile). This proves the pool's connections enforce foreign keys after the rebuild; the migration path's own reset of the setting is covered only by a test (at 4f2098c, `tests/test_database.py::test_pool_enforces_foreign_keys_after_rebuild_migrations`; take the id from the matrix's Coverage column, which W0 collected), which must read passed in g0's ledger (`$RV_ART/logs/g0-ledger-outcomes.txt`) or this run's pytest JUnit report (a skip counts as not run).

Stop and check the result:

```bash
c=$(rv_n lj-new); vu=$(rv_n lj-up)
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" lj-new
rv_count "$c" 'Houndarr shutting down'
rv_snap "$vu" lj-final
jq -c '{integrity, foreign_key_check, orphans}' "$RV_ART/snap/lj-final.json"
```

Expect exit 0, `"Houndarr shutting down"` once, integrity `["ok"]`, an empty foreign key check and no orphans.

### 8. Branches no real history reaches (optional)

When the release adds a reset or repair for a value an old CHECK already refuses, plant it on a separate copy with the CHECKs suspended, dry run it and expect the code's line:

```bash
rv_vx <copy> "PRAGMA ignore_check_constraints = ON; UPDATE instances SET <column> = <value> WHERE id = <id>;"
```

Record that the state came from a write no release could make: it shows only that the code path runs, and whether real databases reach it stays open. A tag older than `RV_LONG_TAG` that could reach it for real is a pull, and needs the user's yes.

### 9. Close

`maxless.sh` closes the sessions it opens; still close every session this scenario used by name, from `$RV_PW`, and record what each close prints:

```bash
for s in longold longup; do (cd "$RV_PW" && playwright-cli -s="$RV_SESSION-$s" close); done
```

Leave containers, volumes, the network and the mock for `rv_cleanup` at the end of the run, so the audit can read them.

## Evidence to save

- `$RV_ART/evidence/long-jump.md`: the predictions, the picked "kept or reset" values, every check row.
- Logs: `lj-direct-dry-*.log`, `lj-fresh.log`, `lj-hop-dry-*.log`, `lj-orphan-dry.log`, and `lj-old.log` and `lj-new.log` saved after their stop.
- Snapshots `lj-direct-base`, `lj-direct-dry-1`, `lj-direct-dry-2`, `lj-fresh`, `lj-hop-base`, `lj-hop-dry-1`, `lj-orphan-base`, `lj-orphan-dry`, `lj-uidel` when run, `lj-final`; compares `lj-direct-compare.json`, `lj-direct-compare-again.json`, `lj-hop-compare.json`, `lj-orphan-compare.json`.
- The `rv_keys` outputs, the delete reads of step 7, and every `maxless.sh` JSON line.
- `### Debrief notes`: commands that needed changes and their working form, traps hit, timings per step.

## Known limits

- One long-jump tag: the migration branches of the tags between it and the previous tag are crossed in one jump, never started from.
- The orphan plant is a direct SQL delete with foreign keys off; it stands in for whatever left orphans in real databases.
- A value an old CHECK refused reaches its reset branch only through suspended CHECKs (step 8).
- The fixture holds a few cycles of the long tag's life; years of edits, deletes and restores are not modelled.
- Clock-driven behaviour (cooldown expiry, retention purges on old rows) is not exercised: every fixture boot runs with the purge off.
