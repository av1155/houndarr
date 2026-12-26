# Edits during a running cycle

| Field | Value |
|---|---|
| Id | `midcycle` |
| Runs | when `select.sh "$RV_RANGE"` prints `midcycle` on its `FULL:` line (the `full:midcycle` globs in `scripts/triggers.tsv`: `engine/search_loop.py`, `engine/supervisor.py`, `repositories/instances.py`, `services/instance_submit.py`, `routes/settings/instances.py`), or when the matrix gives it a row about offsets or saves during a cycle |
| Inputs from other scenarios | none. It hands its container's name to [debug-level](debug-level.md), which counts its log |
| Port offsets | 14: curl uses `$(rv_url 14)`; Python Playwright opens `$(rv_bhost race 14)` (host label `race`) |
| Network and mocks | `$(rv_n race-net)`, with `$(rv_n race-mock)` (alias `race-mock`, `--items 2000 --seed 42`: about 1,000 missing Sonarr episodes, 20 pages of the 50 rows a batch of 20 reads) |
| Volumes and fixtures | `$(rv_n race)`, new; the race fixture from `scripts/cycle-fixture.sh` |
| Locks | none: Python Playwright runs headless |
| Time | about 35 minutes: setup 3, two cycles 3, each of the three actions 3 to 4 with its fixture save, the stale cycle 4, the double Run now 3. 1.14.0 run: 35 minutes, 26 of them container time and 15 of those in 12 cycles of 69 to 80 s |
| Stop conditions | the container exits, restarts or never logs `Application startup complete`; a `Traceback` count above 0 (counted only: this log is at debug level) |
| Bullet rows | the offsets a cycle writes and the guard on those writes; what an Edit save, Admin > Reset settings and Upgrade off do to a cycle already running; Run now queueing, de-duplication and waiting behind a scheduled cycle |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout; `id`, the fixture instance, is empty until step 0 saves it):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh midcycle || exit 1; c="$(rv_n race)"; base="$(rv_url 14)"; jar="$(rv_jar race)"; bbase="$(rv_bhost race 14)"; id="$(cat "$RV_TMP/race-id" 2> /dev/null)"; . "$RV_BIN/form.sh" "$c" "$base" "$jar";
```

Each block below is one Bash call. Every wait has a cap and ends early when the container stops (`rv_wait` in the shell, `Race.wait_count` in the scripts), so a shell block stays under 5 minutes and a script's caps add up to under 9; a step that needs several cycles repeats its call instead of looping inside one.

The container runs at `HOUNDARR_LOG_LEVEL=debug`, because the line that shows a cycle's offset write was refused, `"not written: the instance changed during the cycle"`, is DEBUG. A debug-level log can repeat the values Houndarr writes to its database, so read it only by count (`rv_count`, `grep -c`); `midcycle.py` and `stale-cycle.py` count lines and store none, and `rv_logs` refuses this container. debug-level counts its statement lines at the end of the run, so leave the container in place until cleanup.

What the fixture has to be, from the 1.14.0 run's corrections: Cooldown 1 day (at 0 every item stays eligible and the walk never leaves page 1); Upgrade Hourly Cap 0, no cap (a cap of 5 is spent in minutes and the upgrade pass, whose end marks the cycle's end, stops searching); Batch Size 20 at 3 s a search, so a cycle runs long enough to act inside it (69 to 80 s in 1.14.0); Sleep 60, so only Run now starts a cycle after the first. Two Run nows in a row give one cycle (a Run now joins one already queued or running), so let each cycle finish before the next.

## 0. Start

```bash
net="$(rv_n race-net)"
rv_net "$net" || exit 1
rv_mock "$(rv_n race-mock)" "$net" race-mock --items 2000 --seed 42 > /dev/null || exit 1
rv_vol "$c" || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 14):8877" -e TZ=UTC -e HOUNDARR_LOG_LEVEL=debug -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 120 || exit 1
rv_wait "$(rv_n race-mock)" 'Application startup complete' 60 || exit 1
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/cycle-fixture.sh" add "$c" "$base" "$jar" Sonarr http://race-mock:9100/sonarr
rv_q "$c" "SELECT id FROM instances WHERE name = 'Sonarr'" | jq -r '.[0].id' > "$RV_TMP/race-id"; echo "fixture id $(cat "$RV_TMP/race-id")"
```

Expect: setup 303, login 303, the add 200 and one fixture row (Chronological, Batch 20, Cooldown 1, Sleep 60, Upgrade cap 0); the fixture id prints, and the prefix reads it from now on.

## 1. Move the missing offset past page 1

The first cycle starts 10 s after the add. A Chronological pass leaves a page only once it has used every row on it, and a batch of 20 reads pages of 50 (`_missing_page_size` in `engine/search_loop.py`), so the offset moves on the third cycle or so. Run cycles one at a time, each to the end of its upgrade pass, until it does. First wait for the scheduled first cycle:

```bash
rv_wait "$c" '[Sonarr] upgrade pass complete' 240
rv_form_inst
```

Then run one more cycle per call, repeating the call while `mpo` is 1, at most three times:

```bash
mpo="$(rv_q "$c" "SELECT missing_page_offset n FROM instances WHERE id = $id" | jq -r '.[0].n')"; echo "mpo before: $mpo"
if [ "$mpo" -le 1 ]; then t="$(rv_now)"; echo "run now $(rv_form_run "$id")"; rv_wait "$c" '[Sonarr] upgrade pass complete' 240 "$t"; fi
rv_form_inst
```

`rv_wait` with a start time reads only the log since the Run now, so a long debug-level log is not read again on every poll, and it ends at once when the container stops.

Expect: `rv_wait` sees the line each time; `mpo` (`missing_page_offset`) above 1 within four cycles, and `so` (`upgrade_series_offset`) above 0. Never click Run now while a cycle runs here: the click joins that cycle.

## 2. Admin reset while a cycle runs

```bash
uv run --frozen --group e2e python "$RV_BIN/midcycle.py" reset reset "$c" "$bbase" "$id"
jq -c '.[] | {t, event, offsets, counts, row, outcome}' "$RV_ART/logs/midcycle-reset.json"
grep -n -A 45 'def _policy_defaults' "$RV_WT/src/houndarr/services/admin.py" | grep -E 'offset|_enabled|search_order'
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/cycle-fixture.sh" set "$c" "$base" "$jar" "$id"
```

Expect, from `_policy_defaults` and `reset_all_instance_policy` in `services/admin.py` and `update_instance_offset` with `_OFFSET_UPDATE_SQL` in `repositories/instances.py`:

- `midcycle.py` exits 0 and `reset_status` is 200;
- the reset landed inside the cycle: `counts.upgrade_end` in the `action done` note still equals its value in `before run now` (the notes' times prove nothing here, since the script writes `first searched row`, `action done` and `cycle end` in that order whatever the cycle did). Otherwise INCONCLUSIVE: put the fixture back and rerun;
- the `final` offsets equal the values `_policy_defaults` sets, although the cycle that was running had advanced them on its own copy of the row: each offset write needs the row to still hold the cycle's start value and the mode that advances it, and the reset changed both;
- the `not_written` count in `final` is above the one in `before run now`.

The fixture save at the end puts back what the reset changed (it is an Edit save, so the missing offset goes back to 1).

## 3. An Edit save while a cycle runs

An Edit save writes page 1 back, and a row that holds the cycle's start value again cannot be told from an unchanged one, so the cycle must start past page 1. The fixture save reset the offset to 1; repeat step 1's one-cycle call until `mpo` is above 1 (the rows already on cooldown let it move sooner), then:

```bash
uv run --frozen --group e2e python "$RV_BIN/midcycle.py" save save "$c" "$bbase" "$id"
jq -c '.[] | {t, event, offsets, counts, row, outcome}' "$RV_ART/logs/midcycle-save.json"
```

Expect: `m` in `offsets at the first searched row` above 1 (the precondition; when it is 1 the row is INCONCLUSIVE: rerun after another cycle); `test_status` 200 and `save_status` 200; `m` in `final` is 1; the `not_written` count rose. Without the guard the cycle would have written its next page over the save's page 1.

## 4. Upgrade off while a cycle runs

Needs `s` above 0 at the start (with the fixture's upgrade cap off it rises every cycle by the series window; a Sonarr cycle never moves `i`, the position the apps without a series window keep). If it is 0, run one cycle to its end the way step 1's one-cycle call does (without its `mpo` test), then:

```bash
uv run --frozen --group e2e python "$RV_BIN/midcycle.py" upgrade-off upgrade-off "$c" "$bbase" "$id"
jq -c '.[] | {t, event, offsets, counts, row, outcome}' "$RV_ART/logs/midcycle-upgrade-off.json"
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/cycle-fixture.sh" set "$c" "$base" "$jar" "$id" 1 on 0
```

Expect, from `submit_update` in `services/instance_submit.py` (saving Upgrade off resets both upgrade offsets to 0) and `_OFFSET_UPDATE_SQL` (an upgrade offset write needs `upgrade_enabled <> 0`): `upgrade_box_checked` false; `save_status` 200; `final` has `upgrade_enabled` 0, `i` 0 and `s` 0, though the cycle that was running finished its upgrade pass on its own copy of the row; the `not_written` count rose.

## 5. A Run now that waits behind a scheduled cycle

`stale-cycle.py` disables and enables the instance, so a new scheduled loop starts after its 10 s grace, and clicks Run now once that cycle's first searched row exists. The Run now reads the instance at once and then waits for the instance's lock, so it starts from offsets the scheduled cycle has since moved:

```bash
uv run --frozen --group e2e python "$RV_BIN/stale-cycle.py" stale "$c" "$bbase" "$id"
jq -c '.[] | {t, event, offsets, counts, row, rows, items}' "$RV_ART/logs/stale-cycle-stale.json"
```

Expect, from `trigger_run_now`, `_run_manual_once` and `_run_search_cycle` in `engine/supervisor.py` and the offset guard:

- exit 0; the toggles answer 200 with labels Disable then Enable; Run now 202;
- `cycles in search_log` lists a `scheduled` cycle, then a `run_now` cycle whose first row comes after the scheduled one's last;
- `decreases` is empty: no offset is lower at any snapshot than at the one before (before, scheduled start, scheduled end, manual start, manual end);
- the `not_written` count rose: the manual cycle's writes found the values the scheduled cycle had stored and were refused.

## 6. Two Run nows in a row (optional)

```bash
uv run --frozen --group e2e python "$RV_BIN/midcycle.py" double-run double "$c" "$bbase" "$id"
jq -c '.[] | {t, event, status, count, counts}' "$RV_ART/logs/midcycle-double.json"
```

Expect: both clicks answer 202, and `another cycle started within 20 s` has a null count: the second Run now joined the first (`trigger_run_now` returns `accepted` without a new task while one is queued or running).

## 7. Close

```bash
rv_count "$c" 'Traceback'
rv_count "$c" 'Application startup complete'
docker stop -t 30 "$c" > /dev/null
rv_exit "$c"
docker logs "$(rv_n race-mock)" > "$RV_ART/logs/midcycle-race-mock.log" 2>&1
```

Expect: 0 `Traceback` lines beside 1 startup line; the stop exits 0. Leave the container for debug-level's count and cleanup; never save its log.

## Evidence to save

`$RV_ART/evidence/midcycle.md` with one row per expectation, citing `$RV_ART/logs/midcycle-reset.json`, `midcycle-save.json`, `midcycle-upgrade-off.json`, `stale-cycle-stale.json`, `midcycle-double.json` (times, statuses, offsets and line counts only), the screenshots `$RV_ART/shots/midcycle-*.png` and `stale-cycle-*.png`, `rv_form_inst` reads saved with `rv_rec`, and the mock's log. Never a line of the container's log.

## Known limits

- Every action lands in the missing pass, since the scripts act at a cycle's first searched row; holding a cycle at an exact point between two offset writes needs a test-only hook. The race tests cover the cutoff and upgrade timings in seconds; cite their ids from the ledger.
- Run now joins a run already queued, so no cycle waits behind two others; an offset moving back across two queued cycles stays with the tests.
- Timing rides on polling the database through `docker exec` (about 0.1 s a query); in 1.14.0 the scripts acted 0.7 to 1.2 s after a cycle's first searched row.
- The mock never completes a search, so a cycle's batch is never cut short by an import.
