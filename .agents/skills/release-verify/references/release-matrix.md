# Bullet matrix and pre-flight audit (W0)

Full tier only. The matrix ties every bullet of `[Unreleased]` to the live check that verifies it and the tests that cover it, and the GO rule reads it ([evidence.md](evidence.md), Verdict). Build it fresh for each run at `$RV_ART/matrix.md`. Release-specific checks live only there, never in the skill: copy no row from an earlier run's matrix, only its shape.

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh <agent-id> || exit 1;`; like the rest of the full tier they run from a session that is not isolated in a worktree ([traps.md](traps.md), Bash tool and shells). The main session builds the matrix, with one drafting agent per 15 rows or so when the block is long; W0's agents check it. Each drafter also writes `$RV_ART/matrix-work/concerns-<block>.md`: where an entry claims more than the code does or leaves something out, and where the code itself looks wrong. The main session records those as candidate findings before the first container starts; reading the code for the matrix is where many of them show first.

## 1. Rows from [Unreleased]

```bash
awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f {print NR ": " $0}' "$RV_WT/CHANGELOG.md" > "$RV_ART/logs/unreleased.txt"
grep -c '^[0-9]*: - ' "$RV_ART/logs/unreleased.txt"
grep '^[0-9]*: ###' "$RV_ART/logs/unreleased.txt"
```

A bullet can stand for several fixes. Each number at the end of a top-level `- ` line is one row, so `(#12, #34)` gives two rows with the same line number, and a number that stands for several separate changes gives a row for each. Number the rows from 1 in file order. Keep each row's CHANGELOG line number and its `###` section. The bullet count `whatsnew-render.sh` reports equals the block's `- ` lines, not the rows.

For each row find what shipped it. A number names an issue or a PR; an empty first answer means it is a PR, or an issue that no PR closed:

```bash
gh issue view <n> -R av1155/houndarr --json closedByPullRequestsReferences --jq '.closedByPullRequestsReferences[].number'
gh pr view <pr> -R av1155/houndarr --json body,files --jq '.body, .files[].path'
```

Bullets are short and in plain words on purpose, so they never hold the expected text. Read the PR and the code it changed at `RV_SHA` before writing anything about the row. The bullet says what a user should notice; the code says what to look for.

## 2. Runtime changes with no bullet

Bot bumps and other commits without a bullet can still change what ships:

```bash
git -C "$RV_WT" log --format='%h %s' "$RV_RANGE"
git -C "$RV_WT" diff --stat "$RV_RANGE" -- Dockerfile pyproject.toml uv.lock package.json pnpm-lock.yaml
uv export --frozen --no-dev --no-hashes --no-emit-project | grep -i '^<package>=='
```

A package can stand in the lock twice, split by Python version; the image holds the one whose marker fits its Python. A commit that changes the image's base digest, a runtime dependency (`uv export --no-dev` lists it) or the CSS toolchain becomes a row `R1`, `R2` and so on: P1, owned by every scenario that runs on the image, with g0's image facts (versions and packages) and, for an HTTP client library, the HTTP-boundary probe. The block leaves out what no user would notice, so a commit that changes `src/houndarr` and whose issue and PR no bullet names gets an `R` row too, with its P from section 4. A dev-only, CI, test or docs change gets no row; list it under "No row" with a one-line reason.

## 3. The matrix file

Columns, in this order:

| Column | What goes in it |
|---|---|
| # | the row number, or `R<n>` for a runtime row |
| Line | the bullet's CHANGELOG line at `RV_SHA` |
| Bullet | a short paraphrase, the issue and the PR |
| How to observe | what the code at `RV_SHA` produces when the bullet holds: the log line, row text or message, the route and status, the stored value, each with file:line |
| Control | the side that has to differ, and how: what `RV_PREV_IMAGE` does instead (read with `git -C "$RV_WT" show "$RV_PREV_TAG:<path>"`), a changed copy of the file, or planted data. A check that passes on the previous tag too proves nothing about the row; write `none` and why when no side can differ |
| Fixture | the state the live check needs: instances, mock flags, fault rules, an old database, planted values |
| Coverage | test node ids, each collected (section 6) |
| P | P0, P1 or P2 (section 4) |
| Scen | owning scenario ids, first the one that verifies it live (section 5); `tests only` with the reason when no live check is practical |
| Limits | the part of the bullet the live check does not reach, and the test that holds it; completed from the audits |
| W0 | `ok`, `plan_wrong` (the row was fixed; cite the source) or `unclear` (what the live check must settle) |

Write a string Houndarr's own code must produce in backtick and double quote form, such as `"Database initialized at schema version"`, using only a fragment that appears verbatim in `src/houndarr` at `RV_SHA` and splitting at format placeholders; `expect-check.sh` checks those mechanically (section 7). Third-party lines (uvicorn, httpx, sqlite, aiosqlite) and commands take plain backticks.

The header's target version is `RV_TARGET_VERSION` from `run.env`, the version the bump will set ([full.md](full.md), section 1); the scenarios that need it read the same key.

Skeleton:

```markdown
# Bullet matrix: <run> at <short sha>

Target version: <RV_TARGET_VERSION> (run.env)

[Unreleased] at CHANGELOG.md:<first>-<last>. Rows: <n> (<a> Added, <c> Changed, <f> Fixed, <s> Security), plus <r> runtime rows. P0 <x>, P1 <y>, P2 <z>. Tests only: <rows>.

## Rows
| # | Line | Bullet | How to observe | Control | Fixture | Coverage | P | Scen | Limits | W0 |
|---|---|---|---|---|---|---|---|---|---|---|
| <n> | <line> | <paraphrase> (#<issue>, PR #<pr>) | <expected text as a code string, file:line at the commit> | <what differs where> | <state> | <node ids> | <P> | <scenario ids> | <what is not reached> | <verdict> |

## Runtime rows and no-row commits

## Coverage by scenario
| Scenario | P0 | P1 | P2 |
|---|---|---|---|

## Extra checks
### <scenario id>
<numbered steps for rows no scenario step covers, with commands on that scenario's offsets, network and mock, and an Expect from the code>

## Pre-flight corrections
### <scenario id>
- <file>:<line> says <claim>; the code at <sha or tag> says <correct expectation> (<source path:line>). plan_wrong.

## Ledger test ids
<counts and collect times of $RV_ART/logs/g0-ledger-ids.txt and g0-ledger-browser-ids.txt>
```

Every row appears in the Coverage by scenario table at least once, or as tests only with its reason. At the close, the closing critic's ledger agent reads this file to build the bullet ledger ([roles.md](roles.md)).

## 4. P0, P1, P2

- P0: a failure of the bullet would be P0-shaped (SKILL.md). That covers anything stored or migrated (schema changes, one-time resets and their markers, stored formats the previous tag reads back on rollback), startup, exit codes and crashes, master key handling, credential masking and any other leak, the all-or-nothing behaviour of a destructive action, a serving path a new deployment option opens (a URL base, an auth mode), and every Security bullet.
- P1: what an operator sees or what the engine does: health and error rows, dashboard and Settings state, search order and selection, cooldown bookkeeping, validation messages, and toasts that report a failure.
- P2: wording, narrow UI races, and cases that only a test can reach in practice.

When a bullet fits two classes, take the higher. The GO rule needs every P0 row verified live, and every other row verified live or covered by a passing test with the reason stated.

## 5. Which scenario owns a bullet

| The bullet changes | Owner | Also |
|---|---|---|
| the schema, a migration, a one-time reset or its marker | upgrade | fresh-install (a fresh database writes the marker), rollback, long-jump |
| a value range, a settings key or a stored format that the previous tag reads back | rollback | upgrade |
| a migration branch or table rebuild that only databases from old releases reach, or an orphan repair | long-jump | |
| startup, a configuration error, an exit code, a signal or shutdown | exit-codes | fresh-install (boot lines) |
| master key handling, decryption and the rows a lost key writes | key-loss | |
| setup, the instance dialog (fields, limits, Test Connection, Save) or a style class the image must ship | fresh-install | admin (dialog races) |
| the URL base, proxy auth, trusted proxies | proxy-helm | proxies, sso |
| the reverse proxy guide, a proxy's own headers, the sign-in limit behind it, secure cookies | proxies | proxy-helm |
| the sign-in guide, or signing in through a provider | sso | proxy-helm |
| the start script, `PUID`, `PGID` or `user:`, the Dockerfile's last stage, the compose file, the install pages for Docker, Unraid and from source, backup and restore | install-docker | fresh-install |
| the Helm chart, its Ingress, the Kubernetes page, Flux | install-k8s | proxy-helm |
| the widget address and its key, links from a dashboard, one *arr app or fork, the compatibility page | integrations | engine, on the mock |
| credential masking in rows, the log, `/api/status` or a page; outage, health and error rows; failing cards; Logs page cards and links | outages-masking (its step 15 reads rows an older release stored) | upgrade |
| a log level, or what a debug-level log holds | debug-level | |
| the What's-new modal or how CHANGELOG text renders | whatsnew | |
| an Admin action, the Settings page, toasts, rate-limit messages, Run now responses | admin | |
| how a page looks or works on a phone: a dialog, a message that has to be seen, the menu, a field with the keyboard up, Safari on iOS | phone | admin |
| what a page does after the browser's Back button | g0 (page-cache) | phone (Safari on iOS) |
| search order, selection, tags, rotation, cooldowns, wanted-list walks, snapshot, dashboard or widget counts | engine | |
| offsets and edits while a cycle runs | midcycle | |
| behaviour that depends on a real Sonarr build's API | real-sonarr | engine, on the mock |
| what ships in the image with no bullet (runtime rows) | every scenario on the image | g0 |

Rules:

- The first owner verifies the row live; the others add evidence. A row that only a test can reach in practice (a short write inside one system call, an hour-long streak, a race the tests pin with hooks) is `tests only`, and its reason goes in the Scen column.
- When a row's owner is a conditional scenario that `select.sh` leaves quiet: a P0 row makes the scenario run; a P1 or P2 row runs only that scenario's steps for the row, or stands as covered by tests when a ledger test passes, with the reason stated.
- When no step of the owning scenario reaches a row, write the check under "Extra checks" in the matrix, on that scenario's offsets, network and mock, with its Expect taken from the code. The scenario agent runs it beside its file's steps.

## 6. Test ids for the ledger

g0's ledger step runs the matrix's tests by node id, so a passing, unskipped run of each cited id is what "covered by tests" means for the verdict.

1. For each row, read the tests the bullet's PR added or changed (`gh pr view <pr> -R av1155/houndarr --json files`) and pick those that assert the bullet's behaviour; a test file the PR touched for another reason covers nothing. Never take an id from memory, a docstring or an earlier matrix.
2. Write full node ids, `tests/<path>.py::<test>` or `tests/<path>.py::<Class>::<test>`, one per line: non-browser ids in `$RV_ART/logs/g0-ledger-ids.txt`, ids under `tests/e2e_browser/` in `$RV_ART/logs/g0-ledger-browser-ids.txt`.
3. Collect them before anything relies on them. `-o addopts=` clears the repo's `-q`, so the output lists one collected node id per line. The braces in `${id}[` keep zsh from reading a subscript, and an empty browser file must not reach pytest, which then collects the default suite:

   ```bash
   .venv/bin/pytest -o addopts= --collect-only -q -p no:cacheprovider "@$RV_ART/logs/g0-ledger-ids.txt" > "$RV_ART/logs/g0-ledger-collect.txt" 2>&1; echo "exit $?"
   grep -F 'ERROR: not found' "$RV_ART/logs/g0-ledger-collect.txt"
   while IFS= read -r id; do grep -qxF -- "$id" "$RV_ART/logs/g0-ledger-collect.txt" || grep -qF -- "${id}[" "$RV_ART/logs/g0-ledger-collect.txt" || echo "NOT COLLECTED $id"; done < "$RV_ART/logs/g0-ledger-ids.txt"
   if grep -q . "$RV_ART/logs/g0-ledger-browser-ids.txt"; then
     uv run --frozen --group e2e pytest -o addopts= --collect-only -q -p no:cacheprovider --confcutdir tests/e2e_browser "@$RV_ART/logs/g0-ledger-browser-ids.txt" > "$RV_ART/logs/g0-ledger-browser-collect.txt" 2>&1; echo "exit $?"
   else echo "no browser ids"; fi
   ```

   An id that selects nothing stops collection with `ERROR: not found: <id>` and exit 4, and then none of the other ids collect either (pytest 9.2 at 4f2098c). Fix every such id and collect again until the exit is 0 and no line reads `NOT COLLECTED`. Put the collected ids in the Coverage column.
4. g0's step 7 runs the collected ids and matches them to the reports by full id ([scenarios/g0.md](scenarios/g0.md)). A skipped test covers nothing, whatever its reason.

## 7. W0, the pre-flight audit

W0 reads every claim the run will act on and checks it against the code before any scenario relies on it ([roles.md](roles.md), Pre-flight audit). Start it as soon as the matrix's rows are drafted, and finish it before any scenario starts; g0's automated jobs and the fixture builds run beside it.

### What it checks

- Every matrix row: the How to observe text, its control, its code strings and file:line references, routes and statuses, test ids, fixture preconditions, the P class and the owner.
- In each scenario file the run will use: every Expect line, code string, route, timing or constant, fact about an old release, precondition (can the fixture reach the state the step needs?) and step that relies on an earlier one.
- Whether each check can fail. One that can't gets a control, written into the matrix beside its scenario.
- The facts from [setup.md](setup.md) and [traps.md](traps.md) that a scenario leans on.

Check each claim against the code at `RV_SHA` in `RV_WT`, and claims about an old release against its tag: `git -C "$RV_WT" show "$RV_PREV_TAG:src/houndarr/<path>"`, and the same for `RV_OLDER_TAG` and `RV_LONG_TAG` when the run uses them. The tags arrive with setup's fetch. The code strings are also checked mechanically. With no folder named, `expect-check.sh` checks `RV_SKILL`, which the prefix exports, and only without it the folder above the script (the run folder, for the copy in `$RV_BIN`); name the folder anyway, as below:

```bash
bash "$RV_BIN/expect-check.sh" "$RV_SKILL"
mkdir -p "$RV_TMP/w0-matrix" && cp "$RV_ART/matrix.md" "$RV_TMP/w0-matrix/" && bash "$RV_BIN/expect-check.sh" "$RV_TMP/w0-matrix"
```

Both must end with `0 missing`.

### Verdicts

- `ok`: the code says the same; cite file:line.
- `plan_wrong`: the code says otherwise. Give the correct expectation and its source line. A wrong matrix row is fixed in place, with the W0 column saying so. A wrong line in a skill file gets a correction under its scenario's heading in the matrix's Pre-flight corrections; the scenario agent follows the correction over its file, and the debrief lists it for a change to the skill through its own issue and PR.
- `unclear`: reading cannot settle it (a timing, an old release's behaviour at run time, a third-party server). Write what the live check must show either way; the scenario records which way it went.

### Shards

Split W0 across fresh read-only agents running at once: one per scenario that will run (pair small ones), one for the matrix's rows, one for old-version facts across the run's tags (schema version by tag, the version below which each old tag migrates, request shapes an A/B relies on), and then one refuter that rechecks every `plan_wrong` and `unclear` and a sample of `ok` verdicts, and looks for claims no shard read. Plan for an hour: 57 rows and 16 scenario files took four drafters, nine shards and three refuters 61 minutes.

Shard brief:

> You are W0 shard `<shard>` of Houndarr release verification run `<run>`, read-only. Read `<RV_SKILL>/references/release-matrix.md` section 7, `<RV_ART>/matrix.md`, and `<the files and line ranges of this shard>`. For every claim there (an Expect line, a code string, a file:line, a route and its status, a test id, a constant or timing, a fact about an old release, a fixture precondition, a step that relies on an earlier one), read the code at the commit under test in `<RV_WT>`, and for an old release `git -C <RV_WT> show <tag>:<path>`. Write `<RV_ART>/evidence/w0-<shard>.json`: `{"claims": [{"file": "...", "line": 0, "claim": "...", "verdict": "ok|plan_wrong|unclear", "correct": "...", "source": "<path>:<line> at <sha or tag>"}], "cannot_fail": [{"step": "...", "control": "<a command that shows the check red>"}]}`. Create, start and change nothing else. Return the path and the count per verdict.

The main session merges every `plan_wrong`, `unclear` and `cannot_fail` into the matrix (rows fixed in place, corrections and controls under each scenario's heading), and records in the evidence log each shard's claim counts and its start and end times.

### Later runs: only what changed

The matrix is new each release, so W0 checks all of its rows every run. For the skill's own files it checks only:

- the lines the skill changed since the newest full-tier verdict:

  ```bash
  find ~/houndarr-verify/verdicts -name '*-full-*.md' -exec grep -H '^finished:' {} + | sort -k2 | tail -1
  git -C "$RV_WT" diff <that verdict's commit>..HEAD -- .agents/skills/release-verify/
  ```

- the lines that cite code the release changed: compare `git -C "$RV_WT" diff --name-only "$RV_RANGE" -- src/ tests/` with the paths and code strings each scenario file cites;
- the Pre-flight corrections in that run's `matrix.md` and the edits its `debrief.md` lists, for any that have not reached the skill;
- old-version facts for any tag new to this run;
- `expect-check.sh` over the whole skill.

With no full-tier verdict on the machine, check everything. When `RV_SKILL` points at a skill copy other than the worktree's, diff that copy's history instead.
