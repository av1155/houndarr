# URL base behind a proxy, smoke scripts and hostile requests

| Field | Value |
|---|---|
| Id | `proxy-helm` |
| Runs | every full run |
| Inputs from other scenarios | none. It needs setup's image `RV_IMAGE`, the Traefik image `RV_TRAEFIK_IMAGE` and the control image `RP_OPEN_IMAGE` (`ghcr.io/av1155/houndarr:v1.14.0`), both local, and g0's browser stacks and every fixture build finished, since they use offsets 3 and 4 |
| Port offsets | 3 pass container, direct (curl only); 4 strip container, direct (curl only); 18 Traefik pass-through entrypoint (browser host `pass`, `$(rv_bhost pass 18)`); 19 Traefik strip entrypoint (browser host `strip`, `$(rv_bhost strip 19)`). Steps 7 and 8 publish none |
| Network and mocks | `$(rv_n px-net)` on a free /24 picked in step 1, dynamic addresses in its upper half and Traefik fixed at `.10`; one mock, `$(rv_n px-mock)` (`--items 200 --seed 42`) under the alias `px-mock`; compose project `$(rv_n px)` with `$(rv_n px-traefik)`, `$(rv_n px-pass)` and `$(rv_n px-strip)`; step 7's `$(rv_n px-near-new)` and three like it; step 8's `$(rv_n huge-new)` and two like it, without a network |
| Volumes and fixtures | `$(rv_n px-pass)` and `$(rv_n px-strip)`, new and empty; no fixture |
| Locks | none: every browser here is headless |
| Time | about 10 minutes: the smoke scripts and one 60 s wait for the sign-in limit, two history walks of 50 s, two browser walks of about 1.5, steps 7 and 8 about 1 together |
| Stop conditions | the exact image under test or `RV_TRAEFIK_IMAGE` is missing; a container exits or never logs `Application startup complete`; a smoke script reports `[FAIL]` for the image; a key or password in a log |
| Bullet rows | bullets about the URL base (`HOUNDARR_URL_BASE`); login, logout, sessions, CSRF and redirects under it; the HTMX shell (nav, Back and Forward, page titles); static assets and the CSS bundle, colours included; the widget API and its key; whom proxy sign-in believes; the size and shape of requests; the smoke scripts. A bullet that behaves differently at the root and under a prefix belongs here for its prefixed case even when another scenario owns the root case |

What the setup scenarios cover better is not here. [proxies.md](proxies.md) has the docs' own Nginx, Caddy, Traefik, Nginx Proxy Manager and SWAG examples over HTTPS, the sign-in limit per visitor, made-up `X-Forwarded-For` headers and `HOUNDARR_TRUSTED_PROXIES`. [sso.md](sso.md) has sign-in through real providers, names in every alphabet, settings that stop the start and forged log lines. [install-k8s.md](install-k8s.md) has the Helm chart and kind; the chart's renders are tested by `tests/test_helm_chart.py`, which g0 runs through `chart-check.sh`.

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh proxy-helm || exit 1;`, which every Bash call needs, and from step 1's second block on also `set -a; . "$RV_TMP/proxy-helm.env"; set +a;`, which loads this scenario's variables (the compose file reads them from the environment).

## 1. Preconditions and the scenario's variables

```bash
for o in 3 4 18 19; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
[ -n "$RV_TRAEFIK_IMAGE" ] || echo "RV_TRAEFIK_IMAGE is blank in run.env"
docker image inspect -f '{{.Id}}' "$RV_IMAGE" "$RV_TRAEFIK_IMAGE" "${RP_OPEN_IMAGE:-ghcr.io/av1155/houndarr:v1.14.0}"
for t in jq playwright-cli; do command -v "$t" > /dev/null || echo "missing $t"; done
case "$RV_LAN_IP" in 10.213.*) echo "the LAN uses 10.213.x: pick another private range below" ;; esac
net="$(rv_n px-net)"
o=$((RV_PORT_BASE / 20 % 200 + 20))
for i in 0 1 2 3 4 5; do
  rv_net "$net" --subnet "10.213.$((o + i)).0/24" --ip-range "10.213.$((o + i)).128/25" && break
done
sub="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$net")" || exit 1
printf '%s\n' "RV_PX_PROJECT=$(rv_n px)" "RV_PX_NET=$net" \
  "RV_PX_TRAEFIK_IP=${sub%.0/24}.10" "RV_PX_BASE=/houndarr" \
  "RV_PX_PASS_VOL=$(rv_n px-pass)" "RV_PX_STRIP_VOL=$(rv_n px-strip)" \
  "RV_PX_PASS_PORT=$(rv_port 3)" "RV_PX_STRIP_PORT=$(rv_port 4)" \
  "RV_PX_EP_PASS_PORT=$(rv_port 18)" "RV_PX_EP_STRIP_PORT=$(rv_port 19)" > "$RV_TMP/proxy-helm.env"
cat "$RV_TMP/proxy-helm.env"
```

Expect: `lsof` prints nothing, three image ids print and no tool is missing. A blank `RV_TRAEFIK_IMAGE` or an image that isn't local is NEEDS_USER with its name, since a pull needs the user's yes. `docker network create` refuses a subnet that overlaps another network, and the loop then tries the next /24. Traefik's address ends in `.10`, outside the dynamic range, so no container can take it first. `/houndarr` is the base the docs use; every later command reads `RV_PX_BASE`.

Then, with the env file loaded:

```bash
rv_vol "$RV_PX_PASS_VOL" || exit 1
rv_vol "$RV_PX_STRIP_VOL" || exit 1
rv_mock "$(rv_n px-mock)" "$RV_PX_NET" px-mock --items 200 --seed 42 > /dev/null || exit 1
for c in px-traefik px-pass px-strip; do rv_track container "$(rv_n "$c")"; done
```

Expect: no error. The three compose containers are recorded so that `rv_cleanup` finds them.

## 2. Start the stack and read the boot

```bash
docker compose -p "$RV_PX_PROJECT" -f "$RV_BIN/proxy-compose.yml" up -d
rv_wait "$(rv_n px-pass)" 'Application startup complete' 60
rv_wait "$(rv_n px-strip)" 'Application startup complete' 60
for c in px-pass px-strip; do
  n="$(rv_n "$c")"
  echo "$c: base x$(rv_count "$n" "URL base: $RV_PX_BASE") wrong entry x$(rv_count "$n" 'is not an IP address or subnet; skipping it') errors x$(docker logs "$n" 2>&1 | grep -cE '^(ERROR|CRITICAL):|Traceback') started x$(rv_count "$n" 'Application startup complete')"
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$n" | grep -F HOUNDARR_TRUSTED_PROXIES
done
t="$(rv_n px-traefik)"
echo "traefik at $(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$t"), want $RV_PX_TRAEFIK_IP"
```

Expect: both waits end with uvicorn's `Application startup complete` within a few seconds. Each Houndarr log has `"URL base: "` followed by the base once, 0 wrong entries (sso shows the line for a wrong one) and 0 `ERROR:`, `CRITICAL:` or `Traceback` lines, beside the startup line as the control. Each container's env holds `HOUNDARR_TRUSTED_PROXIES=<RV_PX_TRAEFIK_IP>/32`. Traefik's docker provider sees only containers labelled `rv.proxy=<RV_PX_PROJECT>`, so another session's labels cannot add routers here.

## 3. Smoke scripts

Both scripts run against a container that is not set up yet: the URL-base smoke creates the admin account with `RV_PASS`. `scripts/security_smoke_test.sh` fills the sign-in limit of the container it tests for 60 s. Each container has its own, so one wait after both runs is enough.

```bash
bash "$RV_WT/scripts/url_base_smoke_test.sh" "$(rv_url 3)" "$RV_PX_BASE" "$(rv_n px-pass)" "$RV_PASS" > "$RV_ART/logs/px-urlbase-pass.log" 2>&1; echo "url-base pass: exit $?"
bash "$RV_WT/scripts/url_base_smoke_test.sh" "$(rv_url 4)" "$RV_PX_BASE" "$(rv_n px-strip)" "$RV_PASS" > "$RV_ART/logs/px-urlbase-strip.log" 2>&1; echo "url-base strip: exit $?"
HOUNDARR_CONTAINER="$(rv_n px-strip)" bash "$RV_WT/scripts/security_smoke_test.sh" "$(rv_url 19)$RV_PX_BASE" "$RV_PASS" > "$RV_ART/logs/px-security-strip.log" 2>&1; echo "security strip: exit $?"
HOUNDARR_CONTAINER="$(rv_n px-pass)" bash "$RV_WT/scripts/security_smoke_test.sh" "$(rv_url 18)$RV_PX_BASE" "$RV_PASS" > "$RV_ART/logs/px-security-pass.log" 2>&1; echo "security pass: exit $?"
date -u +%s > "$RV_TMP/px-smoke-end"
for f in px-urlbase-pass px-urlbase-strip px-security-strip px-security-pass; do echo "$f: PASS x$(grep -cF '[PASS]' "$RV_ART/logs/$f.log") FAIL x$(grep -cF '[FAIL]' "$RV_ART/logs/$f.log") WARN x$(grep -cF '[WARN]' "$RV_ART/logs/$f.log") | $(grep -E 'URL-base check|Security smoke test:' "$RV_ART/logs/$f.log" | tail -1)"; done
```

Expect: each URL-base log ends with `All URL-base checks passed`, exit 0, 0 `[FAIL]` beside a positive `[PASS]` count. Each security log's summary reads `Security smoke test: <n> passed, 0 failed, <m> warnings` with exit 0; read every `[WARN]` line and record why it holds here. The URL-base smoke runs on the direct ports because it also checks unprefixed paths that Traefik does not route; the security smoke runs through Traefik, since CI already runs it on a direct port under a base. Traefik answers four of its five path traversal requests itself, so that claim rests on CI's run.

A failure seen only through Traefik points at the proxy setup first: after 60 s, rerun that one on the direct port (`$(rv_url 4)$RV_PX_BASE` for strip, offset 3 for pass), and call it a Houndarr defect only if the direct run fails too. The passwords never reach a log: neither script echoes its password argument, and `rv_rec` is not used here because it would save the command line.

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
- The dashboard holds `basePath: "<base>"` (`base.html`) and the prefixed CSS link; the bundle served under the base defines `"text-green-400"` and `"text-red-400"`, the two colours the Test Connection status uses (`routes/settings/_helpers.py`).
- An `HX-Request` to `<base>/logs` returns the partial: no `<html`, with the Logs page key as the control. Signed out, the same request gets 204 with `HX-Redirect` to `<base>/login`, and one that also restores a page after Back gets a 302 (`_redirect_page`).
- On the direct port, where Houndarr itself sees them, `//login` and `<base>//login` give the sign-in page, while `<base>/nologin`, which is no public page, redirects (control). `X-Forwarded-Prefix: /evil` changes nothing (0 `/evil`, beside `basePath` as the control): Houndarr takes its prefix from `HOUNDARR_URL_BASE` only.
- The generated key reads the widget through the proxy with the `schema` value `routes/api/widget.py` sets, and on the direct port without the base; without the key the widget answers 401. The key is never printed: only its length is.

## 5. Back, Forward and the Logs head poll

```bash
uv run --frozen --group e2e python "$RV_BIN/history-shell.py" "$(rv_bhost strip 19)$RV_PX_BASE" strip
uv run --frozen --group e2e python "$RV_BIN/history-shell.py" "$(rv_bhost pass 18)$RV_PX_BASE" pass
```

About 50 s each. A missing Playwright Chromium is NEEDS_USER, since it is a download.

Expect `history-<label>: PASS` twice: after login, after each nav to Dashboard, Logs and Settings, after Back, Back, Forward, Forward, Back and after a reload of Logs, the page has `header nav`, `button.nav-logout` and `#app-content`, the path is the one history should restore, the content's page key matches it, and the title equals the content's `data-page-title` (for Logs, `"Logs | Houndarr"`). While Settings shows, after Logs was left through the nav, no `<base>/api/logs/head` request goes out in 40 s, longer than that poll's 30 s period, beside at least one while Logs was shown. Exit 3 (`INCONCLUSIVE`, login refused) usually means the 60 s sign-in limit had not passed; wait and rerun.

## 6. Browser walk per variant

Start it with `run_in_background`; the two variants share the mock, so they run one after the other:

```bash
rm -f "$RV_TMP/px-walk.rc"
for v in strip pass; do RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/proxy-walk.sh" "$v"; done > "$RV_ART/logs/px-walk.txt" 2>&1
echo done > "$RV_TMP/px-walk.rc"
```

Then, once per call, until the file is there:

```bash
end=$(($(date -u +%s) + 150)); while [ "$(date -u +%s)" -lt "$end" ] && [ ! -f "$RV_TMP/px-walk.rc" ]; do sleep 5; done
grep -E '^(FAIL|proxy-walk-)' "$RV_ART/logs/px-walk.txt"
```

Expect: `proxy-walk-strip: PASS` and `proxy-walk-pass: PASS`, with no `FAIL` line. The script's header lists the steps. The ones no test runs under a base: the links on the card of an app that doesn't answer, edit, Disable, Enable and Delete, the saved copy of Settings that a change elsewhere has to drop (`static/js/app.js` compares the request's path with the base), and a click after signing out in another tab. INCONCLUSIVE names a step that broke off: look at `$RV_ART/shots/px-walk-<label>/stopped.png` and decide whether the page or the script is at fault. A rerun needs the volumes in the state before the walk, since each walk ends in a factory reset: `POST <base>/setup` with `rv_setup "$(rv_url 4)$RV_PX_BASE"` (offset 3 for pass) makes the account again.

Look at `dashboard.png`, `failing-logs.png`, `signed-out.png` and `setup-after-reset.png` of one variant: styled, whole, nothing cut off.

## 7. Whom proxy sign-in believes

```bash
rv_rec px-claims env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/proxy-claims.sh"
```

Expect `proxy-claims: PASS`. A proxy on 127.0.0.1 that is listed signs the visitor in, also with another proxy in front that isn't listed. A program on the same machine, and a visitor on the network, who claim the trusted proxy's address in `X-Forwarded-For` get 403, with `FORWARDED_ALLOW_IPS=*` set: `_is_trusted_proxy` (`auth/proxy_auth.py`) looks only at the address that connects. The control answers the other way round on `RP_OPEN_IMAGE`; one that doesn't makes the step INCONCLUSIVE. A 200 for a claimed address on the release is a P0: anyone could sign in under any name.

## 8. Forms that can't be right

```bash
rv_rec px-huge-forms env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/huge-forms.sh"
```

Expect `huge-forms: PASS`. A form whose charset makes decoding slow gets 422 within 1 s, where the control blocks every other request for seconds. 100 MB get 413 with and without a stated length, in both sign-in modes, and the server's peak memory stays where it was, where the control reads all of it (`_MAX_BODY_BYTES` in `app.py`). The limit's exact edge, 1 MiB, belongs to proxies.

## 9. Stop the stack and look for secrets

```bash
t="$(rv_n px-traefik)"; echo "traefik: ERR lines x$(docker logs "$t" 2>&1 | grep -cE '(^|[^A-Z])ERR([^A-Z]|$)')"
docker compose -p "$RV_PX_PROJECT" -f "$RV_BIN/proxy-compose.yml" stop -t 30; echo "stop exit $?"
for c in px-pass px-strip px-traefik; do rv_logs "$(rv_n "$c")" "$c"; done
for f in px-pass px-strip; do echo "$f: $(rv_exit "$(rv_n "$f")") shutdown x$(grep -cF 'Houndarr shutting down' "$RV_ART/logs/$f.log") errors x$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/$f.log")"; done
echo "traefik's access log: requests x$(grep -cE 'HTTP/[0-9.]+" [1-5][0-9]{2} ' "$RV_ART/logs/px-traefik.log"), widget x$(grep -cF "$RV_PX_BASE/api/v1/widget" "$RV_ART/logs/px-traefik.log"), logins x$(grep -cF "POST $RV_PX_BASE/login" "$RV_ART/logs/px-traefik.log"), answered with 5xx x$(grep -cE 'HTTP/[0-9.]+" 5[0-9]{2} ' "$RV_ART/logs/px-traefik.log")"
(umask 077; sed -n 's/^X-Api-Key: \(..*\)$/\1/p' "$RV_TMP"/px-key-*.hdr > "$RV_TMP/px-keys"; printf '%s\n%s\n' "$RV_PASS" "${RV_PASS}-2" > "$RV_TMP/px-pass")
echo "controls: keys x$(sed 's/^/x/' "$RV_TMP/px-keys" | grep -cF -f "$RV_TMP/px-keys"), passwords x$(sed 's/^/x/' "$RV_TMP/px-pass" | grep -cF -f "$RV_TMP/px-pass")"
echo "files under RV_ART holding a key:"; grep -rlF -f "$RV_TMP/px-keys" "$RV_ART" | head -5
echo "this scenario's files holding a password:"
find "$RV_ART/logs" "$RV_ART/evidence" -type f \( -name 'px-*' -o -name 'huge-*' -o -name 'proxy-helm*' -o -name 'history-strip.json' -o -name 'history-pass.json' \) -exec grep -lF -f "$RV_TMP/px-pass" {} + | head -5
rm -f "$RV_TMP/px-keys" "$RV_TMP/px-pass" "$RV_TMP"/px-key-*.hdr
for o in 3 4 18 19; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
```

Expect: 0 Traefik `ERR` lines before the stop (it writes one `context canceled` at every stop); the stop exits 0 and each Houndarr container is `exited 0 restarts=0`, with `"Houndarr shutting down"` once and 0 error lines. Read every `ERROR:` or `CRITICAL:` line: one from a route, a redirect or the base path is a finding here; one from an instance cycle belongs to the engine scenarios. Traefik answered no request with a 5xx, beside positive counts of requests, widget reads and logins, which also show that the log holds what the secrets were sent in. The controls read 2 and 2 (each pattern file holds two lines and matches itself), and both lists print nothing. The password search stays inside this scenario's files because `RV_PASS` is a test value other scenarios may quote in their evidence.

The four ports are free. The stopped containers stay for the auditor; the main session's cleanup runs `docker compose down` ([setup.md](../setup.md), Cleanup).

## 10. Release-specific rows

For each `[Unreleased]` row the matrix assigns to `proxy-helm` that steps 2 to 8 do not already settle, add a check in the same shape: the behaviour through both entrypoints, the expected value read from the code at the commit under test, a control that differs on the previous release (steps 3 to 6 mostly pass there too, so on their own they prove no fix), and the evidence path. A header, redirect or cookie row adds a `rv_hdr` line per variant, run after step 4 and before step 9.

## Evidence to save

- `$RV_TMP/proxy-helm.env` content, pasted into the evidence file (it holds no secret).
- `$RV_ART/logs/px-urlbase-pass.log`, `px-urlbase-strip.log`, `px-security-strip.log`, `px-security-pass.log` (step 3).
- `rv_rec` files `px-variant-strip.txt` and `px-variant-pass.txt`, and `px-strip-app.built.css`, `px-pass-app.built.css` in `$RV_ART/logs/` (step 4).
- `$RV_ART/logs/history-strip.json`, `history-pass.json` and the `history-<label>-NN-<step>.png` screenshots in `$RV_ART/shots/` (step 5).
- `$RV_ART/logs/px-walk.txt`, `px-walk-<label>-*.json`, `-requests.txt` and `-console.txt`, and `$RV_ART/shots/px-walk-<label>/` (step 6).
- `$RV_ART/logs/px-claims.txt` and `px-huge-forms.txt` (steps 7 and 8).
- `$RV_ART/logs/px-pass.log`, `px-strip.log` and `px-traefik.log`, saved after the stop (step 9).

## Known limits

- Traefik over plain HTTP only; HTTPS and the other proxies are the proxies scenario's.
- One browser engine for the walks. `history-shell.py --engine firefox|webkit` runs the history walk in the other engines when a bullet calls for it; an engine that cannot resolve the `*.localhost` host label is INCONCLUSIVE for that engine.
- Step 7 stands for three kinds of install, since all of them connect from 127.0.0.1: without Docker, with host networking, and sharing another container's network. It runs only the last one.
- amd64 and multi-arch images are not built here; the bump PR's `docker.yml` builds them.
