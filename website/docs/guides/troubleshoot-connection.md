---
sidebar_position: 8
title: Troubleshoot Connection
description: Fix connection errors, missing cycles, missing cutoff activity, and other common issues.
---

# Troubleshoot Connection

When something looks wrong in the logs, these are the usual causes
and fixes. Confirm Houndarr is actually running first; see
[Verify It's Working](/docs/guides/verify-its-working) if you are
not sure.

## Houndarr cannot connect to your *arr instance

Symptoms: an `error` row reading `Could not reach <url>` in the
Logs page, and the instance marked offline on the dashboard.
Houndarr logs that row once per outage and retries every 30
seconds; an `is reachable again` row follows once the *arr answers,
unless the cycle that reaches it ends on an error such as HTTP 401.
If the instance was already failing before the outage and Houndarr
reconnects without searching (a full download queue, a closed search
window), that row is an `error` ending in
`its last error has not been rechecked yet: <error>`, so the instance
keeps showing that error until its next search. When the 10-minute
snapshot refresh writes either row, as it does while the search window
is closed, it is a `system` row. The dashboard's error links open the
Logs page with **Hide system** off; otherwise untick it to see the row.

Checks:

1. Verify the instance URL is reachable from the Houndarr
   container. Try
   `curl <url>/api/v3/system/status?apikey=<key>` from inside the
   container. Use `/api/v1/` for Lidarr and Readarr instead of
   `/api/v3/`.
2. Confirm the API key is correct in Houndarr's Settings page.
3. When both containers live in the same Docker Compose stack, use
   the container service name plus the *arr's internal listen port
   as the hostname. Examples: `http://sonarr:8989`,
   `http://radarr_hd:7878`. Not `localhost`. Container names with
   underscores in them are allowed.
4. The port must be the *arr's internal listen port, not the
   published host port from your `docker-compose.yml`. A mapping
   like `6970:6969` means Houndarr still reaches the *arr at
   `:6969`; the published `6970` only exists on your host, not on
   the Docker network the two containers share.
5. Default internal ports: Sonarr 8989, Radarr 7878, Lidarr 8686,
   Readarr 8787, Whisparr v2 and v3 both 6969.
6. When the *arr instance runs directly on the container host
   rather than in the same stack, use the host's own address, such as
   `http://192.168.1.10:<port>`, or
   `http://host.docker.internal:<port>` (Docker) or
   `http://host.containers.internal:<port>` (Podman). All three use
   the published port on the host side. On Linux, Docker knows
   `host.docker.internal` only when you add it to the Houndarr
   service in your `docker-compose.yml`:

   ```yaml
   extra_hosts:
     - "host.docker.internal:host-gateway"
   ```

   With `docker run`, add
   `--add-host host.docker.internal:host-gateway`.
7. Check that the URL does not have a trailing slash.
8. When **Test Connection** names an HTTP status, the *arr or a proxy
   in front of it answered with an error.
   [I see errors in the logs](#i-see-errors-in-the-logs) explains the
   usual ones.

## An instance is enabled but nothing is happening

Checks:

1. Open your *arr instance's wanted pages. If they are empty,
   there is nothing for Houndarr to search.
2. Check the Houndarr Logs page for the instance. When the most
   recent entries say `skipped` with reason
   `hourly limit reached`, wait until the next hour window.
3. Confirm the instance is enabled (green toggle in Settings).
4. Check that the sleep interval has elapsed since the last
   cycle. With a 30-minute sleep, Houndarr runs roughly twice per
   hour.

## Cutoff search is not running

Checks:

1. Confirm Cutoff search is enabled for the instance. It is off
   by default.
2. Open your *arr instance's **Wanted -> Cutoff Unmet** view. If
   it is empty, there is nothing to search.
3. Check your quality profiles in your *arr instance. An item
   only appears in the cutoff-unmet list when the file you have
   does not meet the profile's cutoff quality.
4. Cutoff search uses a separate hourly cap (default 1 per hour).
   At cap 1, you may see only one cutoff search per hour.

## I see errors in the logs

`error` rows include a message field explaining what went wrong.
Common causes:

- HTTP 400, such as `missing list fetch failed: HTTP 400 from <path>`:
  usually the **Allowed Hosts** setting in Sonarr, Radarr, Lidarr or
  Whisparr. Once it is filled in, the app refuses a hostname that is
  not on the list, even with a valid API key. Under
  **Settings > General** in the app, add the hostname from the instance
  URL, such as `sonarr` for `http://sonarr:8989`, then restart the app.
  Behind a reverse proxy, add the hostname the proxy passes on instead.
  Readarr has no such setting. An `http://` URL to an HTTPS port can
  also give HTTP 400.
- HTTP 401 or 403, such as
  `missing list fetch failed: HTTP 401 from <path>`: the API key is
  wrong, your *arr instance rotated the key, or a reverse proxy in
  front of it wants its own login. The row starts with
  `cutoff list` or `upgrade pool` when that is the list that failed.
- HTTP 307: usually an instance URL without the *arr's own URL base,
  such as `/sonarr`.
- Any other redirect status, such as HTTP 302, or
  `answer was not JSON, such as a login page`: usually a reverse proxy
  sending Houndarr to its login page. A proxy that redirects `http://`
  to `https://`, or an instance URL with a URL base the *arr does not
  use, can give the same rows. With `HOUNDARR_LOG_LEVEL=debug` the
  container log shows where the redirect went.
- HTTP 404: the item was removed from the instance between the
  time Houndarr read the wanted list and the time it issued the
  search. Occasional 404s are harmless. A repeating
  `missing list fetch failed: HTTP 404 from <path>` points at a wrong
  instance URL instead. HTTP 404 from **Test Connection** means a wrong
  URL or a wrong **Type**, such as Radarr picked for a Lidarr.
- HTTP 500 to 504, such as
  `missing list fetch failed: HTTP 503 from <path>`: the *arr is still
  starting, hit an error of its own, or is down behind a reverse proxy
  that still answers. When the row repeats, check the *arr's own log.
- `Could not reach <url>`: the instance is unreachable. See the
  first section above.
- `API key cannot be decrypted with the current master key; enter it again under Settings > Instances > Edit`:
  `houndarr.masterkey` was lost or replaced, so the instance does not
  search until its key is entered again, or the original key file is
  back and Houndarr restarts. See
  [Backup and Restore](/docs/guides/backup-and-restore#what-happens-when-the-master-key-is-lost).

An error that repeats every cycle needs fixing. While the dashboard
shows any error but `Could not reach` or `API key cannot be decrypted`,
a cycle whose search passes run cleanly logs `'<name>' is healthy again`
and the dashboard clears the instance. When the key can be read again,
Houndarr logs `'<name>' API key can be decrypted again` instead.

## Houndarr exits right after it starts

Check the end of the container log:

- A CRITICAL line that names `houndarr.masterkey` means the file
  exists but holds no valid key. Houndarr exits with code 1 instead of
  replacing it. See
  [Backup and Restore](/docs/guides/backup-and-restore#a-damaged-master-key-file).
- A CRITICAL `Configuration error:` line names the setting to fix, such
  as `HOUNDARR_URL_BASE` or `HOUNDARR_TRUSTED_PROXIES`. Houndarr exits
  with code 1.
- `Error: Invalid value for '--log-level'`, or for another option,
  means an env var such as `HOUNDARR_LOG_LEVEL` holds a value Houndarr
  does not accept. Houndarr exits with code 2.
- A traceback that ends in `file is not a database` means `houndarr.db`
  is not a SQLite database, for example after a bad restore. Houndarr
  exits with code 1.
- `Application startup failed. Exiting.` means a later startup step
  failed; the traceback above it names the step. Houndarr exits with
  code 3.

## Dashboard shows "next cycle" but nothing happens

The "next cycle" countdown on each card is an estimate based on the
sleep interval. After a container restart, the first cycle starts
after about 10 seconds, whatever the countdown shows, and each further
instance follows 30 seconds later. Check the Logs page to confirm
whether a cycle actually completed.
