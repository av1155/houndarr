# Admin actions, Settings, toasts and dialog races

| Field | Value |
|---|---|
| Id | `admin` |
| Runs | when `select.sh "$RV_RANGE"` lists `admin` on its `FULL:` line (the `full:admin` globs in `scripts/triggers.tsv`), or when the matrix gives it a row ([release-matrix.md](../release-matrix.md)) |
| Inputs from other scenarios | none. It needs setup's `RV_IMAGE`, and `RV_CONTROL_IMAGE` (v1.14.0) for step 12; `rv_faults` runs `scripts/fault_runner.py`, whose header documents its flags and rule fields |
| Port offsets | 12 (admin): curl uses `$(rv_url 12)`; playwright-cli and Python Playwright open `$(rv_bhost adm 12)` (host label `adm`) |
| Network and mocks | `$(rv_n adm-net)`, with the `rv_mock` mock `$(rv_n adm-mock)` (alias `adm-mock`) and the `rv_faults` runner `$(rv_n adm-faults)` (alias `adm-faults`), both `--items 200 --seed 42` |
| Volumes and fixtures | `$(rv_n adm)` and, in step 12, `$(rv_n adm-old)`, both new; no fixture |
| Locks | none: curl, headless playwright-cli and Python Playwright only. Every client from the host shares the container's login rate-limit bucket, so step 5's two waits hold up this scenario's own browser steps, nobody else's |
| Time | about 15 minutes, two and a half of them rate-limit waits of 65 s each |
| Stop conditions | a Reset or Clear all logs that reports a failure but changed a row, or reports success without changing them; a password change or factory reset accepted with a wrong password, or a factory reset that runs at all; a closed prompt that still runs its action; a typed password in an address; the container not healthy within 90 s of the toasts step's restart; a 500 from Settings, the dashboard or `/api/status` after the delete |
| Bullet rows | Admin actions (policy reset, Clear all logs, factory reset), their prompts, flashes and all-or-nothing writes; the Settings page with failing or deleted instances; rate limits on password change and factory reset; toasts for an unreachable server and for refused requests; Run now responses and button states; races in the instance dialog (a late Test Connection result, a save from a cancelled dialog, a toggle during a save); deleting and toggling instances |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh admin || exit 1; c="$(rv_n adm)"; net="$(rv_n adm-net)"; mock="$(rv_n adm-mock)"; faults="$(rv_n adm-faults)"; base="$(rv_url 12)"; web="$(rv_bhost adm 12)"; jar="$(rv_jar adm)"; logs="$RV_ART/logs"; . "$RV_BIN/edit.sh"
py() { uv run --frozen --group e2e python "$RV_BIN/$1" "${@:2}" 2> "$RV_TMP/adm-py.err"; }
rows() { rv_q "$c" "SELECT * FROM instances ORDER BY id" | jq -S 'map(del(.encrypted_api_key))'; }
```

`rv_edit` (scripts/edit.sh) drives one Edit dialog in playwright-cli session `$RV_SESSION`, opening it and logging in on first use, and leaves the session open for the next call; close it at the end, and before returning early: `(cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close)`. Fault rules go to the runner with `rv_mcall "$faults" PUT /__rules__ '<JSON list>'` and are cleared with `'[]'`; `rv_mcall "$faults" GET /__rules__` shows each rule's hit count. `py` runs a Python script of `bin/` from `$RV_WT`; each logs in as admin with `RV_PASS`, prints one JSON object and exits 0 when every step ran. The Admin actions go through curl with `rv_req`, which sends the CSRF token and `HX-Request: true` as the Admin panel does; steps 5 and 10 use the panel itself.

## Instances

On a new volume the ids follow the add order:

| Id | Name | Type | URL | Used for |
|---|---|---|---|---|
| 1 | Sonarr | sonarr | `http://adm-mock:9100/sonarr` | reset, Run now twice, the second dialog of the races |
| 2 | Radarr | radarr | `http://adm-mock:9100/radarr` | the injected reset failure, the hourly limit, the stopped toggle, Run now refused |
| 3 | Slow | sonarr | `http://adm-faults:9100/sonarr` | dialog races behind a delay rule |
| 4 | Doomed | lidarr | `http://adm-faults:9100/lidarr` | deleting a failing instance |
| 5 | Gone A | radarr | `http://adm-mock:9100/radarr` | throwaway: the delete while Houndarr is stopped, the prompts |
| 6 | Gone B | radarr | `http://adm-mock:9100/radarr` | throwaway: every setting off its default, then deleted in another tab |

## 1. Start, set up and add the instances

```bash
rv_net "$net" || exit 1
rv_mock "$mock" "$net" adm-mock --items 200 --seed 42 > /dev/null || exit 1
rv_faults "$faults" "$net" adm-faults --items 200 --seed 42 > /dev/null || exit 1
rv_vol "$c" || exit 1
rv_run "$c" --network "$net" -p "$(rv_port 12):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Uvicorn running on' 100 || exit 1
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
echo "1 $(rv_add "$base" "$jar" Sonarr sonarr http://adm-mock:9100/sonarr random)"
echo "2 $(rv_add "$base" "$jar" Radarr radarr http://adm-mock:9100/radarr random)"
echo "3 $(rv_add "$base" "$jar" Slow sonarr http://adm-faults:9100/sonarr random)"
echo "4 $(rv_add "$base" "$jar" Doomed lidarr http://adm-faults:9100/lidarr random)"
echo "5 $(rv_add "$base" "$jar" 'Gone A' radarr http://adm-mock:9100/radarr random)"
echo "6 $(rv_add "$base" "$jar" 'Gone B' radarr http://adm-mock:9100/radarr random)"
rv_rec adm-1-instances rv_q "$c" "SELECT id, name, type, enabled FROM instances ORDER BY id"
```

Expect: setup 303, login 303, each add 200 (any other code is a refusal whose text is in `$RV_BODY`), and ids 1 to 6 as in the table, all enabled.

## 2. Policy reset

`offdefault` lists every setting that differs from the default the table itself declares, so a column a later release adds counts without a change here. Switch Gone B off, plant a value other than the default in all its settings, and change Sonarr through its dialog:

```bash
offdefault() { jq -cn --argjson d "$(rv_q "$c" "SELECT name, dflt_value AS d FROM pragma_table_info('instances')")" --argjson r "$(rows)" '[$r[] as $row | $d[] | select(.name | test("^(id|name|type|url|enabled|encrypted_api_key|created_at|updated_at|monitored_total|unreleased_count|snapshot_refreshed_at|tag_filter_.*)$") | not) | select((.d | gsub("\u0027"; "")) != ($row[.name] | tostring)) | "\($row.id) \(.name)=\($row[.name])"]'; }
kept() { rv_q "$c" "SELECT id, name, type, url, enabled, created_at, tag_filter_include, tag_filter_exclude, tag_filter_missing_exclude, tag_filter_cutoff_exclude, tag_filter_upgrade_exclude FROM instances ORDER BY id" | shasum -a 256 | cut -c1-12; }
keyhash() { rv_q "$c" "SELECT id, encrypted_api_key FROM instances ORDER BY id" | shasum -a 256 | cut -c1-12; }
echo "disable Gone B $(rv_req POST "$base" "$jar" /settings/instances/6/toggle-enabled)"
docker exec -i "$c" python - 'Gone B' < "$RV_BIN/plant-settings.py" | tail -1
rv_mcall "$mock" PUT /__tags__/sonarr '{"tags":[{"id":9,"label":"rv-keep"}],"items":{}}' > /dev/null
echo "keys $(keyhash)"
rv_edit adm-2-custom "$(jq -cn --arg b "$web" '{base: $b, id: 1, checks: {missing_enabled: false}, inputs: {upgrade_series_window_size: 20, batch_size: 7, sleep_interval_mins: 45, tag_filter_exclude: "rv-keep", cutoff_sonarr_search_mode: "season_context"}}')" | jq -c '{set, test, save}'
rv_rec adm-2-offdefault-before offdefault; echo "keys $(keyhash), kept $(kept)"
echo "reset $(rv_req POST "$base" "$jar" /settings/admin/reset-instances)"
echo "success flash $(grep -cF 'data-admin-flash-tone="success"' "$RV_BODY"), message $(grep -cF 'Policy settings reset to defaults for 6 instances.' "$RV_BODY"), table swap $(grep -cF 'innerHTML:#instance-tbody' "$RV_BODY")"
rv_rec adm-2-offdefault-after offdefault; echo "keys $(keyhash), kept $(kept)"
rv_rec adm-2-audit rv_q "$c" "SELECT instance_id, action, cycle_trigger, message FROM search_log WHERE message LIKE 'Policy settings reset to defaults%'"
rv_edit adm-2-read "$(jq -cn --arg b "$web" '{base: $b, id: 1, read: ["missing_enabled", "upgrade_series_window_size", "batch_size", "sleep_interval_mins", "tag_filter_exclude", "cutoff_sonarr_search_mode"], test: false, save: false}')" | jq -c .read
echo "enable Gone B $(rv_req POST "$base" "$jar" /settings/instances/6/toggle-enabled)"
```

Expect: every setting planted on Gone B; the edit saves (Test Connection 200, Save 200) and the first two key hashes differ, since a save writes a new token. Before the reset `offdefault` lists entries for all six ids, for 6 every setting except its tag filters. The reset answers 200 with the success flash and the out-of-band table body, which is how the rows update without a reload. After it `offdefault` prints `[]`; the key hash and `kept` are what they were right before it: names, URLs, keys, tag filters and the Enabled state stay. One audit row, no instance, `info`, trigger `system`: `Policy settings reset to defaults for 6 instance(s) by admin`. The dialog reads Missing on, 5, 2, 30, `rv-keep`, `episode`. The last line matters: step 3 toggles all six. What the reset does to cooldowns is midcycle's.

## 3. All or nothing under an injected failure

Disable all six instances, so no cycle writes while the snapshots are compared, and wait until the log holds still:

```bash
for i in 1 2 3 4 5 6; do echo "toggle $i: $(rv_req POST "$base" "$jar" "/settings/instances/$i/toggle-enabled")"; done
end=$(($(date -u +%s) + 140)); prev=-1; still=no
while rv_alive "$c" && [ "$(date -u +%s)" -lt "$end" ]; do cur="$(rv_q "$c" "SELECT MAX(id) n FROM search_log" | jq -r '.[0].n')"; [ "$cur" = "$prev" ] && { still=yes; break; }; prev="$cur"; sleep 30; done; echo "search_log still: $still, id $cur"
rv_q "$c" "SELECT id, enabled FROM instances ORDER BY id" | jq -c '.[]'
```

It must print `still: yes`, with all six disabled; on `no` run the wait once more.

A failing policy reset. Row 1 gets a value of its own first, since it is written before row 2 aborts, and the same request without the trigger is the control:

```bash
audits() { rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE message LIKE 'Policy settings reset to defaults%'" | jq '.[0].n'; }
rv_x "$c" "UPDATE instances SET batch_size = 9 WHERE id = 1"; rows > "$logs/adm-3-instances-before.json"; echo "audit rows $(audits)"
rv_x "$c" "CREATE TRIGGER rv_fail_second BEFORE UPDATE ON instances WHEN OLD.id = 2 BEGIN SELECT RAISE(ABORT, 'rv injected'); END;"
since="$(rv_now)"; echo "reset $(rv_req POST "$base" "$jar" /settings/admin/reset-instances)"
echo "danger flash $(grep -cF 'data-admin-flash-tone="danger"' "$RV_BODY"), message $(grep -cF 'Policy reset failed, so no instance was changed.' "$RV_BODY"), logs named $(grep -cF 'See the container logs for details.' "$RV_BODY")"
rv_x "$c" "DROP TRIGGER rv_fail_second;"; rows > "$logs/adm-3-instances-after.json"
cmp "$logs/adm-3-instances-before.json" "$logs/adm-3-instances-after.json" && echo "instances unchanged, row 1 batch $(jq '.[0].batch_size' "$logs/adm-3-instances-after.json"), audit rows $(audits)"
echo "log: failure $(docker logs --since "$since" "$c" 2>&1 | grep -cF 'Policy reset failed; no instance was changed'), injected $(docker logs --since "$since" "$c" 2>&1 | grep -cF 'rv injected')"
echo "control reset $(rv_req POST "$base" "$jar" /settings/admin/reset-instances)"; rows > "$logs/adm-3-instances-control.json"
cmp -s "$logs/adm-3-instances-before.json" "$logs/adm-3-instances-control.json" && echo "CONTROL FAILED: a committed reset looks the same" || echo "control ok: row 1 batch $(jq '.[0].batch_size' "$logs/adm-3-instances-control.json"), audit rows $(audits)"
```

Expect: 422 with the danger flash `"Policy reset failed, so no instance was changed."` and `"See the container logs for details."`; the files are equal, `updated_at` included, row 1 still at batch 9 and no new audit row; the log holds `"Policy reset failed; no instance was changed"` with a traceback that names the injected abort. The control answers 200, differs, sets row 1 to 2 and adds one audit row.

A failing Clear all logs, then a real one:

```bash
logsha() { docker exec -i "$c" python - snap < "$RV_BIN/rvdb.py" | jq -c '.tables.search_log | {count, sha}'; }
counts() { rv_req GET "$base" "$jar" /api/status > /dev/null; jq -c '{last_24h: ([.instances[].searched_24h] | add), last_hour: ([.instances[].searches_last_hour] | add), ever: ([.instances[].lifetime_searched] | add), recent: (.recent_searches | length)}' "$RV_BODY"; }
before="$(logsha)"
rv_x "$c" "CREATE TRIGGER rv_fail_breadcrumb BEFORE INSERT ON search_log WHEN NEW.cycle_trigger = 'system' BEGIN SELECT RAISE(ABORT, 'rv injected'); END;"
echo "clear $(rv_req POST "$base" "$jar" /settings/admin/clear-logs)"
echo "danger flash $(grep -cF 'data-admin-flash-tone="danger"' "$RV_BODY"), message $(grep -cF 'Clearing logs failed, so nothing was removed.' "$RV_BODY")"
rv_x "$c" "DROP TRIGGER rv_fail_breadcrumb;"; echo "log rows before $before, after $(logsha)"
echo "counts $(counts)"; echo "clear without the trigger $(rv_req POST "$base" "$jar" /settings/admin/clear-logs): $(grep -oE 'Cleared [0-9]+ log rows?' "$RV_BODY")"; echo "counts $(counts), log rows $(logsha)"
for q in '' '?hide_system=false'; do echo "/logs$q $(rv_req GET "$base" "$jar" "/logs$q"), audit rows $(grep -cE 'Audit log cleared by admin \([0-9]+ rows removed\)' "$RV_BODY")"; done
rv_q "$c" "SELECT name FROM sqlite_master WHERE type = 'trigger'" | jq -c .
```

Expect: 422 with `"Clearing logs failed, so nothing was removed."` and the same row count and hash before and after. Without the trigger 200 with `"Cleared "` and a number, and one row left. The dashboard's four counts are above 0 before the clear and 0 right after it, although the first read filled the 20 s cache. The one audit row is hidden on `/logs` and shown with `hide_system=false`. No trigger is left (`[]`).

The prompt promises that the clear also starts the hourly limit again. Enable the instances steps 6 to 9 need, and give Radarr a limit of 1:

```bash
rv_x "$c" "UPDATE instances SET hourly_cap = 1, batch_size = 1 WHERE id = 2"
for i in 1 2 3; do echo "toggle $i: $(rv_req POST "$base" "$jar" "/settings/instances/$i/toggle-enabled")"; done
run2() { echo "run now $(rv_req POST "$base" "$jar" /api/instances/2/run-now)"; sleep 5; rv_q "$c" "SELECT action, reason FROM search_log WHERE instance_id = 2 AND action IN ('searched', 'skipped') ORDER BY id DESC LIMIT 1" | jq -c '.[0]'; }
run2; run2; sleep 6; echo "clear $(rv_req POST "$base" "$jar" /settings/admin/clear-logs)"; run2
rv_q "$c" "SELECT id, enabled FROM instances ORDER BY id" | jq -c '.[]'
```

The last wait lets Radarr's own first cycle pass, 10 s after its toggle, or it would use up the new hour's one search. Expect: `searched`; then `skipped` with `hourly limit reached (1/hr)`; after the clear `searched` again. Ids 1 to 3 enabled, 4 to 6 not.

## 4. Delete a failing instance

```bash
pill() { awk -v id="id=\"instance-row-$1\"" 'index($0, id) {f=1; next} f && /id="instance-row-/ {exit} f && match($0, /status-pill--(error|active|disabled)/) {print substr($0, RSTART, RLENGTH); exit}' "$RV_BODY"; }
echo "enable Doomed $(rv_req POST "$base" "$jar" /settings/instances/4/toggle-enabled)"
rv_mcall "$faults" PUT /__rules__ '[{"match": "/lidarr/", "status": 401}]' > /dev/null
echo "run now $(rv_req POST "$base" "$jar" /api/instances/4/run-now)"
end=$(($(date -u +%s) + 100)); a=; while rv_alive "$c" && [ "$(date -u +%s)" -lt "$end" ] && [ "$a" != error ]; do sleep 2; a="$(rv_q "$c" "SELECT action FROM search_log WHERE id = (SELECT MAX(id) FROM search_log WHERE instance_id = 4)" | jq -r '.[0].action // empty')"; done
rv_rec adm-4-doomed-row rv_q "$c" "SELECT id, action, cycle_trigger, message FROM search_log WHERE id = (SELECT MAX(id) FROM search_log WHERE instance_id = 4)"
rv_req GET "$base" "$jar" /settings > /dev/null; echo "Settings: Doomed $(pill 4), Sonarr $(pill 1)"
rv_req GET "$base" "$jar" /api/status > /dev/null; echo "dashboard: $(jq -c '.instances[] | select(.id == 4) | .active_error.message' "$RV_BODY")"
rv_req GET "$base" "$jar" '/logs?instance_id=4&action=error&hide_system=false' > /dev/null; echo "Logs page: $(grep -cF 'HTTP 401 from /lidarr/api/v1/wanted/missing' "$RV_BODY")"
echo "delete $(rv_req DELETE "$base" "$jar" /settings/instances/4)"
for u in /settings / /api/status '/api/status?v=2' /logs '/logs?hide_system=false' '/api/logs/partial?hide_system=false'; do echo "$u $(rv_req GET "$base" "$jar" "$u")"; done
rv_req GET "$base" "$jar" /settings > /dev/null; echo "rows on Settings: $(grep -oE 'id="instance-row-[0-9]+"' "$RV_BODY" | tr '\n' ' ')"
rv_rec adm-4-newest-without-instance rv_q "$c" "SELECT id, action FROM search_log WHERE instance_id IS NULL ORDER BY timestamp DESC, id DESC LIMIT 1"
rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; rv_mcall "$faults" PUT /__rules__ '[]' > /dev/null
```

Save the lines it prints, never the Settings page itself: it holds the session's CSRF token.

Expect: Run now 202 and the rule hit; the row `missing list fetch failed: HTTP 401 from /lidarr/api/v1/wanted/missing`, the same text on the dashboard and the Logs page, `status-pill--error` for Doomed beside `status-pill--active` for Sonarr. The DELETE 200, every page read after it 200, Settings listing rows 1, 2, 3, 5 and 6 only. Doomed's rows stay in the log with no instance (`ON DELETE SET NULL`), and that `error` row is now the newest without one: Settings reads failing marks by walking `instances` (`fetch_active_error_instance_ids`), so it cannot break the page.

## 5. Rate limits on password change and factory reset

Both share the per-IP bucket that guards `/login`: `_LOGIN_MAX_ATTEMPTS` wrong attempts within `_LOGIN_WINDOW_SECONDS` (`auth/rate_limit.py`), after which the next attempt is refused before the password is checked. Never send the right password to the factory reset. In the page:

```bash
py limit-answers.py "$web" --shot-prefix adm-5-limit > "$logs/adm-5-limit-answers.json"; echo "exit $?"
jq -c '.tries[], .factory, {rows_before, toasts, toasts_with_the_control, swaps, error}' "$logs/adm-5-limit-answers.json"; sleep 65
```

Then with curl, each try naming another visitor in `X-Forwarded-For`:

```bash
ids() { rv_q "$c" "SELECT id, name, enabled FROM instances ORDER BY id" | jq -c .; }
b="$(ids)"
for i in 1 2 3 4 5 6; do echo "factory reset try $i: $(rv_req POST "$base" "$jar" /settings/admin/factory-reset -D "$RV_TMP/adm-hdr" -H "X-Forwarded-For: 203.0.113.$i" --data-urlencode confirm_phrase=RESET --data-urlencode "current_password=wrong-$i"), incorrect $(grep -cF 'Current password is incorrect.' "$RV_BODY"), too many $(grep -cF 'Too many attempts. Try again in a minute.' "$RV_BODY"), swap header $(grep -ciF 'x-houndarr-swap-error' "$RV_TMP/adm-hdr")"; done
[ "$b" = "$(ids)" ] && echo "instances unchanged: $b"; rv_exit "$c"
docker logs "$c" 2>&1 | grep -oE '(Password change|Factory reset) rejected: incorrect current_password from .*' | sort | uniq -c; echo "gateway $(docker network inspect -f '{{(index .IPAM.Config 0).Gateway}}' "$net")"
sleep 65; echo "sign-in with RV_PASS $(rv_login "$base" "$jar")"
```

Expect, in the page: tries 1 to 5 422 with `"Current password is incorrect."`; try 6 429 with the `X-Houndarr-Swap-Error` header and `"Too many password attempts. Try again in a minute."` inside the one Security section, its form still there. The prompt `Factory reset Houndarr?` keeps its button off until the phrase is typed, then 429, the header, `"Too many attempts. Try again in a minute."` with tone `danger`, the prompt closed, still on `/settings`, the rows as before. `swaps` ends in `true` for all seven answers, since the header tells `app.js` to swap a 429 into the page; no toast, beside the script's own `rv control`. With curl: 422 five times, then 429 although every try named another address; instances unchanged and the container running. The log holds 5 rejections of each kind, all from the network's gateway, the peer the container sees; the refused sixth try logs nothing. The last sign-in is 303.

## 6. Toasts while Houndarr is stopped, and for a deleted instance

```bash
py stopped-toasts.py "$web" "$c" --edit-id 1 --toggle-id 2 --delete-id 5 --shot-prefix adm-6-stopped > "$logs/adm-6-stopped-toasts.json"; echo "exit $?"
jq -c '{toasts, send_errors, dialogs_after_save, healthy_after_start, error}' "$logs/adm-6-stopped-toasts.json"
rv_wait "$c" 'Uvicorn running on' 100 "$(rv_since "$c")"; rv_q "$c" "SELECT id, enabled FROM instances WHERE id IN (2, 5)" | jq -c '.[]'
py deleted-toggle.py "$web" --id 6 --shot-prefix adm-6-deleted-toggle > "$logs/adm-6-deleted-toggle.json"; echo "exit $?"
jq -c '{a_delete_http, b_stale_row_count, b_toggle_http, b_toggle_body, b_toasts, error}' "$logs/adm-6-deleted-toggle.json"
```

Expect: three toasts, one per action (Save Changes, Radarr's toggle, Gone A's Delete through the prompt), each `"Could not reach Houndarr. Check that it is running, then try again."`, the first drawn inside the open dialog (`inDialog` true) and that dialog still open; three send errors (two POSTs and a DELETE); healthy after the start, Radarr still enabled and Gone A still stored. Then tab A's DELETE 200; tab B's stale toggle 404 with the body `"Not found"` and the toast `"Request failed (HTTP "` 404 `"). Reload the page and try again."` (`requestFailedMessage` in `app.js`: only a 409 with a JSON detail shows its own text).

## 7. Run now refused on a stale card

```bash
py runnow-refused.py "$web" --id 2 --shot-prefix adm-7-runnow-refused > "$logs/adm-7-runnow-refused.json"; echo "exit $?"
jq -c '{secs_since_poll_at_click, b_run_now_disabled_at_click, run_now_http, run_now_body, b_toasts, error}' "$logs/adm-7-runnow-refused.json"
[ "$(rv_q "$c" "SELECT enabled FROM instances WHERE id = 2" | jq -r '.[0].enabled')" = 0 ] && echo "enable Radarr $(rv_req POST "$base" "$jar" /settings/instances/2/toggle-enabled)"
rv_q "$c" "SELECT id, enabled FROM instances WHERE id = 2" | jq -c '.[0]'
```

The script waits for a status poll first, since a stale tab must click within 30 s of its last poll before the redraw disables the button.

Expect: Run now 409 with the detail `"Instance is disabled"` (`routes/api/status.py`), and tab B's toast shows that text, since `app.js` shows a 409's JSON detail. When `secs_since_poll_at_click` is 25 or more, or the button was already disabled at the click, the card was not stale: run the block again (it enables Radarr only while it is disabled, and the last line must show `enabled` 1 before the rerun).

## 8. Run now clicked again while it shows Queued

Give Sonarr a long cycle, so the first run is still going when the second request arrives (Run now de-duplicates):

```bash
rv_edit adm-8-long-cycle "$(jq -cn --arg b "$web" '{base: $b, id: 1, inputs: {batch_size: 20, cooldown_days: 0, hourly_cap: 1000}}')" | jq -c '{set, test, save}'
py runnow-twice.py "$web" --id 1 --shot-prefix adm-8-runnow-twice > "$logs/adm-8-runnow-twice.json"; echo "exit $?"
jq -c '.run_a.summary, .run_b.summary, .error' "$logs/adm-8-runnow-twice.json"
```

Expect, in both runs: `labels_while_second_in_flight` holds only `Running…|disabled`, `first_label_after_second_response` is `Queued|enabled`, and both statuses are 202. In run B the second request stays in flight about 2.5 s (`second_in_flight_ms` at least 2500) and the label never turns back to `"Run now"` or `"Queued"` inside it: `completeRunNowRequest` in `static/js/dashboard.js` lets only the newest request's timers change the button.

## 9. Dialog races behind a slow *arr

```bash
rv_mcall "$faults" PUT /__rules__ '[{"match": "/system/status", "delay": 8}]' > /dev/null
rv_q "$c" "SELECT id, enabled FROM instances WHERE id IN (1, 3)" | jq -c '.[]'
py dialog-races.py "$web" --slow-id 3 --other-id 1 --shot-prefix adm-9-races > "$logs/adm-9-dialog-races.json"; echo "exit $?"
jq -c '."test-change"[] | {field, ui_after_change, late: .late_result.http, ui_after_late_result}' "$logs/adm-9-dialog-races.json"
jq -c '."cancelled-save" | {tested: .test.ui, dialogs_after_cancel, swaps_before_answer, late_save, after_late_save}' "$logs/adm-9-dialog-races.json"
jq -c '."toggle-during-save" | {b_toggle, a_save, a_after_save}, .error' "$logs/adm-9-dialog-races.json"
rv_q "$c" "SELECT id, enabled FROM instances WHERE id = 3" | jq -c '.[]'
rv_mcall "$faults" GET /__rules__ | jq -c '[.rules[] | {match, hits}]'; rv_mcall "$faults" PUT /__rules__ '[]' > /dev/null
```

Slow must be enabled before the run (step 3 enabled it again). Each Test Connection and each Save of Slow then takes about 8 s; the whole script about 80 s. The rule's `hits` counts every delayed request, so 0 means the races did not run behind the delay.

Expect:

- `test-change`, for the URL, the API key and the Type: right after the change Save is disabled and `verified` is `false`; after the late result lands (HTTP 200, a passing body), the status text, Save and `verified` are as they were right after the change. The late result is dropped because the connection fields changed under it (`connectionFieldsVersion` in `static/js/settings.js`). `tested` in the next part, Save on and `verified` `true` after an undisturbed test, is the control.
- `cancelled-save`: no dialog after the cancel and no swap before the answer; the late save 200; then one dialog is open with the name `typed by rv` and the subtitle `Update settings for Sonarr.`, `swaps` holds exactly one entry (`instance-row-3`, 200, `formInOpenDialog` false), Slow has one row and no old one left, and no toast shows. On any other status of the save, run it again: a refused save changes nothing anyway.
- `toggle-during-save`: tab B's toggle answers 200 while the save is pending, tab A's save 200, and afterwards the stored `enabled` for Slow is the state tab B set (0 when Slow started enabled) and tab A's row offers `"Enable"`: an Edit save does not write `enabled`. If tab B's toggle landed after tab A's save answered (`b_toggle.at` later than `a_save.at`), the case did not race: run that part again (`dialog-races.py ... toggle-during-save`) after enabling Slow.

## 10. Prompts and password forms

The three engines side by side, then the control, which serves `settings.js` without the two lines that guard the prompts:

```bash
for e in chromium firefox webkit; do (py prompts.py "$web" "$e" --delete-id 5 > "$logs/adm-10-prompts-$e.txt"; tail -1 "$logs/adm-10-prompts-$e.txt") & done; wait
for e in chromium firefox webkit; do (py prompts.py "$web" "$e" --delete-id 5 --break > "$logs/adm-10-prompts-$e-break.txt"; tail -1 "$logs/adm-10-prompts-$e-break.txt") & done; wait
jq -c . <(sed '$d' "$logs/adm-10-prompts-chromium-break.txt")
```

Expect: `PASS` in all three. A Delete prompt closed with Esc, Cancel or a click beside it leaves nothing behind for the next prompt, and Enter held down confirms once. With `--break` all three `FAIL`: the closed prompt's `DELETE` goes out in place of the clear, and a held Enter sends several. The browser answers every `DELETE` itself, so no instance goes.

A browser that could not load htmx must never put a typed password into the address:

```bash
for e in chromium firefox webkit; do x=(); [ "$e" = chromium ] && x=(--change); py no-htmx.py "$web" --engine "$e" "${x[@]}" > "$logs/adm-10-no-htmx-$e.txt"; tail -1 "$logs/adm-10-no-htmx-$e.txt"; done
echo "sign-in with RV_PASS $(rv_login "$base" "$jar"); instances $(rv_q "$c" "SELECT COUNT(*) n FROM instances" | jq -r '.[0].n')"
```

Expect: `PASS` in all three, 422 with `Current password is incorrect.` and 405 for the prompt, both on `/settings`, and 0 of the addresses with a password. In Chromium the password is changed and changed back this way, which signs every other session out; the last sign-in is 303 and the instance count the same.

## 11. Stop and read the log

```bash
docker stop -t 10 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" admin; (cd "$RV_PW" && playwright-cli -s="$RV_SESSION" close > /dev/null)
echo "shutdown $(grep -cF 'Houndarr shutting down' "$logs/admin.log"), injected $(grep -cF 'rv injected' "$logs/admin.log"), starts $(grep -cF 'Application startup complete' "$logs/admin.log")"; rv_pair_errors . "$logs/admin.log"
```

Expect: `exited 0`; `"Houndarr shutting down"` 2 beside 2 starts (the toasts step stops it once); three ERROR entries: step 3's two injected aborts, each with its traceback, and Doomed's one line without one.

## 12. The control for step 10

The same port, v1.14.0 on a new volume:

```bash
o="$(rv_n adm-old)"; rv_vol "$o" && rv_run "$o" --network "$net" -p "$(rv_port 12):8877" -e TZ=UTC -v "$o:/data" "$RV_CONTROL_IMAGE" > /dev/null || exit 1
rv_wait "$o" 'Uvicorn running on' 90 && echo "setup $(rv_setup "$base")"
for e in chromium firefox webkit; do py no-htmx.py "$web" --engine "$e" > "$logs/adm-12-no-htmx-old-$e.txt"; tail -1 "$logs/adm-12-no-htmx-old-$e.txt"; done; jq -c '{password_form, reset_form, addresses_with_a_password, addresses_read}' <(sed '$d' "$logs/adm-12-no-htmx-old-chromium.txt")
docker stop -t 10 "$o" "$mock" "$faults" > /dev/null; docker network rm "$net" > /dev/null
```

Expect: `FAIL` in all three, with the typed values in the address of both forms. An engine that passes here proved nothing in step 10.

## Evidence to save

- `rv_rec` reads `adm-1-instances`, `adm-2-*`, `adm-4-*`, and the `$RV_ART/logs/adm-3-*` snapshots.
- What each block prints, with `tee` into `adm-<step>.txt`: statuses, flash counts, hashes and counts.
- `$RV_ART/logs/edit-adm-*.json` for the dialog edits and the read.
- The JSON of each Python script, `$RV_ART/logs/adm-5-*` to `adm-12-*`, and their screenshots in `$RV_ART/shots/adm-*.png`.
- `$RV_ART/logs/admin.log`, saved after the stop.
- The rules armed in steps 4 and 9, with their hit counts.

## Known limits

- Factory reset's success path and its proxy-mode form (a typed user name) are not run; the wrong-password and rate-limit paths are.
- A signed-out click, Tab inside a prompt and a late password answer are the browser suite's in g0; the unauthenticated routes are fresh-install's smoke script's.
- The races and the limits run headless in Chromium against an 8 s delay rule; a busy VM can move the toggle outside the save, which the script's times show. Real keystrokes in the instance dialog belong to fresh-install's Chrome walk.
- After Clear all logs the dashboard's Cooldown schedule shows `Item <id>` in place of titles until the log holds a new row for each, since the titles come from the log.
