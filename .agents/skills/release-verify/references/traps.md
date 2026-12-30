# Traps and tool limits

What earlier runs ran into, written for this skill's helpers. Read it before using Docker, zsh, a browser tool, Helm or kind, and again whenever a command misbehaves. Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh <agent-id> || exit 1;`, which inline helper calls need (Bash tool and shells).

## Never run

- Anything that changes the release: bumping `VERSION`, editing or promoting `CHANGELOG.md` in any checkout, `/bump`, creating or pushing a tag, any push, merge, release or pull request. `Bash(git push *)` is in the project's ask list, so a push prompts; a prompt is no permission, and the user runs the bump.
- A GitHub write (issue, comment, label, pull request) before the user said yes to the draft you showed. `Bash(gh *)` is allowed in the project settings, so no prompt catches a write. Read-only `gh` calls are fine.
- `just dev`, `just serve` and `docker-compose.dev.yml`: they migrate `data-dev/` in place and search the *arrs it points at, which can be real ones on the LAN.
- `just sync`, a bare `uv sync` and `just test-browser`: they run uv without `--frozen` and can rewrite `uv.lock`. Use `uv sync --frozen`, `uv run --frozen --group e2e` and `browser-suite.sh`.
- `just mock-arr`: the mock binds 127.0.0.1 by default, which the SSRF guard refuses, and the recipe's named-argument form (`just mock-arr port=9200`) passes `--port port=9200`. Start mocks with `rv_mock` or `rv_faults`.
- `scripts/marketing/capture_screenshots.py`, unless `--website-dir` and `--readme-dir` point outside the repo: by default it overwrites tracked images.
- `docker system prune`, `docker volume prune`, removing anything `created.txt` does not list, `playwright-cli close-all`, or a `kill` of a PID the run did not start.
- The e2e stack's names and port (`houndarr-e2e`, `mock-sonarr`, `mock-radarr`, `arr-net`, port 8877) outside `browser-suite.sh`, which takes the `e2e-stack` lock first and refuses a stack that is up without it.
- `:latest` as the old version: it moves at each release. Use `RV_PREV_IMAGE` and the other pinned tags.
- Houndarr pointed at an *arr the run did not start, an image pull, `pnpm install` on the host, a manual `playwright install` (the ones `browser-suite.sh`, `engine-stack.sh` and `page-cache.sh` run are the repo's own `just test-browser` step and download only a browser that is missing) or a kind node image, before the user's yes ([full.md](full.md), section 1).
- Printing a secret: a master key file, a real API key or password, the widget key a check generates, a real *arr container's API key. The fixture's URL password, the `rv-<type>-key` keys `rv_add` sends and `RV_PASS` are test values and may appear in evidence. The leak check for `RV_PASS` in proxy-helm searches only proxy-helm's own files.

## Bash tool and shells

- Every Bash call starts a fresh shell, and a `cd` sticks only inside the session's working directories. A helper script sources `rv.sh` itself, so call it with no prefix, as `RV_AGENT_ID=<agent-id> bash ~/houndarr-verify/<run>/bin/<script> ...`, or as `bash "$RV_BIN/<script>"` in a call that already starts with the prefix. `RV_AGENT_ID` gives the script the caller's body file, cookie jars, scratch folder and playwright-cli sessions; without it the script runs under its own default id. An inline helper call (`rv_q`, `rv_lock`, `rv_wait` and the rest) starts with the prefix, which loads `run.env`, defines the helpers and moves the shell into `RV_WT`. If the worktree is gone, `rv.sh` says so and the `|| exit 1` ends the call; restore the worktree ([setup.md](setup.md), step 2) before anything else.
- A Claude Code session isolated in a worktree refuses the prefix and `playwright-cli eval`: only script calls work there ([setup.md](setup.md), step 2). In any session, run `git` on a line of its own, and read a page value with `playwright-cli --raw run-code "async page => page.evaluate(() => ...)"`.
- Inside a script that changes folder, write worktree paths from the variable, as `$RV_WT/...` in double quotes: a relative path run from another folder reads another checkout at another commit, with no error.
- zsh, the Bash tool's shell here:
  - `path` and `status` are reserved, so a variable of that name breaks the shell.
  - An unquoted variable does not split into words. Use an array, or `${=var}`.
  - Inside double quotes `$t:src/...` reads `:s` as a modifier and `$id[` opens a subscript: write `${t}:src/...` and `${id}[`.
  - A pattern that matches nothing ends the whole call, and `rm -f a-* b-*` then removes neither. List with `/bin/ls -A <folder>` or `find`, and quote `--include='*.md'`.
  - `[ a \< b ]` fails; compare text with `[[ a < b ]]`.
  - The user's aliases are loaded: `ls` is eza, so use `/bin/ls`, and a function named like an alias (`rd`, `h`, `f`) stops the call before anything runs.
  - `$?` after a pipe is the last command's (`${pipestatus[1]}` in zsh, `${PIPESTATUS[0]}` in bash).
- In a function, make the loop variable `local`: a loop over `c` in there changes the caller's `c` too.
- In an interactive zsh, `cd` may be a zoxide function that rejects `cd -P --`. Code that runs inside the caller's shell, such as `rv.sh`, uses `builtin cd`; a script that `bash` runs gets the plain builtin.
- macOS `date` has no `%N`. For sub-second times use `zmodload zsh/datetime` and `$EPOCHREALTIME`. Turn a stamp into seconds with `date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "<stamp>" +%s`.
- Redirect order matters: `docker logs <c> > file 2>&1` keeps both streams in the file, while `2>&1 > file` sends the log to the terminal. In `sed` replacements escape `&`, which stands for the match.
- A `grep -c` pattern that ends in `$` anchors to the end of the line, so a literal that ends in `$` counts 0 on a log that holds it. Count literals with `grep -cF` (`rv_count` does). macOS `git grep -E` knows no `\b`: such a search reads 0, and so does its control.
- `uv run` warns that the inherited `VIRTUAL_ENV` does not match the worktree's; it uses the worktree's `.venv`, so the warning is harmless. It lands in an `rv_rec` file ahead of the output, so put `env -u VIRTUAL_ENV` in front when `jq` reads the file.

## Waiting and background work

- A foreground Bash call ends at about 170 s whatever its timeout, and at 120 s when it names none; the command then goes on in the background and its output arrives later. So cap each wait at 150 s by the clock, and stop it early when the container stops. `rv_wait` and `rv_wait_exit` do both; for anything else:

  ```bash
  end=$(($(date -u +%s) + 150)); while [ "$(date -u +%s)" -lt "$end" ]; do rv_has "$(rv_n <name>)" '<text>' && break; sleep 5; done
  ```

- Start longer work with `run_in_background`, its exit code in a file: `rm -f <label>.rc; bash "$RV_BIN/<script>" > <label>.out 2>&1; echo $? > <label>.rc`. Then wait for the `.rc` file in calls of 150 s. Without the `rm`, a second run reads the first one's code.
- A bare `sleep` as the whole command can be refused.
- `rv_wait` on a line the container never writes looks like a slow start. Before calling it one, see which startup line came last.
- `docker logs` keeps every earlier boot of a container, so after `docker start` or `docker restart` a plain wait matches the last boot's line at once. Start with `rv_start <c>`, which saves the time first, and wait with `rv_wait <c> '<text>' <cap> "$(rv_since <c>)"`. Docker stamps lines with the Colima VM's clock; if `date -u` and `docker run --rm --entrypoint date "$RV_IMAGE" -u` differ, take the time from the VM.
- `run_in_background` notifies a subagent only while it is mid-turn, and a background poller that writes to a file shows nothing in its task output until it ends.
- Subagents cannot call AskUserQuestion; they return NEEDS_USER and the main session asks.

## Docker and Colima

- Colima mounts only `$HOME`, so Docker cannot see `/private/tmp`, where agents' scratchpads live. Everything a container reads sits under the run folder, the worktree or a named volume, and Houndarr databases live only in named volumes read through `rv_q`, `rv_vq` and `rv_snap`. The `/tmp/houndarr-e2e-data` bind of `just e2e-up` lands inside the VM, and `just e2e-down` clears it; leave its `DATA_DIR` at the default, since an override makes `e2e-down` keep the data.
- Colima publishes container ports on every host interface, so a native process reaches a published container at `http://$RV_LAN_IP:<port>`. The SSRF guard refuses loopback, link-local and unspecified addresses and `localhost`, so native runs use the LAN IP, and containers reach their mock by its alias on the scenario's network.
- curl and Python use `rv_url` (127.0.0.1): curl tries `::1` first for `localhost`, and Colima listens on IPv4.
- A request through a published port reaches the container from its network's gateway address. So every client of one container (curl, playwright-cli, Python Playwright, Chrome) shares that container's per-IP login limit (`_LOGIN_MAX_ATTEMPTS` per `_LOGIN_WINDOW_SECONDS` in `auth/rate_limit.py`), and a `HOUNDARR_TRUSTED_PROXIES` range that covers the network also trusts direct-port clients. Trust the proxy container's own address. A container on two networks publishes its port through one of them, and visitors arrive as that network's gateway: when the address matters, connect the second network last and read it from Houndarr's log.
- The app logs to stderr (`log_redaction.py` sends its handler to `ext://sys.stderr`), so `docker logs <c> | grep` sees none of its lines. Always add `2>&1`, as `rv_has`, `rv_count` and `rv_wait` do.
- Mocks run from `RV_IMAGE` with `--entrypoint python` and inherit its healthcheck on 8877, so `docker ps` shows them `(unhealthy)`. Cosmetic.
- The image declares `VOLUME /data` and the linuxserver *arr images declare `/config`, so a container with no named volume there gets an anonymous one, which a plain `docker rm` leaves behind among the host's other anonymous volumes. `rv_cleanup --do` removes containers with `docker rm -f -v`; `-v` removes anonymous volumes only.
- `docker volume create` reuses a volume that exists, and `docker run -v` makes one that doesn't, both without a word. `rv_vol` refuses the first, so a rerun "on a fresh volume" needs a new name; `rv_vq`, `rv_snap` and the other volume helpers refuse the second.
- `--dns 127.0.0.1` makes Colima and Docker Desktop resolve `host.docker.internal` as a plain Linux engine does.
- `docker image inspect <image> --format '{{.Config.User}}'` fails with `map has no entry for key "User"` when the user is empty. Read `docker image inspect <image> | jq '.[0].Config'`.
- While a container is `restarting`, `RestartCount` already counts the pending start. Read `rv_exit` a few seconds apart before judging a restart loop.
- A restart writes a container's `/etc/hosts` anew. A name added there, such as the `ghcr.io` of install-docker's hosts, has to be added again.
- Stop Houndarr with `docker stop -t 30` so its shutdown lines get written, then save the log again with `rv_logs`, so the saved file holds them. A check of the stop itself uses Docker's own 10 s, which Houndarr means to keep to.
- Traefik: Docker 29 refused the Docker provider of v3.3 and takes that of v3.6, so try another tag against this engine before setting `RV_TRAEFIK_IMAGE`. Give it `--providers.file.watch=false`: watching a file takes an inotify instance, and Colima's VM has 128 for all containers together. It colours its log in a file too, so count `ERR` alone, and it goes on serving the old route for a moment after a restart.

## Native runs

- The native server exits 3 before serving when `src/houndarr/static/css/app.built.css` is missing. The file is gitignored and absent from a new worktree; a pytest run leaves an 18-byte stub there, which lets the server start without the real styles. Copy the real bundle out of the image, which leaves `git status` clean: `docker run --rm --entrypoint cat "$RV_IMAGE" /app/src/houndarr/static/css/app.built.css > "$RV_WT/src/houndarr/static/css/app.built.css"`.
- Run the server with `run_in_background` and end the command with an explicit exit, so the notification carries Python's code:

  ```bash
  "$RV_WT/.venv/bin/python" -m houndarr --data-dir "$RV_HOME/native-<label>" --host 127.0.0.1 --port "$(rv_port <offset>)" > "$RV_ART/logs/<label>.log" 2>&1; rc=$?; echo "python exit code: $rc at $(rv_now)"; exit $rc
  ```

- A terminal Ctrl-C reaches the whole process group, so with `--dev` signal both the reloader and the worker PID. `kill -0` succeeds on a zombie, and with `--dev` the exited worker stays defunct until the reloader exits; check `ps -o stat= -p <pid>`. Record every PID in the State block; cleanup ends them with `kill -INT`.

## SQLite and the database helpers

- `rv_q` and `rv_x` run as root through `docker exec` and are safe while the app runs (WAL). `rv_vq`, `rv_vx`, `rv_snap`, `rv_vsh`, `rv_keys` and `rv_dry` start a helper container on a stopped volume; never point them at a volume a running container uses. Files they leave owned by root are fixed by the entrypoint's `chown -R` at the next start.
- `rv_vq` and `rv_snap` open the database normally with `query_only`, and that close folds a leftover WAL into the database and deletes `-wal` and `-shm`. `rv_keys` opens it with `mode=ro`, which can create `-shm` and an empty `-wal` and leave them. To see what the app itself left at exit, list the volume right after `docker stop`, before any helper opens it: `rv_vsh "$(rv_n <volume>)" 'ls -la /data'`.
- `rv_dry` does more than load the key and migrate: it writes a master key when none exists, runs the schema setup and the boot purge (off through `HOUNDARR_LOG_RETENTION_DAYS=0`), so on a lived-in volume its database effects equal a boot's.
- A settings query must name its keys (`WHERE key IN (...)`); `rvdb.py` refuses one that does not, since that table stores secrets. `rv_q <c> "PRAGMA foreign_keys"` reports the helper's own connection, never the app's.
- Leave `encrypted_api_key` out of row comparisons: every save writes a new Fernet token for the same key. Running cycles also move offsets and snapshot columns, so compare only the columns a check is about.
- `jq -r` prints a message with a newline over several lines; select `replace(message, char(10), '\n')` to keep it on one, as `rv_newest` and `rv_rows` do.
- Stored timestamps carry milliseconds, so compare them with a bound that has no `Z`: `'...T01:44:40Z'` sorts after every row of that second.
- In SQLite, `UPDATE t SET c = f(c), c = g(c)` keeps only the rightmost assignment. Nest the calls instead: `SET c = g(f(c))`.
- A login on a restored fixture needs the `RV_PASS` of the run that built it, and `fixture-restore.sh` warns when this run's differs. Keep it the same across runs, or rebuild the fixture (`REBUILD=1`).

## Houndarr behaviour that trips checks

The constants below are in `src/houndarr/engine/supervisor.py`; read their values at the commit under test.

- Every instance start (a boot, an add, an Enable toggle) runs an immediate "prime" snapshot refresh, so wanted-list reads and refresh warnings come within a second or two. The refresh after `_SNAPSHOT_INITIAL_DELAY_SECS` is a second one; then one runs every `_SNAPSHOT_REFRESH_INTERVAL_SECS`.
- First cycles start `_STARTUP_GRACE_SECS` after boot plus `_STARTUP_STAGGER_SECS` per instance index (10 s plus 30 s each, so index 3 waits 100 s). An outage retries every `_CONNECT_RETRY_SECS`.
- Any Edit save resets the missing and cutoff page offsets to 1 (`services/instance_submit.py`). An edit applies only after the loop's current sleep, and it neither restarts the loop nor runs a prime refresh; toggling Enabled does both. The form fills a cutoff search mode it is not sent with the item-by-item default, so an edit through plain curl sends the stored mode along (`form.py` does).
- The skip-log throttle lives in memory, so after a restart each skipped item is logged once more. Count rows by reason, not raw totals.
- Edit dialogs open with Save disabled until Test Connection passes, on old releases and new, and a failed test turns Save off again.
- An old release's What's-new modal is injected after the page loads and makes the page inert. Check for an open `dialog` right before each click and dismiss it with `"Got it"`. The modal opens only when the stored last-seen version is below the running one.
- When a Delete click does not land, `#confirm-dialog` still holds its default factory-reset text. Check the panel's text before clicking `#confirm-go`.
- Houndarr writes no access log outside `--dev` (`__main__.py` passes `access_log=dev` to uvicorn). Take HTTP statuses from curl's `%{http_code}`, an `htmx:afterRequest` recorder, `page.waitForResponse` or the browser's network reads.
- A rejected API key writes an error row on every failing cycle, while an outage writes one `"Could not reach "` row per outage.
- A signed-out htmx request, which is what `rv_req` sends, gets 204 with an `HX-Redirect` header; plain curl gets the 302 to the sign-in page.
- `/api/status` and the dashboard keep their numbers for 20 s. Wait 21 s before a read that has to show what a cycle changed. Saving, switching or deleting an instance, Run now and the Admin actions empty that cache at once.
- A stop while a request is still open cuts it off after 3 s and logs `Cancel <n> running task(s), timeout graceful shutdown exceeded` and an `Exception in ASGI application` with its traceback for each. That is by design, so a "0 ERROR lines" check after such a stop leaves them out.

## Mocks and faults

- `rv_mock` serves all six apps under `http://<alias>:9100/<app>` (`sonarr`, `radarr`, `lidarr`, `readarr`, `whisparr_v2`, `whisparr_v3`) and accepts any API key. Each mock keeps its own command ledger, page log, tags, queue and faults; `POST /__reset__/<app>` clears one app, and a restart clears everything.
- The plain mock fails only where one of its own switches says so: `PUT /__tags__/<app>` makes `/tag` answer a status or an HTML page, and `PUT /__faults__/<app>` breaks single pages of the wanted lists. A failure on any other path, a 302, latency, a non-JSON queue status or another sort key needs `rv_faults` and its `/__rules__`. Neither completes a search or serves unmonitored records.
- Each searched id gets its own command, so a cycle with batch size N shows as the last N commands of `/__commands__/<app>`. The id field differs by app (`episodeIds`, `movieIds`, `albumIds`, `bookIds`).
- Two scenarios on one mock mix their command ledgers, so each scenario starts its own. Where one is shared anyway, attribute commands by client with `rv_cmds_by_client <mock> <since>`.
- `rv_mcall` goes through `docker exec`, so it works while the mock is disconnected from its network.
- A check on items a random cycle rarely reaches passes whether or not the feature works. Make the condition cover every item the pass can reach (tag every item with `rv_tag_all`), then prove the control: after `rv_tag_clear` the next Run now sends commands.
- The mock's seeded release dates rise with id, so a date-order check on a plain mock passes whether or not Houndarr sorts. Start the mock with `--shuffle-dates` for an order check, as engine does.
- The upgrade-coverage probe (`tests/mock_arr/probe_upgrade_coverage.py`) seeds its mock but not the engine's random order (`random.shuffle` in `engine/search_loop.py`), so its random-order figures vary run to run: 130 to 139 of 150 across runs on main. Judge Sonarr random by quick.md's floor (128 of 150), never against an earlier run's figure, and rerun it with `probe.sh upgrade`, which keeps each sample's log.

## Browser tools: which for what

- Claude in Chrome does the walk a person would do (dashboard cards, dialogs, Logs, Admin) and the console and network reads, without screenshots or GIFs. Take the `chrome` lock right before each walk and release it right after.
- playwright-cli makes the repeatable assertions and the visual record, with one named session per server.
- Python Playwright (the repo's `e2e` group) handles two tabs, toasts and dialog races, and anything timed or longer than about 25 s.

Every browser opens a server at `rv_bhost <label> <offset>`, its own host name: cookies ignore ports, so two servers on plain `localhost` log each other out.

Two builds of one version serve `/static/js/*.js?v=<version>` as good for ever, and until the bump the release and the previous tag share a version. So give each image of an A/B its own port or a browser that was never open there, or the second one runs with the first one's scripts.

After a click that submits a page, wait for the next page before the next step: playwright-cli returns before it is there, and a `navigate` right after a sign-in click ends the sign-in.

## Claude in Chrome

- Load the Chrome skill the session lists first, then every tool in one ToolSearch call: `select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__tabs_close_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__find,mcp__claude-in-chrome__form_input,mcp__claude-in-chrome__javascript_tool,mcp__claude-in-chrome__read_console_messages,mcp__claude-in-chrome__read_network_requests`. Call `tabs_context_mcp` first and work only in tabs you open with `tabs_create_mcp`.
- This is the user's real Chrome. Never use plain `localhost`: Houndarr sets `houndarr_session` and `houndarr_csrf` with path `/` and no domain, so a login there replaces the user's own session on any `localhost` port, such as 8877. Never type real credentials. Log out in the app before closing a tab, since the session cookie stays in the user's Chrome.
- Never trigger a native `alert`, `confirm` or `prompt`: it freezes the extension until the user dismisses it. Three buttons carry `hx-confirm`: Delete instance, and Regenerate and Revoke API key. On the Settings page `settings.js` swaps htmx's native `confirm()` for the in-page `#confirm-dialog`; before clicking one of those buttons, check with `javascript_tool` that `document.getElementById('confirm-dialog')` exists, or drive the click with playwright-cli, which can `dialog-accept`. The confirm panel animates in over 220 ms, so wait before clicking `#confirm-go`. All of the app's dialogs are native `<dialog>` elements; the extension keeps working while one is open, and the page behind it is inert.
- Work without screenshots and GIFs, which failed with `Detached while handling command.` when last tried; playwright-cli carries the visual record. A `javascript_tool` call right after a click that navigates can fail the same way, so wait for the new page first.
- `browser_batch` runs 30 steps in one call and stops at the first failing one. It refuses to act on a page after a `navigate` in the same batch, so send the `navigate` on its own.
- `get_page_text` returns only the first `<article>`; read every card with `javascript_tool`.
- A result that holds a query string or a property named like a key comes back as `[BLOCKED: ...]`. Return neutral names and booleans, and split query strings yourself.
- Console and network reads record only from their first call, so make one before the actions you want to see.
- `createIfEmpty` opens an empty tab in a new group, and closing that tab while it was selected dropped the group and stranded the agent's own tab. Open your own tab before closing anything.
- A password manager's overlay made a click by ref fail with `Cannot access a chrome-extension:// URL of different extension`; a `javascript_tool` `.click()` worked. Another extension's autofill throws `NotFoundError ... insertBefore` into the page console, so filter console reads by source.
- `form_input` sets a field in one input event while `computer` typing sends one per key, and the instance dialog reacts differently to the two; type where key handling is what the check is about.
- If the extension is not connected, a site permission prompt appears, or two or three attempts fail, stop and return NEEDS_USER.

## playwright-cli

- It writes `.playwright-cli/` into the current folder, and the prefix leaves the shell in `RV_WT`, so run it from the agent's scratch folder with a session name of its own:

  ```bash
  cd "$RV_PW" && playwright-cli -s="$RV_SESSION-<label>" open "$(rv_bhost <label> <offset>)"
  ```

- `playwright-cli list` shows other agents' sessions. A helper script that opens a session closes it before it exits, and a second `close` prints `is not open`. Close each session you opened yourself, by name and from `$RV_PW`: `(cd "$RV_PW" && playwright-cli -s="$RV_SESSION-<label>" close)`; never `close-all`.
- `run-code --filename=<file>` takes one `async page => { ... }` expression, and playwright-cli wraps the file in parentheses before it evaluates it. So the caller passes parameters by prepending one line, `P = <JSON from jq>,` (an assignment and a comma; a `const` line is a syntax error inside the parentheses), built with `jq`, never with `sed`:

  ```bash
  { jq -rn --arg sel '<selector>' '"P = " + ({selector: $sel} | tojson) + ","'; cat "$RV_BIN/<file>.js"; } > "$RV_PW/<file>.js"
  ```

- Keep each `run-code` under about 25 s and add no `page.on` listener. `--raw` prints a returned string JSON-quoted and a returned object as plain JSON; read either with `jq 'if type == "string" then fromjson else . end'`.
- `screenshot` captures the viewport only. For a full page use `run-code` with `page.screenshot({ path: '<abs>', fullPage: true })`, and for one card `page.locator('article', { hasText: '<text>' }).first().screenshot({ path: '<abs>' })`, with absolute paths under `$RV_ART/shots/`.
- Compare labels styled in uppercase through `textContent`; `innerText` returns the transformed text.
- The snapshot YAML missed an open modal's content; read `document.querySelectorAll('dialog')` through `run-code` and `page.evaluate` (`eval` is refused in an isolated session).
- `requests --static` and `console` start their lists again at each full load, while the request numbers go on. Read both before navigating, or a list leaves out what came before.
- A `run-code` whose `waitForResponse` timed out left its click running in the background, and its fallback later logged the session out. Give the click its own timeout, shorter than the response wait.
- A toast fades in over 240 ms (`toast-in` in `static/css/app.css`); screenshot it at least 300 ms after `#toast` turns visible.

## Python Playwright

- Run scripts from `RV_WT` with the locked e2e group: `uv run --frozen --group e2e python "$RV_BIN/<script>.py" <args>`. Headless Chromium ran from the existing cache with no download. The `run.env` keys reach the script because `rv.sh` loads them with `set -a`.
- Call `wait_for_load_state('networkidle')` before inspecting. The webapp-testing skill's `with_server.py` is for native servers; the containers are already running, so run the scripts directly.
- Polling the database through `docker exec` takes about 0.1 s a query, fast enough to act about a second after a cycle's first searched row.
- Full-page screenshots draw the fixed nav bar over the content. PIL is not in the e2e group; crop with macOS `sips --cropToHeightWidth`.

- The browser suite can't see what a page does after Back: Playwright switches the page cache off, and its WebKit has none. `page-cache.py` switches it back on in Chromium and Firefox and uses the real Safari. Playwright loses hold of a page that came back, so the page has to act by itself.
- Run now is disabled while an instance fails, so a check that presses it needs a reachable mock.

## Phone

The phone scripts already handle these; know them before a check of your own.

- A first fix for a message off screen passed in three test browsers and failed on an iPhone, because none of them has an on-screen keyboard. A scripted click raises no keyboard either, and safaridriver's taps land too high by the page's scroll distance. Use real taps through AXe.
- `axe type` counts as a hardware keyboard, and iOS then hides its own until the two `com.apple.keyboard.preferences` values are 0 again and the phone has restarted. Tap the keys instead. An immediate restart loses the values: wait about 4 s.
- iOS offers to save passwords ("Not Now"): once in place of the keyboard, at any password field, and iOS 18 again after a sign-in, on top of the page.
- The scripts refuse a second image on one phone, since Safari keeps the first one's page scripts. In a check of your own, give each build a new phone or its own port.
- Safari counts positions from the corner of the page's visible part, also with the keyboard up and the page zoomed. The page stays at zoom 1 when a field is tapped, since every field is at least 16 px on a touch screen; 1.14.0 read 1.04.
- A page's `innerWidth` stays 375 when its content runs past the screen. `scrollWidth` shows it (`wider` in `phone-proxy.py`'s reports).
- A finger that scrolls makes Safari's address bar small and the page 40 to 80 points taller, which can hide a bug; a page scrolled by a script keeps the full bar. Judge a dialog in both states.
- Safari keeps a strip along the screen's edges for its own swipe back. Swipe at least 30 points in, as `phone.py` does.
- On iOS 18 a swipe of 200 points inside a dialog runs on past a low window: search there with 100. Its sign-in page can raise the keyboard by itself, so take the measuring tap on `/rv/go`, never there.
- AXe turns a phone once per start (`axe rotate left` can report a failure the page did follow). After that its taps and the keys count from the upright phone's corner, and the bar above the keys from the turned one's. Turned through the Simulator app's menu, AXe loses track as well.
- A new phone takes the Mac's load to 90 to 390 (16 cores), and three at once took it to 700. It needs 1.5 to 3.5 minutes to calm down, longer than the boot. Boot one at a time, wait until the load is below 45, and run nothing that measures time beside it.
- The simulator shares the Mac's network, so the phone reaches Houndarr at `http://127.0.0.1:<port>`, as curl does.

## Helm, kind and Trivy

- `helm` must be on PATH, or `test_chart_passes_strict_lint` skips, and a skip is no pass. Helm 4 accepts `helm install --dry-run=client` with no kube context, so the chart's NOTES render offline.
- `yq` prints `[]` for documents that do not match, so prove absence with a count: `yq ea '[select(.kind == "Ingress")] | length'`.
- kind's default node image, about 1 GB, may already be local without a tag. Compare `strings "$(command -v kind)" | grep -o 'kindest/node:v[0-9.]*@sha256:[0-9a-f]*' | head -1` with `docker images --digests | grep kindest` before asking the user about a pull; with the image local, `kind create cluster` took 7 s.
- Only one kind cluster at a time fits in the 128 inotify instances of Docker's VM. In a second one kube-proxy stops, which looks like a broken network; `k8s-cluster.sh up` refuses to start it.
- `k8s-cluster.sh` gives each cluster a kubeconfig file of its own under `$RV_TMP` and needs that file to take the cluster down, so run its `down` before cleanup removes `tmp/`. A `kind` or `kubectl` call of your own needs `--kubeconfig` too: without it, it works on the user's `~/.kube/config`.
- Trivy downloads a new vulnerability database on the first scan once the local one is past its NextUpdate, and the whole scan takes about 10 s. Use CI's flags, and two that read the local image and keep the saved output short: `trivy image --image-src docker --no-progress --severity CRITICAL,HIGH --ignore-unfixed --exit-code 1 "$RV_IMAGE"`. A scan of the previous image right after it, with `--skip-db-update`, uses the same database.

## Debug-level logs

- At `HOUNDARR_LOG_LEVEL=debug` the container log can repeat the values Houndarr writes to its database. Treat every debug-level log as sensitive: count its lines with `grep -c` straight from `docker logs <c> 2>&1` (`debug-values-count.sh` prints counts only), and never print, save or attach one. `rv_logs` refuses a container at debug level.
- They grow fast, to about 19,000 lines in half an hour of cycles. Read them only through counts; a `tail` prints lines too.
- Run any container that talks to a real *arr at the default level.

## Security smoke script

- `scripts/security_smoke_test.sh` adds a disabled instance named `security-smoke-test` to the container it checks and removes it at the end. After a run that was killed, remove that instance before reading any row count.
- Each run trips the per-IP login limit of the server it targets for 60 s. Wait 60 s between two runs against one server and before the next login there.

## GitHub writes

- The push guard (hook 4) treats any Bash command that has `git` and later `push` in it as a push, and refuses it unless the whole command is one plain `git push` line, so an issue body or commit message that mentions both is refused. Write the text to a file with the Write tool and pass the file: `gh issue create -R av1155/houndarr --title "<title>" --label "type: <type>" --label "priority: <priority>" --body-file <file>`.
