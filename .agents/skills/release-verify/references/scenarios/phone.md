# Phone: Safari on a simulated iPhone

| Field | Value |
|---|---|
| Id | `phone` |
| Runs | when `select.sh "$RV_RANGE"` prints `phone` on its `FULL:` line (the `full:phone` globs in `scripts/triggers.tsv`: `src/houndarr/templates/*`, `src/houndarr/static/*`). In the quick tier only as [quick.md](../quick.md), section 1, says, and then steps 1, 2, 6, 7 and 8 alone |
| Inputs from other scenarios | none; v1.14.0's image for step 10; g0's Firefox and WebKit stacks have to be down, since they use offsets 20 and 21 |
| Port offsets | 20 for Houndarr, 21 for the proxy the phone opens at `http://127.0.0.1:$(rv_port 21)`; it needs no host label, since its cookies are its own |
| Network and mocks | each script's own `$(rv_n phone-<HHMMSS>)`, `$(rv_n phone-fit-<HHMMSS>)`, `$(rv_n left-<HHMMSS>)` or `$(rv_n phone-wn-<HHMMSS>)`, with a mock Sonarr |
| Volumes and fixtures | one new volume per script, under the same name; no fixture |
| Locks | `simulator`, from `phone.sh up` to `phone.sh down` |
| Time | about 12 minutes per iOS version, and 1.5 to 3.5 on top while the Mac calms down after the boot: the phone up in 1, the upright walk 2, steps 3 to 5 about 5, sideways 1, reading the pictures 3. The control phone of step 10 takes as long again |
| Stop conditions | the Houndarr container exits or never logs `Application startup complete`. A machine without Xcode's simulator or the AXe CLI (`brew install cameroncooke/axe/axe`, a host install, so only after the user's yes): `phone.sh up` prints `phone: NOT RUN`, and the scenario is NOT RUN with that reason, never a pass. With Safari's remote automation off (quick.md, section 3, says where the user turns it on), step 2's Back part and steps 3 and 4 can't run and end INCONCLUSIVE or NOT RUN: return NEEDS_USER with the line |
| Bullet rows | anything a phone visitor meets: a dialog, a message that has to be seen, the menu, a field and the keyboard, the browser's Back button, whether a page fits |

No test browser has an on-screen keyboard, Safari's toolbars or its page cache on iOS, so a layout can pass the browser suite in three engines and still break here.

Safari's address bar is at full size when a page opens and small once a finger has scrolled, which gives the page 40 to 80 points more. A dialog can fit one and not the other, so step 3 measures the reset prompt with the full bar and step 2 with the small one.

The scripts need no prefix, so this scenario also runs in a session isolated in a worktree. Give all of them the same agent id (`phone` by default). Each of steps 1 to 6 can take longer than a foreground call allows: start it with `run_in_background`, in this form, with a name of its own per step and iOS version:

```bash
o=~/houndarr-verify/<run>/art/logs/phone-<step>-<ios>.out; rm -f "$o.rc"
bash ~/houndarr-verify/<run>/bin/<script> > "$o" 2>&1; echo "$?" > "$o.rc"
```

and wait for it, once per call, until the exit code prints:

```bash
o=~/houndarr-verify/<run>/art/logs/phone-<step>-<ios>.out; end=$(($(date -u +%s) + 150))
while [ "$(date -u +%s)" -lt "$end" ] && [ ! -f "$o.rc" ]; do sleep 5; done
cat "$o.rc"; grep -E '^(FAIL|phone|left-page|page-cache)' "$o"
```

## 1. Start the phone

`<script>` is `phone.sh up`.

It creates an iPhone SE (3rd generation), the smallest screen, on the newest iOS installed, turns the on-screen keyboard on and prints the UDID. Exit 5 means the lock is held: retry every few minutes, NEEDS_USER after 30 minutes. Boot no second phone beside it.

Expect: the last line is the UDID, and the line before it names the phone and its iOS version. Record both. Then wait until the load is below 45, since a busy Mac loses taps:

```bash
end=$(($(date -u +%s) + 150)); until l="$(sysctl -n vm.loadavg | awk '{print int($2)}')"; [ "$l" -lt 45 ] || [ "$(date -u +%s)" -ge "$end" ]; do sleep 6; done; echo "load $l"
```

## 2. Walk upright, then Back

`<script>` is `phone-walk.sh`.

It signs in with the on-screen keys, opens the menu and Logs, picks an instance in the Logs filter, opens the instance dialog and types a name, fills in and cancels the Factory reset dialog, and has a password change refused after moving the page up with a thumb. Then `page-cache.py` leaves each page and comes back with Safari's own Back.

Expect: `phone: PASS`, every step `PASS`, and `page-cache-iphone: PASS`. Over the whole walk the page never zooms, though fields were in use (an iPhone zooms in on a field below 16 px), and is never wider than the screen. The reset prompt shows both its buttons from edge to edge, with nothing cut off.

The numbers in a line are points from the top of the page's visible part: `height` is how much of the page shows, less while the keyboard is up, and a box reads `[top, bottom, left, right]`; `inUse`, the field in use, has only the first two, so a field cut off at the side shows in the picture alone. `cutOff` is what of a dialog only scrolling reaches. A `FAIL` that names a control or a key the tool did not find can be the tool's own: look at the picture `stopped-<step>.png` before calling it a finding. A phone that shut down, or that is still held sideways from step 6, ends the walk INCONCLUSIVE: `phone.sh down`, then start over at step 1. So does another image: one phone walks one image. A second INCONCLUSIVE in a row is NEEDS_USER, with the line that names the reason.

## 3. A long name, the full address bar, and an edit

`<script>` is `phone-fit.sh`.

Its instance is named with one word of 54 letters. Safari's remote automation opens the dashboard, Settings, the reset prompt, the Edit dialog and the help page, with the address bar at full size, and measures each. Then real taps open Edit, choose another search mode in iOS's own picker, open its help bubble, test the connection and save.

Expect: `phone-fit: PASS` and `phone-fit-all: PASS`. `wider`, `shrunk`, `nameOverBadge`, `badgePastPage` and `smallFields` are 0 and `past` is empty; the prompt reads `cutOff 0` with both buttons whole; of everything stored for the instance only `sonarr_search_mode` changed.

## 4. Leave while Run now is on its way

`<script>` is `left-page.sh 20 21 --udid "$(cat ~/houndarr-verify/<run>/tmp/phone-udid)"`.

Expect: `left-page: PASS`, as [g0.md](g0.md), step 8, says for this Mac's Safari, whose control stands for the phone too.

## 5. What's new

`<script>` is `phone-whatsnew.sh`.

Everyone who updates meets this window once, and it is the longest text the app shows. The script runs the image with `VERSION` and `CHANGELOG.md` as the bump will write them and the previous release as the last one seen.

Expect: `phone-whatsnew: PASS`: it opens by itself, fits, shows its three buttons whole, scrolls to its end under a thumb, closes with Got it, lets the page scroll again and stays closed on the next page; the last seen version goes from the previous release to the new one. N/A when `[Unreleased]` has no bullets.

## 6. Walk sideways

`<script>` is `phone-walk.sh --sideways`.

Only the reset dialog and the refused password change, with the phone turned. Run it last: AXe turns a phone once per start and then loses track of how it is held.

Expect: `phone: PASS`. Here the prompt has to scroll, so `cutOff` is above 0, and its buttons come whole after a swipe.

## 7. Look at the pictures

Numbers miss what looks wrong, such as text that runs out of a card. Read a small copy of each file in the folders that the `pictures:` lines name: `sips -Z 700 <file> --out <scratch folder>` (the sideways ones with `-r 90` too). In each one:

- the field in use, the message or the buttons the step is about are whole, and nothing sits under the header, Safari's bars or the keyboard (Safari 26's address pill floats over the page while the keyboard is up; that is Safari's);
- text and buttons stay inside their card, dialog or window, and a long name wraps beside its badge;
- the page fills the width, with no sideways scroll.

A picture that breaks one of these fails the scenario, also when the script printed PASS. So does a number in a saved report that breaks one: read every field, not only the judged ones.

## 8. Delete the phone

```bash
bash ~/houndarr-verify/<run>/bin/phone.sh down
```

Expect: `phone: deleted <UDID>` and the lock released; a phone that is already gone counts as deleted. `cleanup.sh --do` does the same for a phone left up.

## 9. An older iOS

When the range touches focus, scrolling, a dialog or a field, and `xcrun simctl list runtimes` lists an older iOS too, do steps 1 to 8 again on the newest of those, here 18.4, with `phone.sh up "iPhone SE (3rd generation)" 18.4` as step 1's script.

Expect: the same. iOS 18 loses a page's second scroll while its keyboard closes, which iOS 26 does not. Sideways, the reset prompt's field stayed whole there without the fix for iOS 26 too, so that line shows only that nothing broke.

## 10. The control

For each `[Unreleased]` row this scenario carries, a line above has to read differently on an image without the fix, or it proves nothing. Take the previous release for what it had wrong. After a change to a script of this scenario take v1.14.0, which fails many lines at once. On a new phone, after step 8:

```bash
RV_ART=~/houndarr-verify/<run>/art/control RV_IMAGE=ghcr.io/av1155/houndarr:v1.14.0 bash ~/houndarr-verify/<run>/bin/<script>
```

with `phone-walk.sh`, `phone-fit.sh` and last `phone-walk.sh --sideways`, in the background form above. The separate `RV_ART` keeps its files apart from the release's.

Expect on v1.14.0, iOS 26: the walk ends `phone: FAIL` with `refused password upright` (the message lies behind the keyboard), `never zoomed` (1 and 1.04) and six `dead` lines for Back; `phone-fit` fails for the dashboard and Settings (both `wider`, `past` not empty, `smallFields 5`) and the Edit dialog; sideways the prompt can't be scrolled to `Current password`, and `refused password sideways` fails. A line that passes there needs another control: the reset prompt fits upright on v1.14.0 too.

## Evidence to save

- `$RV_ART/logs/phone-<step>-<ios>.out` and `.rc`, `$RV_ART/logs/phone*.jsonl` (what the page reported), `left-page-iphone.txt`, and `$RV_ART/shots/phone*/` (one folder per script and run).
- Each step's line and all result lines, verbatim, with the phone and iOS version; the control's under `$RV_ART/control/`.

## Known limits

- A simulator is no iPhone: touch, scrolling and the keyboard are iOS's own, speed and memory are the Mac's.
- VoiceOver does not run in it, and Android and iPad are not covered. Neither is turning the phone while the keyboard is up.
- `phone-proxy.py` adds a script to each page that reads positions, and fills in the refused password form by script. Typing is checked in the sign-in and in the reset dialog's `RESET` field; what lands in that dialog's password field is not read.
- The API key dialog and 200 percent zoom are not opened on the phone; the browser suite has both at phone widths.
