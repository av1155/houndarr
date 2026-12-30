# Quick tier

Before merging a PR that touches risky paths. Run it from a detached worktree at the PR's head, after [setup.md](setup.md) steps 1 to 5 (the image only when a container check fires). Budget: about 15 minutes when every trigger fires, with the gates and the browser suite running beside the container checks; lock waits and a first fixture build come on top.

Every command below is a script call, `bash ~/houndarr-verify/<run>/bin/<script>`, with no prefix: each script loads the run's `rv.sh` itself, so the tier runs in a session isolated in a worktree too. Each script prints one line per rule and ends with `<check>: PASS|FAIL|...`; record that line, the decisive values and the evidence paths in the evidence log.

## 1. Pick the checks

```bash
bash ~/houndarr-verify/<run>/bin/select.sh
```

With no argument it diffs `RV_RANGE` from `run.env` (`origin/main...<RV_SHA>` for a PR) in the run's worktree. It prints which checks the diff fires (`fires`) and which it does not (`quiet`), then `QUICK:`, `FULL:` and `TESTS:` lines. Run every check on the `QUICK:` line, in the order below. A check the diff does not fire is NOT RUN with the reason "not triggered". `FULL:` names the full-tier scenarios these paths call for before a bump, and the five setup scenarios always; the quick tier does not run them, with one exception: when it names `phone` and the diff changes focus, scrolling, a dialog or a field, also run the steps [scenarios/phone.md](scenarios/phone.md) names for this tier (about 10 minutes per iOS version), after the gates and the browser suite have ended: a phone that starts keeps the Mac busy. No test browser has an on-screen keyboard, so a fix can pass in all three and still fail on an iPhone.

## 2. Run them

Build the image first, in the foreground. Pytest and the probes write `__pycache__` folders into the worktree, and the repo's `.dockerignore` excludes them only at the build context's root, so a build that runs after them copies host bytecode into the image. Setup step 4's build is that build when no test or probe has run in the worktree since (step 2's `uv sync` leaves only a root `__pycache__`, which is excluded): record its id as the `image` row and do not build again. Then start the two long, independent checks, each with `run_in_background`, and run the container checks one after another in the foreground. Read the background output files when the foreground work is done.

| Order | Check (`QUICK:` name) | Command | Cost (min) |
|---|---|---|---|
| 1 | `image` | setup step 4's build, else `bash ~/houndarr-verify/<run>/bin/image-build.sh` | 0.5 to 3 |
| background | `just-check` and probes | `bash ~/houndarr-verify/<run>/bin/gates.sh [reconcile] [upgrade] [http]`, naming the probes `probe-reconcile`, `probe-upgrade`, `probe-http` fired | 1 to 3 |
| background | `browser-chromium` | `bash ~/houndarr-verify/<run>/bin/browser-suite.sh chromium` | 5 to 6 |
| 2 | `touched-tests` | `bash ~/houndarr-verify/<run>/bin/touched-tests.sh` | under 1 |
| 3 | `fresh-boot` | `bash ~/houndarr-verify/<run>/bin/fresh-boot.sh` | under 1 |
| 4 | `upgrade-dry` | `bash ~/houndarr-verify/<run>/bin/upgrade-dry.sh predict`, write the predictions, then `bash ~/houndarr-verify/<run>/bin/upgrade-dry.sh run` | under 1 |
| 5 | `exit-codes` | `bash ~/houndarr-verify/<run>/bin/exit-codes.sh` | under 1 |
| 6 | `masking` | `bash ~/houndarr-verify/<run>/bin/masking.sh` | 1 |
| 7 | `debug-values` | `bash ~/houndarr-verify/<run>/bin/debug-values.sh` | under 1 |
| 8 | `page-cache` | `bash ~/houndarr-verify/<run>/bin/page-cache.sh` | 1 |
| 9 | `whatsnew-render` | `bash ~/houndarr-verify/<run>/bin/whatsnew-render.sh` | under 1 |
| 10 | `chart` | `bash ~/houndarr-verify/<run>/bin/chart-check.sh` | under 1 |

`upgrade-dry` and the exit-3 case of `exit-codes` need the previous tag's fixture; build it first if `~/houndarr-fixtures/<RV_PREV_TAG>-lived.json` is missing ([setup.md](setup.md), Fixtures), and record that time apart from the check's. If the browser suite reports the lock held (exit 5), go on with the rest and retry it every few minutes; after 30 minutes return NEEDS_USER. `browser-suite.sh` releases its lock on any exit and a failed `fixture-build.sh start` releases its own; a lock this run still holds after a call died is released with `RV_AGENT_ID=<id that took it> bash ~/houndarr-verify/<run>/bin/unlock.sh <lock>`, which needs no prefix ([setup.md](setup.md), Locks).

## 3. Pass rules

A row is KNOWN #<n> only by [SKILL.md](../SKILL.md)'s rule. It counts toward GO WITH NOTES, never GO, and needs no merge-base run.

`just-check` (gates.sh): the four `just` gates and pytest pass. Every `SKIPPED` line has a reason that holds for this machine (for example a tool not on PATH); a skip that is not explained fails. The pytest summary line and the junit totals go in the log.

`probe-reconcile`, `probe-upgrade`, `probe-http` (gates.sh; rerun one with `bash ~/houndarr-verify/<run>/bin/probe.sh <name>`, which keeps each sample's log): the reconcile probe matches the post-fix model its docstring states in every trial (`post-fix model: N/N`). In the upgrade-coverage probe, Radarr chronological covers 60 of 60 and Sonarr chronological touches the count the verify-algorithms skill documents (150 of 150); Radarr random is informational. Sonarr random is unseeded and varies between runs (132 to 139 of 150 across runs on main, around that skill's 91% theoretical coverage), so it passes at 128 of 150 or more (85%, that skill's empirical floor); below that, rerun it twice with `probe.sh upgrade`, and if a rerun stays below, run it on the merge base too (on main, record an observation). The HTTP-boundary probe reports `ok` for every app in both modes (apps x 2 lines, item-level-only apps excepted). When the diff edits a probe itself (`tests/mock_arr/probe_*.py`) or a figure the verify-algorithms skill documents, the fixed figures no longer apply: run the probe on the merge base too and compare the two outputs. On main or a tag range, judge by the figures.

`touched-tests`: the changed test files ran by path with a JUnit report; junit tests > 0 and equal to the collected count; failures, errors and skips 0. pytest's exit 5 (nothing collected) fails.

`image`: the image builds; record its id.

`browser-chromium`: junit tests equal the collected count the script prints (180 at 2a14b7a) with no failure, error or skip; the stack is torn down; the lock is released; `git status --porcelain` is empty. One rerun of a single failing case is allowed and recorded, since dialog animations have flaked before.

`fresh-boot`: Expect `"No master key file at"` exactly once and before `"Master key loaded from"`; `"Database initialized at schema version"` with the code's `SCHEMA_VERSION`, which the stored `schema_version` also equals; every one-time marker the code writes on a fresh database (the script lists the stored markers beside the `*_complete` keys in `database.py`; read the fresh-install path to tell which apply) stored as 1; the master key at mode 600 owned 1000:1000 and the database owned 1000:1000; PID 1 at uid 1000; `healthy`; `POST /setup` 303; a stop that exits 0 within 10 s and logs `Shutting down`, `Waiting for application shutdown`, `"Houndarr shutting down"`, `Application shutdown complete` and `Finished server process` in that order, since process 1 exits 0 whatever its shutdown did; and in the whole log 0 `Traceback` and 0 `ERROR:` or `CRITICAL:` lines beside a positive count of `Application startup complete`.

`upgrade-dry`: before `run`, write the predicted changes in the evidence log. With the schema unchanged: no `"Migrated database from schema version"` line, one `bootstrap finished`, identical snapshots. With the schema changed: exactly one migration line, every reset or rebuild line it prints matching a prediction, `integrity_check` `ok` and an empty `foreign_key_check`, and every difference from a fresh database at the new version (the `vs_fresh` block) explained. Predict from each migration step's guard as well as its body: a step whose guard the previous tag's tables already meet returns early and prints nothing, so older rebuilds run only in the full tier's upgrade and long-jump. In `vs_fresh`, `only_this` names the settings only a lived-in database has: `password_hash`, `session_secret` and `username`. `column_lists_differ` and `table_sql_differs` are `[]`; an entry there is a finding unless you predicted it from a migration that adds a column where the fresh `CREATE TABLE` has another order. In both cases a second dry run migrates nothing and changes nothing, and every instance key decrypts with the volume's master key (`rv_keys` prints only ids and ok or FAIL).

`exit-codes`: a non-SQLite database exits 1 with `file is not a database`; `HOUNDARR_URL_BASE=/api` and `/static` exit 1 with the `"starts with"` configuration error naming the prefix; proxy auth without a header exits 1 with `"HOUNDARR_AUTH_PROXY_HEADER is required when HOUNDARR_AUTH_MODE=proxy"`; a startup write the database refuses (a trigger on the supervisor's `"Supervisor started"` row, on a fixture copy) exits 3 with the trigger's message; nothing is left running. A case whose setup write fails (the non-database file, the fixture restore, the trigger) is NOT RUN and the check ends INCONCLUSIVE: fix what that line names (without the fixture, build it) and rerun.

`masking`: the controls hold (the sentinel is stored in `instances.url` for both instances; a `"Could not reach "` row for both instances; httpx lines show `[secure]`; the Logs page and `/api/logs` show the `Could not reach` rows; `/api/status` answers 200 and names `Mask A`; `/settings` names `Mask A`), and the sentinel counts 0 (`grep -cF`) in the container log, the `search_log` rows, `/api/status`, `/logs?hide_system=false`, `/api/logs` and `/settings`. Rows an older release stored in clear are the full tier's to check (outages-masking, step 15): the fixture's outage rows carry no password.

`debug-values`: at `HOUNDARR_LOG_LEVEL=debug`, after setup, a password change, an instance add, an edit and the first search cycle (the script checks that the edit saved and that the cycle searched), 0 lines of aiosqlite's statement form `executing functools.partial(`, 0 `DEBUG:` lines carrying SQL statement text in any wording (`INSERT INTO`, `UPDATE ... SET`, `DELETE FROM`, `SELECT ... FROM`), and a nonzero count of Houndarr's other `DEBUG:` lines from the same log. The SQL-text count is the one that survives a driver changing its wording. On the 1.13.4 image both counts are above 0. Counts only: never print, save or attach the log.

`page-cache`: in Chromium and Firefox, with their page cache on, and in this Mac's Safari, a page that is left for another one and brought back with Back still works: a menu link from the dashboard and from Logs, a refused password change, Run now, and Disable and Enable on an instance (six lines per engine, each `works`). `dead` fails: Houndarr 1.14.0 reads `dead` on all six (#1068). `nothing came back` means the browser did not keep the page, which proves nothing and ends the check INCONCLUSIVE: find what stops the page from being kept before a rerun. It downloads Playwright's Chromium and Firefox when they are missing. Safari opens a window of its own on the screen for about 10 seconds, under the `safari` lock. Where its remote automation is off, its line says NOT RUN and the check passes on the other two with that note; the user can turn it on in Safari under Settings, Developer, "Allow remote automation" (the Developer tab shows once Settings, Advanced, "Show features for web developers" is on). A Safari that is busy or fails to start in any other way ends the check INCONCLUSIVE.

`whatsnew-render`: with `[Unreleased]` promoted to the next version in a copy, inside the image with no network: one release shown, `rendered_with_backslash=0`, and the modal's `<li>` count equal to the parsed bullets and to the block's `- ` lines. The block often holds no backslash (`raw_with_backslash=0`), and then that count says nothing, so a made-up bullet with an escape has to render without it as well. N/A when `[Unreleased]` has no bullets. With `RV_TARGET_VERSION` blank the modal labels the block as the next patch version; only the label depends on it.

`chart`: helm is on PATH and `test_chart_passes_strict_lint` passed in the JUnit report, not skipped; no failure, error or skip in `tests/test_helm_chart.py`.

## 4. Confirm a failure

A failure counts against the PR only when the same check passes on the merge base. On main itself (the commit under test is origin/main) there is no base to compare: a failure with no open issue behind it is an observation, classified under the release bar. Otherwise make a second run for it:

1. `git -C <repo> merge-base origin/main <RV_SHA>` gives the base (in an isolated session, plain `git merge-base origin/main <RV_SHA>` from the session's worktree); add a detached worktree there ([setup.md](setup.md), step 2).
2. Make the run folder `~/houndarr-verify/<run>-base/`. Copy the run's `bin/` into it (the base worktree's own skill may predate this one) and its `run.env` with `RV_RUN`, `RV_SHA` and `RV_WT` changed, `RV_SKILL` set to the run's skill folder (its default follows `RV_WT`), `RV_PREFIX` with `b` added before its last dash (`rv-` becomes `rvb-`, so neither prefix starts the other), any `RV_IMAGE`, `RV_ART` or `RV_LOG` override removed (so the base builds its own image and writes its own artifacts) and the same port base (run the base's checks after the PR's have finished). `RV_RANGE` stays; the base run reads no triggers. When the failing check is `just-check`, a probe, `touched-tests`, the browser suite, `page-cache` or the phone scenario, run step 2's `uv sync` in the base worktree too. Run its `selftest.sh`.
3. Build its image with `bash ~/houndarr-verify/<run>-base/bin/image-build.sh` and rerun only the failing check there, as `bash ~/houndarr-verify/<run>-base/bin/<script>`.

Record the base run's rows in the PR run's evidence log, marked as the base. Then: fails on the PR and passes on the base, the PR's failure (NO-GO for the merge); fails on both, an older defect (look for an open issue; it does not hold this merge, and it goes to the user under the release bar); passes on the PR on rerun, record it as a flake with both runs. Clean up the base run as [setup.md](setup.md), Cleanup, says for any run: its `cleanup.sh` listing, then `cleanup.sh --do`, its `tmp/` and its worktree.

## 5. Result

One table in the evidence log, in place of the per-check tables of evidence.md's skeleton: check, fired or not, command, start and end UTC, result line, evidence path. The quick verdict:

- GO: every fired check passed, with no KNOWN row.
- GO WITH NOTES: no failure the PR introduced, and at least one KNOWN #<n> row or one failure that also fails on the merge base, each tied to an open issue or reported to the user.
- NO-GO: a failure the PR introduced, or any P0-shaped failure on the PR.

A fired check that ends INCONCLUSIVE or NOT RUN is never a pass: fix what its line names (build the fixture, free the port) and rerun it once. If it stays INCONCLUSIVE or NOT RUN, return NEEDS_USER with the line; the verdict waits for the user's call and is never GO. The phone scenario counts as a fired check when section 1 calls for it.

Write the verdict file ([evidence.md](evidence.md)) with `tier: quick`, give the closing report (evidence.md, Closing report) in the final message, and write a short debrief at `$RV_ART/debrief.md` (by default `~/houndarr-verify/<run>/art/debrief.md`; commands that needed changes, traps hit, timings per check, gaps), then clean up ([setup.md](setup.md), Cleanup). The merge stays with whoever owns it.
