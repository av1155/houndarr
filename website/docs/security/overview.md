---
sidebar_position: 1
title: Security Overview
description: What Houndarr protects, what it does not, and how to harden a deployment.
---

# Security Overview

This page covers Houndarr's outbound behavior, its container
security posture, and a hardening checklist for production installs.
For credential internals (Instance API key encryption, Houndarr API key
hashing, session handling) see
[Credential Handling](/docs/security/credential-handling). For the
formal security boundary (what is in scope, what is not) see
[Threat Model](/docs/security/threat-model). For independent audit
results see [Audit](/docs/security/audit).

If you find a discrepancy between this page and the code,
[report it](https://github.com/av1155/houndarr/security/advisories/new).

## Does Houndarr call home by default?

**No.** By default, the Houndarr server makes zero outbound
connections to any developer, analytics, telemetry, or third-party
service. No version polling, no usage reporting, no crash reporting,
no beacons.

The only optional exception is the Admin release check. When
**Automatically check for new releases** is enabled, or when you select
**Check now**, Houndarr requests the latest release metadata from
`https://api.github.com/repos/av1155/houndarr/releases/latest`.

### What the server connects to

Only your own *arr instances (Radarr, Sonarr, Lidarr, Readarr,
Whisparr), over their standard REST API (v3 for Radarr / Sonarr /
Whisparr, v1 for Lidarr / Readarr). Each request carries:

- `X-Api-Key`: the Instance API key you configured
- `Accept: application/json`
- Standard API parameters (pagination, command IDs)

Nothing about Houndarr, your config, or your usage appears in those
requests. The server's only HTTP client library is `httpx`.

### What the server does not connect to

- No analytics, error tracking, or telemetry services
- No developer-controlled servers
- No package registries
- No update servers unless the Admin release check is enabled or run manually

### Browser-side external resources

The web UI serves its compiled CSS and HTMX from Houndarr's own
`/static/*` assets. The compiled stylesheet imports Google Fonts, so
your browser may request font CSS and font files from Google. The UI
falls back to system fonts if those requests fail.

A footer link to the Houndarr GitHub repository is present in the UI
but only loads when clicked.

## Container security posture

### Non-root execution

The Docker container starts as root only to perform PUID/PGID
remapping. After remapping, the entrypoint uses `gosu` to drop to
the user in `PUID` and `PGID` before exec-ing the application. The
Houndarr process itself runs as root only if you set `PUID=0`, as on
[LXC and Proxmox hosts](/docs/reference/environment-variables#lxc--proxmox--root-based-hosts).

### No added capabilities

The Dockerfile does not add Linux capabilities. It does not use
`--privileged` or `CAP_ADD`.

### PUID / PGID

`PUID` and `PGID` environment variables default to `1000` and remap
file ownership. This matches the pattern used by Linuxserver.io and
similar self-hosted images. Unraid users have different defaults
(`99` / `100`); see
[Install on Unraid](/docs/guides/installation/unraid#puid--pgid).

### Explicit non-root mode

When your container runtime starts the process as a non-root user
(via `user:` in Docker Compose or `securityContext.runAsUser` in
Kubernetes), the entrypoint detects this and skips PUID/PGID
remapping. The application runs directly as the specified UID/GID.

In this mode:

- `PUID` and `PGID` are ignored (a warning is logged when they
  differ from defaults).
- `/data` must be writable by the runtime UID/GID. For bind mounts,
  pre-create and `chown` the host directory. For Kubernetes, use
  `fsGroup`.
- `cap_drop: [ALL]` is safe because no privileged operations occur.
- Existing files (`houndarr.db`, `houndarr.db-wal`, `houndarr.db-shm`,
  `houndarr.masterkey`) must be owned by the runtime UID/GID. When
  migrating from the default compat mode, `chown -R` the data
  directory first.

The entrypoint validates `/data` permissions at startup and exits
with an actionable error message when the directory is not writable
or existing files are not accessible.

:::note[Rootless container engines]

This mode supports running the container process as non-root. It
does not guarantee compatibility with every rootless container
engine or storage backend combination. For rootless Podman, the
default compat mode with PUID/PGID already works via user namespace
mapping; [Podman](/docs/guides/installation/docker#podman) says how to
keep the container running after a logout or reboot.

:::

### Public and key-gated API routes

The Docker `HEALTHCHECK` polls `http://localhost:8877/api/health`
inside the container, with the port from `HOUNDARR_PORT` if you set
one. `/api/health` is intentionally public and returns only
`{"status": "ok"}`.

`/api/v1/widget` is different: it is an external dashboard endpoint
gated by the Houndarr API key. Session cookies and proxy-auth headers
do not authorize it. Clients must send `X-Api-Key` with the current
Houndarr API key.

See [API keys](/docs/reference/api-keys) and
[Widget API](/docs/reference/widget-api) for the key lifecycle and
response contract.

## Deployment hardening checklist

- [ ] Run behind a reverse proxy with TLS termination
- [ ] Set `HOUNDARR_SECURE_COOKIES=true`
- [ ] Set `HOUNDARR_TRUSTED_PROXIES` to your proxy's own IP (see
      [Trusted proxies](/docs/guides/reverse-proxy#trusted-proxies))
- [ ] Do not expose port 8877 directly to the internet without a
      proxy
- [ ] Do not run with `--dev` in production (it adds the Swagger UI
      at `/api/docs`)
- [ ] Back up the `/data` volume regularly (see
      [Backup and Restore](/docs/guides/backup-and-restore))
- [ ] Restrict file permissions on the data directory to the
      container user
- [ ] Keep the Docker image updated for security patches

When using proxy auth mode (`HOUNDARR_AUTH_MODE=proxy`):

- [ ] List only that one IP in `HOUNDARR_TRUSTED_PROXIES`, since every
      address in it can sign in under any name
- [ ] Confirm port 8877 is not reachable without going through the
      authenticating proxy (direct access bypasses SSO)
- [ ] Verify your proxy strips or overwrites the auth header from
      client requests before forwarding (all major SSO proxies do
      this by default)
- [ ] Do not expose Houndarr behind a proxy that lets non-admin
      users through. Every authenticated request in proxy mode can
      trigger the [Admin actions](/docs/guides/admin-actions),
      including factory reset.
