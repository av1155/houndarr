---
sidebar_position: 2
title: Docker
description: Pull the Houndarr Docker image and run it with docker run or Docker Compose.
---

# Install with Docker

The Docker image lives on GitHub Container Registry (GHCR) at
`ghcr.io/av1155/houndarr`.

## Docker (recommended)

Pull the latest image:

```bash
docker pull ghcr.io/av1155/houndarr:latest
```

Or pin to a specific version from the
[releases page](https://github.com/av1155/houndarr/releases):

```bash
docker pull ghcr.io/av1155/houndarr:v1.14.0
```

Available architectures: `linux/amd64` and `linux/arm64`.

See [Install with Docker Compose](/docs/guides/installation/docker-compose)
for a complete Compose example, or
[Install from source](/docs/guides/installation/from-source) for the
Python development path.

## Updating

Everything Houndarr keeps is in the data folder, so a new container
carries on where the old one stopped.
[Back up the folder](/docs/guides/backup-and-restore) first. If you
pinned a version, put the new one in your Compose file or command.

### Docker Compose

In the folder that holds your `docker-compose.yml`:

```bash
docker compose pull
docker compose up -d
```

### `docker run`

```bash
docker pull ghcr.io/av1155/houndarr:latest
docker stop houndarr
docker rm houndarr
```

Then run the `docker run` command you started Houndarr with again.
With Podman, write `podman` in place of `docker`.

### Unraid

On the **Docker** tab, click **Check for Updates**, then
**apply update** in Houndarr's row.

### Kubernetes

See [Kubernetes](/docs/guides/installation/kubernetes#updating) or
[Helm](/docs/guides/installation/helm#upgrading).

## Synology

Create the `data` folder next to your `docker-compose.yml` before the
first start, in File Station or with `mkdir data`. Synology's Docker
doesn't create it and stops with
`Bind mount failed: '<folder>' does not exist`.

## Podman

The [`docker run` command](/docs/guides/installation/docker-compose#using-docker-run)
works with `podman` in place of `docker`, once the data folder exists.
On systems with SELinux, such as Fedora and RHEL, add `:Z` to the folder:
`-v /path/to/data:/data:Z`.

Rootless Podman stops the container when you log out and leaves it off
after a reboot. To keep Houndarr running, use `--restart always` in
place of `--restart unless-stopped`, and run this once as the user who
owns the container:

```bash
sudo loginctl enable-linger $USER
systemctl --user enable podman-restart.service
```

## Container details

| Property | Value |
|----------|-------|
| Image | `ghcr.io/av1155/houndarr` |
| Default port | `8877` |
| Data volume | `/data` |
| Health check | `GET /api/health` |
| User | `PUID` and `PGID`, `1000:1000` by default |

The container starts as root only to perform PUID/PGID file
ownership remapping, then drops to that user via `gosu` before
starting the application. With `PUID=0` it stays root. See
[Security Overview: Container security posture](/docs/security/overview#container-security-posture)
for the full trust model.

## Which *arr versions work?

Houndarr talks to your *arr instances through their REST APIs. For
the tested version matrix and Readarr-fork compatibility, see
[Compatibility](/docs/reference/compatibility).
