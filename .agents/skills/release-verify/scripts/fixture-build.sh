#!/usr/bin/env bash
# Build a lived-in database on an old release and export it as a reusable fixture.
# Usage, one phase per Bash call, in this order, with the same TAG and the same RV_AGENT_ID for
# every phase (the lock is released only under the id that took it):
#   bash fixture-build.sh start|age|outage|export [TAG [IMAGE]]   (defaults: RV_PREV_TAG, RV_PREV_IMAGE)
# start keeps IMAGE for the later phases. age and outage can take 8 minutes: start them with
# run_in_background.
# start: mock under the alias fixture-mock, the old image on a new volume at port offset
#        ${RV_FIXTURE_OFFSET:-3}, setup with RV_PASS, 9 instances: one per type, Creds (Sonarr,
#        user rvuser and password rvfixture), Creds Empty (Radarr, the same password with an
#        empty user name) and Disabled (Radarr, disabled), each with a key of its own, so that a
#        key that ends up on another instance shows. age: about 3 cycles. outage: one
#        Could not reach row, then recovery. export: docker stop -t 30, then an atomic tarball
#        and manifest in $RV_FIXTURES/<TAG>-lived.{tgz,json}, under the fixture-<TAG> lock.
# The manifest records admin_password_sha256, the sha256 of the RV_PASS the fixture was set up
# with; fixture-restore.sh warns when a run's RV_PASS differs. Names carry a build id, so a
# rebuild in the same run never meets the first build's objects.
# Needs $RV_IMAGE built (it runs the mock and the database helpers). Holds test credentials
# only; keep the tarball local. When the fixture exists, start builds nothing and the later
# phases refuse to run; REBUILD=1 on start replaces it. A start that fails or is killed after
# taking the lock releases it and forgets the build; a later phase that fails keeps it, and
# unlock.sh under the same RV_AGENT_ID releases it to give the build up.
# Exit: 0 done, 1 failed, 2 bad usage, 3 lock held or image missing (NEEDS_USER).

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-fixture}" || exit 1

phase="${1:-}"
tag="${2:-$RV_PREV_TAG}"
img="${3:-$RV_PREV_IMAGE}"
off="${RV_FIXTURE_OFFSET:-3}"
case "$off" in
  '' | *[!0-9]*) echo "RV_FIXTURE_OFFSET must be an offset from 0 to $RV_PORT_LAST" >&2; exit 2 ;;
esac
[ "$off" -le "$RV_PORT_LAST" ] || { echo "RV_FIXTURE_OFFSET must be an offset from 0 to $RV_PORT_LAST" >&2; exit 2; }
slug="$(printf '%s' "$tag" | tr -c 'a-z0-9\n' '-')"
build="$RV_TMP/fx-$slug-build"
tgz="$RV_FIXTURES/$tag-lived.tgz"
manifest="$RV_FIXTURES/$tag-lived.json"
started="$RV_TMP/fx-$slug-started"

if [ "$phase" = start ]; then
  if [ -f "$tgz" ] && [ "${REBUILD:-0}" != 1 ]; then
    echo "fixture exists: $tgz ($(jq -c '{tag, schema, built_at}' "$manifest" 2> /dev/null)); nothing to build, so skip age, outage and export; REBUILD=1 replaces it"
    exit 0
  fi
  bid="$(date -u +%H%M%S)"
else
  bid=""
  [ ! -f "$build" ] || read -r bid img < "$build"
fi
net="$(rv_n "fx-$slug-$bid-net")"
mock="$(rv_n "fx-$slug-$bid-mock")"
vol="$(rv_n "fx-$slug-$bid")"
ctr="$(rv_n "fx-$slug-$bid-old")"
base="$(rv_url "$off")"
jar="$(rv_jar "fx-$slug")"

case "$phase" in
  age | outage | export)
    if [ -z "$bid" ] || ! docker container inspect "$ctr" > /dev/null 2>&1; then
      echo "fixture-build: no $tag build in progress (start first; start builds nothing when the fixture exists)"
      exit 1
    fi
    ;;
esac
case "$phase" in
  age | outage) rv_alive "$ctr" || exit 1 ;;
esac

enabled_ids() { rv_q "$ctr" "SELECT id FROM instances WHERE enabled = 1 ORDER BY id" | jq -r '.[].id'; }

case "$phase" in
  start)
    docker image inspect "$img" > /dev/null 2>&1 || { echo "NEEDS_USER: $img is not local; pulling it needs the user's yes"; exit 3; }
    docker image inspect "$RV_IMAGE" > /dev/null 2>&1 || { echo "build $RV_IMAGE first (quick.md, image)"; exit 3; }
    rv_lock "fixture-$slug" 0 || exit 3
    # A failed start forgets the build and frees the lock, so start can run again.
    trap 'rm -f "$build"; docker stop -t 10 "$ctr" > /dev/null 2>&1; rv_unlock "fixture-$slug"' EXIT
    echo "$bid $img" > "$build"
    mkdir -p "$RV_FIXTURES"
    rv_net "$net" || exit 1
    rv_mock "$mock" "$net" fixture-mock --items 200 --seed 42 > /dev/null || exit 1
    rv_vol "$vol" || exit 1
    rv_run "$ctr" --network "$net" -p "$(rv_port "$off"):8877" -e TZ=UTC -v "$vol:/data" "$img" > /dev/null || exit 1
    rv_now > "$started"
    rv_wait "$ctr" 'Application startup complete' 120 || exit 1
    echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
    for spec in "Sonarr sonarr random" "Radarr radarr chronological" "Lidarr lidarr random" \
      "Readarr readarr random" "Whisparr-v2 whisparr_v2 random" "Whisparr-v3 whisparr_v3 random"; do
      set -- $spec
      echo "add $1: $(rv_add "$base" "$jar" "$1" "$2" "http://fixture-mock:9100/$2" "$3")"
    done
    echo "add Creds: $(rv_add "$base" "$jar" Creds sonarr 'http://rvuser:rvfixture@fixture-mock:9100/sonarr' random rv-sonarr-key-creds)"
    echo "add Creds Empty: $(rv_add "$base" "$jar" 'Creds Empty' radarr 'http://:rvfixture@fixture-mock:9100/radarr' random rv-radarr-key-creds)"
    echo "add Disabled: $(rv_add "$base" "$jar" Disabled radarr http://fixture-mock:9100/radarr random rv-radarr-key-off)"
    off_id="$(rv_q "$ctr" "SELECT id FROM instances WHERE name = 'Disabled'" | jq -r '.[0].id')"
    echo "toggle Disabled (id $off_id): $(rv_req POST "$base" "$jar" "/settings/instances/$off_id/toggle-enabled")"
    rv_q "$ctr" "SELECT id, name, type, enabled FROM instances ORDER BY id" | jq -c '.[]'
    shape="$(rv_q "$ctr" "SELECT COUNT(*) n, SUM(enabled = 0) off FROM instances" | jq -r '"\(.[0].n) \(.[0].off)"')"
    [ "$shape" = "9 1" ] || { echo "start: want 9 instances with only Disabled off, got (count, off) $shape"; exit 1; }
    trap - EXIT
    ;;
  age)
    # About 3 cycles: every enabled instance logged, and 5 minutes since start (cap 8 minutes here).
    t0="$(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$(cat "$started")" +%s)"
    end=$((t0 + 300))
    cap=$(($(date -u +%s) + 480))
    while :; do
      rv_alive "$ctr" || exit 1
      logged="$(rv_q "$ctr" "SELECT COUNT(DISTINCT instance_id) n FROM search_log WHERE instance_id IN (SELECT id FROM instances WHERE enabled = 1)" | jq -r '.[0].n')"
      want="$(enabled_ids | grep -c .)"
      now="$(date -u +%s)"
      if [ "$logged" -ge "$want" ] && [ "$now" -ge "$end" ]; then break; fi
      [ "$now" -ge "$cap" ] && { echo "age: only $logged of $want enabled instances logged by the cap"; exit 1; }
      sleep 10
    done
    rv_q "$ctr" "SELECT instance_id, action, COUNT(*) n FROM search_log GROUP BY 1, 2 ORDER BY 1, 2" | jq -c '.[]'
    ;;
  outage)
    docker network disconnect "$net" "$mock" || exit 1
    echo "mock disconnected at $(rv_now)"
    down=0
    for _ in $(seq 1 30); do
      rv_alive "$ctr" || break
      down="$(rv_q "$ctr" "SELECT COUNT(*) n FROM search_log WHERE message LIKE 'Could not reach%'" | jq -r '.[0].n')"
      [ "$down" -ge 1 ] && break
      sleep 10
    done
    docker network connect --alias fixture-mock "$net" "$mock" || exit 1
    echo "mock reconnected at $(rv_now); Could not reach rows: $down"
    back=0
    for _ in $(seq 1 24); do
      rv_alive "$ctr" || exit 1
      back="$(rv_q "$ctr" "SELECT COUNT(*) n FROM search_log WHERE message LIKE '%reachable again%'" | jq -r '.[0].n')"
      [ "$back" -ge 1 ] && break
      sleep 10
    done
    echo "reachable again rows: $back"
    [ "$down" -ge 1 ] || { echo "outage: no Could not reach row was written"; exit 1; }
    ;;
  export)
    docker stop -t 30 "$ctr" > /dev/null || exit 1
    docker stop -t 10 "$mock" > /dev/null
    echo "stopped: $(rv_exit "$ctr")"
    rv_snap "$vol" "fixture-$slug" || exit 1
    snap="$RV_ART/snap/fixture-$slug.json"
    tmp="$RV_FIXTURES/.$tag-lived.tgz.tmp"
    docker run --rm -v "$vol:/data:ro" -v "$RV_FIXTURES:/out" --entrypoint tar "$RV_IMAGE" \
      -czf "/out/.$tag-lived.tgz.tmp" -C /data . || { rm -f "$tmp"; exit 1; }
    jq -n --slurpfile s "$snap" --arg tag "$tag" --arg image "$img" \
      --arg image_id "$(docker image inspect -f '{{.Id}}' "$img")" --arg built_at "$(rv_now)" \
      --arg sha256 "$(shasum -a 256 "$tmp" | cut -c1-64)" \
      --arg pass_sha256 "$(printf '%s' "$RV_PASS" | shasum -a 256 | cut -c1-64)" '
      {tag: $tag, image: $image, image_id: $image_id, built_at: $built_at, sha256: $sha256,
       admin_password_sha256: $pass_sha256,
       schema: ($s[0].settings.schema_version), alias: "fixture-mock",
       mock_flags: "--items 200 --seed 42", log_retention: "run containers on it with HOUNDARR_LOG_RETENTION_DAYS=0",
       instances: [$s[0].instances[] | {id, name, type, enabled}],
       counts: ($s[0].tables | map_values(.count)), integrity: $s[0].integrity}' > "$manifest.tmp" || exit 1
    mv "$tmp" "$tgz" && mv "$manifest.tmp" "$manifest" || exit 1
    rm -f "$build"
    rv_unlock "fixture-$slug" || { echo "export: the fixture-$slug lock is still held; release it with unlock.sh under this agent id"; exit 1; }
    jq -c '{tag, schema, built_at, instances: (.instances | length), counts}' "$manifest"
    ls -l "$tgz"
    ;;
  *)
    echo "usage: bash fixture-build.sh start|age|outage|export [TAG [IMAGE]]" >&2
    exit 2
    ;;
esac
