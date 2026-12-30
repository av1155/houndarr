---
sidebar_position: 6
title: From Source
description: Run Houndarr from a local Python checkout for development or contributor work.
---

# Install from Source

For contributor work, or to run Houndarr outside Docker, build from
a local Python checkout. End users should prefer
[Install with Docker Compose](/docs/guides/installation/docker-compose)
or [Install on Unraid](/docs/guides/installation/unraid); this page
is for development.

## Prerequisites

- Python 3.13 or 3.14 (on 3.15, some packages need a C compiler). uv
  downloads 3.14 when it is missing
- [uv](https://docs.astral.sh/uv/) (preferred) or pip
- Node.js 22.14 or later
- pnpm 11 or later (via `corepack enable`, with `sudo` when Node.js is
  installed for the whole system; Node.js 25 and later need
  `npm install -g corepack` first)

## Setup

```bash
# Clone the repository
git clone https://github.com/av1155/houndarr.git
cd houndarr

# Create the Python virtual environment and install runtime + dev deps.
# uv reads pyproject.toml + uv.lock and installs the PEP 735 `dev` group
# by default.
uv sync --python 3.14

# Compile the Tailwind + daisyUI CSS bundle
corepack enable
pnpm install --frozen-lockfile
pnpm run build-css

# Run in development mode
uv run houndarr --data-dir ./data-dev --dev
```

The dev server listens on `http://localhost:8877`.

### With pip

In place of `uv sync`:

```bash
python3.14 -m venv .venv # or python3.13
.venv/bin/pip install -e .
```

Keep the `-e`: a plain `pip install .` leaves out the CSS bundle.
Start Houndarr with
`.venv/bin/houndarr --data-dir ./data-dev --dev`.

## Rebuild the CSS bundle

Re-run `pnpm run build-css` after pulling commits that change
`src/houndarr/static/css/` or `src/houndarr/templates/`. Houndarr
refuses to start without the compiled bundle and prints the same
command in the log.

## Development mode

Passing `--dev` enables:

- Auto-reload on code changes
- The FastAPI Swagger UI at `/api/docs`, once you are signed in

Do not run with `--dev` in production.
