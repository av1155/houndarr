---
sidebar_position: 5
title: Compatibility
description: Tested *arr versions and Readarr-fork compatibility for Houndarr.
---

# Compatibility

Houndarr talks to your *arr instances through their REST APIs (v3
for Radarr, Sonarr, and Whisparr; v1 for Lidarr and Readarr). The
table below lists the versions currently tested against.

## Tested versions

| Application | API version | Tested with |
|-------------|-------------|-------------|
| Radarr | v3 | 7.1.2.11103 |
| Sonarr | v3 | 4.0.20.3014 |
| Lidarr | v1 | 3.1.6.5079 |
| Readarr | v1 | 0.4.21.182 (Bookshelf), 0.9.1000 (Chaptarr) |
| Whisparr v2 | v3 | 2.3.0.455 |
| Whisparr v3 | v3 | 3.6.5.1886 |

Whisparr v2 and v3 are separate applications with different APIs.
v2 is Sonarr-based (studio / episode model, Docker:
`ghcr.io/hotio/whisparr:latest`). v3 is Radarr-based (scene / movie
model, Docker: `ghcr.io/hotio/whisparr:v3`). Select the matching
instance type in Houndarr.

Any version that exposes the same API (v3 or v1 depending on the
app) should work. When you test a connection, Houndarr reads the
`appName` and `version` from the instance's system/status endpoint
and verifies it matches the type you selected. For Whisparr, it
also detects v2 / v3 version mismatches.

## Readarr forks

The original Readarr project was discontinued in June 2025.
Community forks that use the same v1 API are expected to work when
configured as type **Readarr**:

- [Bookshelf](https://github.com/pennydreadful/bookshelf)
- [Chaptarr](https://github.com/Chaptarr/chaptarr), which calls itself
  beta software
- [Faustvii's Readarr](https://github.com/Faustvii/Readarr)

Chaptarr keeps ebooks and audiobooks in one app, and one Houndarr
instance searches both. To give each format its own schedule, add two
instances with the URLs `http://chaptarr:8789/readarr/hc/ebook` and
`http://chaptarr:8789/readarr/hc/audiobook`.

[rreading-glasses](https://github.com/blampe/rreading-glasses) is a
metadata server that these forks can use. Houndarr never connects to
it, so keep pointing the instance at the fork itself.

Forks that return an unrecognized `appName` in their system / status
response still connect; the type check only rejects known
mismatches (for example pointing a "Radarr" config at a Sonarr
URL).
