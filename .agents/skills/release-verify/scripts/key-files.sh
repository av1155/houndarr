#!/usr/bin/env bash
# Full tier: start Houndarr on a damaged master key file, and on one saved again by hand.
# Usage: bash key-files.sh   (no ports, no mock; about a minute)
# Every form of key-file.py gets its own copy of the previous tag's fixture, not yet upgraded, so
# a refused start must also leave the old schema alone, and a good one opens keys across the
# upgrade.
# Pass rule, damaged (empty, text, blanks, cut): exited 1, the damaged-key line once and as the
# only CRITICAL line, no traceback, no database opened, and the same bytes in the database and
# the key file. A copy with one changed row must hash differently.
# Saved again (bom, quotes, standard, stray): the server starts and stops with 0, says nothing
# about the key, starts a loop per enabled instance, opens every stored API key and leaves the
# file as it was. "alone refuses" in the line shows that the form needed Houndarr's own reading.
# Exit: 0 PASS, 1 FAIL. Last line: key-files: PASS|FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-key-files}" || exit 1

sfx="$(date -u +%H%M%S)"
base="$(rv_n "keyfile-$sfx")"
fails=0
verdict_printed=0
finish() {
  rv_end_children
  docker stop -t 10 "$base"-{empty,text,blanks,cut,bom,quotes,standard,stray} > /dev/null 2>&1
  [ "$verdict_printed" = 1 ] || echo "key-files: FAIL (a setup step failed; see the lines above)"
}
trap finish EXIT

judge() {  # judge NAME OBSERVED WANT
  if [ "$2" = "$3" ]; then echo "PASS  $1: $2"; else echo "FAIL  $1: $2 (want $3)"; fails=$((fails + 1)); fi
}
key_file() { docker run --rm -i -v "$1:/data" --entrypoint python "$RV_IMAGE" - "$2" < "$RV_BIN/key-file.py"; }
bytes() { rv_vsh "$1" 'cd /data && cat houndarr.db houndarr.db-wal houndarr.masterkey 2> /dev/null | sha256sum'; }
boot() { rv_run "$1" --network none -e TZ=UTC -e HOUNDARR_LOG_RETENTION_DAYS=0 -v "$1:/data" "$RV_IMAGE" > /dev/null; }

bash "$here/fixture-restore.sh" "$base" || exit 1
enabled="$(rv_vq "$base" 'SELECT COUNT(*) n FROM instances WHERE enabled = 1' | jq -r '.[0].n')"
total="$(rv_vq "$base" 'SELECT COUNT(*) n FROM instances' | jq -r '.[0].n')"
rv_vcopy "$base" "$base-changed" || exit 1
rv_vcopy "$base" "$base-same" || exit 1
rv_vx "$base-changed" "UPDATE instances SET batch_size = batch_size + 1 WHERE id = 1" > /dev/null || exit 1
judge "the byte check sees one changed row" "$([ "$(bytes "$base-changed")" = "$(bytes "$base-same")" ] && echo no || echo yes)" yes

for x in empty text blanks cut bom quotes standard stray; do
  rv_vcopy "$base" "$base-$x" || exit 1
  key_file "$base-$x" "$x" || exit 1
done
for x in empty text blanks cut; do
  c="$base-$x"
  before="$(bytes "$c")"
  boot "$c" || exit 1
  rv_wait_exit "$c" 60 > /dev/null
  judge "$x: refused" \
    "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$c"), damaged $(rv_count "$c" 'is damaged: it does not hold a'), advice $(rv_count "$c" 'Restore it from a backup, or delete it so Houndarr'), critical $(docker logs "$c" 2>&1 | grep -c '^CRITICAL:'), traceback $(rv_count "$c" Traceback), database ready $(rv_count "$c" 'Database ready at')" \
    "exited 1, damaged 1, advice 1, critical 1, traceback 0, database ready 0"
  judge "$x: the files" "$([ "$(bytes "$c")" = "$before" ] && echo same || echo changed)" same
  rv_logs "$c" "key-file-$x"
done
for x in bom quotes standard stray; do boot "$base-$x" || exit 1; done
for x in bom quotes standard stray; do
  c="$base-$x"
  rv_wait "$c" 'Uvicorn running on' 60 > /dev/null
  docker stop -t 10 "$c" > /dev/null
  judge "$x: started" \
    "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$c"), loaded $(rv_count "$c" 'Master key loaded from'), damaged $(rv_count "$c" 'is damaged: it does not hold a'), generated $(rv_count "$c" 'No master key file at'), can't open $(rv_count "$c" 'cannot be decrypted with'), loops $(rv_count "$c" 'Supervisor: started task for instance')" \
    "exited 0, loaded 1, damaged 0, generated 0, can't open 0, loops $enabled"
  judge "$x: every key opens" "$(key_file "$c" read)" \
    "cryptography alone refuses the file; $total of $total keys open; file unchanged"
  rv_logs "$c" "key-file-$x"
done

verdict_printed=1
if [ "$fails" -gt 0 ]; then
  echo "key-files: FAIL ($fails)"
  exit 1
fi
echo "key-files: PASS"
