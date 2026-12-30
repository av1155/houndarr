# Evidence, findings, verdict and reports

Load the evidence-driven-engineering skill before wording a finding, a cause or a completion claim. Label every material claim verified, strongly supported, hypothesis, assumption or unknown, and never upgrade a label by restating it.

## Evidence log

`RV_LOG` (default `~/houndarr-verify/<run>/art/evidence.md`). Create it in setup with this skeleton; the main session is its only writer, and scenario agents write `$RV_ART/evidence/<id>.md`, which the main session merges.

```markdown
# Houndarr <tier> verification of <short sha> (<run>)

## State
Updated: <UTC>
- Checks or scenarios: <id> PASS, <id> running (next: step N), <id> not started
- Containers (rv_cleanup lists the same): ...
- Volumes, networks, images: ...
- Background processes: none (or PID, command, port, output file)
- Locks held: none
- Open findings and pending decisions: ...
- Next step: ...

## Setup facts
Worktree HEAD, range, image ids (under test, previous, older, long-jump), Python and SQLite in the image, LAN IP, tool versions, fixture manifests used.

## <check or scenario id> <title>
| Check | Rows | Command or action | Observed (verbatim excerpt or artifact path) | Verdict |
|---|---|---|---|---|
| g0.5a | | `bash ~/houndarr-verify/<run>/bin/fresh-boot.sh` | `PASS  key-lines: generated x1 at line 9, loaded at line 14` (logs/g0-fresh-boot.txt) | PASS, verified |

Result: PASS, FAIL, PARTIAL or NOT RUN (one line why).

## Findings
## Observations
## Bullet ledger (full tier: a link to art/ledger.md)
## After-release list
```

A row's id is `<scenario>.<check>` in the full tier, `<check>.<n>` in the quick tier. Every row names a file that holds its deciding value, exit codes included; without one the row does not count:

- a command: `rv_rec <label> <command>`, which keeps the command, its time, output and exit code in `$RV_ART/logs/<label>.txt`;
- a browser read: a JSON in `$RV_ART/logs/`;
- a screenshot, only for what it visibly shows.

Paste the decisive line beside the path. Never paste a debug-level log line or a secret.

A count of 0 needs its control on the same surface at the same step: a page that shows no masked URL either proves nothing about the password. "0 restarts" proves nothing on a container without a restart policy. A check that passes on the old image too proves nothing about a change.

Row verdicts are [SKILL.md](../SKILL.md)'s: PASS, FAIL, INCONCLUSIVE, NOT RUN (with the reason) and KNOWN #<n>, for which you record the issue state you read. An outcome that is neither goes under Observations. Ledger statuses, one for each matrix row, so a bullet that stands for several fixes gets several: verified live (check ids), covered by tests (test node ids that passed, not skipped, in this run's junit), not verified (why).

## Findings

Record each finding before deciding anything about it:

```markdown
### <scenario>-F<n> <one-line title>
- Where: check or scenario id, bullet row.
- Repro from a clean state: numbered steps, with the run's names and offsets.
- Expected (and its source: code line at the commit, docs, CHANGELOG bullet) and observed (verbatim).
- Age: present on the previous tag's image or the merge base? How it was checked.
- Severity: blocker, high, medium or low, and why.
- Release bar: holds the bump (new in this release | severe | older, medium or worse) or after-release list (older, low).
- Evidence: paths. Confidence: verified, strongly supported or hypothesis.
- W-verify: the verdicts of the code, repro and classification lenses (roles.md), and where they disagree.
- Recommendation, and the user's decision.
```

Before calling engine behaviour (order, distribution, cooldowns, rotation) a bug, take it through the verify-algorithms skill. Check the falsifier first: rerun from a clean state and read the expected text in the code at the commit under test, not only in this skill.

Ask the user at once about anything P0-shaped. Batch the rest into AskUserQuestion at a natural pause, one decision per question, recommendation first, with options such as "fix it before the release", "after-release list", "release-note line", "not a bug". Say which release-bar class the finding falls in, and that every open issue holds the bump.

## Verdict

Full tier:

- NO-GO when any of these holds: an issue is open that the user has not named as not holding this release; a finding that holds the bump is undecided or unfixed; a P0 bullet row fails live, or cannot be verified live and no passing test covers it; G0 fails after one rerun of a single browser case; the image fails to build, start healthy or pass either smoke script; an upgrade path (previous tag, long jump, older tag when run) fails to start, loses or alters data beyond the documented resets, or leaves integrity or foreign-key errors; the previous tag fails to start or work on the new schema; a password appears in a new row, the log, `/api/status` or a page where the release masks it; Trivy finds a fixable HIGH or CRITICAL; `methods-check.py` fails, or a documented install method or integration was not run without a reason the user has accepted.
- GO WITH NOTES when only findings below the release bar remain and the user has decided each one (after-release list, release-note line, not a bug).
- GO when every P0 row is verified live, every other row is verified live or covered by a passing test with the reason stated, every documented setup was run or has its accepted reason, and nothing is open.

A NO-GO names what has to run again ([full.md](full.md), section 9).

Quick tier: GO, GO WITH NOTES or NO-GO by [quick.md](quick.md), section 5.

The verdict file is `~/houndarr-verify/verdicts/<sha12>-<tier>-<run>.md`, written by the main session last, starting with these lines so the bump skill can read them:

```
verdict: GO WITH NOTES
tier: full
commit: <full sha>
range: <range>
run: <run>
finished: <UTC>
evidence: <RV_LOG path>
open: <full tier: every open issue, since each holds the bump; quick tier: the open issues behind its KNOWN rows; or none>
```

followed by the reasons, one line each.

## Issue drafts

Only with the user's yes, and only after showing the draft through AskUserQuestion. Group the findings into few batches by the part they touch, such as the app, the setup guides with the chart, and this skill: one issue and one pull request per batch. Follow the repo's issue rules: title `type: short imperative description` (lowercase, no period); exactly one `type:` and one `priority:` label; a body with What, Why, Proposed change, Acceptance criteria and Out of scope; the maintainer's voice from AGENTS.md's Public-Facing Voice (no finding ids, no audit narration, no tool recitals, no em dashes). Write the body to a file with the Write tool and file it with `gh issue create -R av1155/houndarr --title "<title>" --label "type: <type>" --label "priority: <priority>" --body-file <file>`. Nothing secret, and nothing from a debug-level log, goes in the body.

Then write a self-contained prompt for a separate fix session and give it to the user: the issue number, the repro with names and offsets the fixer can reuse, the evidence paths, the expected behaviour and acceptance criteria, which check of this skill re-verifies the fix, and that the fixer works in its own worktree and ports. The prompt also carries the rules for a fix:

- it goes through the skills it needs: fix-issue, end-to-end and build-loop for the work, evidence-driven-engineering for its claims, find-docs for a library, and security, python or verify-algorithms where they apply;
- the user sees every changelog line and screenshot that changes before the merge;
- progress reports stay short.

Fix nothing in the verification session.

## Closing report and debrief

Closing report to the user, short:

1. Each check or scenario: PASS, FAIL, PARTIAL or NOT RUN, one line, with the evidence path.
2. Full tier: the bullet ledger's totals and every row not verified live, with why.
3. Findings with their release-bar class and the user's decision; the after-release list.
4. What could not be verified, and why.
5. The verdict, its reasons and the verdict file path. The bump stays the user's call.
6. Cleanup: what was removed and what was kept.

Debrief, before the verdict file, at `$RV_ART/debrief.md` (by default `~/houndarr-verify/<run>/art/debrief.md`), written for whoever improves this skill: commands that needed changes (with the working form), traps hit, real timings per check and scenario, gaps no tool closed, what each check caught or only confirmed, the checks that could not fail, and the expectations a scenario corrected. Order it by skill file, one bullet per edit, so it can be worked off. Changes to the skill go through their own issue and PR, never inside a verification run.
