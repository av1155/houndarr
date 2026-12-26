# API context for Houndarr

The files in this directory are the API reference when working on *arr integrations:

- `sonarr_openapi.json`
- `radarr_openapi.json`
- `whisparr_v2_openapi.json` (Sonarr-based, series/episode model)
- `whisparr_v3_openapi.json` (Radarr-based, movie/scene model)
- `lidarr_openapi.json`
- `readarr_openapi.json`

Guidelines:

- Treat the OpenAPI specs as the source of truth for endpoints, parameters, request bodies, and response schemas.
- Preserve existing app behavior unless it is inconsistent with the spec.
- Before changing integration behavior, inspect existing code in `src/` and related tests in `tests/`.
- When adding or changing API calls, align payloads and response handling with the spec.

---

The `API Snapshot Refresh` workflow fetches these every Monday:

https://raw.githubusercontent.com/Sonarr/Sonarr/develop/src/Sonarr.Api.V3/openapi.json
https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json
https://github.com/Whisparr/Whisparr/releases/latest/download/openapi.json
https://raw.githubusercontent.com/lidarr/Lidarr/develop/src/Lidarr.Api.V1/openapi.json
https://raw.githubusercontent.com/Readarr/Readarr/develop/src/Readarr.Api.V1/openapi.json

Whisparr v2 no longer keeps the file in its repository, so its spec comes from the latest
stable release. The Readarr repository is archived, so `readarr_openapi.json` doesn't
change anymore.

Whisparr v3 is refreshed by hand. Its releases come from
[Whisparr-Eros](https://github.com/Whisparr/Whisparr-Eros), which doesn't publish a spec, but
a running instance serves its own. `whisparr_v3_openapi.json` is from 3.6.5.1886. After saving
a newer one, update `WHISPARR_V3_SNAPSHOT_SHA256` in `tests/test_docs_api.py`:

```bash
curl --fail -H "X-Api-Key: <key>" http://localhost:6969/docs/v3/openapi.json \
  --output docs/api/whisparr_v3_openapi.json
```

See also: [arr-search-commands.md](arr-search-commands.md) for the confirmed upstream command
classes and POST body formats used by Houndarr's search engine.
