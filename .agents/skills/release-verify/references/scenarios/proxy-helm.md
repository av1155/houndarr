# URL base behind a proxy, smoke scripts and Helm

| Field | Value |
|---|---|
| Id | `proxy-helm` |
| Runs | every full run. Step 10 (kind) only when `select.sh "$RV_RANGE"` prints `kind` on its `FULL:` line (a `charts/` change) and the user said yes to kind and its node image |
| Inputs from other scenarios | G0's `chart-check.sh` result, cited in step 9; nothing else. It also needs setup's image `RV_IMAGE`, the Traefik image `RV_TRAEFIK_IMAGE` already local, `RV_TARGET_VERSION` in `run.env` (step 9), and every fixture build finished, since `fixture-build.sh` also uses offset 3 |
| Port offsets | 3 pass container, direct (curl only); 4 strip container, direct (curl only); 18 Traefik pass-through entrypoint (browser host `pass`, `$(rv_bhost pass 18)`); 19 Traefik strip entrypoint (browser host `strip`, `$(rv_bhost strip 19)`); 0 kind port-forward (curl only, step 10). A W-verify repro uses offset 1 or 2 while this scenario runs, and offset 3 or 4 only after step 8 freed them |
| Network and mocks | `$(rv_n px-net)` on a free /24 picked in step 1, dynamic addresses in its upper half and Traefik fixed at `.10`; one mock, `$(rv_n px-mock)` (`--items 200 --seed 42`) under the alias `px-mock`; compose project `$(rv_n px)` with `$(rv_n px-traefik)`, `$(rv_n px-pass)` and `$(rv_n px-strip)`; kind cluster `$(rv_n kind)`, whose node container `$(rv_n kind)-control-plane` sits on kind's shared `kind` network |
| Volumes and fixtures | `$(rv_n px-pass)` and `$(rv_n px-strip)`, new and empty; no fixture |
| Locks | `smoke-script` around each smoke run in step 3; `chrome` around the Chrome pass in step 7, taken right before it and released right after |
| Time | about 40 minutes: two 60 s rate-limit waits, the history walks about 3, the two browser walks about 15, Helm 2; kind adds about 2 when its node image is local. 1.14.0 run: 34 minutes, kind about 1 (cluster create 7 s) |
| Stop conditions | a Houndarr container under the base that exits, restarts or never logs its startup line; a `[FAIL]` from either smoke script on a direct port, or through Traefik when a direct-port rerun repeats it (CI's required Security smoke test runs the same scripts); login or the dashboard unusable through either entrypoint (the `login`, `base-in-page` or `after-logout` rows of `proxy-variant.sh` FAIL), or a `Location` that carries a scheme, a host or a path outside the base; the widget key in any output, log or saved file under `$RV_ART`; the admin password in a Houndarr or Traefik log or another file this scenario saved (step 8: `RV_PASS` is a test value that other scenarios may quote in their evidence); in kind, a pod that never turns ready with the base set |
| Bullet rows | bullets about the URL base (`HOUNDARR_URL_BASE`) and reverse proxies; trusted proxies and client IPs; login, logout, sessions, CSRF and rate limits behind a proxy; redirects and the HTMX shell (nav, Back and Forward, page titles); static assets and the CSS bundle, colours included; the widget API and its key; the Helm chart (values, renders, NOTES, probes, Ingress, packaging); the smoke scripts. A bullet that behaves differently at the root and under a prefix belongs here for its prefixed case even when another scenario owns the root case |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh proxy-helm || exit 1;`, which every Bash call needs, and from step 1's second block on also `set -a; . "$RV_TMP/proxy-helm.env"; set +a;`, which loads this scenario's variables (the compose file reads them from the environment). Waits are capped loops, since a bare foreground `sleep` can be refused.

## 1. Preconditions and the scenario's variables

```bash
for o in 0 3 4 18 19; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
[ -n "$RV_TRAEFIK_IMAGE" ] || echo "RV_TRAEFIK_IMAGE is blank in run.env"
[ -n "$RV_TARGET_VERSION" ] || echo "RV_TARGET_VERSION is blank in run.env"
docker image inspect -f '{{.Id}}' "$RV_IMAGE" "$RV_TRAEFIK_IMAGE"
for t in helm yq jq playwright-cli; do command -v "$t" > /dev/null || echo "missing $t"; done
case "$RV_LAN_IP" in 10.213.*) echo "the LAN uses 10.213.x: pick another private range below" ;; esac
net="$(rv_n px-net)"
o=$((RV_PORT_BASE / 20 % 200 + 20))
for i in 0 1 2 3 4 5; do
  rv_net "$net" --subnet "10.213.$((o + i)).0/24" --ip-range "10.213.$((o + i)).128/25" && break
done
sub="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$net")" || exit 1
printf '%s\n' "RV_PX_PROJECT=$(rv_n px)" "RV_PX_NET=$net" "RV_PX_SUBNET=$sub" \
  "RV_PX_TRAEFIK_IP=${sub%.0/24}.10" "RV_PX_BASE=/houndarr" \
  "RV_PX_PASS_VOL=$(rv_n px-pass)" "RV_PX_STRIP_VOL=$(rv_n px-strip)" \
  "RV_PX_PASS_PORT=$(rv_port 3)" "RV_PX_STRIP_PORT=$(rv_port 4)" \
  "RV_PX_EP_PASS_PORT=$(rv_port 18)" "RV_PX_EP_STRIP_PORT=$(rv_port 19)" > "$RV_TMP/proxy-helm.env"
cat "$RV_TMP/proxy-helm.env"
```

Expect: `lsof` prints nothing; neither parameter is blank; both image ids print and every tool is present. A blank `RV_TARGET_VERSION` or `RV_TRAEFIK_IMAGE` is NEEDS_USER: the main session sets it in `run.env`. A missing Traefik image is NEEDS_USER with `RV_TRAEFIK_IMAGE`'s value (`traefik:v3.6` in the 1.14.0 run), since a pull needs the user's yes. `docker network create` refuses a subnet that overlaps another network, and the loop then tries the next /24; the env file names a /24 and a Traefik address ending in `.10`, outside the dynamic range, so no container can take it first. `/houndarr` is the base the docs use; it is set here once and every later command reads `RV_PX_BASE`.

Then, with the env file loaded:

```bash
rv_vol "$RV_PX_PASS_VOL" || exit 1
rv_vol "$RV_PX_STRIP_VOL" || exit 1
rv_mock "$(rv_n px-mock)" "$RV_PX_NET" px-mock --items 200 --seed 42 > /dev/null || exit 1
for c in px-traefik px-pass px-strip; do rv_track container "$(rv_n "$c")"; done
```

Expect: no error. The three compose containers are recorded so that `rv_cleanup` finds them if `docker compose down` never runs.

## 2. Start the stack and read the boot

```bash
docker compose -p "$RV_PX_PROJECT" -f "$RV_BIN/proxy-compose.yml" up -d
rv_wait "$(rv_n px-pass)" 'Application startup complete' 120
rv_wait "$(rv_n px-strip)" 'Application startup complete' 120
for c in px-pass px-strip; do
  n="$(rv_n "$c")"
  echo "$c: base x$(rv_count "$n" "URL base: $RV_PX_BASE") bad-proxy x$(rv_count "$n" 'HOUNDARR_TRUSTED_PROXIES contains an invalid') errors x$(docker logs "$n" 2>&1 | grep -cE '^(ERROR|CRITICAL):|Traceback') started x$(rv_count "$n" 'Application startup complete')"
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$n" | grep -F HOUNDARR_TRUSTED_PROXIES
done
t="$(rv_n px-traefik)"
echo "traefik at $(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$t"), want $RV_PX_TRAEFIK_IP"
echo "traefik: version x$(rv_count "$t" 'Traefik version') errors x$(docker logs "$t" 2>&1 | grep -ciE ' ERR |level=error')"
```

Expect: both waits end with uvicorn's `Application startup complete` (about 15 s in the 1.14.0 run). In each Houndarr log, `"URL base: "` followed by the base once, 0 `"HOUNDARR_TRUSTED_PROXIES contains an invalid"` lines and 0 `ERROR:`, `CRITICAL:` or `Traceback` lines, beside the startup line as the positive control; a container with no instances logs its no-instance lines at WARNING level, which is expected. Each container's env holds `HOUNDARR_TRUSTED_PROXIES=<RV_PX_TRAEFIK_IP>/32`. Traefik sits at `RV_PX_TRAEFIK_IP`, logged its version line (control) and 0 error lines; its docker provider sees only containers labelled `rv.proxy=<RV_PX_PROJECT>`, so another session's labels cannot add routers here.

## 3. Smoke scripts

Both scripts run against a container that is not set up yet: the URL-base smoke creates the admin account with `RV_PASS`. `scripts/security_smoke_test.sh` keeps its state in fixed `/tmp/houndarr_smoke_*` files, so it runs only under the `smoke-script` lock with no peer running it, and each run fills the login bucket of the container it tests for 60 s. Run them in the order the 1.14.0 run found working: strip, a 60 s wait, pass, a 60 s wait.

Take the lock and look for a peer in a call of its own. The bracket keeps `pgrep` from matching this shell's own command line, which would also hold the script's name if the run were in the same call:

```bash
rv_lock smoke-script 9 && pgrep -fl 'security_smoke_tes[t]'
```

Expect: `rv_lock: took smoke-script`, and `pgrep` prints nothing. If it prints a process, `rv_unlock smoke-script`, wait and retry; after 30 minutes return NEEDS_USER.

```bash
bash "$RV_WT/scripts/url_base_smoke_test.sh" "$(rv_url 3)" "$RV_PX_BASE" "$(rv_n px-pass)" "$RV_PASS" > "$RV_ART/logs/px-urlbase-pass.log" 2>&1; echo "url-base pass: exit $?"
bash "$RV_WT/scripts/url_base_smoke_test.sh" "$(rv_url 4)" "$RV_PX_BASE" "$(rv_n px-strip)" "$RV_PASS" > "$RV_ART/logs/px-urlbase-strip.log" 2>&1; echo "url-base strip: exit $?"
HOUNDARR_CONTAINER="$(rv_n px-strip)" bash "$RV_WT/scripts/security_smoke_test.sh" "$(rv_url 19)$RV_PX_BASE" "$RV_PASS" > "$RV_ART/logs/px-security-strip.log" 2>&1; echo "security strip: exit $?"
rv_unlock smoke-script
date -u +%s > "$RV_TMP/px-smoke-end"
for f in px-urlbase-pass px-urlbase-strip px-security-strip; do echo "$f: PASS x$(grep -cF '[PASS]' "$RV_ART/logs/$f.log") FAIL x$(grep -cF '[FAIL]' "$RV_ART/logs/$f.log") WARN x$(grep -cF '[WARN]' "$RV_ART/logs/$f.log") | $(grep -E 'URL-base check|Security smoke test:' "$RV_ART/logs/$f.log" | tail -1)"; done
```

Then the wait, the lock and the pass run:

```bash
end=$(($(cat "$RV_TMP/px-smoke-end") + 61)); while [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
rv_lock smoke-script 9 && pgrep -fl 'security_smoke_tes[t]'
```

```bash
HOUNDARR_CONTAINER="$(rv_n px-pass)" bash "$RV_WT/scripts/security_smoke_test.sh" "$(rv_url 18)$RV_PX_BASE" "$RV_PASS" > "$RV_ART/logs/px-security-pass.log" 2>&1; echo "security pass: exit $?"
rv_unlock smoke-script
date -u +%s > "$RV_TMP/px-smoke-end"
echo "px-security-pass: PASS x$(grep -cF '[PASS]' "$RV_ART/logs/px-security-pass.log") FAIL x$(grep -cF '[FAIL]' "$RV_ART/logs/px-security-pass.log") WARN x$(grep -cF '[WARN]' "$RV_ART/logs/px-security-pass.log") | $(grep -F 'Security smoke test:' "$RV_ART/logs/px-security-pass.log" | tail -1)"
```

Expect: each URL-base log ends with `All URL-base checks passed`, exit 0, 0 `[FAIL]` beside a positive `[PASS]` count. Each security log's summary reads `Security smoke test: <n> passed, 0 failed, <m> warnings` with exit 0; read every `[WARN]` line and record why it holds here. The URL-base smoke runs on the direct ports because it also checks unprefixed paths that Traefik does not route; the security smoke runs through Traefik, since CI already runs it on a direct port under a base. A failure seen only through Traefik points at the proxy setup first: after 60 s, rerun that one on the direct port (`$(rv_url 4)$RV_PX_BASE` for strip, offset 3 for pass) under the lock, and call it a Houndarr defect only if the direct run fails too. The passwords never reach a log: neither script echoes its password argument, and `rv_rec` is not used here because it would save the command line.

## 4. Per-variant checks

Wait until 60 s after the pass smoke, then run both variants:

```bash
end=$(($(cat "$RV_TMP/px-smoke-end") + 61)); while [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
rv_rec px-variant-strip env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/proxy-variant.sh" strip 19 4
rv_rec px-variant-pass env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/proxy-variant.sh" pass 18 3
stat -f '%Lp %N' "$RV_TMP"/px-key-*.hdr
```

`env` passes the agent id through `rv_rec`, so the script's jars and body file are this scenario's.

Expect: both end with `proxy-<label>: PASS`, and both key files are mode `600`. Read from the code at the commit under test:

- Outside the base, `/api/health`, `<base>-other`, `<base>x/api/health` and `/` give 404: no Traefik router matches, so Houndarr never sees them.
- `<base>` and `<base>/` give 302 to `<base>/login` before login; `<base>/api/health` 200; `<base>/api/v1/widget` 401 without a key (`auth/middleware.py`); `<base>/static/css/app.built.css` 200.
- Every `Location` is exactly the base-prefixed path with no scheme or host: `base_path.py` keeps redirects path-only. Login 303 to `<base>/`, `<base>/settings/` 307 to `<base>/settings`, logout 303 to `<base>/login`, and after logout `<base>/` is 302 to `<base>/login` again.
- The dashboard holds `basePath: "<base>"` (`base.html`, from `"basePath: "`) and the prefixed CSS link; the bundle served under the base defines `"text-green-400"` and `"text-red-400"`, the two colours the Test Connection status uses (`routes/settings/_helpers.py`).
- An `HX-Request` to `<base>/logs` returns the partial: no `<html`, with the Logs page key as the control. `X-Forwarded-Prefix: /evil` changes nothing (0 `/evil`, beside `basePath` as the control): Houndarr takes its prefix from `HOUNDARR_URL_BASE` only.
- The generated key reads the widget through the proxy with the `schema` value `routes/api/widget.py` sets, and on the direct port without the base; without the key the widget answers 401. The key is never printed: only its length is.

## 5. Trusted proxy scope

A client on the direct port connects from the network's gateway, which the `/32` leaves untrusted, so an `X-Forwarded-For` it sends must not choose its rate-limit bucket (`_client_ip` in `auth/rate_limit.py` reads the header only when the connecting address is in `HOUNDARR_TRUSTED_PROXIES`). The 1.14.0 run trusted the whole subnet, which also trusted the direct port.

```bash
d="$(rv_url 3)$RV_PX_BASE"
for i in 1 2 3 4 5; do
  printf 'X-Forwarded-For 203.0.113.%s: ' "$i"
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "X-Forwarded-For: 203.0.113.$i" "$d/login" \
    --data-urlencode username=admin --data-urlencode password=rv-not-the-password
done
printf 'no header: '
curl -s -o "$RV_BODY" -w '%{http_code}\n' -X POST "$d/login" --data-urlencode username=admin --data-urlencode password=rv-not-the-password
echo "refusal text x$(grep -cF 'Too many attempts. Please wait a moment.' "$RV_BODY")"
date -u +%s > "$RV_TMP/px-bucket-pass"
```

Expect: 401 five times (`"Invalid credentials."`; this is also the control that the bucket started empty), then 429 with `"Too many attempts. Please wait a moment."` once: all six attempts landed in one bucket. Six 401s mean a direct-port client picks its own bucket by header; check step 2's env line first, then record a FAIL. For the next 60 s the pass container refuses logins from this host, through Traefik as well, since Traefik forwards the same gateway address; step 6 runs strip first for that reason.

## 6. Back, Forward and the Logs head poll

```bash
uv run --frozen --group e2e python "$RV_BIN/history-shell.py" "$(rv_bhost strip 19)$RV_PX_BASE" strip
```

```bash
end=$(($(cat "$RV_TMP/px-bucket-pass") + 61)); while [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
uv run --frozen --group e2e python "$RV_BIN/history-shell.py" "$(rv_bhost pass 18)$RV_PX_BASE" pass
gh issue view 957 -R av1155/houndarr --json state -q .state
```

If Playwright's Chromium is missing, `uv run --frozen --group e2e playwright install chromium` fetches it, as `browser-suite.sh` does. About 90 s per run.

Expect `history-<label>: PASS`: after login, after each nav to Dashboard, Logs and Settings, after Back, Back, Forward, Forward, Back and after a reload of Logs, the page has `header nav`, `button.nav-logout` and `#app-content`, the path is the one history should restore, the content's page key matches it, and the title equals the content's `data-page-title` (for Logs, `"Logs | Houndarr"`); and while Settings shows, after Logs was left through the nav, no `<base>/api/logs/head` request goes out (the wait is 40 s, above that poll's 30 s period). When a step fails the way #957 describes, and `gh issue view` prints `OPEN`, record the row KNOWN #957; the open issue holds the bump, so the verdict is NO-GO while it stays open, and the row becomes FAIL once the issue is closed. Its shapes: Logs restored by Back or Forward without the header, nav and Log out and with the previous page's title (its restore request answered with a fragment, `body_has_html_tag` false in the JSON), and the head poll still running on Settings. Any other lost shell, a wrong path after a history step, or a reload of Logs without the full page is a finding at any time. Exit 3 (`INCONCLUSIVE`, login refused) usually means the 60 s rate-limit window had not passed; wait and rerun.

## 7. Browser walk per variant

Strip first with playwright-cli, then one Chrome pass on the pass entrypoint, then pass with playwright-cli. Every playwright-cli call runs from `$RV_PW` (it writes `.playwright-cli/` into the current folder) in the session `$RV_SESSION-<label>`; drive the page with `snapshot` and clicks by ref, or a short `run-code`. `requests` and `console` restart at each full page load, so read them before any navigation that reloads the page.

```bash
cd "$RV_PW" && playwright-cli -s="$RV_SESSION-strip" open "$(rv_bhost strip 19)$RV_PX_BASE/"
cd "$RV_PW" && playwright-cli -s="$RV_SESSION-strip" snapshot
```

Walk, for each variant:

1. Log in as `admin` with `RV_PASS`.
2. Settings, Add instance: Sonarr at `http://px-mock:9100/sonarr`, API key `rv-sonarr-key`, Test Connection. Read the status at once, before touching any field (an edit after a passing test turns it into the red `Connection details changed` notice):

   ```bash
   cd "$RV_PW" && playwright-cli -s="$RV_SESSION-strip" --raw run-code "async page => page.evaluate(() => { const probe = c => { const s = document.createElement('span'); s.className = c; document.body.append(s); const v = getComputedStyle(s).color; s.remove(); return v; }; const st = document.querySelector('#instance-connection-status span'); return { text: st ? st.textContent.trim() : null, cls: st ? st.className : null, color: st ? getComputedStyle(st).color : null, green: probe('text-green-400'), red: probe('text-red-400'), plain: probe('') }; })"
   ```

   Expect: `text` starts with `"Connected to "`, `cls` holds `text-green-400`, `color` equals `green`, and `green` differs from `red` and from `plain`: the stylesheet served under the base applies the class. Save the instance.
3. Dashboard: Run now on the Sonarr card. Expect the POST to `<base>/api/instances/<id>/run-now` answered 202 (`requests`). Read the card:

   ```bash
   RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/page-read.sh" strip-read "$(rv_bhost strip 19)$RV_PX_BASE" / cards
   ```

   Expect one card for Sonarr, `shell` all true, `pageKey` `dashboard`, every link `href` starting with the base. `page-read.sh` logs in on its own session, `$RV_SESSION-strip-read`, and closes it before it exits.
4. Nav pills Dashboard, Logs, Settings. Expect `#app-content` to swap without a full load and the page URL to read `<base>/logs`, then `<base>/settings`. Then read `requests --static` and `console error`:

   ```bash
   cd "$RV_PW" && playwright-cli -s="$RV_SESSION-strip" requests --static
   cd "$RV_PW" && playwright-cli -s="$RV_SESSION-strip" console error
   ```

   Expect every request path to start with the base and none to answer 404 or 5xx, with `static/js/app.js` among them answering 200 as the control that the page ran; no console errors.
5. Open `<base>/logs` with a filter (pick an action in the filter bar), then reload. Expect the filter's query to stay under the base and the reload to give the full page: `RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/page-read.sh" strip-read "$(rv_bhost strip 19)$RV_PX_BASE" '/logs?hide_system=false' headings` shows `shell` all true and `pageKey` `logs`.
6. Settings, Admin: click `#admin-toggle` before any Admin action. Open What's new (dismiss it with Got it), then Reset instances and Clear logs. `#confirm-dialog` is a div shown by removing its `hidden` class: wait for `!d.classList.contains('hidden')` before clicking `#confirm-go`, and give the click a timeout shorter than any response wait around it. Expect each action's flash, no 4xx or 5xx, every request under the base.
7. Settings, Account: change the password to `${RV_PASS}-2`, log out with `button.nav-logout` (a role lookup for Log out finds the hidden mobile button), and log in with the new password. Expect the logout to land on `<base>/login` and the login on `<base>/`.
8. Last, Admin factory reset with the phrase the dialog asks for and the current password. Expect the page to land on `<base>/setup`.

The `pass` walk runs the same items with `pass` in place of `strip`: session `$RV_SESSION-pass`, `$(rv_bhost pass 18)`, and `page-read.sh` label `pass-read`. After item 8 of each walk, close its session (`$RV_SESSION-pass` after the pass walk):

```bash
(cd "$RV_PW" && playwright-cli -s="$RV_SESSION-strip" close)
```

The Chrome pass, on `pass` only, between the two walks: `rv_lock chrome 9`, then in a tab you open on `$(rv_bhost pass 18)$RV_PX_BASE/`, make one `read_console_messages` and one `read_network_requests` call first (they record only from their first call), log in, click the Logs, Settings and Dashboard pills in that order, Back once (to Settings; Back onto Logs is step 6's case), and log out with `button.nav-logout`; close the tab and `rv_unlock chrome`. Expect the address bar (`tabs_context_mcp`) to show `<base>/logs`, then `<base>/settings`, the header and nav present after Back, and no console error. Take no screenshot or GIF (both failed with `Detached while handling command.` in the 1.14.0 run); read with `javascript_tool` and return booleans and plain names, since results holding a query string come back blocked. Trigger no native alert, confirm or prompt.

## 8. Stop the stack

```bash
docker compose -p "$RV_PX_PROJECT" -f "$RV_BIN/proxy-compose.yml" stop -t 30; echo "stop exit $?"
for c in px-pass px-strip px-traefik; do rv_logs "$(rv_n "$c")" "$c"; done
for f in px-pass px-strip; do echo "$f: shutdown x$(grep -cF 'Houndarr shutting down' "$RV_ART/logs/$f.log") errors x$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/$f.log")"; done
(umask 077; sed -n 's/^X-Api-Key: \(..*\)$/\1/p' "$RV_TMP"/px-key-*.hdr > "$RV_TMP/px-keys"; printf '%s\n%s\n' "$RV_PASS" "${RV_PASS}-2" > "$RV_TMP/px-pass")
echo "controls: keys x$(sed 's/^/x/' "$RV_TMP/px-keys" | grep -cF -f "$RV_TMP/px-keys"), passwords x$(sed 's/^/x/' "$RV_TMP/px-pass" | grep -cF -f "$RV_TMP/px-pass")"
for f in px-pass px-strip px-traefik; do echo "$f: keys x$(grep -cF -f "$RV_TMP/px-keys" "$RV_ART/logs/$f.log") passwords x$(grep -cF -f "$RV_TMP/px-pass" "$RV_ART/logs/$f.log")"; done
echo "files under RV_ART holding a key:"; grep -rlF -f "$RV_TMP/px-keys" "$RV_ART" | head -5
echo "this scenario's files holding a password:"
find "$RV_ART/logs" -type f \( -path "$RV_ART/logs/px-*" -o -name 'history-strip.json' -o -name 'history-pass.json' -o -name 'page-read-strip-read-*' -o -name 'page-read-pass-read-*' \) -exec grep -lF -f "$RV_TMP/px-pass" {} + | head -5
echo "control: widget requests in the Traefik access log x$(grep -cF "$RV_PX_BASE/api/v1/widget" "$RV_ART/logs/px-traefik.log"), logins x$(grep -cF "POST $RV_PX_BASE/login" "$RV_ART/logs/px-traefik.log")"
rm -f "$RV_TMP/px-keys" "$RV_TMP/px-pass" "$RV_TMP"/px-key-*.hdr
docker compose -p "$RV_PX_PROJECT" -f "$RV_BIN/proxy-compose.yml" down
for o in 3 4 18 19; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
```

Expect: the stop exits 0; each Houndarr log, saved after the stop so it holds the shutdown, has `"Houndarr shutting down"` at least once and 0 `Traceback` lines. Read every `ERROR:` or `CRITICAL:` line: one from a route, a redirect or the base path is a finding here; one from an instance cycle belongs to the engine scenarios. The controls read 2 and 2 (each pattern file holds two lines and matches itself). Neither key nor password appears in the three saved logs; no file under `$RV_ART` holds a key; and no file this scenario saved (`px-*` under `$RV_ART/logs`, the history JSON and the `page-read` JSON) holds a password: both lists print nothing, beside a positive count of widget and login requests in Traefik's access log. The password search stays inside this scenario's files because `RV_PASS` is a test value other scenarios may quote in their evidence. After `down` the four ports are free; the volumes, the mock and the network stay for `rv_cleanup`.

## 9. Helm renders and lint

```bash
h="$RV_ART/logs/px-helm"; mkdir -p "$h"
ver="$RV_TARGET_VERSION"
helm lint --strict "$RV_WT/charts/houndarr" --set env.urlBase="$RV_PX_BASE" --set ingress.enabled=true
helm template rv "$RV_WT/charts/houndarr" > "$h/default.yaml"
helm template rv "$RV_WT/charts/houndarr" --set env.urlBase="$RV_PX_BASE" --set ingress.enabled=true --set ingress.className=nginx > "$h/base.yaml"
helm template rv "$RV_WT/charts/houndarr" --set env.urlBase="${RV_PX_BASE#/}/" --set ingress.enabled=true > "$h/base-raw.yaml"
for f in default base base-raw; do
  echo "== $f"
  yq ea '[select(.kind == "StatefulSet") | .spec.template.spec.containers[0].env[] | select(.name == "HOUNDARR_URL_BASE") | .value]' "$h/$f.yaml"
  echo "ingress x$(yq ea '[select(.kind == "Ingress")] | length' "$h/$f.yaml")"
  yq ea '[select(.kind == "Ingress") | .spec.rules[0].http.paths[0] | [.path, .pathType]]' "$h/$f.yaml"
  yq ea '[select(.kind == "StatefulSet") | .spec.template.spec.containers[0] | [.startupProbe.httpGet.path, .livenessProbe.httpGet.path, .readinessProbe.httpGet.path, .image]]' "$h/$f.yaml"
done
echo "chart: repository $(yq '.image.repository' "$RV_WT/charts/houndarr/values.yaml") appVersion $(yq '.appVersion' "$RV_WT/charts/houndarr/Chart.yaml") port $(yq '.service.port' "$RV_WT/charts/houndarr/values.yaml") host $(yq '.ingress.host' "$RV_WT/charts/houndarr/values.yaml")"
helm package "$RV_WT/charts/houndarr" --version "$ver" --app-version "v$ver" -d "$h"
helm template rv "$h/houndarr-$ver.tgz" | yq 'select(.kind == "StatefulSet") | .spec.template.spec.containers[0].image'
helm install rv "$RV_WT/charts/houndarr" --dry-run=client --set env.urlBase="$RV_PX_BASE" --set ingress.enabled=true > "$h/notes.txt" 2>&1; echo "dry-run exit $?"
sed -n '/NOTES/,$p' "$h/notes.txt"
helm template rv "$RV_WT/charts/houndarr" --set-string env.urlBase=/api > "$h/reserved.yaml" 2>&1; echo "reserved base render exit $?"
yq ea '[select(.kind == "StatefulSet") | .spec.template.spec.containers[0].env[] | select(.name == "HOUNDARR_URL_BASE") | .value]' "$h/reserved.yaml" 2> /dev/null
gh issue view 956 -R av1155/houndarr --json state -q .state
```

`ver` is the version the bump will set, `RV_TARGET_VERSION` from `run.env` (step 1 checked it is not blank). Absence is proven with `yq ea '[select(...)] | length'`, since plain `yq` prints `[]` or nothing for documents that do not match.

Expect, from `charts/houndarr/` at the commit under test:

- Lint: `1 chart(s) linted, 0 chart(s) failed`. G0's `chart-check.sh` already ran `tests/test_helm_chart.py` with helm on PATH; cite its result instead of running it again.
- `default`: no `HOUNDARR_URL_BASE` and `ingress x0`. `base`: `/houndarr`, `ingress x1`, path `/houndarr` with `Prefix`. `base-raw`: the value as given (`houndarr/`, which Houndarr normalises at startup, `_parse_url_base` in `config.py`) and Ingress path `/houndarr` (the `houndarr.urlBase` helper in `templates/_helpers.tpl`).
- In every render, all three probes use `/api/health`: they reach the pod on unprefixed paths, which `base_path.py` still routes.
- The unpackaged chart's image is `<repository>:<appVersion>` from `Chart.yaml`, which the release rewrites; the package built with `.github/workflows/chart.yml`'s flags renders `<repository>:v<ver>`. The `.tgz` stays local; never push it.
- NOTES name `http://localhost:<port><base>/` and `http://<host><base>/` from `values.yaml`. Helm 4 runs `--dry-run=client` with no kube context; if a Helm version refuses it, the NOTES row is NOT RUN with that reason.
- The reserved base: the render must fail and name the reserved prefix. A render that exits 0 with `HOUNDARR_URL_BASE` `/api` is the shape #956 describes: while `gh issue view` prints `OPEN`, record the row KNOWN #956; the open issue holds the bump, so the verdict is NO-GO while it stays open, and the row becomes FAIL once the issue is closed. Such a pod would exit 1 at startup with the `"starts with"` configuration error (the quick tier's `exit-codes.sh` covers that exit).

## 10. kind (charts changed, with the user's yes)

Run it only when `select.sh "$RV_RANGE"` printed `kind` on its `FULL:` line. The main session asks the user before the scenario starts, naming the node image and whether it is local, and records the answer in the State block; without a yes, return NEEDS_USER with that question. Find the node image kind would use:

```bash
kind version
node="$(strings "$(command -v kind)" | grep -m1 -oE 'kindest/node:v[0-9.]+@sha256:[0-9a-f]{64}')"
echo "node image ${node:-not found}"
docker images --digests --format '{{.Repository}}:{{.Tag}} {{.Digest}} {{.ID}}' | grep -F "${node##*@}"
```

Expect: the node image prints, and the `docker images` line shows it local (in the 1.14.0 run it was local but untagged, so match by digest). If it is not local, creating the cluster pulls about 1 GB: that needs its own yes.

With the yes, create the cluster with its own kubeconfig file, so the user's `~/.kube/config` and its current context stay untouched. The node container is recorded first, so `rv_cleanup` finds it if the delete below never runs:

```bash
kc="$RV_TMP/kind-kubeconfig"; cl="$(rv_n kind)"
rv_track container "$cl-control-plane"
kind create cluster --name "$cl" --kubeconfig "$kc"
kind load docker-image "$RV_IMAGE" --name "$cl"
helm install rv "$RV_WT/charts/houndarr" --kubeconfig "$kc" --kube-context "kind-$cl" --set image.repository="${RV_IMAGE%:*}" --set image.tag="${RV_IMAGE##*:}" --set image.pullPolicy=Never --set env.urlBase="$RV_PX_BASE"
kubectl --kubeconfig "$kc" --context "kind-$cl" rollout status statefulset/rv-houndarr --timeout=300s
kubectl --kubeconfig "$kc" --context "kind-$cl" get pod rv-houndarr-0 -o jsonpath='{.status.containerStatuses[0].ready}'; echo
```

Record the cluster name and its kubeconfig path in the State block. Check offset 0 is free, then start the port-forward with `run_in_background`:

```bash
lsof -nP -iTCP:"$(rv_port 0)" -sTCP:LISTEN
```

```bash
kubectl --kubeconfig "$RV_TMP/kind-kubeconfig" --context "kind-$(rv_n kind)" port-forward svc/rv-houndarr-web "$(rv_port 0)":8877 > "$RV_ART/logs/px-kind-port-forward.log" 2>&1
```

```bash
pf="$(lsof -nP -iTCP:"$(rv_port 0)" -sTCP:LISTEN -t | head -1)"; echo "port-forward pid ${pf:-none}"
rv_hdr "$(rv_url 0)$RV_PX_BASE"
rv_hdr "$(rv_url 0)/api/health"
```

Record the PID in the State block. Then stop it and remove the cluster, each confirmed:

```bash
kill -INT <pid>
lsof -nP -iTCP:"$(rv_port 0)" -sTCP:LISTEN
kind delete cluster --name "$(rv_n kind)" --kubeconfig "$RV_TMP/kind-kubeconfig"
rm -f "$RV_TMP/kind-kubeconfig"
```

Expect: the rollout completes and the pod reports `true`: its probes pass on unprefixed paths while the base is set. Through the port-forward, `<base>` answers 302 to `<base>/setup` (a fresh database) and `/api/health` 200. After `kill -INT`, `lsof` prints nothing for offset 0, and the delete, given the same `--kubeconfig` the create used, removes `$(rv_n kind)-control-plane` (`rv_cleanup` then lists it as gone). Leave kind's `kind` network alone: other clusters on the machine share it.

## 11. Release-specific rows

For each `[Unreleased]` row the matrix assigns to `proxy-helm` that steps 2 to 10 do not already settle, add a check in the same shape: the behaviour through both entrypoints (and in kind when the chart changed), the expected value read from the code at the commit under test, a positive control beside any expected zero, and the evidence path. A Helm row adds its `helm template` render and `yq` reads to step 9; a header, redirect or cookie row adds a `rv_hdr` line per variant, run after step 4 and before step 8.

## Evidence to save

- `$RV_TMP/proxy-helm.env` content, pasted into the evidence file (it holds no secret).
- `$RV_ART/logs/px-urlbase-pass.log`, `px-urlbase-strip.log`, `px-security-strip.log`, `px-security-pass.log` (step 3).
- `rv_rec` files `px-variant-strip.txt` and `px-variant-pass.txt`, and `px-strip-app.built.css`, `px-pass-app.built.css` in `$RV_ART/logs/` (step 4).
- Step 5's six status codes and the refusal count, pasted verbatim.
- `$RV_ART/logs/history-strip.json`, `history-pass.json` and the `history-<label>-NN-<step>.png` screenshots in `$RV_ART/shots/` (step 6).
- Step 7: the Test Connection probe output per variant, the `page-read-*.json` files, the `requests --static` and `console error` output, and a playwright-cli screenshot of the dashboard, Logs and the setup page after the factory reset per variant.
- `$RV_ART/logs/px-pass.log`, `px-strip.log` and `px-traefik.log`, saved after the stop (step 8).
- `$RV_ART/logs/px-helm/`: the three renders, `notes.txt`, `reserved.yaml` and the packaged `.tgz` (step 9).
- Step 10's outputs and `$RV_ART/logs/px-kind-port-forward.log`, when kind ran.

## Known limits

- Traefik over plain HTTP only. TLS, `HOUNDARR_SECURE_COOKIES` over HTTPS, the docs' Nginx and Caddy snippets and a real SSO provider for proxy auth are not exercised; closing that needs compose variants with Caddy and Nginx behind a local CA and an SSO container.
- Step 5 shows that a direct-port client cannot choose its bucket. Through Traefik every request reaches Houndarr with the same gateway address in `X-Forwarded-For`, so separate client addresses behind the proxy are not modelled.
- Helm 4 runs locally while `.github/workflows/chart.yml` packages with the Helm 3 version it pins; a difference between the two shows only in the release's chart job.
- kind runs only when `charts/` changes. Its default node image tracks the kind binary on this machine, which may differ from the cluster versions users run.
- One browser engine for the walks (headless Chromium through playwright-cli and `history-shell.py`; Chrome for one pass without screenshots). `history-shell.py --engine firefox|webkit` runs the history walk in the other engines when a bullet calls for it; an engine that cannot resolve the `*.localhost` host label is INCONCLUSIVE for that engine.
- amd64 and multi-arch images are not built here; the bump PR's `docker.yml` builds them.
