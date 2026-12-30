---
name: houndarr-changelog
description: How to write a Houndarr changelog entry in plain words. Loads when reading or editing CHANGELOG.md or VERSION. Covers the reader (a home server owner who doesn't read code), one short sentence per entry, when a setting may be named, required actions, security fixes, grouping, what to leave out, the exact format the app can show, and proving each entry before it goes in.
paths:
  - "CHANGELOG.md"
  - "VERSION"
---

# Houndarr changelog conventions

One text serves three places: `CHANGELOG.md`, the GitHub release page and
the `What's new` dialog in the app. Its reader copied a compose file,
runs Houndarr next to Sonarr and Radarr, and doesn't read code. Whoever
wants the detail follows the link at the end of the entry.

Reading only the entry, that person must be able to tell what changed,
whether it affects them, and what they have to do. This test comes
before every number below.

## Writing an entry

1. **One short sentence.** Aim for 10 to 20 words and never go over 25,
   without the reference. Add a second sentence only to say who is
   affected, how they noticed, or what to do. There is no minimum.
2. **Say what the reader sees or can do**, in the present tense and as a
   full sentence: `X no longer ...`, `X now ...`, `You can now ...`.
3. **For a fix, name the symptom.** `no longer` often says all of it, and
   `instead of` may name the old behaviour in a few words. Leave out the
   cause and how it was fixed.
4. **Everyday words.** Leave out log text, HTTP codes, API paths, header
   names, database columns, schema numbers, library names and anything
   from the source. `The log says what to fix` beats the log line.
5. **Name a variable, file or address only when the reader has to set,
   remove or look for it.** Backticks are for what the reader types;
   on-screen names are written as they appear, without backticks.
6. **One entry per thing the reader notices**, even when it took several
   fixes. Keep every number: `(#12, #34)`. Never hide a required action
   or a security fix inside another entry, and never write `various
   fixes`.
7. **Say who is affected** when it isn't everyone: `On Readarr, ...`,
   `On phones, ...`, `With proxy sign-in, ...`.
8. **Order by reach.** In each section, required actions come first, then
   what affects the most people.

Too short is a mistake too. `Tag filter fix` tells the reader nothing;
`On Readarr, tag filters now work for upgrade searches` does.

### Required action

When some users have to do something, start the entry with
`**Action required for <who>:**`, for example `**Action required for some
reverse proxies:**`, and put it first under `Changed`. Keep those two
words: update tools such as ShipLog look for them. Say what to do,
what happens otherwise and exactly who is meant, in at most three short
sentences, and link the guide. If it is true, say that everyone else can
skip it. No other entry gets a bold opening. Don't write `Breaking` in a
minor or patch release: it promises a major version.

A database update needs an entry only when the reader can't go back to
the previous version afterwards. Say that, and nothing about schemas.

### Security fixes

Say what someone could do and who is at risk, then give the CVE number
with a link to its public page (`https://osv.dev/vulnerability/CVE-...`).
When the most serious one works without signing in, add `Update soon` to
it. Don't explain the attack. The number stays in the entry even when the
linked page has it.

## What to leave out

- Refactors, tests, CI, docs, and dependency updates nobody notices. A
  workflow change that alters what a release ships (signatures, image
  contents) does count.
- A bug that never shipped. If the last release didn't have it, fold the
  fix into the entry of the feature it belongs to.
- An error that only a hand-made request can cause, unless it is a
  security fix.
- More than one entry about log wording per release.
- A rare slip with a small effect, such as an odd message after a typo.

## Words to avoid

- `Various bug fixes`, `minor improvements`, `improved`, `enhanced`,
  `better`: name the change.
- `Seamlessly`, `robustly`, `significantly`: say how much, or drop it.
- `We added`, `We fixed an issue where`, and marketing of any kind.
- Semicolons that join two facts. Split the entry or cut one half.
- Em dashes (project-wide rule).

## Examples

Real entries, before and after.

A plain fix:

- Before: `The message after a refused password change scrolls into view;
  on a phone it appeared below the visible part of the page. (#1069)`
- After: `On phones, the message after a refused password change is no
  longer hidden below the screen. (#1069)`

Four entries about one thing:

- Before: ``A missing or cutoff list the \*arr refuses gives a one-line
  error row such as `missing list fetch failed: HTTP 401 from <path>`,
  without the request URL. (#992)`` and three more like it.
- After: `When Sonarr or another app refuses a request, the dashboard and
  the logs now show one short line instead of a long error text. (#992)`

A setting the reader can act on:

- Before: ``An empty or non-numeric `WEB_CONCURRENCY` no longer stops
  Houndarr from starting. (#991)`` beside a second entry on workers.
- After: ``Setting `WEB_CONCURRENCY` no longer makes Houndarr search more
  often than your settings allow, or fail to start. The variable is now
  ignored, so you can remove it. (#991)``

Releases up to 1.14.0 keep their old, longer style. Don't copy it and
don't rewrite them.

## Proving an entry

Every entry must be backed by a PR-body sentence, a diff fragment or a
source `file:line`. Don't draft from PR titles, commit messages or
memory. Keep the proof out of the entry. The bump skill
(`.agents/skills/bump/SKILL.md`, section 3b) checks it again before a
release.

- Keep the PR's meaning, not its vocabulary. If it changes only the
  default for new instances, the entry says so in plain words.
- `Now`, `no longer` and `instead of` compare with the **last release**,
  not with main.
- A shorter entry must still be true. Read it once more as a claim: does
  it hold for every app, setting and order it seems to cover, and does it
  name the right people?
- Before you cut a detail, make sure the linked issue or pull request
  has it. If it doesn't, add it there first.

## Format

- One line per entry, starting with `- ` under a `###` heading and ending
  in `(#N)` or `(#N, #M)`. The number may be an issue or a pull request.
- Headings, in this order: `Added`, `Changed`, `Deprecated`, `Removed`,
  `Fixed`, `Security`. Leave out empty ones.
- Links are written `[text](url)`. Bold and backticks work.
- The app drops or garbles everything else without a warning: `* `
  bullets, bullets under bullets, `####` headings, a summary under the
  version heading, or a second line that isn't indented. A bare `#N` or a
  bare URL stays plain text there. Text after the date in a version
  heading hides the whole release from the dialog.
- A block ends with `---` between blank lines. A `---` inside a block
  cuts the GitHub release notes off there.
- Escape the star in `\*arr`.

The file always starts with an `## [Unreleased]` block. The entry goes in
with the pull request that ships the change, and `/bump` later turns the
block into `## [X.Y.Z] - YYYY-MM-DD` and adds a fresh empty one.

`version-check.yml` checks headings, dates and separators on every pull
request that touches `VERSION` or `CHANGELOG.md`; `release.yml` checks
that the tag has its block and copies it to the GitHub release. Neither
checks wording or length.
