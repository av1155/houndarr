# Master key lost, mixed, restored and damaged

| Field | Value |
|---|---|
| Id | `key-loss` |
| Runs | every full run |
| Inputs from other scenarios | the previous tag's fixture ([setup.md](../setup.md), Fixtures), upgraded to the commit by step 1's boot; G0's `fresh-boot` already judged key generation on a new volume |
| Port offsets (with browser host labels) | 9, browser host label `key`: `$(rv_bhost key 9)`; one container publishes it at a time |
| Network and mocks | network `$(rv_n key-net)`; mock `$(rv_n key-mock)` under alias `fixture-mock` (`--items 200 --seed 42`), which the fixture's instance URLs name. Its request log is the evidence that no instance asks anything with an unreadable key, so nothing else may use it |
| Volumes and fixtures | `key-base` (the restored fixture, upgraded and given settings in step 1), `key-orig` (a copy holding the original key file, never read), `key-a` (lost, then mixed), `key-b` (lost, then restored, then the stale dashboard); each container shares its volume's name. Step 7's script makes its own, `keyfile-*` |
| Locks | none |
| Time | about 12 minutes, step 7 running beside the others |
| Stop conditions | a lost key crashes the server, makes it exit or restart, or changes an instance row; a request reaches the mock from an instance whose key cannot be decrypted; a master key, an API key or the widget key appears in a log, row, page or response; a damaged key file lets the server start, or its bytes or the database's change; a recovery loses or changes an instance's settings |
| Bullet rows | master key generation, loss and restore; key error rows and their trigger; the startup warning; Run now refusals and their toasts; dashboard cards and links; the Settings status; the Edit dialog's key message; recovery rows; damaged key files and files saved again by hand; the backup-and-restore guide's promises |

Every code block below leaves out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh key-loss || exit 1;`, which every Bash call needs. From step 2 on, put this block after it: the instance ids from the list step 1 saves, a count of what the mock was asked, and the browser helpers of `scripts/dialog.sh`.

```bash
f="$RV_ART/logs/key-instances.json"; id_of() { jq -r --arg n "$1" '.[] | select(.name == $n) | .id' "$f"; }
did="$(id_of Disabled)"; sid="$(id_of Sonarr)"; cid="$(id_of Creds)"; a="$(rv_n key-a)"; b="$(rv_n key-b)"; url="$(rv_url 9)"; jar="$(rv_jar key)"
asked() { docker logs --since "$1" "$(rv_n key-mock)" 2>&1 | grep -oE '"(GET|POST|PUT|DELETE) /[a-z_0-9]+/' | grep -v '/__' | sort | uniq -c; echo "in the mock's whole log: $(docker logs "$(rv_n key-mock)" 2>&1 | grep -cE '"(GET|POST) /[a-z0-9]')"; }
. "$RV_BIN/dialog.sh" "$(rv_bhost key 9)" key
```

`asked <UTC time>` prints how often each app was asked since then, and nothing but its last line when nobody asked. That last line is the control: the log arrived and holds requests.

Never print, save or paste the master key file; every key read below compares hashes or files without showing them. Rows are `key-loss.<step><letter>`. The fixture's admin password is the `RV_PASS` of the run that built it; if `fixture-restore.sh` prints a `WARNING` about it, or `rv_login` gives anything but 303, return NEEDS_USER with the warning: a mid-run rebuild would take offset 3 and rewrite a tarball other lanes restore.

## 1. Base: upgrade the fixture, add a widget key, plant settings

Start step 7's script in the background now. Then:

```bash
bash "$RV_BIN/fixture-restore.sh" "$(rv_n key-base)" || exit 1
rv_net "$(rv_n key-net)" || exit 1
rv_mock "$(rv_n key-mock)" "$(rv_n key-net)" fixture-mock --items 200 --seed 42 > /dev/null || exit 1
rv_run "$(rv_n key-base)" --network "$(rv_n key-net)" -p "$(rv_port 9):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$(rv_n key-base):/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$(rv_n key-base)" 'Application startup complete' 120
```

The widget key comes back once, in the generate response's HTML; keep it in a mode 600 file and clear the body file:

```bash
url="$(rv_url 9)"; jar="$(rv_jar key)"
echo "login $(rv_login "$url" "$jar"), generate $(rv_req POST "$url" "$jar" /settings/api-key/generate)"
(umask 077; sed -n 's|.*<code id="houndarr-api-key-token"[^>]*>\([^<]*\)</code>.*|\1|p' "$RV_BODY" > "$RV_TMP/key-widget"); : > "$RV_BODY"
wc -c < "$RV_TMP/key-widget"
```

Give `Sonarr` and `Disabled` a value other than the default in every setting, so a recovery that loses one shows in step 8, and copy the volume for its key:

```bash
v="$(rv_n key-base)"; docker stop -t 30 "$v" > /dev/null; rv_exit "$v"
for n in Sonarr Disabled; do docker run --rm -i -v "$v:/data" --entrypoint python "$RV_IMAGE" - "$n" < "$RV_BIN/plant-settings.py" | tail -1; done
rv_vcopy "$v" "$(rv_n key-orig)"
rv_vq "$v" "SELECT id, name, type, enabled FROM instances ORDER BY id" | tee "$RV_ART/logs/key-instances.json" | jq -c '.[]'
```

Expect: no `WARNING` from the restore; login 303, generate 200 and a widget key file of more than 20 bytes; `exited 0`; every setting planted on both, none left at its default. The fixture has one instance per type, `Creds` (Sonarr) and `Creds Empty` (Radarr) with a login in their URLs, and `Disabled` (Radarr), the only one switched off. From here on, "enabled" means enabled in `key-base`: eight.

## 2. Lost key

```bash
rv_vcopy "$(rv_n key-base)" "$a" && rv_vsh "$a" 'rm /data/houndarr.masterkey' || exit 1
rv_vq "$a" "SELECT COALESCE(MAX(id), 0) m FROM search_log" | jq -r '.[0].m' > "$RV_TMP/key-a-maxid"
rv_vq "$a" "SELECT * FROM instances ORDER BY id" > "$RV_TMP/key-a-instances.before"
rv_now > "$RV_TMP/since-$a"
rv_run "$a" --network "$(rv_n key-net)" -p "$(rv_port 9):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 --restart unless-stopped -v "$a:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$a" 'Application startup complete' 120
```

The instances file holds ciphertexts: compare it, never print it.

a. The boot:

```bash
rv_logs "$a" key-lost-boot; log="$RV_ART/logs/key-lost-boot.log"
grep -n -F -e 'No master key file at' -e 'Master key loaded from' -e 'Database ready at' -e 'cannot be decrypted with' "$log" | cut -c1-300
echo "not starting $(rv_count "$a" 'Supervisor: not starting'), critical $(grep -c -E '^CRITICAL:' "$log"), traceback $(rv_count "$a" Traceback), startup complete $(rv_count "$a" 'Application startup complete')"
rv_exit "$a"; docker exec "$a" stat -c '%a %u:%g' /data/houndarr.masterkey
```

Expect: `"No master key file at"` exactly once and before `"Master key loaded from"`; `"Database ready at"` once; one WARNING with `"instance API key(s) cannot be decrypted with"` whose count and names cover all nine instances, the disabled one included (`app.py`); `"Supervisor: not starting"` 8, never for the disabled one (the supervisor checks `enabled` before the key); critical 0 and traceback 0 beside startup 1; `running` with `restarts=0`; the new key at `600 1000:1000`. The wording matches the backup-and-restore guide (`website/docs/guides/backup-and-restore.md`, "What happens when the master key is lost").

b. Rows and instances:

```bash
rv_rec key-lost-rows rv_q "$a" "SELECT instance_id, action, cycle_trigger, cycle_id, message FROM search_log WHERE id > $(cat "$RV_TMP/key-a-maxid") ORDER BY id"
rv_q "$a" "SELECT * FROM instances ORDER BY id" | cmp - "$RV_TMP/key-a-instances.before" && echo "instances unchanged"
```

Expect: exactly one `error` row per enabled instance with the message `"API key cannot be decrypted with the current master key"` (`KEY_UNREADABLE_ERROR` in `engine/supervisor.py`), `cycle_trigger` and `cycle_id` both null, and none for the disabled instance; no `"Supervisor started "` row, since the supervisor writes it only when a task started; `instances unchanged`. Step 3 shows that this comparison sees a saved key.

c. Silence. Do d and e first, and at least 60 s after the start, so that the refresh of every instance (20 s after the start) and the first cycles would have come: `rv_rec key-asked-lost asked "$(rv_since "$a")"`.

Expect: no app line at all, and the last line well above 0.

d. API:

```bash
echo "login $(rv_login "$url" "$jar")"
for i in "$sid" "$did"; do rv_req POST "$url" "$jar" "/api/instances/$i/run-now"; cat "$RV_BODY"; echo; done
(umask 077; printf 'X-Api-Key: %s\n' "$(cat "$RV_TMP/key-widget")" > "$RV_TMP/key-widget-hdr")
echo "widget $(curl -s -o /dev/null -w '%{http_code}' -H "@$RV_TMP/key-widget-hdr" "$url/api/v1/widget"), with another key $(curl -s -o /dev/null -w '%{http_code}' -H 'X-Api-Key: rv-not-the-key' "$url/api/v1/widget")"
rm -f "$RV_TMP/key-widget-hdr"
```

The widget key reaches curl only through the 600-mode header file (`-H @file`), never on its command line, where `ps` shows it.

Expect: 409 with the detail `"API key cannot be decrypted with the current master key"`; `"enter it again under Settings > Instances > Edit"`; 409 `"Instance is disabled"`; the widget 200 (its key is stored as a hash, apart from the master key) beside 401.

e. Browser. The dashboard, the Settings rows, one Edit dialog, and one card's link:

```bash
rv_dlg_login; rv_dlg_pw goto "$(rv_bhost key 9)/" > /dev/null
rv_dlg_js "async page => { await page.waitForSelector('article .dash-pill'); return page.evaluate(() => ({ head: document.querySelector('.dash-alert__head')?.textContent.trim(), alerts: [...document.querySelectorAll('.dash-alert__row')].map(r => r.textContent.replace(/\s+/g, ' ').trim()), cards: [...document.querySelectorAll('article')].map(a => { const b = a.querySelector('button.dash-run-now'); const p = a.querySelector('.dash-pill'); return [b && b.dataset.instanceId, b && b.disabled, p && p.className, p && p.getAttribute('href')]; }) })); }" | tee "$RV_ART/logs/key-cards.json" | jq -c '.head, .alerts[], .cards[]'
rv_dlg_shot key-lost-dashboard
```

```bash
rv_dlg_pw goto "$(rv_bhost key 9)/settings" > /dev/null
rv_dlg_js "async page => page.evaluate(() => [...document.querySelectorAll('tr[id^=instance-row-]')].map(r => [r.id, !!r.querySelector('.status-pill--error')]))"
rv_dlg_edit "$sid"; rv_dlg_test; rv_dlg_set url ''; rv_dlg_test; rv_dlg_shot key-lost-edit; rv_dlg_cancel
rv_dlg_pw goto "$(rv_bhost key 9)/logs?instance_id=$sid&action=error&hide_system=false" > /dev/null
rv_dlg_js "async page => page.evaluate(() => ({ keyRow: document.body.textContent.includes('API key cannot be decrypted with the current master key') }))"
```

Expect: the head `8 instances need attention`, and under it eight rows, `<name>: API key cannot be decrypted with the current master key; enter it again under Settings > Instances > Edit` and when, none for Disabled; every enabled card has Run now off and an error pill whose link ends in `"&action=error&hide_system=false"`, the disabled card its disabled pill; every enabled Settings row shows the error status, the disabled one does not. The Edit dialog has `alert` `"The stored API key cannot be decrypted. Enter it again."`, `keyEmpty` true and `save` false; the tests read `"Provide an API key."` and then `"Instance URL is required."`, both 422 with `cls` holding `text-red-400` and Save off. The link's page lists the key error row; the row has no trigger, so this proves the link and the row, not the Hide system filter.

## 3. Recovery by entering the key

First the disabled instance, which gets its key error only once it is switched on:

```bash
echo "on $(rv_req POST "$url" "$jar" "/settings/instances/$did/toggle-enabled")"; rv_rows "$a" "$did" 2
echo "off $(rv_req POST "$url" "$jar" "/settings/instances/$did/toggle-enabled")"
```

Then enter three keys through the dialog: the planted instance, one with a login in its URL, and the disabled one (the mock takes any key):

```bash
rv_dlg_pw goto "$(rv_bhost key 9)/settings" > /dev/null; rv_now > "$RV_TMP/key-saved"
for x in "$sid sonarr" "$cid sonarr" "$did radarr"; do
  rv_dlg_edit "${x% *}"; rv_dlg_set api_key "rv-${x#* }-key"; rv_dlg_test; rv_dlg_save
done
rv_q "$a" "SELECT * FROM instances ORDER BY id" | cmp -s - "$RV_TMP/key-a-instances.before" && echo "FAIL: the comparison of 2b sees no change" || echo "the comparison sees the saved keys"
```

About 20 s later:

```bash
docker logs "$a" 2>&1 | grep -F -e 'started task for instance' -e 'can be decrypted again'
rv_rec key-recovery-rows rv_q "$a" "SELECT id, instance_id, action, cycle_trigger, message FROM search_log WHERE message LIKE '%can be decrypted again' ORDER BY id"
rv_rows "$a" "$cid" 4; rv_newest "$a" | jq -c '.[] | [.instance_id, .action, .message]'
rv_rec key-asked-saved asked "$(cat "$RV_TMP/key-saved")"
RV_AGENT_ID=key-loss bash "$RV_BIN/key-leaks.sh" "$a" "$url" | tee "$RV_ART/logs/key-leaks-a.txt"
```

Expect: the toggles answer 200, and the disabled instance's key error row appears only now. Each dialog opens with the key message and an empty key field, tests `"Connected to "` with 200, and saves with 200 and no open dialog. `"Supervisor: started task for instance "` for Sonarr and Creds only, each followed by the log line `"API key can be decrypted again"` and an `info` row with the same text minus the `"Supervisor: "` prefix; Creds shows a cycle about 10 s after its save (`_STARTUP_GRACE_SECS`). Sonarr searches nothing, since its planted tag filter and search window leave everything out. The other enabled instances' newest rows are still the key error. The mock was asked by `/sonarr/` only, which is the control for 2c. `key-leaks: PASS`, with 3 Edit forms whose key could be read.

## 4. Mixed state: the original key comes back on key-a

```bash
docker stop -t 30 "$a" > /dev/null; asked "$(rv_since "$a")"
docker run --rm -v "$(rv_n key-orig):/bak:ro" -v "$a:/data" --entrypoint sh "$RV_IMAGE" -c 'cp -p /bak/houndarr.masterkey /data/'
rv_start "$a"; rv_wait "$a" 'Application startup complete' 100 "$(rv_since "$a")"
docker logs --since "$(rv_since "$a")" "$a" 2>&1 | grep -F -e 'No master key file' -e 'cannot be decrypted with' -e 'not starting' -e 'started task for instance' -e 'can be decrypted again' | cut -c1-300
```

After a minute `rv_rec key-asked-mixed asked "$(rv_since "$a")"`, then `rv_logs "$a" key-mixed` and `docker stop -t 30 "$a"`.

Expect: over the whole lost boot only `/sonarr/` was asked. On this boot no `"No master key file at"`; one WARNING `"instance API key(s) cannot be decrypted with"` that names exactly the three instances whose key was entered in step 3, since those were encrypted under the generated key (the guide warns: once keys are re-entered, keep the new file); `"Supervisor: not starting"` for Sonarr and Creds; `"Supervisor: started task for instance "` and `"API key can be decrypted again"` once for each of the other six enabled instances. The mock was asked by the other five apps and never by `/sonarr/`: both Sonarr instances have an unreadable key now.

## 5. Recovery by restoring the file

```bash
rv_vcopy "$(rv_n key-base)" "$b" && rv_vsh "$b" 'rm /data/houndarr.masterkey' || exit 1
rv_run "$b" --network "$(rv_n key-net)" -p "$(rv_port 9):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$b:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$b" 'Application startup complete' 100; echo "not starting $(rv_count "$b" 'Supervisor: not starting')"
rv_newest "$b" | jq -c '[.[] | select(.action == "error")] | length'
RV_AGENT_ID=key-loss bash "$RV_BIN/key-leaks.sh" "$b"
docker stop -t 30 "$b" > /dev/null
docker run --rm -v "$(rv_n key-orig):/bak:ro" -v "$b:/data" --entrypoint sh "$RV_IMAGE" -c 'cp -p /bak/houndarr.masterkey /data/'
rv_start "$b"; rv_wait "$b" 'Application startup complete' 100 "$(rv_since "$b")"
for t in 'No master key file at' 'cannot be decrypted with' 'Supervisor: started task for instance' 'API key can be decrypted again' 'Application startup complete'; do echo "$(docker logs --since "$(rv_since "$b")" "$b" 2>&1 | grep -cF "$t") now, $(rv_count "$b" "$t") in the whole log: $t"; done
```

After a minute `rv_rec key-asked-restored asked "$(rv_since "$b")"` and `rv_logs "$b" key-restored`.

Expect: 8 not starting, 8 error rows and `key-leaks: PASS` before the restore. On the second boot 0 `"No master key file at"` and 0 `"cannot be decrypted with"`, each above 0 in the whole log; `"Supervisor: started task for instance "` and `"API key can be decrypted again"` 8 times each; all six apps asked. Keep `key-b` running for step 6.

## 6. Stale dashboard: Run now right after the key is lost

`stale-toast.py` opens `key-b`'s dashboard, waits for a status poll, stops the container, removes the key file, starts it, polls health, and clicks Run now on the card before the next 30 s poll redraws it:

```bash
uv run --frozen --group e2e python "$RV_BIN/stale-toast.py" "$b" "$b" "$(rv_bhost key 9)" "$url/api/health" "$cid" | tee "$RV_ART/logs/key-stale-toast.json"
docker logs --since "$(rv_since "$b")" "$b" 2>&1 | grep -c -F 'No master key file at'
RV_AGENT_ID=key-loss bash "$RV_BIN/key-leaks.sh" "$b"; docker stop -t 30 "$b" > /dev/null
```

The restart has to fit before the next poll. When `polls_answered_before_click` is above 0 or `stale.run_now_disabled` is true, the card was already redrawn and nothing was tested. Every Run now is off by then, so put the original key back first (step 5's stop, copy and start, until 8 instances are readable again), then run the script again.

Expect: `health_ok` true; `stale.run_now_disabled` false and `polls_answered_before_click` 0; `run_now_http` 409 with the detail `"API key cannot be decrypted with the current master key"`; the toast reads that detail, never `"Request failed (HTTP "` (`app.js` shows a 409's JSON detail); `after_poll.run_now_disabled` true with an error pill; this boot logged `"No master key file at"` once; `key-leaks: PASS` for the third generated key. The disabled-instance half of this toast belongs to the admin scenario.

## 7. Key files that are damaged, or saved again by hand

No port and no mock, so it runs beside the other steps (`run_in_background`, about a minute):

```bash
RV_AGENT_ID=key-files bash ~/houndarr-verify/<run>/bin/key-files.sh > ~/houndarr-verify/<run>/art/logs/key-files.txt 2>&1
```

Expect `key-files: PASS`. Four damaged files (empty, text, blanks, cut short) each refuse the start with exit 1 and one line that says what to do, `"is damaged: it does not hold a"` and `"Restore it from a backup, or delete it so Houndarr"`, before the old database is upgraded or touched. The same key saved again with a byte-order mark, in quotes, with other signs or with stray bytes still opens every API key across the upgrade. A damaged file under a restart policy is exit-codes step 2.

## 8. Close

```bash
docker stop -t 30 "$(rv_n key-mock)" > /dev/null; rv_dlg_close; rm -f "$RV_TMP/key-widget"
for v in key-a key-b; do RV_AGENT_ID=key-loss bash "$RV_BIN/db-same.sh" "$(rv_n key-base)" "$(rv_n "$v")" "settings-$v" | grep '^instances '; done
docker ps --filter "name=$(rv_n key-)" --format '{{.Names}} {{.Status}}'
```

Expect: `key-b` `"changed": {}`, `gone` and `only_in_a` empty. `key-a` changed only the search modes that belong to other apps, which every save puts back to their defaults: the Lidarr, Readarr and Whisparr v2 ones on Sonarr, and all of them on Disabled. Any other column is a lost setting and a stop. No `key-` container runs. Volumes and containers stay for cleanup.

## Evidence to save

- `$RV_ART/logs/`: `key-instances.json`, `key-asked-*.txt`, `key-lost-boot.log`, `key-lost-rows.txt`, `key-recovery-rows.txt`, `key-cards.json`, `key-mixed.log`, `key-restored.log`, `key-stale-toast.json`, `key-leaks-a.txt`, `key-files.txt`, `key-file-*.log`, `settings-key-*.txt`.
- `$RV_ART/shots/key-lost-*.png` and `stale-toast-*.png`.
- In the rows: the warning lines' counts and names, the 409 bodies, the widget status codes, every `cmp` and `key-leaks` result. Never the key file, its hash, the widget key or a ciphertext.

## Known limits

- The return of the key error rows after Clear all logs (at the next refresh, up to 10 minutes) and an outage over a key error rest on `tests/test_engine/test_supervisor_unreadable_key.py`.
- Kubernetes Secrets, read-only key files and bind-mounted key files on NAS hosts are not covered: every key here lives in a named volume.
- Only the mock's test keys are used; a real *arr that refuses a re-entered key is not exercised.
