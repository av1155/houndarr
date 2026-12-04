#!/usr/bin/env bash
# Build the image under test (or another commit's, to confirm a failure) and record it for cleanup.
# Usage: bash image-build.sh [CONTEXT_DIR [TAG]]   (defaults: $RV_WT, $RV_IMAGE)
# The build pulls the pinned base image and runs pnpm, apt-get and pip inside; setup allows that.
# Prints the image id and what it reports: VERSION, Python, SQLite, the user it starts as.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-image}" || exit 1

ctx="${1:-$RV_WT}"
tag="${2:-$RV_IMAGE}"
case "$tag" in
  "$RV_IMAGE" | "$RV_IMAGE"-*) ;;
  *) echo "image-build: TAG must be $RV_IMAGE or start with $RV_IMAGE-, since cleanup removes it" >&2; exit 2 ;;
esac
if [ -e "$ctx/.git" ]; then
  commit="commit $(git -C "$ctx" rev-parse --short HEAD 2> /dev/null)"
else
  commit="no git metadata"
fi
echo "build $tag from $ctx ($commit) started $(rv_now)"
rv_track image "$tag"
log="$RV_ART/logs/image-build-${tag##*:}.log"
docker build -t "$tag" "$ctx" > "$log" 2>&1 || {
  tail -20 "$log"
  echo "image-build: FAILED"
  exit 1
}
echo "built $(rv_now): $(docker image inspect -f '{{.Id}}' "$tag" | cut -c8-19)"
docker image inspect "$tag" | jq -c '.[0].Config | {User, Entrypoint, Cmd, Healthcheck: .Healthcheck.Test}'
docker run --rm --entrypoint cat "$tag" /app/VERSION | sed 's/^/VERSION /'
docker run --rm --entrypoint python "$tag" -c 'import sqlite3, sys; print("python", sys.version.split()[0], "sqlite", sqlite3.sqlite_version)'
