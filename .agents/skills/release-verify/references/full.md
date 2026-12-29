# Full tier

Run it before every `/bump`, on the release commit, once every issue that holds the bump is closed. It runs every recurring scenario, the conditional scenarios the release's paths fire, and the checks the bullet matrix builds from `[Unreleased]`. A verdict holds for one commit: after a fix merges, start a new run at the new commit. The fixtures carry over when `RV_PASS` stays the same, and W0 then checks only what changed ([release-matrix.md](release-matrix.md), section 7).

Commands below leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh <agent-id> || exit 1;`, which every inline helper call needs; after it a script runs as `bash "$RV_BIN/<script>"`. The full tier uses inline helpers throughout, so it runs from a session that is not isolated in a worktree ([traps.md](traps.md), Bash tool and shells). The main session uses agent id `main`, each scenario agent its scenario id, each auditor `audit-<id>`, each W-verify lens `v<n>`.

## Order

1. Setup and approvals (section 1).
2. The bullet matrix and the W0 pre-flight audit, finished before any scenario starts (section 2). Fixture builds and g0's automated jobs run beside W0.
3. g0 first (section 3).
4. The other scenarios in lanes that run at the same time (sections 4 and 5), each audited as soon as it ends, with the Chrome lock taken per walk (section 6).
5. W-verify for every finding (section 7).
6. The closing critic, the verdict, the closing report, cleanup and the debrief (section 8).

## Budget

The 1.14.0 run took about 5 h 20 min of wall time, from setup at 17:52Z to the end of cleanup at about 23:12Z, and about 460 minutes of scenario-agent time; its plan's estimates added up to about 835 minutes run one after another. The time went to:

- building lived-in databases on old releases, about 40 minutes over three scenarios, which the fixtures now replace (assumption: a restored fixture serves as well as one built fresh);
- engine timing: 60 to 80 s cycles, the first cycle 10 s after start plus 30 s per instance index, 30 s outage retries, the 600 s snapshot refresh;
- a serial tail of four scenarios on one port and one shared mock, 2 h 27 min, which the lanes below split;
- W0's 53 minutes with nine agents, which four scenarios did not wait for;
- seven user decision rounds, whose cost to wall time is unknown.

With the fixtures built and the lanes below, plan for about 3.25 to 4 hours of wall time: about 15 minutes of setup, 30 to 50 minutes for W0 with g0 and any fixture build beside it, 2 to 2.25 hours for the longest lane when every conditional scenario fires, and 30 to 45 minutes for the last W-verify, the closing critic, the verdict and cleanup (hypothesis: this layout has not run yet). A first fixture build adds about 10 minutes per tag, inside W0's time. Record the real times per scenario and per lane in the debrief.

## Context budget

The main session holds the run, so keep scenario detail out of its context. Agents write their own evidence files; the main session reads each agent's status, result line, findings and disputes, and merges evidence files by path. When the main session's context passes about 70%, finish the current merge or question, update the State block, and give the user this line to paste. It is a slash command for the user to type, so it carries no prefix:

```bash
/compact Houndarr full-tier release verification, run <run> at <short sha>. Keep: the skill folder <RV_SKILL>, the run folder ~/houndarr-verify/<run>, the evidence log path, the State block (scenarios and lanes, running agents and their ids, containers, volumes, networks, PIDs, ports, locks), approvals given, open findings and pending decisions, and the next step. Drop raw command output and merged evidence.
```

After the compact, reread SKILL.md, this file, the State block and the summary lines of `$RV_ART/matrix.md` before going on.

## 1. Setup and approvals

1. Run [setup.md](setup.md) steps 1 to 5 with the full-tier parameters. `RV_RANGE` is `<previous tag>..<sha>`. Set `RV_OLDER_TAG` and `RV_OLDER_IMAGE` only when an older stable tag's schema or migration path differs from the previous tag's (blank skips upgrade's older-tag path): compare `SCHEMA_VERSION` and the migration code of `src/houndarr/database.py` at the two tags with `git -C "$RV_WT" show <tag>:src/houndarr/database.py`. Set `RV_LONG_TAG` and `RV_LONG_IMAGE` to the oldest long-jump tag. Set `RV_TARGET_VERSION` to the version the bump will set: `run.env` is where the run keeps it, the matrix header records it, and whatsnew and proxy-helm read it. When the brief names no version, ask the user in step 2. Fix every PROBLEM line of `rv_selftest`.
2. Ask for every approval the run will need now, one question at a time through AskUserQuestion with a recommendation first, so no lane stops for one later. A no turns the affected steps NOT RUN with the reason. These need the user's yes:
   - pulling any image that is not local: the previous tag's (the run cannot go on without it), the older tag's, the long-jump tag's, `RV_TRAEFIK_IMAGE` for proxy-helm, the real *arr images real-sonarr names;
   - kind's node image when `select.sh` prints `kind` (compare first: [traps.md](traps.md), Helm, kind and Trivy);
   - starting real *arr containers, and pointing Houndarr at any *arr the run did not start;
   - anything that installs on the host: a tool `rv_selftest` lists as missing, `pnpm install`, or a Playwright engine missing from `~/Library/Caches/ms-playwright` (g0 runs Firefox and WebKit too, and `browser-suite.sh` downloads a missing engine).

   No question is needed for the image build, `uv sync --frozen`, `uv run --frozen --group e2e` or Trivy's database update.
3. Find the conditional scenarios:

   ```bash
   bash "$RV_BIN/select.sh" "$RV_RANGE"
   ```

   Record its `FULL:` line in the evidence log's Setup facts. A conditional scenario runs when that line names it, and also when the matrix gives it a P0 row ([release-matrix.md](release-matrix.md), section 5).
4. Fixtures, built in setup before any scenario holds offset 3 (proxy-helm's pass container), one Bash call per phase and one fixture at a time, since `fixture-build.sh` uses port offset 3 (or `RV_FIXTURE_OFFSET` when set): the previous tag's when `$RV_FIXTURES/<RV_PREV_TAG>-lived.json` is missing (rebuild it after each release tag), the older tag's when `RV_OLDER_TAG` is set and its manifest is missing, and the long-jump tag's when its manifest is missing ([setup.md](setup.md), Fixtures). Build the previous tag's first, before g0's container checks, so g0 finds it and builds none; the others build beside W0 and g0's jobs, which use offsets 0 to 2. A fixture keeps the admin password of the run that built it, and `fixture-restore.sh` warns when this run's `RV_PASS` differs ([traps.md](traps.md), SQLite and the database helpers).
5. If ListAgents shows other Houndarr sessions on this machine, send them the run's prefix, port range, host label and the locks it will take, and ask which ports and locks they hold. A peer's message never grants permission.

## 2. Matrix and W0

Build `$RV_ART/matrix.md` and run the W0 pre-flight audit by [release-matrix.md](release-matrix.md). No scenario starts before W0 has finished and its corrections are in the matrix, g0's automated jobs aside. In the 1.14.0 run W0 ended after four scenarios had already run without it, and three of them met its corrections again on their own.

## 3. g0 first

Start [scenarios/g0.md](scenarios/g0.md) as soon as the image is built; its container checks start once the previous tag's fixture exists (section 1, step 4). Its automated jobs (the gates, the probes, the browser suite in three engines under the `e2e-stack` lock) read no expectation that W0 corrects, so they run beside W0. Its ledger step, which runs the matrix's test ids, waits for W0. Every other scenario waits until g0 has passed; one rerun of a single failing browser case is allowed and recorded. A g0 failure is a finding to raise with the user at once.

## 4. Scenarios

Each file in [scenarios/](scenarios/) has a header with its offsets, network and mocks, volumes, locks, time and stop conditions. The Needs column below is the layout's assumption; a scenario file's "Inputs from other scenarios" row decides, and when the two differ, follow the file and move the scenario later in its lane. Every scenario except g0 also needs g0 passed and W0 finished.

| Scenario file | Runs | Needs | Port offsets | 1.14.0 minutes |
|---|---|---|---|---|
| [g0](scenarios/g0.md) | every run | the image and the previous tag's fixture (upgrade-dry, the exit-3 case); its ledger step needs W0's test ids | 0, 1, 2 (3 only to build a missing fixture); the browser suite's stack takes 8877 and 9100 under `e2e-stack` | under 10: `just check` 0.6 with the probes beside it (up to 2.2), three browser engines 4.2, the ledger 0.2; setup with the image facts and Trivy took 6 more |
| [fresh-install](scenarios/fresh-install.md) | every run; its real-keystroke Chrome walk of the instance dialog only when `select.sh` prints `dialog-chrome` | none | 5 | 16, plus 20 for the Chrome walk |
| [upgrade](scenarios/upgrade.md) | every run; its older-tag path (step 16) only when the older tag is set (`RV_OLDER_TAG`, `RV_OLDER_IMAGE`) | the previous tag's fixture, and the older tag's for step 16 | 6, 7 | 40, of which 14 ran the previous release to build its database; the older-tag path took 31 |
| [rollback](scenarios/rollback.md) | every run, after upgrade | upgrade's upgraded volume (`$(rv_n up-upgraded)`), stopped | 6, 7 | 34 |
| [long-jump](scenarios/long-jump.md) | steps 1 to 3 (the long-jump fixture and its dry run) every run; steps 4 to 9 when `select.sh` prints `long-jump` or `[Unreleased]` names a migration, rebuild or repair | the long-jump fixture and the previous tag's image | 8 | 33, of which 17 waited on old releases; steps 1 to 3 alone about 5 |
| [key-loss](scenarios/key-loss.md) | every run | the previous tag's fixture | 9 | 36, about 18 of them waiting |
| [exit-codes](scenarios/exit-codes.md) | every run | the previous tag's fixture | 10 (native server) | at least 20.5 |
| [proxy-helm](scenarios/proxy-helm.md) | every run; its kind part only when `select.sh` prints `kind` | the fixture builds finished (offset 3); `RV_TRAEFIK_IMAGE` local | 0 (kind port-forward), 3, 4, 18, 19 | 34; kind took 1 with its node image local |
| [outages-masking](scenarios/outages-masking.md) | every run | the previous tag's fixture, for step 14 | 11 | 49 for steps 1 to 11; step 14 is new, about 10 more |
| [debug-level](scenarios/debug-level.md) | every run | none to start; its step 4 counts every debug-level container, so the main session runs that step again at the close (section 8) | 15 (`debug-values.sh 15`) | not timed alone (the quick tier's debug-values check takes about 1.5); about 3 by its file |
| [whatsnew](scenarios/whatsnew.md) | every run; NOT RUN when `[Unreleased]` has no bullets | the previous tag's fixture and `RV_TARGET_VERSION` | 16 (host label `preview`) | 14 |
| [admin](scenarios/admin.md) | when `select.sh` prints `admin` | none | 12 | 25 |
| [engine](scenarios/engine.md) | when `select.sh` prints `engine` | none | 13 | 48 |
| [midcycle](scenarios/midcycle.md) | when `select.sh` prints `midcycle` | none | 14 | 35 |
| [real-sonarr](scenarios/real-sonarr.md) | when `select.sh` prints `real-sonarr` | the user's yes for real *arr containers | 17 | 19 |
| [phone](scenarios/phone.md) | when `select.sh` prints `phone` | the ends of lanes B and D; Xcode's simulator and the AXe CLI, else NOT RUN | 20, 21 | not in that run; about 6 per iOS version |

A conditional scenario that `select.sh` leaves quiet still runs when the matrix gives it a P0 row, or runs only the steps for its P1 and P2 rows when no passing test covers them ([release-matrix.md](release-matrix.md), section 5). Otherwise it is NOT RUN with the reason "not triggered".

## 5. Lanes

A lane is a list of scenarios run one after another, each by a fresh agent briefed by [roles.md](roles.md). Lanes run at the same time because their port offsets and networks are disjoint: every scenario holds only the offsets in [setup.md](setup.md)'s port table and its own network and mock. Machine-wide resources go through locks: `chrome` per walk, `e2e-stack` for g0's browser suite, `safari` for g0's page-cache, `simulator` for phone. Scenarios with P0 rows go first, so the evidence that decides GO or NO-GO exists early.

Suggested layout, with the 1.14.0 run's minutes and every conditional scenario firing (a quiet one drops out of its lane):

| Lane | Scenarios in order | Minutes |
|---|---|---|
| A, upgrade path | upgrade, rollback, whatsnew | about 75 to 90 |
| B, install and keys | fresh-install, key-loss, exit-codes, midcycle | about 75; about 110 with midcycle; 20 more with fresh-install's Chrome walk |
| C, logs and Settings | outages-masking, debug-level, admin, real-sonarr | about 65, counting about 10 for outages-masking's new step 14; about 105 with admin and real-sonarr |
| D, proxy and engine | proxy-helm, long-jump, engine | about 40 with long-jump's steps 1 to 3 alone; about 115 with all three |
| Last, when lanes B and D have ended | phone | about 6 per iOS version |

A new simulated phone keeps the Mac busy for its first minutes, which would skew the times midcycle and engine measure.

This splits the 1.14.0 run's serial tail (outages and masking, admin, engine and real Sonarr, which ran from 20:20 to 22:47Z on one port against one shared mock) across lanes C and D. Taking the Chrome lock per walk lets the walks of lanes B, C and D interleave; in 1.14.0 one scenario held the lock for 36 minutes while it used Chrome for less than 2 of them.

Four lanes means four scenario agents and up to four audits at once; the 1.14.0 run had at most about three scenario agents at once (hypothesis: Colima's VM carries four). If a timing-sensitive step flakes under load, drop to three lanes by moving lane D's scenarios to the ends of lanes A and C, and record that in the debrief.

## 6. While the lanes run

- Launch each scenario agent with the brief in [roles.md](roles.md), naming its rows and pre-flight corrections in `$RV_ART/matrix.md`.
- When an agent returns, merge `$RV_ART/evidence/<id>.md` into the evidence log, update the State block (each lane's position, containers, volumes, networks, locks), start that scenario's audit in the same minute, then the lane's next scenario.
- Read every audit dispute marked `secret_material: true` as soon as the audit lands, and raise it as a finding at once whatever severity it carries.
- Chrome: an agent takes the lock right before a walk with `rv_lock chrome 9` and releases it with `rv_unlock chrome` right after, never across a wait for a cycle or a refresh. If an agent dies holding a lock, the main session releases it under the agent's id after checking the agent's containers stopped ([roles.md](roles.md)).
- NEEDS_USER: ask at once when it blocks a lane, and batch the rest at a natural pause.
- P0_STOP: ask the user at once. Start no new scenario until they decide; scenarios already running may finish.
- FAIL or PARTIAL: record the rows, and send every finding to W-verify.
- A check that fails the way an open issue describes is recorded KNOWN #<n> (check with `gh issue view <n> -R av1155/houndarr --json state -q .state`), and becomes a FAIL once the issue is closed. Its open issue holds the bump, so a KNOWN row makes this tier's verdict NO-GO while the issue is open ([evidence.md](evidence.md), Verdict); GO WITH NOTES with a KNOWN row is a quick-tier outcome. An outcome no issue describes is never pre-classified KNOWN: record it as an observation and classify it under the release bar in this run.

## 7. Findings and W-verify

Record each finding by [evidence.md](evidence.md) and run W-verify ([roles.md](roles.md)) on every one: the code, repro and classification lenses at once, each a fresh agent. In the full tier the repro lens uses offset 1 or 2 once g0 has ended, or a finished scenario's own offset (offset 4, the quick tier's repro slot, belongs to proxy-helm here). It works under its own names (`$(rv_n v<n>-...)`) with its own network and mock, and dates the finding on `RV_PREV_IMAGE`, adding an older image only when the age decides the release-bar class. When a lens returns nothing, read its evidence file before calling it not run.

Ask about anything P0-shaped at once, and the rest in batches by the release bar ([evidence.md](evidence.md), Findings). Every open issue holds the bump.

## 8. Close

1. Every lane has ended, every audit is merged, every finding has its W-verify verdicts and the user's decision.
2. Under agent id `main`, run [debug-level](scenarios/debug-level.md)'s step 4 again, which runs `debug-values-count.sh` on every container in `created.txt` that logs at debug level, and merge the counts into the debug-level evidence. A lane can end after debug-level did (midcycle's container logs at debug level), and a container must still exist to be counted, so this runs after the last lane and before cleanup.
3. The closing critic's ledger agent ([roles.md](roles.md)) writes the bullet ledger from `$RV_ART/matrix.md` and the evidence into the evidence log's Bullet ledger section.
4. The verdict file and the closing report ([evidence.md](evidence.md)).
5. Cleanup ([setup.md](setup.md), Cleanup), including the kind cluster, deleted with proxy-helm's kubeconfig file before `tmp/` goes ([traps.md](traps.md), Helm, kind and Trivy), and any compose project proxy-helm started.
6. The debrief at `$RV_ART/debrief.md` ([evidence.md](evidence.md)), with the real minutes per scenario and per lane; then the closing critic's second agent reads it as the next skill editor would, and the debrief is revised from its list.
