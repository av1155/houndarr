#!/usr/bin/env bash
# Full tier (upgrade, rollback, long-jump): did a later volume keep every log row, cooldown,
# setting, instance and API key of an earlier one? db-same.py names what each printed line means.
# Usage: RV_AGENT_ID=<caller's agent id> bash db-same.sh EARLIER LATER LABEL
#   EARLIER, LATER  stopped volumes; both are mounted read-only and stay unchanged
#   LABEL           names the saved output, $RV_ART/logs/LABEL.txt
# Prints ids, column names and counts, never a key or a settings value. Rows that only LATER has
# are not listed. Last line: db-same: SAME | DIFFERENCES, explain each | CONTROL FAILED.
# Exit: 0 same, 1 differences or it could not run, 2 bad usage, 3 a control failed.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-dbsame}" || exit 1

[ "$#" -eq 3 ] || { echo "usage: bash db-same.sh EARLIER LATER LABEL" >&2; exit 2; }
for v in "$1" "$2"; do _rv_has_vol "$v" || exit 2; done
out="$RV_ART/logs/$3.txt"
echo "# $1 against $2 at $(rv_now)" > "$out"
docker run --rm -i -v "$1:/a:ro" -v "$2:/b:ro" --entrypoint python "$RV_IMAGE" - \
  < "$RV_BIN/db-same.py" >> "$out" 2>&1
rc=$?
cat "$out"
exit "$rc"
