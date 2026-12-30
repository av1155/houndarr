# Long jump from the oldest kept tag

| Field | Value |
|---|---|
| Id | `long-jump` |
| Runs | steps 1 to 3 (the fixture and the jump straight to the release) every full run; steps 4 to 8 when the `full:long-jump` trigger fires (`select.sh "$RV_RANGE"` prints `long-jump` on its `FULL:` line: `database.py` or `bootstrap.py` changed since the previous tag) or a matrix row covers a migration, rebuild or repair |
| Inputs from other scenarios | none. Needs `$RV_FIXTURES/$RV_LONG_TAG-lived.json` and the previous tag's image |
| Port offsets (with browser host labels) | 8, one container at a time: the release (steps 3, 4, 7 and 8) and the previous tag (steps 4 and 5). A missing fixture builds on offset 3, in setup |
| Network and mocks | network `$(rv_n lj-net)`; mock `$(rv_n lj-mock)` under the alias `fixture-mock` with `--items 200 --seed 42` |
| Volumes and fixtures | the long tag's fixture, restored into `$(rv_n lj-ctl)`, `$(rv_n lj-direct)`, `$(rv_n lj-hop)` and `$(rv_n lj-orphan)`; the v1.11.0 fixture in `$(rv_n lj-mid)` (step 8); the `-dry` copy `dry-pair.sh` makes of each; `$(rv_n lj-direct-up)`, `$(rv_n lj-hop-prev)`, `$(rv_n lj-hop-up)`, `$(rv_n lj-up)`, `$(rv_n lj-mid-up)`, optional `$(rv_n lj-uidel)`, for the servers; `$(rv_n long-jump-fresh)` |
| Locks | `fixture-<long tag>` only while building the fixture (fixture-build.sh takes it); `chrome` only around a Claude in Chrome walk |
| Time | on built fixtures about 3 minutes for steps 1 to 3 and 9 for the rest |
| Stop conditions | a dry run or boot exits non-zero, logs `Traceback` or `CRITICAL`, or never starts; rows lost or values changed beyond the predicted resets and repairs; `integrity_check` not `ok` or a non-empty `foreign_key_check` after any dry run or boot; orphans left after a repair the code promises; an instance key that no longer decrypts; the `instances` sequence going down, so a new instance could reuse a deleted id |
| Bullet rows | migrations and table rebuilds; orphan repair; back-fills and other one-time passes; branches only old databases reach; foreign-key enforcement after a rebuild |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh long-jump || exit 1; export RV_AGENT_ID="$RV_AGENT";`, which every Bash call needs. Each block sets the names it uses. Save decisive reads with `rv_rec <label> <command>`. A volume at the long tag's schema lacks later columns (v1.9.0 has no `cooldowns.search_kind`), so check a table's columns before querying it (`rv_vq <volume> "SELECT name FROM pragma_table_info('cooldowns')"`).

## Steps

### 1. Fixture

```bash
jq -c '{tag, schema, built_at, image_id: .image_id[7:19], instances, counts, integrity}' "$RV_FIXTURES/$RV_LONG_TAG-lived.json"
```

If it is missing, build it once ([setup.md](../setup.md), Fixtures), one call per phase (`start`, `age`, `outage`, `export`), with the long tag and image on every phase:

```bash
bash "$RV_BIN/fixture-build.sh" start "$RV_LONG_TAG" "$RV_LONG_IMAGE"
```

Setup builds it before any scenario holds offset 3 (`fixture-build.sh` reads `RV_FIXTURE_OFFSET`, default 3); if it is still missing once the lanes run, return NEEDS_USER rather than build it beside proxy-helm. It needs `RV_LONG_IMAGE` local; pulling it needs the user's yes (return NEEDS_USER). If `outage` exits 1 because the long tag writes no `Could not reach` row, record that and run `export`: the fixture stays valid without an outage row.

Expect: the manifest's `schema` is below the code's `SCHEMA_VERSION`, its `counts` show rows in `instances`, `search_log` and `cooldowns`, and its `integrity` is `["ok"]`.

### 2. Predict

```bash
awk -F' = ' '/^SCHEMA_VERSION = / {print $2}' "$RV_WT/src/houndarr/database.py"
grep -n -B1 -A3 -E '^async def _migrate_to_v[0-9]+|logger\.(info|warning)\(|RuntimeError' "$RV_WT/src/houndarr/database.py"
grep -o -E "'v[0-9]+_[a-z0-9_]+_complete'" "$RV_WT/src/houndarr/database.py" | sort -u
```

Write into `$RV_ART/logs/long-jump-predict.md`, from database.py at `RV_SHA`, what the release prints and changes on this fixture:

- One `"Migrated database from schema version"` line naming the fixture's schema and `SCHEMA_VERSION`. `_run_migrations` runs the steps above the fixture's schema and prints it; the self-heal pass after it reruns the idempotent steps and is the only place v23 (the rebuild with its orphan repair, then the one-time range reset) and v24 run. So every `Schema v23:` line comes after the Migrated line, and v24 prints nothing.
- Each rebuild, reset, back-fill and repair line, with its counts, and for each the condition that makes it run on this fixture (a self-heal rebuild that looks for CHECK text, a repair that runs inside a rebuild, a one-time pass gated by its marker from the grep above).
- The instances after: new columns at their defaults, predicted resets, and the columns a migration renames or copies.
- The differences from a new database: none in columns or definitions, since the rebuilt table follows the code's own column list.

### 3. Straight to the release

First the network, and the control that `dry-pair.sh` can fail, on a copy with a schema version no code can read and one broken key:

```bash
net=$(rv_n lj-net); mock=$(rv_n lj-mock); vc=$(rv_n lj-ctl)
rv_net "$net" && rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null
bash "$RV_BIN/fixture-restore.sh" "$vc" "$RV_LONG_TAG"
rv_vx "$vc" "UPDATE settings SET value = 'x' WHERE key = 'schema_version'; UPDATE instances SET encrypted_api_key = 'x' WHERE name = 'Sonarr';"
bash "$RV_BIN/dry-pair.sh" "$vc" lj-ctl | grep -E '^FAIL|: FAIL'
```

Expect FAIL lines for both runs, the migration and the keys. Then the real copy. Plant what the fixture has no case for: every setting of `Disabled` away from its default, so that kept can be told from reset in each column the rebuild copies or renames; a cooldown length past the limit v23 brought; and a Whisparr v2 cooldown with its search under the item type schema 16 renames:

```bash
vd=$(rv_n lj-direct)
bash "$RV_BIN/fixture-restore.sh" "$vd" "$RV_LONG_TAG"
docker run --rm -i -v "$vd:/data" --entrypoint python "$RV_IMAGE" - Disabled < "$RV_BIN/plant-settings.py" | tee "$RV_ART/logs/lj-planted.txt"
rv_vx "$vd" "UPDATE instances SET cooldown_days = 5000 WHERE name = 'Whisparr-v3'; INSERT INTO cooldowns (instance_id, item_id, item_type, searched_at) SELECT id, 77, 'whisparr_episode', '2026-01-02T00:00:00.000000Z' FROM instances WHERE name = 'Whisparr-v2'; INSERT INTO search_log (instance_id, item_id, item_type, search_kind, cycle_trigger, action) SELECT id, 77, 'whisparr_episode', 'cutoff', 'scheduled', 'searched' FROM instances WHERE name = 'Whisparr-v2';"
bash "$RV_BIN/dry-pair.sh" "$vd" lj-direct
```

Expect every setting `planted`, `total_changes 3` and `dry-pair lj-direct: PASS`. The REVIEW lines, judged against the code at `RV_SHA`:

- the database lines step 2 predicted, in its order, with a `"Schema v23: reset "` line for `cooldown_days` that names `Whisparr-v3` and 5000;
- `changed` holds that one cell; `gone` and `new` show each renamed column with the same value on the same ids, the planted `season_context` of `Disabled` too; every other `new` column has its default on all nine, so no planted mode leaked into it;
- `search_log`: `changed` 1, in `item_type`, on `Whisparr-v2`; `cooldowns`: that one item `gone` under its old type while `cooldown_kinds` counts one more than the fixture has, all of them `same`: the back-fill gave each old cooldown the kind of its item's newest search, and the planted one reads `cutoff`, where a missed back-fill would leave the default `missing`;
- against a new database: `column_lists_differ` and `definitions_differ` empty, `only_this` the settings an install in use has.

A value an old CHECK already refuses can't be planted this way. When the release adds a reset for one, plant it on another copy with `PRAGMA ignore_check_constraints = ON;` in front of the UPDATE, and record that no release could have written it.

Now a server on it, which finds this fixture's stored rows with the URL password in clear:

```bash
vu=$(rv_n lj-direct-up)
rv_vcopy "$(rv_n lj-direct)" "$vu"
bash "$RV_BIN/start-check.sh" lj-direct-new 8 "$vu" "$(rv_n lj-net)"
bash "$RV_BIN/db-same.sh" "$(rv_n lj-direct)" "$vu" lj-direct-same-up
```

Expect `start-check lj-direct-new: PASS`: its first start prints the dry run's database lines, the login takes the password hash the long tag stored, and the password is shown 0 times though `stored in clear in` counts above 0; from `db-same` the same differences as in the dry run and no other.

Steps 4 to 8 run only when this scenario's trigger fires (see Runs).

### 4. Through the previous tag, the route most installs take

```bash
net=$(rv_n lj-net); vh=$(rv_n lj-hop); vp=$(rv_n lj-hop-prev); old=$(rv_n lj-old); base=$(rv_url 8); jar=$(rv_jar longold)
bash "$RV_BIN/fixture-restore.sh" "$vh" "$RV_LONG_TAG" && rv_vcopy "$vh" "$vp"
rv_run "$old" --network "$net" -p "$(rv_port 8):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vp:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$old" 'Application startup complete' 120
docker logs "$old" 2>&1 | grep -n -E 'Migrated database|Schema v[0-9]+|Traceback|CRITICAL'
echo "login $(rv_login "$base" "$jar")"
top=$(rv_q "$old" "SELECT MAX(id) AS m FROM search_log" | jq -r '.[0].m')
for id in $(rv_q "$old" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'); do rv_req POST "$base" "$jar" "/api/instances/$id/run-now"; done | sort | uniq -c
bash "$RV_BIN/wait-rows.sh" "$old" 8 100 "SELECT COUNT(DISTINCT instance_id) AS n FROM search_log WHERE id > $top AND action = 'searched'"
docker stop -t 30 "$old" > /dev/null; rv_exit "$old"; rv_logs "$old" lj-old
bash "$RV_BIN/db-same.sh" "$vh" "$vp" lj-hop-same-prev
```

Expect the previous tag's own migration and rebuild lines, no `Traceback` or `CRITICAL`, 202 for all, and searches from all eight; `db-same` with no row, cooldown, setting or key lost on this first leg. Login 303: a 401 beside the restore's WARNING means the fixture was set up under another run's `RV_PASS` (return NEEDS_USER, [setup.md](../setup.md), Fixtures); a 429 is the login limit, and a 302 to `/setup` a database without an admin. When the release adds or tightens a limit, plant a value past it through the previous tag's dialog before the stop (`maxless.sh longold 8 <id> <field> <value> "$(rv_n lj-old)"`).

```bash
vp=$(rv_n lj-hop-prev); vu=$(rv_n lj-hop-up)
bash "$RV_BIN/dry-pair.sh" "$vp" lj-hop
rv_vcopy "$vp" "$vu" && bash "$RV_BIN/start-check.sh" lj-hop-new 8 "$vu" "$(rv_n lj-net)"
bash "$RV_BIN/db-same.sh" "$vp" "$vu" lj-hop-same-up
```

Expect PASS twice, with the schema step from the previous tag's schema to `SCHEMA_VERSION` (no line when they are equal). The previous tag already rebuilt the table and ran its one-time passes, so none of their lines comes again; a plant appears in its reset line only when the release brought that limit.

### 5. The previous tag's own delete (optional: when the release changes foreign keys, deletes or the orphan repair)

On a copy, so `lj-hop-prev` stays as it is:

```bash
net=$(rv_n lj-net); vu=$(rv_n lj-uidel); c=$(rv_n lj-uidel-old); base=$(rv_url 8); jar=$(rv_jar longold)
rv_vcopy "$(rv_n lj-hop-prev)" "$vu"
rv_run "$c" --network "$net" -p "$(rv_port 8):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vu:/data" "$RV_PREV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
echo "login $(rv_login "$base" "$jar") delete $(rv_req DELETE "$base" "$jar" "/settings/instances/$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Lidarr'" | jq -r '.[0].id')")"
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"
rv_snap "$vu" lj-uidel
jq -c '{orphans, foreign_key_check: (.foreign_key_check | length)}' "$RV_ART/snap/lj-uidel.json"
```

Record whether the previous tag's delete leaves orphans: it is the A side of the repair. Counts above 0 are orphans the release would not repair on this volume, since its repair runs only inside the table rebuild, which the previous tag has already done: a finding, dated by the previous tag.

### 6. Orphans on a separate copy

Read in `database.py` at `RV_SHA` where the orphan repair runs. While it runs inside the v23 rebuild, plant on a copy the release will rebuild: a fresh restore of the long tag's fixture. Delete `Whisparr-v3`, which has cooldowns and log rows, and `Disabled`, which holds the highest id, so the sequence check means something. The helper's connection leaves foreign keys off, so the delete leaves their rows behind:

```bash
vo=$(rv_n lj-orphan)
bash "$RV_BIN/fixture-restore.sh" "$vo" "$RV_LONG_TAG"
rv_vx "$vo" "DELETE FROM instances WHERE name IN ('Whisparr-v3', 'Disabled');"
bash "$RV_BIN/dry-pair.sh" "$vo" lj-orphan
```

Expect `total_changes 2` and `dry-pair lj-orphan: PASS`, whose integrity line shows `orphans.before` above 0 for both tables and 0 after. After the rebuild line, one line `"Schema v23: deleted"` with exactly the planted cooldown count and one `"Schema v23: cleared instance_id on"` with exactly the planted log count. `db-same`: `gone` cooldowns are that count, all of the deleted id, and `changed` log rows the other count, all of that id and only in `instance_id`, so the repair touched nothing else. `seq_changed` without `instances`: the deleted highest id is never given out again.

### 7. Foreign keys on the server that did the repair

```bash
net=$(rv_n lj-net); vu=$(rv_n lj-up); c=$(rv_n lj-new); base=$(rv_url 8); jar=$(rv_jar longup)
rv_vcopy "$(rv_n lj-orphan)" "$vu"
rv_run "$c" --network "$net" -p "$(rv_port 8):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$vu:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
docker logs "$c" 2>&1 | grep -E 'Migrated database|Schema v[0-9]+|Traceback|CRITICAL'
echo "login $(rv_login "$base" "$jar") add $(rv_add "$base" "$jar" 'Added after the jump' radarr http://fixture-mock:9100/radarr random)"
echo "new id $(rv_q "$c" "SELECT MAX(id) AS n FROM instances" | jq '.[0].n'), highest given out before $(jq .seq.instances "$RV_ART/snap/lj-orphan-base.json")"
id=$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Readarr'" | jq -r '.[0].id')
q="SELECT (SELECT COUNT(*) FROM cooldowns WHERE instance_id = $id) AS cooldowns, (SELECT COUNT(*) FROM search_log WHERE instance_id = $id) AS log_rows, (SELECT COUNT(*) FROM search_log) AS all_rows"
rv_rec lj-delete-before rv_q "$c" "$q"
echo "delete $(rv_req DELETE "$base" "$jar" "/settings/instances/$id")"
rv_rec lj-delete-after rv_q "$c" "$q"
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" lj-new
rv_snap "$vu" lj-final
jq -c '{integrity, foreign_key_check, orphans}' "$RV_ART/snap/lj-final.json"
```

Expect the dry run's lines and no `Traceback` or `CRITICAL`; the new id is the highest one ever given out plus 1. Before the delete `cooldowns` and `log_rows` above 0; after it both 0 while `all_rows` does not drop: the rows stay, without their instance. Exit 0, integrity `["ok"]`, an empty foreign key check, no orphans.

This proves the connection that served the delete enforces foreign keys after the rebuild. Every connection of the pool, and the migration path's own reset of the setting, is covered by a test (`tests/test_database.py::test_pool_enforces_foreign_keys_after_rebuild_migrations`), which must read passed in g0's ledger or this run's pytest JUnit report (a skip counts as not run).

### 8. From a table that already has the range checks

A database first created on v1.11.0 (schema 17) keeps its table: the rebuild stays away and every column comes by `ALTER TABLE`. NOT RUN when `$RV_FIXTURES/v1.11.0-lived.json` is missing.

```bash
vm=$(rv_n lj-mid); vu=$(rv_n lj-mid-up)
bash "$RV_BIN/fixture-restore.sh" "$vm" v1.11.0
bash "$RV_BIN/dry-pair.sh" "$vm" lj-mid
rv_vcopy "$vm" "$vu" && bash "$RV_BIN/start-check.sh" lj-mid-new 8 "$vu" "$(rv_n lj-net)"
bash "$RV_BIN/db-same.sh" "$vm" "$vu" lj-mid-same-up
```

Expect PASS twice, with the Migrated line and no `Schema v23:` line, where step 3's log shows that the line does come when the rebuild runs. Against a new database only the order of `instances`' columns differs (`same_names` true) and `definitions_differ` is empty; no value of an instance changed; `db-same` lists the schema version alone. Never plant orphans here: the repair runs only inside the rebuild, so they would stay.

Leave containers, volumes, the network and the mock for `rv_cleanup` at the end of the run, so the audit can read them.

## Evidence to save

- `$RV_ART/evidence/long-jump.md`: every check row with the file that holds its value.
- `$RV_ART/logs/long-jump-predict.md`, `lj-planted.txt`, `lj-old.log`, `lj-new.log` and the `lj-delete-*` files; for each volume `<label>-dry-pair.txt`, `<label>-start-check.txt` and the `*-same*.txt` files, which hold what the scripts printed.
- `### Debrief notes`: commands that needed changes and their working form, traps hit, timings per step.

## Known limits

- Two old tags: the ones between v1.11.0 and the previous tag are crossed in one jump, never started from.
- The orphan plant is a direct SQL delete with foreign keys off; it stands in for whatever left orphans in real databases.
- The fixture holds a few cycles of the long tag's life; years of edits, deletes and restores are not modelled.
- Retention purges on old rows are not exercised: every fixture boot runs with the purge off. Cooldowns do run out: a fixture older than 21 days has none left for missing and cutoff searches, so a repeated item updates its old row.
