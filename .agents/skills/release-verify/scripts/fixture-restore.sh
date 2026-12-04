#!/usr/bin/env bash
# Unpack a fixture tarball into a new named volume, recorded for cleanup.
# Usage: bash fixture-restore.sh VOLUME [TAG]   (TAG defaults to RV_PREV_TAG)
# Refuses a volume that exists: docker volume create would reuse it silently.
# Run every container or dry run on the result with HOUNDARR_LOG_RETENTION_DAYS=0, so the
# fixture's age cannot purge its rows. Warns when this run's RV_PASS is not the password the
# fixture was set up with (the manifest's admin_password_sha256): logins on it then fail.
# Exit: 0 restored, 1 failed, 3 no fixture (build it first).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-fixture}" || exit 1

vol="${1:-}"
tag="${2:-$RV_PREV_TAG}"
tgz="$RV_FIXTURES/$tag-lived.tgz"
manifest="$RV_FIXTURES/$tag-lived.json"
[ -n "$vol" ] || { echo "usage: bash fixture-restore.sh VOLUME [TAG]" >&2; exit 2; }
if [ ! -f "$tgz" ] || [ ! -f "$manifest" ]; then
  echo "no fixture for $tag in $RV_FIXTURES; build it with fixture-build.sh (setup.md)"
  exit 3
fi
want="$(jq -r .sha256 "$manifest")"
have="$(shasum -a 256 "$tgz" | cut -c1-64)"
[ "$want" = "$have" ] || { echo "fixture $tgz does not match its manifest's sha256; rebuild it"; exit 1; }
built_pass="$(jq -r '.admin_password_sha256 // empty' "$manifest")"
this_pass="$(printf '%s' "$RV_PASS" | shasum -a 256 | cut -c1-64)"
if [ -z "$built_pass" ]; then
  echo "WARNING  the $tag manifest records no admin_password_sha256; a login other than 303 on it means it was set up with another run's RV_PASS"
elif [ "$built_pass" != "$this_pass" ]; then
  echo "WARNING  this run's RV_PASS is not the password the $tag fixture was set up with; logins on it fail (setup.md, Fixtures)"
fi
rv_vol "$vol" || exit 1
docker run --rm -v "$vol:/data" -v "$RV_FIXTURES:/in:ro" --entrypoint tar "$RV_IMAGE" \
  -xzf "/in/$tag-lived.tgz" -C /data || exit 1
echo "restored $tag fixture into $vol: $(jq -c '{schema, built_at, image_id: .image_id[7:19], counts}' "$manifest")"
