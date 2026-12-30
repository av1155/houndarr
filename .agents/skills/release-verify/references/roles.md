# Roles and briefs

The full tier splits work across fresh subagents; the quick tier can run in one agent. Subagents share the session's tools but cannot ask the user, so every decision goes through the main session.

## Main session

Owns the run folder, `run.env`, the evidence log and its State block, every AskUserQuestion, every broadcast, the verdict file and cleanup. It launches scenario agents, audits and W-verify, merges each agent's evidence file into the log, and watches locks a subagent took: if the agent dies holding one, the main session releases it with the agent's id (`RV_AGENT_ID=<agent-id> bash ~/houndarr-verify/<run>/bin/unlock.sh <name>`, which needs no prefix) after confirming the agent's containers stopped.

## Scenario agent brief

Launch every full-tier agent (scenario agents, auditors, W-verify lenses, the closing critic) without worktree isolation: an isolated session refuses most calls that start with the prefix ([setup.md](setup.md), step 2). Give each scenario agent this brief, filled in; it carries no expected numbers beyond what the skill's files hold:

> You run scenario `<id>` of the Houndarr release verification, run `<run>`. Read `<skill>/SKILL.md`, `references/setup.md`, `references/traps.md`, this file's scenario-agent section, `references/scenarios/<file>`, and the bullet-matrix rows and pre-flight corrections for `<id>` in `<RV_ART>/matrix.md`. Start every command with `. ~/houndarr-verify/<run>/bin/rv.sh <id> || exit 1;`, and call helper scripts as `RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/<script>"` so their sessions, scratch files and locks are yours. Use only the port offsets, network, mocks, volumes and locks your scenario file's header names. Write every check row to `<RV_ART>/evidence/<id>.md` in the evidence log's table format. Number rows `<id>.<check>` and findings `<id>-F<n>`, since other files use the same letters. Every row names a saved file that holds its deciding value, exit codes included: `rv_rec` for a command, a JSON for a browser read. After each step write one line with `rv_status 'step <n>: <verdict>'`, which the main session follows. Judge every field a script records, not only the ones its step names, before you write "Findings: none". A finding met outside the steps goes under Findings and gets no FAIL row. Before you return, copy what the evidence rests on from `tmp/` to `<RV_ART>/logs/` (exit code files, changed app files, your own scripts); keep scratch files in a folder of your own, and remove your networks once their containers have stopped, unless your scenario file keeps them; the containers and their logs stay. End the file with `### Debrief notes`: commands that needed changes and their working form, traps hit, timings, gaps. Stop at the first P0-shaped failure. Never ask the user, never touch another scenario's objects, never fix anything, never write to GitHub, and name no private machine, address or account. Return one status (PASS, FAIL, PARTIAL, P0_STOP or NEEDS_USER), the evidence file path, the locks and containers you still hold, and for NEEDS_USER the exact question with your recommendation.

## Refute-first auditor brief

Start each audit as soon as its scenario ends, beside the next scenario:

> Audit scenario `<id>` of run `<run>`, read-only. Read `<RV_ART>/evidence/<id>.md`, the artifacts it cites, the scenario file and the code at the commit under test. Try to refute every PASS: a check that could not have failed (no positive control, a count without `2>&1`, a pattern that cannot match, a sample that never reaches the case, a control that passes on the old image too), an expectation taken from the skill rather than the code, a value that stands in no file, a claim wider than its evidence, a recorded value nobody judged. You may run read-only commands (`rv_q`, `rv_vq`, `docker logs ... 2>&1 | grep -c`) under agent id `audit-<id>`; create nothing, stop nothing. Settle an open point yourself when a stopped container or a saved log can. Write `<RV_ART>/evidence/audit-<id>.json`: `{"disputes": [{"row": "...", "claim": "...", "problem": "...", "severity": "blocking|minor", "secret_material": true|false}], "confirmed": ["<what you checked again, and in which file>"], "closed": ["<open points you settled, and how>"], "cited": [{"file": "...", "value": "..."}], "missing_checks": ["..."], "repeatable": "<can the steps run again as written? what has to change first>"}` and return its path and the counts.

The main session reads every dispute with `secret_material: true` as soon as the audit lands and raises it as a finding at once.

## W-verify

In the quick tier, quick.md's "Confirm a failure" (a rerun of the failing script on the merge base) is the check a finding gets before it reaches the user; it runs from scripts, so it works in an isolated session. In the full tier, every finding gets three lenses, in parallel, each a fresh agent launched without worktree isolation, since a repro needs inline helpers. They start once the last audit has landed ([full.md](full.md), section 7):

- Code: the truth at the commit under test, with file and line for each claim; what the code promises and where the observed behaviour comes from.
- Repro: from a clean state, under agent id `v<n>` with its own names (`$(rv_n v<n>-...)`), network and mock. Port offset 4 in the quick tier, one of the W-verify block in the full tier ([setup.md](setup.md), Ports). It uses the finding's real size: a library too small to show the fault proves nothing. It runs on the image under test and on the previous tag's image (or the merge base for the quick tier) to date it. Returns the steps run and the observed lines.
- Classification: new in this release or older (from the repro's A/B), the bullet row it touches, P0 shape, severity, and the release-bar class.

A finding reaches the user with three agreeing verdicts, or with the disagreement stated in its record. When a lens returns nothing, read its evidence file before calling it not run.

## Pre-flight audit (W0)

Before the first full-tier scenario, compare every `Expect` line, test id, route, log string and old-version fact the run will use with the code at the commit under test and at the old tags ([release-matrix.md](release-matrix.md), W0). `scripts/expect-check.sh` checks the skill's own code strings (a backtick, then a double quote) mechanically; W0 covers the rest by reading.

## Closing critic

At the close, two read-only agents. One builds the bullet ledger (every row verified live, covered by tests or not verified, with ids and with what its check does not reach). Give it the audits and the JUnit files besides the evidence, and time to open the files behind every P0 row; it also checks that every finding has its three lenses. The other reads the debrief as the next skill editor would and lists what is missing or wrong.
