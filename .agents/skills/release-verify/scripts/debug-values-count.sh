#!/usr/bin/env bash
# Count statement-value lines in a debug-level container log, printing counts only.
# Usage: bash debug-values-count.sh CONTAINER
# The log is read straight from docker logs and never written anywhere: at debug level it can
# repeat the values Houndarr writes to its database. Pass: 0 statement lines (aiosqlite's
# "executing functools.partial(" form), 0 DEBUG lines carrying SQL statement text in any form
# (so a driver that changes its wording is still caught), and a nonzero control of Houndarr's
# other DEBUG lines.
# Exit: 0 PASS, 1 FAIL, 4 INCONCLUSIVE (no control lines: the container is not at debug level).

c="${1:?usage: bash debug-values-count.sh CONTAINER}"
stmt="$(docker logs "$c" 2>&1 | grep -cF 'executing functools.partial(')"
sql="$(docker logs "$c" 2>&1 | grep '^DEBUG:' | grep -ciE 'insert into |update [a-z_]+ set |delete from |select .+ from ')"
ctl="$(docker logs "$c" 2>&1 | grep '^DEBUG:' | grep -v -c -e 'functools.partial' -e 'operation .* completed')"
echo "statement-value lines: $stmt; DEBUG lines with SQL text: $sql; control, other DEBUG lines: $ctl"
if [ "$ctl" -eq 0 ]; then
  echo "debug-values: INCONCLUSIVE (no DEBUG control lines)"
  exit 4
fi
if [ "$stmt" -eq 0 ] && [ "$sql" -eq 0 ]; then
  echo "debug-values: PASS"
  exit 0
fi
echo "debug-values: FAIL"
exit 1
