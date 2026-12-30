---
name: release-verify
description: Rerun Houndarr's release verification from this skill's files alone. Quick tier (about 15 minutes) before merging a PR that touches risky paths, with checks picked from the paths it changes; full tier before every version bump, which also runs every documented install method and integration (Docker, Compose, Unraid, Podman, from source, Kubernetes, Helm, Flux, reverse proxies, sign-in providers, Homepage, real *arr apps), ending in GO, GO WITH NOTES or NO-GO and a debrief. Use when asked to verify a release or main before the bump, run the pre-merge or pre-bump check, test every setup method, re-verify after fixes merge, or decide GO/NO-GO. Triggers on release verification, verify before the bump, pre-merge check, risky PR, release check, setup methods, install methods, GO/NO-GO, quick tier, full tier.
---

# Release verification

Two tiers, one run folder per run:

- The quick tier runs before merging a PR whose diff fires a check beyond `just-check` in `scripts/triggers.tsv`, from a worktree at the PR's head commit. About 15 minutes when every trigger fires. Read [references/quick.md](references/quick.md).
- The full tier runs before every `/bump`, on the release commit once every issue that holds the bump is closed: every recurring scenario, every install method and integration the docs name (`scripts/methods.tsv` lists what can't run here, and why), and checks built from the `[Unreleased]` block. About 4.5 hours, mostly in parallel lanes. Read [references/full.md](references/full.md), then the scenario files it names.

Start with [references/setup.md](references/setup.md) for either tier: the run folder, `run.env`, worktree, image, fixtures, ports, locks and cleanup.

Every helper script sources the run's `rv.sh` itself, so it is called as `bash ~/houndarr-verify/<run>/bin/<script>` with no prefix; set `RV_AGENT_ID=<agent-id>` before `bash` to run it under the caller's agent id. Seven are sourced after the prefix instead and serve the full tier only: `dialog.sh`, `edit.sh`, `form.sh`, `logs-cards.sh`, and one scenario's functions each in `engine-steps.sh`, `outages.sh` and `real-sonarr.sh`. Inline helpers (`rv_q`, `rv_lock` and the rest) need this prefix at the start of the Bash call:

```bash
. ~/houndarr-verify/<run>/bin/rv.sh <agent-id> || exit 1;
```

which loads the run's parameters, gives the agent its own body file, cookie jars and browser session, and moves the shell into the worktree; after it, a script is `bash "$RV_BIN/<script>"`.

A Claude Code session isolated in a worktree refuses most Bash calls that source a file: it refused the prefix followed by git, uv, `playwright-cli eval` or inline helpers such as `rv_port`, and let only a few through, so treat the prefix as unavailable there. The quick tier uses only script calls, so it runs in an isolated session. The full tier uses inline helpers throughout, so its main session, scenario agents, auditors and W-verify lenses run in sessions that are not isolated in a worktree.

## Working rules

- Many people run Houndarr, so being careful comes before being fast. Skip or shorten no check to save time, and keep every fix within the scope guard of AGENTS.md.
- Ask for downloads once, at the start, with the whole list.
- Every browser method is welcome: the iOS Simulator, this Mac's Safari, Claude in Chrome, playwright-cli and axe.
- A home lab is used only when the user offers it for this run, on test machines made for it, never on a machine or data a running Houndarr uses. Ask before each write to a host and delete the test machines at the end.
- Findings go into one issue and one pull request per batch, and hold the bump by the release bar below ([references/evidence.md](references/evidence.md), Issue drafts).

## Hard rules

- Verify, never fix. During a run change no tracked file in any checkout, and never bump, tag, push, merge, release or open a PR. A fix goes to a separate session through a handoff prompt ([references/evidence.md](references/evidence.md)).
- Nothing goes to GitHub without the user's yes to a draft you showed them. Read-only `gh` calls are fine.
- Work from your own detached worktree at the commit under test, with your own ports, Docker prefix, browser host and run folder. Create Docker objects only through the `rv_*` helpers, which record them in `created.txt`; remove only what that file lists, containers with `docker rm -f -v` (`scripts/cleanup.sh --do`). Never prune, and never stop or remove a container, PID, port or lock you did not create.
- Houndarr databases live in named Docker volumes and are read through helper containers (`rv_q`, `rv_vq`, `rv_snap`): Colima mounts only `$HOME`, never `/private/tmp`.
- Machine-wide resources go behind the locks in `~/.cache/houndarr-locks/`: `e2e-stack`, `chrome` (one walk at a time), `safari` (one automation window at a time), `simulator` (one simulated iPhone at a time), `fixture-<tag>`. A held lock is never removed; wait, then ask.
- Never print, save or paste a master key, a real API key or password, or the widget key. No evidence, ledger or debrief names a private machine, address or account; those stay in `run.env`. Settings queries name their keys with `key = '<key>'` or `key IN (...)`, use `LIKE` only for the one-time `v..._complete` markers and never widen one with `OR`, `NOT` or `UNION`. `rvdb.py` refuses the usual widenings of a settings query and is no security boundary, so name the keys yourself. Debug-level logs are counted with `grep -c` straight from `docker logs` and never printed, saved or attached.
- Read container logs with `docker logs <c> 2>&1` (the app logs to stderr) and count literals with `grep -cF`. Every count that must be 0 has a positive control from the same source at the same step.
- A foreground Bash call ends at about 170 s whatever its `timeout`, and at 120 s without one. Cap each wait at 150 s of wall clock and end it early when the container stops. Start longer work with `run_in_background`, let it write its exit code to a file, and wait for that file.
- Browsers open each server under its own host name, `<label>.<RV_HOST>.localhost:<port>`, never plain `localhost` (cookies ignore ports). In Claude in Chrome work only in tabs you open, never type real credentials, and never trigger a native alert, confirm or prompt ([references/traps.md](references/traps.md)).
- Stop at the first P0-shaped failure and report it: an upgrade or rollback that fails or loses or alters data, a credential leak, a crash or startup failure, a failing gate.
- Subagents never ask the user. They return a status, and the main session asks through AskUserQuestion, one question at a time, recommendation first.

## Statuses and verdicts

- Check rows: PASS, FAIL, INCONCLUSIVE, NOT RUN (with the reason), KNOWN #<n>. Agents return PASS, FAIL, PARTIAL, P0_STOP or NEEDS_USER.
- A check that fails the way an open issue describes is KNOWN #<n> while `gh issue view <n> -R av1155/houndarr --json state -q .state` prints `OPEN`, and a FAIL once the issue is closed. In the quick tier a KNOWN row counts toward GO WITH NOTES, never GO. In the full tier its open issue holds the bump, so the verdict is NO-GO while the issue is open; GO WITH NOTES with a KNOWN row is a quick-tier outcome. An outcome with no issue behind it is never KNOWN: record it as an observation and classify it under the release bar on every run.
- A quick-tier failure counts against the PR only once the same check passes on the merge base (quick.md, "Confirm a failure").
- Every finding goes through W-verify ([references/roles.md](references/roles.md)) before it reaches the user. An audit dispute that names secret material is raised as a finding at once, whatever severity the auditor gave it.
- The release bar is the stopping rule. A finding holds the bump when it is new in the release, severe (a failed upgrade or rollback, data loss, a password leak, a crash) or older and of medium severity or worse. Older low-severity findings go on the after-release list. Every open issue holds the bump, except one the user has named as not holding this release.
- The run ends with GO, GO WITH NOTES or NO-GO by the rule in [references/evidence.md](references/evidence.md), a verdict file in `~/houndarr-verify/verdicts/`, a closing report and a debrief. A full-tier NO-GO needs a second round once the fixes are merged ([references/full.md](references/full.md), section 9). The bump stays the user's call.

## Files

| File | Read when |
|---|---|
| [references/setup.md](references/setup.md) | starting any run |
| [references/quick.md](references/quick.md) | running the quick tier |
| [references/full.md](references/full.md) | running the full tier |
| [references/scenarios/](references/scenarios/) | running or auditing one full-tier scenario |
| [references/release-matrix.md](references/release-matrix.md) | building the full tier's bullet matrix and pre-flight audit |
| [references/roles.md](references/roles.md) | briefing a scenario agent, an auditor or W-verify |
| [references/evidence.md](references/evidence.md) | writing the evidence log, a finding, the verdict, an issue draft or the debrief |
| [references/traps.md](references/traps.md) | before using Docker, zsh, a browser tool, Helm or kind, and whenever a command misbehaves |
| `scripts/` | helpers; each file's header gives its usage, exit codes and pass rule |
