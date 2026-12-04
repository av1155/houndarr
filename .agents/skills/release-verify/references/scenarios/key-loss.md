# Master key lost, mixed, restored and damaged

| Field | Value |
|---|---|
| Id | `key-loss` |
| Runs | every full run |
| Inputs from other scenarios | the previous tag's fixture ([setup.md](../setup.md), Fixtures), upgraded to the commit by step 1's boot; G0's `fresh-boot` already judged key generation on a new volume |
| Port offsets (with browser host labels) | 9, browser host label `key`: `$(rv_bhost key 9)`; one container publishes it at a time |
| Network and mocks | network `$(rv_n key-net)`; mock `$(rv_n key-mock)` under alias `fixture-mock` (`--items 200 --seed 42`), which the fixture's instance URLs name. Its command ledger is the evidence that no instance searches with an unreadable key, so nothing else may use it |
| Volumes and fixtures | `key-base` (the restored fixture, upgraded in step 1), `key-orig` (a copy holding the original key file, never read), `key-a` (lost, then mixed), `key-b` (lost, then restored, then the stale toast), `key-bad-empty`, `key-bad-text`, `key-bad-space`, `key-loop`; each container shares its volume's name |
| Locks | none |
| Time | about 30 minutes, plus up to 10 for the optional refresh wait in step 3. 1.14.0 run: 36, about 18 of them waiting (a 3-minute ledger window, 9 minutes for the optional refresh after Clear all logs, two 3-minute stagger waits) |
| Stop conditions | a lost key crashes the server, makes it exit or restart, or changes an instance row; a search command reaches the mock from an instance whose key cannot be decrypted; a master key, an API key or the widget key appears in a log, row, page or response; a damaged key file lets the server start, or its key or database hash changes; a recovery loses or changes an instance's settings |
| Bullet rows | master key generation, loss and restore; key error rows and their trigger; the startup warning; Run now refusals and their toasts; dashboard pills and links; the Settings status; the Edit dialog's key message; recovery rows; damaged key exits; the backup-and-restore guide's promises |

Every code block below leaves out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh key-loss || exit 1;`, which every Bash call needs. Browser commands use a function each call defines right after the prefix:

```bash
pw() { (cd "$RV_PW" && playwright-cli -s="$RV_SESSION-key" "$@"); };
```

The command ledger, one line per app, is read with this line, with `n` set to the read's number:

```bash
n=1; for a in sonarr radarr lidarr readarr whisparr_v2 whisparr_v3; do printf '%s %s\n' "$a" "$(rv_mcall "$(rv_n key-mock)" GET "/__commands__/$a" | jq '.commands | length')"; done > "$RV_ART/logs/key-ledger-$n.txt"; cat "$RV_ART/logs/key-ledger-$n.txt"
```

From step 2 on, blocks that name an instance read its id from the list step 1 saves: `eid` the first enabled instance, `did` the disabled one, `sid` the one named `Sonarr`:

```bash
f="$RV_ART/logs/key-instances.json"; eid="$(jq -r '[.[] | select(.enabled == 1)][0].id' "$f")"; did="$(jq -r '[.[] | select(.enabled == 0)][0].id' "$f")"; sid="$(jq -r '.[] | select(.name == "Sonarr") | .id' "$f")"; echo "eid=$eid did=$did sid=$sid"
```

Put that line after the prefix in each such call.

Never print, save or paste the master key file; every key read below compares hashes or files without showing them. Rows are `key-loss.<step><letter>`. The fixture's admin password is the `RV_PASS` of the run that built it, which is why `RV_PASS` stays the same across runs ([setup.md](../setup.md), Fixtures); `fixture-restore.sh` prints a `WARNING` when this run's `RV_PASS` is not the one the manifest's `admin_password_sha256` records. If it does, or `rv_login` gives anything but 303, return NEEDS_USER with the warning: a mid-run rebuild would take offset 3 and rewrite a tarball other lanes restore.

## 1. Base: upgrade the fixture, add a widget key, back up the original key

```bash
bash "$RV_BIN/fixture-restore.sh" "$(rv_n key-base)"
rv_net "$(rv_n key-net)"
rv_mock "$(rv_n key-mock)" "$(rv_n key-net)" fixture-mock --items 200 --seed 42 > /dev/null
rv_run "$(rv_n key-base)" --network "$(rv_n key-net)" -p "$(rv_port 9):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$(rv_n key-base):/data" "$RV_IMAGE" > /dev/null
rv_wait "$(rv_n key-base)" 'Application startup complete' 120
```

The widget key comes back once, in the generate response's HTML; keep it in a mode 600 file and clear the body file:

```bash
b="$(rv_url 9)"; j="$(rv_jar key)"
rv_login "$b" "$j"
rv_req POST "$b" "$j" /settings/api-key/generate
(umask 077; sed -n 's|.*<code id="houndarr-api-key-token"[^>]*>\([^<]*\)</code>.*|\1|p' "$RV_BODY" > "$RV_TMP/key-widget"); : > "$RV_BODY"
wc -c < "$RV_TMP/key-widget"
```

```bash
docker stop -t 30 "$(rv_n key-base)" > /dev/null; rv_exit "$(rv_n key-base)"
rv_vcopy "$(rv_n key-base)" "$(rv_n key-orig)"
rv_vq "$(rv_n key-base)" "SELECT id, name, type, enabled FROM instances ORDER BY id" | tee "$RV_ART/logs/key-instances.json" | jq -c '.[]'
```

Expect: no `WARNING` from the restore that `RV_PASS` is not the fixture's; login 303; the generate request 200 and a widget key file of more than 20 bytes; `exited 0`. Note the instance ids, which are enabled and which is disabled (`scripts/fixture-build.sh` adds one instance per type, `Creds` and `Creds Empty` with credential URLs, and `Disabled`; read the ids from `key-instances.json` by name, never assume them). From here on, "enabled" means enabled in `key-base`.

## 2. Lost key

```bash
v="$(rv_n key-a)"
rv_vcopy "$(rv_n key-base)" "$v"
rv_vsh "$v" 'rm /data/houndarr.masterkey'
rv_vq "$v" "SELECT COALESCE(MAX(id), 0) m FROM search_log" | jq -r '.[0].m' > "$RV_TMP/key-a-maxid"
rv_vq "$v" "SELECT * FROM instances ORDER BY id" > "$RV_TMP/key-a-instances.before"
```

The instances file holds ciphertexts: compare it, never print it. Read the ledger (read 1), then start:

```bash
v="$(rv_n key-a)"
rv_run "$v" --network "$(rv_n key-net)" -p "$(rv_port 9):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 --restart unless-stopped -v "$v:/data" "$RV_IMAGE" > /dev/null
rv_wait "$v" 'Application startup complete' 120
```

a. The boot:

```bash
c="$(rv_n key-a)"; rv_logs "$c" key-lost-boot; log="$RV_ART/logs/key-lost-boot.log"
grep -n -F -e 'No master key file at' -e 'Master key loaded from' -e 'Database ready at' -e 'cannot be decrypted with' "$log" | cut -c1-300
rv_count "$c" 'Supervisor: not starting'
grep -c -E '^CRITICAL:' "$log"; rv_count "$c" Traceback; rv_count "$c" 'Application startup complete'
rv_exit "$c"; docker exec "$c" stat -c '%a %u:%g' /data/houndarr.masterkey
h=""; for i in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Status}}' "$c")" = running ] || { echo "not running: $(rv_exit "$c")"; break; }
  h="$(docker inspect -f '{{.State.Health.Status}}' "$c")"; [ "$h" = healthy ] && break; sleep 2
done; echo "health $h"
```

Expect: `"No master key file at"` exactly once and before `"Master key loaded from"`; `"Database ready at"` once; one WARNING with `"instance API key(s) cannot be decrypted with"` whose count and names cover every instance, the disabled one included (`app.py` lists every instance whose key fails); `"Supervisor: not starting"` once per enabled instance and never for the disabled one (the supervisor checks `enabled` before the key); 0 `CRITICAL:` and 0 `Traceback` beside 1 for the control; `running` with `restarts=0`; the new key at `600 1000:1000`; `healthy` (1.14.0 run: about 15 s). The wording matches the backup-and-restore guide (`website/docs/guides/backup-and-restore.md`, "What happens when the master key is lost").

b. Rows and instances:

```bash
c="$(rv_n key-a)"; m="$(cat "$RV_TMP/key-a-maxid")"
rv_rec key-lost-rows rv_q "$c" "SELECT instance_id, action, cycle_trigger, cycle_id, message FROM search_log WHERE id > $m ORDER BY id"
rv_q "$c" "SELECT * FROM instances ORDER BY id" | cmp - "$RV_TMP/key-a-instances.before" && echo "instances unchanged"
```

Expect: exactly one `error` row per enabled instance with the message `"API key cannot be decrypted with the current master key"` (`KEY_UNREADABLE_ERROR` in `engine/supervisor.py`), `cycle_trigger` and `cycle_id` both null, and none for the disabled instance; no `"Supervisor started "` row, since the supervisor writes it only when a task started; `instances unchanged`.

c. No searches. Read the ledger now (read 2) and again after 3 minutes (read 3), doing d and e in between.

Expect: reads 1, 2 and 3 identical. Step 3's Sonarr commands in the same mock are the positive control.

d. API:

```bash
b="$(rv_url 9)"; j="$(rv_jar key)"
rv_login "$b" "$j"
rv_req POST "$b" "$j" "/api/instances/$eid/run-now"; cat "$RV_BODY"; echo
rv_req POST "$b" "$j" "/api/instances/$did/run-now"; cat "$RV_BODY"; echo
(umask 077; printf 'X-Api-Key: %s\n' "$(cat "$RV_TMP/key-widget")" > "$RV_TMP/key-widget-hdr")
curl -s -o /dev/null -w '%{http_code}\n' -H "@$RV_TMP/key-widget-hdr" "$b/api/v1/widget"
rm -f "$RV_TMP/key-widget-hdr"
curl -s -o /dev/null -w '%{http_code}\n' -H 'X-Api-Key: rv-not-the-key' "$b/api/v1/widget"
```

The widget key reaches curl only through the 600-mode header file (`-H @file`), never on its command line, where `ps` shows it; `printf` is a shell builtin, so the key never appears in any process's arguments.

Expect: 409 with the detail `"API key cannot be decrypted with the current master key"`; `"enter it again under Settings > Instances > Edit"`; 409 `"Instance is disabled"`; 200 for the widget key (it is stored as a hash, apart from the master key) beside a refusal for the wrong key.

e. Browser. Sign in, then read the dashboard cards, the Settings rows and one Edit dialog:

```bash
pw open "$(rv_bhost key 9)/login"
pw fill 'input[name="username"]' admin
pw fill 'input[name="password"]' "$RV_PASS" > /dev/null
pw click 'button[type="submit"]'
pw goto "$(rv_bhost key 9)/"
pw --raw run-code "async page => page.evaluate(() => [...document.querySelectorAll('article')].map(a => { const b = a.querySelector('button.dash-run-now'); const p = a.querySelector('.dash-pill'); return { id: b && b.dataset.instanceId, runNowDisabled: b && b.disabled, pill: p && p.className, href: p && p.getAttribute('href'), keyText: a.textContent.includes('cannot be decrypted') }; }))" | jq -r . | jq -c '.[]'
```

```bash
pw goto "$(rv_bhost key 9)/settings"
pw --raw run-code "async page => page.evaluate(() => [...document.querySelectorAll('tr[id^=instance-row-]')].map(r => ({ id: r.id, error: !!r.querySelector('.status-pill--error') })))" | jq -r . | jq -c '.[]'
pw click '#instance-row-'"$eid"' button[hx-get$="/edit"]'
pw --raw run-code "async page => page.evaluate(() => ({ alert: document.querySelector('dialog[open] form').textContent.includes('The stored API key cannot be decrypted. Enter it again.'), keyEmpty: document.querySelector('dialog[open] [name=api_key]').value === '' }))" | jq -r . | jq -c .
```

Test Connection with the key empty, then with the URL cleared too, using the run-code test call from [fresh-install.md](fresh-install.md), step 3; then Cancel. Last, follow one card's error pill: `pw goto "$(rv_bhost key 9)<href from the card read>"` and read `pw --raw run-code "async page => page.evaluate(() => ({ path: location.pathname + location.search, keyRow: document.body.textContent.includes('API key cannot be decrypted with the current master key') }))" | jq -r . | jq -c .`.

Expect: every enabled card has an error pill whose `href` ends in `"&action=error&hide_system=false"`, the key text and a disabled Run now; the disabled card shows its Disabled pill; every enabled Settings row shows the error status, the disabled one does not; the Edit dialog shows `"The stored API key cannot be decrypted. Enter it again."` with the API Key field empty; the tests read `"Provide an API key."` and then `"Instance URL is required."`, both red; the pill opens Logs with that query and the key error row listed. The key error row has no trigger, so it shows whether Hide system is on or off: this proves the link and the row, not the filter.

## 3. Recovery by entering the key

In the browser, Edit the instance named `Sonarr`, enter `rv-sonarr-key` (the fixture's keys are `rv-<type>-key`), test, then Save:

```bash
pw goto "$(rv_bhost key 9)/settings"
pw click '#instance-row-'"$sid"' button[hx-get$="/edit"]'
pw fill 'dialog[open] [name="api_key"]' rv-sonarr-key
```

Run the test call from fresh-install step 3 (expect `"Connected to "`), then `pw click '#instance-submit-btn'`. After about 15 s:

```bash
c="$(rv_n key-a)"
docker logs "$c" 2>&1 | grep -n -F -e 'started task for instance' -e 'can be decrypted again' | tail -4
rv_q "$c" "SELECT id, instance_id, action, cycle_trigger, message FROM search_log WHERE message LIKE '%can be decrypted again' ORDER BY id"
rv_rows "$c" "$sid" 6
```

and the ledger, read 4. Then turn the disabled instance on and read its rows:

```bash
rv_req POST "$(rv_url 9)" "$(rv_jar key)" "/settings/instances/$did/toggle-enabled"
rv_rows "$(rv_n key-a)" "$did" 4
```

Expect: `"Supervisor: started task for instance "` for Sonarr, then a log line with `"Supervisor: "`, the quoted name and `"API key can be decrypted again"`, and an `info` row with the same text minus the `"Supervisor: "` prefix (the recovery writer logs with the prefix; the row's message has none); Sonarr's own rows show a cycle about 10 s after the save (`_STARTUP_GRACE_SECS`), and read 4 has more `sonarr` commands than read 3 (the positive control for step 2c). The other enabled instances' newest rows are still the key error. The toggle answers 200, and the disabled instance's key error row appears only now: a disabled instance gets no row until it is enabled.

Optional, up to 10 minutes: Clear all logs (`rv_req POST "$(rv_url 9)" "$(rv_jar key)" /settings/admin/clear-logs`), then predict the return of the key error rows. The refresh loop runs 20 s after boot and then every `_SNAPSHOT_REFRESH_INTERVAL_SECS` (600 s), and only readable instances move `snapshot_refreshed_at`: read `rv_q "$(rv_n key-a)" "SELECT MAX(snapshot_refreshed_at) t FROM instances WHERE enabled = 1"` and add 600 s. Wait in capped calls under 9 minutes each. Expect one key error row back for each still-unreadable enabled instance by then (1.14.0 run: 9 min 17 s after the clear).

## 4. Mixed state: restore the original key on key-a

```bash
c="$(rv_n key-a)"
docker stop -t 30 "$c" > /dev/null
docker run --rm -v "$(rv_n key-orig):/bak:ro" -v "$c:/data" --entrypoint sh "$RV_IMAGE" -c 'cp -p /bak/houndarr.masterkey /data/'
rv_start "$c"; rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
```

`docker logs` keeps every boot of a container, so read this boot alone:

```bash
c="$(rv_n key-a)"
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -n -F -e 'No master key file' -e 'cannot be decrypted with' -e 'not starting' -e 'started task for instance' -e 'can be decrypted again' | cut -c1-300
```

After a minute, the ledger (read 5), then `rv_logs "$c" key-mixed` and `docker stop -t 30 "$c"`.

Expect: no `"No master key file at"` on this boot; one WARNING `"instance API key(s) cannot be decrypted with"` naming only the instance re-entered in step 3, since its key was re-encrypted under the generated key (the guide warns: once keys are re-entered, keep the new file); `"Supervisor: not starting"` for that instance alone; `"Supervisor: started task for instance "` for every other enabled instance, the one turned on in step 3 included, with `"API key can be decrypted again"` for each whose newest row was the key error; read 5 shows new commands for those instances' apps.

## 5. Recovery by restoring the file

```bash
v="$(rv_n key-b)"
rv_vcopy "$(rv_n key-base)" "$v"
rv_vsh "$v" 'rm /data/houndarr.masterkey'
rv_run "$v" --network "$(rv_n key-net)" -p "$(rv_port 9):8877" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$v:/data" "$RV_IMAGE" > /dev/null
rv_wait "$v" 'Application startup complete' 120
rv_count "$v" 'Supervisor: not starting'
```

Once every enabled instance has its key error row (`rv_newest "$v"`), stop, restore and start:

```bash
v="$(rv_n key-b)"
docker stop -t 30 "$v" > /dev/null
docker run --rm -v "$(rv_n key-orig):/bak:ro" -v "$v:/data" --entrypoint sh "$RV_IMAGE" -c 'cp -p /bak/houndarr.masterkey /data/'
rv_start "$v"; rv_wait "$v" 'Application startup complete' 120 "$(rv_since "$v")"
docker logs --since "$(rv_since "$v")" "$v" 2>&1 | grep -c -F 'No master key file at'
docker logs --since "$(rv_since "$v")" "$v" 2>&1 | grep -c -F 'cannot be decrypted with'
docker logs --since "$(rv_since "$v")" "$v" 2>&1 | grep -c -F 'Supervisor: started task for instance'
docker logs --since "$(rv_since "$v")" "$v" 2>&1 | grep -c -F 'API key can be decrypted again'
docker logs --since "$(rv_since "$v")" "$v" 2>&1 | grep -c -F 'Application startup complete'
```

After a minute, the ledger (read 6) and `rv_logs "$v" key-restored`.

Expect, on this boot: 0 `"No master key file at"`, 0 `"cannot be decrypted with"`, beside 1 for the control; `"Supervisor: started task for instance "` and `"API key can be decrypted again"` once per enabled instance (each one's newest row was the key error); read 6 shows cycles resumed. Keep `key-b` running for step 6.

## 6. Stale dashboard: Run now right after the key is lost

`key-b` is healthy and every key decrypts. `stale-toast.py` opens its dashboard, waits for a status poll, stops the container, removes the key file, starts it, polls health, and clicks Run now on the card before the next 30 s poll redraws it:

```bash
id="$(rv_q "$(rv_n key-b)" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id LIMIT 1" | jq -r '.[0].id')"
uv run --frozen --group e2e python "$RV_BIN/stale-toast.py" "$(rv_n key-b)" "$(rv_n key-b)" "$(rv_bhost key 9)" "$(rv_url 9)/api/health" "$id" | tee "$RV_ART/logs/key-stale-toast.json"
docker logs --since "$(rv_since "$(rv_n key-b)")" "$(rv_n key-b)" 2>&1 | grep -c -F 'No master key file at'
```

The script writes the start time where `rv_since` reads it. A stale tab must click within 30 s of its last poll; when `polls_answered_before_click` is above 0 or `stale.run_now_disabled` is true, the card was already redrawn: run the script again.

Expect: `health_ok` true; `stale.run_now_disabled` false and `polls_answered_before_click` 0; `run_now_http` 409 with the detail `"API key cannot be decrypted with the current master key"`; the toast reads that detail, never `"Request failed (HTTP "` (`app.js` shows a 409's JSON detail); `after_poll.run_now_disabled` true with an error pill; this boot logged `"No master key file at"` once. Then `docker stop -t 30 "$(rv_n key-b)"`. The disabled-instance half of this toast belongs to the admin scenario.

## 7. Damaged key

For each variant, on its own copy:

```bash
v="$(rv_n key-bad-empty)"
rv_vcopy "$(rv_n key-base)" "$v"
rv_vsh "$v" ': > /data/houndarr.masterkey'
rv_vsh "$v" 'sha256sum /data/houndarr.masterkey /data/houndarr.db' > "$RV_TMP/key-bad-empty.before"
rv_run "$v" -e TZ=UTC -v "$v:/data" "$RV_IMAGE" > /dev/null
rv_wait_exit "$v" 90
rv_count "$v" 'is damaged: it does not hold a'; docker logs "$v" 2>&1 | grep -c '^CRITICAL:'; rv_count "$v" Traceback
rv_vsh "$v" 'sha256sum /data/houndarr.masterkey /data/houndarr.db' | cmp - "$RV_TMP/key-bad-empty.before" && echo "key and database unchanged"
rv_logs "$v" key-bad-empty
```

The other two: `key-bad-text` written with `rv_vsh "$v" "printf 'not a key' > /data/houndarr.masterkey"`, and `key-bad-space` with `rv_vsh "$v" "printf '   \n' > /data/houndarr.masterkey"`. The hash files hold hashes of damaged files and of the database only.

Expect, each variant: `exited 1`; the damaged-key line exactly once and exactly one `CRITICAL:` line, holding `"is damaged: it does not hold a"` and `"Restore it from a backup, or delete it so Houndarr"`; 0 `Traceback`; `key and database unchanged`, since `__main__.py` loads the key before the database opens and exits 1 on a `MasterKeyError`.

Then the restart loop, about 35 s:

```bash
v="$(rv_n key-loop)"
rv_vcopy "$(rv_n key-base)" "$v"
rv_vsh "$v" ': > /data/houndarr.masterkey'
rv_vsh "$v" 'sha256sum /data/houndarr.masterkey' > "$RV_TMP/key-loop.before"
rv_run "$v" -e TZ=UTC --restart unless-stopped -v "$v:/data" "$RV_IMAGE" > /dev/null
for i in 1 2 3 4 5 6 7; do sleep 5; echo "$(rv_now) $(rv_exit "$v") damaged=$(rv_count "$v" 'is damaged: it does not hold a')"; done
docker stop -t 30 "$v" > /dev/null; rv_exit "$v"
rv_vsh "$v" 'sha256sum /data/houndarr.masterkey' | cmp - "$RV_TMP/key-loop.before" && echo "key unchanged"
```

Expect: the restart count climbs, every attempt logs the damaged-key line (the count grows with the restarts), exit code 1 throughout, and `key unchanged`. While a container is `restarting`, `RestartCount` already counts the pending start.

## 8. Close

```bash
docker stop -t 30 "$(rv_n key-mock)" > /dev/null
docker ps --filter "name=$(rv_n key-)" --format '{{.Names}} {{.Status}}'
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION-key" close)
rm -f "$RV_TMP/key-widget" "$RV_TMP/key-widget-hdr"
```

Expect: no `key-` container running. Volumes and containers stay for cleanup; the widget key and header files go now.

## Evidence to save

- `$RV_ART/logs/`: `key-instances.json`, `key-ledger-1.txt` to `key-ledger-6.txt`, `key-lost-boot.log`, `key-lost-rows.txt`, `key-mixed.log`, `key-restored.log`, `key-stale-toast.json`, `key-bad-*.log`.
- `$RV_ART/shots/stale-toast-*.png`, and `pw screenshot` captures of the offline cards and the Edit dialog's message as `$RV_ART/shots/key-*.png`.
- In the rows: the warning lines' counts and names, the 409 bodies, the widget status codes, every `cmp` result, each restart-loop sample line. Never the key file, its hash, the widget key or a ciphertext.

## Known limits

- Whether an outage can close a key error row is not checked: no instance with an unreadable key goes through an outage. Running outages-masking's step 5 on step 4's mixed state, where one instance's key is unreadable, would close that gap.
- The key error row has no trigger and shows with Hide system on or off, so step 2e proves the pill's link and the row, not the filter.
- Kubernetes Secrets, read-only key files and bind-mounted key files on NAS hosts are not covered: every key here lives in a named volume.
- Only the mock's test keys are used; a real *arr rejecting a re-entered key is not exercised.
- The return of key error rows after Clear all logs takes up to one refresh interval (600 s), so it stays optional.
