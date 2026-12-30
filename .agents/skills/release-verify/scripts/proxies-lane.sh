#!/usr/bin/env bash
# Full tier, proxies: one reverse proxy over HTTPS, set up as the docs say, used end to end.
# Usage: bash proxies-lane.sh nginx|caddy|traefik|npm|swag [own] [pass] [strip]
#   own    https://houndarr.example.com       pass   https://example.com/houndarr, passed through
#   strip  the same path, stripped by the proxy (its own host name, except with Traefik)
# Without a layout all three run, one after the other, about 45 s each. Port offsets: nginx 32,
# caddy 33, traefik 34, npm 35 and 36 (its admin page), swag 37. The lanes can run side by side.
#
# own and pass start on the previous release (RV_PREV_IMAGE) and are updated to RV_IMAGE with the
# same data; strip starts fresh on RV_IMAGE and is restarted. Then, for each: the sign-in limit
# counts visitors, a form near and over the size limit, the edges of the path, HTTP/2, a browser
# walk, the files' owner and the stop. own also asks from another container and from this machine.
# Needs Docker 28 and the proxy's image; without one of them the lane ends NOT RUN and says so.
# Prints PASS, FAIL, NOTE (a proxy's own behaviour, for the reader), INCONCLUSIVE and NOT RUN lines,
# then "proxies-<proxy>: PASS|FAIL|INCONCLUSIVE|NOT RUN". Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN,
# 4 INCONCLUSIVE.
# shellcheck disable=SC2034,SC2153,SC2154  # proxies-lib.sh sets and reads these

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxies}" || exit 1
. "$here/proxies-lib.sh"

usage() { echo "usage: bash proxies-lane.sh nginx|caddy|traefik|npm|swag [own] [pass] [strip]" >&2; exit 2; }
kind="${1:-}"
[ $# -eq 0 ] || shift
case "$kind" in
  nginx) slot=0 offset=32 image="$RP_NGINX_IMAGE" ;;
  caddy) slot=1 offset=33 image="$RP_CADDY_IMAGE" ;;
  traefik) slot=2 offset=34 image="$RP_TRAEFIK_IMAGE" ;;
  npm) slot=3 offset=35 image="$RP_NPM_IMAGE" ;;
  swag) slot=4 offset=37 image="$RP_SWAG_IMAGE" ;;
  *) usage ;;
esac
[ $# -gt 0 ] || set -- own pass strip
for layout in "$@"; do case "$layout" in own | pass | strip) ;; *) usage ;; esac; done

rp_begin "$kind" "$slot" "$offset"
rp_have "$RV_IMAGE" "$RV_PREV_IMAGE" "$image" || rp_skip
# Nginx Proxy Manager believes more from a home network, so its visitors are in one.
rp_nets "$([ "$kind" != npm ] || echo home)" || { judge networks NO "no free range"; exit 1; }
rp_mock || { judge mock NO "did not start"; exit 1; }
echo "== $kind ($image) at $(rv_now): visitors on ${RP_F}$RP_F0/27, proxy $(b_ip 10), Houndarr $(b_ip 20), port $RP_PORT"

write_config() {  # write_config: the proxy's files, from the docs page
  local t
  if [ "$kind" = swag ]; then
    for t in subdomain subfolder; do
      docker run --rm --entrypoint cat "$image" "/defaults/nginx/proxy-confs/_template.$t.conf.sample" > "$RP_DIR/$t.sample" || return 1
    done
  fi
  rp_config "$kind" "subnet=$RP_SUBNET" "proxy=$(b_ip 10)" "subdomain=$RP_DIR/subdomain.sample" "subfolder=$RP_DIR/subfolder.sample"
}

npm_api() {  # npm_api NAME ARGS...: one proxies-npm.py call against the lane's admin port
  local name="$1" ok=NO
  shift
  rp_py "$RV_BIN/proxies-npm.py" "$(rv_url 36)" "$RP_CERTS" "$@" > "$RP_DIR/npm" 2>&1 && ok=OK
  judge "$name" "$ok" "$(tr '\n' ';' < "$RP_DIR/npm")"
  [ "$ok" = OK ]
}

start_proxy() {  # start_proxy: once per lane, after the first Houndarr, whose name some proxies look up at start
  local cfg="$RP_DIR/conf" seed="$RP_DIR/seed" v
  case "$kind" in
    nginx)
      rp_proxy "$RP_PX" 2 10 -p "$RP_PORT:443" -v "$cfg:/etc/nginx/conf.d:ro" -v "$RP_CERTS:/etc/nginx/ssl:ro" "$image"
      ;;
    caddy)
      rp_proxy "$RP_PX" 2 10 -p "$RP_PORT:443" -v "$cfg:/etc/caddy:ro" -v "$RP_CERTS:/certs:ro" "$image"
      ;;
    traefik)
      docker rm -f -v "$RP_PX" > /dev/null 2>&1 # traefik_two_networks leaves one of its own
      rp_traefik "$RP_PX" 2 -p "$RP_PORT:443" --
      ;;
    npm)
      v="$(rv_n "rpx-npm-app-$RP_SFX")"
      rv_vol "$v-data" && rv_vol "$v-certs" || return 1
      rp_proxy "$RP_PX" 2 10 -p "$RP_PORT:443" -p "$(rv_port 36):81" -v "$v-data:/data" -v "$v-certs:/etc/letsencrypt" \
        -e IP_RANGES_FETCH_ENABLED=false "$image" || return 1
      npm_api "hosts created through its API" setup
      ;;
    swag)
      # A certificate that is already there and settings that did not change: SWAG then starts nginx
      # without asking Let's Encrypt (init-certbot-config/run). Its fail2ban is off, since it
      # counts Houndarr's 401 answers by itself and would refuse the visitors this lane counts.
      v="$(rv_n "rpx-swag-config-$RP_SFX")"
      rv_vol "$v" || return 1
      mkdir -p "$seed/etc/letsencrypt/live/example.com"
      cp -R "$cfg/nginx" "$seed/nginx"
      cp "$RP_CERTS/cert.pem" "$seed/etc/letsencrypt/live/example.com/fullchain.pem"
      cp "$RP_CERTS/key.pem" "$seed/etc/letsencrypt/live/example.com/privkey.pem"
      docker run --rm -v "$v:/config" -v "$seed:/seed:ro" --entrypoint sh "$RV_IMAGE" -c 'cp -R /seed/. /config/' || return 1
      rp_proxy "$RP_PX" 2 10 -p "$RP_PORT:443" -v "$v:/config" -e PUID=1000 -e PGID=1000 -e TZ=Etc/UTC \
        -e URL=example.com -e VALIDATION=http -e SUBDOMAINS=houndarr -e DISABLE_F2B=true "$image"
      ;;
  esac
}

houndarr() {  # houndarr IMAGE LAYOUT: start it as the page says for this proxy and layout
  local base="" files=(own.yml)
  [ "$2" = own ] || base=HOUNDARR_URL_BASE=/houndarr
  if [ "$kind" = traefik ]; then
    [ "$2" = own ] || files+=("$2.yml")
    rp_labelled "$1" "$base" "${files[@]}"
  else
    rp_houndarr "$1" "$(b_ip 10)" ${base:+-e "$base"}
  fi
}

routed() {  # routed CAP: Houndarr answers through the proxy after a start, and goes on answering
  local since
  if [ "$kind" != traefik ]; then
    rp_reach "$host" "$path" "$1"
    return
  fi
  # Traefik serves the old route for a moment, drops it while Docker calls the container
  # "starting" and brings it back once it is healthy. An early 200 is not the end of that.
  rp_health > /dev/null
  rp_reach "$host" "$path" "$1" || return 1
  since="$(docker inspect -f '{{.State.StartedAt}}' "$RP_HD")"
  since=$(($(date -u +%s) - $(date -j -u -f '%Y-%m-%dT%H:%M:%S' "${since%%.*}" +%s)))
  judge "Traefik finds Houndarr soon after a start" "$([ "$since" -le 30 ] && echo OK || echo NO)" "after ${since}s; until then it answers 404"
}

signed_out() {  # signed_out: a menu click (htmx asks for the page) by someone who is signed out
  rp_curl "$host" "$path/logs" -H 'HX-Request: true' -w '%{http_code} %header{hx-redirect}\n'
}

body_size() {  # body_size: Houndarr's 1 MiB limit through the proxy's own default limit
  same "a form 1 KiB under 1 MiB arrives" "401 houndarr" "$(rp_visit 19 "$base" "$at" body $((1048576 - 1024)))"
  same "a form 1 KiB over 1 MiB is refused" "$over" "$(rp_visit 20 "$base" "$at" body $((1048576 + 1024)))"
  same "a form of 5 MiB is refused" "$over" "$(rp_visit 20 "$base" "$at" body $((5 * 1048576)))"
  same "Houndarr still answers" 200 "$(rp_curl "$host" "$path/api/health" | cut -d' ' -f1)"
}

strangers() {  # strangers: made-up headers from beside Houndarr, and from this machine, which the proxy sees as its network's gateway
  same "another container, straight to Houndarr with a made-up X-Forwarded-For" "$RP_FIVE 429 429" "$(rp_beside 60 tries 7 --forge xff)"
  same "this machine, through the proxy with one" "$RP_FIVE 429 429" "$(rp_host_visit "$base" tries 7 --forge xff)"
}

own_edges() {  # own_edges: HTTP version, the certificate, and the sub-path without HOUNDARR_URL_BASE
  local got want=2
  [ "$kind" != nginx ] || want=1.1
  got="$(rp_curl "$host" /login)"
  same "HTTP version" "200 $want " "$got"
  curl -s -m 20 --noproxy '*' --connect-to "$host:443:127.0.0.1:$RP_PORT" -o /dev/null "https://$host/login"
  same "control: without the check's CA curl refuses the certificate" 60 $?
  [ "$kind" != traefik ] || return 0
  got="$(rp_curl example.com /houndarr/)"
  same "control: a sub-path without HOUNDARR_URL_BASE sends the visitor out of it" /login "${got##* }"
}

path_edges() {  # path_edges: /houndarr without its slash, a neighbour's path, HTTP/2, and the wrong form
  local got want what was
  case "$kind" in
    caddy) want="302 2 /houndarr/" ;;
    traefik) want="302 2 /houndarr/login" ;;
    *) want="301 2 https://$host/houndarr/" ;;
  esac
  same "$host/houndarr" "$want" "$(rp_curl "$host" /houndarr)"
  got="$(rp_curl "$host" /houndarr -L -w ' %{url_effective}')"
  same "$host/houndarr, followed" "https://$host/houndarr/login" "${got##* }"
  was="$(rv_count "$(rv_n "rpx-$kind-mock")" 'GET /houndarr-old')"
  got="$(rp_curl "$host" /houndarr-old)"
  what="$(head -c 60 "$RP_DIR/body" | tr '\n' ' ')"
  if [ "$kind" = swag ]; then
    note "$host/houndarr-old" "$got; SWAG's template catches it with 'location /houndarr' and sends it to Houndarr"
  else
    judge "$host/houndarr-old is not Houndarr's" "$(case "$got" in *houndarr/*) echo NO ;; "404 "* | "200 "*) grep -qF Houndarr "$RP_DIR/body" && echo NO || echo OK ;; *) echo NO ;; esac)" "$got '$what'"
    got="$(rp_curl wrong.example.com /houndarr-old)"
    same "control: without the slash the proxy hands /houndarr-old to Houndarr" "302 2 /houndarr/login" "$got"
  fi
  if [ "$kind" = npm ]; then
    got="$(rv_count "$(rv_n rpx-npm-mock)" 'GET /houndarr-old')"
    judge "control: /houndarr-old reached the other app" "$([ "$got" -gt "$was" ] && echo OK || echo NO)" "requests for it in that app's log: $was before, $got after"
  fi
}

npm_line() {  # npm_line [show]: the page's line for Houndarr's proxy host, against a made-up X-Real-IP; show: first what happens without it
  if [ "${1:-}" = show ]; then
    note "without the page's line, a made-up X-Real-IP from a home network" \
      "$(rp_visit 28 "$base" "$at" tries 7 --forge real-ip); seven times 401 is why the page has it, five and 429 means Nginx Proxy Manager no longer needs it"
  fi
  if [ ! -s "$RP_DIR/conf/advanced.txt" ]; then
    judge "the page has a line against a made-up X-Real-IP" NO "no block for Nginx Proxy Manager"
    return
  fi
  npm_api "the page's line is in the proxy host" advanced "$host" "$RP_DIR/conf/advanced.txt"
  sleep 3 # NPM answers its API before its nginx has taken the new config over
}

npm_assets() {  # npm_assets LAYOUT: Cache Assets, on for a host of its own, off for a sub-path as the page says
  local got was end
  if [ "$1" = own ]; then
    was="$(rp_curl "$host" /static/css/app.built.css -w '%header{cache-control}\n')"
    npm_api "Cache Assets switched on for the browser walk" cache "$host" on
    end=$(($(date -u +%s) + 20))
    while :; do
      got="$(rp_curl "$host" /static/css/app.built.css -w '%header{cache-control}\n')"
      if [ "$got" != "$was" ] || [ "$(date -u +%s)" -ge "$end" ]; then break; fi
      sleep 1
    done
    judge "and nginx serves the stylesheet by that rule" "$([ -n "$was" ] && [ "$got" != "$was" ] && echo OK || echo NO)" "Cache-Control was '$was', now '$got'"
    return
  fi
  [ "$1" = pass ] || return 0
  npm_api "Cache Assets switched on for the sub-path" cache "$host" on
  got="$(rp_settled 404 20 "$host" /houndarr/static/css/app.built.css)"
  if [ "$got" = 200 ]; then
    note "Cache Assets with a sub-path" "the stylesheet still comes, so the page's advice to leave it off is out of date"
  else
    judge "the page says to leave Cache Assets off for a sub-path" "$(rp_says 'sub-path, leave **Cache Assets** off' && echo OK || echo NO)" "with it on the stylesheet gives $got"
  fi
  npm_api "Cache Assets switched off again" cache "$host" off
  same "the stylesheet then" 200 "$(rp_settled 200 20 "$host" /houndarr/static/css/app.built.css)"
}

nginx_new_address() {  # nginx_new_address: Houndarr comes back with another address, as an update can give it
  local got t0
  rp_tag=new-address
  RP_HD_NET=(--network "name=$RP_BACK,ip=$(b_ip 21),alias=houndarr")
  houndarr "$RV_IMAGE" strip || return 1
  # nginx gives a connection 60 s (proxy_connect_timeout), so curl waits longer than its usual 20.
  t0="$(date -u +%s)"
  got="$(rp_curl "$host" "$path/api/health" -m 90)"
  got="$got after $(($(date -u +%s) - t0))s"
  # shellcheck disable=SC2016  # the page's own backquotes
  case "$got" in
    50[24]*) judge "the page says what to do when Houndarr comes back with another address" \
      "$(rp_says 'If pages stop loading after you update Houndarr, run `nginx -s reload`' && echo OK || echo NO)" "$got" ;;
    *) note "Houndarr back with another address" "$got; the page's advice to reload nginx is out of date" ;;
  esac
  docker exec "$RP_PX" nginx -s reload > /dev/null 2>&1
  rp_reach "$host" "$path" 30 && judge "after a reload nginx finds it" OK "health answers"
  rp_stop
}

run_layout() {  # run_layout LAYOUT
  local layout="$1" protocol=h2 bad seen
  rp_tag="$layout"
  rp_where="$kind/$layout "
  host=houndarr.example.com path="" at="$(f_ip 2):443" over="413 houndarr"
  [ "$layout" = own ] || path=/houndarr host=example.com
  [ "$layout" != strip ] || [ "$kind" = traefik ] || host=strip.example.com
  [ "$kind" != nginx ] || over="413 proxy"
  [ "$kind/$layout" != nginx/own ] || protocol=http/1.1
  base="https://$host$path"
  rp_vol "$layout" || return 1

  if [ "$layout" = strip ]; then houndarr "$RV_IMAGE" "$layout"; else houndarr "$RV_PREV_IMAGE" "$layout"; fi || return 1
  if [ "$started" = 0 ]; then
    start_proxy || { judge "proxy started" NO "see above"; return 1; }
    started=1
  fi
  routed 150 || return 1
  if [ "$layout" = strip ]; then
    rp_e2e "fresh install" first "$base" || return 1
    docker restart -t 30 "$RP_HD" > /dev/null
    routed 120 || return 1
    rp_e2e "after a restart" again "$base"
  else
    rp_e2e "$RV_PREV_TAG behind the proxy" first "$base" || return 1
    rp_stop
    houndarr "$RV_IMAGE" "$layout" || return 1
    routed 120 || return 1
    rp_e2e "updated from $RV_PREV_TAG" again "$base"
  fi

  [ "$kind" != npm ] || npm_line "$([ "$layout" != own ] || echo show)"
  rp_limits "$base" "$at" 10
  body_size
  same "signed out, a menu click opens the sign-in page" "204 $path/login" "$(signed_out)"
  if [ "$layout" = own ]; then own_edges; else path_edges; fi
  [ "$kind" != npm ] || npm_assets "$layout"
  rp_browser "$base" "$protocol"
  [ "$layout" != own ] || strangers # last, since the browser comes from this machine too
  if [ "$kind/$layout" = nginx/pass ]; then
    rp_browser "$base" "" firefox
    rp_browser "$base" "" webkit
  fi
  rp_healthy
  seen="$(docker exec "$RP_HD" sh -c 'stat -c "%u:%g %a %n" /data/*')"
  bad="$(awk '$1 != "1000:1000" || (/masterkey/ && $2 != 600)' <<< "$seen")"
  [ "$(grep -cE ' /data/houndarr\.(db|masterkey)$' <<< "$seen")" = 2 ] || bad="the database or the key is missing: $seen"
  judge "data files" "$([ -z "$bad" ] && echo OK || echo NO)" "${bad:-all 1000:1000, the key 600}"
  rp_stop judge
  [ "$kind/$layout" != nginx/strip ] || nginx_new_address || return 1
  [ "$kind/$layout" != traefik/own ] || traefik_two_networks
}

picks() {  # picks: eight starts of Traefik, which chooses Houndarr's network once in each; how many reach it before the first that doesn't, and that one's last answer
  local n end got lost
  for n in 1 2 3 4 5 6 7 8; do
    rp_health > /dev/null # Traefik leaves out a container that Docker doesn't call healthy, and looks once
    docker restart -t 2 "$RP_PX" > /dev/null
    end=$(($(date -u +%s) + 60)) lost=0
    # A slow start says nothing about the choice. A gateway error does, and three in a row are no chance.
    while [ "$lost" -lt 3 ] && [ "$(date -u +%s)" -lt "$end" ]; do
      got="$(rp_curl "$host" /api/health)"
      got="${got%% *}"
      case "$got" in 200) continue 2 ;; 502 | 504) lost=$((lost + 1)) ;; *) lost=0 ;; esac
      sleep 0.5
    done
    echo "$((n - 1)) of 8, then $got"
    return
  done
  echo "8 of 8"
}

traefik_two_networks() {  # traefik_two_networks: Houndarr also in a network it shares with its apps, with the page's label for that and without
  local apps name got chance="control: without it Traefik picks a network at random"
  # Traefik takes the first network by name about four times in five, so the wrong one comes first.
  apps="$(rv_n "rpx-$RP_LABEL-apps")"
  rp_tag=two-networks rp_where="traefik/two-networks "
  rv_net "$apps" || { judge networks NO "no free range"; return 1; }
  # A watching Traefik chooses again whenever any container on this machine starts or stops.
  rp_log "$RP_PX" "rpx-$RP_LABEL-own-proxy"
  docker rm -f -v "$RP_PX" > /dev/null
  started=0 # the next layout gets the usual Traefik again
  rp_traefik "$RP_PX" 2 -p "$RP_PORT:443" -- --providers.docker.watch=false \
    --serverstransport.forwardingtimeouts.dialtimeout=3s || return 1
  judge "docs: the page names the label" "$(rp_says 'give Houndarr the label `traefik.docker.network=proxy`' && echo OK || echo NO)" "traefik.docker.network"
  for name in with without; do
    {
      printf '%s\n' "services:" "  houndarr:" "    networks:" "      apps:"
      [ "$name" = without ] || printf '%s\n' "    labels:" "      - \"traefik.docker.network=$RP_BACK\""
      printf '%s\n' "networks:" "  apps:" "    name: $apps" "    external: true"
    } > "$RP_DIR/conf/$name.yml"
    rp_labelled "$RV_IMAGE" "" own.yml "$name.yml" || return 1
    got="$(picks)"
    if [ "$name" = with ]; then
      same "with the page's label every start of Traefik finds Houndarr" "8 of 8" "$got"
    else
      case "$got" in
        *"then 502" | *"then 504") judge "$chance" OK "$got" ;;
        *) unsure "$chance" "$got" ;;
      esac
    fi
    rp_stop
  done
}

write_config || exit 1
started=0
# In this order whatever the arguments say: nginx's strip layout ends with Houndarr on another address.
for layout in own pass strip; do
  case " $* " in *" $layout "*) ;; *) continue ;; esac
  run_layout "$layout" || { judge "layout" NO "stopped early"; docker rm -f -v "$RP_HD" > /dev/null 2>&1; }
done
rp_done=1
