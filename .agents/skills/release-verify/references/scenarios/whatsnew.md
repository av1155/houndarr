# What's-new preview

| Field | Value |
|---|---|
| Id | `whatsnew` |
| Runs | every full run; N/A (record NOT RUN with the reason) when `[Unreleased]` has no bullets |
| Inputs from other scenarios | none. It needs setup's image `RV_IMAGE` (the mock and the database helpers run from it), the previous tag's fixture ([setup.md](../setup.md), Fixtures), built with this run's `RV_PASS`, and `RV_TARGET_VERSION` in `run.env`, the version the bump will set |
| Port offsets | 16 (What's-new preview): browsers open `$(rv_bhost preview 16)` (host label `preview`), curl and Python use `$(rv_url 16)` |
| Network and mocks | `$(rv_n wn-net)`, with `$(rv_n wn-mock)` (`--items 200 --seed 42`) under the fixture's alias `fixture-mock`, so the copied instances reach this scenario's mock and nobody else's |
| Volumes and fixtures | `$(rv_n wn-vol)`, restored from `$RV_FIXTURES/<RV_PREV_TAG>-lived.tgz`; the image `$RV_IMAGE-preview`, built from `~/houndarr-verify/<run>/preview/`, a promoted copy of the commit |
| Locks | none: every browser here is headless. A held `fixture-<tag>` lock (dots as dashes, `fixture-v1-2-3`) means the fixture is being rebuilt; `fixture-restore.sh` doesn't look at it, so wait for it yourself |
| Time | about 8 minutes: copy and build under 1 with cached layers and up to 3 without, restore and boot under 1, browser steps about 3, the rest reading |
| Stop conditions | the preview image fails to build from the promoted copy; the preview exits, restarts or logs no startup line on the previous tag's database within the cap; a `Traceback` in its log or a 500 from a changelog route |
| Bullet rows | every bullet, for its wording as the modal shows it (what each bullet claims belongs to other scenarios' rows); bullets that change the modal, its renderer (`services/changelog.py`, `routes/changelog.py`, `partials/changelog_*.html`, `static/js/changelog.js`), the stored last-seen version, Don't show again or the switch in Settings |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh whatsnew || exit 1;`, which every Bash call needs; the two `git` lines (steps 3 and 16) run alone, without it.

Why a preview: before the bump, the image under test still reports the previous `VERSION`, and the modal opens only when the stored `changelog_last_seen_version` is below the running version, so a database from the previous tag never opens it there. The preview is a build whose `VERSION` and `CHANGELOG.md` read as `/bump` will write them, run on that database.

## 1. Target version and inputs

The target is `RV_TARGET_VERSION` from `run.env`, which every command below reads; only the modal's heading depends on it.

```bash
ver="$RV_TARGET_VERSION"; [ -n "$ver" ] || echo "RV_TARGET_VERSION is blank in run.env"
cur="$(tr -d '[:space:]' < "$RV_WT/VERSION")"
echo "VERSION $cur, previous ${RV_PREV_TAG#v}, target $ver, highest $(printf '%s\n' "$cur" "${RV_PREV_TAG#v}" "$ver" | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)"
jq -c '{tag, schema, built_at, alias, mock_flags}' "$RV_FIXTURES/$RV_PREV_TAG-lived.json"
awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f' "$RV_WT/CHANGELOG.md" | grep -c '^- '
```

Expect: `RV_TARGET_VERSION` is set (blank is NEEDS_USER: the main session sets it in `run.env`); the highest of the three is the target, and it differs from `VERSION`. The manifest prints; if it is missing, return NEEDS_USER, since every fixture is built in setup, before any scenario holds offset 3 ([setup.md](../setup.md), Fixtures). The `- ` count is at least 1; at 0 the scenario is N/A.

## 2. In-process render

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/whatsnew-render.sh" "$RV_TARGET_VERSION"
```

Expect: `whatsnew-render: PASS`. Inside the image under test, with no network and `[Unreleased]` promoted in a copy: one release, `rendered_with_backslash=0`, and the modal's `<li>` count equal to the parsed bullets and to the block's `- ` lines; a made-up bullet with an escape renders without it, which is the control when the block holds none. It exercises the image's own parser, filter and template; the browser steps show the same block in a page. A backslash left in a bullet is a FAIL.

## 3. Promoted copy of the commit

The worktree stays untouched; the copy lives in the run folder, which Docker can read. If `~/houndarr-verify/<run>/preview` exists from an earlier attempt, remove it and `preview.tar` first (both are this scenario's own). On its own line, with the run's values written out:

```bash
git -C <RV_WT> archive -o ~/houndarr-verify/<run>/preview.tar <RV_SHA>
```

Then promote the copy the way `/bump` does (heading renamed, an empty `[Unreleased]` block and its `---` above it) and cut its notes the way `release.yml` does (from the version heading to the first `---`):

```bash
d="$RV_HOME/preview"; ver="$RV_TARGET_VERSION"
mkdir "$d" || exit 1
tar -xf "$RV_HOME/preview.tar" -C "$d" || exit 1
printf '%s\n' "$ver" > "$d/VERSION"
V="$ver" D="$(date -u +%F)" perl -0pi -e 's/^## \[Unreleased\]\n/## [Unreleased]\n\n---\n\n## [$ENV{V}] - $ENV{D}\n/m' "$d/CHANGELOG.md"
grep -c -F "## [$ver] - " "$d/CHANGELOG.md"
awk '/^## \[Unreleased\]/ {f = 1; next} f && (/^---/ || /^## \[/) {exit} f' "$RV_WT/CHANGELOG.md" > "$RV_ART/logs/whatsnew-unreleased.md"
awk -v v="$ver" 'index($0, "## [" v "] - ") == 1 {f = 1; next} f && /^---/ {exit} f' "$d/CHANGELOG.md" > "$RV_ART/logs/whatsnew-block.md"
cmp "$RV_ART/logs/whatsnew-unreleased.md" "$RV_ART/logs/whatsnew-block.md" && echo "block identical: $(grep -c '^- ' "$RV_ART/logs/whatsnew-block.md") bullets"
```

Expect: one heading line; `cmp` prints nothing and the last line gives step 1's count. The release notes the tag will publish then hold exactly the `[Unreleased]` block.

## 4. Preview image

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/image-build.sh" "$RV_HOME/preview" "$RV_IMAGE-preview"
```

Expect: the build succeeds and prints `VERSION <target>`; Python and SQLite match the image under test (same pinned base). It prints `no git metadata` for the copy, which has no `.git`. A failed build is a stop condition. `image-build.sh` records the image for cleanup.

## 5. The previous tag's database

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/fixture-restore.sh" "$(rv_n wn-vol)"
rv_rec whatsnew-settings-before rv_vq "$(rv_n wn-vol)" "SELECT key, value FROM settings WHERE key IN ('changelog_last_seen_version', 'changelog_popups_disabled', 'schema_version')"
echo "previous version ${RV_PREV_TAG#v}"
```

Expect: the restore succeeds with no `WARNING` line. Step 7 logs in with this run's `RV_PASS`, so a warning that the fixture was set up with another password is NEEDS_USER (a rebuild belongs in setup); a warning that the manifest records no password hash lets the run go on, and a refused login in step 7 then means the same. `changelog_last_seen_version` equals the previous tag without its `v` (setup on the old image seeds it), and `changelog_popups_disabled` is absent or `0`. A stored value at or above the target means the modal cannot open: recheck the target and the fixture before calling anything a failure.

## 6. Boot the preview

```bash
c="$(rv_n wn)"; net="$(rv_n wn-net)"; mock="$(rv_n wn-mock)"
rv_net "$net" || exit 1
rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 16):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 \
  -v "$(rv_n wn-vol):/data" "$RV_IMAGE-preview" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 150
echo "VERSION in the container: $(docker exec "$c" cat /app/VERSION)"
echo "networks: $(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$c")"
echo "fixture-mock resolves to $(docker exec "$c" getent hosts fixture-mock | awk '{print $1}'); this mock is $(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$mock")"
echo "Traceback $(rv_count "$c" Traceback); migrated $(rv_count "$c" 'Migrated database from schema version'); control $(rv_count "$c" 'Application startup complete')"
rv_rec whatsnew-settings-boot rv_q "$c" "SELECT key, value FROM settings WHERE key IN ('changelog_last_seen_version', 'schema_version')"
```

Expect:

- `rv_wait` sees the startup line. An exit, or no line within 150 s, is a stop condition: the previous tag's database does not start on the release.
- The container's `VERSION` is the target, its only network is `$(rv_n wn-net)`, and `fixture-mock` resolves to this scenario's mock alone.
- `Traceback` 0 beside a control of at least 1 (`rv_count` reads `2>&1`).
- One `"Migrated database from schema version"` line when the manifest's schema is below the code's `SCHEMA_VERSION`, none when they are equal. The upgrade scenario judges the migration itself.
- `changelog_last_seen_version` unchanged: only a new database, setup, dismiss, Don't show again and a poll with popups disabled write it (`database.py`, `routes/pages.py`, `routes/changelog.py`).

## 7. Open the modal in a browser

playwright-cli writes `.playwright-cli/` into the current folder, so the browser steps run from `$RV_PW`. It wraps the `run-code` file in parentheses before it evaluates it, so the caller prepends one line `P = <JSON from jq>,` (an assignment and a comma, never `const`) before the `async page => { ... }` body. Only the login file gets the password; step 16 deletes the generated files.

```bash
ver="$RV_TARGET_VERSION"; cd "$RV_PW" || exit 1; umask 077
param() { jq -rn --arg base "$(rv_bhost preview 16)" --arg shots "$RV_ART/shots" --arg version "$ver" --arg pass "$1" '"P = " + ({base: $base, shots: $shots, version: $version, pass: $pass} | tojson) + ","'; }
{ param "$RV_PASS"; cat "$RV_BIN/whatsnew-login.js"; } > wn-login.js
for s in texts links scroll dismiss reload by-hand; do { param ""; cat "$RV_BIN/whatsnew-$s.js"; } > "wn-$s.js"; done
playwright-cli -s="$RV_SESSION-preview" open
playwright-cli -s="$RV_SESSION-preview" --raw run-code --filename="$RV_PW/wn-login.js" | jq -r . > "$RV_ART/logs/whatsnew-login.json"; jq . "$RV_ART/logs/whatsnew-login.json"
```

A step that throws prints Playwright's error instead of JSON, and `jq` fails; rerun it without `| jq -r .` to read the error. A timeout waiting for the popup in this step means the login never reached the dashboard.

Expect, from `routes/changelog.py`, `partials/changelog_modal.html` and `partials/changelog_content.html` at the commit under test:

- `path` is `/`; `popupStatus` 200 with `popupTrigger` `"houndarr-show-changelog"`; `opened` true within a few seconds (the slot asks 800 ms after the page loads).
- `title` is `"What's new"`; `subtitle` null, since a single release gets no `"Since v"` line; `releases` holds the target alone; `heading` is `v<target>`; `date` is the promotion date; `older` false (no `"Show older releases"`).
- `sections` lists the block's `###` headings in order with their bullet counts, and `li` equals the block's bullets.
- `buttons` hold `"Close changelog"`, `"Don't show again"` and `"Got it"`; `dismissFocused` true (Got it has autofocus); `openDialogs` is `changelog-modal` alone; `bodyOverflow` is `hidden`.
- `$RV_ART/shots/whatsnew-modal-top.png` shows the modal's top.

If `opened` is false: either `openDialogs` names another dialog that took the page first (`changelog.js` never opens on top of one), or `popupBytes` is small because the popup returned the empty slot, which means the stored and running versions fail last-seen below running (step 5).

## 8. Compare every bullet

```bash
cd "$RV_PW" || exit 1; t="$RV_ART/logs/whatsnew-texts.json"; broken="$RV_TMP/whatsnew-broken.json"
playwright-cli -s="$RV_SESSION-preview" --raw run-code --filename="$RV_PW/wn-texts.js" | jq -r . > "$t"
jq -c '.sections[0].items[0].links |= .[:-1] | .sections[-1].items[-1].text |= sub("[a-z]{4}"; "xxxx")' "$t" > "$broken"
compare() { "$RV_WT/.venv/bin/python" "$RV_BIN/whatsnew-compare.py" "$RV_WT/CHANGELOG.md" "$RV_TARGET_VERSION" "$1" --block Unreleased; }
unlinked() { jq '[.sections[].items[] | ([.text | scan("(?<!\\w)#[0-9]+")] | length) - ([.links[] | select(.[0] | test("^#[0-9]+$"))] | length)] | add' "$1"; }
rv_rec whatsnew-compare compare "$t"; echo "issue numbers left as text: $(unlinked "$t")"
rv_rec whatsnew-compare-control compare "$broken"; echo "control: $(unlinked "$broken") left as text"
```

Expect: `whatsnew-compare: PASS` and 0 numbers left as text. The modal shows the target release alone, with the `[Unreleased]` block's headings and counts, and every bullet reads as GitHub will render it: each `(#N)` linked to its issue, each link, code span and bold kept, and no other tag. The control took one link and one word out of what the browser read, and has to end in `whatsnew-compare: FAIL (text, links)` with 1 number left as text. The second count is there because the compare script copies the app's own rule for issue numbers, so a form that rule misses would be missing on both sides.

Any FAIL of the first call is a FAIL, exit 3 (`backslash escapes only`) included; the script prints the bullets that differ.

## 9. Links

```bash
cd "$RV_PW" || exit 1; playwright-cli -s="$RV_SESSION-preview" --raw run-code --filename="$RV_PW/wn-links.js" | jq -r . > "$RV_ART/logs/whatsnew-links.json"
rv_rec whatsnew-links env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/whatsnew-links.sh" "$RV_ART/logs/whatsnew-links.json"
```

Expect: `whatsnew-links: PASS`: every link opens a new tab, and each page behind one answers 200 and holds the heading its address names. The docs site publishes `main`, so a guide the block links to already carries the release's text.

## 10. Scroll to the end

```bash
cd "$RV_PW" || exit 1; playwright-cli -s="$RV_SESSION-preview" --raw run-code --filename="$RV_PW/wn-scroll.js" | jq -r . > "$RV_ART/logs/whatsnew-scroll.json"; jq . "$RV_ART/logs/whatsnew-scroll.json"
jq -n --slurpfile s "$RV_ART/logs/whatsnew-scroll.json" --slurpfile t "$RV_ART/logs/whatsnew-texts.json" '$t[0].sections[-1] as $l | {heading_same: ($s[0].lastHeading == $l.h), last_same: ($s[0].lastText == ($l.items[-1].text | gsub("\\s+"; " ") | ltrimstr(" ") | rtrimstr(" ") | .[0:200]))}'
```

Expect: `open` true. When `scrollable`: `mid.top` between `start.top` and `end.top`, `end.top` at least `end.max` minus 1, and `lastVisible` true. When the block is short enough not to scroll, `lastVisible` is true as it opened. `heading_same` and `last_same` true: the last bullet the user reaches is the block's last. `pageScrollY` 0 after one more turn of the wheel at the end: `changelog.js` keeps the page behind from scrolling. Look at `whatsnew-modal-mid.png` and `whatsnew-modal-bottom.png`: no line runs out of the window.

## 11. Dismiss

```bash
cd "$RV_PW" || exit 1; playwright-cli -s="$RV_SESSION-preview" --raw run-code --filename="$RV_PW/wn-dismiss.js" | jq -r . > "$RV_ART/logs/whatsnew-dismiss.json"; jq . "$RV_ART/logs/whatsnew-dismiss.json"
rv_rec whatsnew-settings-dismissed rv_q "$(rv_n wn)" "SELECT key, value FROM settings WHERE key IN ('changelog_last_seen_version', 'changelog_popups_disabled')"
```

Expect: `clicked` is `"Got it"`; `method` POST to `/settings/changelog/dismiss` with `status` 204; `modal` 0 and `openDialogs` empty; `slot` is the empty placeholder `"<div id="changelog-slot" aria-hidden="true"></div>"`, which `changelog.js` puts back so a later open has a target; `bodyOverflow` empty (`hx-dialog.js` clears it on close). The stored `changelog_last_seen_version` is now the target and `changelog_popups_disabled` is unchanged.

## 12. Reload, another page, and the button in Settings

```bash
cd "$RV_PW" || exit 1; for s in reload by-hand; do playwright-cli -s="$RV_SESSION-preview" --raw run-code --filename="$RV_PW/wn-$s.js" | jq -r . > "$RV_ART/logs/whatsnew-$s.json"; jq . "$RV_ART/logs/whatsnew-$s.json"; done
```

Expect, for the reload and for `/settings`: `popupStatus` 200, `popupBody` the empty placeholder, `popupTrigger` null, `modal` 0 and `openDialogs` empty; step 7, where the same request opened it, is the control. The modal stays dismissed because the stored last-seen version now equals the running one (`should_show`).

By hand, in a window 320 px wide: `releases` holds the target alone; `buttons` are `"Close changelog"` and `"Got it"`, since Don't show again belongs to the window that opened by itself; `buttonsOutside` 0, `sideways` 0 and `lastVisible` true; the X closes it with `closeStatus` 204 and `openAfterwards` 0.

## 13. Firefox and WebKit

```bash
for e in firefox webkit; do
  rv_x "$(rv_n wn)" "UPDATE settings SET value = '${RV_PREV_TAG#v}' WHERE key = 'changelog_last_seen_version'" > /dev/null
  rv_rec "whatsnew-$e" uv run --frozen --group e2e python "$RV_BIN/whatsnew-engines.py" "$(rv_url 16)" "$RV_TARGET_VERSION" "$e"
done
```

Expect: `whatsnew-firefox: PASS` and `whatsnew-webkit: PASS`: the window opens by itself, the wheel reaches the last entry, Got it closes it, and it stays closed. The browser suite opens the window only through the button in Settings. Real Safari on an iPhone belongs to the phone scenario.

## 14. Read the log and stop

```bash
c="$(rv_n wn)"
echo "Traceback $(rv_count "$c" Traceback); control $(rv_count "$c" 'Application startup complete')"
docker logs "$c" 2>&1 | grep -E '^(ERROR|CRITICAL):' | head -20
docker stop -t 30 "$c" > /dev/null; echo "$(rv_exit "$c"); shutting down x$(rv_count "$c" 'Houndarr shutting down')"
rv_logs "$c" whatsnew-preview
```

Expect: `Traceback` 0 beside the control. Read each `ERROR:` or `CRITICAL:` line: one from a changelog or page route is a finding here; instance errors belong to other scenarios. The stop gives `exited 0` with `"Houndarr shutting down"` at least once.

## 15. A skipped release, Don't show again and the switch

```bash
rv_rec whatsnew-optout env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/whatsnew-optout.sh" "$(rv_n wn-vol)" "$(rv_n wn-net)"
```

It runs the preview once more on the same volume, under the URL base `/houndarr`, with the release before the previous one as the last seen.

Expect: `whatsnew-optout: PASS`. Someone who skipped a release sees `"Since v"` with that version, both newer releases and all their bullets, the older one behind `"Show older releases"` with a 1 beside it. Don't show again is stored, and the next version then opens nothing and counts as seen; with the switch in Settings on again, the same version opens the window, which is the control. A database without a stored last-seen version, as an older install with proxy sign-in has, opens the running release alone. Look at `$RV_ART/shots/whatsnew-optout/whatsnew-older.png`.

## 16. Tidy

```bash
docker stop -t 10 "$(rv_n wn-mock)" > /dev/null
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION-preview" close)
rm -f "$RV_PW"/wn-{login,texts,links,scroll,dismiss,reload,by-hand}.js "$RV_TMP/whatsnew-broken.json"
rm -r "$RV_HOME/preview" "$RV_HOME/preview.tar"
```

Then, on its own line, with the run's values written out:

```bash
git -C <RV_WT> status --porcelain
```

Expect: `git status --porcelain` prints nothing. The containers, the volume, the network and the preview image stay in `created.txt` for the main session's `rv_cleanup --do`.

## Evidence to save

- The target, `RV_TARGET_VERSION`, in the evidence file.
- `$RV_ART/logs/whatsnew-render-whatsnew.txt` and `whatsnew-modal-whatsnew.html` (step 2).
- `$RV_ART/logs/whatsnew-unreleased.md` and `whatsnew-block.md` (step 3), and `image-build-rv-<run>-preview.log` (step 4).
- `rv_rec` files in `$RV_ART/logs/`: `whatsnew-settings-before.txt`, `-settings-boot.txt`, `-settings-dismissed.txt`, `-compare.txt`, `-compare-control.txt`, `-links.txt`, `-firefox.txt`, `-webkit.txt` and `-optout.txt`.
- `$RV_ART/logs/whatsnew-login.json`, `-texts.json`, `-links.json`, `-scroll.json`, `-dismiss.json`, `-reload.json`, `-by-hand.json` and `whatsnew-optout-<step>.json`.
- `$RV_ART/logs/whatsnew-preview.log` and `whatsnew-optout.log`, saved after the stops.
- Screenshots in `$RV_ART/shots/`: `whatsnew-modal-top.png`, `-modal-mid.png`, `-modal-bottom.png`, `-after-dismiss.png`, `-after-reload.png`, `-after-settings.png`, `-by-hand-320.png`, `-firefox.png`, `-webkit.png` and `whatsnew-optout/whatsnew-older.png`. Each counts only for what it visibly shows.

## Known limits

- The Admin Updates card for the new version is not previewed: that needs a fake release feed for the preview build, or a check right after the bump.
- GitHub's release page exists only after the tag. `whatsnew-compare.py` models its rendering (the renderer's markup removed, backslash escapes resolved outside code spans) and does not model emphasis, HTML entities or nested markup; read such a bullet by hand.
- The preview differs from the image under test in `VERSION` and `CHANGELOG.md` only, and its date is the run's; the bump PR's own build and date are not seen before the bump.
