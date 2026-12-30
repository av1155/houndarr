# Reverse proxies over HTTPS

| Field | Value |
|---|---|
| Id | `proxies` |
| Runs | every full run. Each part stands alone, so a missing image leaves out its part only |
| Inputs from other scenarios | none. It needs `RV_IMAGE`, `RV_PREV_IMAGE`, the page `guides/reverse-proxy.md` in `RV_DOCS`, Playwright's three browsers, `openssl`, and Docker 28 or newer, which can say whose gateway a visitor comes from |
| Images | `run.env`'s `RP_NGINX_IMAGE`, `RP_CADDY_IMAGE`, `RV_TRAEFIK_IMAGE`, `RP_NPM_IMAGE`, `RP_SWAG_IMAGE`, and `RP_OPEN_IMAGE` for the controls inside a run |
| Port offsets | 32 `nginx`, 33 `caddy`, 34 `traefik`, 35 `npm` and 36 its admin port, 37 `swag`, 38 `chain`, 39 `example`, 40 `ipv6`, 41 `same-machine`; `outside` takes 32 and 33 once the first wave is over |
| Network and mocks | per part `$(rv_n rpx-<part>-front)`, a /27 of a documentation range where the visitors are (a private one for `npm`), and `$(rv_n rpx-<part>-back)`, a /24 of 10.214.0.0/16 with the proxy, Houndarr and a mock. `example` and `outside` have the second one only, made by the page's own Compose file. `traefik` adds `$(rv_n rpx-traefik-apps)` and `example` `-back-apps`, which Houndarr shares with its apps; `example` also makes, for a few seconds, a network without a range, which takes one of Docker's own; when those are used up the part stops there |
| Volumes | one per layout, `$(rv_n rpx-<part>-<layout>-<time>)`, two for NPM and one for SWAG. They stay until cleanup; containers and networks go when their part ends |
| Locks | none: the browsers are headless and have their own profile |
| Time | 5 minutes in the background at a load below 50, the control another 5. Above that give `proxies.sh` two or three parts at a time |
| Stop conditions | `e2e-pass.py` fails behind a proxy set up as the page says; a made-up `X-Forwarded-For` gets more than 5 tries with only the proxy's own address listed; an update loses the instance, its key or the log rows; a session cookie without `Secure`; a Houndarr that does not start or stop |
| Bullet rows | bullets about reverse proxies, `HOUNDARR_TRUSTED_PROXIES`, `X-Forwarded-For`, `FORWARDED_ALLOW_IPS`, the limit on failed sign-ins and wrong widget keys behind a proxy, `HOUNDARR_SECURE_COOKIES`, the size limit for forms through a proxy, and the sub-path over HTTPS. [proxy-helm](proxy-helm.md) owns the sub-path over plain HTTP and [sso](sso.md) signing in through the proxy |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh proxies || exit 1;`.

What runs is the page itself. `proxies-config.py` takes the blocks out of `reverse-proxy.md` and replaces the following by exact text. When a text is gone, the part stops and names it.

| Proxy | Replaced or added |
|---|---|
| all | `172.30.0.` by the test network, an address by the proxy's own and a range by the whole network, so a page that trusts too much still does; `203.0.113.0/24` by the stand-in for a CDN |
| Nginx | nothing in the page's own server block. The sub-path block goes into the same block for `example.com`, with `http2 on;` and a `location /` that stands for another app |
| Caddy | one `tls <certificate> <key>` line per site, since `example.com` gets no public certificate |
| Traefik | the image. The resolver `letsencrypt` exists with a dead address, and the certificate comes from a file |
| the worked example | the images, the network's name, the published port, and `./data` by a volume. Without its fixed address and range it stands for the file of a reader who has a proxy network already |
| Nginx Proxy Manager | set up through its API as its pages would, with the page's line in Houndarr's host. `IP_RANGES_FETCH_ENABLED=false`, so it doesn't fetch the CDNs' ranges |
| SWAG | named by the Unraid page only. SWAG's own `_template` files with their tags filled in; for `strip` a server block of the check's own around them, with the `rewrite` line of SWAG's samples |

Host names are the page's, on port 443. curl, `e2e-pass.py` and the browsers connect to the published port instead. `strip.example.com` is the stripped form, and `wrong.example.com` the form without the slash that the page warns about.

## 1. Preconditions

```bash
docker version --format '{{.Server.Version}}'
for o in 32 33 34 35 36 37 38 39 40 41; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
page="$RV_DOCS/guides/reverse-proxy.md"
"$RV_WT/.venv/bin/python" "$RV_BIN/docblock.py" "$page" --list
"$RV_WT/.venv/bin/python" "$RV_BIN/proxies-config.py" same-machine "$page" "$RV_TMP/rpx-look"
```

Expect: 28 or newer, no listener, and `written to`. The list shows 13 blocks. One more, or one under a new heading, is something no part runs yet: add it to `proxies-config.py` for the next run and check it by hand in this one.

## 2. Run every part

With `run_in_background`:

```bash
rm -f "$RV_ART/logs/rpx-all.exit"; bash "$RV_BIN/proxies.sh" > "$RV_ART/logs/rpx-all.txt" 2>&1; echo $? > "$RV_ART/logs/rpx-all.exit"
```

Then, once per call, until the file is there:

```bash
end=$(($(date -u +%s) + 150)); while [ "$(date -u +%s)" -lt "$end" ] && [ ! -e "$RV_ART/logs/rpx-all.exit" ]; do sleep 5; done
cat "$RV_ART/logs/rpx-all.exit" 2> /dev/null; grep -E '^(FAIL|NOTE|NOT RUN|proxies)' "$RV_ART/logs/rpx-all.txt"
```

Expect `proxies: PASS` and exit 0. `NOT RUN` (exit 3) names a missing image, a Docker before 28 or one that makes no IPv6 network; `INCONCLUSIVE` (exit 4) comes from one control in section 3. One part or one layout alone: `bash "$RV_BIN/proxies.sh" chain`, `bash "$RV_BIN/proxies-lane.sh" nginx own`.

## 3. What each proxy has to show

`proxies-lane.sh` runs three layouts per proxy: `own` (its own host name), `pass` (`https://example.com/houndarr`, passed through) and `strip`. `own` and `pass` start on `RV_PREV_IMAGE` and are updated to `RV_IMAGE` with the same volume; `strip` starts fresh and is restarted.

- `e2e-pass.py` passes on the public address before and after the update or restart, with the check's own certificate and `Secure` on the session cookie.
- Each visitor has 5 tries in a minute (`auth/rate_limit.py`): `401` five times, then `429`. A new address in `X-Forwarded-For` or `X-Real-IP` on every try gives no sixth, also for a wrong widget key. Claiming another visitor's address blocks only the one who claims it, and Houndarr's log names the visitor's own address.
- `own` asks twice more with a made-up header: another container straight to Houndarr, and this machine, which the proxy sees as its network's gateway.
- A form 1 KiB below 1 MiB (`_MAX_BODY_BYTES` in `app.py`) gets its `401`, one above it `413`. With plain Nginx the `413` is Nginx's own.
- `/houndarr` without its slash leads to the sign-in page, and `/houndarr-old` never reaches Houndarr except on `wrong.example.com`. SWAG's template does send it there, a NOTE.
- `proxies-browser.py` signs in, opens every page, adds an instance, goes Back and Forward and signs out. Every request stays under the public address, Google Fonts aside, which the script answers itself. `nginx/pass` runs in Firefox and WebKit too.
- Traefik answers `404` after each start until Docker calls Houndarr healthy: 5 to 10 s on Docker 25 and newer, at most 30 s for a pass. Older versions make the first health check after a minute.
- `traefik/two-networks`: with Houndarr also in a network it shares with its apps and the label the page names, eight starts of Traefik in a row find it. Control: without the label some don't, since Traefik picks a network at random. It takes the first one by name about four times in five, so the apps' network sorts first; and it picks again whenever a container on this machine starts or stops, so this one Traefik doesn't watch. `INCONCLUSIVE` means that no start failed that way, by calculation once in about 190,000 runs: run `proxies-lane.sh traefik own` again, and when it stays so, Traefik no longer picks at random and the page's sentence about the label needs a look. Never start a Traefik here with `--providers.docker.network`, which hides that.
- `npm`: without the page's line a visitor on a home network gets endless tries with a made-up `X-Real-IP` (the NOTE); with it, 5. A sub-path loses its stylesheet with Cache Assets on, as the page says.
- `nginx/strip` brings Houndarr back with another address: Nginx answers `502` or `504` until the page's `nginx -s reload`.

Two checks can't fail everywhere. Caddy and Traefik drop the visitor's own `X-Forwarded-For`, so in their six layouts that line passes whatever Houndarr does; `chain` has the lines for them that can fail. Houndarr never reads `X-Real-IP`, so that line tests the proxy.

## 4. Whom Houndarr believes

`proxies-trust.sh` runs what the page's "Trusted proxies" section says, right and wrong.

- `chain`: a stand-in for a CDN in front of the page's Nginx, Caddy and Traefik, set up with the page's lines for a CDN. One limit per visitor through each. Control: without those lines Caddy and Traefik give everyone one shared limit. The same happens when the CDN is not listed. A host name in the list is skipped with a warning, and `FORWARDED_ALLOW_IPS=*` changes nothing.
- `example`: no page and no Compose file lets Houndarr trust a whole Docker network. Then the worked example of "Give the proxy a fixed address", first in one Compose file, then in two with `external: true` and the same data. The proxy has its address, port 8877 is not published, and another container gets 5 tries. With the whole network listed that container gets endless ones, which is the page's warning.
  - The two files start from a proxy network without a range. The page's `docker compose down`, `docker network rm` and its order of starting come first. Controls: without those steps the proxy's new file stops the proxy and fails, and on a network made with `docker network create` it fails too.
  - Houndarr shares a network of its own with the app, the `default` of its file, and the proxy is not in it. The connection test finds the app by its name, and a container beside the app gets 5 tries as well. Control: without that network the test fails.
- `outside`: Nginx on the Docker host itself, the network's gateway listed and Houndarr's port published to that machine only. Another network can't reach the port. Control: with the port open to everyone it can, and gets endless tries.
- `ipv6`: IPv6 visitors count one by one, `::ffff:203.0.113.x` and `203.0.113.x` share one limit, and a proxy that connects over IPv6 is found by its address and by its /64.
- `same-machine`: Nginx in Houndarr's own network namespace, connecting to `localhost`. With `127.0.0.1` listed each visitor has a limit; without it all share one.

`chain`, `example` and `same-machine` end with a control on `RP_OPEN_IMAGE`, the last release that believed a made-up address.

## 5. The checks can fail

The same parts on `RV_CONTROL_TAG`'s guides and image, with `run_in_background`:

```bash
rm -f "$RV_TMP/rpx-control.exit"; bash "$RV_BIN/on-control.sh" proxies.sh nginx traefik npm chain example outside > "$RV_ART/logs/rpx-control.txt" 2>&1; echo $? > "$RV_TMP/rpx-control.exit"
```

```bash
grep -E '^(FAIL|proxies)' "$RV_ART/logs/rpx-control.txt"
```

Expect exit 1 and, on v1.14.0, these among the FAIL lines:

| Line | Known fault |
|---|---|
| `nginx`, `npm`: a made-up `X-Forwarded-For`, `401` seven times; `npm`, `traefik`: a form over 1 MiB, `401` | the image |
| `traefik/own` another container, straight to Houndarr, `401` seven times | the page's Traefik example listed a whole network |
| `chain/caddy` and `chain/traefik` a second visitor, `429` | the page said nothing about Caddy and Traefik behind a CDN |
| `npm` the page has a line against a made-up `X-Real-IP`, and the one about Cache Assets | the page didn't name Nginx Proxy Manager |
| `nginx/strip` the page says what to do when Houndarr comes back with another address | nothing about a reload |
| `example` no example lists a whole network | five of them did |
| `example`, `outside` config from the docs page | no fixed address, and nothing for a proxy outside Docker |

## 6. Leftovers

```bash
docker ps -a --filter "name=^/$(rv_n rpx-)" --format '{{.Names}} {{.Status}}'
docker network ls --filter "name=^$(rv_n rpx-)" --format '{{.Name}}'
find "$RV_ART" \( -name 'rpx-*' -o -name 'proxies-browser-*' \) -type f -exec grep -lE 'PRIVATE KEY|hndarr_[A-Za-z0-9_-]{20,}' {} +
find "$RV_ART" \( -name 'rpx-*' -o -name 'proxies-browser-*' \) -type f -exec grep -lF -- "$RV_PASS" {} +
grep -c 'PRIVATE KEY' "$RV_TMP/rpx-certs/key.pem"; grep -c '"url"' "$RV_ART/logs/proxies-browser-nginx-own-chromium.json"
```

Expect: nothing from the first four, beside two positive counts, the controls. Nginx Proxy Manager writes an uploaded certificate's key to its own log; `rp_log` cuts it out before saving.

## 7. Release-specific rows

For each `[Unreleased]` row the matrix assigns here that no part settles, add a check in the same shape: through one proxy that adds to the header (Nginx) and one that replaces it (Caddy), with the expected value read from the code and the previous release as the control.

## Evidence to save

- `$RV_ART/logs/rpx-all.txt`, `rpx-<part>.txt`, `rpx-control.txt`, and `rpx-scripts.txt`, the checksums of the scripts that ran.
- `rpx-<part>-*-first-*.txt` and `-again-*.txt` (`e2e-pass.py`), `proxies-browser-*.json`, `$RV_ART/shots/proxies-*.png`, and the logs `rpx-*-houndarr.log` and `rpx-*-end.log`.
- `rpx-conf/<part>/`: the configs that ran, without their certificate.

## Known limits

- No public certificate is requested, HTTP/3 is not tried, and the CDN is an Nginx.
- SWAG runs with `DISABLE_F2B=true`. Its fail2ban would ban a visitor after five `401` answers and hide Houndarr's own limit.
- Traefik runs with `watch=false`, since Docker's VM shares 128 inotify instances among all containers.
- With `HOUNDARR_HOST=::` a proxy on the same machine may connect from `::1`, which the page doesn't cover; Houndarr listens on IPv4 by default.
- Firefox and WebKit ignore certificate errors, since they can't be handed a CA here. Safari and phones belong to `g0` and `phone`.
- Nginx Proxy Manager's pages are not clicked through. Unraid's own proxy network settings can't be run here.
