#!/usr/bin/env bash
# Quick tier: startup failures must exit with their code and message, never hang or keep running.
# Usage: bash exit-codes.sh   (no ports; under 1 minute)
# Exit 1: a data dir whose database is not SQLite, a reserved URL base, proxy auth with no header.
# Exit 3: a startup write the database refuses, on a copy of the previous tag's fixture (needs
# fixture-build.sh; reported NOT RUN without it). Last line: exit-codes: PASS|FAIL|INCONCLUSIVE.
# Exit: 0 PASS, 1 FAIL, 4 INCONCLUSIVE (a case was NOT RUN because its setup write failed).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-exits}" || exit 1

sfx="$(date -u +%H%M%S)"
fails=0
notrun=0
n=0
verdict_printed=0
finish() {
  rv_end_children
  # shellcheck disable=SC2046  # a list of ids
  docker stop -t 5 $(docker ps -q --filter "name=^/$(rv_n x)[0-9]+-$sfx\$") > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "exit-codes: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT
rv_image
case_run() {  # case_run LABEL WANT_CODE WANT_TEXT [docker run args]
  local label="$1" code="$2" text="$3" ctr ex found
  shift 3
  n=$((n + 1))
  ctr="$(rv_n "x$n-$sfx")"
  if ! rv_run "$ctr" -e TZ=UTC "$@" "$RV_IMAGE" > /dev/null; then
    echo "FAIL  $label: the container did not start"
    fails=$((fails + 1))
    return 1
  fi
  ex="$(rv_wait_exit "$ctr" 90)"
  found="$(rv_count "$ctr" "$text")"
  case "$ex" in
    "exited $code "*) [ "$found" -ge 1 ] && echo "PASS  $label: $ex, '$text' x$found" && return 0 ;;
  esac
  echo "FAIL  $label: $ex, '$text' x$found; last lines:"
  docker logs "$ctr" 2>&1 | tail -5 | sed 's/^/      /'
  fails=$((fails + 1))
  docker stop -t 5 "$ctr" > /dev/null 2>&1
}

bad="$(rv_n "x-notdb-$sfx")"
rv_vol "$bad" || exit 1
if rv_vsh "$bad" "yes 'this is not a database' | head -64 > /data/houndarr.db && chown 1000:1000 /data/houndarr.db"; then
  case_run not-sqlite 1 'file is not a database' -v "$bad:/data"
else
  echo "NOT RUN  not-sqlite: the non-database file could not be written"
  notrun=1
fi
case_run url-base-api 1 "HOUNDARR_URL_BASE '/api' starts with '/api'" -e HOUNDARR_URL_BASE=/api
case_run url-base-static 1 "HOUNDARR_URL_BASE '/static' starts with '/static'" -e HOUNDARR_URL_BASE=/static
case_run proxy-no-header 1 'HOUNDARR_AUTH_PROXY_HEADER is required when HOUNDARR_AUTH_MODE=proxy' -e HOUNDARR_AUTH_MODE=proxy

fx="$(rv_n "x-refuse-$sfx")"
if ! bash "$here/fixture-restore.sh" "$fx" > "$RV_TMP/exit-codes-restore.txt" 2>&1; then
  echo "NOT RUN  startup-write-refused: $(tail -1 "$RV_TMP/exit-codes-restore.txt")"
  notrun=1
elif ! rv_vx "$fx" "CREATE TRIGGER rv_refuse_start BEFORE INSERT ON search_log WHEN NEW.message LIKE 'Supervisor started%' BEGIN SELECT RAISE(ABORT, 'search_log write refused'); END;" > /dev/null; then
  echo "NOT RUN  startup-write-refused: the refusing trigger was not created"
  notrun=1
else
  case_run startup-write-refused 3 'search_log write refused' -v "$fx:/data" -e HOUNDARR_LOG_RETENTION_DAYS=0
fi

left="$(awk '$1 == "container" {print $2}' "$RV_CREATED" | grep -E "^$(rv_n x)[0-9]+-$sfx\$" | while read -r c; do
  rv_alive "$c" 2> /dev/null && echo "$c"
done)"
if [ -n "$left" ]; then
  echo "FAIL  still running: $left"
  fails=$((fails + 1))
else
  echo "PASS  nothing left running"
fi
verdict_printed=1
if [ "$fails" -gt 0 ]; then
  echo "exit-codes: FAIL ($fails)"
  exit 1
elif [ "$notrun" = 1 ]; then
  echo "exit-codes: INCONCLUSIVE (a case NOT RUN: fix what its line above names, then rerun)"
  exit 4
fi
echo "exit-codes: PASS"
