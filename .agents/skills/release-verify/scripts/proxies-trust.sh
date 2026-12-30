#!/usr/bin/env bash
# Full tier, proxies: whom the sign-in limit counts in the setups the page's "Trusted proxies"
# section describes, and in the wrong ones.
# Usage: bash proxies-trust.sh chain|example|outside|ipv6|same-machine     (each about 60 s)
#   chain          offset 38: a CDN's stand-in in front of nginx, Caddy and Traefik, with the page's
#                  lines for a CDN and without; then the CDN missing from the list, a host name in
#                  it, and FORWARDED_ALLOW_IPS
#   example        offset 39: the page's worked example with a fixed proxy address, in one Compose
#                  file; in two, for a reader whose network has no range yet and whose Houndarr
#                  shares another one with its apps; then the whole network in the list
#   outside        offsets 32 and 33: a proxy on the Docker host itself, and Houndarr's own port
#   ipv6           offset 40: IPv6 visitors, an IPv4 visitor written ::ffff:a.b.c.d, and a proxy
#                  that connects to Houndarr over IPv6
#   same-machine   offset 41: a proxy that connects to localhost, listed and not listed
# Controls run on RP_OPEN_IMAGE (v1.14.0), the last release that believed a made-up address; when
# that image is not local they are NOT RUN. The parts can run side by side.
# Prints PASS, FAIL, NOTE and NOT RUN lines, then "proxies-<part>: PASS|FAIL|NOT RUN".
# Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN.
# shellcheck disable=SC2034,SC2153,SC2154  # proxies-lib.sh sets and reads these

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-proxies}" || exit 1
. "$here/proxies-lib.sh"

part="${1:-}"
case "$part" in
  chain) slot=5 offset=38 images="$RP_NGINX_IMAGE $RP_CADDY_IMAGE $RP_TRAEFIK_IMAGE" ;;
  example) slot=6 offset=39 images="$RP_NGINX_IMAGE" ;;
  outside) slot=9 offset=32 images="$RP_NGINX_IMAGE" ;;
  ipv6) slot=7 offset=40 images="$RP_NGINX_IMAGE" ;;
  same-machine) slot=8 offset=41 images="$RP_NGINX_IMAGE" ;;
  *) echo "usage: bash proxies-trust.sh chain|example|outside|ipv6|same-machine" >&2; exit 2 ;;
esac
host=houndarr.example.com
base="https://$host"

rp_begin "$part" "$slot" "$offset"
# shellcheck disable=SC2086  # a list of image names
rp_have "$RV_IMAGE" $images || rp_skip
cfg="$RP_DIR/conf"

stop_here() { judge "$1" NO "${2:-see above}"; exit 1; }

config() { rp_config "$part" "$@" || exit 1; }  # config KEY=VALUE...: the files of this part, from the docs page

nginx_run() {  # nginx_run NAME FRONT_N BACK_N FILE [docker run args]: nginx with one config file
  local name="$1" f="$2" b="$3" file="$4"
  shift 4
  rp_proxy "$name" "$f" "$b" "$@" -v "$cfg/$file:/etc/nginx/conf.d/houndarr.conf:ro" -v "$RP_CERTS:/etc/nginx/ssl:ro" "$RP_NGINX_IMAGE"
}

again_with() {  # again_with TAG TRUSTED_PROXIES [docker run args]: the same data, other settings
  local trust="$2"
  rp_stop
  rp_tag="$1"
  rp_where="$part/$1 "
  shift 2
  rp_houndarr "$RV_IMAGE" "$trust" "$@" || stop_here "$rp_tag"
}

open_houndarr() {  # open_houndarr TAG TRUSTED_PROXIES [docker run args]: the open release on a new volume; false when not local
  local trust="$2"
  rp_tag="$1"
  rp_where="$part/$1 "
  shift 2
  docker image inspect "$RP_OPEN_IMAGE" > /dev/null 2>&1 || { not_run control "$RP_OPEN_IMAGE is not local"; return 1; }
  rp_vol open || stop_here volume
  rp_houndarr "$RP_OPEN_IMAGE" "$trust" "$@" || stop_here "$RP_OPEN_IMAGE"
}

inner() {  # inner KIND [told]: the reader's own proxy behind the CDN's stand-in, on .10
  local file="$1" args=()
  docker rm -f -v "$(rv_n rpx-chain-inner)" > /dev/null 2>&1
  case "$1" in
    nginx) nginx_run "$(rv_n rpx-chain-inner)" 0 10 nginx.conf ;;
    caddy)
      file="Caddyfile${2:+.told}"
      rp_proxy "$(rv_n rpx-chain-inner)" 0 10 -v "$cfg/$file:/etc/caddy/Caddyfile:ro" -v "$RP_CERTS:/certs:ro" "$RP_CADDY_IMAGE"
      ;;
    traefik)
      [ -z "${2:-}" ] || [ ! -s "$cfg/traefik.told" ] || args=("$(cat "$cfg/traefik.told")")
      rp_traefik "$(rv_n rpx-chain-inner)" 0 -- ${args[@]+"${args[@]}"}
      ;;
  esac || stop_here "$1"
  rp_reach "$host" "" 60
}

chain() {
  local at name got word n=17
  rp_nets || stop_here networks "no free range"
  rp_mock || stop_here mock
  config "inner=$(b_ip 10)" "outer=$(b_ip 11)" "proxy=$(b_ip 10)" "subnet=$RP_SUBNET"
  at="$(f_ip 2):443"
  rp_tag=both rp_where="chain/nginx "
  rp_vol data || stop_here volume
  # The labels are the page's Traefik example, which the other two proxies don't read. The list is
  # what the page says: the proxy's own IP, then the CDN's range.
  rp_labelled "$RV_IMAGE" "HOUNDARR_TRUSTED_PROXIES=$(b_ip 10),$(b_ip 11)/32" own.yml || exit 1
  nginx_run "$RP_PX" 2 11 outer.conf -p "$RP_PORT:443" || stop_here "outer proxy"
  inner nginx || exit 1
  rp_e2e "fresh install behind two proxies" first "$base"
  rp_limits "$base" "$at" 10
  for name in caddy traefik; do
    rp_where="chain/$name "
    inner "$name" told || continue
    same "with the page's lines for a CDN, one visitor" "$RP_FIVE 429" "$(rp_visit "$n" "$base" "$at" tries 6)"
    same "a second visitor can still try" 401 "$(rp_visit $((n + 1)) "$base" "$at" tries 1)"
    same "a made-up X-Forwarded-For gets no extra try" "$RP_FIVE 429 429" "$(rp_visit $((n + 2)) "$base" "$at" tries 7 --forge xff)"
    inner "$name" || continue
    rp_visit $((n + 3)) "$base" "$at" tries 6 > /dev/null
    got="$(rp_visit $((n + 4)) "$base" "$at" tries 1)"
    if [ "$got" = 429 ]; then
      judge "control: without those lines everyone shares one limit" OK "$got"
    else
      note "without the page's lines for a CDN" "a second visitor gets $got, so $name no longer needs them"
    fi
    n=$((n + 5))
  done

  rp_where="chain/cdn-missing "
  inner nginx || exit 1
  again_with cdn-missing "$(b_ip 10)"
  rp_reach "$host" "" 30 || exit 1
  rp_shared "with the CDN not listed everyone shares one limit" "$base" "$at" 10
  same "and a made-up X-Forwarded-For does not get around it" "429 429" "$(rp_visit 12 "$base" "$at" tries 2 --forge xff)"

  again_with name-listed houndarr-proxy -e 'FORWARDED_ALLOW_IPS=*'
  rp_reach "$host" "" 30 || exit 1
  same "FORWARDED_ALLOW_IPS=* gives a made-up address no extra try" "$RP_FIVE 429 429" "$(rp_visit 13 "$base" "$at" tries 7 --forge xff)"
  word='HOUNDARR_TRUSTED_PROXIES: entry 1 is not an IP address or subnet; skipping it'
  got="$(rv_count "$RP_HD" "$word")"
  judge "a host name in the list is named in the log" "$([ "$got" -ge 1 ] && echo OK || echo NO)" "x$got"
  same "and with no proxy listed everyone shares one limit" 429 "$(rp_visit 14 "$base" "$at" tries 1)"
  rp_stop judge

  if open_houndarr control "" -e 'FORWARDED_ALLOW_IPS=*'; then
    rp_reach "$host" "" 30 || exit 1
    same "setup on ${RP_OPEN_IMAGE##*:}" 303 "$(rp_visit 28 "$base" "$at" setup)"
    same "control: ${RP_OPEN_IMAGE##*:} with FORWARDED_ALLOW_IPS=* gave endless tries" "$RP_FIVE 401 401" "$(rp_visit 13 "$base" "$at" tries 7 --forge xff)"
    rp_stop
  fi
}

page_net() {  # page_net KEY=VALUE...: a free /24 for the page's own Compose file, which makes the network itself; writes the config
  # The network of the worked example is the visitors' too, so FRONT is BACK; f_ip N starts at .50.
  RP_FRONT="$RP_BACK"
  rp_back_net || stop_here networks "no free range"
  RP_F="$RP_B" RP_F0=50
  docker network rm "$RP_BACK" > /dev/null
  rp_vol data || stop_here volume
  config "net=$RP_BACK" "prefix=$RP_B" "port=$RP_PORT" "volume=$RP_VOL" "$@"
  mkdir -p "$cfg/ssl"
  cp "$RP_CERTS/cert.pem" "$RP_CERTS/key.pem" "$cfg/ssl/"
  printf '%s\n' "services:" "  houndarr:" "    image: $RV_IMAGE" "    pull_policy: never" "    container_name: $RP_HD" \
    "    environment:" "      - TZ=UTC" > "$cfg/houndarr-too.yml"
  printf '%s\n' "services:" "  nginx:" "    image: $RP_NGINX_IMAGE" "    pull_policy: never" "    container_name: $RP_PX" > "$cfg/nginx-too.yml"
  cat "$cfg/houndarr-too.yml" "$cfg/nginx-too.yml" | awk '!/^services:/ || !seen++' > "$cfg/both-too.yml"
}

try_compose() {  # try_compose PROJECT FILE... -- COMMAND...: docker compose in the config folder, what it said in $RP_DIR/compose
  local project="$1" files=()
  shift
  while [ "$1" != -- ]; do files+=(-f "$cfg/$1"); shift; done
  shift
  docker compose --project-directory "$cfg" -p "$(rv_n "rpx-$part-$project")" "${files[@]}" "$@" > "$RP_DIR/compose" 2>&1
}

compose() {  # compose PROJECT FILE... -- COMMAND...: the same, and the part ends when it fails
  try_compose "$@" || stop_here "docker compose, $1" "$(tail -3 "$RP_DIR/compose" | tr '\n' ' ')"
}

ip_of() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$1" | sed 's/ $//'; }  # ip_of CONTAINER: its address on each of its networks

houndarr_from() {  # houndarr_from FILE: Houndarr from this file of the page's, beside the proxy that runs
  compose houndarr "$1" houndarr-too.yml apps-too.yml -- up -d
  rp_up || exit 1
  # The page's own advice: nginx looks `houndarr` up only when it starts.
  docker exec "$RP_PX" nginx -s reload > /dev/null 2>&1
  rp_reach "$host" "" 60 || exit 1
}

old_net_gone() {  # old_net_gone: the page's `docker network rm`, for a network that docker compose down left there
  docker network inspect "$RP_BACK" > /dev/null 2>&1 || { note "docker network rm" "docker compose down took the network away"; return; }
  docker network rm "$RP_BACK" > /dev/null || stop_here "docker network rm" "$RP_BACK is still in use"
}

by_name() {  # by_name: what Houndarr's connection test says of http://mock:9100/sonarr
  local jar="$RP_DIR/jar"
  rm -f "$jar"
  rp_curl "$host" /login -c "$jar" --data-urlencode username=admin --data-urlencode "password=$RV_PASS" > /dev/null
  rp_curl "$host" /settings/instances/test-connection -b "$jar" -H "X-CSRF-Token: $(rv_csrf "$jar")" \
    -d type=sonarr -d api_key=rv-sonarr-key --data-urlencode url=http://mock:9100/sonarr > /dev/null
  grep -oE 'Connected to [A-Z][a-z]+|Connection failed[^<]*' "$RP_DIR/body" | head -1
}

example() {
  local at got proxy apps
  got="$(grep -rhoE 'HOUNDARR_TRUSTED_PROXIES=[0-9][0-9./,]*' "$RV_DOCS" "$RV_WT/docker-compose.yml" | sort | uniq -c | tr -s ' ' | tr '\n' ';')"
  judge "docs: no example lists a whole network" "$(case "$got" in '' | */*) echo NO ;; *) echo OK ;; esac)" "$got"
  page_net
  rv_track container "$RP_HD"
  rv_track container "$RP_PX"
  proxy="$(b_ip 250)" at="$(b_ip 250):443" apps="$RP_BACK-apps"
  rp_tag=one rp_where="example/one-file "
  compose one one.yml both-too.yml -- up -d
  rp_up || exit 1
  rp_mock || stop_here mock
  rp_reach "$host" "" 60 || exit 1
  same "the proxy has the page's address" "$proxy" "$(ip_of "$RP_PX")"
  got="$(ip_of "$RP_HD")"
  judge "Docker gave Houndarr one from the start of the range" "$([ "${got##*.}" -lt 128 ] && echo OK || echo NO)" "$got"
  same "Houndarr's own port is not published" "" "$(docker port "$RP_HD")"
  rp_e2e "fresh install" first "$base"
  rp_limits "$base" "$at" 10
  same "another container, straight to Houndarr with a made-up X-Forwarded-For" "$RP_FIVE 429 429" "$(rp_beside 90 tries 7 --forge xff)"
  got="$(docker logs "$RP_PX" 2> /dev/null | awk '/GET \/api\/health/ {a = $1} END {print a}')"
  if [ "$got" = "$(b_ip 1)" ]; then
    same "this machine, seen as the network's gateway, with one through the proxy" "$RP_FIVE 429 429" "$(rp_host_visit "$base" tries 7 --forge xff)"
  else
    not_run "this machine as the gateway" "the proxy saw ${got:-nothing}: this Docker keeps the visitor's address"
  fi

  # A reader with a file for each, whose proxy network has no range yet. Houndarr is in a second
  # network with its apps, the `default` of its file.
  rp_tag=old rp_where="example/old-network "
  rv_logs "$RP_HD" "rpx-example-one-houndarr"
  docker rm -f -v "$(rv_n rpx-example-mock)" > /dev/null
  compose one one.yml both-too.yml -- down
  rv_net "$apps" || stop_here networks "no free range"
  rp_mock "$apps" || stop_here mock
  printf '%s\n' "networks:" "  default:" "    name: $apps" "    external: true" > "$cfg/apps-too.yml"
  compose proxy old-proxy.yml nginx-too.yml -- up -d
  houndarr_from two-apps.yml
  got="$(try_compose proxy two-proxy.yml nginx-too.yml -- up -d && echo started || echo failed), the proxy $(docker inspect -f '{{.State.Status}}' "$RP_PX")"
  same "control: the page's file for the proxy, without its steps first" "failed, the proxy exited" "$got"
  echo "      $(tail -1 "$RP_DIR/compose" | cut -c1-200)"
  rv_logs "$RP_HD" "rpx-example-old-houndarr"
  compose proxy two-proxy.yml nginx-too.yml -- down
  compose houndarr two-apps.yml houndarr-too.yml apps-too.yml -- down
  old_net_gone
  docker network create "$RP_BACK" > /dev/null || stop_here networks "Docker made none without a range"
  same "control: the same on a network made with docker network create" failed "$(try_compose proxy two-proxy.yml nginx-too.yml -- up -d && echo started || echo failed)"
  echo "      $(tail -1 "$RP_DIR/compose" | cut -c1-200)"
  compose proxy two-proxy.yml nginx-too.yml -- down
  old_net_gone

  rp_tag=two rp_where="example/two-files "
  compose proxy two-proxy.yml nginx-too.yml -- up -d
  houndarr_from two-apps.yml
  same "after the page's steps the proxy has its address, and is in no other network" "$proxy" "$(ip_of "$RP_PX")"
  rp_e2e "the same data, and an app reached by its name" again "$base"
  same "one visitor" "$RP_FIVE 429" "$(rp_visit 10 "$base" "$at" tries 6)"
  same "a second visitor can still try" 401 "$(rp_visit 11 "$base" "$at" tries 1)"
  same "another container beside the proxy, with a made-up X-Forwarded-For" "$RP_FIVE 429 429" "$(rp_beside 90 tries 7 --forge xff)"
  same "another container beside the apps, with one too" "$RP_FIVE 429 429" "$(rp_from "$apps" - http://houndarr:8877 houndarr:8877 tries 7 --forge xff)"
  same "the connection test finds an app by its name" "Connected to Sonarr" "$(by_name)"
  rv_logs "$RP_HD" "rpx-example-apps-houndarr"
  houndarr_from two-houndarr.yml
  got="$(by_name)"
  judge "control: and not without the network they share" "$(case "$got" in 'Connection failed'*) echo OK ;; *) echo NO ;; esac)" "$got"

  # The same address from here on, since nginx looked it up once.
  RP_HD_NET=(--network "name=$RP_BACK,ip=$(ip_of "$RP_HD"),alias=houndarr" --network "name=$apps,alias=houndarr")
  again_with network "$RP_SUBNET,$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$apps")"
  rp_reach "$host" "" 60 || exit 1
  same "the page's warning holds: with whole networks listed, another container has endless tries" "$RP_FIVE 401 401" "$(rp_beside 90 tries 7 --forge xff)"
  same "and so has one beside the apps" "$RP_FIVE 401 401" "$(rp_from "$apps" - http://houndarr:8877 houndarr:8877 tries 7 --forge xff)"
  rp_stop judge

  if open_houndarr control "$proxy"; then
    rp_reach "$host" "" 60 || exit 1
    same "setup on ${RP_OPEN_IMAGE##*:}" 303 "$(rp_host_visit "$base" setup)"
    same "control: ${RP_OPEN_IMAGE##*:} gave endless tries with the proxy's own IP listed" "$RP_FIVE 401 401" "$(rp_visit 11 "$base" "$at" tries 7 --forge xff)"
    rp_stop
  fi
}

outside() {
  local at own got
  own="$(rv_port 33)"
  page_net "inner=$own"
  rv_track container "$RP_HD"
  at="$(b_ip 1):$RP_PORT"
  rp_tag=page rp_where="outside/page "
  compose app page.yml houndarr-too.yml -- up -d
  rp_up || exit 1
  rp_mock || stop_here mock
  rp_proxy "$RP_PX" 0 0 --network host -v "$cfg/houndarr.conf:/etc/nginx/conf.d/default.conf:ro" -v "$cfg/ssl:/etc/nginx/ssl:ro" "$RP_NGINX_IMAGE" || stop_here nginx
  rp_reach "$host" "" 60 || exit 1
  rp_e2e "fresh install" first "$base"
  rp_limits "$base" "$at" 10
  same "another container, straight to Houndarr with a made-up X-Forwarded-For" "$RP_FIVE 429 429" "$(rp_beside 90 tries 7 --forge xff)"
  # A container on another network comes to a published port as the gateway of Houndarr's.
  rv_net "$RP_BACK-away" || stop_here networks "no free range"
  got="$(docker network inspect -f '{{range .IPAM.Config}}{{.Gateway}}{{end}}' "$RP_BACK-away")"
  judge "another network can't reach the port, which is this machine's own" \
    "$(case "$(rp_from "$RP_BACK-away" - "http://$got:$own" "$got:$own" tries 1)" in *Refused*) echo OK ;; *) echo NO ;; esac)" "$got:$own"
  rv_logs "$RP_HD" "rpx-outside-page-houndarr"
  rp_tag=open rp_where="outside/open "
  compose app open.yml houndarr-too.yml -- up -d
  rp_up || exit 1
  same "control: with the port open to everyone, that network has endless tries" "$RP_FIVE 401 401" \
    "$(rp_from "$RP_BACK-away" - "http://$got:$own" "$got:$own" tries 7 --forge xff)"
  rp_stop judge
  docker network rm "$RP_BACK-away" > /dev/null
}

ipv6() {
  local at6 at4
  if ! rp_nets v6; then
    not_run networks "this Docker made no network with IPv6: $(head -c 200 "$RP_DIR/net" | tr '\n' ' ')"
    rp_skip
  fi
  rp_mock || stop_here mock
  config "houndarr6=$RP_B6::20"
  RP_HD_NET=(--network "name=$RP_BACK,ip=$(b_ip 20),ip6=$RP_B6::20,alias=houndarr")
  at4="$(f_ip 2)"
  at6="[$RP_F6::2]:443"
  rp_tag=visitors rp_where="ipv6/visitors "
  rp_vol data || stop_here volume
  # Houndarr listens on IPv4 only here, its default, while its name has an IPv6 address too.
  rp_houndarr "$RV_IMAGE" "$(b_ip 10)" || exit 1
  nginx_run "$RP_PX" 2 10 houndarr.conf -p "$RP_PORT:443" || stop_here nginx
  rp_reach "$host" "" 60 || exit 1
  rp_e2e "fresh install" first "$base"
  RP_V6=1
  rp_limits "$base" "$at6" 16
  RP_V6=""
  same "an IPv4 visitor, 3 tries" "401 401 401" "$(rp_visit 10 "$base" "$at4:443" tries 3)"
  same "the same visitor written as ::ffff:$(f_ip 10) has 2 left" "401 401 429" "$(rp_visit 10 "$base" "$at4:8443" tries 3)"
  same "another IPv4 visitor there can still try" 401 "$(rp_visit 11 "$base" "$at4:8443" tries 1)"

  again_with proxy-over-ipv6 "$RP_B6::10" -e HOUNDARR_HOST=::
  rp_reach over6.example.com "" 30 || exit 1
  rp_e2e "after a restart with HOUNDARR_HOST=::" again https://over6.example.com
  rp_limits https://over6.example.com "$at4:443" 10
  rp_healthy

  again_with subnet-ipv6 "$RP_B6::/64" -e HOUNDARR_HOST=::
  rp_reach over6.example.com "" 30 || exit 1
  same "an IPv6 subnet in the list, one visitor" "$RP_FIVE 429" "$(rp_visit 10 https://over6.example.com "$at4:443" tries 6)"
  same "an IPv6 subnet in the list, a second visitor" 401 "$(rp_visit 11 https://over6.example.com "$at4:443" tries 1)"

  again_with only-ipv4-listed "$(b_ip 10)" -e HOUNDARR_HOST=::
  rp_reach over6.example.com "" 30 || exit 1
  rp_shared "with only the proxy's IPv4 address listed everyone shares one limit" https://over6.example.com "$at4:443" 10
  rp_stop judge
}

beside() {  # beside: nginx in Houndarr's own network namespace; it goes when that container goes
  docker rm -f -v "$RP_PX" > /dev/null 2>&1
  rv_run "$RP_PX" --network "container:$RP_HD" -v "$cfg/houndarr.conf:/etc/nginx/conf.d/houndarr.conf:ro" \
    -v "$RP_CERTS:/etc/nginx/ssl:ro" "$RP_NGINX_IMAGE" > /dev/null || stop_here nginx
  rp_reach "$host" "" 60 || exit 1
}

same_machine() {
  local at
  rp_nets || stop_here networks "no free range"
  rp_mock || stop_here mock
  config
  at="$(f_ip 2):443"
  RP_HD_NET=(--network "name=$RP_FRONT,ip=$(f_ip 2),gw-priority=1" --network "name=$RP_BACK,ip=$(b_ip 20)" -p "$RP_PORT:443")
  rp_tag=listed rp_where="same-machine/listed "
  rp_vol data || stop_here volume
  rp_houndarr "$RV_IMAGE" 127.0.0.1 || exit 1
  beside
  rp_e2e "fresh install" first "$base"
  rp_limits "$base" "$at" 10

  again_with not-listed ""
  beside
  rp_shared "127.0.0.1 not listed" "$base" "$at" 10
  rp_stop judge

  if open_houndarr control ""; then
    beside
    same "setup on ${RP_OPEN_IMAGE##*:}" 303 "$(rp_visit 28 "$base" "$at" setup)"
    same "control: ${RP_OPEN_IMAGE##*:} trusted 127.0.0.1 without being told, one visitor" "$RP_FIVE 429" "$(rp_visit 10 "$base" "$at" tries 6)"
    same "control: and a second one could still try" 401 "$(rp_visit 11 "$base" "$at" tries 1)"
    rp_stop
  fi
}

echo "== $part at $(rv_now), port $RP_PORT"
case "$part" in
  chain) chain ;;
  example) example ;;
  outside) outside ;;
  ipv6) ipv6 ;;
  same-machine) same_machine ;;
esac
rp_done=1
