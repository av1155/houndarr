# Homepage, dashboard links and the real *arr apps

| Field | Value |
|---|---|
| Id | `integrations` |
| Runs | every full run: everything that talks to Houndarr (Homepage, links from other dashboards, the widget address) and everything Houndarr talks to (each app and fork the compatibility page names, except Sonarr, which is [real-sonarr.md](real-sonarr.md)'s) |
| Inputs from other scenarios | none. It needs `RV_IMAGE`, `RV_PREV_IMAGE` and Playwright's three browsers. Radarr, Lidarr and Chaptarr ask their public metadata servers for titles; without an answer that app's library is NOT RUN |
| Images | `run.env`'s `RV_HOMEPAGE_IMAGE`, `RV_NGINX_IMAGE` and one key per app. A version the compatibility page names and `run.env` doesn't is a FAIL until its key is raised. `RV_FAUSTVII_IMAGE` stays blank, so Faustvii's Readarr is NOT RUN, until the user agrees to an image |
| Port offsets | Homepage lane: 48 Houndarr `lax`, 49 Homepage, 50 Houndarr `strict`, 51 Nginx (hosts `base`, `sso` and `links`). Apps lane: 52 Houndarr, 53 the gateway the script reaches the apps through, 55 one more Houndarr at a time |
| Network and mocks | `$(rv_n hp-net)` with one fault runner, `$(rv_n hp-mock)`; `$(rv_n ia-net)` with the real apps under the host names the docs use, a gateway and Houndarr. No indexer and no download client is ever set up, so nothing is downloaded |
| Volumes | one new volume per container, `$(rv_n hp-*)` and `$(rv_n ia-*)` |
| Locks | none: Playwright's own browsers |
| Time | 8 minutes with both lanes side by side at a load of 15 to 40, 3 more for the control |
| Stop conditions | a widget key or an app's API key in a log, a row or an answer; an update that loses an instance, its key or its rows; a Houndarr container that exits, restarts or never logs `Application startup complete` |
| Bullet rows | the widget address and its key; links into Houndarr and `HOUNDARR_COOKIE_SAMESITE`; the connection test and its messages; the commands, tag filters, queue checks and wanted lists of one app or fork; the rows of an outage, a refused key or a refused host name; the compatibility and search-commands pages |

`homepage.sh` and `real-apps.sh` run in parts, in the order of their headers. Every part prints one PASS, FAIL, NOT RUN or INFO line per check and ends with `<script>-<part>: PASS|FAIL|NOT RUN`. The pages are the input: `services.yaml`, the curl examples, the `extra_hosts` block, the Nginx block, the command table, the tested versions, the image names, the default ports and the per-format addresses are read from `RV_DOCS`, and only names, addresses and keys are filled in. An example that moved or changed stops the script with exit 2 and says what is gone.

Each app makes its own API key. The scripts keep them and the widget keys in `$RV_TMP/*.key` at mode 600, hand them to containers on stdin, and never print them. Don't open those files.

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh integrations || exit 1;`.

## 1. Preconditions and image names

```bash
for o in 48 49 50 51 52 53 55; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
"$RV_WT/.venv/bin/python" "$RV_BIN/real-apps.py" table | cut -f 1,2
rv_rec int-images "$RV_WT/.venv/bin/python" "$RV_BIN/docs-images.py" "$RV_DOCS" "$RV_WT/README.md" "$RV_WT/docker-compose.yml"
```

Expect: no listener, an image for every app but `faustvii`, and `docs-images: PASS`: every image the docs name exists in the registry they name. It only asks the registries and pulls nothing. NOT RUN names a registry that didn't answer.

## 2. Both lanes, side by side

Start each block with `run_in_background`. A part that fails does not stop the next one, but nothing after a failed `up` means anything:

```bash
rm -f "$RV_ART/logs/int-homepage.exits"
for p in up dash cards update links keys outage close; do
  rv_rec "int-homepage-$p" env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/homepage.sh" "$p" > /dev/null
  rc=$?; echo "$p $rc" >> "$RV_ART/logs/int-homepage.exits"
  [ "$p" = up ] && [ "$rc" != 0 ] && break
done; echo end >> "$RV_ART/logs/int-homepage.exits"
```

```bash
rm -f "$RV_ART/logs/int-apps.exits"
for p in up seed connect search control base outage rotate update close; do
  rv_rec "int-apps-$p" env RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/real-apps.sh" "$p" > /dev/null
  rc=$?; echo "$p $rc" >> "$RV_ART/logs/int-apps.exits"
  [ "$p" = up ] && [ "$rc" != 0 ] && break
done; echo end >> "$RV_ART/logs/int-apps.exits"
```

Wait for the word `end` in both files with capped loops of 150 s, then read the results:

```bash
paste "$RV_ART/logs/int-homepage.exits" "$RV_ART/logs/int-apps.exits"
for f in "$RV_ART"/logs/int-homepage-*.txt "$RV_ART"/logs/int-apps-*.txt; do echo "$(basename "$f"): PASS x$(grep -c '^PASS' "$f") FAIL x$(grep -c '^FAIL' "$f")"; grep -E '^(FAIL|NOT RUN|INFO)' "$f"; done
```

Expect: exit 0 for every part and a PASS line in every file. To run a part again: `up`, `dash`, `seed`, `connect`, `control` and `update` create containers or rows, so after one of those failed run part `down` and start again at `up`.

## 3. What the Homepage lane proves

Four Houndarr containers, each set up and used once by `e2e-pass.py` through the address a visitor would type: `lax` (defaults), `strict`, `base` (`HOUNDARR_URL_BASE=/houndarr` behind the reverse proxy page's Nginx block, still on `RV_PREV_IMAGE`) and `sso` (proxy sign-in). Homepage runs with the page's `services.yaml`, one card per case.

| Part | Expect |
|---|---|
| `dash` | the icon the page links to exists in `website/static`; Homepage is healthy with the page's file |
| `cards` | the four numbers on each card equal the widget address, the dashboard and the count of `searched` rows of the last 7 days. They differ within a card and between cards, so a swapped label or another Houndarr's numbers would show. It holds for `HOUNDARR_URL_BASE` without and with the prefix, proxy sign-in and `strict`. The page's placeholder key shows Homepage's `API Error` with `Invalid API key.` |
| `cards` | the page's curl test and the widget page's three examples, as printed, on Homepage's network. The key is stored only as its SHA-256 (control: the hash is found in the data folder), opens nothing but the widget address, and does not count in the address itself |
| `update` | `base` comes back on `RV_IMAGE` with the same data, and its cards read on with the key made on the old release |
| `links` | in Chromium, Firefox and WebKit: with `lax`, a card's link, a plain link and a window opened by a script on another site land on the dashboard; with `strict` the card and the plain link land on the sign-in page. Controls: a visitor who never signed in, and the `strict` session when the address is typed |
| `keys` | five wrong keys get 401, the sixth 429, and the current key works right away. A replaced and a revoked key stop at once and the card shows it. A new one, made with **Generate key** in the browser, is shown once, and works after a reload of Homepage |
| `outage` | a page of Homepage left open shows the error and then the numbers again, without a reload. An instance with an error drops out of the totals until it is healthy; with every instance off the totals are 0 |
| `close` | no widget key and no error line in any log. The search uses every key file it has, which the line counts |

The INFO line of `links` says what Houndarr shows inside another site's frame: the sign-in page, since a browser sends no `lax` cookie there. An Organizr tab of the iframe kind can't work from another site; the docs promise links only.

Read the newest `$RV_ART/shots/homepage-*.png` and compare it with the picture on the page: six cards under Media, four numbers each, or a red error bar on the ones a part broke on purpose.

## 4. What the apps lane proves

Radarr, Lidarr and Chaptarr get public titles through their own API; Readarr, Bookshelf, Whisparr v2 and Whisparr v3 get made-up ones. `real-apps-seed.py` then writes, into the stopped app's own database, the rows an import, a cutoff and a waiting download would leave.

| Part | Expect |
|---|---|
| `up` | each app answers with its own key. The API versions, the ports and the image repositories are the pages', and every version on the compatibility page except Sonarr's, which real-sonarr compares, is one of those run |
| `connect` | `e2e-pass.py` with a real app. Per app: the right key names the app and its version; a slash at the end works; a proxy that wants a sign-in (302), one that answers with a page, one whose app is down (502), a wrong key (401), an unknown name and `localhost` are refused; so is every other type, while a fork with an unknown name still connects. The troubleshooting page's curl line, as printed, works inside the container |
| `connect` | `https://` with a home-made certificate is refused (control: it connects with `SSL_CERT_FILE`), and `http://` to an https port gives 400. An app on the host connects by the host's own address, and by `host.docker.internal` with the page's `extra_hosts` line, on an engine whose DNS doesn't know the name (control: without the line it fails) |
| `search` | the commands each app lists as completed are exactly the ones `search-commands.md` names for each logged search, for all three searches and the grouped modes. A tag filter picks exactly the tagged or the untagged items; the queued, the unreleased and the unmonitored item are never searched; Queue Limit 1 holds a cycle back; the dashboard's totals equal the app's; Chaptarr's two addresses search one format each |
| `control` | the same checks with one planted fault in each of four apps: another command in the docs' table, a filter that isn't sent, a cutoff search that isn't grouped, a search Houndarr never made. The check that owns the fault has to fail |
| `base` | with the app's own URL Base and Allowed Hosts filled in, the test and the row say HTTP 400 and the message names Allowed Hosts, an allowed name connects, and a URL without the base gives HTTP 307 |
| `outage` | one `Could not reach` row for the whole outage over at least two tries, the dashboard's data marks the instance, and after the start it logs `is reachable again` and searches |
| `rotate` | a replaced key gives `missing list fetch failed: HTTP 401 from <path>`, and the new one entered through Edit makes the instance healthy |
| `update` | instances made on `RV_PREV_IMAGE` search on `RV_IMAGE` with their stored keys |
| `close` | after a restart `--phase again` passes; no app key in the logs, the rows, `/api/status`, `/api/logs` or the Settings page (control: the app's own config holds it) |

INFO names a running version the compatibility page doesn't have, such as the last upstream Readarr, and what `host.docker.internal` resolves to on this machine: Docker Desktop and Colima add the name in their own DNS.

Not every count that must be 0 has a control in its line. `control` covers "it got no search Houndarr did not log"; "no error row" and "no traceback" rest on their patterns.

## 5. The checks can fail

A card with a wrong key beside one with the right key. Part `close` stopped the three containers it needs, the mock, `lax` and Homepage:

```bash
for n in hp-mock hp-lax hp-dash; do rv_start "$(rv_n "$n")"; done
rv_wait "$(rv_n hp-lax)" 'Application startup complete' 90 "$(rv_since "$(rv_n hp-lax)")"
curl -s -o /dev/null --retry 60 --retry-delay 1 --retry-all-errors "$(rv_url 49)"
env -u VIRTUAL_ENV uv run --frozen --group e2e python "$RV_BIN/homepage.py" cards numbers:Houndarr:lax "numbers:Wrong key:lax"; echo "exit $?"
```

Expect PASS lines for `Houndarr`, FAIL lines for `Wrong key` and exit 1. When both lanes are done, remove them:

```bash
for s in homepage real-apps; do RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/$s.sh" down | tail -1; done
```

Then the pages of `RV_CONTROL_TAG`, on its image, with `run_in_background`:

```bash
rm -f "$RV_TMP/int-control.rc"
for p in up seed connect down; do RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/on-control.sh" real-apps.sh "$p"; done > "$RV_ART/logs/int-control.txt" 2>&1
"$RV_WT/.venv/bin/python" "$RV_BIN/docs-images.py" "$RV_TMP/docs-$RV_CONTROL_TAG/website/docs" >> "$RV_ART/logs/int-control.txt"; echo $? > "$RV_TMP/int-control.rc"
```

```bash
grep -E '^(FAIL|real-apps|docs-images)' "$RV_ART/logs/int-control.txt" | cut -c1-200
```

Expect, on v1.14.0, these among the FAIL lines:

| Line | Known fault |
|---|---|
| `hotio/whisparr:latest` and `:v3`, from `docs-images.py` and from part `up` | the compatibility page left out the registry, so Docker finds no such image |
| an app on the host by `host.docker.internal`, with the page's extra_hosts | the troubleshooting page had no such line |
| a wrong key, a proxy that wants a sign-in, a proxy whose app is down | the image's connection test named no HTTP status |

Its page also names older versions of the apps, which gives a FAIL each.

## Evidence to save

- `int-images.txt`, `int-homepage-<part>.txt`, `int-apps-<part>.txt`, `int-control.txt`, `homepage-e2e-*.txt`, one Homepage screenshot, and `int-scripts.txt`, the checksums of the scripts that ran.
- The saved logs, `homepage-*.log` and `real-apps-*.log`, which were searched for keys. Never a key, a `config.xml` or Homepage's `services.yaml`.

Check a FAIL about a message or a page on `RV_PREV_IMAGE` before you call it new. Houndarr's texts are in `services/instance_validation.py`, the rows in `engine/supervisor.py` and `engine/search_loop.py`.

## Known limits

- Homarr and Organizr are not run: only the kinds of link they make are.
- An app's file, cutoff and queue rows are written into its database instead of made by an import, and for Readarr, Bookshelf and both Whisparr versions the whole library is. SQLite only, no PostgreSQL.
- `https://` ends at Nginx here, not at an *arr's own https port.
- The dashboard's mark on an instance is read from its data; [outages-masking.md](outages-masking.md) looks at the page, and owns the rows of a login page, a redirect and a 5xx answer.
- `host.containers.internal` belongs to Podman, which install-docker runs.
