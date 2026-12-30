#!/usr/bin/env bash
# Full tier: the real Homepage dashboard next to four Houndarr containers, as the docs' Homepage
# page sets it up: its services.yaml, its curl test, its troubleshooting table, and the links that
# HOUNDARR_COOKIE_SAMESITE lets through.
# Usage: bash homepage.sh PART   (one part per call, in this order; port offsets 48 to 51)
#   up       mock, proxy and four Houndarr containers, each used once by e2e-pass.py    about 60 s
#            lax: defaults | strict: HOUNDARR_COOKIE_SAMESITE=strict
#            base: HOUNDARR_URL_BASE behind the docs' nginx example, still on RV_PREV_IMAGE
#            sso: proxy sign-in, the proxy adds the name
#   dash     keys, services.yaml from the docs page, Homepage                           about 60 s
#   cards    the numbers on every card, the wrong key, the pages' curl examples         about 45 s
#   update   base goes from RV_PREV_IMAGE to RV_IMAGE; its card needs no change         about 45 s
#   links    from Homepage and another site into lax and strict, in three browsers      about 40 s
#   keys     too many wrong keys, a replaced key, a revoked key, one by the dialog      about 60 s
#   outage   Houndarr stopped and started again under an open card; then an instance
#            with an error, and every instance switched off                             about 3 min
#   close    no key in any log, clean stops, logs saved                                 about 20 s
#   down     removes what this lane made, so that part up can run again                 about 5 s
# Images: RV_IMAGE, RV_PREV_IMAGE, RV_HOMEPAGE_IMAGE (ghcr.io/gethomepage/homepage:v2.11.0) and
# RV_NGINX_IMAGE (nginx:alpine). One that is not local ends the part NOT RUN: ask before a pull.
# The docs under test are RV_DOCS. art/logs/int-scripts.txt holds the checksums of the scripts.
# Last line: homepage-PART: PASS|FAIL|NOT RUN. Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-homepage}" || exit 1
. "$here/parts.sh" homepage "${1:-}"

dash_image="${RV_HOMEPAGE_IMAGE:-ghcr.io/gethomepage/homepage:v2.11.0}"
nginx_image="${RV_NGINX_IMAGE:-nginx:alpine}"
net="$(rv_n hp-net)"
mock="$(rv_n hp-mock)"
proxy="$(rv_n hp-nginx)"
dash="$(rv_n hp-dash)"

pass_of() {  # pass_of VARIANT PHASE: e2e-pass.py through the address a visitor uses
  local base port extra=""
  case "$1" in
    lax) base="$(rv_bhost lax 48)" port="$(rv_port 48)" ;;
    strict) base="$(rv_bhost strict 50)" port="$(rv_port 50)" ;;
    base) base="$(rv_bhost base 51)/houndarr" port="$(rv_port 51)" ;;
    sso) base="$(rv_bhost sso 51)" port="$(rv_port 51)" extra="--proxy-auth=rvuser" ;;
  esac
  rv_rec "homepage-e2e-$1-$2" .venv/bin/python "$RV_BIN/e2e-pass.py" "$base" \
    --connect "127.0.0.1:$port" --mock http://hp-mock:9100/radarr --type radarr --phase "$2" \
    ${extra:+"$extra"} > /dev/null
}

passed() {  # passed RESULT VARIANT PHASE WHAT: report an e2e-pass.py run and its failing lines
  say "$1" "$2: $4" "art/logs/homepage-e2e-$2-$3.txt"
  grep '^FAIL' "$RV_ART/logs/homepage-e2e-$2-$3.txt"
}

write_services() {  # services.yaml, keys filled in, straight into Homepage's config volume
  .venv/bin/python "$RV_BIN/homepage.py" services \
    | docker run --rm -i -v "$dash:/config" --entrypoint sh "$RV_IMAGE" \
      -c 'cat > /config/services.yaml'
  [ "${PIPESTATUS[0]}${PIPESTATUS[1]}" = 00 ] || setup_failed "services.yaml"
}

dash_healthy() {  # dash_healthy WHEN: Homepage's own health check
  local end=$(($(date -u +%s) + 90)) result=1
  while [ "$result" = 1 ] && [ "$(date -u +%s)" -lt "$end" ]; do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$dash")" = healthy ] && result=0
    sleep 2
  done
  say "$result" "Homepage is healthy $1" "$dash_image"
}

# shellcheck disable=SC2154  # parts.sh sets it
case "$part" in
  up)
    (cd "$here" && shasum -a 256 homepage.* real-apps* rvlib.py parts.sh docblock.py e2e-pass.py) > "$RV_ART/logs/int-scripts.txt"
    need_images "$RV_IMAGE" "$RV_PREV_IMAGE" "$dash_image" "$nginx_image"
    rm -f "$RV_TMP"/hp-*.key "$RV_TMP"/hp-e2e-* "$RV_TMP/since-$(rv_n hp-)"*  # an earlier lane's notes
    rv_net "$net" || setup_failed "network"
    for v in hp-lax hp-strict hp-base hp-sso hp-ssl hp-dash; do
      rv_vol "$(rv_n "$v")" || setup_failed "volume $v"
    done
    # The mock's films are three days apart from 2010 on: 60 more than today's leave some to come.
    films=$((($(date -u +%s) - 1262304000) / 86400 / 3 + 60))
    rv_faults "$mock" "$net" hp-mock --items 40 --radarr-movies "$films" --seed 42 > /dev/null \
      || setup_failed "mock"
    docker run --rm -v "$(rv_n hp-ssl):/ssl" --entrypoint openssl "$RV_IMAGE" req -x509 \
      -newkey rsa:2048 -nodes -days 30 -keyout /ssl/key.pem -out /ssl/cert.pem \
      -subj /CN=example.com -addext subjectAltName=DNS:example.com 2> /dev/null \
      || setup_failed "certificate"
    houndarr "$(rv_n hp-lax)" houndarr "$(rv_n hp-lax)" "$RV_IMAGE" \
      -p "$(rv_port 48):8877" || setup_failed "lax"
    houndarr "$(rv_n hp-strict)" houndarr-strict "$(rv_n hp-strict)" "$RV_IMAGE" \
      -p "$(rv_port 50):8877" -e HOUNDARR_COOKIE_SAMESITE=strict || setup_failed "strict"
    houndarr "$(rv_n hp-base)" houndarr-base "$(rv_n hp-base)" "$RV_PREV_IMAGE" \
      -e HOUNDARR_URL_BASE=/houndarr || setup_failed "base"
    .venv/bin/python "$RV_BIN/homepage.py" nginx > "$RV_TMP/hp-nginx.conf" \
      || setup_failed "the docs' nginx example"
    rv_run "$proxy" --network "$net" --network-alias example.com -p "$(rv_port 51):80" \
      -v "$RV_TMP/hp-nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
      -v "$(rv_n hp-ssl):/etc/nginx/ssl:ro" "$nginx_image" > /dev/null || setup_failed "proxy"
    address="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$proxy")"
    houndarr "$(rv_n hp-sso)" houndarr-sso "$(rv_n hp-sso)" "$RV_IMAGE" \
      -e HOUNDARR_AUTH_MODE=proxy -e HOUNDARR_AUTH_PROXY_HEADER=Remote-User \
      -e "HOUNDARR_TRUSTED_PROXIES=$address/32" || setup_failed "sso"
    for v in lax strict base sso; do started "$(rv_n "hp-$v")"; done
    for v in lax strict base sso; do
      { pass_of "$v" first; echo $? > "$RV_TMP/hp-e2e-$v"; } &
    done
    wait
    for v in lax strict base sso; do
      passed "$(cat "$RV_TMP/hp-e2e-$v")" "$v" first "set up, signed in, searched"
    done
    ;;

  dash)
    icon="$(.venv/bin/python "$RV_BIN/docblock.py" \
      "$RV_DOCS/guides/homepage-integration.md" "Add Houndarr to \`services.yaml\`" yaml \
      | sed -n 's|.*icon: https://av1155.github.io/houndarr/||p')"
    result=1
    [ -n "$icon" ] && [ -f "website/static/$icon" ] && result=0
    say "$result" "the icon the page links to is part of the site" "${icon:-no icon line}"
    ask homepage.py prepare
    write_services
    hosts="dash.$RV_HOST-dash.localhost:$(rv_port 49),dash.$RV_HOST.localhost:$(rv_port 49)"
    rv_run "$dash" --network "$net" -p "$(rv_port 49):3000" -v "$dash:/app/config" -e TZ=UTC \
      -e "HOMEPAGE_ALLOWED_HOSTS=$hosts" "$dash_image" > /dev/null || setup_failed "Homepage"
    dash_healthy "with the page's services.yaml"
    # For part keys, from an address of its own: a minute has to pass after the 429.
    # shellcheck disable=SC2016
    rv_run "$(rv_n hp-limit)" --network "$net" --entrypoint sh "$RV_IMAGE" -c '
      try() {
        curl -s -o /dev/null -w "%{http_code} %header{retry-after}\n" \
          -H "X-Api-Key: hndarr_wrong" http://houndarr:8877/api/v1/widget
      }
      for i in 1 2 3 4 5 6; do try; done
      sleep 61
      try
      echo finished' > /dev/null || setup_failed "the visitor with wrong keys"
    ;;

  cards)
    ask homepage.py cards numbers:Houndarr:lax numbers:Sub-path:base \
      "numbers:Sub-path by proxy:base" "numbers:Proxy sign-in:sso" numbers:Strict:strict \
      "broken:Wrong key:HTTP Error.*Invalid API key"
    ask homepage.py refresh
    ask homepage.py contract
    ;;

  update)
    stop_clean "$(rv_n hp-base)"
    houndarr "$(rv_n hp-base-new)" houndarr-base "$(rv_n hp-base)" "$RV_IMAGE" \
      -e HOUNDARR_URL_BASE=/houndarr || setup_failed "base"
    started "$(rv_n hp-base-new)"
    docker exec "$proxy" nginx -s reload 2> /dev/null  # nginx looks a name up only once
    pass_of base again
    passed $? base again "updated from $RV_PREV_TAG with the same data"
    ask homepage.py cards numbers:Sub-path:base "numbers:Sub-path by proxy:base"
    ;;

  links) ask homepage.py links ;;

  keys)
    rv_wait "$(rv_n hp-limit)" finished 100 > /dev/null
    got="$(docker logs "$(rv_n hp-limit)" 2>&1 | sed 's/ *$//' | paste -sd, -)"
    result=1
    [ "$got" = "401,401,401,401,401,429 60,401,finished" ] && result=0
    say "$result" "five wrong keys get 401, the sixth 429 with Retry-After 60, a minute later 401" "$got"
    ask homepage.py rekey lax
    ask homepage.py cards "broken:Houndarr:HTTP Error.*Invalid API key"
    write_services
    docker restart -t 10 "$dash" > /dev/null
    dash_healthy "after a restart"
    ask homepage.py cards numbers:Houndarr:lax
    ask homepage.py revoke lax
    ask homepage.py cards "broken:Houndarr:HTTP Error.*Invalid API key" numbers:Sub-path:base
    ask homepage.py renew lax
    write_services  # and no restart: the page says a reload is enough
    ask homepage.py cards numbers:Houndarr:lax
    ;;

  outage)
    env -u VIRTUAL_ENV uv run --frozen --group e2e python "$RV_BIN/homepage.py" watch Houndarr \
      > "$RV_TMP/hp-watch" 2>&1 &
    watcher=$!
    seen() {  # seen TEXT: the open page got that far, within 60 s
      local end=$(($(date -u +%s) + 60))
      until grep -q "$1" "$RV_TMP/hp-watch" || [ "$(date -u +%s)" -ge "$end" ]; do sleep 1; done
    }
    seen 'the card is open'
    stop_clean "$(rv_n hp-lax)"
    ask homepage.py cards "broken:Houndarr:ENOTFOUND|EAI_AGAIN|ECONNREFUSED|EHOSTUNREACH|ETIMEDOUT" \
      numbers:Sub-path:base
    seen 'shows its error'  # the page asks again every 30 seconds
    rv_start "$(rv_n hp-lax)"
    started "$(rv_n hp-lax)"
    pass_of lax again
    passed $? lax again "signed in and searched after a restart"
    ask homepage.py cards numbers:Houndarr:lax
    # shellcheck disable=SC2034  # parts.sh reads it
    wait "$watcher" || failed=1
    grep -v '^homepage-watch: ' "$RV_TMP/hp-watch"
    ask homepage.py unhealthy strict
    ask homepage.py toggle lax
    ask homepage.py cards zero:Houndarr
    ask homepage.py toggle lax
    ;;

  close)
    for v in lax strict base-new sso; do
      docker container inspect "$(rv_n "hp-$v")" > /dev/null 2>&1 && stop_clean "$(rv_n "hp-$v")"
    done
    for v in lax strict base base-new sso; do
      docker container inspect "$(rv_n "hp-$v")" > /dev/null 2>&1 || continue
      rv_logs "$(rv_n "hp-$v")" "homepage-$v"
      log="$RV_ART/logs/homepage-$v.log"
      found="$(for k in "$RV_TMP"/hp-*.key; do cat "$k"; echo; done | grep -cF -f - "$log")"
      known="$(for k in "$RV_TMP"/hp-*.key; do grep -lE '^hndarr_[A-Za-z0-9_-]{43}$' "$k"; done | wc -l | tr -d ' ')"
      files="$(find "$RV_TMP" -name 'hp-*.key' | wc -l | tr -d ' ')"
      # Part outage plants the 401 from Radarr.
      errors="$(grep -E '^(ERROR|CRITICAL):|Traceback' "$log" | grep -cv 'HTTP 401 from /radarr/')"
      up="$(grep -cF 'Application startup complete' "$log")"
      result=1
      [ "$found" = 0 ] && [ "$errors" = 0 ] && [ "$up" -gt 0 ] && [ "$known" = "$files" ] && result=0
      say "$result" "$v: no key and no error in its log" "keys x$found of the $known in $files files, errors x$errors, starts x$up"
    done
    docker stop -t 5 "$dash" "$proxy" "$mock" > /dev/null
    ;;

  down)
    all="lax strict base base-new sso limit mock nginx dash"
    for v in $all; do remove container "$(rv_n "hp-$v")"; done
    remove network "$net"
    for v in lax strict base sso ssl dash; do remove volume "$(rv_n "hp-$v")"; done
    rm -f "$RV_TMP"/hp-*.key "$RV_TMP"/hp-e2e-* "$RV_TMP/hp-nginx.conf" "$RV_TMP/hp-watch" "$RV_TMP/since-$(rv_n hp-)"*
    left="$(docker ps -a --format '{{.Names}}' | grep -c "^$(rv_n hp-)")"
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
