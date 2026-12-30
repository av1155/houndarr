# Edits during a running cycle

| Field | Value |
|---|---|
| Id | `midcycle` |
| Runs | when `select.sh "$RV_RANGE"` prints `midcycle` on its `FULL:` line (the `full:midcycle` globs in `scripts/triggers.tsv`), or when the matrix gives it a row about offsets, saves during a cycle or what a reset does to the cooldowns |
| Inputs from other scenarios | none; v1.14.0's image for step 4's control. It hands its container's name to [debug-level](debug-level.md), which counts its log |
| Port offsets | 14: curl uses `$(rv_url 14)`; Python Playwright opens `$(rv_bhost race 14)` (host label `race`). Step 4's containers use it after step 3 stopped the first one |
| Network and mocks | `$(rv_n race-net)`, with `$(rv_n race-mock)` (alias `race-mock`, `--items 2000 --seed 42`: about 1,000 missing Sonarr episodes, 20 pages of the 50 rows a batch of 20 reads); step 4 adds a small mock per container |
| Volumes and fixtures | `$(rv_n race)`, new, with a Sonarr made for this (`scripts/midcycle.sh`), and a Radarr for one step; `$(rv_n cd-<label>)` for step 4 |
| Locks | none: Python Playwright runs headless |
| Time | about 20 minutes, most of it cycles of 60 to 80 s |
| Stop conditions | a container exits, restarts or never logs `Application startup complete`; a `Traceback` count above 0 (counted only: this log is at debug level) |
| Bullet rows | the offsets a cycle writes and the guard on those writes; what an Edit save, Admin > Reset settings and Upgrade off do to a cycle already running; Run now queueing, de-duplication and waiting behind a scheduled cycle; which cooldowns survive a reset or Upgrade off |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh midcycle || exit 1; export RV_AGENT_ID="$RV_AGENT";`, which every Bash call needs.

The container runs at `HOUNDARR_LOG_LEVEL=debug`, because the line that shows a cycle's offset write was refused, `"not written: the instance changed during the cycle"`, is DEBUG. A debug-level log can repeat the values Houndarr writes to its database, so read it only by count (`rv_count`, `grep -c`); the scripts count lines and store none, and `rv_logs` refuses this container. debug-level counts its statement lines at the end of the run, so leave the container in place until cleanup.

Never click Run now while a cycle of the same instance runs, except where a step does it: during another Run now's cycle the click joins it, and during a scheduled one it starts a cycle of its own that waits.

## Steps

### 1. Start

```bash
bash "$RV_BIN/midcycle.sh" start
```

Expect: setup 303, login 303, the add 200 and one fixture row: Chronological (`ord`), Batch 20 (`b`), Cooldown 1 (`cd`), Sleep 60 (`sl`), both page offsets 1.

### 2. One change at a time against a running cycle

Run all seven in one background call. Each one makes sure its own precondition holds, acts within about 1.5 s of a cycle's first searched row, waits for the cycle's end, prints a line per check and puts the fixture back:

```bash
for k in reset save upgrade-off upgrade-off-radarr stale lap double-run; do
  rv_stopped && break
  bash "$RV_BIN/midcycle.sh" "$k" > /dev/null
done
```

A command's output is `$RV_ART/logs/midcycle-<command>.txt`, which appears when it has ended; wait for the last one in calls of 150 s at most, then read all seven:

```bash
for k in reset save upgrade-off upgrade-off-radarr stale lap double-run; do grep -E '^(PASS|FAIL|midcycle|exit)' "$RV_ART/logs/midcycle-$k.txt"; done
```

Expect `midcycle <command>: PASS` and `exit 0` seven times. INCONCLUSIVE (exit 3) means the change met no cycle that could show the guard, and the line says why: run that command again on its own.

What each one does, and why its result is right, from `update_instance_offset` with `_OFFSET_UPDATE_SQL` in `repositories/instances.py`: every offset write needs the row to hold the value the cycle started from, with the search that moves it still on.

| Command | The change | What has to hold | Refused writes: missing page, cutoff page, upgrade item, upgrade series |
|---|---|---|---|
| `reset` | Admin > Reset settings, confirmed in the page | the offsets stay at the reset's 1, 1, 0, 0 (`_policy_defaults` in `services/admin.py`), though the running cycle had moved on | 1, 1, 0, 1 (a cutoff 0 is INCONCLUSIVE: that page did not move in this cycle) |
| `save` | Edit, Test Connection, Save with nothing changed, in a cycle that began past page 1 | the save's page 1 stays; without the guard the cycle would write its next page over it | 1, any, 0, 0 |
| `upgrade-off` | the same with Upgrade unticked | both upgrade offsets stay 0 with Upgrade off, though the cycle finishes its upgrade search | any, any, 0, 1 |
| `upgrade-off-radarr` | the same on a Radarr, after a first cycle that nothing met and that left the item offset above 0 (the control that the write lands) | the same; a Sonarr cycle never writes the item offset, so only this one reaches its guard | any, 0, 1, 0 |
| `stale` | Disable, Enable, and Run now during the scheduled cycle that follows | a `scheduled` cycle, then a `run_now` cycle that begins after it, from the offsets it read at the click | 1, any, 0, 1 |
| `lap` | the same at Cooldown 0 and Batch 5, where the scheduled cycle moves from page 1 to 2 | the page reads 1, 2 and still 2, and the waiting cycle searched the head of page 1 again, so it ended there and would have written 1 over 2 | 1, 0, 0, 1 |
| `double-run` | Run now twice, the second during the first one's cycle | both 202 and one cycle: `trigger_run_now` joins a Run now that is queued or running | 0, 0, 0, 0 |

The refused writes are the check: each change is refused in other columns, so a guard that is missing, or one that refuses too much, shows.

### 3. Stop

```bash
bash "$RV_BIN/midcycle.sh" finish
```

Expect: no refused form so far, then one with `batch_size=abc` answers 422 and counts 1, the control for the 0 (setup and login are no htmx forms; their 303 stands for them); 0 `Traceback` beside 1 startup line; the stop exits 0. Never save this container's log.

### 4. What a reset leaves of the cooldowns

```bash
bash "$RV_BIN/reset-cooldowns.sh" release
```

A Sonarr that searches by season in all three searches runs one cycle, Admin > Reset settings follows, and then the refresh that deletes cooldowns. The refresh comes every 10 minutes, at every start and when an instance is enabled, so a read right after the reset shows nothing. Expect `reset-cooldowns release: PASS`, from `reconcile_cooldowns` in `services/cooldown_reconcile.py`:

- right after the reset every cooldown is there;
- after the refresh the season cooldowns of missing and cutoff search are gone, since the reset puts the search modes back and a cooldown on a season counts only while searches work that way (`website/docs/guides/admin-actions.md` says so);
- the upgrade cooldowns stay although the reset turned upgrade search off, all but the planted one, whose episode is on the missing list. That one is the control: the same refresh did delete it;
- with upgrade search on again, none of those seasons is searched a second time, while others are.

Saving an instance with Upgrade off goes the same way, except that the modes stay: there an upgrade cooldown goes when its season, artist or author is on the missing or cutoff list. The control on a build that forgets the upgrade cooldowns is v1.14.0, when its image is local:

```bash
bash "$RV_BIN/reset-cooldowns.sh" v1140 ghcr.io/av1155/houndarr:v1.14.0
```

Expect FAIL on `upgrade cooldowns` and `no season searched twice`, and PASS on the rest.

## Evidence to save

`$RV_ART/evidence/midcycle.md` with one row per command and per check of step 4, citing `$RV_ART/logs/midcycle-*.txt` (the verdicts and exit codes), `midcycle-*.json` and `stale-cycle-*.json` (times, statuses, offsets and line counts only), `reset-cooldowns-*.txt`, the screenshots `$RV_ART/shots/midcycle-*.png` and `stale-cycle-*.png`, and the mock's log. Never a line of the debug-level container's log.

## Known limits

- Every change lands in the missing search, since the scripts act at a cycle's first searched row. A reset between two offset writes is covered by `tests/test_engine/test_offset_persist_race.py`; a save or Upgrade off between two of them is read in the code only.
- Run now joins a run already queued, so no cycle waits behind two others; an offset moving back across two queued cycles stays with the tests.
- Timing rides on polling the database through `docker exec` (about 0.1 s a query). On a machine whose load is above 30 an action can come late; the judge then says INCONCLUSIVE.
- The mock never completes a search, so a cycle's batch is never cut short by an import. Its series have one season each, so step 4 shows whole seasons kept or gone and never a season on two lists at once.
