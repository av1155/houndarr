# Setup, resources and cleanup

Both tiers start here. Steps 1 to 5 take about 2 minutes plus the image build; the first fixture build for a previous tag takes about 10 more.

## 1. Pick the run's parameters

| Parameter | How to pick it |
|---|---|
| Run id (`RV_RUN`) | lowercase letters, digits and dashes: `quick-pr123`, `full-1-15-0` |
| Commit (`RV_SHA`) | the PR's head or the release commit, full SHA: `git -C <repo> rev-parse origin/main` |
| Range (`RV_RANGE`) | `origin/main...<sha>` for a PR (three dots: from the merge base); `<previous tag>..<sha>` for a release. Write the commit, never `HEAD`: a script may read the range outside the worktree |
| Worktree (`RV_WT`) | a new path under `<repo>/.claude/worktrees/` |
| Docker prefix (`RV_PREFIX`) | the session's own prefix, ending in a dash; no other session may use it |
| Port base (`RV_PORT_BASE`) | the first of 22 free ports given to the session; the quick tier uses offsets 0 to 4 only, and 20 and 21 when it runs the phone scenario |
| Browser host (`RV_HOST`) | the session's host label; servers open as `<label>.<RV_HOST>.localhost:<port>` |
| LAN IP (`RV_LAN_IP`) | `ipconfig getifaddr en0` |
| Password (`RV_PASS`) | a test value of letters, digits and `!`, since the phone scenario can't type every other sign, the same in every run: a restored fixture keeps the admin password of the run that built it |
| Previous tag and image (`RV_PREV_TAG`, `RV_PREV_IMAGE`) | the newest `v*` tag below the release, `ghcr.io/av1155/houndarr:<tag>` |
| Full tier only | `RV_OLDER_TAG` and `RV_OLDER_IMAGE`: an older stable tag when its schema or migration path differs from the previous tag's (blank otherwise). `RV_LONG_TAG` and `RV_LONG_IMAGE`: the oldest long-jump tag (v1.9.0 while it stays pullable). `RV_TARGET_VERSION`: the version the bump will set (blank for the quick tier). `RV_TRAEFIK_IMAGE`: the Traefik image proxy-helm runs |

Check the ports are free: `for p in $(seq <base> <base+21>); do lsof -nP -iTCP:$p -sTCP:LISTEN; done` prints nothing.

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

It prints every parameter and checks the worktree's HEAD and clean status, `RV_SKILL`, Docker, the LAN IP, listeners on the 22 ports, the images and the tools. Fix every PROBLEM line before going on; `busy` ports must be someone else's or none. `missing image houndarr:rv-<run>` is expected here, since step 4 builds it.

`rv.sh` sets, per agent id: `RV_BODY` (response bodies), `rv_jar <label>` (cookie jars), `RV_PW` (a scratch folder to run playwright-cli from, which writes `.playwright-cli/` into the current folder) and `RV_SESSION` (prefix for playwright-cli session names). Agents running at the same time each use their own id.

Each helper script sources `rv.sh` under its own default agent id, so a script run alone gets its own body file, jars, scratch folder and session names. A caller that needs the script's sessions, scratch files and locks to be its own passes its id: `RV_AGENT_ID=<id> bash ~/houndarr-verify/<run>/bin/<script> ...`, or after the prefix `RV_AGENT_ID="$RV_AGENT" bash "$RV_BIN/<script>" ...`. Give every phase of a multi-call script, such as `fixture-build.sh`, the same id, since a lock is released only under the id that took it. A script that opens playwright-cli sessions closes them before it exits.

## 4. Image under test

```bash
bash ~/houndarr-verify/<run>/bin/image-build.sh
```

It builds `RV_IMAGE` (`houndarr:rv-<run>`) from the worktree, records it for cleanup and prints the image id, config, `VERSION`, Python and SQLite. The build pulls the pinned base image and runs pnpm, apt-get and pip inside; that is part of setup and needs no question. With cached layers it takes under a minute. Build it before any test or probe runs in the worktree: the repo's `.dockerignore` excludes `__pycache__` only at the context's root, so a later build copies host bytecode into the image (step 2's `uv sync` leaves only a root `__pycache__`, which is excluded). `just e2e-up` (in `browser-suite.sh`) builds and tags `houndarr:e2e` from the worktree; that tag belongs to the e2e stack, so cleanup leaves it. Built beside the running gates, it can pick up their bytecode too; that bytecode comes from the same source files, so the browser suite tests the same code.

The previous tag's image must be local (`docker image inspect`). Pulling any other image (a release tag's image, Traefik, a real *arr image, a kind node image) needs the user's yes first: return NEEDS_USER with the tag and the reason.

## 5. Evidence log

Create `RV_LOG` with the skeleton in [evidence.md](evidence.md). Its State block lists every container, volume, network, image, background PID, port and lock the run holds; update it after each check or scenario and before any `/compact`.

## Fixtures

A fixture is a lived-in database built on an old release, exported once as a tarball and restored into a new volume whenever a check needs one. The upgrade dry run, the exit-3 case and the full tier's upgrade and long-jump scenarios use them.

Build one for the previous tag, one Bash call per phase, after step 4:

```bash
bash ~/houndarr-verify/<run>/bin/fixture-build.sh start
bash ~/houndarr-verify/<run>/bin/fixture-build.sh age
bash ~/houndarr-verify/<run>/bin/fixture-build.sh outage
bash ~/houndarr-verify/<run>/bin/fixture-build.sh export
```

`start` holds the `fixture-<tag>` lock (dots become dashes: `fixture-v1-2-3`) until `export` releases it, and boots the old release on port offset 3 (`RV_FIXTURE_OFFSET=<n>` before `bash` moves it). Build every fixture in setup, before any scenario holds offset 3. When the fixture exists, `start` says so and builds nothing, and the later phases then refuse to run; `REBUILD=1` on `start` replaces it.

The old release gets 9 instances: one per type, `Creds` (Sonarr, with a user name and the URL password `rvfixture`), `Creds Empty` (Radarr, the same password with an empty user name) and `Disabled` (Radarr, disabled). Read the ids from the manifest, never assume them. The result is `~/houndarr-fixtures/<tag>-lived.tgz` with a manifest (`<tag>-lived.json`: tag, image id, schema, build time, tarball hash, `admin_password_sha256`, instances, row counts). The database holds test credentials only; keep the tarball local. Rebuild it right after each release tag, since the next release upgrades from that tag. For a long-jump fixture pass the tag and image from `run.env`: `bash ~/houndarr-verify/<run>/bin/fixture-build.sh start <RV_LONG_TAG> <RV_LONG_IMAGE>`, and the same tag to the later phases.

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
| 0 | fresh boot, then page-cache | g0's fresh boot and page-cache, then the kind port-forward (proxy-helm) |
| 1 | masking | g0's masking, then W-verify repros |
| 2 | debug-level values | g0's debug-level values, then W-verify repros |
| 3 | fixture build | fixture builds in setup, then proxy-helm: pass-through container, direct port |
| 4 | W-verify repros | proxy-helm: strip container, direct port |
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
| 15 | | debug level: `bash "$RV_BIN/debug-values.sh" 15` |
| 16 | | What's-new preview |
| 17 | | real Sonarr (Houndarr) |
| 18 | | Traefik pass-through entrypoint |
| 19 | | Traefik strip entrypoint |
| 20 | phone, when it runs (Houndarr) | phone (Houndarr) |
| 21 | phone, when it runs (the proxy the phone opens) | phone (the proxy the phone opens) |

A W-verify repro takes offset 4 in the quick tier. In the full tier it takes offset 1 or 2 once g0 has ended, or the own offset of a scenario that has ended, and never offset 4, which proxy-helm holds. `debug-values.sh` takes an optional offset argument (default 2). Each scenario file's header repeats its offsets.

## Names and networks

Every Docker name is `$(rv_n <name>)`. Create with `rv_vol`, `rv_net`, `rv_run`, `rv_mock`, `rv_faults`, `rv_vcopy` and `image-build.sh`; each records what it made in `created.txt`, and each but `image-build.sh` refuses an existing name (`image-build.sh` builds only `RV_IMAGE` or `RV_IMAGE-*`, and rebuilding the run's own tag is intended). Give each scenario its own network and its own mock (the 1.14.0 run's shared mocks mixed two scenarios' command ledgers); `rv_mock` registers the mock under a stable alias so instance URLs stay `http://<alias>:9100/<app>`. Containers that run Houndarr get `-e TZ=UTC`.

## Locks

All locks are directories in `~/.cache/houndarr-locks/` with an `owner` file (`<run> <agent> role=<role> sha=<sha> <UTC time>`), taken with `rv_lock <name> [<minutes, at most 9>]` and released with `rv_unlock <name>`, which refuses anything this run and agent do not hold. Without the prefix (in a session isolated in a worktree, or for a lock a dead script or agent left), release it with `RV_AGENT_ID=<id that took it> bash ~/houndarr-verify/<run>/bin/unlock.sh <name>`; the id is the second word of the lock's `owner` file. A failed take prints the owner. Poll for at most 30 minutes in several calls, never remove a lock you do not hold, then return NEEDS_USER.

- `e2e-stack`: the browser suite's singleton stack (containers `houndarr-e2e`, `mock-sonarr`, `mock-radarr`, network `arr-net`, port 8877, image `houndarr:e2e`). `browser-suite.sh` takes it, checks no stack is up without it, runs `just e2e-up`, the suite and `just e2e-down`, and releases it; when it fails or is killed, an EXIT trap tears the stack down and releases the lock (after a SIGKILL, use `unlock.sh` under the id `browser` or the caller's). The main session broadcasts the take and the release when its session rules ask for that: while the suite runs in the background, the take time is in the lock's `owner` file (`~/.cache/houndarr-locks/e2e-stack/owner`), and the script prints the release when it ends.
- `chrome`: one Claude in Chrome walk at a time. Take it right before a walk and release it right after, not for the whole scenario.
- `safari`: this Mac's Safari takes one automation window at a time. `page-cache.sh` takes it for its Safari part, waiting up to 2 minutes, and releases it, also when it is stopped.
- `simulator`: one simulated iPhone at a time. `phone.sh up` takes it and `phone.sh down` releases it, also when the phone is already gone, and `cleanup.sh --do` runs `down` for a phone left up. It covers this skill's runs only: a phone another project booted stays as it is.
- `fixture-<tag>` (`fixture-v1-2-3`): held from `fixture-build.sh start` to `export`. A `start` that fails releases it and forgets the build, so `start` can run again; to give up a build after a later phase fails, release it with `unlock.sh` under the id the phases ran with (`fixture` by default).

## Cleanup

At the end of every run, from the main session:

1. Native processes and port-forwards the run started: `kill -INT <pid>` for each recorded PID, one at a time; then `lsof` on the 22 ports shows nothing of the run's.
2. Compose and kind, if the run used them, before step 6 deletes `tmp/`: `docker compose -p <project> down` with the project the scenario used (proxy-helm's is `$(rv_n px)`), and `kind delete cluster --name <cluster> --kubeconfig "$RV_TMP/kind-kubeconfig"`, with the `--kubeconfig` the scenario created the cluster with, so the user's `~/.kube/config` stays untouched.
3. `bash ~/houndarr-verify/<run>/bin/cleanup.sh` lists what `created.txt` recorded and whether it still exists, a simulated iPhone still up, the run's locks and listeners; read the list, then `bash ~/houndarr-verify/<run>/bin/cleanup.sh --do` removes containers (`docker rm -f -v`), then networks, volumes, images and the phone. Nothing else is removed. Any `RV_PREFIX` object missing from the list is someone's question, not a removal.
4. playwright-cli: close each session the run opened by name (`<run>-<agent>-<label>`), from the scratch folder: `(cd "$RV_PW" && playwright-cli -s=<name> close)` after the prefix; never `close-all`. Claude in Chrome: log out of each test server, then close the tabs you opened. The quick tier opens neither.
5. `ls ~/.cache/houndarr-locks` shows no lock the run holds.
6. Keep `art/`, the evidence log, the verdict file and the debrief. Delete `tmp/` (cookie jars and bodies): `rm -r ~/houndarr-verify/<run>/tmp`.
7. Worktree, on its own line, after `git -C <RV_WT> status --porcelain` prints nothing: `git -C <repo> worktree remove <RV_WT>` (in an isolated session, plain `git worktree remove <RV_WT>` from the session's worktree). The main checkout's `git status --porcelain` is unchanged.
