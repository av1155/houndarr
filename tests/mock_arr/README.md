# Mock *arr Server

A single-process FastAPI mock that pretends to be Sonarr, Radarr, Lidarr,
Readarr, Whisparr v2, and Whisparr v3. Built for end-to-end testing of
Houndarr's search engine: the response shapes match the live *arr APIs,
seeded data is deterministic, and POSTed search commands are captured for
later assertion.

## Why

The live test *arr instances at `10.0.10.106:*` only carry a handful of
records. Houndarr's random search algorithm has different behaviour
regimes depending on `total_pages` vs `_MAX_LIST_PAGES_PER_PASS = 5`,
and the test instances are too small to exercise the regime that real
users sit in. This mock fills the gap by giving every app hundreds of
items at startup, configurable from the CLI.

## Run

```
just mock-arr                              # default: 500 items per app, seed 42, port 9100
just mock-arr port=9200 items=2000 seed=7  # heavier load, different seed
.venv/bin/python -m tests.mock_arr.server --port 9100 --items 500
```

The root URL prints a summary of seeded counts:

```
curl -s http://127.0.0.1:9100/ | jq .
```

Each app is mounted at `/<app>/api/v{1,3}/...`:

| App          | Base URL                              | API version |
|--------------|---------------------------------------|-------------|
| Sonarr       | `http://127.0.0.1:9100/sonarr`        | v3 |
| Radarr       | `http://127.0.0.1:9100/radarr`        | v3 |
| Lidarr       | `http://127.0.0.1:9100/lidarr`        | v1 |
| Readarr      | `http://127.0.0.1:9100/readarr`       | v1 |
| Whisparr v2  | `http://127.0.0.1:9100/whisparr_v2`   | v3 |
| Whisparr v3  | `http://127.0.0.1:9100/whisparr_v3`   | v3 |

Any `X-Api-Key` value (or none) is accepted.

## Endpoints implemented

Every app:
- `GET  /api/v{N}/system/status`
- `GET  /api/v{N}/queue/status`
- `GET  /api/v{N}/queue/details` (lists the ids seeded via `/__queue__/{app}`)
- `GET  /api/v{N}/tag` (serves the tags set via `/__tags__/{app}`)
- `POST /api/v{N}/command`

Sonarr / Whisparr v2:
- `GET /api/v3/wanted/missing` (paginated, `monitored`, `sortKey`, `sortDirection`, `includeSeries`)
- `GET /api/v3/wanted/cutoff`
- `GET /api/v3/series`
- `GET /api/v3/episode?seriesId={id}`

Radarr:
- `GET /api/v3/wanted/missing`
- `GET /api/v3/wanted/cutoff`
- `GET /api/v3/movie`

Lidarr / Readarr (v1):
- `GET /api/v1/wanted/missing` (with `includeArtist` / `includeAuthor`)
- `GET /api/v1/wanted/cutoff`
- `GET /api/v1/{artist,album}` or `/api/v1/{author,book}`

Whisparr v3 (Houndarr doesn't read its `/wanted` endpoints, so the mock has none):
- `GET /api/v3/movie` (full library; Houndarr filters in memory)

Every `/wanted` page is sorted the way the real app sorts it, and the
envelope reports the key and direction actually used:
- A key no supported build accepts answers 500 (`no such column`).
- Sonarr and Whisparr v2 swap a key outside their newer allowlist for
  `episodes.airDateUtc`, so a bare `airDateUtc` comes back as
  `episodes.airDateUtc`.
- A missing `sortDirection` sorts descending.
- A missing `sortKey` falls back to the app's own order: id for Lidarr
  cutoff and both Readarr lists, release date for Lidarr missing,
  `episodes.airDateUtc` for Sonarr missing and Whisparr v2, sort title
  for Radarr. Sonarr cutoff answers 500, as Sonarr 3.0.10.1567 does.
- Readarr's cutoff list has one row per below-cutoff file, and its
  `totalRecords` counts rows. `--readarr-cutoff-files N` (or
  `SeedConfig.readarr_cutoff_files`) gives every cutoff-unmet book N
  files, so each fills N adjacent rows.

Debug:
- `GET /__commands__/{sonarr|radarr|lidarr|readarr|whisparr_v2|whisparr_v3}` returns
  every command POSTed to that app since launch. Useful for asserting
  what the engine actually dispatched during a cycle.
- `PUT /__queue__/{app}` with a JSON list of leaf ids (episode, movie,
  album, or book) sets what `/queue/details` reports; `GET /__queue__/{app}`
  returns those ids plus how many times `/queue/details` was read.
- `PUT /__tags__/{app}` with `{"tags": [{"id": 9, "label": "no-upgrade"}],
  "items": {"12": [9]}}` sets what `/tag` lists and which leaves carry
  which tag ids (Sonarr and Whisparr v2 leaves carry them on the embedded
  `series`, Lidarr on `artist`, Readarr on `author`). Each leaf holds its
  own copy of its parent, so list every leaf of a series, artist or author
  with the same tags, as a real *arr would report them. A Readarr library
  book has no `author`; its tags are on the `/author` row, which carries
  every tag any of that author's books has. Add
  `"status": 503` or `"html": true` to make `/tag` fail; either resets on
  the next PUT that omits it. `GET /__tags__/{app}` returns the setup plus
  how many times `/tag` was read.
- `PUT /__faults__/{app}` with `{"faults": [{"kind": "missing", "page": 2,
  "op": "leave", "sticky": true}]}` arms faults that change a `/wanted`
  list while it is being paged, the way an import, a new release or a
  database's tie order would. A fault fires on the request for that
  `kind`, `page` and `page_size` (250 unless given), once unless
  `sticky`. The ops are `leave`, `leave_unread`, `join`, `join_before`,
  `leave_join`, `tie_split` and `leave_after_records`; `wanted_page` in
  `_common.py` says what each does. Every op but `leave_after_records`
  needs `page` 2 or more, and an op with no item to act on does nothing.
  An empty list disarms them all. `GET /__faults__/{app}` returns the
  armed faults and one entry per fault that fired, naming the ids that
  left, joined, went unread or were served twice. Lidarr and Readarr
  also read `cutoff` pages of 250 during search cycles, so arm cutoff
  faults on those apps while no cycle runs.
- `POST /__reset__/{app}` clears the queue, tag and fault setup and puts
  the missing, cutoff and upgrade sets back as seeded.

## Wiring it into Houndarr

1. Start the mock: `just mock-arr items=500`
2. Start a Houndarr dev instance: `just dev` (uses `./data-dev`)
3. In the Houndarr UI, add six instances pointing at the mock URLs
   above. Any string works as the API key.
4. Enable random search order on whichever instance you want to study.
5. Watch the search log via `sqlite3 data-dev/houndarr.db` or the
   `/api/logs` route. Use the `/__commands__/{app}` debug endpoint to
   cross-check actual dispatch against the search log.

## Tuning record counts

The CLI takes a single `--items` knob that fans out to every app. To
study the small-library bias regime, drop `--items` low:

```
just mock-arr items=15  # forces N < 5 pages at pageSize=10
just mock-arr items=20  # N = 2 pages at pageSize=10
```

For per-app overrides, import `SeedConfig` from `tests.mock_arr.server`
and call `create_app(SeedConfig(...))` directly.

Seeded release dates rise with id, so storage order is already
oldest-first. Pass `--shuffle-dates` (or `SeedConfig(shuffle_dates=True)`)
to deal the same dates out in a seeded random order, which makes only a
correctly sorted request come back oldest-first.

## Determinism

`--seed` controls every RNG draw: leaf-id assignment, parent partitioning,
the missing/cutoff/upgrade split, and the within-leaves shuffle that
decides which records end up in which bucket. Two runs with the same
`--seed` and `--items` produce byte-identical responses.
