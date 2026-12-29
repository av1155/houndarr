# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Sonarr, Lidarr and Readarr have a `Cutoff Search Mode` that can send one season, artist or author search instead of one per item; it is off by default. (#1002)
- Schema v24 adds the three cutoff search mode columns at their per-item defaults, so existing instances search as before; 1.14.0 runs on a v24 database. (#1002)

### Changed

- The missing pass logs its own `starting missing pass (batch_size=N)` and `missing pass complete: N searched` lines, and `starting search cycle` no longer carries the batch size. (#993)
- A reverse proxy that reaches Houndarr from `127.0.0.1` now has to be listed in `HOUNDARR_TRUSTED_PROXIES`; otherwise all its visitors share one sign-in limit, and proxy sign-in answers 403. (#1056)
- With the built-in sign-in and more than one proxy in front, such as a CDN and Nginx, `HOUNDARR_TRUSTED_PROXIES` has to list each of them, or the sign-in limit counts the CDN's address for everyone behind it. (#1056)
- `FORWARDED_ALLOW_IPS`, a setting of the web server underneath, no longer has an effect; list the proxy in `HOUNDARR_TRUSTED_PROXIES` instead. (#1056)

### Fixed

- `WEB_CONCURRENCY` no longer starts extra workers that each search every instance; Houndarr runs one worker and logs a WARNING naming the variable. (#991)
- An empty or non-numeric `WEB_CONCURRENCY` no longer stops Houndarr from starting. (#991)
- A missing or cutoff list the \*arr refuses gives a one-line error row such as `missing list fetch failed: HTTP 401 from <path>`, without the request URL. (#992)
- A login page answered in place of a missing, cutoff or upgrade list gives an error row ending in `answer was not JSON, such as a login page`. (#992)
- A search the \*arr refuses reads `HTTP <code> from <path>` on the Logs page and in the container log instead of raw text over several lines. (#992)
- The `upgrade pool fetch failed` and `upgrade pool fetch deferred` WARNINGs stay on one line and give a refusal as `HTTP <code> from <path>`. (#992)
- The container log's `cycle complete: N searched` line ends the cycle and counts every pass; it came right after the missing pass with that pass's count alone, even on a cycle that then failed. (#993)
- The `What's new` dialog links each issue in a grouped reference such as `(#918, #956)`, as the GitHub release notes do. (#994)
- The `Factory reset` dialog keeps the cursor in its password or username field when that is selected as the dialog opens, instead of moving it to the `RESET` field. (#999)
- The dashboard's `Cutoff` chip no longer gives the missing pass's cooldown as the cutoff one in its tooltip. (#1002)
- On Readarr's upgrade pass, `Tag Filter · Include` no longer skips every book, and `Tag Filter · Exclude` and `Upgrade Tag Exclude` skip books by authors with an excluded tag. (#1026)
- With tag labels set, a Readarr book whose author can't be looked up is skipped as `tag filter (tags unknown)` instead of counting as untagged, and the upgrade pass waits a cycle when `/api/v1/author` can't be read. (#1026)
- On Whisparr v3, `Chronological` search order goes from the oldest release date to the newest; items were searched in the order Whisparr returned them. (#1027)
- A connection test the \*arr refuses names the HTTP status, and when the \*arr's `Allowed Hosts` setting is the cause, the hostname to add to it. (#1028)
- A connection test with a port that is not a number, or an API key with a character such as `é`, answers `Connection failed` instead of HTTP 500. (#1028)
- The type mismatch message names `Whisparr v2` or `Whisparr v3` instead of `Whisparr_V2` or `Whisparr_V3`. (#1028)
- Whisparr v3 scenes without a release date, which Whisparr can't search, are skipped as `no release date` instead of using up a search and a cooldown. (#1037)
- On Whisparr v3, items without a year are no longer searched as missing or counted in the dashboard's `Wanted`, as in Whisparr's own missing list. (#1037)
- The upgrade pass waits `Upgrade Cooldown (days)` after an item's last search, whichever pass sent it, instead of repeating a missing or cutoff search right after the import. (#1040)
- A search mode saved while the dashboard counts refresh no longer drops a new cooldown, which sent the same season, artist or author search twice. (#1041)
- In `Chronological` order, the upgrade pass no longer goes many cycles without a search when a tag filter skips most of the library. (#1042)
- On Sonarr and Whisparr v2, a cycle stopped by `Upgrade Hourly Cap` no longer makes the upgrade pass miss a group of series; at the defaults that was every second cycle. (#1043)
- On Sonarr and Whisparr v2 in `Chronological` order, the upgrade pass takes never-searched episodes first, then the ones searched longest ago; it could leave some out for good. (#1043)
- A password over 72 bytes, the most that can be stored, gets a message at setup and at a password change instead of HTTP 500. (#1053)
- A file in place of a text field, a CSRF token with a character such as `é` or an instance number past 64 bits is refused as any other bad value instead of with HTTP 500. (#1053)
- Stopping Houndarr gives open requests 3 seconds; a connection test to an \*arr that never answers held the stop for about 30 seconds, and Docker kills a container after 10. (#1054)
- A form post that sends its CSRF token as the `csrf_token` field keeps its other fields; the `What's new` and update check switches were saved as off when the post said on. (#1055)
- The password form and the `Factory reset` dialog no longer put the password in the page address when htmx does not load. (#1055)
- Proxy sign-in works with a proxy on `127.0.0.1` that sends `X-Forwarded-For`; Houndarr took the visitor for the proxy and answered 403. (#1056)
- A proxy user name with accents or in another script shows correctly in Settings and can confirm a factory reset, which gave HTTP 500 for any typed name. (#1057)
- Spaces around the name in `HOUNDARR_AUTH_PROXY_HEADER` are ignored, and a name no request can carry, such as `Remote User`, stops the start with a message; it let Houndarr start and refuse everyone. (#1058)
- With proxy sign-in, a `HOUNDARR_TRUSTED_PROXIES` that holds only names such as `nginx` stops the start with a message instead of refusing everyone, and the warning about a wrong entry says which one it is. (#1058)
- A slow DNS lookup during a connection test or a save no longer holds up every other page and the health check, and ends after 10 seconds with a message. (#1060)
- `docker stop` no longer waits for a DNS lookup that hangs during a search; Docker killed the container after 10 seconds. (#1060)
- The `Factory reset` dialog scrolls in a low window, such as a phone held sideways, where its two buttons were out of reach. (#1066)
- Menu links and buttons work after leaving Houndarr for another page and coming back with the browser's Back button; they did nothing until a reload. (#1068)
- The message after a refused password change scrolls into view; on a phone it appeared below the visible part of the page. (#1069)
- After a sign-out in another tab or a password change on another device, a menu link or a button leads to the sign-in page; the sign-in form appeared inside the page, and a password change emptied the Security section. (#1078)
- The confirm prompts in Settings keep Tab and the cursor inside, and `What's new` no longer opens on top of them. (#1078)
- On phones, the `Settings` > `Admin` cards hold their text and buttons, long instance names no longer run over the type badge or widen the dashboard, and iPhones don't zoom in on a text field. (#1078)
- Coming back in Safari after leaving right after `Run now` no longer shows `Could not reach Houndarr`; the search had been sent. (#1078)

### Security

- `starlette` bumped to 1.11.2, clearing CVE-2026-155725: one crafted form post to `/login` or `/setup`, sent without signing in, could freeze Houndarr for seconds or minutes. (#1024, #1062)
- `python-multipart` bumped to 0.0.37, clearing CVE-2026-149228, where a crafted form post costs extra CPU time. (#1024)
- The visitor's address comes from the end of `X-Forwarded-For`, so behind a proxy that adds to the header, a visitor outside `HOUNDARR_TRUSTED_PROXIES` no longer gets new sign-in tries by making up an address. (#1056)
- `X-Forwarded-For` from `127.0.0.1` is ignored unless that address is trusted; a program on the same machine could pass as a trusted proxy and sign in under any name in proxy mode. (#1056)
- A form post over 1 MB is refused with HTTP 413; a large one to `/login` or `/setup` could fill the memory without signing in. (#1059)
- Line breaks and terminal codes in a request's address are escaped in the container log, where a refused visitor could write lines that looked like Houndarr's own. (#1061)

---

## [1.14.0] - 2026-12-08

### Added

- `HOUNDARR_URL_BASE` (Helm `env.urlBase`) serves Houndarr under a sub-path such as `/houndarr`, whether or not the proxy strips the prefix; the chart refuses a value Houndarr would refuse at start, such as `/api`. (#918, #956)
- The container log warns `Wanted list <url> came back sorted by ...` once per instance and list when an \*arr ignores the sort Houndarr asked for. (#852)
- `Missing Tag Exclude`, `Cutoff Tag Exclude` and `Upgrade Tag Exclude` skip tagged items on one pass each, on top of `Tag Filter · Exclude`. (#833)
- Schema v22 adds the three per-pass tag exclude columns, empty by default, so existing instances search as before. (#833)

### Changed

- A failed `/tag` lookup skips the passes with tag-filter labels for that cycle instead of searching them unfiltered, and marks the instance failing. (#833)
- Instance number settings have upper limits, such as 3650 cooldown days, 525600 `Sleep (minutes)` and 10000 for hourly caps and `Queue Limit`. (#916)
- Schema v23 resets, once, each instance number setting that a save would now refuse to its default (an `Hourly Cap` of 20000 becomes 4), logging a startup WARNING `Schema v23: reset <column> to <default>`. (#916)
- To roll back schemas v22 and v23, downgrade to 1.13.4, which runs on a v23 database. (#916)
- The container log line `Supervisor: unhandled error in search loop for '<name>'` now reads `Supervisor: search cycle for '<name>' failed`. (#944)
- The container log line `Reconnect: '<name>' (<url>) is reachable again` now reads `Supervisor: '<name>' (<url>) is reachable again`. (#908)

### Fixed

- Cutoff searches on Sonarr, Lidarr, Readarr and Whisparr v2 in Chronological order go oldest-first instead of newest-first or most recently added first. (#854)
- Sonarr 3.0.10.1567 answers cutoff list requests instead of failing with HTTP 500, so cycles reach the upgrade pass and cooldown reconcile stops failing. (#854)
- Snapshot refresh reads the missing list once instead of twice, and Lidarr and Readarr with the upgrade pass on read the cutoff list once too, unless a PostgreSQL-backed \*arr pages tied dates inconsistently. (#839)
- Items keep their cooldowns when a wanted list reaches 50,000 items, logging `incomplete; keeping those cooldowns` once. (#839)
- Items keep their cooldowns when a Sonarr or Whisparr v2 series fails to load, logging `incomplete; keeping those cooldowns` once. (#839)
- Items keep their cooldowns when a wanted list changes while Houndarr reads it page by page and the page reads do not add up. (#897)
- Items keep their cooldowns when a PostgreSQL-backed \*arr pages tied dates inconsistently, except on Readarr's cutoff list. (#897)
- `incomplete; keeping those cooldowns` is also logged once when a wanted list's page reads do not add up on six snapshot refreshes in a row. (#897)
- With `Queue Limit` set, a queue status that is not JSON logs `queue status check failed; proceeding with search` instead of failing the cycle. (#833)
- The dashboard and Homepage widget no longer miss an error logged in the same millisecond as an info row; the Settings page already showed it. (#905)
- An instance stays failing instead of logging `is reachable again` when its first cycle back from an outage ends on an error such as HTTP 401. (#908)
- A cycle whose search passes run cleanly logs `'<name>' is healthy again` over any open error but `Could not reach` or `API key cannot be decrypted`. (#908)
- `Could not reach <url>` stays the newest row through an outage, across restarts and log purges; `is reachable again` follows only once the \*arr answers. (#908)
- `outside allowed time window`, `queue backpressure (N/M)` and `tag filter (unknown label)` rows no longer land on top of an open error and hide it. (#908)
- An error from before an outage stays open when the \*arr returns before a search pass rechecks it, logged as `its last error has not been rechecked yet`. (#908)
- Instances that only run upgrade search fail with `upgrade pool fetch failed: HTTP <code> from <path>` on a rejected key or login redirect. (#911)
- Instances that only run upgrade search log `Could not reach <url>` during an outage and retry every 30 seconds. (#911)
- On an instance that only runs upgrade search, a 5xx or read timeout skips the upgrade pass instead of logging `nothing to upgrade right now` for a list it never read. (#911)
- The Settings page marks an instance failing for as long as its newest log row is an error, like the dashboard, instead of clearing it after 48 hours. (#908)
- The Settings page no longer fails with HTTP 500 for up to 48 hours after deleting an instance whose newest log row was an error. (#908)
- `Reset all instance settings` also turns `Enable missing search` back on and resets `Upgrade Series Window (per cycle)` to `5`. (#909)
- `Reset all instance settings` and `Clear all logs` apply fully or not at all. (#920)
- A failed `Reset all instance settings` or `Clear all logs` shows an error in the Admin panel instead of closing the dialog silently. (#920)
- The instance table on the Settings page shows the reset batch size and interval right after `Reset all instance settings`, without a reload. (#920)
- After five wrong passwords in a minute, the password change and factory reset forms show the rate-limit message instead of no response. (#920)
- A save, delete, toggle or other change that fails with an HTTP error, or cannot reach Houndarr, shows a toast instead of doing nothing. (#920)
- A toast shown while a dialog is open, such as `Houndarr API key copied`, draws above the dialog instead of under its backdrop. (#920)
- The dashboard and Homepage widget count a Readarr book below its cutoff once instead of once per file. (#924)
- The dashboard and Homepage widget count an item whose cooldown expired as `Eligible` instead of `Gated`. (#924)
- Lidarr upgrade search no longer picks a cutoff-unmet album that a PostgreSQL-backed Lidarr skipped while paging tied dates, once a re-read finds it. (#924)
- A failed cutoff list page skips that cycle's Lidarr or Readarr upgrade pass instead of upgrade-searching cutoff-unmet items it could not read. (#924)
- `Upgrade Series Window (per cycle)` shows in the Add and Edit instance forms after switching `Type` to Sonarr or Whisparr v2, and hides for other types. (#907)
- A scripted save that bypasses the instance dialog's limits is refused with a message instead of storing the value or failing with HTTP 500. (#916)
- A number typed in exponent form in the instance dialog, such as `1e2` in `Batch Size`, saves as its value instead of closing the dialog unsaved. (#916)
- Schema v23 rebuilds `instances` on databases first created before 1.10.0 and resets a series window outside 1 to 100 to `5`. (#916)
- Schema v23 resets an unknown `search_order` to `chronological` on databases first created before 1.10.0. (#916)
- The v23 rebuild deletes cooldowns and clears the instance on log rows that still point at a deleted instance, and logs how many it repaired. (#916)
- The instance dialog keeps a fast `Test Connection` result on screen instead of replacing it a moment later with the `Test connection before ...` prompt. (#931)
- A `Test Connection` result for a URL, API key or `Type` changed since the test started is ignored, so it cannot enable `Add Instance` or `Save Changes`. (#931)
- A save refused for a search setting, such as `Cooldown (days)` above 3650, keeps `Add Instance` or `Save Changes` enabled without a new connection test. (#931)
- `Test Connection` and `Save Changes` for an instance deleted in another tab show `Instance not found.` instead of keeping the dialog's old text. (#931)
- Clicking `Run now` again while it shows `Queued` keeps the button on `Running…` until the new request finishes, instead of re-enabling it early. (#931)
- A double-click on `Add Instance` adds the instance once, instead of adding two identical instances that both get searched. (#931)
- A save still running when its instance dialog is cancelled no longer closes the next instance dialog when it finishes, so what was typed there stays. (#931)
- `Edit` on an instance deleted in another tab, or any instance dialog that fails to open, shows an error toast instead of doing nothing. (#931)
- Houndarr exits instead of hanging when startup fails, with code 1 for a `Configuration error` or a `houndarr.db` that is not SQLite. (#915)
- Houndarr exits with code 3 after `Application startup failed. Exiting.` instead of hanging. (#915)
- A second Ctrl-C while Houndarr shuts down ends the process instead of leaving it running after `Finished server process`. (#915)
- `Reset all instance settings` during a running search cycle keeps its offsets, instead of the cycle writing its own back when it finishes. (#926)
- `Save Changes` during a running search cycle keeps page 1 when the cycle started further on. (#926)
- `Save Changes` that turns upgrade search off during a running search cycle keeps the upgrade offsets at zero. (#926)
- A search cycle that waited for another to finish, such as a scheduled cycle behind `Run now`, no longer moves the rotation offsets backwards. (#926)
- An instance switched off or on while `Save Changes` is still testing its connection keeps that state, instead of the save reverting it. (#926)
- The Sonarr and Whisparr v2 upgrade rotation steps by `Upgrade Series Window (per cycle)` instead of 5, so it reaches every series. (#936)
- The Sonarr and Whisparr v2 upgrade rotation moves past series with nothing to upgrade, instead of sampling the same ones every cycle. (#936)
- An `Upgrade Series Window (per cycle)` larger than the number of monitored series fetches each one once per cycle instead of fetching some twice. (#936)
- Houndarr starts after `houndarr.masterkey` is lost, instead of stopping at `Application startup failed. Exiting.` (#934)
- An enabled instance whose API key no longer decrypts shows `API key cannot be decrypted` and stops searching. (#934)
- Such an instance searches again once its key is entered under `Settings > Instances > Edit`, or after a restart with the original key file back. (#934)
- A damaged `houndarr.masterkey`, such as an empty file, stops Houndarr with exit code 1 and a CRITICAL line naming it, and is never replaced. (#934)
- A failed write of a new `houndarr.masterkey` leaves no partial file behind. (#934)
- `Test Connection` with the URL or API key empty shows `Instance URL is required.` or `Provide an API key.` in the dialog instead of nothing. (#934)
- The `Test Connection` result in the instance dialog reads green or red in the Docker image instead of the default text color. (#939)
- A start without `houndarr.masterkey` logs `No master key file at <path>; generated a new one` before `Master key loaded from <path>`. (#940)
- `Run now` refused for a disabled instance or an API key that cannot be decrypted shows that reason in a toast instead of only flipping to `Failed`. (#941)
- A second Ctrl-C while Houndarr shuts down logs `Houndarr shutting down` instead of an ERROR traceback; only a request it cuts off still logs one. (#942)
- The dashboard's `View logs` link and error pill open the Logs page with `Hide system` off, so an error from the snapshot refresh shows. (#943)
- A lone error row outside a search cycle, such as `Could not reach <url>`, opens on the Logs page with a `1 error` pill instead of collapsed as `system`. (#943)
- Back or Forward onto the Logs page keeps the header, nav and `Log out` button, and the tab title reads `Logs | Houndarr`. (#957)
- The Logs page stops polling `/api/logs/head` once you leave it, instead of every 30 seconds until the next reload. (#957)
- After Back or Forward, the `Admin > Security` show/hide password button, toasts and tooltips work as they do after a fresh load. (#957)
- A page reached with Back or Forward is no longer dimmed or unscrollable, and no toast, menu, prompt or dialog left open comes back with it. (#957)
- Back or Forward while a page is still loading no longer leaves one page's content under another page's address. (#957)
- The `What's new` dialog shows `*arr` instead of `\*arr`, and drops the backslash from any other escaped character in the release notes. (#953)
- Chronological search no longer searches the same first items every cycle when `Cooldown (days)` or `Cutoff Cooldown` is 0 or runs out first. (#954)
- The dashboard calls an instance offline only when Houndarr cannot reach it; an \*arr error or an unreadable API key reads as needing attention. (#959)
- A wanted read the \*arr refuses or garbles logs `snapshot refresh failed` or `reconcile fetch failed` once at WARNING, not an ERROR every 10 minutes. (#960)
- The dashboard heading no longer counts disabled instances as on patrol, so 7 failing and 1 disabled of 8 reads `0 of 8 hounds on patrol`. (#958)
- `What's new` under `Admin > Updates` opens when clicked right after a page load, instead of doing nothing until clicked again. (#979)
- `What's new` keeps working after its dialog arrived while another dialog was open, instead of doing nothing until a reload. (#979)
- The release check row follows the `Automatically check for new releases` switch when it is flipped while the row loads. (#979)
- A `Check now` result shows even when the auto-check switch was flipped while the check ran. (#979)
- An instance save, `Enable`, `Disable` or add that finishes after another change to the instance table shows in the table without a reload. (#979)
- `Delete` confirmed after its instance row refreshed under the confirm prompt deletes the instance instead of doing nothing. (#979)
- A save refused after its instance dialog was closed shows why in a toast, such as `Could not save Sonarr 4K: Instance not found.` (#979)
- An `Enable`, `Disable`, `Edit`, `Delete` or `Check now` that fails after its row refreshed shows a toast instead of nothing. (#979)
- A save the server cannot read keeps the instance dialog open and toasts `Request failed (HTTP 422)` instead of closing as if it saved. (#979)
- Back or Forward onto Settings shows saves that finished after you left it, and the `Admin > Updates` switches as you left them. (#979)

### Security

- New Logs page rows mask the whole password of an \*arr URL whose password contains `@` or whose username is empty. (#895)
- The container log masks the password of an \*arr URL in Houndarr's connection warnings, in `HTTP Request:` lines and in tracebacks. (#908)
- The Logs page, the dashboard, `/api/logs` and `/api/status` mask \*arr URL passwords that 1.13.4 and older logged in clear. (#955)
- The instance table on the Settings page masks the password in an \*arr URL; the Edit dialog still shows the URL as entered. (#955)
- New log rows and container log lines mask the password of an \*arr URL whose username contains `@` or whose password contains a space. (#955)
- The container log at `HOUNDARR_LOG_LEVEL=debug` no longer includes database statement values. (#961)
- The one-time API key, and the \*arr URL password shown in the Edit dialog, no longer land in the browser's `localStorage` when you press Back with the dialog open, and the Edit dialog's response is no longer kept in the browser's cache. (#975)
- The browser no longer saves an \*arr URL entered in the Add or Edit instance dialog, password included, to its form history. (#975)
- Docker image ships OpenSSL 3.5.10, fixing CVE-2026-107494 and CVE-2026-124709 (QUIC denial of service) in the 1.13.4 image's OpenSSL 3.5.9. (#989)

---

## [1.13.4] - 2026-11-25

### Added

- `livenessProbe` and `readinessProbe` timings and `startupProbe.timeoutSeconds` are configurable in the Helm chart's `values.yaml`. (#830)

### Fixed

- Allowed Search Window skip rows read `outside allowed time window (TZ=<value> not loaded, using UTC)` on the Logs page when `TZ` could not be loaded. (#824)
- Log deduplication holds 16,384 `(instance, item, pass, reason)` combinations instead of 1,024; past that only the ones that did not fit write repeat rows. (#819)
- The container log warns `Skip-log throttle is full (16384 keys)` at most once a day when log deduplication runs out of room. (#819)
- Helm chart probes wait 5 s for `/api/health` instead of Kubernetes' 1 s default, so a stall under 5 s no longer fails readiness or liveness. (#830)

### Security

- `certifi` bumped to 2026.10.23, clearing GHSA-6q48-6c7w-9gw2 (emSign root CAs bundled with compromised intermediate keys); the bundle verifies HTTPS \*arr URLs and the update check. (#843)
- Base image moves to Python 3.14.10, whose `ssl` module distrusts the compromised eMudhra intermediate CA keys (CVE-2026-115557) as a second line behind the certifi fix. (#843)

---

## [1.13.3] - 2026-09-19

### Fixed

- Legacy timezone names such as `US/Eastern`, `GB`, and `Japan` resolve in `TZ`, moving an Allowed Search Window off UTC and onto the configured zone. (#822)
- A `TZ` value Houndarr cannot load is named in the startup log instead of falling back to UTC without a word. (#822)
- A season, artist, or author parent held by a wanted item's grace window logs `waiting on post-release grace (Nh)` instead of an ordinary cooldown. (#783)
- Season, artist, and author modes no longer re-search a parent every cycle when a clock difference leaves a wanted item reading as `not yet released`. (#782)
- A failed download queue check logs a `download queue check (fetch failed)` row on the Logs page instead of only a container warning. (#769)
- A timed-out \*arr request names the timeout in the log instead of stopping at the colon, so a hung instance reads differently from a refused one. (#771)
- The update check names the timeout when github.com does not answer, instead of logging an empty pair of parentheses. (#771)
- Radarr missing and cutoff searches in Chronological order walk the wanted list oldest-first; 5.10.4 and newer swapped the sort key Houndarr sent for a title sort. (#785)
- Radarr search cycles no longer abort with a 500 on 5.6.0 through 5.10.3, where that sort key was a SQL error on both wanted endpoints. (#785)
- Dashboard counts for a Radarr instance on 5.6.0 through 5.10.3 refresh again instead of holding their last-known values. (#785)
- Whisparr v2 search cycles no longer abort with a 500 on versions below 2.2.0, where the wanted request sorted by a column the episode table lacks. (#780)
- Dashboard counts for a Whisparr v2 instance below 2.2.0 refresh again instead of holding their last-known values. (#780)
- Season, artist, and author modes no longer re-search a parent every cycle while one of its wanted items sits inside `post-release grace (Nh)`. (#770)
- A cooldown, hourly limit, hot retry, or tag filter skip no longer cancels a missing item's pending release-timing retry. (#770)
- A missing item the hot retry window never got to search now takes its one release-timing retry once that window closes. (#770)
- Season, artist, and author parents take their early retry up to a grace window later, and can skip it while wanted items enter grace under two windows apart. (#770)
- Logs page skip-only cycle pills name the cooldown, release-timing, hot-retry, post-release-grace, hourly-limit, or download-queue reason, and read `N skipped` otherwise. (#768)
- Whisparr v3 availability skips count as not yet released on the Logs page instead of falling into `other`. (#768)
- Missing, cutoff, and upgrade searches skip items that are already in the \*arr's download queue and log `already in download queue` instead. (#765)

### Security

- anyio moves to 4.15.1, past an advisory where a TLS certificate could be accepted for a host name it was not issued for. (#795)
- A password embedded in an instance URL is masked in every log row instead of being stored in the log and shown on the Logs page. (#803)

---

## [1.13.2] - 2026-08-11

### Security

- Release images carry a signed build provenance attestation, and each GitHub release ships the matching `.sigstore.json` bundle for verification with `gh attestation verify`. (#737)

---

## [1.13.1] - 2026-08-03

### Security

- `cryptography` bumped to 50.0.0, clearing GHSA-g6cj-pr64-35w5, a Bleichenbacher oracle in PKCS#7 decryption; Houndarr links it only through Fernet encryption of stored \*arr API keys. (#704)
- `pip` and `uv` are uninstalled from the runtime image after the dependency install, dropping the two HIGH findings pip's vendored copies added to image scans (GHSA-6v7p-g79w-8964, CVE-2025-47273). Neither was reachable at run time. (#697)

---

## [1.13.0] - 2026-07-24

### Added

- Dashboard cards show a `waiting for first sync` pill and muted dashes for Wanted / Eligible until an instance's first snapshot completes. (#678)
- `Run now` on an instance with nothing to search writes a `Run now finished: no wanted items to evaluate` log row instead of finishing silently. (#678)
- `Run now` against an unreachable instance writes a `Could not reach <url>` error row, paired with a `reachable again` info row on the next successful cycle. (#678)
- `Test connection` reports the \*arr's custom instance name (`Connected to Radarr v5.11.0 (instance "Radarr4K")`) when it differs from the app name. (#678)

### Changed

- The first failed dashboard snapshot refresh in a streak logs at WARNING with the instance URL; repeat failures stay at DEBUG. (#678)

---

## [1.12.1] - 2026-07-01

### Fixed

- `Copy key` button in the API key reveal dialog now writes the plaintext key to the clipboard on HTTP installs; the textarea fallback was silently running over an empty selection while the toast claimed success. (#647)

### Security

- `starlette` bumped to 1.3.1, clearing the `pip-audit` and Trivy advisories on its request parsing (CVE-2026-48817, CVE-2026-48818, CVE-2026-54283) that underlies every FastAPI route in Houndarr. (#658)
- `python-multipart` bumped to 0.0.32, clearing CVE-2026-53538, CVE-2026-53539, and CVE-2026-53540 in the form and multipart parser behind the login, setup, and instance-settings posts. (#658)
- `cryptography` bumped to 49.0.0, clearing GHSA-537c-gmf6-5ccf, a vulnerable OpenSSL build bundled in the wheels; Houndarr links it only through Fernet encryption of stored \*arr API keys. (#658)

---

## [1.12.0] - 2026-05-22

### Added

- External `/api/v1/widget` endpoint returns API-key-protected dashboard totals, backed by schema v19 `widget_api_key` storage. (#604)
- Settings page can generate, regenerate, and revoke the Houndarr API key, showing plaintext only once for widget clients. (#605)
- New [Homepage integration guide](https://av1155.github.io/houndarr/docs/guides/homepage-integration) covers `/api/v1/widget`, `X-Api-Key`, and Settings > Admin > API key rotation. (#606)
- Instance settings gain an `Enable missing search` toggle that pauses the missing-search pass per instance; existing instances stay enabled after the v18 migration. (#619)
- Instance settings gain `Tag Filter · Include` and `Tag Filter · Exclude` fields that scope searches to (or away from) items tagged in the upstream \*arr, resolved against `/tag` each cycle. Schema v20 adds the two columns with empty defaults. (#637)
- Missing search settings gain optional hot retry windows after post-release grace, backed by schema v21 window and interval columns. (#630)

### Changed

- Python floor raised from 3.12 to 3.13. From-source installs and the Docker image now require a 3.13 interpreter; Python 3.13 has upstream support through October 2029. (#596)

### Fixed

- Transient library-fetch failures on any \*arr no longer produce a recurring `upgrade pool fetch failed` log row each upgrade cycle. (#620)
- Login and widget rate limiters no longer leak one in-memory entry per unique source IP under sustained probing; entries evict on read and via a five-minute background sweep. (#632)

### Security

- `urllib3` bumped to 2.7.0, closing two upstream advisories on decompression-bomb safeguards and sensitive-header forwarding through proxied redirects. Houndarr exercises neither path; the bump clears `pip-audit` and Trivy alerts. (#623)
- `idna` bumped to 3.15; closes CVE-2026-45409 (oversized input in `check_label` before contextual-rule processing). Houndarr does not pass attacker-controlled hostnames through the IDN encoder; the bump clears `pip-audit` and Trivy alerts. (#639)

---

## [1.11.0] - 2026-04-29

### Added

- `HOUNDARR_LOG_RETENTION_DAYS` env var configures the search log retention threshold (default `30`; `0` disables automatic purges, `7` to `365` overrides the default). (#586)
- Helm chart ships a `startupProbe` with a 10-minute default budget so first-boot migrations on Kubernetes finish before the liveness probe kicks in; `failureThreshold` and `periodSeconds` are exposed in `values.yaml`. (#586)

### Changed

- Dashboard aggregations cache for 20 seconds in-process so polling tabs share one DB scan; mutation routes invalidate immediately, and the HTMX poll drops new triggers while a previous response is still in flight. (#586)
- SQLite connections are reused through a connection pool with the modern operational PRAGMA stack (`synchronous=NORMAL`, `temp_store=MEMORY`, larger per-connection cache, memory-mapped reads, capped WAL growth); `PRAGMA optimize` runs after migrations and after each daily retention pass. (#586)

### Fixed

- From-source installs now refuse to start with a clear error message when the compiled `app.built.css` is missing instead of silently 404-ing every stylesheet request, and the from-source install guide documents the `pnpm install` and `pnpm run build-css` step required since `1.10.0`. (#582)
- Dashboard no longer hangs on databases with large `search_log` tables: two new composite indexes serve the v14 cooldown back-fill and the dashboard aggregation queries instead of full-table scans, and the back-fill itself only touches cooldown rows still at the default `'missing'` stamp. (#586)

---

## [1.10.1] - 2026-04-29

### Changed

- `/static/*` assets are returned with `Cache-Control: public, max-age=31536000, immutable` so browsers skip revalidation between releases. (#579)

### Fixed

- Changelog modal and add-instance settings modal cap to a sensible desktop width again, restoring the limit lost from the production CSS bundle by the `1.10.0` macro refactor. (#574)
- HTML responses set `Cache-Control: no-cache` and `Vary: HX-Request`, so browsers pick up new asset paths after an upgrade without a manual hard reload and HTMX partials no longer share a browser-cache entry with full pages. (#579)

---

## [1.10.0] - 2026-04-28

### Added

- Per-instance `upgrade_series_window_size` setting (default `5`, range `1-100`) for Sonarr and Whisparr v2 tunes the upgrade pool series window; existing instances pick up the default at migration time. (#495)
- Dashboard counters auto-refresh every 10 minutes via a supervisor snapshot loop, displaying per-instance monitored and unreleased totals without polling each \*arr on every status request. (#461)
- Per-instance hourly budget meter, search-kind icons on `Recent hunts` and `Cooldown schedule` rows, live next-patrol countdown anchored on supervisor cycle-end signals, stale-snapshot pill when monitor data exceeds 15 minutes, multi-instance error banner, and tooltips on the headline stats. (#503)
- Settings page `Admin` dropdown adds Maintenance (`clear logs`) and Danger (`factory reset`) controls, and reorganises password and changelog preferences into the same collapsible surface. (#475)
- Caps Lock badge on password fields appears when Caps Lock is active or when the field receives focus while Caps Lock is already on. (#499)
- Opt-in GitHub release check in the Updates panel (disabled by default) surfaces a link to the latest release on GitHub when a newer version is available. (#497)

### Changed

- Dashboard redesigned with per-instance cards displaying `WANTED`, `ELIGIBLE`, and `SEARCHED` stats, a `Cooldown schedule` inset, type-colored policy chips, and per-instance error banners with deep links to filtered logs. (#501)
- Logs page rewritten from a 10-column table into a `cycle-card` stream with cursor pagination, multi-select instance filter, hide-skipped toggle, head-poll banner, and silent auto-refresh when scrolled to top. (#505)
- Login and setup pages redesigned with a Station auth card (logo topbar, eyebrow, accented headings, single-column form, version footer). (#499)
- Random search order now uses a stratified-shuffle page deck plus partial-page sentinel padding, so per-page and per-item dispatch probability stays uniform across the backlog without wrap-once or last-page over-selection. (#491)
- Hourly rate-limit skip rows now read `hourly limit reached (N/hr)` across missing, cutoff, and upgrade passes. (#491)
- Cooldown rows stamp their `search_kind` (missing, cutoff, upgrade) at insert time and a supervisor reconcile step prunes cooldowns whose items are no longer wanted on the \*arr side, restoring accurate dashboard breakdown counts. (#463)
- Build pipeline compiles Tailwind v4 and daisyUI v5 locally at Docker build time, eliminating the Tailwind play CDN and the `unpkg` htmx script. (#481)
- Unified `status-dot`, `status-pill`, and `station-tooltip` components with a cyan accent band and accessible focus states across dashboard, settings, and instance forms. (#487)
- Schema v16 disambiguates Whisparr v2 from the product family: an idempotent migration renames `whisparr_search_mode` and `upgrade_whisparr_search_mode` columns and rewrites stored `whisparr_episode` item-type values to their `whisparr_v2_*` counterparts; existing instances retain settings and id. (#493)

### Fixed

- Database upgrade safety: version-locked migration `CHECK` constants prevent `init_db` from crashing on v1.7.0-v1.9.0 deployments with Whisparr v2 instances, and the v10 migration now commits before disabling foreign keys to stop a `CASCADE` that wiped cooldowns on v1.0.x to v1.7.0+ upgrades. (#559)
- Supervisor catches both `httpx.TransportError` and `ClientTransportError` on snapshot-refresh, reconcile-fetch, and scheduled-cycle paths, so transport failures log at `WARNING` with the retry signal instead of producing full tracebacks. (#561)
- Hardened HTTP redirect handling and external repository URLs: a `_redirect_guard` event hook blocks redirects to loopback and link-local addresses, proxy username echo uses `hmac.compare_digest`, and GitHub release URLs and `HOUNDARR_UPDATE_CHECK_REPO` are validated with safe fallback. (#507)
- Curated `InstanceValidationError.public_message` text replaces the raw exception in instance validation banners, so chained exception details no longer leak through the response. (#517)
- Password field handlers no longer break after HTMX `outerHTML` swaps, and the Caps Lock badge surfaces on focus when Caps Lock is already engaged. (#564)
- Cooldown schedule entries on dashboard cards anchor to the top of the card instead of floating vertically centered, eliminating empty rows when adjacent cards have differing heights. (#549)
- Cycle left-edge accent bar stays visible when hovering log entries. (#547)
- Logs page distinguishes a fresh install (`No log entries yet`) from a filter that matches nothing (`No entries match those filters.`). (#566)
- Removed duplicate copy in the Changelog notifications section on the Settings page that paraphrased the toggle label. (#422)

### Removed

- Dropped the in-app `/settings/changelog/full` page in favour of a `Latest on GitHub` link to the repository `CHANGELOG.md`. (#497)

---

## [1.9.0] - 2026-04-18

### Added

- Houndarr now has a [Discord server](https://discord.gg/t29AhAarYk) for questions and discussion. (#411)
- `What's New` modal surfaces every CHANGELOG block between your last-seen and the running version on first load after an update, with older entries collapsed into an accordion. (#409)
- `Reset to Defaults` button in the instance settings modal restores every search setting for an instance type. (#405)
- Per-instance search order: `random` (new default for newly added instances) picks a random page of the wanted list each cycle and shuffles items within it, so coverage spreads across the backlog over time; `chronological` walks oldest-first. (#395)

### Changed

- Documentation site rebuilt on the [Diataxis](https://diataxis.fr/) structure with a Technical Paper light-mode redesign, expanded coverage (Unraid install guide, `your-first-cycle` tutorial, 4-page security section), offline search, click-to-zoom images, and rendered Mermaid diagrams. (#399, #401)

### Fixed

- Invalid time-window strings now report a friendly error instead of surfacing the underlying `ValueError` message to the UI. (#407)

---

## [1.8.0] - 2026-04-16

### Added

- Per-instance `Allowed Search Window` setting restricts scheduled cycles to one or more `HH:MM-HH:MM` time-of-day windows using container local time; blank preserves 24/7 behaviour and `Run Now` bypasses the gate. (#388)

### Fixed

- Instance URLs using `host.docker.internal` and `host.containers.internal` (the Docker/Podman container-to-host aliases) are now accepted by the SSRF guard. (#387)
- Helm chart `appVersion` is now prefixed with `v` so it matches the published Docker image tags. (#364)

---

## [1.7.0] - 2026-04-04

### Added

- Whisparr v3 instance type for the Radarr-based Whisparr application, with client-side library filtering and `MoviesSearch` dispatch. (#338)
- Version-based mismatch detection in the connection test warns when the selected Whisparr version does not match the remote instance. (#338)
- Schema migration v10 automatically renames existing `whisparr` instances to `whisparr_v2` on upgrade. (#338)

### Fixed

- Whisparr v2 `releaseDate` parsing now handles the ISO date string format returned by the real API, restoring post-release grace period checks. (#339)

---

## [1.6.6] - 2026-04-02

### Added

- Connection testing now verifies the remote application type matches the selected instance type, preventing misconfiguration (e.g. a Sonarr URL saved as Radarr). (#333)
- Compatibility table in the installation docs listing tested \*arr versions and Readarr fork support. (#333)

### Fixed

- CLI flags like `--data-dir` are now correctly propagated when running in dev mode with auto-reload. (#333)
- Connection test success and error messages are no longer overwritten by generic text after 80ms. (#333)

---

## [1.6.5] - 2026-04-01

### Fixed

- Accessing Houndarr via links from dashboard apps (Homepage, Homarr, Organizr) no longer redirects to `/login`; session cookies now default to `SameSite=Lax` instead of `Strict` (#318).

### Added

- `HOUNDARR_COOKIE_SAMESITE` environment variable to configure the `SameSite` cookie policy; accepts `lax` (default) or `strict` (#318).

---

## [1.6.4] - 2026-03-31

### Fixed

- Password change form no longer returns a raw 422 error; the form now submits via HTMX, matching every other mutation in the app (#311).

### Changed

- Idle CPU usage reduced significantly by replacing the Python subprocess Docker HEALTHCHECK with `curl`, consolidating `/api/status` from 13 database connections per poll down to 1, caching the setup-complete check and Fernet encryption object, and increasing the dashboard poll interval from 15s to 30s (#312).

---

## [1.6.3] - 2026-03-26

### Fixed

- Missing and cutoff search passes now rotate their starting page each cycle; previously they always began at page 1, so items beyond the initial window were never reached when earlier items were on cooldown (#294).

---

## [1.6.2] - 2026-03-22

### Fixed

- Instance URLs now accept underscores in hostnames alongside hyphens and dots (e.g. `http://radarr_hd:7878`); underscore-named containers were previously rejected as invalid (#285).
- Whisparr records with no series linkage, which previously caused repeated search errors labeled `Unknown Series - S00` in the logs, are now skipped instead of producing a failed search entry (#286).

---

## [1.6.1] - 2026-03-21

### Changed

- Docker image OCI license metadata now reports `AGPL-3.0-only`, and the project license is now GNU AGPLv3 (#275).

---

## [1.6.0] - 2026-03-21

### Added

- Opt-in upgrade search pass that periodically re-searches library items which already have a file and meet the quality cutoff, giving each `*arr` instance a chance to find better releases; each instance has independent batch size, cooldown, and hourly cap controls (#266).

### Changed

- A 3-second pause is now inserted between consecutive real searches within the same cycle to spread downstream indexer fan-out; the delay applies only to dispatched searches, not to skipped or errored items (#272).

### Fixed

- Navigating to the settings help page via the "What do these settings mean?" link inside the instance modal no longer leaves the page scroll-locked until refresh (#268).
- Instance modal on mobile no longer briefly appears compact before expanding; the dialog now animates in fully populated (#268).
- Dashboard instance cards now enter with a smooth container-level fade that matches the shell animation instead of a per-card flash (#268).

---

## [1.5.0] - 2026-03-21

### Added

- Non-root container startup is now supported via pod `securityContext` for clusters enforcing Pod Security Standards, as an alternative to the default `PUID`/`PGID` remapping mode (#258).
- Proxy authentication mode (`HOUNDARR_AUTH_MODE=proxy`) delegates login to an upstream identity-aware proxy via a configurable request header (#259).
- Official Helm chart published to `oci://ghcr.io/av1155/charts/houndarr`; Flux users can deploy with an `OCIRepository` + `HelmRelease` instead of raw manifests (#261).

---

## [1.4.0] - 2026-03-21

### Added

- `HOUNDARR_TRUSTED_PROXIES` now accepts CIDR subnets (e.g. `172.18.0.0/16`) in addition to individual IP addresses (#245, #248)
- Kubernetes deployment guide with StatefulSet, headless Service, and Ingress examples (#255)
- FAQ entry explaining why Houndarr exists alongside built-in \*arr search (#253)

---

## [1.3.2] - 2026-03-20

### Fixed

- Add/Edit instance modal no longer collapses to a near-zero-height sliver on iOS Safari and Chrome for iOS; replaced flex-based height with a direct `dvh` constraint on the content div (#241).

---

## [1.3.1] - 2026-03-20

### Fixed

- All form inputs and selects now use 16px font size, preventing iOS Safari from auto-zooming on focus across the login, setup, instance form, and log filter controls (#234)
- Add/Edit instance modal now scrolls fully on mobile; the Cancel button was unreachable due to a missing height constraint on the dialog element (#234)
- Instance modal no longer auto-focuses the help link on open; the close button receives focus instead (#234)
- Username `pattern` attribute corrected from `[A-Za-z0-9_.-]+` to `[-A-Za-z0-9_.]+` to fix an invalid descending character range that caused a console error in Chrome (#234)
- Logs page Reason/Message column no longer hidden at mid-range viewport widths (768–1102px); table layout breakpoint raised to 1100px (#234)

### Changed

- Supervisor staggers instance startup by 30 seconds per instance so scheduled cycles no longer all fire simultaneously on first run (#235)

---

## [1.3.0] - 2026-03-20

### Added

- Missing-pass cycles now retry an item on the first eligible pass after its release date when the previous skip was caused by a release-timing block, avoiding unnecessary cooldown waits (#226)

### Fixed

- Log cycles from concurrent instances no longer interleave; all rows for a given cycle now appear contiguously even when multiple instances run at the same second (#230)

### Changed

- Station dark theme gains ambient depth on desktop: faint radial glows on the page body, a subtle horizontal line texture, and a soft cyan halo below the navbar (#230)
- App shell and templates updated for consistent Station design system layout with improved desktop and mobile parity (#228, #230)

---

## [1.2.1] - 2026-03-19

### Fixed

- `Last hour` metric on dashboard instance cards now counts only the trailing 60-minute window; the previous `datetime()` string comparison mis-matched ISO-8601 timestamps, causing the value to equal the daily total (#222)
- Radarr troubleshooting instructions corrected from `Movies → Discover` to `Wanted → Missing` / `Wanted → Cutoff Unmet` (#222)

### Changed

- Dashboard top section replaced with a focused three-metric strip (Searched, Skipped, Errors over 24 h) with semantic color accents; Fleet Summary and Auto-refresh cards removed (#222)
- Documentation screenshots refreshed and added to pages that previously had none; homepage screenshot gallery redesigned with a full-width hero and supporting grid (#222)

---

## [1.2.0] - 2026-03-18

### Added

- Optional per-instance download-queue backpressure gate skips the entire search cycle when the queue meets or exceeds a configurable limit (#216)

### Fixed

- Missing-pass starvation when all page-one candidates are on cooldown; the search loop now scans up to five wanted-list pages per pass (#214)
- Replaced the monolithic `unreleased_delay_hrs` (default 36h) with a non-configurable pre-release gate and a separate `post_release_grace_hrs` (default 6h), so truly unreleased items are always blocked while recently-released items clear faster (#214)
- Existing instances with the old 36h default are migrated to 6h; custom values are preserved (#214)

### Changed

- Database schema migrated to v7 with `post_release_grace_hrs` replacing `unreleased_delay_hrs` (v6) and new `queue_limit` column (v7) (#214, #216)
- Documentation updated across AGENTS.md, in-app settings help, website docs, and README to reflect post-release grace, queue backpressure, and updated log reason strings (#218)

---

## [1.1.1] - 2026-03-17

### Fixed

- Settings help panel now describes search modes for all four apps that support them (Sonarr, Lidarr, Readarr, Whisparr) instead of Sonarr only (#210)
- All \*arr app listings across code, UI, docs, and website now use the canonical order: Radarr, Sonarr, Lidarr, Readarr, Whisparr (#210)
- Bug report template version field expanded from "Sonarr / Radarr" to include all five apps (#210)

---

## [1.1.0] - 2026-03-17

### Added

- Lidarr (music), Readarr (books), and Whisparr support with dedicated API clients, search adapters, per-app search modes, and full UI integration (#200)

### Changed

- Database schema migrated to v5 with expanded instance-type constraints and per-app search-mode columns (#200)
- Search engine refactored around a unified adapter registry and `SearchCandidate` model, cutting `search_loop.py` by ~45% with zero behavior change (#200)
- Development status classifier updated to Production/Stable in `pyproject.toml` (#190)

---

## [1.0.8] - 2026-03-16

### Fixed

- In-app Settings Help page now links to the documentation website instead of a removed repository file (#181)
- Docker image pip upgraded at build time to patch CVE-2025-8869 and CVE-2026-1703 (#175)

---

## [1.0.7] - 2026-03-16

### Fixed

- Instance connection-test responses now escape HTML to prevent reflective XSS; exception details are no longer exposed in error responses (#168)
- Docker image base-layer packages are now upgraded at build time, patching CVE-2026-0861 (glibc integer overflow) (#170)

### Added

- Trivy filesystem scan, Trivy Docker image scan, and dependency-review PR check are now required CI checks (10 total, up from 7) (#170)

---

## [1.0.6] - 2026-03-15

### Fixed

- Connection errors now write exactly one `action="error"` log row per outage instead of one per retry, preventing the dashboard _24h errors_ counter from inflating during startup races or service restarts (#140)
- A recovery `action="info"` row is now written to `search_log` when an unreachable instance becomes reachable again, making the recovery event visible on the Logs page (#140)
- A 10-second startup grace delay before the first search cycle gives co-located \*arr services time to become ready (#140)

---

## [1.0.5] - 2026-03-15

### Fixed

- Sonarr season-context missing search no longer re-searches the same season every cycle; cooldown and history are now keyed on a stable season identity instead of the rotating representative episode ID (#137)

---

## [1.0.4] - 2026-03-14

### Fixed

- Application `INFO`-level log messages (startup, search cycles, supervisor recovery) now appear in container stdout; previously only `WARNING`+ messages were visible because the root Python logger was never configured with the `--log-level` setting (#125)

---

## [1.0.3] - 2026-03-14

### Fixed

- Connection errors to `*arr` instances (e.g. during a cold-start race) now
  log at `WARNING` instead of `ERROR`, with a clear message including the
  instance name, URL, and retry interval (#119)
- The supervisor retries a failed connection every 30 seconds instead of
  waiting the full search interval, and logs an `INFO` recovery message once
  the instance is reachable again (#119)
- UI Logs page message for connection errors now reads `"Could not reach
<url>"` instead of the raw internal error string (#119)

---

## [1.0.2] - 2026-03-14

### Fixed

- Logs copy button now works on plain HTTP (LAN/IP access), not just HTTPS or
  localhost; `navigator.clipboard` remains the primary path in secure contexts,
  with a `textarea` + `document.execCommand('copy')` fallback for non-secure
  contexts (#115)

---

## [1.0.1] - 2026-03-14

### Fixed

- `PUID=0`/`PGID=0` now runs the container directly as root without dropping
  privileges, fixing a startup `PermissionError` on Proxmox LXC and other
  root-based Docker hosts (#111)
- Clearer diagnostic message when `/data` is not writable, pointing to
  PUID/PGID misconfiguration as the cause

### Changed

- README: document `PUID=0`/`PGID=0` use case for LXC/Proxmox environments
- README: add `docker run` quick-start for users who prefer it over Compose

---

## [1.0.0] - 2026-03-14

First stable public release.

### Added

#### Core

- Automated missing-media search engine for Radarr and Sonarr instances
- Episode-level search for Sonarr (`EpisodeSearch` + `episodeIds`) with optional
  season-context mode (`SeasonSearch`)
- Movie-level search for Radarr (`MoviesSearch` + `movieIds`)
- Cutoff-unmet search: separate pass for items below quality profile cutoff
- Per-item cooldown to avoid re-searching recently searched items
- Per-instance hourly API cap to limit indexer load
- Bounded multi-page scanning with per-pass page/candidate limits to prevent
  backlog starvation
- Background supervisor: one `asyncio.Task` per enabled instance with graceful
  10-second shutdown

#### Web UI

- Dark-themed responsive web interface (FastAPI + Jinja2 + HTMX + Tailwind CSS CDN)
- Live dashboard with instance status cards, stats grid, and run-now buttons
- HTMX-driven partial updates (no full-page reloads after initial load)
- Persistent shell navigation with smooth content transitions
- Settings page with modal-based instance CRUD (add/edit/delete)
- Filterable, searchable log viewer with row limits (10 to All)
- Multi-format log copy/export: TSV, Markdown, JSON, plain text
- Cycle-grouped log display with summary statistics

#### Authentication and Security

- Single-admin username + bcrypt password authentication (cost 12)
- Signed session tokens via itsdangerous
- CSRF double-submit cookie protection on all mutating endpoints
- Login brute-force rate limiter
- Fernet encryption for stored API keys (master key auto-generated on first run)
- SSRF guard: instance URL validation blocks localhost, loopback, link-local,
  and unspecified targets; allows RFC-1918 private ranges for Docker/LAN use
- Secure cookie support for HTTPS deployments (`HOUNDARR_SECURE_COOKIES`)
- Trusted proxy support for accurate client-IP detection (`HOUNDARR_TRUSTED_PROXIES`)
- API key masking in UI (sentinel `__UNCHANGED__` pattern)

#### Infrastructure

- Single-container Docker deployment (`python:3.12-slim`, `gosu` for PUID/PGID)
- Multi-arch container builds (amd64/arm64) via GitHub Actions
- Automated GHCR publishing on version tags
- Docker HEALTHCHECK via `/api/health` endpoint
- SQLite database via aiosqlite (schema version 4, auto-migration on startup)
- Log retention: startup purge plus periodic uptime purge of stale search log rows
- Click CLI with environment variable support for all configuration options

#### CI/CD

- Ruff linting and formatting checks
- mypy strict type checking
- Bandit SAST scanning
- pip-audit dependency vulnerability scanning
- Hadolint Dockerfile linting
- actionlint workflow linting
- pytest test suite (303 tests) with pytest-asyncio and respx HTTP mocking
