---
sidebar_position: 4
title: Admin Actions
description: Use Settings > Admin for security, API key, update, maintenance, and factory-reset actions.
---

import Image from '@theme/IdealImage';

# Admin actions

The Settings page groups every global administrative action inside the
**Admin** collapsible. Five sub-sections: Security, API key,
Updates, Maintenance, Danger zone.

<Image
img={require('@site/static/img/screenshots/houndarr-settings-admin.png')}
alt="The Houndarr Admin panel expanded under the Settings page, showing the Admin header with the subtitle Security, system, and maintenance settings, followed by the Security, API key, Updates, Maintenance, and Danger sub-sections"
/>

Everything below works the same under built-in auth and proxy / SSO
auth, with two exceptions noted inline.

## Security

Change the local admin password. The form uses the same show/hide
toggle, caps-lock indicator, strength meter, and confirm-password
match indicator you see on the `/login` and `/setup` pages, because
they share one module.

On success, the tab reloads. That is deliberate: the session
signing secret is rotated at the same time the password is written,
which invalidates every cookie signed with the old secret (other
tabs, other devices, a session you suspect was copied). The tab
that made the change is reissued a fresh cookie before the reload
so it stays signed in without any action from you.

The current-password check shares the same IP-scoped bucket as
`/login`. Five wrong entries in a minute return HTTP 429 until the
window rolls off, so a session-compromised attacker cannot
brute-force the current password through this form.

Behavior in proxy / SSO mode: the password form is hidden. Instead you
see a read-only "Signed in as `<username>`" card that echoes whatever
username your upstream proxy forwarded on the request. Credential
rotation is handled at the proxy layer (Authelia, Authentik,
oauth2-proxy, or whatever you're using); see [SSO / proxy
auth](/docs/guides/sso-proxy-auth).

## API key

Generate, rotate, or revoke the Houndarr API key used by external
read-only clients. Homepage uses this key to call `/api/v1/widget`
through the `X-Api-Key` header.

- **Generate key** creates the active Houndarr API key and shows the
  plaintext once. Copy it before closing the dialog.
- **Regenerate key** creates a replacement and invalidates the old key
  on the next request. Update external clients after copying the new
  value.
- **Revoke** deletes the active key. `/api/v1/widget` returns HTTP
  401 until a new key is generated.
- **Last used** updates after a successful widget request and shows
  `Never` before first use.

The API key lane works the same in built-in auth and proxy / SSO mode.
A browser session or proxy-auth header alone does not authorize
`/api/v1/widget`; the request must include the Houndarr API key.

See [API keys](/docs/reference/api-keys),
[Widget API](/docs/reference/widget-api), and
[Homepage Integration](/docs/guides/homepage-integration) for setup
and endpoint details.

## Updates

Controls for the release check and the What's new modal:

- **Automatically check for new releases** toggle. When enabled,
  Houndarr polls GitHub Releases once every 24 hours for the latest
  stable tag. The result renders inline under the toggle. Off on
  every install, so nothing reaches GitHub until you flip it on.
- **Check now** button. Forces an immediate poll regardless of the
  toggle state. Useful for one-off checks without enabling the
  background poll.
- **Show changelog after each update** toggle. When enabled, the
  What's new modal opens automatically the first time you load the
  Settings or Dashboard page after a version bump. When disabled,
  the modal stays silent and the last-seen version is silently
  advanced on every load so re-enabling later does not surface a
  backlog.
- **What's new** button. Opens the modal on demand, useful when you
  want to re-read what shipped without waiting for the next release.
- **Latest on GitHub ↗** link. Opens `CHANGELOG.md` on GitHub so the
  remote view is always one click away, independent of the image
  version you are on.

<Image
img={require('@site/static/img/screenshots/houndarr-changelog-modal.png')}
alt="The Houndarr What's New modal listing Added, Changed, and Fixed items from the latest release with a link to the full changelog on GitHub"
/>

## Maintenance

Two neutral actions. Both pop a confirmation dialog before firing; no
typed phrase required.

### Reset all instance settings

Reverts every instance's policy columns to defaults:

- Missing search toggle (turned back on)
- Cadence (batch size, sleep interval, hourly cap, cooldown days)
- Post-release grace, hot retry, and queue backpressure limits
- Cutoff search settings (enabled / batch / cooldown / cap)
- Upgrade search settings (enabled / batch / cooldown / cap / series
  window)
- Per-app search modes (Sonarr / Lidarr / Readarr / Whisparr v2)
- Allowed search window and search order
- Pagination cursors (missing, cutoff) and upgrade-pool offsets

Identity stays put: each instance keeps its name, type, URL, encrypted
API key, enabled flag, and the monitored/unreleased snapshot counts
that feed the Dashboard.

Tag filters keep their values too, per-pass excludes included, so a
reset never starts searching items you filtered out.

Nothing else is touched. Cooldown rows and the `search_log` table are
left alone so an accidental click does not flood your indexers on the
next cycle. A cooldown on a whole season, artist or author only counts
while searches work that way, and the reset puts the search modes back
to their defaults.

A single info row is written to the Logs page so you can tell when
the reset happened; turn off **Hide system** there to see it.

If the reset fails, no instance changes: the panel shows an error and
the container logs have the cause. After a successful reset the
instance table shows the new values right away.

### Clear all logs

Empties the `search_log` table (what the Logs page displays).
A single breadcrumb row is inserted with the truncate ("Audit log
cleared by admin (N rows removed)") so the wipe is itself visible;
turn off **Hide system** on the Logs page to see it.
Cooldowns, settings, and instances are not touched. If the clear
fails, every row stays and the panel shows an error.

The search counts on the dashboard and the hourly caps are read from
the log, so both start again at zero.

The log also tells Houndarr which pass searched a season, artist, or
author last. After a clear, one that the upgrade pass searched no
longer holds back the missing and cutoff passes.

## Danger zone

### Factory reset Houndarr

Returns Houndarr to its first-run state. Specifically:

1. The background supervisor is stopped.
2. `houndarr.db` (plus `-wal` and `-shm`), and the master-key file,
   are deleted from the data directory.
3. A fresh empty schema is initialised, a new master key is generated,
   and the in-memory auth caches are cleared.
4. A fresh supervisor is started (with zero instances, so no cycles).

You are redirected to the setup page (built-in auth) or the dashboard
(proxy auth, since `/setup` is not reachable in that mode).

The confirmation flow demands two factors:

| Mode        | Factor 1     | Factor 2                                               |
| ----------- | ------------ | ------------------------------------------------------ |
| Built-in    | Type `RESET` | Current admin password                                 |
| Proxy / SSO | Type `RESET` | Type your proxy username (echoed from the auth header) |

In built-in mode the password check shares the IP-scoped bucket used
by `/login`. Five wrong entries in a minute lock the form out with
HTTP 429 until the window clears, so a stolen session cookie cannot
be used to brute-force its way into a destructive action.

A failure during the in-process re-init (extremely rare) exits the
container so your orchestrator can restart it. The database and master
key are already deleted at that point, so on boot the empty data
directory triggers the normal first-run flow.

Because the database is wiped, the only audit trail for a factory
reset is the stderr log entry (includes the username and the request
IP). Save those container logs if you need the history later.

## If you just wanted a fresh start

If you want defaults without losing the data:

- Use **Reset all instance settings** to wipe only the policy
  configuration (keeps your connections and history).
- Use **Clear all logs** to only empty the Logs page.
- Reach for **Factory reset** only when you want the on-disk database
  and master key gone.

See [Instance settings](/docs/reference/instance-settings) for the
field-by-field defaults that a policy reset restores to.
