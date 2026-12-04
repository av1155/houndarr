# Fresh install and the instance dialog

| Field | Value |
|---|---|
| Id | `fresh-install` |
| Runs | every full run. The real-keystroke Chrome walk of step 3 runs only when the `full:dialog-chrome` trigger fires: `select.sh "$RV_RANGE"` prints `dialog-chrome` on its `FULL:` line (the trigger's rows in `scripts/triggers.tsv` name `settings.js` and `instance_form.html`). Otherwise record the walk NOT RUN with the reason "not triggered" |
| Inputs from other scenarios | G0's `fresh-boot` result line, which already judged the key lines, schema, one-time markers, file modes, uid, health, setup and a clean stop on its own volume; this scenario does not repeat those |
| Port offsets (with browser host labels) | 5, browser host label `fresh`: `$(rv_bhost fresh 5)` |
| Network and mocks | network `$(rv_n fi-net)`; mock `$(rv_n fi-mock)` under alias `fi-mock` (`--items 200 --seed 42`), so instance URLs are `http://fi-mock:9100/<app>` |
| Volumes and fixtures | container and volume `$(rv_n fi)` on a new volume; no fixture. No other scenario reads it (rollback builds its own fresh database); it stays until cleanup for audits and W-verify, and its instances point at `http://fi-mock:9100/<app>`, so anything that boots it again starts a mock under that alias |
| Locks | `smoke-script` for step 6; `chrome` only for the Chrome walk, taken right before it and released right after |
| Time | about 20 minutes, plus about 16 for the Chrome walk. 1.14.0 run: 16 (about 1.5 of them on failed Chrome screenshots); the Chrome-only rerun 20, of which the walk took 16 |
| Stop conditions | the container fails to start or turns unhealthy; a save or test writes a `Traceback` or an `ERROR:` line; a refused save changes or adds a row; the security smoke script reports a FAIL or exits nonzero; the stop needs longer than 30 s or exits nonzero |
| Bullet rows | first run and setup, the Add and Edit instance dialog (connection test messages and colours, type-specific fields, number limits and messages, save locking), scripted form saves and their 422 handling, two-tab and stale-row behaviour, toasts, and the root-path security promises the smoke script checks |

Every code block below leaves out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh fresh-install || exit 1;`, which every Bash call needs. Browser commands use a shell function that each call defines right after the prefix:

```bash
pw() { (cd "$RV_PW" && playwright-cli -s="$RV_SESSION-fi" "$@"); };
```

playwright-cli writes `.playwright-cli/` into its current folder, hence the subshell in `$RV_PW`. Rows are `fresh-install.<step><letter>`.

## 1. Start on a new volume

```bash
rv_net "$(rv_n fi-net)"
rv_mock "$(rv_n fi-mock)" "$(rv_n fi-net)" fi-mock --items 200 --seed 42 > /dev/null
rv_vol "$(rv_n fi)"
rv_run "$(rv_n fi)" --network "$(rv_n fi-net)" -p "$(rv_port 5):8877" -e TZ=UTC -v "$(rv_n fi):/data" "$RV_IMAGE" > /dev/null
rv_wait "$(rv_n fi)" 'Application startup complete' 120
```

```bash
c="$(rv_n fi)"; h=""
for i in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Status}}' "$c")" = running ] || { echo "stopped: $(rv_exit "$c")"; break; }
  h="$(docker inspect -f '{{.State.Health.Status}}' "$c")"; [ "$h" = healthy ] && break; sleep 2
done
echo "health $h after about $((i * 2)) s"
rv_logs "$c" fi-boot
grep -n -F -e 'No instances configured' -e 'no enabled instances configured' "$RV_ART/logs/fi-boot.log"
grep -c -E '^(ERROR|CRITICAL):' "$RV_ART/logs/fi-boot.log"; rv_count "$c" Traceback; rv_count "$c" 'Application startup complete'
```

Expect: `healthy` within the cap (1.14.0 run: about 15 s); `"No instances configured. Visit the Settings page to add an instance."` and `"Supervisor: no enabled instances configured. Nothing to do."` once each, both at `WARNING:` level (`app.py` and `engine/supervisor.py` log them with `logger.warning`); 0 `ERROR:` or `CRITICAL:` lines and 0 `Traceback` beside a count of 1 for `Application startup complete`.

## 2. Setup and sign-in

```bash
rv_setup "$(rv_url 5)"; rv_setup "$(rv_url 5)"
rv_login "$(rv_url 5)" "$(rv_jar fi)"
```

Then the browser session (the password fill's output goes to `/dev/null`, since playwright-cli echoes the code it ran):

```bash
pw open "$(rv_bhost fresh 5)/login"
pw fill 'input[name="username"]' admin
pw fill 'input[name="password"]' "$RV_PASS" > /dev/null
pw click 'button[type="submit"]'
pw goto "$(rv_bhost fresh 5)/settings"
```

Expect: the first `rv_setup` 303 and the second 302 (`routes/pages.py` redirects to `/login` once setup is complete); `rv_login` 303; the Settings page loads with `"No instances configured yet."` in the table.

## 3. Add Instance dialog walk

Open a fresh dialog with `pw click '#add-instance-btn'`, and close one with its Cancel, `pw click 'dialog[open] form [data-close-add-instance-modal="true"]'` (the header's close button sits outside the form). Fill fields with `pw fill 'dialog[open] [name="<field>"]' '<value>'` and pick the type with `pw select 'dialog[open] [name="type"]' <type>`. Test a connection, and read the result, with one run-code call that clicks and waits for the response together (a separate wait can miss it; the click gets a shorter timeout than the wait so a timed-out wait cannot leave the click running):

```bash
T='async page => { const [r] = await Promise.all([page.waitForResponse(x => x.url().includes("/test-connection"), { timeout: 15000 }), page.click("dialog[open] [data-test-connection-btn]", { timeout: 10000 })]); await page.waitForTimeout(400); const s = page.locator("#instance-connection-status"); return { http: r.status(), text: (await s.textContent()).trim(), cls: await s.getAttribute("class"), save: await page.locator("#instance-submit-btn").isEnabled() }; }'
pw --raw run-code "$T" | jq -r . | jq .
```

Read the status without testing with `pw --raw run-code "async page => page.evaluate(() => ({ status: document.querySelector('#instance-connection-status').textContent.trim() }))" | jq -r . | jq -c .`. Count instances with `rv_q "$(rv_n fi)" "SELECT COUNT(*) n FROM instances"` before and after every save attempt.

a. Refusals. In a fresh dialog: the status reads `"Test connection before adding this instance."` and Save is off. Test with the URL empty, then with a URL (`http://fi-mock:9100/sonarr`) and the key empty.

   Expect: `"Instance URL is required."`, then `"Provide an API key."`, both red with Save off.

b. A refused host stays on screen. Type Sonarr, URL `http://127.0.0.1:9100/sonarr`, key `rv-sonarr-key`, test at once, then read the status again after 2 s.

   Expect: `"Instance URL points to a blocked address range ("` both times; the neutral prompt never replaces it.

c. Connection colours. Pass the colour classes `connection_status_response` and `connection_guard_response` set in `src/houndarr/routes/settings/_helpers.py` to `color.js`, which probes each:

   ```bash
   grep -o -E 'text-[a-z]+-[0-9]+' src/houndarr/routes/settings/_helpers.py | sort -u | jq -R . | jq -sc '{classes: .}' > "$RV_TMP/fi-color-p.json"; cat "$RV_TMP/fi-color-p.json"
   { printf 'P = %s,\n' "$(cat "$RV_TMP/fi-color-p.json")"; cat "$RV_BIN/color.js"; } > "$RV_TMP/fi-color.js"
   pw --raw run-code --filename="$RV_TMP/fi-color.js" | jq -r . | jq .
   ```

   The first line should list one success and one error class. playwright-cli 0.1.17 evaluates the file inside parentheses, so the parameter line is an assignment followed by a comma (`P = {...},`), never a `const` statement. Take the green sample from a fresh dialog: Sonarr, `http://fi-mock:9100/sonarr`, `rv-sonarr-key`, test, run `color.js`. Take the red sample from another fresh dialog, never right after a green test: once a test has passed, changing the URL turns the status parent itself red (`"Connection details changed. Test again"`), and the span then inherits the colour it should differ from. Use `http://fi-mock:9999/sonarr`, test, run `color.js`. Then the type check: type Sonarr, URL `http://fi-mock:9100/radarr`, test. Last, the served bundle: `curl -s "$(rv_url 5)/static/css/app.built.css" | grep -cF '.<class>{'` for each class in `fi-color-p.json`.

   Expect: green, the success text `"Connected to "` with `cls` holding the success class and `color` equal to `probes[<success class>]`; red, `cls` holding the error class and `color` equal to `probes[<error class>]`; in both, `color` differs from `probes.none` and from `inherited`. The type check reads `"Type mismatch: this URL is running "` Radarr, in red. Each class counts 1 in the served bundle. A class whose probe equals `probes.none` is missing from the bundle: a finding.

d. Type-specific fields. For each of the six types (`radarr sonarr lidarr readarr whisparr_v2 whisparr_v3`), select it and read which type-only blocks show:

   ```bash
   pw --raw run-code "async page => page.evaluate(() => { const out = {}; document.querySelectorAll('dialog[open] *').forEach(e => { for (const a of e.getAttributeNames()) { if (/^data-.*-only\$/.test(a)) { (out[a] = out[a] || []).push(getComputedStyle(e).display !== 'none'); } } }); return { type: document.querySelector('dialog[open] [name=type]').value, shown: out }; })" | jq -r . | jq -c .
   ```

   Expect: each `data-*-only` attribute's blocks show exactly for the types `APP_ONLY_TYPES` lists for it in `src/houndarr/static/js/settings.js`, and hide for the others. For every `[Unreleased]` row that names a dialog field, check here that the field sits in the section and shows for the types the row says.

e. Number limits. The bounds come from the `_first_out_of_range(...)` calls in `src/houndarr/services/instance_validation.py` (label, value, low, high); fields with a `max=` attribute in `src/houndarr/templates/partials/instance_form.html` are stopped by the browser and get their server check in step 4. In a fresh dialog: Radarr, name `Range Check`, `http://fi-mock:9100/radarr`, `rv-radarr-key`, test (green). Then, one field at a time, type its high bound plus one and click Add Instance (`pw click '#instance-submit-btn'`). Cover every field of the missing pass without a form `max`, one each of the cutoff and upgrade passes (turn the pass on first if its fields are hidden: `fill` refuses a hidden field), and every number field an `[Unreleased]` row names.

   Expect: each refused save shows, in red in the status, the field's label followed by `"must be "`, its high bound and `"or less."`, Save stays on, and the instance count does not change. A refused search setting keeps the tested connection verified (`connection_guard_response(..., connection=False)` in `_helpers.py`), so after restoring the value Add Instance saves without a new test.

f. Exponent input. In the same dialog, restore the last field, set Batch Size to `1e2`, and click Add Instance. Read it back: `rv_q "$(rv_n fi)" "SELECT name, batch_size FROM instances WHERE name = 'Range Check'"`.

   Expect: one new row with `batch_size` 100. `settings.js` sends a number input's parsed value, since the server refuses typed text such as `1e2`.

g. Double click. Fresh dialog: Sonarr, name `Sonarr`, `http://fi-mock:9100/sonarr`, `rv-sonarr-key`, test (green), then `pw dblclick '#instance-submit-btn'`.

   Expect: the count rises by exactly 1 and one row is named `Sonarr`: a save locks the form until it ends.

h. One instance per type. Add the other five through the dialog the same way, each tested green before Add Instance: `Radarr`, `Lidarr`, `Readarr`, `Whisparr v2` and `Whisparr v3`, URL `http://fi-mock:9100/<type>`, key `rv-<type>-key`.

   Expect: every test green; one row per type under those six names, plus `Range Check`, all enabled (`rv_q "$(rv_n fi)" "SELECT id, name, type, enabled FROM instances ORDER BY id"`).

i. Edit, switch type, Cancel. Note `updated_at` of `Radarr`, open its Edit (`pw click '#instance-row-<id> button[hx-get$="/edit"]'`), switch Type to Sonarr, read the type-only blocks as in d, switch back, and Cancel.

   Expect: the blocks follow the type as in d, and Cancel writes nothing (`updated_at` unchanged).

Screenshots (`pw screenshot` captures the viewport only; for a full page use `pw run-code "async page => { await page.screenshot({ path: '$RV_ART/shots/fi-<name>.png', fullPage: true }); }"`) go to `$RV_ART/shots/fi-*.png`: one per refusal, both colour samples, a refused number, and the six rows. Wait at least 300 ms after a toast shows before a screenshot: it fades in over about 240 ms.

Chrome walk, only when `full:dialog-chrome` fires: take the `chrome` lock (`rv_lock chrome 9`), then repeat a, b, c, e and g in Claude in Chrome on `$(rv_bhost fresh 5)`, typing the URL with real keystrokes (`computer` type) since `form_input` sets a field in one input event; no screenshots or GIFs (they failed in the 1.14.0 run), read results with `javascript_tool`. Log out in the app, close your tab and `rv_unlock chrome`. Read [traps.md](../traps.md) first.

## 4. Scripted saves

`rv_req` sends `HX-Request: true`, which decides the error shape. Keep the response headers with `-D`. Compare rows through a projection saved to a file (it holds a ciphertext, so never print it):

```bash
c="$(rv_n fi)"; b="$(rv_url 5)"; j="$(rv_jar fi)"
id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Sonarr'" | jq -r '.[0].id')"; echo "Sonarr is $id"
proj="SELECT id, name, type, url, encrypted_api_key, batch_size, sleep_interval_mins, hourly_cap, cooldown_days, queue_limit, enabled, created_at, updated_at FROM instances ORDER BY id"
rv_q "$c" "$proj" > "$RV_TMP/fi-rows-before.json"; rv_count "$c" 'HTMX validation error on' > "$RV_TMP/fi-htmx-before"
rv_req POST "$b" "$j" /settings/instances -D "$RV_TMP/fi-h1" \
  --data-urlencode name=Scripted --data-urlencode type=sonarr --data-urlencode url=http://fi-mock:9100/sonarr \
  --data-urlencode api_key=rv-sonarr-key --data-urlencode sonarr_search_mode=episode \
  --data-urlencode connection_verified=true --data-urlencode cooldown_days=99999
head -c 400 "$RV_BODY"; echo; grep -i '^hx-' "$RV_TMP/fi-h1"
```

```bash
c="$(rv_n fi)"; b="$(rv_url 5)"; j="$(rv_jar fi)"; id="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'Sonarr'" | jq -r '.[0].id')"
for v in 9223372036854775808 1e30; do
  rv_req POST "$b" "$j" "/settings/instances/$id" -D "$RV_TMP/fi-h-$v" \
    --data-urlencode name=Sonarr --data-urlencode type=sonarr --data-urlencode url=http://fi-mock:9100/sonarr \
    --data-urlencode api_key=__UNCHANGED__ --data-urlencode sonarr_search_mode=episode \
    --data-urlencode connection_verified=true --data-urlencode "batch_size=$v"
  printf 'body bytes %s: ' "$(wc -c < "$RV_BODY")"; head -c 300 "$RV_BODY"; echo; grep -i '^hx-' "$RV_TMP/fi-h-$v"
done
```

```bash
c="$(rv_n fi)"
proj="SELECT id, name, type, url, encrypted_api_key, batch_size, sleep_interval_mins, hourly_cap, cooldown_days, queue_limit, enabled, created_at, updated_at FROM instances ORDER BY id"
rv_q "$c" "$proj" > "$RV_TMP/fi-rows-after.json"; cmp "$RV_TMP/fi-rows-before.json" "$RV_TMP/fi-rows-after.json" && echo "rows unchanged"
echo "validation warnings: $(cat "$RV_TMP/fi-htmx-before") before, $(rv_count "$c" 'HTMX validation error on') now"
docker logs "$c" 2>&1 | grep -F 'HTMX validation error on' | tail -1 | grep -o 'int_parsing' | head -1
rv_count "$c" Traceback; docker logs "$c" 2>&1 | grep -c -E '^(ERROR|CRITICAL):'
```

The projection leaves out the offset and snapshot columns, which running cycles move. 9223372036854775808 is 2**63, the value the route tests use.

Expect, from the code at the commit:

- The create with `cooldown_days=99999` and the update with 2**63: 422, a body holding the field's message in a red span (`"Cooldown (days)"` and `"Batch Size"`, each followed by `"must be "`, the bound and `"or less."`), and an `HX-Retarget` header of `"#instance-connection-status"` (`connection_guard_response`).
- The update with `1e30`: the route types `batch_size` as `int`, so pydantic refuses it before any bound check; for an HX request the validation handler in `app.py` answers 422 with an empty body (0 bytes) and `HX-Reswap: none`, and logs one new WARNING `"HTMX validation error on "` naming `int_parsing`. Only `HX-Request: true` gives this shape; without it FastAPI answers JSON.
- `rows unchanged`; the validation warning count rose by exactly 1 (the positive control for the zero counts); 0 `Traceback`, 0 `ERROR:` or `CRITICAL:`.

## 5. Two tabs

Two throwaway instances, so the six from step 3 stay:

```bash
c="$(rv_n fi)"; b="$(rv_url 5)"; j="$(rv_jar fi)"
rv_add "$b" "$j" TwoTab1 radarr http://fi-mock:9100/radarr chronological
rv_add "$b" "$j" TwoTab2 radarr http://fi-mock:9100/radarr chronological
rv_q "$c" "SELECT id, name FROM instances WHERE name LIKE 'TwoTab%' ORDER BY id"
```

```bash
c="$(rv_n fi)"
x1="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'TwoTab1'" | jq -r '.[0].id')"
x2="$(rv_q "$c" "SELECT id FROM instances WHERE name = 'TwoTab2'" | jq -r '.[0].id')"
RV_SHOT_PREFIX=fi-two-tabs uv run --frozen --group e2e python "$RV_BIN/two-tabs.py" "$(rv_bhost fresh 5)" "$x1" "$x2" | tee "$RV_ART/logs/fi-two-tabs.json"
```

If part 3's screenshot caught the toast half drawn, rerun that part alone on a third throwaway instance: add `TwoTab3` the same way, read its id into `x3`, then run `two-tabs.py "$(rv_bhost fresh 5)" --toast-shot "$x3"` with `RV_SHOT_PREFIX=fi-two-tabs-toast`.

Expect, from the code at the commit:

- Both `*_test_before_delete`: http 200, status `"Connected to "`, Save on.
- Both deletes: http 200 (an empty 200 lets HTMX drop the row), the confirm text names the instance, the row is gone from tab A.
- `p1_b_test_after_delete`: http 422, status `"Instance not found."`, Save off (a failed test turns Save off); no toast.
- `p2_b_save_enabled_before_save` true; `p2_b_save`: http 422, status `"Instance not found."`, Save off afterwards, no toast. Save comes before the second test here because a failed test turns Save off, so "test, then save" never reaches Save.
- `p2_b_test_after_save`: http 422, `"Instance not found."`.
- `p3_b`: the stale row is still in tab B; its Edit answers 404; a toast reads `"Request failed (HTTP "` 404 `"). Reload the page and try again."` (`settings.js` toasts a failed dialog open, since `app.js` toasts failed mutations only); no dialog opens; the toast's opacity is `1` at the screenshot.
- `a_rows_end` lists no `TwoTab` row, and `rv_q "$(rv_n fi)" "SELECT COUNT(*) n FROM instances WHERE name LIKE 'TwoTab%'"` reads 0.

## 6. Security smoke script at the root path

Last before the stop: each run trips the per-IP login bucket for 60 s, and every client of the published port shares that bucket. The script keeps its state in four fixed `/tmp/houndarr_smoke_*` files, so it runs only under the lock and only when no other copy runs:

```bash
rv_lock smoke-script 9
```

```bash
pgrep -fl 'security_smoke_tes[t].sh' || echo "no other smoke run"
```

The bracket keeps `pgrep` from matching this call's own shell. If another run shows, `rv_unlock smoke-script` and wait. Otherwise:

```bash
HOUNDARR_CONTAINER="$(rv_n fi)" bash scripts/security_smoke_test.sh "$(rv_url 5)" "$RV_PASS" > "$RV_ART/logs/fi-smoke.log" 2>&1; echo "smoke exit $?"
rv_unlock smoke-script
grep -cF '[FAIL]' "$RV_ART/logs/fi-smoke.log"; grep -cF '[PASS]' "$RV_ART/logs/fi-smoke.log"; grep -F '[WARN]' "$RV_ART/logs/fi-smoke.log"
```

Expect: exit 0; 0 `[FAIL]` beside a positive `[PASS]` count; every `[WARN]` line recorded with a reason that holds. The script sweeps the unauthenticated routes, the health body, path traversal, forwarded-for spoofing, API keys in `/api/status`, CSRF on admin routes, the login and factory-reset limiters (wrong passwords only, so nothing is reset), the key file's mode, the Fernet prefixes, a non-root PID 1, and no added capabilities or privileged mode. The URL-base smoke script and this script under a base run in the proxy-helm scenario.

## 7. Stop

```bash
c="$(rv_n fi)"
t0="$(date -u +%s)"; docker stop -t 30 "$c" > /dev/null; echo "stop took $(($(date -u +%s) - t0)) s: $(rv_exit "$c")"
rv_count "$c" 'Houndarr shutting down'; rv_count "$c" 'Supervisor: all tasks stopped'
rv_count "$c" Traceback; rv_count "$c" 'Application startup complete'
rv_logs "$c" fi-final
docker stop -t 30 "$(rv_n fi-mock)" > /dev/null
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION-fi" close)
```

Expect: `exited 0` in well under 30 s; `"Houndarr shutting down"` 1 and `"Supervisor: all tasks stopped"` 1 (`Supervisor.stop` logs it only when tasks were running, so a container with no enabled instance never logs it); 0 `Traceback` beside 1 for the control. Leave the container and volume for cleanup.

## Evidence to save

- `$RV_ART/logs/`: `fi-boot.log`, `fi-final.log`, `fi-two-tabs.json`, `fi-smoke.log`, and `rv_rec` captures of the instance reads after steps 3e to 3h and 4.
- `$RV_ART/shots/fi-*.png` and `fi-two-tabs-*.png`.
- In the rows: each `color.js` result (text, classes, colours, probes), each test-connection result, the instance counts around every refused save, the 422 headers and body sizes of step 4, and the smoke script's last lines.

## Known limits

- The headless walk fills fields in one event; real keystrokes can race the dialog's 80 ms status timer (`settings.js`), which only the Chrome walk exercises. The 1.14.0 Chrome walk recorded such a race that predates that release.
- Chrome screenshots and GIFs failed in the 1.14.0 run with `Detached while handling command.`; playwright-cli carries the visual record.
- HTTPS, `HOUNDARR_SECURE_COOKIES` and real reverse proxies are not covered here: the server is plain HTTP on a published port.
- The app writes no access log, so HTTP statuses come from curl or the browser, never from the container log.
- The smoke script's limiter checks share one bucket per source address; on Colima every host client arrives from the same gateway address, so the bucket stays tripped for 60 s for every client of this container.
