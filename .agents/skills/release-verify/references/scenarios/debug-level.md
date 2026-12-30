# Debug-level logs: stored values, passwords and keys

| Field | Value |
|---|---|
| Id | `debug-level` |
| Runs | every full run |
| Inputs from other scenarios | every container the run started at `HOUNDARR_LOG_LEVEL=debug` (midcycle's `$(rv_n race)`, and any other), found through `created.txt`. Step 4 counts them once the scenarios that start them have ended; while lanes still run, it counts what exists and the main session runs it again before cleanup |
| Port offsets | 15 for steps 2 and 3, one after the other. No browser |
| Network and mocks | made by the scripts, with the time in their names: `$(rv_n dbg-net-<HHMMSS>)` and `$(rv_n dbg-mock-<HHMMSS>)` (step 2), `$(rv_n dbgcred-net-<HHMMSS>)` and `$(rv_n dbgcred-mock-<HHMMSS>)` (step 3) |
| Volumes and fixtures | the scripts' own `$(rv_n dbg-<HHMMSS>)` and `$(rv_n dbgcred-<HHMMSS>)`, new; no fixture |
| Locks | none |
| Time | about 8 minutes: step 2 under 1, step 3 2 for each image, a few seconds per container in step 4 |
| Stop conditions | a stored value, a password, a key or a cookie in a counted log; a debug-level container that does not start |
| Bullet rows | log levels and logger setup (`log_redaction.py`, `__main__.py`, `config.py`); what a debug-level log holds, new lines with a whole traceback included; a dependency bump that changes a library's debug logging (aiosqlite, httpx, httpcore, python-multipart, starlette) |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh debug-level || exit 1;`, which every Bash call needs.

At debug level a log could repeat the values Houndarr writes to its database (aiosqlite logs every statement with its parameters unless its logger is held at INFO), the addresses it calls and the headers it sends. This scenario counts such lines and never reads them: every count comes straight from `docker logs <c> 2>&1`, and no debug-level log is printed, saved or attached anywhere (`rv_logs` refuses one). A nonzero count is a P0 stop: raise it at once with the counts, the image id and the container names, never with a line of the log.

## 1. The statement form still exists in the image

```bash
rv_rec debug-1-form docker run --rm --entrypoint python "$RV_IMAGE" -c 'import inspect, aiosqlite, aiosqlite.core as m; print(aiosqlite.__version__, inspect.getsource(m).count("executing %s"))'
```

Expect: the aiosqlite version and a count of at least 1, so the driver can still write the form the counter looks for. At 0 its logging changed: find the new form in its source, and record the counts below INCONCLUSIVE until `debug-values-count.sh` knows it.

## 2. A fresh container

```bash
rv_rec debug-2-values env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/debug-values.sh" 15
```

It sets up, changes the password, adds and edits an instance and lets it run its first search cycle at debug level, then counts through `debug-values-count.sh`: lines in aiosqlite's statement form, `DEBUG:` lines with SQL text in any wording, and as the control all other `DEBUG:` lines. The control shows that the container logs at debug level; it can't be the statement count itself, since that logger is the one held back.

Expect: setup 303, both logins 303, the password change, the add and the edit 200, `stored batch_size after the edit: 6`, `searched rows` above 0, then 0, 0, a nonzero control and `debug-values: PASS`.

## 3. Passwords, keys and cookies, with requests refused

Step 2's container has no password in an address and meets no refused request, the case that logs whole tracebacks with the address in them. `debug-cred.sh` runs that case, signs in wrongly, tests a connection, makes a widget key and ends in an outage. Both runs in the background, one after the other:

```bash
rv_rec debug-3-cred env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/debug-cred.sh" 15
rv_rec debug-3-control env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/debug-cred.sh" 15 ghcr.io/av1155/houndarr:v1.13.4
```

Expect: `debug-cred: PASS` on the image under test, every value counted 0 and 1 with a planted line, at least 3 tracebacks with an address and no line that names the mock with an open login; then `debug-cred: FAIL` on v1.13.4, which logs URL passwords and statement values: the control that the same steps reach lines that can leak. When that image is not local, the control is NOT RUN and the planted lines stand alone.

## 4. Every debug-level container of the run

```bash
count_all() {
  local ctr img who; img="$(docker image inspect -f '{{.Id}}' "$RV_IMAGE")"
  awk '$1 == "container" {print $2}' "$RV_CREATED" | while read -r ctr; do
    docker container inspect "$ctr" > /dev/null 2>&1 || { echo "gone $ctr"; continue; }
    rv_is_debug "$ctr" || continue
    who=judged; [ "$(docker inspect -f '{{.Image}}' "$ctr")" = "$img" ] || who='another image, a control'
    echo "== $ctr ($(rv_exit "$ctr")) $who"; bash "$RV_BIN/debug-values-count.sh" "$ctr"
  done
}
rv_rec debug-4-all count_all
```

Expect: for every judged container three counts, 0, 0 and a control above 0, and `debug-values: PASS`; for step 3's v1.13.4 container FAIL, with the first two counts above 0. `INCONCLUSIVE` means the container wrote no DEBUG line: check it with `rv_is_debug` and `rv_exit` first. A container listed as gone counts as NOT RUN when the scenario that made it ran it at debug level. A debug-level container inside another Docker host (install-docker's) is not in this list; its own script has to count it.

## 5. No debug-level log was saved

After the last write to the evidence file, bare, and once more at the close:

```bash
RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/debug-scan.sh"
```

It looks through the whole run folder for a debug-level line, saved with or without a timestamp, a pod's name or a line number in front, and first finds a file it planted, as its control. Expect `planted file found 3 of 3 times` and `debug-scan: PASS`. A path means that part of a debug-level log, or a file that quotes one, was written to disk: return NEEDS_USER with the paths only, so the main session decides what to delete.

## Evidence to save

`$RV_ART/evidence/debug-level.md` with one row per expectation, and the `debug-*.txt` files `rv_rec` writes; they hold counts and container names only. Quote no line that starts with `DEBUG:` in it, or step 5 finds the evidence itself. Never a line of a debug-level log, in the evidence or anywhere else.

## Known limits

- A value no count names could still be logged by some library. Step 3 names the values Houndarr's forms, sign-in and requests carry; add the new one when a release adds a secret.
- The mock sends no `Set-Cookie`, so nothing here shows whether an answer header of an app or its proxy, which httpcore logs at debug level, would hold one.
- A container removed before step 4 can no longer be counted.
