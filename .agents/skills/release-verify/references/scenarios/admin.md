# Admin actions, Settings, toasts and dialog races

| Field | Value |
|---|---|
| Id | `admin` |
| Runs | when `select.sh "$RV_RANGE"` lists `admin` on its `FULL:` line (the `full:admin` globs in `scripts/triggers.tsv`), or when the matrix gives it a row ([release-matrix.md](../release-matrix.md)) |
| Inputs from other scenarios | none. It needs setup's `RV_IMAGE`; `rv_faults` runs `scripts/fault_runner.py`, whose header documents its flags and rule fields |
| Port offsets | 12 (admin): curl uses `$(rv_url 12)`; playwright-cli and Python Playwright open `$(rv_bhost adm 12)` (host label `adm`) |
| Network and mocks | `$(rv_n adm-net)`, with the `rv_mock` mock `$(rv_n adm-mock)` (alias `adm-mock`) and the `rv_faults` runner `$(rv_n adm-faults)` (alias `adm-faults`), both `--items 200 --seed 42` |
| Volumes and fixtures | `$(rv_n adm)`, new; no fixture |
| Locks | none: curl, headless playwright-cli and Python Playwright only. Every client from the host shares the container's login rate-limit bucket, so step 5's two 60 s waits hold up this scenario's own browser steps, nobody else's |
| Time | about 30 minutes: setup 3, reset and the injected failures 7, delete 2, rate limits 4 (two 61 s waits), toasts 3, Run now 4, dialog races 3, stop 1. 1.14.0 run: 25 minutes, two of them rate-limit windows |
| Stop conditions | a Reset or Clear all logs that reports a failure but changed a row, or reports success without changing them; a password change or factory reset accepted with a wrong password, or a factory reset that runs at all; the container not healthy within 90 s of the toasts step's restart; a 500 from Settings, the dashboard or `/api/status` after the delete |
| Bullet rows | Admin actions (policy reset, Clear all logs, factory reset), their flashes and all-or-nothing writes; the Settings page with failing or deleted instances; rate limits on password change and factory reset; toasts for an unreachable server and for refused requests; Run now responses and button states; races in the instance dialog (a late Test Connection result, a save from a cancelled dialog, a toggle during a save); deleting and toggling instances |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh admin || exit 1; c="$(rv_n adm)"; net="$(rv_n adm-net)"; mock="$(rv_n adm-mock)"; faults="$(rv_n adm-faults)"; base="$(rv_url 12)"; web="$(rv_bhost adm 12)"; jar="$(rv_jar adm)"; . "$RV_BIN/edit.sh"; alive() { [ "$(docker inspect -f '{{.State.Status}}' "$1" 2> /dev/null)" = running ] || { echo "$1 is not running: $(rv_exit "$1")"; return 1; }; };
```

`alive <container>` ends each polling loop and wait early once the container has stopped, and says so. `rv_edit` (scripts/edit.sh) drives one Edit dialog in playwright-cli session `$RV_SESSION`, opening it and logging in on first use, and leaves the session open for the next call; close it at the end, and before returning early: `(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)`. Fault rules go to the runner with `rv_mcall "$faults" PUT /__rules__ '<JSON list>'` and are cleared with `'[]'`; `rv_mcall "$faults" GET /__rules__` shows each rule's hit count. The Python scripts run from `$RV_WT` (where the prefix leaves the shell) with `uv run --frozen --group e2e python`, log in as admin with `RV_PASS`, print one JSON object and exit 0 when every step ran. The Admin actions go through curl with `rv_req`, which sends the CSRF token and `HX-Request: true` as the Admin panel does; the browser suite in g0 drives the panel itself (the Admin toggle, the in-page confirm and the flash). Rows with newlines break `jq`, so read messages through `rv_rows`, `rv_newest` or `replace(message, char(10), '\n')`.

## Instances

On a new volume the ids follow the add order:

| Id | Name | Type | URL | Used for |
|---|---|---|---|---|
| 1 | Sonarr | sonarr | `http://adm-mock:9100/sonarr` | reset, Run now twice, the second dialog of the races |
| 2 | Radarr | radarr | `http://adm-mock:9100/radarr` | the injected reset failure, the stopped toggle, Run now refused |
| 3 | Slow | sonarr | `http://adm-faults:9100/sonarr` | dialog races behind a delay rule |
| 4 | Doomed | lidarr | `http://adm-faults:9100/lidarr` | deleting a failing instance |
| 5 | Gone A | radarr | `http://adm-mock:9100/radarr` | throwaway: the delete while Houndarr is stopped |
| 6 | Gone B | radarr | `http://adm-mock:9100/radarr` | throwaway: deleted in another tab |

The throwaway instances keep Sonarr, Radarr and Slow alive for steps 7 to 9.

## 1. Start, set up and add the instances

```bash
rv_net "$net" || exit 1
rv_mock "$mock" "$net" adm-mock --items 200 --seed 42 > /dev/null || exit 1
rv_faults "$faults" "$net" adm-faults --items 200 --seed 42 > /dev/null || exit 1
rv_vol "$c" || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 12):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 120 || exit 1
for m in "$mock" "$faults"; do rv_wait "$m" 'Application startup complete' 60 || exit 1; done
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
echo "1 $(rv_add "$base" "$jar" Sonarr sonarr http://adm-mock:9100/sonarr random)"
echo "2 $(rv_add "$base" "$jar" Radarr radarr http://adm-mock:9100/radarr random)"
echo "3 $(rv_add "$base" "$jar" Slow sonarr http://adm-faults:9100/sonarr random)"
echo "4 $(rv_add "$base" "$jar" Doomed lidarr http://adm-faults:9100/lidarr random)"
echo "5 $(rv_add "$base" "$jar" 'Gone A' radarr http://adm-mock:9100/radarr random)"
echo "6 $(rv_add "$base" "$jar" 'Gone B' radarr http://adm-mock:9100/radarr random)"
rv_rec adm-1-instances rv_q "$c" "SELECT id, name, type, enabled FROM instances ORDER BY id"
```

Expect: the container, the mock and the runner log their startup line; setup 303, login 303, each add 200 (any other code is a refusal whose text is in `$RV_BODY`), and ids 1 to 6 as in the table, all enabled.

## 2. Policy reset

Give Sonarr non-default values, among them a tag filter, which a reset keeps:

```bash
rv_mcall "$mock" PUT /__tags__/sonarr '{"tags":[{"id":9,"label":"rv-keep"}],"items":{}}' > /dev/null
rv_edit adm-2-custom "$(jq -cn --arg b "$web" '{base: $b, id: 1, checks: {missing_enabled: false}, inputs: {upgrade_series_window_size: 20, batch_size: 7, sleep_interval_mins: 45, tag_filter_exclude: "rv-keep"}}')"
cols="id, name, type, url, enabled, missing_enabled, upgrade_series_window_size, batch_size, sleep_interval_mins, tag_filter_exclude, created_at, updated_at"
rv_rec adm-2-before rv_q "$c" "SELECT $cols FROM instances WHERE id = 1"
echo "reset $(rv_req POST "$base" "$jar" /settings/admin/reset-instances)"
echo "success flash $(grep -cF 'data-admin-flash-tone="success"' "$RV_BODY"), message $(grep -cF 'Policy settings reset to defaults for' "$RV_BODY"), table swap $(grep -cF 'innerHTML:#instance-tbody' "$RV_BODY")"
echo "Sonarr batch cell: $(awk '/id="instance-row-1"/,/<\/tr>/' "$RV_BODY" | awk '/data-col="batch"/,/<\/td>/' | tr -s ' \n' ' ')"
rv_rec adm-2-after rv_q "$c" "SELECT $cols FROM instances WHERE id = 1"
rv_q "$c" "SELECT action, cycle_trigger, message FROM search_log WHERE message LIKE 'Policy settings reset to defaults%'" | jq -c '.[]'
rv_edit adm-2-read "$(jq -cn --arg b "$web" '{base: $b, id: 1, read: ["missing_enabled", "upgrade_series_window_size", "batch_size", "sleep_interval_mins", "tag_filter_exclude"], test: false, save: false}')"
```

Expect: the edit saves (Test Connection 200, Save 200). The reset answers 200 with a `"data-admin-flash-tone"` success flash reading `"Policy settings reset to defaults for "` 6 instances, and the out-of-band table body (`"innerHTML:#instance-tbody"` in `partials/admin/reset_flash.html`), which is how the rows update without a reload; Sonarr's batch cell reads `<batch> / <sleep>m` with the values of `DEFAULT_BATCH_SIZE` and `DEFAULT_SLEEP_INTERVAL_MINUTES` in `config.py`. Stored after: Missing on, the window at `DEFAULT_UPGRADE_SERIES_WINDOW_SIZE`, batch and sleep at their defaults, and every other policy column at its value in `_policy_defaults()` (`services/admin.py`); name, type, URL, Enabled, `created_at` and `tag_filter_exclude` (`rv-keep`) unchanged, `updated_at` moved. One audit row with trigger `system` holds the same message. The dialog read agrees with the stored row.

## 3. All or nothing under an injected failure

Disable all six instances, so no cycle writes while the snapshots are compared, and wait until the log holds still:

```bash
for i in 1 2 3 4 5 6; do echo "toggle $i: $(rv_req POST "$base" "$jar" "/settings/instances/$i/toggle-enabled")"; done
prev=-1; for _ in $(seq 1 6); do alive "$c" || break; cur="$(rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n')"; [ "$cur" = "$prev" ] && break; prev="$cur"; for _ in 1 2 3 4 5 6; do sleep 5; done; done; echo "search_log still at id $cur"
rv_q "$c" "SELECT id, enabled FROM instances ORDER BY id" | jq -c '.[]'
```

A failing policy reset. The trigger refuses every matching write while it exists, so drop it right after the check:

```bash
rv_q "$c" "SELECT * FROM instances ORDER BY id" | jq -S 'map(del(.encrypted_api_key))' > "$RV_ART/logs/adm-3-instances-before.json"
rv_x "$c" "CREATE TRIGGER rv_fail_second BEFORE UPDATE ON instances WHEN OLD.id = 2 BEGIN SELECT RAISE(ABORT, 'rv injected'); END;"
T="$(rv_now)"; echo "reset $(rv_req POST "$base" "$jar" /settings/admin/reset-instances)"
echo "danger flash $(grep -cF 'data-admin-flash-tone="danger"' "$RV_BODY"), message $(grep -cF 'Policy reset failed, so no instance was changed.' "$RV_BODY")"
rv_x "$c" "DROP TRIGGER rv_fail_second;"
rv_q "$c" "SELECT * FROM instances ORDER BY id" | jq -S 'map(del(.encrypted_api_key))' > "$RV_ART/logs/adm-3-instances-after.json"
cmp "$RV_ART/logs/adm-3-instances-before.json" "$RV_ART/logs/adm-3-instances-after.json" && echo "instances unchanged"
echo "log since T: failure $(docker logs --since "$T" "$c" 2>&1 | grep -cF 'Policy reset failed; no instance was changed'), Traceback $(docker logs --since "$T" "$c" 2>&1 | grep -cF Traceback), injected $(docker logs --since "$T" "$c" 2>&1 | grep -cF 'rv injected')"
```

Expect: 422 with the danger flash `"Policy reset failed, so no instance was changed."` and `"See the container logs for details."`; `cmp` finds the two files equal, `updated_at` included (step 2's reset is the control that this comparison sees a committed write); the log holds `"Policy reset failed; no instance was changed"` with a `Traceback` that names the injected abort. Leave `encrypted_api_key` out of every row diff: each save writes a new token for the same key.

A failing Clear all logs:

```bash
docker exec -i "$c" python - snap < "$RV_BIN/rvdb.py" | jq -c '.tables.search_log | {count, sha}' > "$RV_ART/logs/adm-3-log-before.txt"
rv_x "$c" "CREATE TRIGGER rv_fail_breadcrumb BEFORE INSERT ON search_log WHEN NEW.cycle_trigger = 'system' BEGIN SELECT RAISE(ABORT, 'rv injected'); END;"
T="$(rv_now)"; echo "clear $(rv_req POST "$base" "$jar" /settings/admin/clear-logs)"
echo "danger flash $(grep -cF 'data-admin-flash-tone="danger"' "$RV_BODY"), message $(grep -cF 'Clearing logs failed, so nothing was removed.' "$RV_BODY")"
rv_x "$c" "DROP TRIGGER rv_fail_breadcrumb;"
docker exec -i "$c" python - snap < "$RV_BIN/rvdb.py" | jq -c '.tables.search_log | {count, sha}' > "$RV_ART/logs/adm-3-log-after.txt"
cmp "$RV_ART/logs/adm-3-log-before.txt" "$RV_ART/logs/adm-3-log-after.txt" && echo "log rows unchanged: $(cat "$RV_ART/logs/adm-3-log-after.txt")"
echo "log since T: failure $(docker logs --since "$T" "$c" 2>&1 | grep -cF 'Clearing logs failed; no row was removed'), Traceback $(docker logs --since "$T" "$c" 2>&1 | grep -cF Traceback)"
echo "clear without the trigger $(rv_req POST "$base" "$jar" /settings/admin/clear-logs): $(grep -oE 'Cleared [0-9]+ log rows?' "$RV_BODY")"
rv_q "$c" "SELECT COUNT(*) n, MAX(message) AS message FROM search_log" | jq -c '.[0]'
```

Expect: 422 with the danger flash `"Clearing logs failed, so nothing was removed."`, the same row count and hash before and after, and `"Clearing logs failed; no row was removed"` with a `Traceback` in the log. Without the trigger the same request answers 200 with `"Cleared "` and leaves one row, `"Audit log cleared by admin"` (the control). Both triggers went through `rv_x` on the running container, which WAL allows.

Then enable Sonarr, Radarr and Slow again, since steps 6 to 9 need them enabled:

```bash
for i in 1 2 3; do echo "toggle $i: $(rv_req POST "$base" "$jar" "/settings/instances/$i/toggle-enabled")"; done
rv_q "$c" "SELECT id, enabled FROM instances ORDER BY id" | jq -c '.[]'
```

## 4. Delete a failing instance

```bash
echo "enable Doomed $(rv_req POST "$base" "$jar" /settings/instances/4/toggle-enabled)"
rv_mcall "$faults" PUT /__rules__ '[{"match": "/lidarr/", "status": 401}]'
echo "run now $(rv_req POST "$base" "$jar" /api/instances/4/run-now)"
for _ in $(seq 1 24); do alive "$c" || break; a="$(rv_q "$c" "SELECT action FROM search_log WHERE id = (SELECT MAX(id) FROM search_log WHERE instance_id = 4)" | jq -r '.[0].action // empty')"; [ "$a" = error ] && break; sleep 5; done; echo "Doomed newest: $a"; rv_rows "$c" 4 3
echo "delete $(rv_req DELETE "$base" "$jar" /settings/instances/4)"
for u in /settings / /api/status '/logs?hide_system=false'; do echo "$u $(rv_req GET "$base" "$jar" "$u")"; done
rv_req GET "$base" "$jar" /settings > /dev/null; echo "rows on Settings: $(grep -oE 'id="instance-row-[0-9]+"' "$RV_BODY" | tr '\n' ' ')"
rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE instance_id IS NULL AND cycle_trigger IS NOT 'system'" | jq -c '.[0]'
rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; rv_mcall "$faults" PUT /__rules__ '[]' > /dev/null
```

Expect: Run now 202, the rule's `hits` above 0, and Doomed's newest row an error before the delete; the DELETE 200; `/settings`, `/`, `/api/status` and the Logs page 200, Settings listing rows 1, 2, 3, 5 and 6 only. Doomed's rows stay in the log with no instance (`ON DELETE SET NULL`), and Settings reads failing marks by walking `instances` (`fetch_active_error_instance_ids`), so a deleted instance's error cannot break the page.

## 5. Rate limits on password change and factory reset

Both share the per-IP bucket that guards `/login`: `_LOGIN_MAX_ATTEMPTS` wrong attempts within `_LOGIN_WINDOW_SECONDS` (`auth/rate_limit.py`), after which the next attempt is refused before the password is checked. Never send the right password to the factory reset.

```bash
for i in 1 2 3 4 5 6; do echo "password try $i: $(rv_req POST "$base" "$jar" /settings/account/password -D "$RV_TMP/adm-hdr" --data-urlencode "current_password=wrong-$i" --data-urlencode 'new_password=NotUsed-1x' --data-urlencode 'new_password_confirm=NotUsed-1x'), incorrect $(grep -cF 'Current password is incorrect.' "$RV_BODY"), too many $(grep -cF 'Too many password attempts. Try again in a minute.' "$RV_BODY"), swap header $(grep -ciF 'x-houndarr-swap-error' "$RV_TMP/adm-hdr")"; done
for _ in $(seq 1 13); do alive "$c" || break; sleep 5; done; echo "waited until $(rv_now)"
```

```bash
n0="$(rv_q "$c" "SELECT COUNT(*) n FROM instances" | jq -r '.[0].n')"
for i in 1 2 3 4 5 6; do echo "factory reset try $i: $(rv_req POST "$base" "$jar" /settings/admin/factory-reset -D "$RV_TMP/adm-hdr" --data-urlencode confirm_phrase=RESET --data-urlencode "current_password=wrong-$i"), incorrect $(grep -cF 'Current password is incorrect.' "$RV_BODY"), too many $(grep -cF 'Too many attempts. Try again in a minute.' "$RV_BODY"), swap header $(grep -ciF 'x-houndarr-swap-error' "$RV_TMP/adm-hdr")"; done
echo "instances $n0 -> $(rv_q "$c" "SELECT COUNT(*) n FROM instances" | jq -r '.[0].n'); $(rv_exit "$c")"
echo "rejections logged: $(docker logs "$c" 2>&1 | grep -cF 'Factory reset rejected: incorrect current_password from '), password $(docker logs "$c" 2>&1 | grep -cF 'Password change rejected: incorrect current_password from ')"
for _ in $(seq 1 13); do alive "$c" || break; sleep 5; done; echo "waited until $(rv_now)"
```

Expect: tries 1 to 5 answer 422 with `"Current password is incorrect."`; try 6 answers 429 with `"Too many password attempts. Try again in a minute."` (password) or `"Too many attempts. Try again in a minute."` (factory reset) and the `"X-Houndarr-Swap-Error"` header, which tells `app.js` to swap the 429 body into the page instead of a toast. The instance count and the container's restart count are unchanged, and the log holds one rejection line per wrong attempt, its address the client IP. The last wait lets the bucket drain before the browser steps log in.

## 6. Toasts while Houndarr is stopped, and for a deleted instance

```bash
uv run --frozen --group e2e python "$RV_BIN/stopped-toasts.py" "$web" "$c" --edit-id 1 --toggle-id 2 --delete-id 5 --shot-prefix adm-6-stopped > "$RV_ART/logs/adm-6-stopped-toasts.json"; echo "exit $?"
jq -c '{toasts, send_errors, dialogs_after_save, healthy_after_start, error}' "$RV_ART/logs/adm-6-stopped-toasts.json"
jq -c '[.rows_before == .rows_after]' "$RV_ART/logs/adm-6-stopped-toasts.json"
rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"; rv_q "$c" "SELECT id, enabled FROM instances WHERE id IN (2, 5)" | jq -c '.[]'
```

Expect: three toasts, one per action (Save Changes, Radarr's toggle, Gone A's Delete through the in-page confirm), each `"Could not reach Houndarr. Check that it is running, then try again."` from `app.js`'s `htmx:sendError` handler, the Save toast drawn inside the open dialog (`inDialog` true) and the dialog still open; three send errors (two POSTs and a DELETE); the rows the same before and after; `healthy_after_start` true, and Radarr's Enabled and Gone A unchanged in the database.

```bash
uv run --frozen --group e2e python "$RV_BIN/deleted-toggle.py" "$web" --id 6 --shot-prefix adm-6-deleted-toggle > "$RV_ART/logs/adm-6-deleted-toggle.json"; echo "exit $?"
jq -c '{a_delete_http, b_stale_row_count, b_toggle_http, b_toggle_body, b_toasts, error}' "$RV_ART/logs/adm-6-deleted-toggle.json"
```

Expect: tab A's DELETE 200; tab B's stale toggle 404 with the body `"Not found"`, and its toast `"Request failed (HTTP "` 404 `"). Reload the page and try again."` (`requestFailedMessage` in `app.js`: only a 409 with a JSON detail shows its own text).

## 7. Run now refused on a stale card

```bash
uv run --frozen --group e2e python "$RV_BIN/runnow-refused.py" "$web" --id 2 --shot-prefix adm-7-runnow-refused > "$RV_ART/logs/adm-7-runnow-refused.json"; echo "exit $?"
jq -c '{secs_since_poll_at_click, b_run_now_disabled_at_click, run_now_http, run_now_body, b_toasts, error}' "$RV_ART/logs/adm-7-runnow-refused.json"
[ "$(rv_q "$c" "SELECT enabled FROM instances WHERE id = 2" | jq -r '.[0].enabled')" = 0 ] && echo "enable Radarr $(rv_req POST "$base" "$jar" /settings/instances/2/toggle-enabled)"
rv_q "$c" "SELECT id, enabled FROM instances WHERE id = 2" | jq -c '.[0]'
```

The script waits for a status poll first, since a stale tab must click within 30 s of its last poll before the redraw disables the button.

Expect: Run now 409 with the detail `"Instance is disabled"` (`routes/api/status.py`), and tab B's toast shows that text, since `app.js` shows a 409's JSON detail. When `secs_since_poll_at_click` is 25 or more, or the button was already disabled at the click, the card was not stale: run the block again (it enables Radarr only while it is disabled, and the last line must show `enabled` 1 before the rerun).

## 8. Run now clicked again while it shows Queued

Give Sonarr a long cycle, so the first run is still going when the second request arrives (Run now de-duplicates):

```bash
rv_edit adm-8-long-cycle "$(jq -cn --arg b "$web" '{base: $b, id: 1, inputs: {batch_size: 20, cooldown_days: 0, hourly_cap: 1000}}')"
uv run --frozen --group e2e python "$RV_BIN/runnow-twice.py" "$web" --id 1 --shot-prefix adm-8-runnow-twice > "$RV_ART/logs/adm-8-runnow-twice.json"; echo "exit $?"
jq -c '.run_a.summary, .run_b.summary, .error' "$RV_ART/logs/adm-8-runnow-twice.json"
```

Expect, in both runs: `labels_while_second_in_flight` holds only `"Running…"` with the button disabled, `first_label_after_second_response` is `"Queued"`, and both statuses are 202. In run B the second request stays in flight about 2.5 s (`second_in_flight_ms` at least 2500) and the label never turns back to `"Run now"` or `"Queued"` inside it: `completeRunNowRequest` in `static/js/dashboard.js` lets only the newest request's timers change the button.

## 9. Dialog races behind a slow *arr

```bash
rv_mcall "$faults" PUT /__rules__ '[{"match": "/system/status", "delay": 8}]'
rv_q "$c" "SELECT id, enabled FROM instances WHERE id IN (1, 3)" | jq -c '.[]'
uv run --frozen --group e2e python "$RV_BIN/dialog-races.py" "$web" --slow-id 3 --other-id 1 --shot-prefix adm-9-races > "$RV_ART/logs/adm-9-dialog-races.json"; echo "exit $?"
jq -c '."test-change"[] | {field, ui_after_change, late: .late_result.http, ui_after_late_result}' "$RV_ART/logs/adm-9-dialog-races.json"
jq -c '."cancelled-save" | {dialogs_after_cancel, late_save, after_late_save}' "$RV_ART/logs/adm-9-dialog-races.json"
jq -c '."toggle-during-save" | {b_toggle, a_save, a_after_save}' "$RV_ART/logs/adm-9-dialog-races.json"
rv_q "$c" "SELECT id, enabled FROM instances WHERE id = 3" | jq -c '.[]'
rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; rv_mcall "$faults" PUT /__rules__ '[]' > /dev/null
```

Slow must be enabled before the run (step 3 enabled it again). Each Test Connection and each Save of Slow then takes about 8 s; the whole script about 90 s. The rule's `hits` counts every delayed request, so 0 means no connection test or save reached the runner and the races did not run behind the delay.

Expect:

- `test-change`, for the URL, the API key and the Type: right after the change Save is disabled and `verified` is `false`; after the late result lands (HTTP 200, a passing body), the status text, Save and `verified` are as they were right after the change. The late result is dropped because the connection fields changed under it (`connectionFieldsVersion` in `static/js/settings.js`), and nothing turns Save on.
- `cancelled-save`: no dialog after the cancel; after the late save lands, one dialog is open with the name `typed by rv` and the other instance's title. The late save closes nothing; count that part only when `late_save.http` is 200, since a refused save closes nothing anyway (rerun on any other status).
- `toggle-during-save`: tab B's toggle answers 200 while the save is pending, tab A's save 200, and afterwards the stored `enabled` for Slow is the state tab B set (0 when Slow started enabled) and tab A's row offers `"Enable"`: an Edit save does not write `enabled`. If tab B's toggle landed after tab A's save answered (`b_toggle.at` later than `a_save.at`, the time the save's response arrived), the case did not race: run that part again (`dialog-races.py ... toggle-during-save`) after enabling Slow.

## 10. Stop and read the log

```bash
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" admin
L="$RV_ART/logs/admin.log"; echo "shutdown $(grep -cF 'Houndarr shutting down' "$L"); Traceback $(grep -cF Traceback "$L"); injected $(grep -cF 'rv injected' "$L")"
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)
```

Expect: exit 0; `"Houndarr shutting down"` once for each stop (the toasts step's and this one); every `Traceback` pairs with one of step 3's injected aborts or a rule this scenario armed (read any other, `rv_pair_errors` helps).

## Evidence to save

- `rv_rec` reads `adm-1-instances`, `adm-2-before`, `adm-2-after`, and the `$RV_ART/logs/adm-3-*` snapshots and their `cmp` lines.
- Each Admin response's status and flash counts as printed, pasted into the evidence file.
- `$RV_ART/logs/edit-adm-*.json` for the dialog edits and the read.
- The JSON of each Python script, `$RV_ART/logs/adm-6-*.json` to `adm-9-*.json`, and their screenshots in `$RV_ART/shots/adm-*.png`.
- `$RV_ART/logs/admin.log`, saved after the stop.
- The rules armed in steps 4 and 9, with their hit counts and the time each was armed and cleared.

## Known limits

- The Admin panel's browser flow (the Admin toggle, the in-page confirm, the flash) is the browser suite's in g0; here the actions go through curl. To drive them in a browser, watch `#admin-flash` with a MutationObserver installed before the click: the flash clears after about 3.2 s.
- Factory reset's success path and its proxy-mode form (a typed user name) are not run; the wrong-password and rate-limit paths are.
- The rate-limit bucket lives in the process: a restart empties it.
- The races run headless in Chromium against an 8 s delay rule; a busy VM can move the toggle outside the save, which the script's times show. Real keystrokes in the instance dialog belong to fresh-install's Chrome walk.
- The 1.14.0 run's Claude in Chrome screenshots failed, so the visual record is the Python Playwright screenshots.
