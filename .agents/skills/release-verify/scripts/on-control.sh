#!/usr/bin/env bash
# Full tier: run a setup scenario's script on the release whose faults are known: its guides, its
# image and an evidence folder of its own. A check that passes there too proves nothing.
# Usage: RV_AGENT_ID=<id> bash on-control.sh SCRIPT [ARGS...]   (bash on-control.sh proxies.sh chain)
# RV_CONTROL_TAG and RV_CONTROL_IMAGE of run.env name the release. Its docs go to $RV_TMP/docs-<tag>,
# the evidence to $RV_ART/control-<tag>. FAIL lines are expected; the scenario file names them.
# Exit: the script's own, or 2 when run.env names no control or its docs can't be read.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-control}" || exit 1
script="${1:?name a script of this folder}"
shift
[ -n "${RV_CONTROL_TAG:-}" ] && [ -n "${RV_CONTROL_IMAGE:-}" ] || { echo "run.env names no control" >&2; exit 2; }
docs="$RV_TMP/docs-$RV_CONTROL_TAG"
if [ ! -f "$docs/done" ]; then
  mkdir -p "$docs"
  git -C "$RV_WT" archive "$RV_CONTROL_TAG" website/docs | tar -x -C "$docs" && [ -d "$docs/website/docs" ] || exit 2
  touch "$docs/done"
fi
echo "control: $script $* on $RV_CONTROL_IMAGE with the docs of $RV_CONTROL_TAG"
export RV_AGENT_ID="$RV_AGENT" RV_IMAGE="$RV_CONTROL_IMAGE" RV_DOCS="$docs/website/docs" RV_ART="$RV_ART/control-$RV_CONTROL_TAG"
unset RV_LOG
exec bash "$here/$script" "$@"
