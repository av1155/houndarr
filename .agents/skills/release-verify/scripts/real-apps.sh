#!/usr/bin/env bash
# Full tier: Houndarr against real Radarr, Lidarr, Readarr, Bookshelf, Chaptarr and both Whisparr
# versions (Sonarr is real-sonarr's), each a throwaway container with a small library, no indexer
# and no download client, so nothing is ever downloaded.
# Usage: bash real-apps.sh PART   (one part per call, in this order; port offsets 52, 53 and 55)
#   up       network, gateway, the apps, Houndarr; versions and ports against the docs  about 60 s
#   seed     a library in every state per app; asks the apps' public metadata servers   2 to 4 min
#   connect  set-up with a real app, the connection test, https, an app on the host     about 75 s
#   search   missing, cutoff, upgrade, tags, grouped, queue; the documented commands    about 90 s
#   control  the same with a planted fault in four apps, which has to show              about 60 s
#   base     each app's own URL base and Allowed Hosts                                  about 90 s
#   outage   each app stopped and started again                                         about 2 min
#   rotate   each app's API key replaced, and put back                                  about 60 s
#   update   the same instances on RV_PREV_IMAGE, then on RV_IMAGE                      about 75 s
#   close    Houndarr restarted, no key in any log, clean stops, logs saved             about 45 s
#   down     removes what this lane made, so that part up can run again                 about 10 s
# Run seed and outage with run_in_background: they can outlast one foreground call.
# Images: RV_IMAGE, RV_PREV_IMAGE, RV_NGINX_IMAGE (nginx:alpine) and one per app, from
# RV_RADARR_IMAGE, RV_LIDARR_IMAGE, RV_READARR_IMAGE, RV_BOOKSHELF_IMAGE, RV_CHAPTARR_IMAGE,
# RV_WHISPARR2_IMAGE, RV_WHISPARR3_IMAGE and RV_FAUSTVII_IMAGE in run.env, else the ones
# real-apps.py names. An app whose image is not local is NOT RUN: ask before a pull.
# The docs under test are RV_DOCS. homepage.sh up saves the checksums of these scripts.
# Last line: real-apps-PART: PASS|FAIL|NOT RUN. Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-real-apps}" || exit 1
. "$here/parts.sh" real-apps "${1:-}"

nginx_image="${RV_NGINX_IMAGE:-nginx:alpine}"
net="$(rv_n ia-net)"
home="$(rv_n ia-houndarr)"
gateway="$(rv_n ia-gateway)"
ssl="$(rv_n ia-ssl)"

# shellcheck disable=SC2154  # parts.sh sets it
case "$part" in
  up)
    need_images "$RV_IMAGE" "$RV_PREV_IMAGE" "$nginx_image"
    # An earlier lane's notes: an old ia-APP.json would make part seed skip a new, empty app.
    rm -f "$RV_TMP"/ia-*.json "$RV_TMP"/ia-*.key "$RV_TMP"/ia-*.base "$RV_TMP/since-$(rv_n ia-)"*
    rv_net "$net" || setup_failed "network"
    for v in "$ssl" "$home" "$(rv_n ia-update)"; do rv_vol "$v" || setup_failed "volume $v"; done
    # The certificate stands for itself: a client that is told to trust it needs no authority.
    docker run --rm -v "$ssl:/ssl" --entrypoint openssl "$RV_IMAGE" req -x509 -newkey rsa:2048 \
      -nodes -days 30 -keyout /ssl/key.pem -out /ssl/cert.pem -subj /CN=app.example \
      -addext subjectAltName=DNS:app.example -addext keyUsage=critical,digitalSignature,keyCertSign \
      2> /dev/null || setup_failed "certificate"
    .venv/bin/python "$RV_BIN/real-apps.py" nginx > "$RV_TMP/ia-nginx.conf" || setup_failed "gateway config"
    rv_run "$gateway" --network "$net" --network-alias gateway --network-alias app.example \
      -p "$(rv_port 53):80" -v "$RV_TMP/ia-nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
      -v "$ssl:/etc/nginx/ssl:ro" "$nginx_image" > /dev/null || setup_failed "gateway"
    : > "$RV_TMP/ia-apps"
    .venv/bin/python "$RV_BIN/real-apps.py" table > "$RV_TMP/ia-table" || setup_failed "app table"
    while IFS="$(printf '\t')" read -r app image prefix alias; do
      if [ "$image" = - ] || ! docker image inspect "$image" > /dev/null 2>&1; then continue; fi
      rv_vol "$(rv_n "ia-$app")" || setup_failed "volume of $app"
      rv_run "$(rv_n "ia-$app")" --network "$net" --network-alias "$alias" --network-alias "${app}_hd" \
        -e TZ=UTC -e "${prefix}__AUTH__METHOD=External" -e "${prefix}__AUTH__REQUIRED=Enabled" \
        -v "$(rv_n "ia-$app"):/config" "$image" > /dev/null || setup_failed "$app"
      echo "$app" >> "$RV_TMP/ia-apps"
    done < "$RV_TMP/ia-table"
    [ -s "$RV_TMP/ia-apps" ] || not_run "no app image is local; ask before pulling them"
    houndarr "$home" houndarr "$home" "$RV_IMAGE" -p "$(rv_port 52):8877" || setup_failed "Houndarr"
    started "$home"
    ask real-apps.py ready
    ;;

  seed) ask real-apps.py seed ;;

  connect)
    ask real-apps.py first
    ask real-apps.py connect
    rv_vol "$(rv_n ia-tls)" || setup_failed "volume"
    houndarr "$(rv_n ia-tls)" houndarr-tls "$(rv_n ia-tls)" "$RV_IMAGE" -p "$(rv_port 55):8877" \
      -v "$ssl:/certs:ro" -e SSL_CERT_FILE=/certs/cert.pem || setup_failed "the trusting Houndarr"
    started "$(rv_n ia-tls)"
    ask real-apps.py tls
    docker stop -t 30 "$(rv_n ia-tls)" > /dev/null
    # An engine without a DNS that adds host.docker.internal, as on Linux: with the page's line, and without.
    extra="$(.venv/bin/python "$RV_BIN/real-apps.py" extra)"
    for v in host bare; do
      [ "$v" = host ] || extra=""
      rv_vol "$(rv_n "ia-$v")" || setup_failed "volume $v"
      houndarr "$(rv_n "ia-$v")" "houndarr-$v" "$(rv_n "ia-$v")" "$RV_IMAGE" -p "$(rv_port 55):8877" \
        --dns 127.0.0.1 ${extra:+--add-host "$extra"} || setup_failed "Houndarr $v"
      started "$(rv_n "ia-$v")"
      ask real-apps.py "$v"
      docker stop -t 30 "$(rv_n "ia-$v")" > /dev/null
    done
    ;;

  control)
    rv_vol "$(rv_n ia-control)" || setup_failed "volume"
    houndarr "$(rv_n ia-control)" houndarr-control "$(rv_n ia-control)" "$RV_IMAGE" \
      -p "$(rv_port 55):8877" || setup_failed "the Houndarr of the planted faults"
    started "$(rv_n ia-control)"
    ask real-apps.py control
    docker stop -t 30 "$(rv_n ia-control)" > /dev/null
    ;;

  search | base | outage | rotate) ask real-apps.py "$part" ;;

  update)
    houndarr "$(rv_n ia-old)" houndarr-old "$(rv_n ia-update)" "$RV_PREV_IMAGE" \
      -p "$(rv_port 55):8877" || setup_failed "$RV_PREV_TAG"
    started "$(rv_n ia-old)"
    ask real-apps.py before
    stop_clean "$(rv_n ia-old)"
    houndarr "$(rv_n ia-new)" houndarr-new "$(rv_n ia-update)" "$RV_IMAGE" \
      -p "$(rv_port 55):8877" || setup_failed "this release"
    started "$(rv_n ia-new)"
    ask real-apps.py after
    stop_clean "$(rv_n ia-new)"
    ;;

  close)
    stop_clean "$home"
    rv_start "$home"
    started "$home"
    ask real-apps.py again
    ask real-apps.py close
    stop_clean "$home"
    for c in houndarr tls host bare control old new; do
      docker container inspect "$(rv_n "ia-$c")" > /dev/null 2>&1 || continue
      rv_logs "$(rv_n "ia-$c")" "real-apps-$c"
      found="$(for k in "$RV_TMP"/ia-*.key; do cat "$k"; echo; done \
        | grep -cF -f - "$RV_ART/logs/real-apps-$c.log")"
      known="$(for k in "$RV_TMP"/ia-*.key; do grep -lE '^[0-9A-Za-z]{20,}$' "$k"; done | wc -l | tr -d ' ')"
      files="$(find "$RV_TMP" -name 'ia-*.key' | wc -l | tr -d ' ')"
      up="$(grep -cF 'Application startup complete' "$RV_ART/logs/real-apps-$c.log")"
      result=1
      [ "$found" = 0 ] && [ "$up" -gt 0 ] && [ "$known" = "$files" ] && result=0
      say "$result" "$c: no app key in its saved log" "keys x$found of the $known in $files files, starts x$up"
    done
    while read -r app; do
      docker stop -t 30 "$(rv_n "ia-$app")" > /dev/null &
    done < "$RV_TMP/ia-apps"
    wait
    docker stop -t 5 "$gateway" > /dev/null
    ;;

  down)
    touch "$RV_TMP/ia-apps"
    while read -r app; do remove container "$(rv_n "ia-$app")"; done < "$RV_TMP/ia-apps"
    for v in houndarr tls host bare control old new gateway; do remove container "$(rv_n "ia-$v")"; done
    remove network "$net"
    while read -r app; do remove volume "$(rv_n "ia-$app")"; done < "$RV_TMP/ia-apps"
    for v in houndarr tls host bare control update ssl; do remove volume "$(rv_n "ia-$v")"; done
    rm -f "$RV_TMP"/ia-*.json "$RV_TMP"/ia-*.key "$RV_TMP"/ia-*.base "$RV_TMP/ia-apps" \
      "$RV_TMP/ia-table" "$RV_TMP/ia-nginx.conf" "$RV_TMP/since-$(rv_n ia-)"*
    left="$(docker ps -a --format '{{.Names}}' | grep -c "^$(rv_n ia-)")"
    result=1
    [ "$left" = 0 ] && result=0
    say "$result" "nothing of this lane is left" "containers x$left"
    ;;

  *)
    sed -n '2,24s/^# \{0,1\}//p' "$0" >&2
    exit 2
    ;;
esac
finish
