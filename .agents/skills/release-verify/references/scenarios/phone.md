# Phone: Safari on a simulated iPhone

| Field | Value |
|---|---|
| Id | `phone` |
| Runs | when `select.sh "$RV_RANGE"` prints `phone` on its `FULL:` line (the `full:phone` globs in `scripts/triggers.tsv`: `src/houndarr/templates/*`, `src/houndarr/static/*`). In the quick tier only as [quick.md](../quick.md), section 1, says |
| Inputs from other scenarios | none |
| Port offsets | 20 for Houndarr, 21 for `phone-proxy.py`, which the phone opens at `http://127.0.0.1:$(rv_port 21)`; it needs no host label, since its cookies are its own |
| Network and mocks | `phone-walk.sh`'s own `$(rv_n phone-<HHMMSS>)`, with a mock Sonarr under the alias `phone-mock` |
| Volumes and fixtures | `phone-walk.sh`'s own `$(rv_n phone-<HHMMSS>)`, new; no fixture |
| Locks | `simulator`, from `phone.sh up` to `phone.sh down` |
| Time | about 6 minutes per iOS version: the phone up in 0.5 to 1.5, the upright walk 2, sideways 1, reading the pictures 2. In the full tier it runs after lanes B and D, whose timing checks a booting phone would disturb |
| Stop conditions | the Houndarr container exits or never logs `Application startup complete`. A machine without Xcode's simulator or the AXe CLI (`brew install cameroncooke/axe/axe`, a host install, so only after the user's yes): `phone.sh up` prints `phone: NOT RUN`, and the scenario is NOT RUN with that reason, never a pass. With Safari's remote automation off (quick.md, section 3, says where the user turns it on), step 2's Back part can't run and the walk ends INCONCLUSIVE: return NEEDS_USER with its line |
| Bullet rows | anything a phone visitor meets: a dialog, a message that has to be seen, the menu, a field and the keyboard, the browser's Back button |

No test browser has an on-screen keyboard, Safari's toolbars or its page cache on iOS, so a layout can pass the browser suite in three engines and still break here. In 1.15.0's cycle the first fix for a message off screen (#1069) did, and the second one broke on iOS 18 only.

The scripts need no prefix, so this scenario also runs in a session isolated in a worktree. Give all of them the same agent id (`phone` by default).

## 1. Start the phone

```bash
bash ~/houndarr-verify/<run>/bin/phone.sh up
```

It creates an iPhone SE (3rd generation), the smallest screen, on the newest iOS installed, turns the on-screen keyboard on and prints the UDID. Exit 5 means the lock is held: retry every few minutes, NEEDS_USER after 30 minutes. Boot no second phone beside it.

Expect: the last line is the UDID, and the line before it names the phone and its iOS version. Record both.

## 2. Walk upright, then Back

```bash
bash ~/houndarr-verify/<run>/bin/phone-walk.sh
```

It signs in with the on-screen keys, opens the menu and Logs, picks an instance in the Logs filter, opens the instance dialog and types a name, fills in and cancels the Factory reset dialog, and has a password change refused after moving the page up with a thumb. Then `page-cache.py` leaves each page and comes back with Safari's own Back.

Expect: `phone: PASS`, every step `PASS`, and `page-cache-iphone: PASS`. The numbers in a line are points from the top of the page's visible part: `height` is how much of the page shows, less while the keyboard is up, and a box reads `[top, bottom, left, right]`; `inUse`, the field in use, has only the first two, so a field cut off at the side shows in the picture alone. A `FAIL` that names a control or a key the tool did not find can be the tool's own: look at the picture `stopped-<step>.png` before calling it a finding. A phone that shut down, or that is still held sideways from step 3, ends the walk INCONCLUSIVE: `phone.sh down`, then start over at step 1. So does another image: one phone walks one image. A second INCONCLUSIVE in a row is NEEDS_USER, with the line that names the reason.

## 3. Walk sideways

```bash
bash ~/houndarr-verify/<run>/bin/phone-walk.sh --sideways
```

Only the reset dialog and the refused password change, with the phone turned. Run it last: AXe turns a phone once per start and then loses track of how it is held.

Expect: `phone: PASS`.

## 4. Look at the pictures

Numbers miss what looks wrong: in the first run of this scenario the picture, not a number, showed text running out of a card. Read a small copy of each file in the two folders that the walks' `pictures:` lines name: `sips -Z 700 <file> --out <scratch folder>` (the sideways ones with `-r 90` too). In each one:

- the field in use, the message or the buttons the step is about are whole, and nothing sits under the header, Safari's bars or the keyboard (Safari 26's address pill floats over the page while the keyboard is up; that is Safari's);
- text and buttons stay inside their card or dialog;
- the page fills the width, with no sideways scroll.

A picture that breaks one of these fails the scenario, also when the walk printed PASS.

## 5. An older iOS

When the range touches focus, scrolling, a dialog or a field, and `xcrun simctl list runtimes` lists an older iOS too, do step 6, then steps 1 to 4 and step 6 again on the newest of those, here 18.4:

```bash
bash ~/houndarr-verify/<run>/bin/phone.sh up "iPhone SE (3rd generation)" 18.4
```

Expect: the same. iOS 18 loses a page's second scroll while its keyboard closes, which iOS 26 does not.

## 6. Delete the phone

```bash
bash ~/houndarr-verify/<run>/bin/phone.sh down
```

Expect: `phone: deleted <UDID>` and the lock released; a phone that is already gone counts as deleted. `cleanup.sh --do` does the same for a phone left up.

## Evidence to save

- `$RV_ART/logs/phone*.jsonl` (what the page reported) and `$RV_ART/shots/phone*/` (one folder per walk).
- Each step's line and both result lines, verbatim, with the phone and iOS version.

## Known limits

- A simulator is no iPhone: touch, scrolling and the keyboard are iOS's own, speed and memory are the Mac's.
- VoiceOver does not run in it, and Android and iPad are not covered.
- `phone-proxy.py` adds a script to each page that reads positions, and fills in the refused password form by script. Typing is checked in the sign-in and in the reset dialog's `RESET` field; what lands in that dialog's password field is not read.
