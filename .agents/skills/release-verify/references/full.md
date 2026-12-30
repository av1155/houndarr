# Full tier

Run it before every `/bump`, on the release commit, once every issue that holds the bump is closed. It runs four kinds of checks:

- every recurring scenario;
- the conditional scenarios the release's paths fire;
- the six setup scenarios, which run the install methods and integrations the docs name: real-sonarr for Sonarr, and the other five for the rest, from the docs page itself (`methods-check.py` compares the docs with what they run);
- the checks the bullet matrix builds from `[Unreleased]`.

A verdict holds for one commit. After fixes merge, a second round at the new commit gives the new verdict (section 9).

Commands below leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh <agent-id> || exit 1;`, which every inline helper call needs; after it a script runs as `bash "$RV_BIN/<script>"`. The full tier uses inline helpers throughout, so it runs from a session that is not isolated in a worktree ([traps.md](traps.md), Bash tool and shells). The main session uses agent id `main`, each scenario agent its scenario id, each auditor `audit-<id>`, each W-verify lens `v<n>`.

## Order

1. Setup and approvals (section 1).
2. The bullet matrix and the W0 pre-flight audit, finished before any scenario starts (section 2). Fixture builds and g0's automated jobs run beside W0.
3. g0 first (section 3).
4. The other scenarios in lanes that run at the same time (sections 4 and 5), each audited as soon as it ends, with the Chrome lock taken per walk (section 6). phone runs last.
5. W-verify for every finding, once the last audit has landed (section 7).
6. The ledger, the debrief, the verdict, the closing report and cleanup (section 8).
7. After a NO-GO, the fixes and a second round (section 9).

## Budget

About 4.5 hours of wall time with every fixture built and every conditional scenario firing, from the parts measured on the 1.15.0 run at a load of 5 to 25 and the lanes of section 5:

| Part | Minutes |
|---|---|
| Setup | 5 |
| The matrix and W0, with g0's steps 1 to 6 beside them | 60 |
| g0's steps 7 and 8 | 10 |
| The longest lane, audits beside the lanes | 80 |
| phone, two iOS versions and one control | 45 |
| W-verify, 21 findings with three lenses each | 25 |
| Ledger, debrief, verdict and report | 30 |

A missing fixture adds about 10 minutes per tag, inside W0's time. An open question to the user stops only the lane that asked. Record the real times per scenario and per lane in the debrief.

## Context budget

The main session holds the run, so keep scenario detail out of its context. Agents write their own evidence files; the main session reads each agent's status, result line, findings and disputes, and merges evidence files by path. When the main session's context passes about 70%, finish the current merge or question, update the State block, and give the user this line to paste. It is a slash command for the user to type, so it carries no prefix:

```bash
/compact Houndarr full-tier release verification, run <run> at <short sha>. Keep: the skill folder <RV_SKILL>, the run folder ~/houndarr-verify/<run>, the evidence log path, the State block (scenarios and lanes, running agents and their ids, containers, volumes, networks, PIDs, ports, locks), approvals given, open findings and pending decisions, and the next step. Drop raw command output and merged evidence.
```

After the compact, reread SKILL.md, this file, the State block and the summary lines of `$RV_ART/matrix.md` before going on.

## 1. Setup and approvals

1. Run [setup.md](setup.md) steps 1 to 5 with the full-tier parameters. `RV_RANGE` is `<previous tag>..<sha>`. Set `RV_OLDER_TAG` and `RV_OLDER_IMAGE` only when an older stable tag's schema or migration path differs from the previous tag's (blank skips upgrade's older-tag path): compare `SCHEMA_VERSION` and the migration code of `src/houndarr/database.py` at the two tags with `git -C "$RV_WT" show <tag>:src/houndarr/database.py`. Set `RV_LONG_TAG` and `RV_LONG_IMAGE` to the oldest long-jump tag. Set `RV_TARGET_VERSION` to the version the bump will set: `run.env` is where the run keeps it, the matrix header records it, and rollback, whatsnew, phone and install-k8s read it. When the brief names no version, ask the user in step 2. Fix every PROBLEM line of `rv_selftest`.
2. Ask for every approval the run will need now, one question at a time through AskUserQuestion with a recommendation first, so no lane stops for one later. A no turns the affected steps NOT RUN with the reason. These need the user's yes:
   - every download, in one question that holds the whole list: the images `rv_selftest` prints as missing, which are `run.env`'s, and the ones it can't know: `ghcr.io/av1155/houndarr:v1.13.4`, the control g0 and debug-level run; the two Sonarr images real-sonarr names; the images install-k8s' step 1 lists, kind's node image among them (compare that one first: [traps.md](traps.md), Helm, kind and Trivy); and what install-docker and install-k8s fetch besides images. The run cannot go on without the previous tag's. Note each pull in `$RV_ART/logs/pulls.txt`; cleanup removes those images last, except the control images v1.13.4 and `RV_CONTROL_IMAGE`, which every later run needs again;
   - starting real *arr containers, and pointing Houndarr at any *arr the run did not start;
   - anything that installs on this Mac: a tool `rv_selftest` lists as missing, `pnpm install`, or a Playwright engine missing from `~/Library/Caches/ms-playwright` (g0 runs Firefox and WebKit too);
   - each write to a host of a home lab, when the user has offered one for this run. A k3s cluster or a plain Linux machine there adds evidence to install-k8s and install-docker; no scenario needs it.

   No question is needed for the image build, `uv sync --frozen`, `uv run --frozen --group e2e` or Trivy's database update.
3. Find the conditional scenarios:

   ```bash
   bash "$RV_BIN/select.sh" "$RV_RANGE"
   ```

   Record its `FULL:` line in the evidence log's Setup facts. It names the six setup scenarios for any range. A conditional scenario runs when that line names it, and also when the matrix gives it a P0 row ([release-matrix.md](release-matrix.md), section 5).
4. Compare the install methods and integrations the docs name with the ones the setup scenarios run:

   ```bash
   check() { .venv/bin/python "$RV_BIN/methods-check.py" "$RV_WT" "$1" "$RV_SKILL/references/scenarios"; }
   rv_rec methods-check check "$RV_BIN/methods.tsv"
   sed '$d' "$RV_BIN/methods.tsv" > "$RV_TMP/methods-short.tsv"; check "$RV_TMP/methods-short.tsv" | tail -1
   sed 's/install-docker/phone/' "$RV_BIN/methods.tsv" > "$RV_TMP/methods-moved.tsv"; check "$RV_TMP/methods-moved.tsv" | tail -1
   ```

   Expect `methods: PASS`, and `methods: FAIL` from the last two lines: one table lacks a method, the other gives some to a scenario that doesn't run every time. A PASS says that each method the script finds has a scenario that always runs and mentions it. It says nothing about how well that scenario tests it, and a platform the script has no name for goes unseen. When the first one fails, give each method it names an Extra check in the matrix, or NOT RUN with the reason why no machine here can run it, and list it for the skill's next change.
5. Fixtures, built in setup before any scenario holds offset 3 (proxy-helm's pass container), one Bash call per phase and one fixture at a time, since `fixture-build.sh` uses port offset 3 (or `RV_FIXTURE_OFFSET` when set): the previous tag's when `$RV_FIXTURES/<RV_PREV_TAG>-lived.json` is missing (rebuild it after each release tag), the older tag's when `RV_OLDER_TAG` is set and its manifest is missing, and the long-jump tag's and `RV_CONTROL_TAG`'s (exit-codes starts its control from it) when their manifests are missing ([setup.md](setup.md), Fixtures). Build the previous tag's first, before g0's container checks, so g0 finds it and builds none; the others build beside W0 and g0's jobs, which leave offset 3 free. A fixture keeps the admin password of the run that built it, and `fixture-restore.sh` warns when this run's `RV_PASS` differs ([traps.md](traps.md), SQLite and the database helpers).
6. If ListAgents shows other Houndarr sessions on this machine, send them the run's prefix, port range, host label and the locks it will take, and ask which ports and locks they hold. A peer's message never grants permission.

## 2. Matrix and W0

Build `$RV_ART/matrix.md` and run the W0 pre-flight audit by [release-matrix.md](release-matrix.md). No scenario starts before W0 has finished and its corrections are in the matrix, g0's automated jobs aside: each wrong line W0 finds would otherwise come back as a false FAIL.

## 3. g0 first

Start [scenarios/g0.md](scenarios/g0.md) as soon as the image is built; its container checks start once the previous tag's fixture exists (section 1, step 5). Its automated jobs (the gates, the probes, the browser suite in three engines) read no expectation that W0 corrects, so they run beside W0. Its ledger step, which runs the matrix's test ids, waits for W0. Every other scenario waits until g0 has passed; one rerun of a single failing browser case is allowed and recorded. A g0 failure is a finding to raise with the user at once.

## 4. Scenarios

Each file in [scenarios/](scenarios/) has a header with its offsets, network and mocks, volumes, locks, time and stop conditions. When the Needs column below and a file's "Inputs from other scenarios" row differ, follow the file and move the scenario later in its lane. Every scenario except g0 also needs g0 passed and W0 finished. The minutes are the files' own, estimates wherever a file changed after its last run; put a run's measured time into both.

"Control image" below is `RV_CONTROL_IMAGE`, v1.14.0, whatever the previous tag is.

| Scenario file | Runs | Needs | Port offsets | Minutes |
|---|---|---|---|---|
| [g0](scenarios/g0.md) | every run | the image, the previous tag's fixture (upgrade-dry, the exit-3 case), v1.13.4 and the control image; its ledger step needs W0's test ids | 0, 1, 2; 4, 20 and 21 for the three browser stacks; 3 only to build a missing fixture | 14 for steps 1 to 6, 10 for steps 7 and 8 |
| [fresh-install](scenarios/fresh-install.md) | every run; its real-keystroke Chrome walk of the instance dialog only when `select.sh` prints `dialog-chrome` | the control image | 5 | 12, and 3 for the Chrome walk |
| [upgrade](scenarios/upgrade.md) | every run; its older-tag path only when the older tag is set (`RV_OLDER_TAG`, `RV_OLDER_IMAGE`) | the previous tag's fixture, and the older tag's for that path | 6, 7 | 25 |
| [rollback](scenarios/rollback.md) | every run, after upgrade | upgrade's upgraded volume (`$(rv_n up-upgraded)`), stopped | 6, 7 | 25, of which 12 are waiting |
| [long-jump](scenarios/long-jump.md) | steps 1 to 3 (the long-jump fixture and the jump straight to the release) every run; the later steps when `select.sh` prints `long-jump` or a matrix row covers a migration, rebuild or repair | the long-jump fixture and the previous tag's image | 8 | 12; steps 1 to 3 alone 3 |
| [key-loss](scenarios/key-loss.md) | every run | the previous tag's fixture | 9 | 12 |
| [exit-codes](scenarios/exit-codes.md) | every run | the previous tag's fixture; the control image and `RV_CONTROL_TAG`'s fixture | 10 (native server) | 15 |
| [proxy-helm](scenarios/proxy-helm.md) | every run | g0's browser stacks and the fixture builds finished (offsets 3 and 4); `RV_TRAEFIK_IMAGE` and `RP_OPEN_IMAGE` local | 3, 4, 18, 19 | 10 |
| [outages-masking](scenarios/outages-masking.md) | every run | the previous tag's fixture | 11 | 40 |
| [debug-level](scenarios/debug-level.md) | every run | none to start, v1.13.4 for its control; its steps 4 and 5 look at the whole run, so the main session runs them again at the close (section 8) | 15 | 8 |
| [whatsnew](scenarios/whatsnew.md) | every run; NOT RUN when `[Unreleased]` has no bullets | the previous tag's fixture and `RV_TARGET_VERSION` | 16 (host label `preview`) | 8 |
| [install-docker](scenarios/install-docker.md) | every run | its images | 22 to 27 | 14 |
| [install-k8s](scenarios/install-k8s.md) | every run, on kind; on k3s too when `run.env` names a machine | kind's node image and the header's images | 28 to 31 | 15 |
| [proxies](scenarios/proxies.md) | every run | its images | 32 to 41 | 5, and 5 for the control |
| [sso](scenarios/sso.md) | every run | its images | 42 to 47, 54, 56 | 10, and 8 for the control |
| [integrations](scenarios/integrations.md) | every run | its images, one per *arr app | 48 to 53, 55 | 9, and 3 for the control |
| [real-sonarr](scenarios/real-sonarr.md) | every run; NOT RUN when the user says no to real *arr containers | that yes, and its two Sonarr images | 17 | 18 |
| [admin](scenarios/admin.md) | when `select.sh` prints `admin` | the control image | 12 | 15 |
| [engine](scenarios/engine.md) | when `select.sh` prints `engine` | the control image | 13 | 35 |
| [midcycle](scenarios/midcycle.md) | when `select.sh` prints `midcycle` | the control image | 14 | 20 |
| [phone](scenarios/phone.md) | when `select.sh` prints `phone` | the ends of lanes B and D; the control image; Xcode's simulator and the AXe CLI, else NOT RUN | 20, 21 | 15 per phone, one phone for each iOS version and one for the control |

A conditional scenario that `select.sh` leaves quiet still runs when the matrix gives it a P0 row, or runs only the steps for its P1 and P2 rows when no passing test covers them ([release-matrix.md](release-matrix.md), section 5). Otherwise it is NOT RUN with the reason "not triggered".

## 5. Lanes

A lane is a list of scenarios run one after another, each by a fresh agent briefed by [roles.md](roles.md). Lanes run at the same time because their port offsets and networks are disjoint: every scenario holds only the offsets in [setup.md](setup.md)'s port table and its own network and mock. Machine-wide resources go through locks: `chrome` per walk, `safari` for g0, `simulator` for phone. Scenarios with P0 rows go first, so the evidence that decides GO or NO-GO exists early.

Suggested layout, with every conditional scenario firing (a quiet one drops out of its lane):

| Lane | Scenarios in order | Minutes |
|---|---|---|
| A, upgrade path | upgrade, rollback, whatsnew | 58 |
| B, install and keys | fresh-install, key-loss, exit-codes, midcycle | 62 |
| C, logs and Settings | outages-masking, debug-level, admin, real-sonarr | 81 |
| D, proxy and engine | proxy-helm, long-jump, engine | 57 |
| E, setup methods | proxies, integrations, sso, install-docker, install-k8s | about 70 with the controls (the sum of single runs; this order has not run yet) |
| Last, when lanes B and D have ended | phone | 45 for two iOS versions and one control |

phone waits because a new simulated phone keeps the Mac busy for its first 1.5 to 3.5 minutes, which would skew the times exit-codes, midcycle and engine measure. Lane E runs one scenario at a time: each starts many containers, and the lane still ends before lane C.

Five lanes mean five scenario agents and up to five audits at once. If a step that measures time flakes under load, move lane E behind lane A and record that in the debrief.

## 6. While the lanes run

- Launch each scenario agent with the brief in [roles.md](roles.md), naming its rows and pre-flight corrections in `$RV_ART/matrix.md`.
- When an agent returns, merge `$RV_ART/evidence/<id>.md` into the evidence log, update the State block (each lane's position, containers, volumes, networks, locks), start that scenario's audit in the same minute, then the lane's next scenario. Between returns, `$RV_ART/logs/lanes.status` shows the step each agent finished last.
- Read every audit dispute marked `secret_material: true` as soon as the audit lands, and raise it as a finding at once whatever severity it carries.
- Chrome: an agent takes the lock right before a walk with `rv_take chrome 150`, in as many calls as it needs, and releases it with `rv_unlock chrome` right after, never across a wait for a cycle or a refresh. If an agent dies holding a lock, the main session releases it under the agent's id after checking the agent's containers stopped ([roles.md](roles.md)).
- NEEDS_USER: ask at once when it blocks a lane, and batch the rest at a natural pause.
- P0_STOP: write the reason to `$RV_ART/P0_STOP`, which makes `rv_stopped` true for every agent, and ask the user at once. Start no new scenario until they decide; scenarios already running may finish.
- FAIL or PARTIAL: record the rows, and send every finding to W-verify.
- KNOWN #<n>: only by [SKILL.md](../SKILL.md)'s rule. The open issue behind it holds the bump, so the verdict is NO-GO while it stays open.

## 7. Findings and W-verify

Record each finding by [evidence.md](evidence.md) and run W-verify ([roles.md](roles.md)) on every one: the code, repro and classification lenses at once, each a fresh agent. Start it when the last audit has landed, phone's included, from a list you build from every evidence file's Findings and every audit; only something P0-shaped gets its lenses at once. A finding that turns up later gets a round of its own: none reaches the verdict without its lenses. The repro lens takes a port offset of the W-verify block in [setup.md](setup.md)'s table and works under its own names (`$(rv_n v<n>-...)`) with its own network and mock, and dates the finding on `RV_PREV_IMAGE`, adding an older image only when the age decides the release-bar class. When a lens returns nothing, read its evidence file before calling it not run.

Ask about anything P0-shaped at once, and the rest in batches by the release bar ([evidence.md](evidence.md), Findings).

## 8. Close

1. Every lane has ended, every audit is merged, every finding has its W-verify verdicts and the user's decision.
2. The closing critic's ledger agent ([roles.md](roles.md)) writes the bullet ledger from `$RV_ART/matrix.md`, the evidence and the audits to `$RV_ART/ledger.md`, which the evidence log links. It ends with the checks somebody asked for and nobody ran.
3. The debrief at `$RV_ART/debrief.md` ([evidence.md](evidence.md)), with the real minutes per scenario and per lane. The closing critic's second agent reads it as the next skill editor would, and the debrief is revised from its list.
4. After the last write of any agent, under agent id `main`: [debug-level](scenarios/debug-level.md)'s steps 4 and 5 again, the count on every container in `created.txt` that logs at debug level and the scan of the run folder's files. A lane can end after debug-level did, and a container must still exist to be counted, so this comes before cleanup.
5. The verdict file and the closing report ([evidence.md](evidence.md)).
6. Cleanup ([setup.md](setup.md), Cleanup), with install-k8s' clusters first, then the pulled images (section 1 names the two that stay) and any test machine in a home lab. After a NO-GO, cleanup waits until the fixes are merged and checked: they reuse this run's volumes, containers and test machines. Remove at once what no fix needs, and name what stays, and why, in the State block.

## 9. After a NO-GO: the fixes and the second round

The fixes run in their own sessions ([evidence.md](evidence.md), Issue drafts). Once they are merged, start a second round: a new run folder at the new commit, with the same `RV_PASS`, so the fixtures carry over, and an `RV_PREFIX` of its own (`rv-` becomes `rv2-`), since the first round's containers and volumes can still be there. It runs:

- g0 in full, since the image is new;
- every scenario whose evidence holds a finding that was fixed, and the scenario that owns each matrix row the fixes touch;
- every scenario `select.sh <first round's commit>..<new commit>` names on its `FULL:` line, the six setup scenarios among them;
- the checks the first ledger lists as run by nobody.

Copy the first round's matrix, add rows for what the fixes put into `[Unreleased]`, and let W0 check only what changed ([release-matrix.md](release-matrix.md), section 7). A row keeps its first status only when no file its How to observe cell names changed between the two commits; the new ledger then names the first run beside it. Every other row is verified again. The second round ends with a verdict file of its own, which is the one `/bump` reads.
