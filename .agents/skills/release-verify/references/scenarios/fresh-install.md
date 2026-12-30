# Fresh install and the instance dialog

| Field | Value |
|---|---|
| Id | `fresh-install` |
| Runs | every full run. The real-keystroke Chrome walk of step 3 runs only when the `full:dialog-chrome` trigger fires: `select.sh "$RV_RANGE"` prints `dialog-chrome` on its `FULL:` line (the trigger's rows in `scripts/triggers.tsv` name `settings.js` and `instance_form.html`). Otherwise record the walk NOT RUN with the reason "not triggered" |
| Inputs from other scenarios | G0's `fresh-boot` result line, which already judged the key lines, schema, one-time markers, file modes, uid, health, setup and a clean stop on its own volume; this scenario does not repeat those. Its browser suite covers the dialog's Reset to Defaults and the URL password in the browser's saved pages |
| Port offsets (with browser host labels) | 5, browser host label `fresh`: `$(rv_bhost fresh 5)`; step 8's two containers use it after step 7 |
| Network and mocks | network `$(rv_n fi-net)`; mock `$(rv_n fi-mock)` under alias `fi-mock` (`--items 200 --seed 42`), so instance URLs are `http://fi-mock:9100/<app>`; step 8's fault runner `$(rv_n fi-faults)` under alias `fi-faults` |
| Volumes and fixtures | container and volume `$(rv_n fi)` on a new volume, `fi-forms-new` and `fi-forms-old` in step 8; no fixture. They stay until cleanup for audits and W-verify, and `fi`'s instances point at `http://fi-mock:9100/<app>`, so anything that boots it again starts a mock under that alias |
| Locks | `chrome` only for the Chrome walk, taken right before it and released right after |
| Time | about 12 minutes, plus 3 for the Chrome walk |
| Stop conditions | the container fails to start or turns unhealthy; a save or test writes a `Traceback` or an `ERROR:` line; a refused save changes or adds a row; the security smoke script reports a FAIL or exits nonzero; the stop needs longer than 10 s or exits nonzero |
| Bullet rows | first run and setup, the Add and Edit instance dialog (connection test messages and colours, type-specific fields, number limits and messages, save locking), forms with input a browser never sends and their 422 handling, two-tab and stale-row behaviour, toasts, the words on the pages, and the root-path security promises the smoke script checks |

Every code block below leaves out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh fresh-install || exit 1;`, which every Bash call needs, and this block after it:

```bash
c="$(rv_n fi)"; url="$(rv_url 5)"; jar="$(rv_jar fi)"; mock=http://fi-mock:9100; . "$RV_BIN/dialog.sh" "$(rv_bhost fresh 5)" fi
rows() { rv_q "$c" "SELECT COUNT(*) n FROM instances" | jq -r '.[0].n'; }
```

The `rv_dlg_*` functions drive the dialog one step at a time and print what it shows (`scripts/dialog.sh`). Rows are `fresh-install.<step><letter>`.

## 1. Start on a new volume

```bash
rv_net "$(rv_n fi-net)" || exit 1
rv_mock "$(rv_n fi-mock)" "$(rv_n fi-net)" fi-mock --items 200 --seed 42 > /dev/null || exit 1
rv_vol "$c" && rv_run "$c" --network "$(rv_n fi-net)" -p "$(rv_port 5):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Uvicorn running on' 120
fi_boot() {
  local end; end=$(($(date -u +%s) + 90))
  until [ "$(docker inspect -f '{{.State.Health.Status}}' "$c")" = healthy ] || [ "$(date -u +%s)" -ge "$end" ]; do rv_alive "$c" || break; sleep 1; done
  echo "health $(docker inspect -f '{{.State.Health.Status}}' "$c") at $(date -u +%T), started $(docker inspect -f '{{.State.StartedAt}}' "$c" | cut -c12-19)"
  docker logs "$c" 2>&1 | grep -F -e 'No instances configured' -e 'no enabled instances configured'
  echo "errors $(docker logs "$c" 2>&1 | grep -c -E '^(ERROR|CRITICAL):'), traceback $(rv_count "$c" Traceback), startup complete $(rv_count "$c" 'Application startup complete')"
}
rv_rec fi-1-boot fi_boot
```

Expect: `healthy` within about 15 s; `"No instances configured. Visit the Settings page to add an instance."` and `"Supervisor: no enabled instances configured. Nothing to do."` once each at `WARNING:` level; 0 errors and 0 `Traceback` beside 1 startup.

## 2. Setup and sign-in

```bash
echo "setup $(rv_setup "$url"), again $(rv_setup "$url"), login $(rv_login "$url" "$jar")"
rv_dlg_login; rv_dlg_js "async page => page.evaluate(() => ({ at: location.pathname, table: document.querySelector('#instance-tbody').textContent.trim() }))"
```

Expect: 303, then 302 (`routes/pages.py` redirects to `/login` once setup is complete), login 303; Settings shows `"No instances configured yet."`.

## 3. Add Instance dialog walk

`rv_dlg_test` clicks Test Connection and reads the answer: its text, and the class and colour of the span the server swapped in, since the status line itself keeps its neutral class. Save a screenshot with `rv_dlg_shot fi-<name>` for each refusal, both colours, the refused number and the six rows. Wait at least 300 ms after a toast shows: it fades in over about 240 ms.

a. Refusals:

```bash
rv_dlg_add; rv_dlg_test; rv_dlg_set url "$mock/sonarr"; rv_dlg_test; rv_dlg_cancel; rows
```

Expect: the dialog opens with `"Test connection before adding this instance."` and `save` false; then `"Instance URL is required."` and `"Provide an API key."`, both 422 with `text-red-400` and Save off; 0 rows.

b. A refusal that comes at once stays on screen:

```bash
rv_dlg_add > /dev/null; rv_dlg_set type sonarr; rv_dlg_set api_key rv-sonarr-key; rv_dlg_js "$(cat "$RV_BIN/prompt-race.js")"; rv_dlg_cancel
```

Expect: `end` starts with `"Instance URL points to a blocked address range ("`, with `swap_ms` below 80. The neutral prompt comes 80 ms after the last change to the URL and must not replace it; a slower answer proves nothing, so run it again.

c. Colours, and the wrong app behind the URL:

```bash
classes=($(grep -o -E 'text-[a-z]+-[0-9]+' src/houndarr/routes/settings/_helpers.py | sort -u)); echo "$classes"
rv_dlg_add > /dev/null; rv_dlg_set type sonarr; rv_dlg_set api_key rv-sonarr-key; rv_dlg_set url "$mock/sonarr"; rv_dlg_test; rv_dlg_color $classes; rv_dlg_cancel
rv_dlg_add > /dev/null; rv_dlg_set type sonarr; rv_dlg_set api_key rv-sonarr-key; rv_dlg_set url http://fi-mock:9999/sonarr; rv_dlg_test; rv_dlg_color $classes
rv_dlg_set url "$mock/radarr"; rv_dlg_test; rv_dlg_set type radarr; rv_dlg_set url "$mock/whisparr_v3"; rv_dlg_test; rv_dlg_cancel
for x in $classes no-such-class; do echo "$x $(curl -s "$url/static/css/app.built.css" | grep -cF ".$x{")"; done
```

(zsh; in bash write `rv_dlg_color "${classes[@]}"`.) The red sample comes from a fresh dialog: after a passed test, a change of URL turns the whole status line red, and the span would inherit the colour it should differ from.

Expect: green `"Connected to "` with `color` equal to the success class's probe, red `"Connection failed. Check URL/API key and try again."` equal to the error class's; both differ from `probes.none` and `inherited`. Then `"Type mismatch: this URL is running "` with `Radarr, not Sonarr.` and with `Whisparr v3, not Radarr.`, both red with Save off (v1.14.0 accepted a Whisparr as Radarr or Sonarr, and every search then failed). Each class counts 1 in the served bundle and the made-up one 0. A class whose probe equals `probes.none` is missing from the bundle: a finding.

d. Type-specific fields:

```bash
rv_dlg_add > /dev/null; for x in radarr sonarr lidarr readarr whisparr_v2 whisparr_v3; do rv_dlg_set type "$x"; rv_dlg_blocks; done; rv_dlg_cancel
```

Expect: each `data-*-only` attribute's blocks show exactly for the types `APP_ONLY_TYPES` lists for it in `src/houndarr/static/js/settings.js`, and hide for the others; `modes` holds the missing, cutoff and upgrade search mode of that type (Whisparr v2 has no cutoff mode, Radarr and Whisparr v3 have none at all). For every matrix row about a dialog field, check here that the field sits in the section and shows for the types the row says.

e. A refused number, and an exponent:

```bash
rv_dlg_add > /dev/null; rv_dlg_set name 'Range Check'; rv_dlg_set url "$mock/radarr"; rv_dlg_set api_key rv-radarr-key; rv_dlg_test
rv_dlg_set cooldown_days 3651; rv_dlg_save; echo "rows $(rows)"
rv_dlg_set cooldown_days 3650; rv_dlg_set batch_size 1e2; rv_dlg_save
rv_q "$c" "SELECT name, batch_size, cooldown_days FROM instances" | jq -c '.[]'
```

Expect: the first save 422, `Cooldown (days) must be 3650 or less.` in red, the dialog open, `save` still true and 0 rows: a refused search setting keeps the tested connection (`connection_guard_response(..., connection=False)` in `_helpers.py`). The second save needs no new test: 200, `open` 0, one row with 100 and 3650, since `settings.js` sends a number input's parsed value. Every field's limits are step 4.

f. Three presses, one save. A cutoff mode other than the default goes in with it:

```bash
rv_dlg_add > /dev/null; rv_dlg_set type sonarr; rv_dlg_set name Sonarr; rv_dlg_set url "$mock/sonarr"; rv_dlg_set api_key rv-sonarr-key; rv_dlg_set cutoff_sonarr_search_mode season_context; rv_dlg_test
rv_dlg_js "$(cat "$RV_BIN/double-press.js")"; echo "rows $(rows)"
```

Expect: `posts` 1, `off` `[false,true,true]`, `open` 0; the count rises by exactly 1: a save locks the form until it ends.

g. One instance per type:

```bash
for x in 'Radarr radarr' 'Lidarr lidarr cutoff_lidarr_search_mode artist_context' 'Readarr readarr cutoff_readarr_search_mode author_context' 'Whisparr-v2 whisparr_v2' 'Whisparr-v3 whisparr_v3'; do
  read -r name type field value <<< "$x"
  rv_dlg_add > /dev/null; rv_dlg_set type "$type"; rv_dlg_set name "$name"; rv_dlg_set url "$mock/$type"; rv_dlg_set api_key "rv-$type-key"
  [ -z "$field" ] || rv_dlg_set "$field" "$value"
  rv_dlg_test; rv_dlg_save
done
rv_rec fi-3-rows rv_q "$c" "SELECT id, name, enabled, cutoff_sonarr_search_mode cs, cutoff_lidarr_search_mode cl, cutoff_readarr_search_mode cr, sonarr_search_mode s, lidarr_search_mode l, readarr_search_mode r, upgrade_sonarr_search_mode us, upgrade_lidarr_search_mode ul, upgrade_readarr_search_mode ur FROM instances ORDER BY id"
```

Expect: every test green, every save 200; seven rows, all enabled; the chosen mode stored on its own instance only, every other mode at `episode`, `album` or `book`.

h. Edit, switch the type, Cancel, open again:

```bash
sid="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Sonarr'" | jq -r '.[0].id')"
saved() { rv_q "$c" 'SELECT * FROM instances ORDER BY id' | jq -S 'map(del(.updated_at, .snapshot_refreshed_at, .monitored_total, .unreleased_count, .missing_page_offset, .cutoff_page_offset, .upgrade_item_offset, .upgrade_series_offset))' | shasum -a 256; }
before="$(saved)"
rv_dlg_edit "$sid"; rv_dlg_blocks; rv_dlg_set type lidarr; rv_dlg_blocks; rv_dlg_set type sonarr
rv_dlg_js "async page => page.evaluate(() => { const box = document.querySelector('#add-instance-modal-content'); box.scrollTop = box.scrollHeight; return { top: Math.round(box.scrollTop) }; })"; rv_dlg_cancel
[ "$before" = "$(saved)" ] && echo "Cancel wrote nothing"; rv_dlg_add; rv_dlg_cancel
```

Expect: Edit opens with `cutoff_sonarr_search_mode=season_context`; the blocks follow the type as in d; `Cancel wrote nothing` (the columns running cycles and refreshes move are left out); after a visit that ended far down (`top` well above 0) the next dialog opens at `top` 0.

Chrome walk, only when `full:dialog-chrome` fires: take the lock (`rv_take chrome 140`, repeated in a new call while it fails), then repeat a, b, c, e and a double click on Add Instance in Claude in Chrome on `$(rv_bhost fresh 5)`, typing the URL with real keystrokes (`computer` type) since `form_input` sets a field in one input event. Read results with `javascript_tool`. Count presses by their place inside the button's box, since the disabled button lets the second one through to the element behind it: expect 2 presses, 1 `POST /settings/instances` and 1 new row. Delete that row, log out in the app, close your tab and `rv_unlock chrome`. Read [traps.md](../traps.md) first.

## 4. Number limits

```bash
echo "rows $(rows)"; rv_rec fi-number-limits .venv/bin/python "$RV_BIN/number-limits.py" "$url" "$mock/sonarr"; echo "rows $(rows)"
echo "refused before the route $(rv_count "$c" 'HTMX validation error on'), traceback $(rv_count "$c" Traceback), errors $(docker logs "$c" 2>&1 | grep -c -E '^(ERROR|CRITICAL):')"
```

The script saves a throwaway instance of its own with every number field one below, at and one above its limits, reads the stored value after each save, and tries a number no database holds and one no parser takes. Its limits are written out, not read from the code: when a range changes them on purpose, change its table.

Expect: `number-limits: PASS`, the same row count before and after, 1 validation warning (the `1e30` htmx sent), 0 `Traceback` and 0 errors.

## 5. Two tabs

Two throwaway instances, so the seven from step 3 stay:

```bash
for n in TwoTab1 TwoTab2; do rv_add "$url" "$jar" "$n" radarr "$mock/radarr" chronological; done
ids=($(rv_q "$c" "SELECT id FROM instances WHERE name LIKE 'TwoTab%' ORDER BY id" | jq -r '.[].id'))
RV_SHOT_PREFIX=fi-two-tabs uv run --frozen --group e2e python "$RV_BIN/two-tabs.py" "$(rv_bhost fresh 5)" $ids | tee "$RV_ART/logs/fi-two-tabs.json"
```

If part 3's screenshot caught the toast half drawn, rerun that part alone on a third throwaway instance: add `TwoTab3` the same way and run `two-tabs.py "$(rv_bhost fresh 5)" --toast-shot <its id>` with `RV_SHOT_PREFIX=fi-two-tabs-toast`.

Expect, from the code at the commit:

- Both `*_test_before_delete`: http 200, status `"Connected to "`, Save on.
- Both deletes: http 200 (an empty 200 lets HTMX drop the row), the confirm text names the instance, the row is gone from tab A.
- `p1_b_test_after_delete`: http 422, status `"Instance not found."`, Save off (a failed test turns Save off); no toast.
- `p2_b_save_enabled_before_save` true; `p2_b_save`: http 422, status `"Instance not found."`, Save off afterwards, no toast. Save comes before the second test here because a failed test turns Save off, so "test, then save" never reaches Save.
- `p2_b_test_after_save`: http 422, `"Instance not found."`.
- `p3_b`: the stale row is still in tab B; its Edit answers 404; a toast reads `"Request failed (HTTP "` 404 `"). Reload the page and try again."`; no dialog opens; the toast's opacity is `1` at the screenshot.
- `a_rows_end` lists no `TwoTab` row, and `rows` is back at 7.

## 6. Security smoke script at the root path

Last before the stop: each run trips the per-IP login bucket for 60 s, and every client of the published port shares that bucket.

```bash
HOUNDARR_CONTAINER="$c" bash scripts/security_smoke_test.sh "$url" "$RV_PASS" > "$RV_ART/logs/fi-smoke.log" 2>&1; echo "smoke exit $?"
grep -F 'Security smoke test:' "$RV_ART/logs/fi-smoke.log"; grep -F -e '[FAIL]' -e '[WARN]' "$RV_ART/logs/fi-smoke.log"
```

Expect: exit 0 and `Security smoke test: 46 passed, 0 failed, 0 warnings`. Fewer passes with 0 failed mean that a group was skipped; when the range changes the script, count its checks again. It sweeps the unauthenticated routes, the health body, path traversal, forwarded-for spoofing, the key of an instance it adds and removes, CSRF on admin routes, the limit that login and factory reset share (wrong passwords only, so nothing is reset), the key file's mode, the stored keys' Fernet prefixes, a non-root PID 1, and no added capabilities or privileged mode. The same scripts under a URL base run in the proxy-helm scenario.

## 7. Stop

```bash
fi_stop() {
  t0="$(date -u +%s)"; docker stop -t 10 "$c" > /dev/null; echo "stop took $(($(date -u +%s) - t0)) s: $(rv_exit "$c")"
  echo "shutting down $(rv_count "$c" 'Houndarr shutting down'), tasks stopped $(rv_count "$c" 'Supervisor: all tasks stopped'), traceback $(rv_count "$c" Traceback), errors $(docker logs "$c" 2>&1 | grep -c -E '^(ERROR|CRITICAL):'), startup complete $(rv_count "$c" 'Application startup complete')"
}
rv_rec fi-7-stop fi_stop; rv_logs "$c" fi-final; rv_dlg_close
```

Expect: `exited 0` within a few seconds; shutting down 1, tasks stopped 1, 0 `Traceback` and 0 errors over the whole run beside 1 startup.

## 8. Forms a browser never sends, on both images

A fault runner whose rules answer by path, then the release and the control image, each on a new volume with no account yet:

```bash
f="$(rv_n fi-faults)"; rv_faults "$f" "$(rv_n fi-net)" fi-faults --items 20 --seed 42 > /dev/null || exit 1
rv_wait "$f" 'Uvicorn running on' 60 && rv_mcall "$f" PUT /__rules__ "$(.venv/bin/python "$RV_BIN/bad-forms.py" --rules)" | jq -c '[.rules[].match]'
for x in "new $RV_IMAGE" "old $RV_CONTROL_IMAGE"; do
  d="$(rv_n "fi-forms-${x%% *}")"; rv_vol "$d" || exit 1
  rv_run "$d" --network "$(rv_n fi-net)" -p "$(rv_port 5):8877" -e TZ=UTC -v "$d:/data" "${x#* }" > /dev/null || exit 1
  rv_wait "$d" 'Uvicorn running on' 90 || exit 1
  rv_rec "fi-bad-forms-${x%% *}" .venv/bin/python "$RV_BIN/bad-forms.py" "$url" http://fi-faults:9100
  docker stop -t 10 "$d" > /dev/null; echo "${x%% *}: traceback $(rv_count "$d" Traceback), startup complete $(rv_count "$d" 'Application startup complete'), RV_PASS in the log $(rv_count "$d" "$RV_PASS")"
done
rv_mcall "$f" GET /__rules__ | jq -c '[.rules[].hits]'; docker stop -t 5 "$f" "$(rv_n fi-mock)" > /dev/null; docker network rm "$(rv_n fi-net)" > /dev/null
```

It sends passwords bcrypt can't take, files and accents where text belongs, an id past 64 bits, the CSRF token as a form field, and ten connection tests, one per kind of answer an *arr or its proxy can give.

Expect: the release `bad-forms: PASS (32)` with 0 `Traceback`, and 0 lines with `RV_PASS`, beside 1 startup; v1.14.0 `FAIL (22 of 32)`, most of them answers of 500 with a `Traceback` each, which shows that the cases can fail; every rule hit at least once per image.

## 9. The words on the pages

No container:

```bash
rv_rec fi-code-words .venv/bin/python "$RV_BIN/code-words.py" "$RV_WT"
mkdir -p "$RV_TMP/words-old" && git archive v1.14.0 src | tar -x -C "$RV_TMP/words-old"; .venv/bin/python "$RV_BIN/code-words.py" "$RV_TMP/words-old" | tail -1
```

Expect: `code-words: PASS`, and FAIL with more than 50 texts for v1.14.0. A text it lists uses a word from the code, such as "pass" or "endpoint", that a reader has never met. A word that is a setting's own name goes into the script's `ALLOWED`.

## Evidence to save

- `$RV_ART/logs/`: `fi-1-boot.txt`, `fi-3-rows.txt`, `fi-number-limits.txt`, `fi-two-tabs.json`, `fi-smoke.log`, `fi-7-stop.txt`, `fi-final.log`, `fi-bad-forms-new.txt`, `fi-bad-forms-old.txt`, `fi-code-words.txt`; print step 3's output into `fi-3<letter>.txt` with `tee`.
- `$RV_ART/shots/fi-*.png` and `fi-two-tabs-*.png`.
- In the rows: each connection test's text and colours, the row counts around every refused save, and each script's last line.

## Known limits

- The headless walk fills fields in one event; real keystrokes can race the dialog's 80 ms status timer in other ways than 3b does, which only the Chrome walk exercises.
- The refused hostname in step 8 is the text the code looks for, sent by the fault runner; real-sonarr shows that a real Sonarr sends it.
- HTTPS, `HOUNDARR_SECURE_COOKIES` and real reverse proxies are not covered here: the server is plain HTTP on a published port.
- The app writes no access log, so HTTP statuses come from curl or the browser, never from the container log.
