# Startup failures, restart loops and shutdown

| Field | Value |
|---|---|
| Id | `exit-codes` |
| Runs | every full run |
| Inputs from other scenarios | G0's `exit-codes` result line (the single exit-1 and exit-3 runs, which this scenario does not repeat); the previous tag's fixture ([setup.md](../setup.md), Fixtures); for the controls of steps 1 and 4, the image and the fixture of `RV_CONTROL_TAG` (v1.14.0, the last release that hangs on a stop), whatever the previous release is |
| Port offsets (with browser host labels) | 10, the native server only (`127.0.0.1:$(rv_port 10)`, curl through `rv_url 10`); no browser host label; the containers publish no port |
| Network and mocks | network `$(rv_n ex-net)`; mock `$(rv_n ex-mock)` under alias `fixture-mock` (`--items 200 --seed 42`), for the container of steps 3 and 8. `stop-hang.sh` makes a network, a fault runner and a name server of its own |
| Volumes and fixtures | `ex-stop` (fixture copy); the scripts' own, `refused-*`, `loop-*`, `hang-*` and `early-*`, each with a time suffix; the native data folder `$RV_TMP/native-ex`, which cleanup deletes with `tmp/` |
| Locks | none |
| Time | about 15 minutes. Steps 1, 2 and 5 can run side by side in the background; run step 4 alone, since it judges seconds |
| Stop conditions | a startup failure that hangs, keeps running or exits with another code; a restart loop or an early stop that loses or changes data; a stop that Docker has to finish with a kill (`exited 137`); a page that stays away because an app or the name server doesn't answer; a `Traceback` on a stop with no request open; a native server still listening after its process ended |
| Bullet rows | startup failure exit codes and messages, configuration validation, restart policy behaviour, `docker stop` and Ctrl-C shutdown, a stop or a start while an app or the DNS server doesn't answer, the single web worker, the `--dev` reloader, and the entrypoint |

Every code block below leaves out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh exit-codes || exit 1;`, which every Bash call needs. Rows are `exit-codes.<step><letter>`. The scripts print one line per rule and end with `<name>: PASS|FAIL|INCONCLUSIVE`; run each through `rv_rec ex-<name>`, and one that takes longer than a minute with `run_in_background`. Copy its last line, its FAIL and UNSURE lines and the file's path into the row. INCONCLUSIVE means the control didn't behave like v1.14.0, so nothing was shown: read why, repair the setup and run it again.

Stops use Docker's own 10 s: `-t 30` would let a stop that hangs pass.

## 1. Settings Houndarr can't start with

```bash
rv_rec ex-start-refused bash "$RV_BIN/start-refused.sh"
```

Seven settings must end in their exit code with their message, before the server starts: 1 for the ones `validate_auth_config` refuses (`"Configuration error: "`), 2 for a choice click refuses first (`Invalid value for '--auth-mode'`). A header name with blanks around it, and a proxy list with one usable entry, must start, and proxy sign-in must let a named visitor in. A list entry that can't be used is reported at the start with either kind of sign-in. The script counts the fatal messages in `config.py`; `REVIEW` means a new one has no case yet.

Expect `start-refused: PASS`. Its control line says that v1.14.0 starts with a header name and a proxy list that can't work, turns everybody away with 401 or 403, and reports 0 skipped entries at the start.

## 2. Restart loops

```bash
rv_rec ex-restart-loops bash "$RV_BIN/restart-loops.sh"
```

The compose file's `restart: unless-stopped` starts a failing container again and again. Four failures run that way for 35 s: a database that isn't one, a startup write the database refuses, a proxy header that can't be a name, and an empty key file.

Expect `restart-loops: PASS`: each comes back at least twice with its own exit code (3 for the refused write, 1 for the others) and logs its message every time, and the data stays as it was. The first attempt writes by design: it makes a key beside the database that isn't one, and upgrades the fixture's schema. While a container is `restarting`, `RestartCount` already counts the pending start.

## 3. Stops with nothing hanging

`WEB_CONCURRENCY=2` rides along: Houndarr must start one web worker whatever it says, since a second one would search every instance twice.

```bash
c="$(rv_n ex-stop)"; rv_net "$(rv_n ex-net)" || exit 1
rv_mock "$(rv_n ex-mock)" "$(rv_n ex-net)" fixture-mock --items 200 --seed 42 > /dev/null || exit 1
bash "$RV_BIN/fixture-restore.sh" "$c" || exit 1
rv_vq "$c" "SELECT COALESCE(MAX(id), 0) m FROM search_log" | jq -r '.[0].m' > "$RV_TMP/ex-maxid"
rv_now > "$RV_TMP/since-$c"
rv_run "$c" --network "$(rv_n ex-net)" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -e WEB_CONCURRENCY=2 -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 60 || exit 1
stop_idle() {
  echo "cycles started $(rv_count "$c" 'starting search cycle'), servers $(rv_count "$c" 'Started server process'), loops $(rv_count "$c" 'Supervisor: started task for instance'), warned $(rv_count "$c" 'WEB_CONCURRENCY=2 is ignored; Houndarr always runs a single worker')"
  t0="$(date -u +%s)"; docker stop -t 10 "$c" > /dev/null; echo "stop took $(($(date -u +%s) - t0)) s: $(rv_exit "$c")"
  echo "shutting down $(rv_count "$c" 'Houndarr shutting down'), tasks stopped $(rv_count "$c" 'Supervisor: all tasks stopped'), traceback $(rv_count "$c" Traceback), startup complete $(rv_count "$c" 'Application startup complete')"
}
rv_rec ex-stop-idle stop_idle
```

The stop comes in the same call as the wait, because the first cycle starts `_STARTUP_GRACE_SECS` (10 s) after the start: `cycles started` 0 says the stop was idle.

Busy, while Sonarr's first cycle searches:

```bash
c="$(rv_n ex-stop)"; boot() { docker logs --since "$(rv_since "$c")" "$c" 2>&1; }
searched() { rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/ex-maxid") AND action = 'searched'" | jq -r '.[0].n'; }
stop_busy() {
  end=$(($(date -u +%s) + 80)); while rv_alive "$c" && [ "$(date -u +%s)" -lt "$end" ] && [ "$(searched)" = 0 ]; do sleep 1; done
  echo "searched $(searched), cycles ended $(boot | grep -cF 'cycle complete')"
  t0="$(date -u +%s)"; docker stop -t 10 "$c" > /dev/null; echo "stop took $(($(date -u +%s) - t0)) s: $(rv_exit "$c")"
  echo "this boot: shutting down $(boot | grep -cF 'Houndarr shutting down'), tasks stopped $(boot | grep -cF 'Supervisor: all tasks stopped'), traceback $(boot | grep -c Traceback), force cancelled $(boot | grep -cF 'force cancelled'), integrity $(rv_vq "$c" 'PRAGMA integrity_check' | jq -r '.[0].integrity_check')"
}
rv_start "$c"; rv_wait "$c" 'Application startup complete' 60 "$(rv_since "$c")" || exit 1
rv_rec ex-stop-busy stop_busy; rv_logs "$c" ex-stop
```

Expect: 1 server, 8 loops and 1 warning; both stops `exited 0` within a few seconds, `"Houndarr shutting down"` and `"Supervisor: all tasks stopped"` once per stop, 0 `Traceback`, integrity `ok`; in the busy stop at least 1 searched row and 0 ended cycles, so one was in flight. A `"Supervisor: task did not finish within timeout; force cancelled"` line is allowed by the code; record it with the stop time.

## 4. A stop or a start while something never answers

Start it with `run_in_background`:

```bash
RV_AGENT_ID=exit-codes bash ~/houndarr-verify/<run>/bin/stop-hang.sh > ~/houndarr-verify/<run>/art/logs/ex-stop-hang.txt 2>&1
```

Three cases on the release, each beside v1.14.0:

- `app`: every *arr accepts requests and never answers. At the stop Sonarr's own search cycle, a connection test, a save and a half-sent sign-in form are all waiting.
- `run`: the DNS server goes silent once the page is up. A connection test by name must give up after 10 s, saying that the name `"could not be looked up within "` that time, while every page keeps answering, and a second one waits at the stop.
- `start`: the DNS server is silent from the start, with eight instances added by name. The page must answer within 10 s, and the stop right after that must work.

Expect `stop-hang: PASS`. The release ends in `exited 0` in all three, about 3 s after the signal while a request is open, since uvicorn waits that long before it cuts one off (`timeout_graceful_shutdown` in `__main__.py`); the cut-off save stored nothing. v1.14.0 is killed after 10 s in all three (`exited 137`) and shows no page in `start`. A stop with an open request writes one `ERROR` line, `Cancel N running task(s), timeout graceful shutdown exceeded`, and a traceback per request it cut off, by design.

## 5. A stop during the first start on the new version

First read what the range's migration commits, and in what order: `git diff "$RV_RANGE" -- src/houndarr/database.py` and `_init_db_migrations`. When a step commits before the last one, a kill between them leaves a half-upgraded database that no timed stop hits; plant that state as the script's argument. Today the version is written before the newest columns:

```bash
rv_rec ex-early-stop bash "$RV_BIN/early-stop.sh" "UPDATE settings SET value = '$(awk -F' = ' '/^SCHEMA_VERSION = / {print $2}' src/houndarr/database.py)' WHERE key = 'schema_version'"
```

Six copies are stopped 0.2 to 1.4 s after `docker run`, then all seven are started for real, with the web server and the search loops.

Expect `early-stop: PASS`: every early stop ends at once in `exited 0` (process 1 takes the signal as soon as Python has loaded), at least one landed inside the start, and every copy ends with the same schema, rows, settings and API keys as one that was upgraded in one go. Without a schema change in the range the planted copy tests nothing; leave the argument out.

## 6. Native server: second Ctrl-C

The lifespan refuses to start without `src/houndarr/static/css/app.built.css` (`"Compiled CSS bundle not found at"`, then exit 3 before serving). The file is gitignored and missing from a new worktree; G0's pytest leaves an 18-byte stub, which is enough without a browser. Check, and copy the real bundle out of the image if it is missing:

```bash
/bin/ls -l src/houndarr/static/css/app.built.css || docker run --rm --entrypoint cat "$RV_IMAGE" /app/src/houndarr/static/css/app.built.css > src/houndarr/static/css/app.built.css
git status --porcelain | head -3
lsof -nP -iTCP:"$(rv_port 10)" -sTCP:LISTEN
```

`git status --porcelain` stays empty and nothing listens on the port. Start the server with `run_in_background`; its exit code goes into a file:

```bash
mkdir -p "$RV_TMP/native-ex"; .venv/bin/python -m houndarr --data-dir "$RV_TMP/native-ex" --host 127.0.0.1 --port "$(rv_port 10)" > "$RV_ART/logs/ex-native-plain.log" 2>&1; echo "python exit code: $? at $(rv_now)" > "$RV_ART/logs/ex-native-plain.rc"
```

Then, in the foreground:

```bash
log="$RV_ART/logs/ex-native-plain.log"
for i in $(seq 1 30); do
  grep -qF 'Uvicorn running on' "$log" && break
  pgrep -f "houndar[r] --data-dir $RV_TMP/native-ex" > /dev/null || { echo "the native server is not running"; tail -3 "$log"; break; }
  sleep 1
done
echo "setup $(rv_setup "$(rv_url 10)")"
lsof -nP -t -iTCP:"$(rv_port 10)" -sTCP:LISTEN | sort -u | xargs .venv/bin/python "$RV_BIN/ctrlc.py" "$log" | tee "$RV_ART/logs/ex-ctrlc-plain.txt"
```

```bash
log="$RV_ART/logs/ex-native-plain.log"; cat "$RV_ART/logs/ex-native-plain.rc"
echo "shutting down $(grep -cF 'Houndarr shutting down' "$log"), traceback $(grep -c Traceback "$log"), errors $(grep -c -E '^(ERROR|CRITICAL):' "$log"), startup complete $(grep -cF 'Application startup complete' "$log")"
lsof -nP -iTCP:"$(rv_port 10)" -sTCP:LISTEN; /bin/ls -A "$RV_TMP/native-ex"
```

The bracket keeps `pgrep` from matching this call's own shell, and the data folder keeps it from matching another session's server. `ctrlc.py` sends the second SIGINT as soon as uvicorn's `Shutting down` appears, a window of about 0.1 s. It prints `INCOMPLETE` when the graceful shutdown had started already; start the server again and repeat.

Expect: setup 303 (302 on a repeat); `ctrlc: DONE`; `python exit code: 0`; `"Houndarr shutting down"` 1 (the lifespan swallows the cancel the second Ctrl-C causes; see the comment above its `yield` in `app.py`); 0 `Traceback` and 0 error lines beside 1 startup; nothing listening. A `houndarr.db-wal` left in the folder is an observation; the next start reads it.

## 7. Native server with --dev

The same with `--dev`, which runs uvicorn's reloader with a worker process. Start it with `run_in_background`:

```bash
.venv/bin/python -m houndarr --data-dir "$RV_TMP/native-ex" --host 127.0.0.1 --port "$(rv_port 10)" --dev > "$RV_ART/logs/ex-native-dev.log" 2>&1; echo "python exit code: $? at $(rv_now)" > "$RV_ART/logs/ex-native-dev.rc"
```

Wait for startup as in step 6. A terminal's Ctrl-C reaches the whole process group, so signal the reloader and its worker:

```bash
r="$(pgrep -f "houndar[r] --data-dir $RV_TMP/native-ex.*--dev" | head -1)"; w="$(pgrep -P "$r" -f multiprocessing-fork)"; echo "reloader $r worker $w"
.venv/bin/python "$RV_BIN/ctrlc.py" "$RV_ART/logs/ex-native-dev.log" "$r" "$w" | tee "$RV_ART/logs/ex-ctrlc-dev.txt"
```

The reloader has a second child, multiprocessing's resource tracker, which ends by itself. Then the reads of step 6 on the `ex-native-dev` files.

Expect: `ctrlc: DONE`, `python exit code: 0`, 0 `Traceback`, nothing listening. The missing `"Houndarr shutting down"` line and the `-wal` and `-shm` files left behind are ruled no bug for `--dev`; in step 6 or 8 a missing line is a finding.

## 8. Docker: second Ctrl-C

On step 3's container, with a cycle running, so the shutdown cancels live loops:

```bash
c="$(rv_n ex-stop)"; rv_vq "$c" "SELECT MAX(id) m FROM search_log" | jq -r '.[0].m' > "$RV_TMP/ex-maxid"
searched() { rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $(cat "$RV_TMP/ex-maxid") AND action = 'searched'" | jq -r '.[0].n'; }
rv_start "$c"; rv_wait "$c" 'Application startup complete' 60 "$(rv_since "$c")" || exit 1
end=$(($(date -u +%s) + 60)); while rv_alive "$c" && [ "$(date -u +%s)" -lt "$end" ] && [ "$(searched)" = 0 ]; do sleep 1; done; echo "searched $(searched)"
rv_rec ex-docker-ctrlc .venv/bin/python "$RV_BIN/docker-ctrlc.py" "$c" "$(rv_since "$c")" api
rv_wait_exit "$c" 60
boot() { docker logs --since "$(rv_since "$c")" "$c" 2>&1; }
echo "shutting down $(boot | grep -cF 'Houndarr shutting down'), traceback $(boot | grep -c Traceback), startup complete $(boot | grep -cF 'Application startup complete')"; rv_logs "$c" ex-sigint
```

When `docker-ctrlc.py` reports `INCOMPLETE`, because the graceful shutdown started or SIGINT 2 was not delivered, run the block again; try `cli` if `api` keeps missing the window.

Expect: at least 1 searched row; `docker-ctrlc: DONE`; `exited 0`; `"Houndarr shutting down"` 1; 0 `Traceback` beside 1 startup. `"Supervisor: all tasks stopped"` appears in some forced exits and not in others, so don't judge it.

## 9. Nothing left running

```bash
docker stop -t 10 "$(rv_n ex-mock)" > /dev/null
docker ps --format '{{.Names}} {{.Status}}' | grep -E "^$(rv_n '')(ex|refused|loop|hang|early)-"; lsof -nP -iTCP:"$(rv_port 10)" -sTCP:LISTEN
docker network rm "$(rv_n ex-net)" > /dev/null; cat "$RV_ART"/logs/ex-native-*.rc
echo "RV_PASS in the saved files: $(cat "$RV_ART"/logs/ex-*.log "$RV_ART"/logs/ex-*.txt | grep -cF -- "$RV_PASS"), the fixture's URL password: $(cat "$RV_ART"/logs/ex-*.log | grep -cF rvfixture) beside $(cat "$RV_ART"/logs/ex-*.log | grep -cF '[secure]') masked ones"
```

Expect: no container and no listener, both exit code lines, and 0 for both passwords beside a positive masked count. Containers and volumes stay for cleanup.

## Evidence to save

- `$RV_ART/logs/`: `ex-start-refused.txt`, `ex-restart-loops.txt`, `restart-loops-samples.txt`, `ex-stop-idle.txt`, `ex-stop-busy.txt`, `ex-stop-hang.txt`, `ex-early-stop.txt`, `ex-stop.log`, `ex-sigint.log`, `ex-native-*.log` and `.rc`, `ex-ctrlc-*.txt`, `ex-docker-ctrlc.txt`, and the scripts' own container logs.
- In the rows: each script's last line, each stop's time and exit code, and the data folder's listing after each native exit.

## Known limits

- The native server runs with no cycling instance: offset 10 is the scenario's only port, and a native process reaches a mock only through a published port. Step 8 covers shutdown with live loops in Docker.
- The start with a silent DNS server runs on Docker's default bridge with eight instances and one DNS server. On a user-defined network Docker's own resolver gives up first.
- `PUID` and `PGID`, `user:` and the entrypoint belong to install-docker, Kubernetes restarts and probes to install-k8s.
- Sub-second timing on macOS needs `zmodload zsh/datetime` and `$EPOCHREALTIME` in the shell (`date` has no `%N`); the scripts stamp their own times instead.
