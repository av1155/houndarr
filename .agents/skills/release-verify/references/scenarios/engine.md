# Search behaviour: order, turns, tags, limits, reconcile walks, counts

| Field | Value |
|---|---|
| Id | `engine` |
| Runs | when `select.sh` prints `engine` (the `full:engine` globs in `scripts/triggers.tsv`: `src/houndarr/engine/*`, `src/houndarr/clients/*`, `src/houndarr/services/cooldown*.py`, `tests/mock_arr/*`), or when the matrix gives it a row ([release-matrix.md](../release-matrix.md), section 5) |
| Inputs from other scenarios | none; it needs setup's `RV_IMAGE` and `RV_PREV_IMAGE`, and `RV_CONTROL_IMAGE` (v1.14.0) for step 10 |
| Port offsets | 13: curl and Python use `$(rv_url 13)`; a browser opens `$(rv_bhost engine 13)` (host label `engine`). Step 10's own container takes it after step 9 has stopped the first |
| Network and mocks | `$(rv_n engine-net)`, with `rv_mock` mocks `$(rv_n engine-mock)` (alias `engine-mock`, `--items 2000 --seed 42 --shuffle-dates`: order, counts), `$(rv_n engine-tags)` (alias `engine-tags`, `--items 50 --seed 42`, 10 series of 5 episodes: tags, limits, grouped searches, an import), `$(rv_n engine-small)` (alias `engine-small`, the same flags: rotation, the budget bar), `$(rv_n engine-sparse)` (alias `engine-sparse`, `--items 50 --seed 42 --missing-ratio 0.95`: groups with nothing to upgrade), `$(rv_n engine-shift)` (alias `engine-shift`, `--items 2000 --seed 42`: a list that moves, walk counts), and `rv_faults` runners `$(rv_n engine-cap)` (alias `engine-cap`, a Radarr list past the page cap) and `$(rv_n engine-sort)` (alias `engine-sort`, a rewritten sort echo) |
| Volumes and fixtures | `$(rv_n engine)`, new; no fixture |
| Locks | none |
| Time | about 35 minutes: setup and order 3, tags 5, limits 2, rotation 6 in the background beside steps 5 and 7, moving list 1, restart 2, counts and warning 4, grouped searches and the import 4, close 1, step 10 5 |
| Stop conditions | the container exits, restarts or never logs `Application startup complete`; a `Traceback` that `rv_pair_errors` ties to no injected fault (a crash in the engine) |
| Bullet rows | search order and the sort parameters sent; how long a series waits for its first upgrade search; tag include and exclude filters, per pass, and what a failed `/tag` read does; the upgrade rotation (series window, item offset) and the hourly limit; searches by season, artist or author and their cooldowns; what follows an import; reconcile walks and which cooldowns a refresh keeps (page cap, a list that moves, one walk per list); Gated, Eligible, the widget totals and the budget bar; the sort-mismatch warning |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh engine || exit 1; c="$(rv_n engine)"; base="$(rv_url 13)"; jar="$(rv_jar engine)"; . "$RV_BIN/form.sh" "$c" "$base" "$jar"; . "$RV_BIN/engine-steps.sh";
```

`engine-steps.sh` holds the checks (`eng_*`); its header says what each does. A check prints what it read and ends in PASS or FAIL. Save each one with `rv_rec`, for example `rv_rec engine-3-limit-sonarr eng_limit 'Limit Sonarr' sonarr`. Keep these engine facts in mind ([traps.md](../traps.md)):

- Every instance start (an add, an Enable, a container start) runs a prime snapshot refresh within a second or two, and the container's refresh loop runs 20 s after start, then every 600 s. Each refresh walks every wanted list once.
- An added or enabled instance runs its first cycle 10 s after it starts; at container start the first cycles come 10 s plus 30 s per instance index after boot.
- An Edit save neither restarts the instance's loop nor runs a prime refresh; toggling Enabled does both. Any Edit save resets the missing and cutoff page offsets to 1.
- httpx's request lines carry no instance name, so an instance whose series are read from the container log needs a mock app of its own.
- `[<name>] cycle complete` is a cycle's last line. On v1.14.0 it comes right after the missing pass, so wait there for `upgrade pass complete` or `cutoff pass complete`.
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

`engine-cap` needs a Radarr missing list longer than `_RECONCILE_MAX_PAGES` pages of 250 (`engine/adapters/_common.py`): 54,000 of its 60,000 movies are missing, which is 216 pages.

Expect: setup 303, login 303, every mock and runner up.

## 1. Chronological order in every app

```bash
for a in sonarr radarr lidarr readarr whisparr_v2; do rv_form_add "Chrono $a" "$a" "http://engine-mock:9100/$a" search_order=chronological missing_enabled=off upgrade_enabled=off cutoff_batch_size=5 sleep_interval_mins=60; done
rv_wait "$c" '[Chrono whisparr_v2] cycle complete' 100
for a in sonarr radarr lidarr readarr whisparr_v2; do rv_rec "engine-1-$a" eng_order "$a"; done
rv_rec engine-1-whisparr_v3 eng_whisparr3_order
rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE action = 'error'" | jq -r '.[0].n'
```

Expect: six times PASS. For the five apps with a wanted list, the first cycle's cutoff rows follow the head of the list sorted by that client's `_WANTED_SORT_KEY`, the five searched ids are its first ones, and every request Houndarr sent for the list carries that key and `ascending`. Whisparr v3 has no such list: Houndarr sorts the library itself, by release date. The control is `by_id` false: `--shuffle-dates` stores the dates out of id order, so an unsorted list gives other ids. 0 error rows.

## 2. Tag filters

Tag every Sonarr episode on `engine-tags`, so every item a pass can reach carries the tag, then give each of three new instances an exclude on one pass:

```bash
m="$(rv_n engine-tags)"
for s in $(seq 1 10); do rv_mcall "$m" GET "/sonarr/api/v3/episode?seriesId=$s"; done | jq -s -c '{tags: [{id: 9, label: "rv-skip"}], items: (map(.[].id) | map({key: tostring, value: [9]}) | from_entries)}' > "$RV_TMP/engine-tags.json"
rv_mcall "$m" PUT /__tags__/sonarr "$(cat "$RV_TMP/engine-tags.json")" | jq -c '{tags, tagged: (.tagged | length)}'
for p in missing cutoff upgrade; do rv_form_add "Tag $p" sonarr http://engine-tags:9100/sonarr search_order=chronological sleep_interval_mins=60 batch_size=1 cutoff_batch_size=1 upgrade_batch_size=1 cooldown_days=0 cutoff_cooldown_days=0 upgrade_hourly_cap=0 "tag_filter_${p}_exclude=rv-skip"; done
rv_wait "$c" '[Tag upgrade] cycle complete' 100
rv_rec engine-2-tag-rows rv_q "$c" "SELECT i.name, s.search_kind, s.action, s.reason, COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Tag %' AND s.search_kind IS NOT NULL GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3"
echo "nothing left to upgrade x$(rv_count "$c" '[Tag upgrade] upgrade pool empty, nothing to upgrade')"
```

Expect, for each instance:

- 0 `searched` rows for the pass with the exclude, and at least one for each of its two other passes, which shows that the exclude binds its own pass only;
- on the missing and the cutoff pass, `skipped` rows with reason `"tag filter (excluded tag)"`;
- on the upgrade pass no such row: series the filter rules out leave the list before a group is cut from it (`series_slice` in `engine/adapters/_common.py`), so the pass finds nothing and says so once in the log. v1.14.0 writes `skipped` rows there.

Untag, and the excluded passes search again:

```bash
rv_tag_clear "$(rv_n engine-tags)" sonarr rv-skip | jq -c '{tags, tagged: (.tagged | length)}'
n="$(eng_max)"; for p in missing cutoff upgrade; do eng_run "Tag $p"; done
rv_rec engine-2-untagged rv_q "$c" "SELECT i.name, s.search_kind, COUNT(*) n FROM search_log s JOIN instances i ON i.id = s.instance_id WHERE i.name LIKE 'Tag %' AND s.id > $n AND s.action = 'searched' GROUP BY 1, 2 ORDER BY 1, 2"
rv_rec engine-2-readarr eng_readarr_tags
```

Expect: nine lines, each instance with each kind; `eng_readarr_tags: PASS`. Readarr keeps its tags on the author, and the library names authors by id only, so its upgrade pass reads the author list for them.

## 3. A failed tag lookup

`Tag missing` has a label on its missing pass only. Make `/tag` answer 503, then a login page, then heal it, with one Run now each:

```bash
m="$(rv_n engine-tags)"; id="$(eng_id 'Tag missing')"
tagrows() { rv_q "$c" "SELECT cycle_id, search_kind, action, reason, message FROM search_log WHERE instance_id = $id AND id > $1 ORDER BY id" | jq -c '.[]'; curl -s -b "$jar" "$base/api/status" | jq -c --argjson id "$id" '.instances[] | select(.id == $id) | {failing: (.active_error != null)}'; }
i=0; for f in '{"status": 503}' '{"html": true}' '{}'; do
  i=$((i + 1)); n="$(eng_max)"; k="$(rv_count "$c" "search cycle for 'Tag missing' failed")"
  rv_mcall "$m" PUT /__tags__/sonarr "$f" | jq -c '{status, html}'
  if [ "$f" = '{}' ]; then eng_run 'Tag missing'; else rv_form_run "$id"; eng_until $((k + 1)) "search cycle for 'Tag missing' failed" 40; fi
  sleep 21; rv_rec "engine-3-tag-$i" tagrows "$n"
done
```

Expect, for each failing cycle (one `cycle_id`):

- one `info` row with reason `"tag filter (fetch failed)"` whose message starts `"tag filter unavailable, skipping the "` and names the missing pass only;
- no `missing` rows, and a `searched` row from each of the two passes without a label;
- then an `error` row: `tag list: HTTP 503 from /api/v3/tag`, for the login page `tag list: non-JSON body from /api/v3/tag`; `failing` true.

After the heal: a `missing` search, a last row that ends in `"is healthy again"`, and `failing` false. `/api/status` is cached for 20 s, which is why the loop waits.

## 4. The hourly limit and the group of series

```bash
rv_rec engine-4-limit-sonarr eng_limit 'Limit Sonarr' sonarr
rv_rec engine-4-limit-whisparr eng_limit 'Limit Whisparr' whisparr_v2
for a in sonarr whisparr_v2; do rv_rec "engine-4-empty-$a" eng_limit_empty "$a"; done
```

Expect: four times PASS. With the limit used up a cycle keeps its three series, so `upgrade_series_offset` reads 3, 3, 3 and, with the limit off, 6. A group with nothing to upgrade is passed over all the same: 3, 6, 9. The two are each other's control, since the same limit is used up in both. v1.14.0 fails `eng_limit` with 3, 6, 9, 12.

## 5. Rotation

Upgrade-only instances with Sleep 1 and a window of 3, each on a mock app of its own:

```bash
rot() { rv_form_add "$1" "$2" "http://$3:9100/$2" "search_order=$4" missing_enabled=off cutoff_enabled=off upgrade_hourly_cap=0 upgrade_series_window_size=3 sleep_interval_mins=1; }
rot Rot sonarr engine-small chronological; rot 'Rot Random' whisparr_v2 engine-small random; rot 'Rot Sparse' sonarr engine-sparse chronological
```

Then with `run_in_background`, while step 6 runs (step 7's restart would end the polls):

```bash
for n in Rot 'Rot Random' 'Rot Sparse'; do RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/poll-offset.sh" "$c" "$(eng_id "$n")" 150 2 > "$RV_ART/logs/engine-5-offsets-${n// /-}.txt" & done; wait; echo done > "$RV_ART/logs/engine-5-polls.done"
```

Once they have ended:

```bash
{ for n in "Rot engine-small:9100/sonarr" "Rot Random engine-small:9100/whisparr_v2" "Rot Sparse engine-sparse:9100/sonarr"; do echo "== $n"; eng_series "${n% *}" "${n##* }"; done; } | tee "$RV_ART/logs/engine-5-series.txt"
echo "empty x$(rv_count "$c" '[Rot Sparse] upgrade pool empty, nothing to upgrade') of $(rv_count "$c" '[Rot Sparse] upgrade pass complete') passes"
echo "window 20: $(rv_form_upd "$(eng_id Rot)" upgrade_series_window_size=20)"
```

Expect, from `_run_upgrade_pass` in `engine/search_loop.py`:

- `so` (`upgrade_series_offset`) rises by 3 a cycle for all three, in Random order too, and keeps growing past the series count; `io` (`upgrade_item_offset`) stays 0, since a pass by series keeps no position;
- the series read per cycle go on where the last cycle stopped and wrap at the end: 1 2 3, 4 5 6, 7 8 9, 10 1 2;
- `Rot Sparse` moves on although every pass was empty. A `cycle series` line with more than three numbers means a refresh ran beside the pass; read the next one.

After two more cycles `eng_series Rot engine-small:9100/sonarr | tail -1` names each of the 10 series once. The turns the series take inside a group are step 10's.

## 6. A list that moves while it is read

```bash
rv_form_add 'Shift Sonarr' sonarr http://engine-shift:9100/sonarr search_order=chronological cutoff_enabled=off upgrade_enabled=off batch_size=5 sleep_interval_mins=60
rv_wait "$c" '[Shift Sonarr] cycle complete' 60
id="$(eng_id 'Shift Sonarr')"; m="$(rv_n engine-shift)"
x="$(rv_mcall "$m" GET '/sonarr/api/v3/wanted/missing?page=2&pageSize=250&sortKey=airDateUtc&sortDirection=ascending' | jq -r '.records[0].id')"
eng_plant "$id" episode missing "$x"; eng_plant "$id" episode cutoff 9999001
echo "will slide: $x"; rv_rec engine-6-before eng_cooldowns "$id"
rv_mcall "$m" PUT /__faults__/sonarr '{"faults": [{"kind": "missing", "page": 2, "op": "leave"}]}' > /dev/null
t="$(rv_now)"; echo "disable $(rv_form_toggle "$id") enable $(rv_form_toggle "$id")"
rv_wait "$c" "reconciled cooldowns for instance $id: removed 1 stale" 60 "$t"
rv_mcall "$m" GET /__faults__/sonarr | jq -c '[.fired[] | {op, skipped}]' | tee "$RV_ART/logs/engine-6-fired.txt"
rv_rec engine-6-after eng_cooldowns "$id"
echo "incomplete x$(docker logs --since "$t" "$c" 2>&1 | grep -F "'Shift Sonarr'" | grep -cF 'incomplete; keeping those cooldowns'), started x$(docker logs --since "$t" "$c" 2>&1 | grep -cF "Supervisor: started task for instance 'Shift Sonarr'")"
```

An item leaves the list between two page reads, so the first item of page 2 slides to page 1 unread. The fault fires once, on the Enable's refresh.

Expect, from `read_wanted` in `engine/adapters/_common.py`: `skipped` is `$x`; after the refresh `$x` still has its cooldown and 9999001 is gone, and nothing else changed. 9999001 is the control: the same refresh did delete what it could judge. Without the check for a list that changed between reads, `$x` would be gone too. `incomplete` 0 beside `started` 1: a list that moved joins the `"incomplete; keeping those cooldowns"` warning only after `_CHURN_WARN_AFTER` such refreshes in a row.

## 7. Restart reads: the page cap and one walk per list

Wait for step 5's `engine-5-polls.done` first. Give the capped instance a cooldown inside the cap, one past it and one on no list:

```bash
rv_form_add 'Cap Radarr' radarr http://engine-cap:9100/radarr cutoff_enabled=off upgrade_enabled=off batch_size=5 sleep_interval_mins=60
rv_form_add 'Walk Lidarr' lidarr http://engine-shift:9100/lidarr missing_enabled=off cutoff_enabled=off upgrade_enabled=off sleep_interval_mins=60
rv_wait "$c" '[Cap Radarr] cycle complete' 150
```

```bash
id="$(eng_id 'Cap Radarr')"; m="$(rv_n engine-cap)"
for p in 2 201; do eng_plant "$id" movie missing "$(rv_mcall "$m" GET "/radarr/api/v3/wanted/missing?page=$p&pageSize=250&sortKey=movieMetadata.inCinemas&sortDirection=ascending" | jq -r '.records[0].id')"; done
eng_plant "$id" movie cutoff 9999001
eng_cooldowns "$id" > "$RV_ART/logs/engine-7-cap-before.json"; cat "$RV_ART/logs/engine-7-cap-before.json"
rv_mcall "$(rv_n engine-shift)" GET /__page_log__/lidarr | jq '.entries | length' > "$RV_TMP/engine-7-walk"
rv_mcall "$m" GET /__page_log__/radarr | jq '.entries | length' > "$RV_TMP/engine-7-cap"
docker stop -t 30 "$c" > /dev/null && rv_start "$c"
rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
```

Then wait for the warning and for the second walk of the Lidarr lists (one at the start, one from the refresh loop, which takes the instances one after another):

```bash
rv_wait "$c" 'incomplete; keeping those cooldowns' 60 "$(rv_since "$c")"
walked() { rv_mcall "$(rv_n engine-shift)" GET /__page_log__/lidarr | jq --argjson n "$(cat "$RV_TMP/engine-7-walk")" '[.entries[$n:][] | select(. == ["missing", 1, 250])] | length'; }
end=$(($(date -u +%s) + 80)); while [ "$(walked)" -lt 2 ] && rv_alive "$c" && [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done; echo "walks $(walked)"
```

```bash
id="$(eng_id 'Cap Radarr')"
echo "health $(curl -s -o /dev/null -w '%{http_code}' "$base/api/health"); warnings $(docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -F "'Cap Radarr'" | grep -cF 'incomplete; keeping those cooldowns'), started $(docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -cF 'Supervisor: started task for instance')"
rv_mcall "$(rv_n engine-cap)" GET /__page_log__/radarr | jq -c --argjson n "$(cat "$RV_TMP/engine-7-cap")" '[.entries[$n:][] | select(.[0] == "missing" and .[2] == 250) | .[1]] | {reads: length, highest: max}' | tee "$RV_ART/logs/engine-7-cap-pages.txt"
eng_cooldowns "$id" > "$RV_ART/logs/engine-7-cap-after.json"
jq -cn --slurpfile a "$RV_ART/logs/engine-7-cap-before.json" --slurpfile b "$RV_ART/logs/engine-7-cap-after.json" '{lost: ($a[0] - $b[0])}' | tee "$RV_ART/logs/engine-7-lost.txt"
rv_mcall "$(rv_n engine-shift)" GET /__page_log__/lidarr | jq -c --argjson n "$(cat "$RV_TMP/engine-7-walk")" '.entries[$n:] | map(select(.[2] == 250)) | group_by(.) | map({read: .[0], n: length})' | tee "$RV_ART/logs/engine-7-walk.txt"
```

Expect, from `read_wanted` and `_report_incomplete_lists` (`engine/supervisor.py`):

- health 200; exactly 1 warning for the capped instance since the restart, although two refreshes read its list, beside a positive `started`;
- the highest page read at size 250 is `_RECONCILE_MAX_PAGES`, though the list holds 216;
- `lost` is `[9999001]` and nothing else. That one is the control: the cutoff list was read in full and doesn't hold it. The item on page 201 keeps its cooldown because nobody read its page;
- for the Lidarr instance, whose cycles read no list, each page of each wanted list exactly twice, once per refresh, until the 600 s refresh comes.

## 8. Counts, the budget bar and the sort warning

```bash
rv_form_add 'Count Sonarr' sonarr http://engine-mock:9100/sonarr upgrade_enabled=off batch_size=10 sleep_interval_mins=60
rv_wait "$c" '[Count Sonarr] cycle complete' 120
rv_rec engine-8-counts-before env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/counts.sh" "$base" "$jar" engine-8-before
rv_form_upd "$(eng_id 'Count Sonarr')" cooldown_days=0
rv_rec engine-8-counts-after env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/counts.sh" "$base" "$jar" engine-8-after
```

Expect, from `compute_widget_summary` in `services/widget_metrics.py` and `_cooldown_unlock_at` in `services/metrics.py`: `counts: PASS` twice (the widget's gated and eligible equal the sums over the enabled instances with no active error); for `Count Sonarr`, gated drops by its missing cooldowns and eligible rises by as many. A cooldown past its window counts as Eligible though its row stays. The widget key `counts.sh` generates replaces any active key and stays in `$RV_TMP` at mode 600; never print it.

```bash
eng_budget_add; sleep 21
rv_rec engine-8-budget eng_budget "$(rv_bhost engine 13)"
```

Expect `eng_budget: PASS`: `3 / 10` where the limits add up, `Unlimited` when missing search has no limit or no search that is on has one, `Off` when no search is on. The number is the control that the bar was read. v1.14.0 shows `n / 0` for the last two.

```bash
rv_mcall "$(rv_n engine-sort)" PUT /__rules__ '[{"match": "/sonarr/api/v3/wanted/missing", "rewrite": {"sortKey": "title"}}]' > /dev/null
rv_form_add 'Sort Sonarr' sonarr http://engine-sort:9100/sonarr search_order=chronological upgrade_enabled=off batch_size=1 cutoff_batch_size=1 sleep_interval_mins=60
rv_wait "$c" '[Sort Sonarr] cycle complete' 60; eng_run 'Sort Sonarr'; eng_run 'Sort Sonarr'
{ for l in missing cutoff; do echo "$l x$(docker logs "$c" 2>&1 | grep -F "engine-sort:9100/sonarr/api/v3/wanted/$l" | grep -cF 'came back sorted by')"; done; rv_mcall "$(rv_n engine-sort)" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; } | tee "$RV_ART/logs/engine-8-sort.txt"
rv_mcall "$(rv_n engine-sort)" PUT /__rules__ '[]' > /dev/null
```

Expect, from `_warn_on_sort_mismatch` in `clients/base.py`: 1 WARNING `"came back sorted by"` for the missing list although three cycles read it (`hits` 3 or more), 0 for the cutoff list, which the rule leaves alone. The warning comes once per client class, base URL and list for the life of the process.

## 9. Grouped searches, an import, and the close

```bash
rv_rec engine-9-grouped eng_grouped
rv_rec engine-9-import eng_import
```

Expect:

- `eng_grouped: PASS`: with missing and cutoff search both by season, artist or author, the cutoff pass skips what the missing pass has just searched (`met_and_skipped`), nothing goes out twice, the cooldowns outlive a refresh that deletes the planted one, and the next cycle searches others;
- `eng_import: PASS`: a movie searched as missing and then imported keeps its date, now as an upgrade cooldown, and the next upgrade pass skips it with `on upgrade cooldown (90d)` and searches another. v1.14.0 drops the cooldown and searches it again.

```bash
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" engine; L="$RV_ART/logs/engine.log"
echo "starts x$(grep -cF 'Application startup complete' "$L"), Traceback x$(grep -c Traceback "$L")"; rv_pair_errors . "$L"
eng_totals "$L"
awk '!d && sub(/cycle complete: [0-9]+/, "cycle complete: 99") {d = 1} {print}' "$L" > "$RV_TMP/engine-bad.log"; eng_totals "$RV_TMP/engine-bad.log" || echo "the control differs, as it must"
for m in engine-mock engine-tags engine-small engine-sparse engine-shift engine-cap engine-sort; do docker logs "$(rv_n "$m")" > "$RV_ART/logs/engine-$m.log" 2>&1; done
```

Expect: exit 0, 2 starts, 0 `Traceback`; the only ERROR lines are step 3's two; `differs 0` and no pass that ends after the total. A cycle that a stop or a refused tag list cut off has a start and no total.

## 10. How long a series waits for its first upgrade search

Coverage says that every series is reached some day, not when. So this step measures the hour of each series' first upgrade search in the engine of both images, without a server, over simulated weeks:

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/engine-turns.sh" > /dev/null 2>&1; echo "rc=$?" > "$RV_ART/logs/engine-turns/rc"      # with run_in_background
```

Read `$RV_ART/logs/engine-turns/verdicts.txt` once `rc` is there. The cases: groups that divide the library and groups that don't, series of 1 to 120 episodes, several seasons a series searched by season, batches of 1, 2 and 5, a series that airs while the others wait, a tag filter that rules out 45 of 50 series, Whisparr v2, and a start from a database the previous release worked on.

Expect `rc=0`:

- in Chronological order every series has its first search within 1.5 times its fair share, which is the number of series over the searches an hour; a batch above 1 goes to as many series as it has searches;
- in Random order the median wait is at most 1.5 times the previous release's;
- the case `control` on v1.14.0 FAILs, with 18 of 20 series over the limit. Without that image the result is INCONCLUSIVE.

Compare each case's `later than there` with the row's claim: a series that waits a little longer so that others wait much less is a trade, and the changelog must not promise more than the table shows.

Then the control that those numbers hold in a running container, about 2 minutes, on offset 13 after step 9's stop:

```bash
rv_rec engine-10-live env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/engine-live-turns.sh"      # with run_in_background
```

Expect `engine-live-turns: PASS, 17 of 17 series searched first at the expected hour`.

Containers, mocks and the networks stay until cleanup.

## Evidence to save

`$RV_ART/evidence/engine.md` with one row per expectation above, and in `$RV_ART/logs/` the `engine-<step>-*` files the commands write, `counts-engine-8-*`, `engine-turns/` with its verdicts, `engine-live-turns*`, `engine.log` (default level, so `rv_logs` saves it) and the mock logs.

## Known limits

- The mock ignores `monitored` and never completes a search on its own; step 9's import is a fault that moves one item between its lists.
- No clock control in a running server: cooldown expiry is shown by setting Cooldown to 0 (step 8), retention purges are not exercised, and step 10 moves the clock in one process.
- Step 10's libraries don't change size. A new series changes the groups, and a library that grows while it is worked through is untested.
- An item past the page cap that leaves the list keeps its cooldown by design; no fixture reaches that case.
- The refreshes a moving list needs before it joins the warning take about an hour; they stay with the reconcile probe and its tests, and so does a Readarr cutoff list that reorders tied rows (`tie_split`).
- DEBUG-only lines (a list that shifted between page reads, an offset write skipped) are out of reach at the default level; a debug-level container here would join debug-level's count.
- One mock version per app; real *arr builds are real-sonarr's and the integrations scenario's.
