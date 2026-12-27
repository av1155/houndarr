# Search behaviour: order, tags, rotation, reconcile walks, counts

| Field | Value |
|---|---|
| Id | `engine` |
| Runs | when `select.sh` prints `engine` (the `full:engine` globs in `scripts/triggers.tsv`: `src/houndarr/engine/*`, `src/houndarr/clients/*`, `src/houndarr/services/cooldown*.py`, `tests/mock_arr/*`), or when the matrix gives it a row ([release-matrix.md](../release-matrix.md), section 5) |
| Inputs from other scenarios | none; it needs setup's `RV_IMAGE`. `rv_faults` runs `scripts/fault_runner.py`, whose header documents its flags and rule fields |
| Port offsets | 13: curl and Python use `$(rv_url 13)`; a browser opens `$(rv_bhost engine 13)` (host label `engine`) |
| Network and mocks | `$(rv_n engine-net)`, with `rv_mock` mocks `$(rv_n engine-mock)` (alias `engine-mock`, `--items 2000 --seed 42 --shuffle-dates`: order, counts), `$(rv_n engine-tags)` (alias `engine-tags`, `--items 50 --seed 42`: tags), `$(rv_n engine-small)` (alias `engine-small`, `--items 50 --seed 42`, 10 series of 5 episodes: rotation), `$(rv_n engine-sparse)` (alias `engine-sparse`, `--items 50 --seed 42 --missing-ratio 0.95`: empty upgrade slices), `$(rv_n engine-shift)` (alias `engine-shift`, `--items 2000 --seed 42`: a list that moves, walk counts), and `rv_faults` runners `$(rv_n engine-cap)` (alias `engine-cap`, a Radarr list past the page cap) and `$(rv_n engine-sort)` (alias `engine-sort`, a rewritten sort echo) |
| Volumes and fixtures | `$(rv_n engine)`, new; no fixture |
| Locks | none |
| Time | about 50 minutes: setup 3, order 4, tags 8, tag failure 6, rotation 10, moving list 4, restart reads 6, counts 5, sort warning 4. 1.14.0 run: 48 minutes, 8.5 of them on rotation cycles |
| Stop conditions | the container exits, restarts or never logs `Application startup complete`; a `Traceback` that `rv_pair_errors` ties to no injected fault (a crash in the engine) |
| Bullet rows | search order and the sort parameters sent; tag include and exclude filters, per pass, and what a failed `/tag` read does; the upgrade rotation (series window, item offset); reconcile walks and which cooldowns a refresh keeps (page cap, a list that moves, one walk per list); Gated, Eligible and the widget totals; the sort-mismatch warning; prime refreshes, and what Edit and Enable restart |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh engine || exit 1; c="$(rv_n engine)"; base="$(rv_url 13)"; jar="$(rv_jar engine)"; . "$RV_BIN/form.sh" "$c" "$base" "$jar"; alive() { [ "$(docker inspect -f '{{.State.Status}}' "$1" 2> /dev/null)" = running ] || { echo "$1 is not running: $(rv_exit "$1")"; return 1; }; };
```

`alive <container>` ends a polling loop early once that container has stopped, and says so. Scripts called from here take this scenario's agent id through `RV_AGENT_ID="$RV_AGENT"`, so their body files and keys stay under it. The container runs at the default log level, so DEBUG lines are out of reach here (Known limits). Find an instance's id by name with `rv_q "$c" "SELECT id FROM instances WHERE name = '<name>'" | jq -r '.[0].id'`. Keep these engine facts in mind ([traps.md](../traps.md)):

- Every instance start (an add, an Enable, a container start) runs a prime snapshot refresh within a second or two, and the container's refresh loop runs 20 s after start, then every 600 s. Each refresh walks every wanted list once.
- An added or enabled instance runs its first cycle 10 s after it starts; at container start the first cycles come 10 s plus 30 s per instance index after boot.
- An Edit save neither restarts the instance's loop nor runs a prime refresh; toggling Enabled does both. Any Edit save resets the missing and cutoff page offsets to 1.
- Each searched id gets its own command, so a cycle of batch N is the last N commands of `/__commands__/<app>`. This scenario reads `search_log` rows by instance and `search_kind` instead, which stay apart when instances share a mock.
- The skip-log throttle lives in memory: after a restart each skipped item is logged once more. Count rows by reason; raw totals move with the throttle.

## 0. Start

```bash
net="$(rv_n engine-net)"
rv_net "$net" || exit 1
rv_mock "$(rv_n engine-mock)" "$net" engine-mock --items 2000 --seed 42 --shuffle-dates > /dev/null || exit 1
rv_mock "$(rv_n engine-tags)" "$net" engine-tags --items 50 --seed 42 > /dev/null || exit 1
rv_mock "$(rv_n engine-small)" "$net" engine-small --items 50 --seed 42 > /dev/null || exit 1
rv_mock "$(rv_n engine-sparse)" "$net" engine-sparse --items 50 --seed 42 --missing-ratio 0.95 > /dev/null || exit 1
rv_mock "$(rv_n engine-shift)" "$net" engine-shift --items 2000 --seed 42 > /dev/null || exit 1
rv_faults "$(rv_n engine-cap)" "$net" engine-cap --radarr-movies 60000 --missing-ratio 0.9 > /dev/null || exit 1
rv_faults "$(rv_n engine-sort)" "$net" engine-sort > /dev/null || exit 1
rv_vol "$c" || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 13):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 120 || exit 1
for m in engine-mock engine-tags engine-small engine-sparse engine-shift engine-cap engine-sort; do rv_wait "$(rv_n "$m")" 'Application startup complete' 60 || exit 1; done
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
```

`engine-cap` needs a Radarr missing list longer than `_RECONCILE_MAX_PAGES` pages of 250 (`engine/adapters/_common.py`): `--radarr-movies 60000 --missing-ratio 0.9` seeds 60,000 movies, 54,000 of them missing, which is 216 pages (`partition_leaf_ids` in `tests/mock_arr/_common.py` takes `int(n * ratio)`); the other apps keep the default `--items 500`. `engine-sort` runs with the defaults. The runners log uvicorn's startup line, as the mocks do.

Expect: setup 303, login 303, every mock and runner up. `--shuffle-dates` stores release dates out of id order, so only a real sort puts `engine-mock`'s lists in date order and the order check below can fail.

## 1. Chronological order on every paginated app

Five instances on `engine-mock`, Chronological, Cutoff only, cutoff batch 5, Sleep 60:

```bash
rv_form_add 'Chrono Sonarr' sonarr http://engine-mock:9100/sonarr search_order=chronological missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60
rv_form_add 'Chrono Radarr' radarr http://engine-mock:9100/radarr search_order=chronological missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60
rv_form_add 'Chrono Lidarr' lidarr http://engine-mock:9100/lidarr search_order=chronological missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60
rv_form_add 'Chrono Readarr' readarr http://engine-mock:9100/readarr search_order=chronological missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60
rv_form_add 'Chrono Whisparr' whisparr_v2 http://engine-mock:9100/whisparr_v2 search_order=chronological missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60
rv_wait "$c" '[Chrono Whisparr] cutoff pass complete' 180
```

Then the sort parameters Houndarr sent, and the keys the code declares:

```bash
docker logs "$(rv_n engine-mock)" 2>&1 | grep -oE '/[a-z_0-9]+/api/v[0-9]/wanted/cutoff\?[^ ]*' | sed -E 's/page=[0-9]+&pageSize=[0-9]+&//' | sort | uniq -c | tee "$RV_ART/logs/engine-1-sort-params.txt"
grep -n '_WANTED_SORT_KEY: ClassVar\|_WANTED_SORT_DIRECTION =' "$RV_WT"/src/houndarr/clients/*.py
```

For each instance, its cutoff rows in order and the head of the list sorted the way the mock's log shows it was asked (`<app path>` such as `/sonarr/api/v3`, `<key>` that app's key):

```bash
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Chrono Sonarr'" | jq -r '.[0].id')"
rv_q "$c" "SELECT id, item_id, action, reason FROM search_log WHERE instance_id = $id AND search_kind = 'cutoff' ORDER BY id" | jq -c '.[]' | tee "$RV_ART/logs/engine-1-sonarr-rows.txt"
rv_mcall "$(rv_n engine-mock)" GET '<app path>/wanted/cutoff?page=1&pageSize=40&sortKey=<key>&sortDirection=ascending' | jq -c '[.records[].id]' | tee "$RV_ART/logs/engine-1-sonarr-head.txt"
rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE action = 'error' AND instance_id IN (SELECT id FROM instances WHERE name LIKE 'Chrono %')"
```

Expect, from the code at the commit under test:

- Every `wanted/cutoff` request from Houndarr carries `sortKey=` with that client's `_WANTED_SORT_KEY` and `sortDirection=` with `_WANTED_SORT_DIRECTION` from `clients/base.py`. `_fetch_wanted_page` there decides which requests send them; at 4f2098c every wanted-list read did, in both orders.
- For each instance, the first cycle's cutoff rows, in row order, follow the head of the sorted list, and the `searched` ones are the first `cutoff_batch_size` ids of that head that the cycle did not log as skipped (an unreleased item, for example). The searched ids differ from the head of the unsorted list, which is what `--shuffle-dates` makes possible; if they happen to match, the check could not fail: rerun on a mock with another `--seed`.
- 0 error rows for the five instances, beside a positive control of at least 5 `searched` cutoff rows each.

If you read commands instead of rows, take the last N commands of the app with `jq --argjson n <N> '[.commands[-$n:][] | (.episodeIds // .movieIds // .albumIds // .bookIds // [])[]]'`; a form without `.movieIds` and the `// []` fallback errors on Radarr and Whisparr v3 commands.

## 2. Per-pass tag excludes

Tag every Sonarr episode on `engine-tags` (10 series of 5), so every item a pass can reach carries the tag and a check that misses the case cannot pass:

```bash
for s in $(seq 1 10); do rv_mcall "$(rv_n engine-tags)" GET "/sonarr/api/v3/episode?seriesId=$s"; done | jq -s -c '{tags: [{id: 9, label: "rv-skip"}], items: (map(.[].id) | map({key: tostring, value: [9]}) | from_entries)}' > "$RV_TMP/engine-tags.json"
rv_mcall "$(rv_n engine-tags)" PUT /__tags__/sonarr "$(cat "$RV_TMP/engine-tags.json")" | jq -c '{tags, tagged: (.tagged | length)}'
```

One fresh instance per pass, each excluding the tag on its own pass only (a fresh instance starts its series window at offset 0; on a reused one the rotation can move the tagged series out of the window). Cooldowns at 0 and no upgrade cap keep every pass supplied with candidates:

```bash
rv_form_add 'Tag Missing' sonarr http://engine-tags:9100/sonarr search_order=chronological sleep_interval_mins=60 cooldown_days=0 cutoff_cooldown_days=0 upgrade_hourly_cap=0 tag_filter_missing_exclude=rv-skip
rv_form_add 'Tag Cutoff' sonarr http://engine-tags:9100/sonarr search_order=chronological sleep_interval_mins=60 cooldown_days=0 cutoff_cooldown_days=0 upgrade_hourly_cap=0 tag_filter_cutoff_exclude=rv-skip
rv_form_add 'Tag Upgrade' sonarr http://engine-tags:9100/sonarr search_order=chronological sleep_interval_mins=60 cooldown_days=0 cutoff_cooldown_days=0 upgrade_hourly_cap=0 tag_filter_upgrade_exclude=rv-skip
rv_wait "$c" '[Tag Upgrade] upgrade pass complete' 180
rv_q "$c" "SELECT i.name, s.search_kind, s.action, s.reason, COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Tag %' AND s.search_kind IS NOT NULL GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3" | jq -c '.[]' | tee "$RV_ART/logs/engine-2-tag-rows.txt"
```

Expect, for each instance and the pass P it excludes: 0 `searched` rows of kind P; at least one `skipped` row of kind P with reason `"tag filter (excluded tag)"` (the positive control); and at least one `searched` row for each of its other passes, which shows the exclude binds its own pass only (`_resolve_tag_filter_ids` in `engine/search_loop.py`: a pass's exclude is the instance-wide exclude plus its own).

Then the control the other way: untag, Run now the missing-exclude instance, and its missing pass searches again:

```bash
rv_tag_clear "$(rv_n engine-tags)" sonarr rv-skip | jq -c '{tags, tagged: (.tagged | length)}'
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Tag Missing'" | jq -r '.[0].id')"
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/engine-2-max"
rv_now > "$RV_TMP/engine-2-since"
rv_form_run "$id"
rv_wait "$c" '[Tag Missing] upgrade pass complete' 120 "$(cat "$RV_TMP/engine-2-since")"
rv_q "$c" "SELECT search_kind, action, COUNT(*) n FROM search_log WHERE instance_id = $id AND id > $(cat "$RV_TMP/engine-2-max") GROUP BY 1, 2" | jq -c '.[]'
```

Expect: Run now 202, and at least one `searched` row of kind `missing` in the new cycle.

## 3. A failed tag lookup

The missing-exclude instance from step 2 has a label on its missing pass only. Make `/tag` answer 503, then a login page, then heal it, with one Run now each:

```bash
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Tag Missing'" | jq -r '.[0].id')"
rv_mcall "$(rv_n engine-tags)" PUT /__tags__/sonarr '{"status": 503}' | jq -c '{status, html}'
rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n' > "$RV_TMP/engine-3-max"
rv_now > "$RV_TMP/engine-3-since"
rv_form_run "$id"
rv_wait "$c" "Supervisor: search cycle for 'Tag Missing' failed" 120 "$(cat "$RV_TMP/engine-3-since")"
rv_q "$c" "SELECT id, cycle_id, search_kind, action, reason, replace(message, char(10), '\n') AS message FROM search_log WHERE instance_id = $id AND id > $(cat "$RV_TMP/engine-3-max") ORDER BY id" | jq -c '.[]' | tee "$RV_ART/logs/engine-3-503-rows.txt"
curl -s -b "$jar" "$base/api/status" | jq -c --argjson id "$id" '.instances[] | select(.id == $id) | {id, active_error: (.active_error != null)}'
```

Repeat with `'{"html": true}'` (a 200 with a login page), then heal with `'{}'` (status and html return to healthy; the tag list and item tags stay) and Run now once more, saving the rows to `engine-3-html-rows.txt` and `engine-3-healed-rows.txt`. Each repeat records a new max id and time first; the wait for the healed cycle is on `[Tag Missing] upgrade pass complete`.

Expect, for each failing cycle (rows after the recorded id, one `cycle_id`):

- one `info` row with reason `"tag filter (fetch failed)"` whose message starts `"tag filter unavailable, skipping the "` and names the missing pass only;
- no `missing` rows, and at least one `searched` row from the unlabelled cutoff or upgrade pass in the same cycle (with cooldowns at 0 the cutoff pass always has candidates);
- then an `error` row in the same cycle whose message is the tag-list error the client raises (`get_tags` and `_get_json_list` in `clients/base.py`: the HTTP status for the 503, `"non-JSON body from "` for the login page), the container log's ERROR line `"Supervisor: search cycle for "` naming the instance, and `active_error` true in `/api/status`, which is what turns the dashboard card to failing.

After the heal: the next cycle ends with a row `"is healthy again"` for the instance and `active_error` false.

## 4. Rotation

An upgrade-only Sonarr on `engine-small` with Sleep 1 and a series window of 3:

```bash
rv_form_add 'Rot' sonarr http://engine-small:9100/sonarr search_order=chronological missing_enabled=off cutoff_enabled=off upgrade_hourly_cap=0 upgrade_series_window_size=3 sleep_interval_mins=1
rv_now > "$RV_TMP/engine-4-since"
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Rot'" | jq -r '.[0].id')"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/poll-offset.sh" "$c" "$id" 150 2 | tee "$RV_ART/logs/engine-4-offsets-w3.txt"
docker logs -t --since "$(cat "$RV_TMP/engine-4-since")" "$c" 2>&1 | grep -E '\[Rot\] (starting upgrade|upgrade pass complete)|engine-small:9100/sonarr/api/v3/episode' | grep -oE '\[Rot\] (starting upgrade|upgrade pass complete)|seriesId=[0-9]+' > "$RV_ART/logs/engine-4-series-w3.txt"
```

Then `rv_form_upd "$id" upgrade_series_window_size=20`, record the time again, and repeat the poll and the series read into `-w20` files. Optional, for slices with nothing to upgrade: the same instance as `Rot Sparse` on `engine-sparse` with window 3.

Expect, from `_run_upgrade_pass` in `engine/search_loop.py` and `fetch_upgrade_pool` in `engine/adapters/sonarr.py`:

- `so` (`upgrade_series_offset`) rises by the configured window once per cycle, also in Random order, and keeps growing past the series count (the adapter reads it modulo the count). That is with the cap off, as here: a cycle that starts with `Upgrade Hourly Cap` used up keeps its series and leaves `so` alone;
- `io` (`upgrade_item_offset`) stays 0: a Sonarr pass takes never-searched episodes first instead of keeping a position;
- between each `"starting upgrade pass (upgrade_batch_size="` line and the next `"upgrade pass complete: "` line, the `seriesId=` values name `min(window, series count)` distinct series that continue where the last cycle stopped, wrapping at the end: 3 per cycle with window 3, each of the 10 series once per cycle with window 20;
- on `engine-sparse` the offset still moves on cycles that log `"upgrade pool empty, nothing to upgrade"`.

Refreshes walk every series too, under the same per-instance lock, so a series read outside a start and complete pair belongs to a refresh.

## 5. A list that moves while it is read

A Sonarr on `engine-shift` (four missing pages of 250) with a cycle's worth of cooldowns:

```bash
rv_form_add 'Shift Sonarr' sonarr http://engine-shift:9100/sonarr cutoff_enabled=off upgrade_enabled=off batch_size=10 sleep_interval_mins=60
rv_wait "$c" '[Shift Sonarr] cycle complete' 120
```

The item that will slide is the first of page 2 at size 250, in the order Houndarr reads it (Sonarr's `_WANTED_SORT_KEY`, ascending). It rarely holds a cooldown on its own, so give it one by copying an existing row's timestamp and kind:

```bash
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Shift Sonarr'" | jq -r '.[0].id')"
x="$(rv_mcall "$(rv_n engine-shift)" GET '/sonarr/api/v3/wanted/missing?page=2&pageSize=250&sortKey=<key>&sortDirection=ascending' | jq -r '.records[0].id')"
echo "$x" > "$RV_TMP/engine-5-x"
rv_x "$c" "INSERT OR IGNORE INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at) SELECT instance_id, $x, item_type, search_kind, searched_at FROM cooldowns WHERE instance_id = $id LIMIT 1"
rv_q "$c" "SELECT COUNT(*) n FROM cooldowns WHERE instance_id = $id AND item_id = $x"
rv_mcall "$(rv_n engine-shift)" PUT /__faults__/sonarr '{"faults": [{"kind": "missing", "page": 2, "op": "leave"}]}'
rv_now > "$RV_TMP/engine-5-since"
echo "disable $(rv_form_toggle "$id") enable $(rv_form_toggle "$id")"
for i in $(seq 1 30); do alive "$c" && alive "$(rv_n engine-shift)" || break; [ "$(rv_mcall "$(rv_n engine-shift)" GET /__faults__/sonarr | jq '.fired | length')" -ge 1 ] && break; sleep 2; done
rv_mcall "$(rv_n engine-shift)" GET /__faults__/sonarr | jq -c '.fired'
rv_q "$c" "SELECT COUNT(*) n FROM cooldowns WHERE instance_id = $id AND item_id = $x"
docker logs --since "$(cat "$RV_TMP/engine-5-since")" "$c" 2>&1 | grep -F "'Shift Sonarr'" | grep -cF 'incomplete; keeping those cooldowns'
docker logs --since "$(cat "$RV_TMP/engine-5-since")" "$c" 2>&1 | grep -cF "Supervisor: started task for instance 'Shift Sonarr'"
```

The fault is not sticky, so the Enable's prime refresh is the only read it changes; no other instance reads this mock's Sonarr app. Disarm with `'{"faults": []}'`. Optional: the same with the op `tie_split`; then `/__page_log__/sonarr` gains re-reads at sizes 239 or 261 and the list counts as complete.

Expect, from `read_wanted` in `engine/adapters/_common.py` and `_report_incomplete_lists` in `engine/supervisor.py`:

- the fired entry's `skipped` id equals the recorded first item of page 2 (the setup worked);
- that item's cooldown row is still there after the refresh (1 before, 1 after). Without the check for a list that changed between page reads, the refresh would have read the item as gone and deleted it;
- 0 lines `"incomplete; keeping those cooldowns"` for the instance since the toggle, beside a positive control of 1 `"Supervisor: started task for instance "` line for it: a list that shifted joins that WARNING only after `_CHURN_WARN_AFTER` such refreshes in a row; the per-refresh line is DEBUG.

## 6. Restart reads: the page cap and one walk per list

Two more instances, then one container restart:

```bash
rv_form_add 'Cap Radarr' radarr http://engine-cap:9100/radarr cutoff_enabled=off upgrade_enabled=off batch_size=5 sleep_interval_mins=60
rv_form_add 'Walk Lidarr' lidarr http://engine-shift:9100/lidarr missing_enabled=off cutoff_enabled=off upgrade_enabled=off sleep_interval_mins=60
rv_wait "$c" '[Cap Radarr] cycle complete' 300
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Cap Radarr'" | jq -r '.[0].id')"
rv_q "$c" "SELECT item_id FROM cooldowns WHERE instance_id = $id ORDER BY item_id" | jq -c '[.[].item_id]' > "$RV_ART/logs/engine-6-cap-cooldowns-before.json"
rv_mcall "$(rv_n engine-shift)" GET /__page_log__/lidarr | jq '.entries | length' > "$RV_TMP/engine-6-walk-n0"
rv_mcall "$(rv_n engine-cap)" GET /__page_log__/radarr | jq '.entries | length' > "$RV_TMP/engine-6-cap-n0"
docker stop -t 30 "$c" > /dev/null && rv_start "$c"
rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
```

The cap instance's prime refresh at the add already logged one WARNING; count only after the restart. Wait for the warning, then for two walks of the Lidarr lists (the prime refresh at start and the loop's refresh 20 s later; the loop refreshes instances one after another, so the cap instance's 200 pages can delay the Lidarr walk):

```bash
rv_wait "$c" 'incomplete; keeping those cooldowns' 240 "$(rv_since "$c")"
for i in $(seq 1 48); do alive "$c" || break; [ "$(rv_mcall "$(rv_n engine-shift)" GET /__page_log__/lidarr | jq --argjson n "$(cat "$RV_TMP/engine-6-walk-n0")" '[.entries[$n:][] | select(. == ["missing", 1, 250])] | length')" -ge 2 ] && break; sleep 5; done
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -F "'Cap Radarr'" | grep -cF 'incomplete; keeping those cooldowns'
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -cF 'Supervisor: started task for instance'
rv_mcall "$(rv_n engine-cap)" GET /__page_log__/radarr | jq -c --argjson n "$(cat "$RV_TMP/engine-6-cap-n0")" '[.entries[$n:][] | select(.[0] == "missing" and .[2] == 250) | .[1]] | {reads: length, highest: max}' | tee "$RV_ART/logs/engine-6-cap-pages.txt"
rv_q "$c" "SELECT item_id FROM cooldowns WHERE instance_id = $id ORDER BY item_id" | jq -c '[.[].item_id]' > "$RV_ART/logs/engine-6-cap-cooldowns-after.json"
jq -n --slurpfile a "$RV_ART/logs/engine-6-cap-cooldowns-before.json" --slurpfile b "$RV_ART/logs/engine-6-cap-cooldowns-after.json" '{before: ($a[0] | length), after: ($b[0] | length), lost: ($a[0] - $b[0])}'
rv_mcall "$(rv_n engine-shift)" GET /__page_log__/lidarr | jq -c --argjson n "$(cat "$RV_TMP/engine-6-walk-n0")" '.entries[$n:] | group_by(.) | map({read: .[0], n: length})' | tee "$RV_ART/logs/engine-6-walk.txt"
```

Expect, from `read_wanted` and the constants beside it in `engine/adapters/_common.py`, `_report_incomplete_lists` and `_refresh_one_snapshot` in `engine/supervisor.py`:

- exactly 1 `"incomplete; keeping those cooldowns"` line for the cap instance after the restart, naming its missing list, though two refreshes read it (the warning is once per streak), beside a positive control of at least one `"Supervisor: started task for instance "` line after the restart;
- in the runner's page log since the restart, the highest missing page read at size 250 equals `_RECONCILE_MAX_PAGES`, the cap, though the list holds 216 such pages, beside a positive `reads` count (a cycle's pages hold at most `_MISSING_PAGE_SIZE_MAX` items, in `engine/search_loop.py`, so size-250 reads are the walks');
- `lost` is empty: every cooldown the cap instance held before the restart survives the refreshes. New cycles after the restart may add rows, so compare the sets; the counts can only grow;
- for the Lidarr instance with every pass off (its cycles read no list), each page at size 250 of each wanted list, from 1 to the first short page, appears exactly once per refresh: n = 2 for every size-250 read while the next 600 s refresh has not come. Size-1 reads are the walks' and the snapshot's total probes; judge only the size-250 reads.

Known limit: the case where an item past the cap leaves the list is not reachable here (Known limits).

## 7. Expired cooldowns count as Eligible

A Sonarr on `engine-mock` with missing cooldowns, Sleep 60 so the save lands between cycles:

```bash
rv_form_add 'Count Sonarr' sonarr http://engine-mock:9100/sonarr upgrade_enabled=off batch_size=10 sleep_interval_mins=60
rv_wait "$c" '[Count Sonarr] cutoff pass complete' 120
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/counts.sh" "$base" "$jar" engine-7-before
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Count Sonarr'" | jq -r '.[0].id')"
rv_form_upd "$id" cooldown_days=0
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/counts.sh" "$base" "$jar" engine-7-after
```

Expect, from `compute_widget_summary` in `services/widget_metrics.py` and `_cooldown_unlock_at` in `services/metrics.py`:

- both `counts.sh` runs end `counts: PASS`: the widget's gated and eligible equal the sums over enabled instances with no active error;
- for the instance: gated drops by its missing cooldown count (its cutoff cooldowns keep their own window), and eligible = max(0, monitored - gated - unreleased) rises by the same amount unless the clamp at 0 holds. A cooldown past its window counts as Eligible though its row stays.

The widget key `counts.sh` generates replaces any active key and stays in `$RV_TMP/widget-key-engine` at mode 600; never print it.

## 8. The sort-mismatch warning

Arm a rule on `engine-sort` that rewrites the sort key the Sonarr missing list echoes, before adding the instance, so even its prime refresh reads the rewritten echo (`rewrite` merges its keys into the mock's JSON answer):

```bash
rv_mcall "$(rv_n engine-sort)" PUT /__rules__ '[{"match": "/sonarr/api/v3/wanted/missing", "rewrite": {"sortKey": "title"}}]'
rv_form_add 'Sort Sonarr' sonarr http://engine-sort:9100/sonarr search_order=chronological upgrade_enabled=off sleep_interval_mins=60
rv_wait "$c" '[Sort Sonarr] cycle complete' 120
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Sort Sonarr'" | jq -r '.[0].id')"
for k in 2 3; do rv_form_run "$id"; for i in $(seq 1 40); do alive "$c" || break; [ "$(rv_count "$c" '[Sort Sonarr] cycle complete')" -ge "$k" ] && break; sleep 3; done; done
docker logs "$c" 2>&1 | grep -F 'engine-sort:9100/sonarr/api/v3/wanted/missing' | grep -cF 'came back sorted by'
docker logs "$c" 2>&1 | grep -F 'engine-sort:9100/sonarr/api/v3/wanted/cutoff' | grep -cF 'came back sorted by'
docker logs "$c" 2>&1 | grep -cF '[Sort Sonarr] starting search cycle'
rv_mcall "$(rv_n engine-sort)" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; rv_mcall "$(rv_n engine-sort)" PUT /__rules__ '[]' > /dev/null
```

Expect, from `_warn_on_sort_mismatch` in `clients/base.py`: exactly 1 WARNING `"came back sorted by"` ... `"search order will not run oldest-first"` for the missing list's URL, beside at least 3 cycle starts for the instance and the rule's `hits` at 3 or more (the positive controls that the rewritten list was read again and again); 0 for the cutoff list, which the rule leaves alone. The warning is kept once per client class, base URL and list path for the life of the process, so two instances with the same URL share it and a restart logs it again.

## 9. Close

```bash
docker logs "$c" 2>&1 | grep -cF 'Application startup complete'
docker logs "$c" 2>&1 | grep -c 'Traceback'
docker stop -t 30 "$c" > /dev/null
rv_logs "$c" engine
for m in engine-mock engine-tags engine-small engine-sparse engine-shift engine-cap engine-sort; do docker logs "$(rv_n "$m")" > "$RV_ART/logs/engine-$m.log" 2>&1; done
```

Expect: 2 startup lines (the first boot and the restart); 0 `Traceback` lines, or each one paired with an injected fault by `rv_pair_errors '<ERROR line pattern>' "$RV_ART/logs/engine.log"` and explained. Containers, mocks and the network stay until cleanup.

## Evidence to save

`$RV_ART/evidence/engine.md` with one row per expectation above, and in `$RV_ART/logs/`: `engine-1-*` (sort parameters, rows and sorted heads per app), `engine-2-tag-rows.txt`, `engine-3-*` rows for the 503, login-page and healed cycles, `engine-4-offsets-*` and `engine-4-series-*`, the step 5 fired entry and cooldown counts, `engine-6-*` (cooldown sets, walk counts, the highest page served), `counts-engine-7-*`, the step 8 counts, `engine.log` (default level, so `rv_logs` saves it) and the mock logs. Save decisive one-line reads with `rv_rec`.

## Known limits

- The mock never completes a search and ignores `monitored`, so selection after a grab and unmonitored items stay untested.
- No clock control in a running server: cooldown expiry is shown by setting Cooldown to 0 (step 7), hourly windows and retention purges are not exercised.
- An item past the page cap that leaves the list keeps its cooldown by design; the runner's fixture leaves no released item past the cap, so that deletion case is unreached.
- The six-refresh streak before a moving list joins the WARNING takes about an hour of refreshes; it stays with the reconcile probe and its tests.
- A Readarr cutoff list that reorders tied rows (`tie_split` on Readarr's per-file rows) has no fixture here.
- DEBUG-only lines (a list that shifted between page reads, an offset write skipped) are out of reach at the default level; a debug-level container here would join debug-level's count and its log could never be saved.
- The failing card is read from `/api/status` (`active_error`); the rendered dashboard card is not read.
- One mock version per app; real *arr builds are real-sonarr's.
