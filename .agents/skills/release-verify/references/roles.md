# Roles and briefs

The full tier splits work across fresh subagents; the quick tier can run in one agent. Subagents share the session's tools but cannot ask the user, so every decision goes through the main session.

## Main session

Owns the run folder, `run.env`, the evidence log and its State block, every AskUserQuestion, every broadcast, the verdict file and cleanup. It launches scenario agents, audits and W-verify, merges each agent's evidence file into the log, and watches locks a subagent took: if the agent dies holding one, the main session releases it with the agent's id (`RV_AGENT_ID=<agent-id> bash ~/houndarr-verify/<run>/bin/unlock.sh <name>`, which needs no prefix) after confirming the agent's containers stopped.

## Scenario agent brief

Launch every full-tier agent (scenario agents, auditors, W-verify lenses, the closing critic) without worktree isolation: an isolated session refuses most calls that start with the prefix ([setup.md](setup.md), step 2). Give each scenario agent this brief, filled in; it carries no expected numbers beyond what the skill's files hold:

> You run scenario `<id>` of the Houndarr release verification, run `<run>`. Read `<skill>/SKILL.md`, `references/setup.md`, `references/traps.md`, this file's scenario-agent section, `references/scenarios/<file>`, and the bullet-matrix rows and pre-flight corrections for `<id>` in `<RV_ART>/matrix.md`. Start every command with `. ~/houndarr-verify/<run>/bin/rv.sh <id> || exit 1;`, and call helper scripts as `RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/<script>"` so their sessions, scratch files and locks are yours. Use only the port offsets, network, mocks, volumes and locks your scenario file's header names. Write every check row to `<RV_ART>/evidence/<id>.md` in the evidence log's table format, save decisive reads with `rv_rec`, and end the file with `### Debrief notes`: commands that needed changes and their working form, traps hit, timings, gaps. Stop at the first P0-shaped failure. Never ask the user, never touch another scenario's objects, never fix anything, never write to GitHub. Return one status (PASS, FAIL, PARTIAL, P0_STOP or NEEDS_USER), the evidence file path, the locks and containers you still hold, and for NEEDS_USER the exact question with your recommendation.

## Refute-first auditor brief

Start each audit as soon as its scenario ends, beside the next scenario:

> Audit scenario `<id>` of run `<run>`, read-only. Read `<RV_ART>/evidence/<id>.md`, the artifacts it cites, the scenario file and the code at the commit under test. Try to refute every PASS: a check that could not have failed (no positive control, a count without `2>&1`, a pattern that cannot match, a sample that never reaches the case), an expectation taken from the skill rather than the code, a value that exists only inline, a claim wider than its evidence. You may run read-only commands (`rv_q`, `rv_vq`, `docker logs ... 2>&1 | grep -c`) under agent id `audit-<id>`; create nothing, stop nothing. Write `<RV_ART>/evidence/audit-<id>.json`: `{"disputes": [{"row": "...", "claim": "...", "problem": "...", "severity": "blocking|minor", "secret_material": true|false}], "missing_checks": ["..."]}` and return its path and the counts.

The main session reads every dispute with `secret_material: true` as soon as the audit lands and raises it as a finding at once.

## W-verify

In the quick tier, quick.md's "Confirm a failure" (a rerun of the failing script on the merge base) is the check a finding gets before it reaches the user; it runs from scripts, so it works in an isolated session. In the full tier, every finding gets three lenses, in parallel, each a fresh agent launched without worktree isolation, since a repro needs inline helpers:

- Code: the truth at the commit under test, with file and line for each claim; what the code promises and where the observed behaviour comes from.
- Repro: from a clean state, under agent id `v<n>` with its own names (`$(rv_n v<n>-...)`), network and mock. Port offset 4 in the quick tier; in the full tier offset 1 or 2 once g0 has ended, or the own offset of a scenario that has ended, never offset 4, which proxy-helm holds ([setup.md](setup.md), Ports). It runs on the image under test and on the previous tag's image (or the merge base for the quick tier) to date it. Returns the steps run and the observed lines.
- Classification: new in this release or older (from the repro's A/B), the bullet row it touches, P0 shape, severity, and the release-bar class.

A finding reaches the user with three agreeing verdicts, or with the disagreement stated. When a lens returns nothing, read its evidence file before calling it not run.

## Pre-flight audit (W0)

Before the first full-tier scenario, compare every `Expect` line, test id, route, log string and old-version fact the run will use with the code at the commit under test and at the old tags ([release-matrix.md](release-matrix.md), W0). `scripts/expect-check.sh` checks the skill's own code strings (a backtick, then a double quote) mechanically; W0 covers the rest by reading. Finish W0 before scenarios start: in the 1.14.0 run, scenarios that started before it met several of its corrections on their own.

## Closing critic

At the close, two read-only agents: one builds the bullet ledger from the evidence (every row verified live, covered by tests or not verified, with ids), and one reads the debrief as the next skill editor would and lists what is missing or wrong.
