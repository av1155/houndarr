# Installs on a Docker host: Compose, docker run, Unraid, Podman and from source

| Field | Value |
|---|---|
| Id | `install-docker` |
| Runs | every full run, whatever the range changed |
| Inputs from other scenarios | none. It needs `RV_IMAGE`, `RV_PREV_IMAGE` and `RV_CONTROL_IMAGE`, the tags `RV_PREV_TAG` and `RV_CONTROL_TAG` in the checkout, and read-only `gh` calls (step 2) |
| Other images | `RV_DIND_IMAGE`, `registry:3` and `RV_NGINX_IMAGE` (steps 1, 3 and 4), `RV_PODMAN_IMAGE` (step 5), `RV_NODE_IMAGE` and `RV_PYTHON_IMAGE` (step 6), `RV_PHP_IMAGE` (step 2). A script whose image is missing ends `NOT RUN` and names it: return NEEDS_USER |
| Downloads | step 6 fetches uv, Python, Python and npm packages inside throwaway containers; step 7's `provision` builds the image on another machine. Both need the user's yes, asked with the run's other downloads |
| Port offsets | 22 to 26, one per Docker host of step 3 (`compose`, `nonroot`, `ids`, `backup`, `unraid`), 27 the Podman machine: each is that host's own port 8877. Only 25 and 27 are opened from here |
| Network and mocks | `$(rv_n inst-net)` with one fixed address per host. Inside each host the mock *arr is a container on port 9100, reached at the host's address, as a reader's Sonarr would be. Step 6 has a network and a mock of its own, `$(rv_n src-...)` |
| Volumes and fixtures | the hosts' anonymous volumes, gone with them; two `$(rv_n src-...)` volumes; no fixture |
| Locks | none |
| Time | about 14 minutes one step after the other at a load of 15 to 35: steps 1 and 2 under half a minute, step 3 5 minutes with its five hosts side by side, step 4 2.5, step 5 3.5, step 6 2.5. Steps 3 to 6 can run at the same time on a quiet machine; five Docker hosts take about 5 GB of disk |
| Stop conditions | an install that never turns healthy or can't be used from its documented command; an update or restore that loses the account, the instance, its key or the log rows; a container that can't write because it runs as another user than asked; a master key, API key or the password in a saved file or a debug-level log |
| Bullet rows | bullets about the entrypoint, `PUID`/`PGID`, `user:` and capabilities; the Dockerfile's runtime stage and health check; the install pages, the README's Quick Start, updating, backup and restore; the Unraid template; Podman; the from-source build and `--dev` |

The docs are the test input. `install-host.sh prepare` cuts every command and compose file out of its page with `docblock.py`, and `install-cases.sh` runs it on the host as written. It puts in only what a reader would (folder, ids) and, where three installs share a host for the reboot, another name and port; a replaced text that is no longer on the page fails the case. A block that doesn't work as written is a finding about the page.

A host is a whole machine: `RV_DIND_IMAGE` gives each group its own file system, so `./data`, `/path/to/data`, port 8877 and the name `houndarr` are the documented ones. A registry inside the host answers for `ghcr.io`, so the pages' pull lines run as written: "the previous release" and "this release" are what `latest` brings before and after. Pushes name the host's own address and can't leave it.

Every script call takes `RV_AGENT_ID=install-docker` and needs no prefix. Start steps 3 to 7 with `run_in_background`, with the output in a file, and wait for its last line in capped loops:

```bash
out=~/houndarr-verify/<run>/art/logs/inst-<step>.out
RV_AGENT_ID=install-docker bash ~/houndarr-verify/<run>/bin/<script> <arguments> > $out 2>&1; echo "exit $?" >> $out
```

## What runs where

A check's id is `install-docker.<case>`. "Control" is what shows that the check can fail; step 4 runs the ones that name `RV_CONTROL_TAG`.

| Case | Documented method, page | Control |
|---|---|---|
| `compose` | Compose, updating it, a pinned version and the two pull lines: Quick Start, docker.md | the start command alone, without the page's pull, keeps the old image; `RV_CONTROL_TAG`'s page has no update |
| `run` | `docker run` and its update: Quick Start, docker.md | the same |
| `nonroot` | `user:` with `cap_drop: ALL`: Quick Start, security/overview.md | without the page's `chown` it is refused |
| `owners` | one folder from owner to owner, default mode to `user:` and back: environment-variables.md | without the `chown`, and with a foreign master key, it is refused |
| `root0` | `PUID=0` for LXC and Proxmox: environment-variables.md | the process and its files read 0:0 here, other ids elsewhere |
| `ids-1000-100` | `PUID=1000` with another group (OpenMediaVault, QNAP); 1000 is also the image's own user | fails on `RV_CONTROL_TAG` |
| `ids-taken` | ids the image's user list already holds, on eight pairs, and an install in use that changes to 33 and 65534 | fails on `RV_CONTROL_TAG` |
| `port` | the image's health check with `HOUNDARR_PORT` set, and set to nothing: environment-variables.md | fails on `RV_CONTROL_TAG` |
| `spaces` | `PUID`, `PGID` and `HOUNDARR_PORT` with a space beside the value, which a Compose list keeps | a start script without its two lines for the space is refused; a health check without its `echo` turns unhealthy while Houndarr answers |
| `backup` | the page's backup and its four restore steps: backup-and-restore.md | a copy cut short, and a restore one folder too high; the old block copies a running database |
| `move-out`, `move-in` | the folder on another host, in default and `user:` mode: backup-and-restore.md, "Migrating between hosts" | `user:` is refused until the `chown` |
| `visit-up`, `visit-check`, `visit-down` | `restart: unless-stopped` of the Compose, run and `user:` examples, through a reboot | the start time has to change |
| `unraid` | the published template as it is, with the folder made for 99:100: unraid.md | step 2 |
| `unraid-fields` | each of the eleven fields changed, one at a time, and the two variables the page adds by hand | each setting's own, such as the shared sign-in limit without a trusted proxy |
| `unraid-proxy` | the page's network and fixed proxy address, then Auth Mode `proxy` without the port field | forwarded to the server's address, visitors share one limit, as the page warns |
| `unraid-old-net` | the page's words for a `proxy` network that is already there: they end in the page's setup, with the data kept | before them Docker refuses the page's network and the fixed address; after them a plain start fails, as the page says |
| `backup-podman` | rootless Podman, whose folder belongs to another user: backup and restore with `podman unshare tar`, then with `sudo tar`: backup-and-restore.md | plain `tar` leaves the master key out, as the page says |
| `stay-quick`, `stay-page`, `stay-check` | rootless Podman after a logout and a reboot: docker.md, Podman | the Quick Start's restart policy is off after a logout |
| step 6 | from source, with uv and with pip: from-source.md | `RV_CONTROL_TAG`'s command needs a C compiler |

`compose`, `run`, `nonroot`, `root0`, `ids-1000-100` and `unraid` share one flow. New install: healthy by the image's own health check, the container runs the image's code, `e2e-pass.py --phase first` at the host's address, the process's user and group, the owner of every file, a restart, `--phase again`, a stop with exit code 0, no error in the log. Then the previous release from the same command, used, updated by the page, and all of it again. The two images' code must differ, or the case fails.

Every call ends with `no secret in the saved files`: the password, a widget key or a master key in any `inst-*` file fails it, and three made-up values must be found first.

## 1. Collect the pages

```bash
RV_AGENT_ID=install-docker bash ~/houndarr-verify/<run>/bin/install-host.sh prepare
```

Expect `install-host: PASS`. Beside the blocks it checks that the README's blocks and the repository's `docker-compose.yml` say what the Quick Start says, that the image holds the commit under test file by file, `docker.md`'s table against the image's config, and that each tag of its `docker pull` lines is in the registry for both architectures. A FAIL that names a missing block means a page changed: read it, update `prepare`, and record the change.

## 2. Unraid's template

```bash
RV_AGENT_ID=install-docker bash ~/houndarr-verify/<run>/bin/install-unraid.sh
```

Expect `install-unraid: PASS`. It compares the template in Unraid's store with unraid.md, the variables table, the code and Unraid's own editor; its control is a template with one wrong default. Then Unraid's own code (`xmlToCommand` in `Helpers.php`) builds the command in a PHP container, for the newest release, the main branch and 6.9.0, and each must equal `unraid-template.py`'s, so step 3 runs the command Unraid runs. A FAIL there means Unraid changed how it builds the command: follow it in `unraid-template.py` before step 3.

The template lives in its own repository and changes outside a release. When it lags the page, the finding goes to that repository.

## 3. Docker hosts

`install-host.sh dind`, or `dind <group>...` for some of the five. Expect `install-host: PASS` and `install-cases <case>: PASS` for each case. Worth reading:

- `nonroot`: the refusal exits 1 with `ERROR: /data is not writable by UID 1000.` (from `entrypoint.sh`) and names the `chown` that repairs it. The process then holds no capability.
- `backup`: the archive holds the database and the master key only. A `-wal` file beside them fails the case, and after a stop that ended with exit 0 that is a defect: the database file lacks the newest changes (#1085). Only a stop that Docker cut off is a reason to run the group again.
- `unraid-fields`: the case runs one container at debug level and counts its log, never printing it: no password, API key, master key or database statement in it, with planted ones found by the same search. It also shows the retention of 30, 7 and 0 days on rows aged 10, 40 and 400.

A failing group runs again alone first. If it fails again, open a shell on a fresh host the way the script does and repeat the documented command by hand before calling it a defect.

## 4. The controls on the older release

`install-host.sh control`. Expect `install-host: PASS`: each line is a check of step 3 that fails on `RV_CONTROL_TAG`'s image or pages, as it should. When one of them passes there, the check has lost its teeth: find out why before you trust step 3.

## 5. Rootless Podman

`install-host.sh podman`: a machine with systemd in a container, and an ordinary user on it. Expect `install-host: PASS`:

- `run`: the Quick Start's command with `podman` in place of `docker` and a folder made first, the page's update, the process at 1000:1000 inside.
- `backup-podman`: it doesn't look for a `-wal` file, which would mean the same as in step 3's `backup`.
- After a logout the Quick Start's container is off, as the page says. By the page's steps it answers after a logout and after a reboot with nobody signed in.

The mock is reached at `http://host.containers.internal:9100`, Podman's name for the host. Since 5.3 that is 169.254.1.2, which Houndarr refuses under every other name (`services/url_validation.py`), so this is that exception's live test. When a `podman restart` finds its port still taken, the script restarts a plain web server 20 times; only when that fails the same way too is it Podman's own fault, a NOTE with the count.

The login comes from `sudo -i`, since the image has no ssh server; systemd treats it as a session like any other. On a kernel that keeps user namespaces from unknown programs (Ubuntu 24.04) the machine starts under AppArmor's `podman` profile; without that profile `docker run` says so, and this step is NOT RUN here.

## 6. From source

`install-source.sh`. Git reads a bundle of the commit under test for the page's GitHub address. Expect `install-source: PASS`:

- `new`: the whole Setup block on a Node.js without corepack, which the page's `npm install -g corepack` brings, as Node.js 25 and later need. Used, restarted; `--dev` serves `/api/docs` only once signed in and restarts on a code change; without the CSS bundle it refuses to start and names the command, which brings the same bundle back. If only the restart on a code change is missing, run it again alone first; `inst-source-new-server.txt` holds the server's log.
- `clean`: the page's sync line on a machine without a C compiler, with its own Python and with none.
- `old`: the previous release from its own page, then the commit under test checked out over it and the page's commands again, with the same data.
- `pip`: the page's pip lines and start command. A plain `pip install .` leaves out the CSS bundle, as the page says.

`install-source.sh --lab <label>` runs the same on another machine's Docker.

## 7. Other machines, when the user offers some

A container here shares this machine's kernel and processor. A real host adds its own: another processor, an unprivileged LXC container on Proxmox, a Podman from a package manager. `run.env` names each with one key, a command that takes a shell command line as its last argument (`RV_LAB_<LABEL>`, in `run.env.example`). Ask the user first which machines may be used and whether they are fresh: never one that runs a real Houndarr. The script refuses a machine where the name, the Compose project, a port, a folder or the image tag is taken, and it never uses sudo.

```bash
RV_AGENT_ID=install-docker bash ~/houndarr-verify/<run>/bin/install-host.sh lab debian
RV_AGENT_ID=install-docker bash ~/houndarr-verify/<run>/bin/install-host.sh lab debian --podman
RV_AGENT_ID=install-docker bash ~/houndarr-verify/<run>/bin/install-host.sh reboot debian
```

Without cases, `lab` runs all of them; `move-in` takes the folder step 3's `backup` group left, which proves a move between processors. There is no registry on a lab machine, so the page's pull line is left out and the tag moved: a NOTE says so. A machine with another processor needs its own build first, `install-host.sh provision debian`, which then compares the image with the commit file by file. Without a machine this step is NOT RUN, with that reason. Never write a machine's name or address into a finding, an issue or this file.

## Evidence to save

- `$RV_ART/logs/inst-<host>-<case>.txt` per case, `inst-source-*.txt` and `inst-unraid/`. The `inst-dind-old-*` files are step 4's and hold FAIL lines on purpose.
- The `scripts` line near the end of each output, a checksum that shows two results came from the same scripts.
- One check row per case and host. For a failed row: the case's file and the same case on `RV_PREV_IMAGE` alone, since an older low finding does not hold the bump.
- The versions line of each `facts` case, so the verdict says which engines and systems were covered.

## Cleanup

A call removes its Docker hosts when it ends, and `cleanup.sh --do` the network. A call that gets killed, as TaskStop does after a second or two, can leave some of the hosts up: they are in `created.txt`, so `cleanup.sh --do` removes them too. A lab machine is cleaned the same way: a case that still runs there is ended first. When the machine doesn't answer, a FAIL line `not cleaned` says what to run once it does. The images stay on it until the user no longer needs the machine.

## Known limits

- Unraid itself doesn't run here: its store page, the editor in a browser, the user share under `/mnt/user`, its **Check for Updates** button and the Appdata Backup plugin stay untested.
- The registry here holds this run's images. The real pull of the released tag can only be checked after the release.
- SELinux hosts may need `:Z` on the data folder; no step has an enforcing SELinux. Synology's missing folder (docker.md), other NAS systems, Docker Desktop on Windows, rootless Docker and 32-bit ARM need a machine in step 7.
- `backup` needs a root login, so on another machine with an ordinary login it ends NOT RUN. `sudo tar` runs on step 5's machine only, since step 3's hosts have a root login and no sudo.
- `docker-compose.dev.yml` is for contributors and on no page.
- Proxies over HTTPS belong to `proxies` and `sso`, a lived-in database to `upgrade` and `long-jump`, Kubernetes to `install-k8s`. `e2e-pass.py` reads pages over HTTP; what a browser shows is covered by the browser suite and `fresh-install`.
