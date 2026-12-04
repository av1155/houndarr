# Startup failures, restart loops and shutdown

| Field | Value |
|---|---|
| Id | `exit-codes` |
| Runs | every full run |
| Inputs from other scenarios | G0's `exit-codes` result line (the single exit-1 and exit-3 runs, which this scenario does not repeat); the previous tag's fixture ([setup.md](../setup.md), Fixtures) |
| Port offsets (with browser host labels) | 10, the native server only (`127.0.0.1:$(rv_port 10)`, curl through `rv_url 10`); no browser host label; the containers publish no port |
| Network and mocks | network `$(rv_n ex-net)`; mock `$(rv_n ex-mock)` under alias `fixture-mock` (`--items 200 --seed 42`), for the containers whose fixture instances cycle (steps 3 and 6) |
| Volumes and fixtures | `ex-notdb` (not a database), `ex-refuse` (fixture copy with a refusing trigger), `ex-stop` and `ex-sigint` (fixture copies); containers `ex-proxy-<n>`, `ex-notdb-loop`, `ex-refuse-loop`, `ex-stop`, `ex-sigint`; the native data folder `$RV_TMP/native-ex`, which cleanup deletes with `tmp/` |
| Locks | none |
| Time | about 25 minutes. 1.14.0 run: at least 20.5, with restart-loop samples of 31 s and seven native runs |
| Stop conditions | a startup failure that hangs, keeps running or exits with another code; a restart loop that changes the database or key file; a `docker stop -t 30` that takes 30 s or exits nonzero (137 means Docker had to kill it); a `Traceback` on a stop or a second Ctrl-C; a native server still listening after its process ended |
| Bullet rows | startup failure exit codes and messages, configuration validation, restart policy behaviour, `docker stop` and Ctrl-C shutdown, the `--dev` reloader, and the entrypoint |

Every code block below leaves out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh exit-codes || exit 1;`, which every Bash call needs. Rows are `exit-codes.<step><letter>`. Wait for every container with `rv_wait_exit` or `rv_wait`, never an open loop, and stop every container with `docker stop -t 30`.

## 1. Configuration errors exit-codes.sh does not cover

List the fatal messages `validate_auth_config` returns at the commit; exit-codes.sh covers the reserved URL bases and proxy auth with no header:

```bash
grep -n -A36 'def validate_auth_config' src/houndarr/config.py | grep -n -E 'errors.append|f?"HOUNDARR_'
```

Run one container per remaining message with the settings that trigger it. Proxy auth with a header but no trusted proxies is always one of them:

```bash
c="$(rv_n ex-proxy-1)"
rv_run "$c" -e TZ=UTC -e HOUNDARR_AUTH_MODE=proxy -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User "$RV_IMAGE" > /dev/null
rv_wait_exit "$c" 90
rv_count "$c" 'HOUNDARR_TRUSTED_PROXIES is required when HOUNDARR_AUTH_MODE=proxy'; rv_count "$c" 'Configuration error: '
docker logs "$c" 2>&1 | tail -3
```

Expect: `exited 1` for each; its message once or more, each line prefixed `"Configuration error: "` (`__main__.py` logs every error and raises `SystemExit(1)` before uvicorn starts); for this case `"HOUNDARR_TRUSTED_PROXIES is required when HOUNDARR_AUTH_MODE=proxy"`. None stays `running`.

## 2. Restart loops

Each failure from G0's exit-codes run, again under `--restart unless-stopped`, sampled for about 30 s. Not a database:

```bash
v="$(rv_n ex-notdb)"; c="$(rv_n ex-notdb-loop)"
rv_vol "$v"
rv_vsh "$v" "yes 'this is not a database' | head -64 > /data/houndarr.db && chown 1000:1000 /data/houndarr.db"
rv_vsh "$v" 'sha256sum /data/houndarr.db' > "$RV_ART/logs/ex-notdb.before"
rv_run "$c" -e TZ=UTC --restart unless-stopped -v "$v:/data" "$RV_IMAGE" > /dev/null
for i in 1 2 3 4 5 6 7; do sleep 5; echo "$(rv_now) $(rv_exit "$c") lines=$(rv_count "$c" 'file is not a database')"; done
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"
rv_vsh "$v" 'sha256sum /data/houndarr.db' | cmp - "$RV_ART/logs/ex-notdb.before" && echo "database file unchanged"
```

A startup write the database refuses, on a fixture copy (the trigger needs an enabled instance with a readable key, which the fixture has):

```bash
v="$(rv_n ex-refuse)"; c="$(rv_n ex-refuse-loop)"
bash "$RV_BIN/fixture-restore.sh" "$v"
rv_vx "$v" "CREATE TRIGGER rv_refuse_start BEFORE INSERT ON search_log WHEN NEW.message LIKE 'Supervisor started%' BEGIN SELECT RAISE(ABORT, 'search_log write refused'); END;"
rv_vq "$v" "SELECT COUNT(*) n FROM instances" > "$RV_ART/logs/ex-refuse-instances.before"
rv_run "$c" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 --restart unless-stopped -v "$v:/data" "$RV_IMAGE" > /dev/null
for i in 1 2 3 4 5 6 7; do sleep 5; echo "$(rv_now) $(rv_exit "$c") refused=$(rv_count "$c" 'search_log write refused') failed=$(rv_count "$c" 'Application startup failed. Exiting.')"; done
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"
rv_vq "$v" "SELECT COUNT(*) n FROM instances" | cmp - "$RV_ART/logs/ex-refuse-instances.before" && echo "instances unchanged"
```

The trigger refuses the supervisor's `"Supervisor started "` row; `Application startup failed. Exiting.` is uvicorn's line for a failed lifespan.

Expect, for both: the restart count climbs to at least 2 within the window, and every sample that is not `running` shows the case's exit code (1 for not a database, 3 for the refused write); the failure lines grow with the attempts (at least one per restart); the stop leaves `exited` with that code, never a hang; the database file, or the instance count, is unchanged. While a container is `restarting`, `RestartCount` already counts the pending start, so read the trend, not one sample.

## 3. Stop behaviour

```bash
rv_net "$(rv_n ex-net)"
rv_mock "$(rv_n ex-mock)" "$(rv_n ex-net)" fixture-mock --items 200 --seed 42 > /dev/null
c="$(rv_n ex-stop)"; bash "$RV_BIN/fixture-restore.sh" "$c"
rv_now > "$RV_TMP/since-$c"
rv_run "$c" --network "$(rv_n ex-net)" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$c:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
docker logs "$c" 2>&1 | grep -F 'Supervisor: waiting ' | head -3
```

a. Idle stop, inside the startup grace before any cycle:

```bash
c="$(rv_n ex-stop)"
t0="$(date -u +%s)"; docker stop -t 30 "$c" > /dev/null; echo "stop took $(($(date -u +%s) - t0)) s: $(rv_exit "$c")"
rv_count "$c" 'Houndarr shutting down'; rv_count "$c" 'Supervisor: all tasks stopped'; rv_count "$c" Traceback; rv_count "$c" 'Application startup complete'
```

b. Busy stop, while the first cycle searches. Start it again, wait for this boot's first searched row, then stop at once:

```bash
c="$(rv_n ex-stop)"
m="$(rv_vq "$c" "SELECT COALESCE(MAX(id), 0) m FROM search_log" | jq -r '.[0].m')"; echo "$m" > "$RV_TMP/ex-stop-maxid"
rv_start "$c"; rv_wait "$c" 'Application startup complete' 120 "$(rv_since "$c")"
n=0; for i in $(seq 1 45); do
  [ "$(docker inspect -f '{{.State.Status}}' "$c")" = running ] || { echo "stopped: $(rv_exit "$c")"; break; }
  n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $m AND action = 'searched'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 2
done
echo "searched rows this boot: $n"
t0="$(date -u +%s)"; docker stop -t 30 "$c" > /dev/null; echo "stop took $(($(date -u +%s) - t0)) s: $(rv_exit "$c")"
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -c -F -e 'Houndarr shutting down' -e 'Supervisor: all tasks stopped'
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -n -F -e 'force cancelled' -e Traceback
rv_logs "$c" ex-stop
```

The first cycle starts `_STARTUP_GRACE_SECS` (10 s) after start plus `_STARTUP_STAGGER_SECS` (30 s) per instance index (`engine/supervisor.py`); the log's `"Supervisor: waiting "` lines show each instance's delay.

Expect, both stops: `exited 0`, each well under 30 s (`Supervisor.stop` waits at most `_SHUTDOWN_TIMEOUT`, 10 s, for its tasks); `"Houndarr shutting down"` and `"Supervisor: all tasks stopped"` once per stop (the second command counts 2 for this boot); 0 `Traceback`. In b the searched count is at least 1, so a cycle was in flight. A `"Supervisor: task did not finish within timeout; force cancelled"` line is allowed by the code; record it with the stop time. Every stop in this skill uses `-t 30`, since Docker's default 10 s can end a busy stop in 137.

## 4. Native server: second Ctrl-C

The lifespan refuses to start without `src/houndarr/static/css/app.built.css` (`"Compiled CSS bundle not found at"`, then exit 3 before serving). The file is gitignored and missing from a new worktree; G0's pytest leaves an 18-byte stub, which is enough without a browser. Check, and copy the real bundle out of the image if it is missing:

```bash
ls -l src/houndarr/static/css/app.built.css || docker run --rm --entrypoint cat "$RV_IMAGE" /app/src/houndarr/static/css/app.built.css > src/houndarr/static/css/app.built.css
git status --porcelain | head -3
lsof -nP -iTCP:"$(rv_port 10)" -sTCP:LISTEN
```

`git status --porcelain` stays empty and nothing listens on the port. Start the server with `run_in_background`; the explicit `exit` puts Python's exit code in the notification:

```bash
mkdir -p "$RV_TMP/native-ex"; .venv/bin/python -m houndarr --data-dir "$RV_TMP/native-ex" --host 127.0.0.1 --port "$(rv_port 10)" > "$RV_ART/logs/ex-native-plain.log" 2>&1; rc=$?; echo "python exit code: $rc at $(rv_now)"; exit $rc
```

Then, in the foreground:

```bash
log="$RV_ART/logs/ex-native-plain.log"
for i in $(seq 1 30); do
  grep -qF 'Application startup complete' "$log" && break
  pgrep -f "houndar[r] --data-dir $RV_TMP/native-ex" > /dev/null || { echo "the native server is not running"; tail -3 "$log"; break; }
  sleep 1
done
rv_setup "$(rv_url 10)"
lsof -nP -t -iTCP:"$(rv_port 10)" -sTCP:LISTEN
```

The bracket keeps `pgrep` from matching this call's own shell, and the data folder keeps it from matching another session's server. `rv_setup` gives 303 on the first run and 302 after. Then signal the PID `lsof` printed:

```bash
lsof -nP -t -iTCP:"$(rv_port 10)" -sTCP:LISTEN | sort -u | xargs .venv/bin/python "$RV_BIN/ctrlc.py" "$RV_ART/logs/ex-native-plain.log" | tee "$RV_ART/logs/ex-ctrlc-plain.txt"
```

```bash
log="$RV_ART/logs/ex-native-plain.log"
grep -cF 'Houndarr shutting down' "$log"; grep -c Traceback "$log"; grep -c -E '^(ERROR|CRITICAL):' "$log"; grep -cF 'Application startup complete' "$log"
lsof -nP -iTCP:"$(rv_port 10)" -sTCP:LISTEN; /bin/ls -a "$RV_TMP/native-ex"
```

`ctrlc.py` polls the log every 1 ms and sends the second SIGINT as soon as uvicorn's `Shutting down` appears: the window is about 0.1 s. It prints `INCOMPLETE` and says so when the log shows `Waiting for application shutdown.` after the first SIGINT: uvicorn writes that line only when it starts the graceful shutdown, which a second signal in time prevents. Start the server again and repeat.

Expect: `ctrlc: DONE`; the background notification's `python exit code: 0`; `"Houndarr shutting down"` 1 (the lifespan swallows the cancel the second Ctrl-C causes, so the line still prints; see the comment above its `yield` in `app.py`); 0 `Traceback` and 0 `ERROR:` or `CRITICAL:` lines beside 1 for the control; nothing listening. Record from the listing whether `houndarr.db-wal` or `houndarr.db-shm` is left in the data folder: an observation on every run, classified under the release bar on this run. It is KNOWN only when an open issue describes it (`gh issue view <n> -R av1155/houndarr --json state -q .state`).

## 5. Native server with --dev

The same with `--dev`, which runs uvicorn's reloader with a worker process. Start it with `run_in_background`:

```bash
.venv/bin/python -m houndarr --data-dir "$RV_TMP/native-ex" --host 127.0.0.1 --port "$(rv_port 10)" --dev > "$RV_ART/logs/ex-native-dev.log" 2>&1; rc=$?; echo "python exit code: $rc at $(rv_now)"; exit $rc
```

Wait for startup as in step 4, then find both processes; a terminal Ctrl-C reaches the whole process group, so both get the signals:

```bash
lsof -nP -t -iTCP:"$(rv_port 10)" -sTCP:LISTEN | sort -u
ps -o pid=,ppid=,stat=,command= -p "$(lsof -nP -t -iTCP:"$(rv_port 10)" -sTCP:LISTEN | sort -u | paste -sd, -)"
```

The worker's parent is the reloader; `lsof` should list both, since uvicorn hands the reloader's listening socket to the worker. If it lists one PID only, `pgrep -P` on that PID gives the worker; pass both to `ctrlc.py` by hand. Otherwise:

```bash
lsof -nP -t -iTCP:"$(rv_port 10)" -sTCP:LISTEN | sort -u | xargs .venv/bin/python "$RV_BIN/ctrlc.py" "$RV_ART/logs/ex-native-dev.log" | tee "$RV_ART/logs/ex-ctrlc-dev.txt"
```

and the same reads as step 4 on `ex-native-dev.log`. An exited worker stays defunct until the reloader exits, and `kill -0` succeeds on it; `ctrlc.py` treats a zombie as ended, and `ps -o stat= -p <pid>` shows `Z`.

Expect: both processes end, `python exit code: 0`, 0 `Traceback`, nothing listening. Count `"Houndarr shutting down"` and list the data folder as in step 4. The 1.14.0 run lost that line in 3 of 3 `--dev` runs while plain runs kept it. Whether the line is missing, and whether WAL or SHM files are left, are observations recorded on every run and classified under the release bar on this run; either is KNOWN only when an open issue describes it (checked with `gh issue view <n> -R av1155/houndarr --json state -q .state`).

## 6. Docker: second Ctrl-C

On a fixture copy with cycles running, so the shutdown cancels live loops:

```bash
c="$(rv_n ex-sigint)"; bash "$RV_BIN/fixture-restore.sh" "$c"
m="$(rv_vq "$c" "SELECT COALESCE(MAX(id), 0) m FROM search_log" | jq -r '.[0].m')"
rv_now > "$RV_TMP/since-$c"
rv_run "$c" --network "$(rv_n ex-net)" -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$c:/data" "$RV_IMAGE" > /dev/null
rv_wait "$c" 'Application startup complete' 120
n=0; for i in $(seq 1 45); do
  [ "$(docker inspect -f '{{.State.Status}}' "$c")" = running ] || { echo "stopped: $(rv_exit "$c")"; break; }
  n="$(rv_q "$c" "SELECT COUNT(*) n FROM search_log WHERE id > $m AND action = 'searched'" | jq -r '.[0].n')"; [ "$n" -ge 1 ] && break; sleep 2
done; echo "searched rows this boot: $n"
```

```bash
c="$(rv_n ex-sigint)"
rv_rec ex-docker-ctrlc .venv/bin/python "$RV_BIN/docker-ctrlc.py" "$c" "$(rv_since "$c")" api
rv_wait_exit "$c" 60
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -c -F 'Houndarr shutting down'
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -c -F 'Supervisor: all tasks stopped'
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -c Traceback
docker logs --since "$(rv_since "$c")" "$c" 2>&1 | grep -c -F 'Application startup complete'
rv_logs "$c" ex-sigint
```

If `docker-ctrlc.py` reports `INCOMPLETE` because the graceful shutdown started (`Waiting for application shutdown.` in the stream) or SIGINT 2 was not delivered, `rv_start "$c"`, wait for this boot's startup (`rv_wait` with `rv_since` as its fourth argument), and repeat with the new `rv_since` time; try `cli` if `api` keeps missing the window.

Expect: `docker-ctrlc: DONE`; `exited 0`; `"Houndarr shutting down"` 1; 0 `Traceback` beside 1 for the control. `"Supervisor: all tasks stopped"` appears in some forced exits and not in others (1.14.0 run), so record it without judging it.

## 7. Nothing left running

```bash
docker ps --filter "name=$(rv_n ex-)" --format '{{.Names}} {{.Status}}'
lsof -nP -iTCP:"$(rv_port 10)" -sTCP:LISTEN
docker stop -t 30 "$(rv_n ex-mock)" > /dev/null
```

Expect: no `ex-` container running, nothing on the port, and both background calls ended with their exit codes. Containers and volumes stay for cleanup.

## Evidence to save

- `$RV_ART/logs/`: `ex-notdb.before`, `ex-refuse-instances.before`, `ex-stop.log`, `ex-sigint.log`, `ex-native-plain.log`, `ex-native-dev.log`, `ex-ctrlc-plain.txt`, `ex-ctrlc-dev.txt`, `ex-docker-ctrlc.txt`.
- In the rows: each restart-loop sample line, each stop's time and `rv_exit`, the background calls' `python exit code` lines, the data folder listing after each native exit, and the PIDs signalled.

## Known limits

- The native server runs with no cycling instance: offset 10 is the scenario's only port, and a native process reaches a mock only through a published port. Step 6 covers shutdown with live loops in Docker.
- Kubernetes restart and probe behaviour is not covered here; the proxy-helm scenario runs the chart in kind.
- The entrypoint's non-root mode (`user:` or `runAsUser`) and its PUID and PGID remapping are not exercised.
- The previous tag's `--dev` shutdown was not run in 1.14.0; run it only when a finding's age depends on it.
- Sub-second timing on macOS needs `zmodload zsh/datetime` and `$EPOCHREALTIME` in the shell (`date` has no `%N`); the scripts stamp their own times instead.
