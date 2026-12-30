# Setup, resources and cleanup

Both tiers start here. Steps 1 to 5 take about 2 minutes plus the image build; the first fixture build for a previous tag takes about 10 more.

## 1. Pick the run's parameters

| Parameter | How to pick it |
|---|---|
| Run id (`RV_RUN`) | lowercase letters, digits and dashes: `quick-pr123`, `full-2-0-0` |
| Commit (`RV_SHA`) | the PR's head or the release commit, full SHA: `git -C <repo> rev-parse origin/main` |
| Range (`RV_RANGE`) | `origin/main...<sha>` for a PR (three dots: from the merge base); `<previous tag>..<sha>` for a release. Write the commit, never `HEAD`: a script may read the range outside the worktree |
| Worktree (`RV_WT`) | a new path under `<repo>/.claude/worktrees/` |
| Docker prefix (`RV_PREFIX`) | the session's own prefix, ending in a dash; no other session may use it |
| Port base (`RV_PORT_BASE`) | the first of 69 free ports given to the session; the quick tier uses offsets 0 to 4 only, and 20 and 21 when it runs the phone scenario |
| Browser host (`RV_HOST`) | the session's host label; servers open as `<label>.<RV_HOST>.localhost:<port>` |
| LAN IP (`RV_LAN_IP`) | `ipconfig getifaddr en0` |
| Password (`RV_PASS`) | a test value of letters, digits and `!`, since the phone scenario can't type every other sign, the same in every run: a restored fixture keeps the admin password of the run that built it |
| Previous tag and image (`RV_PREV_TAG`, `RV_PREV_IMAGE`) | the newest `v*` tag below the release, `ghcr.io/av1155/houndarr:<tag>` |
| Full tier only | `RV_OLDER_TAG` and `RV_OLDER_IMAGE`: an older stable tag when its schema or migration path differs from the previous tag's (blank otherwise). `RV_LONG_TAG` and `RV_LONG_IMAGE`: the oldest long-jump tag (v1.9.0 while it stays pullable). `RV_TARGET_VERSION`: the version the bump will set (blank for the quick tier). `RV_TRAEFIK_IMAGE`: the Traefik image of proxy-helm, proxies, sso and install-k8s. The rest of `run.env.example`: the release the controls run (`RV_CONTROL_TAG`, `RV_CONTROL_IMAGE`; v1.14.0, whatever the previous tag is), the setup scenarios' images, and how to reach a machine the user lent for the run |

Check the ports are free: `for p in $(seq <base> <base+68>); do lsof -nP -iTCP:$p -sTCP:LISTEN; done` prints nothing.

## 2. Worktree and run folder

On separate lines (git commands chained with others can be refused):

```bash
git -C <repo> fetch origin
git -C <repo> worktree add --detach <RV_WT> <RV_SHA>
uv sync --frozen --group e2e --directory <RV_WT>
```

The `e2e` group goes in now: `browser-suite.sh` runs `uv run --group e2e`, which would otherwise install it into the worktree's `.venv` while `gates.sh` starts pytest beside it, and pytest then stops with `INTERNALERROR` (`KeyError: 'sock_port'` from pytest-rerunfailures). The default suite passes with the group installed.

For a PR, fetch its head first (`git -C <repo> fetch origin <branch>`) and add the worktree at that commit. Never run the checks in a worktree someone is editing.

A Claude Code session isolated in its own worktree refuses `git -C <repo>`, any worktree path outside its own tree, and most Bash calls that source a file, the prefix included (it refused the prefix followed by git, uv, `playwright-cli eval` or inline helpers, and let only a few through). There, run plain `git fetch origin` and `git worktree add --detach <RV_WT> <RV_SHA>` from the session's worktree, with `RV_WT` under that worktree's `.claude/worktrees/` (gitignored, and under `$HOME`, so Docker can mount it), and call only scripts, as `bash ~/houndarr-verify/<run>/bin/<script>`. The quick tier needs nothing else, so it runs in an isolated session. The full tier uses inline helpers after the prefix throughout, so its main session and every agent it launches run in sessions that are not isolated in a worktree.

Then the run folder, which lives under `$HOME` because Docker mounts files from it:

```bash
mkdir -p ~/houndarr-verify/<run>/bin
cp <RV_SKILL>/scripts/*.* ~/houndarr-verify/<run>/bin/
```

`<RV_SKILL>` is the skill folder you verify with: `<RV_WT>/.agents/skills/release-verify` when the commit under test carries this skill, else the copy you are reading (a commit older than the skill, or a newer skill on an older commit). Write `~/houndarr-verify/<run>/run.env` with the Write tool, from `scripts/run.env.example`, and set `RV_SKILL` in it whenever it is not the worktree's copy; `rv.sh` refuses a key that still holds a `<...>` placeholder.

`bin/` is a copy so that removing a worktree never breaks a running shell. If the run folder is lost, repeat this step with the same `run.env`; `created.txt` is then lost too, so list leftovers with `docker ps -a`, `docker volume ls` and `docker network ls` filtered on the prefix and ask before removing any.

## 3. Self-test

```bash
bash ~/houndarr-verify/<run>/bin/selftest.sh
```

It prints every parameter and checks the worktree's HEAD and clean status, `RV_SKILL`, Docker, the LAN IP, listeners on the 69 ports, the images and the tools, then that the helpers work, against a stand-in for Docker, and that the source holds every code string the skill expects (`expect-check.sh`). Fix every PROBLEM line before going on; `busy` ports must be someone else's or none. A `MISSING` code string is the exception: the skill and the commit word it differently, so go by the code and list the skill's line for its next change. `missing image houndarr:rv-<run>` is expected here, since step 4 builds it; every other missing image needs a pull (step 4).

`rv.sh` sets, per agent id: `RV_BODY` (response bodies), `rv_jar <label>` (cookie jars), `RV_PW` (a scratch folder to run playwright-cli from, which writes `.playwright-cli/` into the current folder) and `RV_SESSION` (prefix for playwright-cli session names). Agents running at the same time each use their own id. An agent's other scratch files go to its `RV_PW` too, never loose into `tmp/` or a folder agents share: nobody deletes there by a pattern without reading what it matches first.

Each helper script sources `rv.sh` under its own default agent id, so a script run alone gets its own body file, jars, scratch folder and session names. A caller that needs the script's sessions, scratch files and locks to be its own passes its id: `RV_AGENT_ID=<id> bash ~/houndarr-verify/<run>/bin/<script> ...`, or after the prefix `RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/<script>" ...`. Give every phase of a multi-call script, such as `fixture-build.sh`, the same id, since a lock is released only under the id that took it. A script that opens playwright-cli sessions closes them before it exits.

A script checks `RV_IMAGE`, and prints which image that is. To see its check fail, run it on an older image, with an evidence folder of its own so that its files don't replace the release's: `RV_IMAGE=<image> RV_ART=~/houndarr-verify/<run>/art/control-<tag> bash ~/houndarr-verify/<run>/bin/<script>`. Where a release is known to fail it, the script's header names that release. proxies, sso and integrations also read the guides, so their controls run through `on-control.sh <script> [args]`, which takes the guides (`RV_DOCS`) and the image from `RV_CONTROL_TAG` and keeps the evidence apart; install-docker and install-k8s have control parts of their own. Never edit or replace a script in `bin/` while it runs: bash reads it as it goes.

## 4. Image under test

```bash
bash ~/houndarr-verify/<run>/bin/image-build.sh
```

It builds `RV_IMAGE` (`houndarr:rv-<run>`) from the worktree, records it for cleanup and prints the image id, config, `VERSION`, Python and SQLite. The build pulls the pinned base image and runs pnpm, apt-get and pip inside; that is part of setup and needs no question. With cached layers it takes under a minute. Build it before any test or probe runs in the worktree: the repo's `.dockerignore` excludes `__pycache__` only at the context's root, so a later build copies host bytecode into the image (step 2's `uv sync` leaves only a root `__pycache__`, which is excluded). `just e2e-up` (in `browser-suite.sh`) builds and tags `houndarr:e2e` from the worktree; that tag belongs to the e2e stack, so cleanup leaves it. Built beside the running gates, it can pick up their bytecode too; that bytecode comes from the same source files, so the browser suite tests the same code.

Pulling any image needs the user's yes. Ask once, at the start, with the whole list: every `missing  image` line of step 3, which covers the setup scenarios' images in `run.env`, and what [full.md](full.md), section 1, adds to it. An agent that finds another one missing returns NEEDS_USER with the tag and the reason. The quick tier needs only the previous tag's image.

## 5. Evidence log

Create `RV_LOG` with the skeleton in [evidence.md](evidence.md). Its State block lists every container, volume, network, image, background PID, port and lock the run holds; update it after each check or scenario and before any `/compact`.

## Fixtures

A fixture is a lived-in database built on an old release, exported once as a tarball and restored into a new volume whenever a check needs one. The upgrade dry run, the exit-3 case and the full tier's scenarios that start from an older release use them.

Build one for the previous tag, one Bash call per phase, after step 4. `age` and `outage` can take 8 minutes each, longer than a foreground call lasts, so start those two with `run_in_background`:

```bash
bash ~/houndarr-verify/<run>/bin/fixture-build.sh start
bash ~/houndarr-verify/<run>/bin/fixture-build.sh age
bash ~/houndarr-verify/<run>/bin/fixture-build.sh outage
bash ~/houndarr-verify/<run>/bin/fixture-build.sh export
```

`start` holds the `fixture-<tag>` lock (dots become dashes: `fixture-v1-2-3`) until `export` releases it, and boots the old release on port offset 3 (`RV_FIXTURE_OFFSET=<n>` before `bash` moves it). Build every fixture in setup, before any scenario holds offset 3. When the fixture exists, `start` says so and builds nothing, and the later phases then refuse to run; `REBUILD=1` on `start` replaces it.

The old release gets 9 instances: one per type, `Creds` (Sonarr, with a user name and the URL password `rvfixture`), `Creds Empty` (Radarr, the same password with an empty user name) and `Disabled` (Radarr, disabled), each with an API key of its own (a fixture from before 1.15.0 shares one key per type, so a mix-up inside a type can't show there). Read the ids from the manifest, never assume them. The result is `~/houndarr-fixtures/<tag>-lived.tgz` with a manifest (`<tag>-lived.json`: tag, image id, schema, build time, tarball hash, `admin_password_sha256`, instances, row counts). The database holds test credentials only; keep the tarball local. Build one right after each release tag, since the next release upgrades from that tag, and keep two old ones with their images: v1.14.0's, which exit-codes' control starts from, and v1.11.0's, which long-jump's step 8 starts from. For a long-jump fixture pass the tag and image from `run.env`: `bash ~/houndarr-verify/<run>/bin/fixture-build.sh start <RV_LONG_TAG> <RV_LONG_IMAGE>`, and the tag to the later phases, which take the image from `start`.

A fixture keeps the admin password of the run that built it, so keep `RV_PASS` the same across runs. `fixture-restore.sh` warns when this run's `RV_PASS` hash differs from the manifest's; a login on a restored fixture then fails.

Restore into a new volume (an existing name is refused, since `docker volume create` would reuse it silently):

```bash
bash ~/houndarr-verify/<run>/bin/fixture-restore.sh <RV_PREFIX>up-dry [<tag>]
```

Run every container or dry run on a restored fixture with `-e HOUNDARR_LOG_RETENTION_DAYS=0` (`rv_dry` does): the boot purge would otherwise delete rows older than 30 days, and a fixture ages. Its instances point at `http://fixture-mock:9100/<app>`; a scenario that boots one with live cycles starts its own mock under that alias with `rv_mock <name> <network> fixture-mock --items 200 --seed 42`.

## Ports

`rv_port <offset>` gives the host port; curl and Python call `rv_url <offset>` (`http://127.0.0.1:<port>`: curl tries `::1` first for `localhost`, and Colima listens on IPv4); browsers use `rv_bhost <label> <offset>`.

| Offset | Quick tier | Full tier |
|---|---|---|
| 0 | fresh boot, then page-cache | g0's fresh boot, page-cache and Safari step |
| 1 | masking | g0's masking, then the proxy of its Safari step |
| 2 | debug-level values | g0's debug-level values, then the control of its Safari step |
| 3 | fixture build | fixture builds in setup, then proxy-helm: pass-through container, direct port |
| 4 | W-verify repros | g0's Chromium stack, then proxy-helm: strip container, direct port |
| 5 | | fresh install |
| 6 | | upgrade: previous tag, then rollback: previous tag |
| 7 | | upgrade: upgraded, then rollback: forward again |
| 8 | | long jump |
| 9 | | key loss |
| 10 | | exit codes: native server |
| 11 | | outages and masking |
| 12 | | admin |
| 13 | | engine |
| 14 | | mid-cycle |
| 15 | | debug level: `debug-values.sh 15`, then `debug-cred.sh 15` |
| 16 | | What's-new preview |
| 17 | | real Sonarr (Houndarr) |
| 18 | | Traefik pass-through entrypoint |
| 19 | | Traefik strip entrypoint |
| 20 | phone, when it runs (Houndarr) | g0's Firefox stack, then phone (Houndarr) |
| 21 | phone, when it runs (the proxy the phone opens) | g0's WebKit stack, then phone (the proxy the phone opens) |
| 22 to 27 | | install-docker, one per Docker host |
| 28 to 31 | | install-k8s: kind's API and HTTPS, k3s' HTTPS and API |
| 32 to 41 | | proxies, one or two per part |
| 42 to 47 | | sso: Authentik, Authelia, oauth2-proxy, Nginx, Houndarr beside Authelia, Caddy |
| 48 to 53 | | integrations: the Homepage lane (48 to 51), the apps lane (52, 53) |
| 54 | | sso: Nginx with Authentik |
| 55 | | integrations: the apps lane |
| 56 | | sso: Nginx with oauth2-proxy |
| 57 to 68 | | W-verify repros, one per agent |

Each scenario file's header says what it opens on its offsets. A new scenario takes numbers above the last one, and `RV_PORT_LAST` in `rv.sh` rises with the table: `selftest.sh` compares the two.

## Names and networks

Every Docker name is `$(rv_n <name>)`. Create with `rv_vol`, `rv_net`, `rv_run`, `rv_mock`, `rv_faults`, `rv_vcopy` and `image-build.sh`; each records what it made in `created.txt`, and each but `image-build.sh` refuses an existing name (`image-build.sh` builds only `RV_IMAGE` or `RV_IMAGE-*`, and rebuilding the run's own tag is intended). Give each scenario its own network and its own mock, since two scenarios on one mock mix their command ledgers; `rv_mock` registers the mock under a stable alias so instance URLs stay `http://<alias>:9100/<app>`. Containers that run Houndarr get `-e TZ=UTC`.

`rv_net` takes the first free /24 of 10.217.0.0/16 (`RV_NET_RANGE` in `run.env` moves it), so a run never fills Docker's own address pools, which every session on the machine shares and which are full at about 30 networks. Give it `--subnet` only when a check needs a certain address. A network can go as soon as its containers have stopped: they and their logs stay.

## Locks

All locks are directories in `~/.cache/houndarr-locks/` with an `owner` file (`<run> <agent> role=<role> sha=<sha> <UTC time>`), taken with `rv_take <name> <seconds, at most 150>`, which tries every 10 s, or `rv_lock <name>`, which tries once, and released with `rv_unlock <name>`, which refuses anything this run and agent do not hold. Without the prefix (in a session isolated in a worktree, or for a lock a dead script or agent left), release it with `RV_AGENT_ID=<id that took it> bash ~/houndarr-verify/<run>/bin/unlock.sh <name>`; the id is the second word of the lock's `owner` file. A failed take prints the owner. Poll for at most 30 minutes in several calls, never remove a lock you do not hold, then return NEEDS_USER.

- `e2e-stack`: the browser suite's singleton stack (containers `houndarr-e2e`, `mock-sonarr`, `mock-radarr`, network `arr-net`, port 8877, image `houndarr:e2e`). `browser-suite.sh` takes it, checks no stack is up without it, runs `just e2e-up`, the suite and `just e2e-down`, and releases it; when it fails or is killed, an EXIT trap tears the stack down and releases the lock (after a SIGKILL, use `unlock.sh` under the id `browser` or the caller's). The main session broadcasts the take and the release when its session rules ask for that: while the suite runs in the background, the take time is in the lock's `owner` file (`~/.cache/houndarr-locks/e2e-stack/owner`), and the script prints the release when it ends.
- `chrome`: one Claude in Chrome walk at a time. Take it right before a walk and release it right after, not for the whole scenario.
- `safari`: this Mac's Safari takes one automation window at a time. `page-cache.sh` and `left-page.sh` take it for their Safari part, waiting up to 2 minutes, and release it, also when they are stopped.
- `simulator`: one simulated iPhone at a time. `phone.sh up` takes it and `phone.sh down` releases it, also when the phone is already gone, and `cleanup.sh --do` runs `down` for a phone left up. It covers this skill's runs only: a phone another project booted stays as it is.
- `fixture-<tag>` (`fixture-v1-2-3`): held from `fixture-build.sh start` to `export`. A `start` that fails releases it and forgets the build, so `start` can run again; to give up a build after a later phase fails, release it with `unlock.sh` under the id the phases ran with (`fixture` by default).

## Cleanup

At the end of every run, from the main session. After a NO-GO, wait until the fixes are merged and checked: they are often tried on this run's volumes and containers. Say in the State block what stays, and why.

1. Native processes the run started: `kill -INT <pid>` for each recorded PID, one at a time; then `lsof` on the 69 ports shows nothing of the run's.
2. Clusters, tunnels and compose projects, before step 6 deletes `tmp/`: `k8s-cluster.sh down kind` for install-k8s, `down k3s` only when k3s was brought up (it also closes the ssh tunnel; without `RV_K8S_SSH` it ends `NOT RUN`), and `docker compose -p "$(rv_n px)" down` for proxy-helm.
3. `bash ~/houndarr-verify/<run>/bin/cleanup.sh` lists what `created.txt` recorded and whether it still exists, a simulated iPhone still up, the run's locks and listeners; read the list, then `bash ~/houndarr-verify/<run>/bin/cleanup.sh --do` removes containers (`docker rm -f -v`), then networks, volumes, images and the phone. Nothing else is removed. A `by hand` line names a cluster, tunnel or lab machine: check that step 2 took it down. A machine made for the run (record it when you make it, with `rv_track lab <name>`) is deleted on its host, after the user's yes. Any `RV_PREFIX` object missing from the list is someone's question, not a removal.
4. playwright-cli: close each session the run opened by name (`<run>-<agent>-<label>`), from the scratch folder: `(cd "$RV_PW" && playwright-cli -s=<name> close)` after the prefix; never `close-all`. Claude in Chrome: log out of each test server, then close the tabs you opened. The quick tier opens neither.
5. `ls ~/.cache/houndarr-locks` shows no lock the run holds.
6. Keep `art/`, the evidence log, the verdict file and the debrief. Delete `tmp/` (cookie jars and bodies): `rm -r ~/houndarr-verify/<run>/tmp`.
7. Worktree, on its own line, after `git -C <RV_WT> status --porcelain` prints nothing: `git -C <repo> worktree remove <RV_WT>` (in an isolated session, plain `git worktree remove <RV_WT>` from the session's worktree). The main checkout's `git status --porcelain` is unchanged.
