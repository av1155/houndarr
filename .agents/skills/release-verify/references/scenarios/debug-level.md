# Debug-level statement values

| Field | Value |
|---|---|
| Id | `debug-level` |
| Runs | every full run |
| Inputs from other scenarios | every container the run started at `HOUNDARR_LOG_LEVEL=debug` (midcycle's `$(rv_n race)`, and any other), found through `created.txt`. Step 4 counts them once the scenarios that start them have ended; while lanes still run, it counts what exists and the main session runs it again before cleanup |
| Port offsets | 15: `debug-values.sh 15` binds `$(rv_url 15)` (without the argument it takes the quick tier's offset 2, which full-tier W-verify repros may hold). No browser |
| Network and mocks | `debug-values.sh`'s own `$(rv_n dbg-net-<HHMMSS>)`, with `$(rv_n dbg-mock-<HHMMSS>)` (alias `dbg-mock`, `--items 200 --seed 42`) |
| Volumes and fixtures | `debug-values.sh`'s own `$(rv_n dbg-<HHMMSS>)`, new; no fixture |
| Locks | none |
| Time | about 3 minutes: the image check under 0.5, `debug-values.sh` about 1.5, a few seconds per counted container. Not timed alone in 1.14.0, where the quick tier's debug-values check is the closest measure |
| Stop conditions | once #961 is closed, any statement-value line in any counted container (stored values in a log); a debug-level container that does not start |
| Bullet rows | log levels and logger setup (`log_redaction.py`, `__main__.py`, `config.py`); what a debug-level log holds; a dependency bump that changes a library's debug logging (aiosqlite); #961's fix when it ships |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh debug-level || exit 1;`, which every Bash call needs.

At `HOUNDARR_LOG_LEVEL=debug`, aiosqlite logged every statement with its parameter values until #961's fix held its logger at INFO, so a debug log repeated the values Houndarr writes to its database; this scenario guards against that coming back. This scenario counts those lines and never reads them: every count comes from `grep -c` straight on `docker logs <c> 2>&1`, and no debug-level log is printed, saved or attached anywhere (`rv_logs` refuses one). The statement form is aiosqlite's `executing functools.partial(<built-in method execute of sqlite3.Connection object at 0x...>, '<SQL>', (<values>))`, matched by its prefix `executing functools.partial(`; the control is the count of the log's other `DEBUG:` lines, which shows the container logs at debug level, so a 0 cannot come from a container that never wrote DEBUG lines. The statement count cannot be its own control, because the fix silences that logger while Houndarr's own DEBUG lines stay. `debug-values-count.sh` also counts `DEBUG:` lines carrying SQL statement text in any wording, which still catches a leak if a driver release changes the prefix.

## 1. Is #961 open?

```bash
gh issue view 961 -R av1155/houndarr --json state --jq .state
```

The answer decides how a nonzero count reads in step 3 and 4.

## 2. The statement form still exists in the image

```bash
docker run --rm --entrypoint python "$RV_IMAGE" -c 'import inspect, aiosqlite, aiosqlite.core as m; print(aiosqlite.__version__, inspect.getsource(m).count("executing %s"))'
```

Expect: the aiosqlite version and a count of at least 1, so the pattern the counter uses is one aiosqlite can still write. At 0, aiosqlite changed its logging: find the new statement form in its source (through `docker run --rm --entrypoint python "$RV_IMAGE" -c ...`) and confirm a count on the previous tag's image before trusting any 0 below; record the row INCONCLUSIVE until then.

## 3. A fresh container at debug level

```bash
lsof -nP -iTCP:"$(rv_port 15)" -sTCP:LISTEN
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/debug-values.sh" 15
```

It boots `RV_IMAGE` at `HOUNDARR_LOG_LEVEL=debug` on a new volume, runs setup, logs in, changes the password, logs in with the new one, adds a Sonarr on its own mock and edits it, then counts through `debug-values-count.sh`.

Expect: `lsof` prints nothing; setup 303, both logins 303 (the second with the new password, which shows the change took), the password change, the add and the edit 200 (from `routes/settings/account.py` and `routes/settings/instances.py`); `stored batch_size after the edit: 6` (the edit saved, so its statements ran); then `statement-value lines: 0`, a nonzero control and `debug-values: PASS`.

## 4. Every other debug-level container the run used

```bash
awk '$1 == "container" {print $2}' "$RV_CREATED" | while read -r ctr; do
  rv_is_debug "$ctr" || continue
  echo "== $ctr ($(rv_exit "$ctr"))"
  bash "$RV_BIN/debug-values-count.sh" "$ctr"
done
```

`created.txt` lists only what this run made, so no other session's container is read. A container must still exist to be counted: run this before cleanup.

Expect, for each container: `statement-value lines: 0` beside a nonzero control, and `debug-values: PASS`. An `INCONCLUSIVE` (control 0) means the container logged no DEBUG line: check its environment with `rv_is_debug` and its state with `rv_exit` before reading anything into it.

How a nonzero statement count reads, here and in step 3:

- #961 open (step 1 printed `OPEN`): record the row KNOWN #961, with the counts and the container names; the open issue holds the bump, so the verdict is NO-GO while it stays open, and the row becomes FAIL once the issue is closed.
- #961 closed: FAIL, and a P0 stop. Stored values reached a log again after the fix; raise it at once with the counts, the image id and the container names, never with a line of the log.

## 5. No debug-level log was saved

```bash
pat="functools.partial""(<"
echo "control: this scenario file x$(grep -rlF "$pat" "$RV_SKILL/references/scenarios/debug-level.md" | wc -l | tr -d ' ')"
echo "files searched x$(find "$RV_ART" "$RV_TMP" -type f | wc -l | tr -d ' ')"
grep -rlF "$pat" "$RV_ART" "$RV_TMP" | head -20
echo "files holding a statement line x$(grep -rlF "$pat" "$RV_ART" "$RV_TMP" | wc -l | tr -d ' ')"
```

The pattern is joined from two quoted halves, so this command line, saved by `rv_rec` or pasted into evidence, cannot match itself.

Expect: the control prints 1 (this file holds the statement form in its prose above, so the pattern and `grep -rlF` can match), a positive number of files searched, no path listed and 0 files holding an aiosqlite statement line. Any match means a debug-level log, or part of one, was written to disk during the run: return NEEDS_USER with the file paths only (`grep -rlF` prints paths, never content), so the main session decides what to delete.

## Evidence to save

`$RV_ART/evidence/debug-level.md` with the #961 state, the aiosqlite version and pattern count, `debug-values.sh`'s output lines, and for each counted container its name, its state and the two counts. Save these command outputs with `rv_rec` (they hold counts only). Never a line of a debug-level log, in the evidence or anywhere else.

## Known limits

- The counter matches aiosqlite's statement form and any `DEBUG:` line carrying SQL statement text (`INSERT INTO`, `UPDATE ... SET`, `DELETE FROM`, `SELECT ... FROM`). A library that logs stored values without the statement around them would not show in either count; step 2 and a review of the release's dependency bumps cover only aiosqlite.
- Counting cannot say which values a statement line held, and reading them is ruled out. The check shows the statement form is absent; a value written to the log some other way would pass it.
- A container removed before step 4 runs can no longer be counted; record it as NOT RUN for that container.
