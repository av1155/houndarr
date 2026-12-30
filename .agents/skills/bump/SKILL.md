---
name: bump
description: Bump Houndarr version and prepare a release PR. Promotes the Unreleased CHANGELOG block to a versioned block, runs quality gates, opens the PR. Use when the user asks to bump the version, prepare a release, or run /bump. Trigger phrases include bump, release, version bump, prepare release.
---

# Bump Version and Release

Prepare a release PR following the Houndarr versioning workflow.

Houndarr follows Keep a Changelog 1.1.0: every shipped PR adds a bullet under `## [Unreleased]` as part of its own commit, so by the time bump runs, the upcoming release's bullets are already in the file. This skill's job is to **promote** the Unreleased block to a versioned block, not to draft one from PR titles.

The user's argument is the version bump kind: `patch`, `minor`, or an explicit `X.Y.Z`.

## 0. Check the Release Verification

Find the newest full-tier verdict file of the `release-verify` skill (`/bin/ls -t ~/houndarr-verify/verdicts/*-full-*.md`, so an `ls` alias such as eza cannot break it, keeping only files with a `tier: full` line). Its `verdict:` line must read GO or GO WITH NOTES, and `git diff --name-only <its commit>..origin/main` may list only docs paths (`docs/**`, `**/*.md` except `CHANGELOG.md`, `website/**`, `.claude/**`, `scripts/marketing/**`); `CHANGELOG.md` ships in the image and renders in the What's-new modal, so a change to it needs the release-verify quick tier's `whatsnew-render` check on origin/main first. If there is no such file or either check fails, ask the user through AskUserQuestion whether to run the full tier first or go on; do not decide alone.

## 1. Read Current Version

```
cat VERSION
```

Note the current version (plain X.Y.Z, no `v` prefix).

## 2. Calculate New Version

- `patch`: increment patch (e.g. 1.6.5 → 1.6.6)
- `minor`: increment minor, reset patch
- Explicit `X.Y.Z`: use as-is

Validate the new version is greater than the current one.

## 3. Verify the Unreleased Block

### 3a. Refuse to bump an empty Unreleased

```
awk '/^## \[Unreleased\]$/{found=1; next} found && /^## \[/{exit} found{print}' CHANGELOG.md
```

If the extracted block contains nothing more than the trailing `---`, stop with `"## [Unreleased] is empty. Nothing to release."` and do not touch VERSION or CHANGELOG.

### 3b. Verify every bullet's claim before promoting

**Mandatory.** A bullet's `(#N)` often names the issue, not the PR that closed it, so resolve every reference in the Unreleased block to its PR first:

```bash
gh issue view N --repo <owner>/<repo> --json closedByPullRequestsReferences --jq '.closedByPullRequestsReferences[].number'
```

An empty result means N is itself a PR, or an issue no PR closed; use N as is. Then, for every PR:

```bash
gh pr view N --repo <owner>/<repo> --json title,body
gh pr diff N --repo <owner>/<repo> | head -400
```

For any bullet that claims behavior (a default, a UI element, a message, who is affected), read the relevant source file and pin the claim to a specific `file:line`. Keep the PR's meaning in everyday words, and keep the proof out of the bullet. Every bullet must be defensible with a concrete reference; if you cannot cite one, rewrite or drop the bullet. A short bullet easily claims too much: check that it holds for every app, setting and search order it seems to cover.

Readers upgrade from the previous release, so check every "instead of", and any other before-and-after claim, against the previous tag (`git describe --tags --abbrev=0 origin/main`) rather than against main: `git show v<prev>:<path>` shows what the tag shipped, and `git log -S '<string>' v<prev>..origin/main` shows when it changed. Rewrite a bullet whose old behavior existed only on main between releases against what the previous tag shipped, or drop it.

Then run a coverage pass: read `git log --oneline v<prev>..origin/main` and list every change a user would notice that has no bullet. Changes the `houndarr-changelog` skill tells you to leave out don't count. Draft a bullet for each, verify it the same way, and show the drafts with the promotion plan in step 4.

### 3c. Final filter and language pass

Keep only user-facing entries (Added, Changed, Fixed, Removed, Deprecated, Security). Drop CI/refactor/test-only/docs-only/chore/dep-bump-without-impact entries.

If no user-facing entries remain, report `"No user-facing changes in Unreleased. Nothing to release."` and stop.

Language pass: hold every bullet against the `houndarr-changelog` skill, and rewrite it when

- a home server owner who doesn't read code couldn't tell from it what changed, whether it affects them and what to do;
- a sentence is longer than 25 words, or a second sentence does more than say who is affected, how they noticed, or what to do;
- it names a variable, file or address the reader doesn't have to change or look for, or any log text, HTTP code, API path, schema number or library;
- it uses a banned phrasing, a semicolon that joins two facts, an em dash or past-tense narration.

Merge bullets that describe one thing a reader notices, and keep all their numbers. Put a bullet marked `**Action required for ...:**` first under `Changed`, and order the rest of each section by how many people it affects. Use markdown `[text](url)` for links.

Then check every bullet you rewrote or merged again as in 3b: a shorter sentence easily loses the condition that made it true.

## 4. Present the Promotion Plan for Review

Show the planned CHANGELOG.md unified diff. Wait for approval. Do not proceed without confirmation.

## 5. Create Branch and Tracking Issue

```
git fetch origin
git checkout -b chore/bump-X.Y.Z origin/main
gh issue create --title "chore: bump version to X.Y.Z" \
  --label "type: chore" --label "priority: medium" \
  --body "Release X.Y.Z with <brief summary of user-facing changes>."
```

## 6. Update VERSION File

Write the new version (single line, no `v` prefix).

## 7. Promote Unreleased in CHANGELOG.md

Rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD` and insert a fresh empty Unreleased block at the top.

## 8. Run Quality Gates

```
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m mypy src/
.venv/bin/python -m bandit -r src/ -c pyproject.toml
```

## 9. Commit and Push

```
git add VERSION CHANGELOG.md
git commit -m "chore: bump version to X.Y.Z"
```

Then push, as a command of its own:

```
git push -u origin HEAD
```

## 10. Create PR

```
gh pr create --title "chore: bump version to X.Y.Z" --body "..."
```

After merge, remind the user to run `git tag vX.Y.Z` and then `git push origin vX.Y.Z` to trigger docker.yml, release.yml, and chart.yml.

## 11. Verify the Tag Push

The tag fires docker.yml and release.yml independently. docker.yml attaches the provenance bundle to the release that release.yml creates, so that upload can fail *after* the image is already on GHCR. The result is a release that looks complete sitting beside a red workflow run, which is easy to miss.

```
gh run list --workflow=docker.yml --limit 1
gh release view vX.Y.Z --json assets --jq '.assets[].name'
gh attestation verify oci://ghcr.io/av1155/houndarr:vX.Y.Z --repo av1155/houndarr
```

Expect a green run, a `houndarr-vX.Y.Z.sigstore.json` asset on the release, and a verify that reports a matching provenance attestation. If the asset is missing, re-run the failed docker.yml job rather than re-tagging.
