# Sign-in through an identity provider

| Field | Value |
|---|---|
| Id | `sso` |
| Runs | every full run |
| Inputs from other scenarios | none. It needs `RV_IMAGE`, `RV_PREV_IMAGE`, Playwright's Chromium, `openssl` and `jq` |
| Images | the outpost and oauth2-proxy as the page names them, and `run.env`'s `RV_TRAEFIK_IMAGE`, `RV_AUTHENTIK_IMAGE`, `RV_POSTGRES_IMAGE`, `RV_AUTHELIA_IMAGE`, `RV_DEX_IMAGE`, `RV_NGINX_IMAGE`, `RV_CADDY_IMAGE`. `RV_AUTHENTIK_PROXY_IMAGE` and `RV_OAUTH2_PROXY_IMAGE` are the page's two, so that `selftest.sh` names them when they are missing: change them with the page |
| Page under test | `guides/sso-proxy-auth.md` in `RV_DOCS`: all four tabs, the table, the API key part and "Switching back" |
| Port offsets | 42 `authentik`, 43 `authelia`, 44 `oauth2-proxy`, 45 `nginx`, 47 `caddy`, 54 `nginx-authentik`, 56 `nginx-oauth2-proxy` (each the stack's https port), 46 Houndarr's own port in the Authelia stack |
| Network and mocks | per provider `$(rv_n sso-<key>)` on a free /24 under 10.214 and `$(rv_n sso-<key>-away)` under 10.215, with `<key>` `ak`, `al`, `op`, `ng`, `cd`, `na` or `no`; one mock each under the alias `sso-mock`; step 2's `$(rv_n sso-cfg-<time>)` |
| Volumes | `$(rv_n sso-<key>-data1)` and `-data2`, new and empty |
| Locks | none: Chromium runs headless |
| Time | 10 minutes for `sso.sh` at a load of 15 to 30, 8 more for the control |
| Stop conditions | sign-in works with none of the providers, a made-up header gets in past the proxy, the update from the previous release fails: report at once |
| Bullet rows | proxy sign-in: trusted addresses, names in every alphabet, the start check of its settings, forged log lines, what Admin shows; the widget key behind a provider |

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh sso || exit 1;`.

What runs is the page itself. `sso-provider.sh` takes each tab's blocks as printed and replaces Houndarr's image, the outpost's token, and the example's proxy address, by exact text that has to be there once. An address becomes the proxy's own and a range the whole network, so a page that trusts too much still does. A second Compose file adds what the page leaves to the reader: Traefik with an https entrypoint that sets no TLS of its own, as Authelia's and Authentik's guides have it, the provider, its settings, networks and a data volume. The names stay the page's, over TLS with a certificate authority made for the run.

| Name | Proxy and provider | Where the page says so |
|---|---|---|
| `authentik` | Traefik, Authentik with its own outpost | first tab |
| `authelia` | Traefik, Authelia | second tab |
| `oauth2-proxy` | Traefik, oauth2-proxy with Dex | third tab |
| `nginx` | Nginx, Authelia | fourth tab, its server block as printed |
| `nginx-authentik`, `nginx-oauth2-proxy` | Nginx with the other two | the fourth tab's "another IdP": each provider's own Nginx example, `sso-nginx-*.conf`, with its header lines untouched, and the header name and oauth2-proxy's `--whitelist-domain` the page gives |
| `caddy` | Caddy, Authelia | second tab, "Without Traefik". Authelia's own `forward_auth` lines go into the reverse proxy page's Caddyfile, and for the widget the page's block takes their place |

The two `sso-nginx-*.conf` files are copies. Their first lines say where they come from: compare them with the provider's page when its version changes.

## 1. Preconditions

```bash
for o in 42 43 44 45 46 47 54 56; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
case "$RV_LAN_IP" in 10.214.* | 10.215.*) echo "the LAN uses the scenario's range" ;; esac
for t in openssl uv docker curl jq; do command -v "$t" > /dev/null || echo "missing $t"; done
"$RV_WT/.venv/bin/python" "$RV_BIN/docblock.py" "$RV_DOCS/guides/sso-proxy-auth.md" --list
```

Expect: no listener, nothing missing, and eight blocks: one `yaml` per tab, `nginx` in the last tab, and `yaml`, `nginx` and `text` under "API-key endpoints in proxy mode". A fifth tab or a ninth block is a method nobody runs yet; `methods-check.py` fails on a new tab.

## 2. Settings that can't work, and forged log lines

`sso-config.sh` runs with step 3, or alone:

```bash
rv_rec sso-config env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/sso-config.sh"
```

Expect `sso-config: PASS`:

- Eleven broken setups stop at once. Ten exit 1 with their message from `config.py` and the right number of `Configuration error:` lines: no header, no proxies, neither (both messages), `Remote User`, `Remote-User:`, `Rémote-User`, the reserved `Cookie`, `authorization` and `Host`, and proxies given by name only. A mode that doesn't exist exits 2.
- Control: the same settings done right start, with spaces around the header name and `nginx` as an unusable first entry next to a good address. The log names that entry by its place.
- Addresses and names full of line breaks, terminal codes and Unicode line separators: each of the 20 refusals is one log line, and no line starts with a visitor's text.

`config.py no longer has` means the wording changed: read the new message, judge whether it is clear, and correct the script. It is no defect by itself.

## 3. The seven setups

`sso.sh` runs step 2 and this step in three waves with at most one Authentik each, which takes about 0.9 GB, and takes every stack down when it is done. Run it with `run_in_background`:

```bash
rm -f "$RV_ART/logs/sso-run.rc"; RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/sso.sh" > "$RV_ART/logs/sso-run.txt" 2>&1; echo $? > "$RV_ART/logs/sso-run.rc"
```

Then wait in capped calls:

```bash
end=$(($(date -u +%s) + 150)); while [ "$(date -u +%s)" -lt "$end" ] && [ ! -f "$RV_ART/logs/sso-run.rc" ]; do sleep 5; done
echo "rc $(cat "$RV_ART/logs/sso-run.rc" 2> /dev/null || echo running)"; grep -E '^(FAIL|NOTE|NOT RUN|sso)' "$RV_ART/logs/sso-run.txt" | cut -c1-250
```

Expect rc 0, `sso: PASS`, and per setup `sso-provider <name>: PASS` followed by `sso-provider <name>: taken down`. Exit 4 is NOT RUN and names the missing image. `bash "$RV_BIN/sso.sh" caddy nginx` runs those two only.

| Stage | What it proves | What makes it able to fail |
|---|---|---|
| `up` | the provider runs with four users, `rvalice`, `andré`, `niccolà` and `用户`. The outpost's image has a version. For `authentik` every name step 1 prints in bold is found in Authentik's own admin pages | a block that lost a replaced text stops here |
| `page` | Houndarr as the page writes it: a visitor lands on the provider's login, signs in, gets the page first asked for, sees the name in Admin, and `e2e-pass.py` passes, again after a restart. A stop is quick with exit 0, and the files belong to 1000:1000 | a wrong password gets nowhere; for `nginx-oauth2-proxy` a visitor lands on the dashboard without the page's `--whitelist-domain`, whatever page was asked for |
| `mode` | every row of "What changes in proxy mode"; a made-up header sent by a visitor, by another container beside Houndarr, from another network and from this machine to a published port; the widget with its key; the provider's own sign-out | the table has exactly the rows checked |
| `open` | with the page's lines for `/api/v1/widget` the widget answers at the public address, wants its key, and no spelling of that path opens anything else. For `oauth2-proxy` this stage and the next two use the other header the page names, the one with the username | in `mode`, without those lines, the widget's path leads to the login; here every other path still does |
| `names` | the three foreign names, or their email addresses where the header holds those, in Admin and in a factory reset that asks for them | another name and another phrase reset nothing |
| `browser` | the provider's real login page and Houndarr in Chromium, typed and clicked | the console record has to hold the refused reset |
| `update` | the previous release with the same Compose files, then this one on its data: the instance, its key, the logs and the visitor's session are still good, and the log holds one migration line exactly when the schema changed | the schema is read before and after |
| `back` | the page's way back: a restart keeps proxy sign-in, `docker compose up -d` brings the setup page and the kept instance. Then proxy sign-in on this install with an admin, and back again with the old password | Updates and Maintenance are compared with the proxy mode page |

A FAIL in `up` or at the first `sign-in` is the provider's setup until shown otherwise: read `docker logs $(rv_n sso-<key>-<service>) 2>&1`, but don't save it, since it can hold sign-in codes. A single stage runs alone on a stack that is up: `bash "$RV_BIN/sso-provider.sh" authelia mode`.

## 4. Read the NOTE lines and the pictures

- `What's new opened by itself`: behind a provider the setup page never runs, and that page marks the release as seen.
- `session over, Run now` and `session over, a click in the navigation`: the provider answers with a redirect to another host, which the browser blocks for a request from a script. Say what the visitor sees: nothing, a message, or the login page.

Look at one provider's `$RV_ART/shots/sso-<provider>-NN-*.png`, and at `sso-authelia-yonghu-NN-*.png`, the second walk as `用户`: the name in one piece in Admin and in `Typed username does not match '用户'.`

## 5. The checks can fail

The tabs as `RV_CONTROL_TAG` had them, on its image, with `run_in_background`:

```bash
rm -f "$RV_TMP/sso-control.rc"; RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/on-control.sh" sso.sh > "$RV_ART/logs/sso-control.txt" 2>&1; echo $? > "$RV_TMP/sso-control.rc"
```

```bash
grep -E '^(FAIL|sso)' "$RV_ART/logs/sso-control.txt" | cut -c1-250
```

Expect rc 1 and, on v1.14.0:

| Line | Known fault |
|---|---|
| `sso-config`: refused header-space, still running | the image took a header name with a space |
| `authentik`: the outpost's image has a version; step 1 makes the outpost; the walk through Authentik's own pages could not go on | the tab had no version and no outpost, and its menu path was wrong |
| `authelia`: the proxy routes to Houndarr, `404` | the tab's labels had neither the entrypoint nor TLS |
| `oauth2-proxy`, `nginx`, `nginx-authentik`, `nginx-oauth2-proxy`: a `docs:` line at `up` | no labels, no server block, and no header for another provider |
| `authentik`, `caddy`: another container beside Houndarr, with a made-up header, `200` | the page let Houndarr trust the whole network |
| `authentik`: the page's router for `/outpost.goauthentik.io/`, `404` | its labels had neither the entrypoint nor TLS |
| `authentik`, `caddy`: at the public address the provider answers first; the widget there, `302` | the page said other apps need no session, and had no lines for that path |
| `authentik`, `caddy`: the way back | the page said to restart, which keeps proxy sign-in |
| `authentik`, `caddy`: Admin shows `andrÃ©` | the image |

## 6. Nothing is left

`sso.sh` has taken the stacks down (`PASS  down: nothing of ... is left`, seven times). For a stack brought up by hand: `bash "$RV_BIN/sso-provider.sh" <name> down`.

```bash
docker ps -a --filter "name=^$(rv_n sso-)" --format '{{.Names}}'
find "$RV_ART" -name 'sso-*' -type f -exec grep -lE 'hndarr_[A-Za-z0-9_-]{20,}' {} +
echo hndarr_aaaaaaaaaaaaaaaaaaaaaaaa | grep -cE 'hndarr_[A-Za-z0-9_-]{20,}'
```

Expect: nothing from the first two, beside the 1 of the control. `down` also deletes the stack's secrets. Keep a stack up only for a repro, and say so in the State block.

## 7. Release-specific rows

For each `[Unreleased]` row the matrix gives to `sso`, name the line above that settles it. A row without one gets a new line in the part of `sso-visit.py` it belongs to, with a control that fails without the change.

## Evidence to save

- `$RV_ART/logs/sso-run.txt` and `.rc`, `sso-control.txt`, `sso-config.txt`, `sso-<provider>.txt`, and `sso-scripts.txt`, the checksums of the scripts that ran.
- `sso-<key>-docs.yml`, the page's block as it ran, `sso-{ng,na,no}-nginx.conf` and `sso-cd-Caddyfile`.
- `sso-<key>-NN-<way>.log`, every Houndarr container's log, `sso-browser-<provider>.json` and the screenshots.

## Known limits

- One browser. Firefox and WebKit can't be told to send a name to another port.
- Google, GitHub, Entra ID, Okta, Keycloak and the like need an account or an image of their own. oauth2-proxy fills its headers by provider, so what Admin shows with them is not known from this run.
- Authentik's application and outpost are made through its API; its admin pages are only looked at. The outpost runs with `AUTHENTIK_INSECURE=true`, because its web socket trusts public certificate authorities only.
- Two-factor sign-in, groups and access rules are the provider's and stay out.
- No Let's Encrypt certificate is requested: the page's `letsencrypt` resolver has a dead address and the certificate comes from a file.
