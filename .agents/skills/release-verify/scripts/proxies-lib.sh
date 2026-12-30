# shellcheck shell=bash
# Full tier, proxies: what proxies-lane.sh and proxies-trust.sh share. Bash; source it after rv.sh.
#   . "$RV_BIN/proxies-lib.sh"; rp_begin LABEL SLOT OFFSET
# rp_begin names everything of this part $(rv_n rpx-LABEL-...) and sets an exit trap that saves the
# logs and configs, removes this part's own containers and networks and prints the verdict line.
# Volumes stay for cleanup.sh. Every object goes into created.txt.
#
# The network plan of a part: FRONT is where visitors are, on a documentation range (RFC 5737), so
# no proxy takes them for its own LAN; BACK is a private /24 that only the proxies, Houndarr and the
# mock share. f_ip N and b_ip N give the Nth address. Fixed addresses: proxy .2 on FRONT and .10 on
# BACK, Houndarr .20 on BACK as `houndarr`, the mock on BACK as `mock`, visitors from .10 on FRONT.
# This machine's own requests come through the published port, so the proxy sees FRONT's gateway.

RP_PAGE="$RV_DOCS/guides/reverse-proxy.md"
RP_NGINX_IMAGE="${RP_NGINX_IMAGE:-nginx:alpine}"
RP_CADDY_IMAGE="${RP_CADDY_IMAGE:-caddy:alpine}"
RP_TRAEFIK_IMAGE="${RV_TRAEFIK_IMAGE:-traefik:v3.6}"
RP_NPM_IMAGE="${RP_NPM_IMAGE:-jc21/nginx-proxy-manager:2.17.1}"
RP_SWAG_IMAGE="${RP_SWAG_IMAGE:-lscr.io/linuxserver/swag:5.12.1}"
# The last release that took a made-up X-Forwarded-For for the visitor (#1056).
RP_OPEN_IMAGE="${RP_OPEN_IMAGE:-ghcr.io/av1155/houndarr:v1.14.0}"
export PYTHONDONTWRITEBYTECODE=1

rp_fails=0
rp_unsure=0
rp_where=""
judge() {  # judge NAME OK|NO OBSERVED
  if [ "$2" = OK ]; then echo "PASS  $rp_where$1: $3"; else echo "FAIL  $rp_where$1: $3"; rp_fails=$((rp_fails + 1)); fi
}
same() { judge "$1" "$([ "$3" = "$2" ] && echo OK || echo NO)" "$3$([ "$3" = "$2" ] || echo " (want $2)")"; }  # same NAME WANT GOT
note() { echo "NOTE  $rp_where$1: $2"; }  # note NAME WHAT: a third party's own behaviour, judged by the reader
not_run() { echo "NOT RUN  $rp_where$1: $2"; }
unsure() { echo "INCONCLUSIVE  $rp_where$1: $2"; rp_unsure=1; }  # unsure NAME OBSERVED: a control that showed nothing this time

rp_py() { "$RV_WT/.venv/bin/python" "$@"; }

rp_says() { tr -s '[:space:]' ' ' < "$RP_PAGE" | grep -qF -- "$1"; }  # rp_says SENTENCE: the page has it, line breaks aside

rp_config() {  # rp_config KIND KEY=VALUE...: this part's files in $RP_DIR/conf, from the docs page
  rp_py "$RV_BIN/proxies-config.py" "$1" "$RP_PAGE" "$RP_DIR/conf" "${@:2}" > "$RP_DIR/config" 2>&1 \
    || { judge "config from the docs page" NO "$(cat "$RP_DIR/config")"; return 1; }
}

rp_have() {  # rp_have IMAGE...: true when every image is local; names the missing ones as NOT RUN
  local i miss=0
  for i in "$@"; do
    docker image inspect "$i" > /dev/null 2>&1 || { not_run image "$i is not local; ask the user before pulling it"; miss=1; }
  done
  return "$miss"
}

rp_ca() {  # rp_ca: a certificate authority and one certificate for example.com and *.example.com, once per run
  RP_CERTS="$RV_TMP/rpx-certs"
  if mkdir "$RP_CERTS" 2> /dev/null; then
    # The last command decides: a certificate that doesn't verify means an earlier step failed.
    if (
      cd "$RP_CERTS" || exit 1
      umask 077
      printf '%s\n' '[req]' 'distinguished_name=dn' 'prompt=no' '[dn]' 'CN=Release check CA' \
        '[ca]' 'basicConstraints=critical,CA:TRUE' 'keyUsage=critical,keyCertSign,cRLSign' \
        'subjectKeyIdentifier=hash' > ca.cnf
      printf '%s\n' '[req]' 'distinguished_name=dn' 'prompt=no' '[dn]' 'CN=example.com' > leaf.cnf
      printf '%s\n' 'basicConstraints=critical,CA:FALSE' \
        'keyUsage=critical,digitalSignature,keyEncipherment' 'extendedKeyUsage=serverAuth' \
        'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' \
        'subjectAltName=DNS:example.com,DNS:*.example.com' > leaf.ext
      openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 30 -config ca.cnf -extensions ca -keyout ca.key -out ca.pem
      openssl req -new -newkey rsa:2048 -nodes -sha256 -config leaf.cnf -keyout key.pem -out leaf.csr
      openssl x509 -req -in leaf.csr -CA ca.pem -CAkey ca.key -CAcreateserial -sha256 -days 30 -extfile leaf.ext -out leaf.pem
      cat leaf.pem ca.pem > cert.pem
      openssl verify -CAfile ca.pem leaf.pem
    ) > "$RV_TMP/rpx-certs.log" 2>&1; then
      touch "$RP_CERTS/done"
    else
      cat "$RV_TMP/rpx-certs.log"
      rm -r "$RP_CERTS"
      return 1
    fi
  fi
  local end=$(($(date -u +%s) + 30))
  until [ -e "$RP_CERTS/done" ]; do
    [ "$(date -u +%s)" -lt "$end" ] || { echo "rp_ca: $RP_CERTS has no finished certificate; remove the folder and retry"; return 1; }
    sleep 1
  done
}

rp_begin() {  # rp_begin LABEL SLOT OFFSET: names, folders, a free port and the exit trap
  RP_LABEL="$1"
  RP_SLOT="$2"
  RP_PORT="$(rv_port "$3")"
  RP_HD="$(rv_n "rpx-$1-houndarr")"
  RP_PX="$(rv_n "rpx-$1-proxy")"
  RP_FRONT="$(rv_n "rpx-$1-front")"
  RP_BACK="$(rv_n "rpx-$1-back")"
  RP_DIR="$RV_TMP/rpx-$1"
  RP_SFX="$(date -u +%H%M%S)"
  RP_CTRS="$RP_HD $RP_PX"
  RP_V6=""
  rp_tag=start
  rp_done=0
  trap rp_end EXIT
  trap 'exit 130' INT TERM
  rv_stopped && exit 1
  # gw-priority, which decides whose gateway a visitor is, came with Docker 28.
  if [ "$(docker version --format '{{.Server.Version}}' | cut -d. -f1)" -lt 28 ]; then
    not_run docker "it is older than 28"
    rp_skip
  fi
  rp_clear
  [ ! -d "$RP_DIR" ] || rm -r "$RP_DIR"
  mkdir -p "$RP_DIR"
  local busy
  busy="$(lsof -nP -iTCP:"$RP_PORT" -sTCP:LISTEN 2> /dev/null | awk 'NR == 2 {print $1, $2}')"
  [ -z "$busy" ] || { judge port NO "$RP_PORT is used by $busy"; exit 1; }
  rp_ca || exit 1
}

rp_clear() {  # rp_clear: remove this part's containers and networks, also an earlier try's
  local c
  for c in $(docker ps -a --filter "name=^/$(rv_n "rpx-$RP_LABEL")-" --format '{{.Names}}'); do
    grep -qxF "container $c" "$RV_CREATED" && docker rm -f -v "$c" > /dev/null 2>&1
  done
  for c in "$RP_FRONT" "$RP_BACK" "$RP_BACK-away" "$RP_BACK-apps" "$(rv_n "rpx-$RP_LABEL-apps")"; do
    grep -qxF "network $c" "$RV_CREATED" && docker network rm "$c" > /dev/null 2>&1
  done
  return 0
}

rp_log() {  # rp_log CONTAINER LABEL: save a proxy's log without private keys: NPM writes an uploaded one to it
  docker logs "$1" 2>&1 | sed -E -e 's/-----BEGIN [A-Z ]*PRIVATE KEY-----.*-----END [A-Z ]*PRIVATE KEY-----/(key)/' \
    -e '/-----BEGIN [A-Z ]*PRIVATE KEY-----/,/-----END [A-Z ]*PRIVATE KEY-----/d' > "$RV_ART/logs/$2.log"
}

rp_end() {  # rp_end: the exit trap
  # A second signal, as when the whole process group gets one, would end the cleanup.
  trap '' INT TERM
  local c
  trap - EXIT
  rp_where=""
  for c in $RP_CTRS; do
    docker container inspect "$c" > /dev/null 2>&1 && rp_log "$c" "${c#"$RV_PREFIX"}-end"
  done
  rp_clear
  c="$RV_ART/logs/rpx-conf/$RP_LABEL"
  [ ! -d "$RP_DIR/conf" ] || { mkdir -p "$c" && tar -C "$RP_DIR/conf" --exclude '*.pem' -cf - . | tar -C "$c" -xf -; }
  [ "$rp_done" = 1 ] || { echo "FAIL  the part ended before its last check"; rp_fails=$((rp_fails + 1)); }
  if [ "$rp_fails" -gt 0 ]; then echo "proxies-$RP_LABEL: FAIL ($rp_fails)"; exit 1; fi
  if [ "$rp_unsure" = 1 ]; then echo "proxies-$RP_LABEL: INCONCLUSIVE"; exit 4; fi
  echo "proxies-$RP_LABEL: PASS"
  exit 0
}

rp_skip() {  # rp_skip: end a part that can't run here; the reasons were printed
  trap - EXIT
  rp_clear
  echo "proxies-$RP_LABEL: NOT RUN"
  exit 3
}

f_ip() { if [ -n "$RP_V6" ]; then printf '%s::%x\n' "$RP_F6" "$1"; else echo "$RP_F$((RP_F0 + $1))"; fi; }
b_ip() { echo "$RP_B$1"; }

rp_nets() {  # rp_nets [v6|home]: FRONT and BACK on the first free ranges from this part's slot on; home: FRONT on a private range
  local i=0 n p six
  RP_SIX=""
  [ "${1:-}" != v6 ] || RP_SIX=v6
  while [ "$i" -lt 16 ]; do
    n=$(((RP_SLOT + i) % 16))
    if [ "${1:-}" = home ]; then p="10.216.$((RP_SLOT + n / 8))"; elif [ "$n" -lt 8 ]; then p=203.0.113; else p=198.51.100; fi
    RP_F="$p."
    RP_F0=$((n % 8 * 32))
    RP_F6="2001:db8:214:$(printf '%x' $((n + 1)))"
    six=()
    [ -z "$RP_SIX" ] || six=(--ipv6 --subnet "$RP_F6::/64" --gateway "$RP_F6::1")
    rv_net "$RP_FRONT" --subnet "$p.$RP_F0/27" --gateway "$p.$((RP_F0 + 1))" ${six[@]+"${six[@]}"} 2> "$RP_DIR/net" && break
    i=$((i + 1))
  done
  rp_back_net || return 1
  docker network inspect "$RP_FRONT" > /dev/null 2>&1 || { cat "$RP_DIR/net"; return 1; }
}

rp_back_net() {  # rp_back_net: BACK alone; addresses from .128 on are for containers without a fixed one
  local i=0 n six
  while [ "$i" -lt 40 ]; do
    n=$(((RV_PORT_BASE / 20 + RP_SLOT + i) % 200 + 20))
    RP_B="10.214.$n."
    case "$RV_LAN_IP" in 10.214.*) RP_B="10.215.$n." ;; esac
    RP_B6="fd00:214:$(printf '%x' "$n")"
    RP_SUBNET="${RP_B}0/24"
    six=()
    [ -z "${RP_SIX:-}" ] || six=(--ipv6 --subnet "$RP_B6::/64" --gateway "$RP_B6::1")
    rv_net "$RP_BACK" --subnet "$RP_SUBNET" --ip-range "${RP_B}128/25" --gateway "${RP_B}1" ${six[@]+"${six[@]}"} 2> "$RP_DIR/net" && break
    i=$((i + 10))
  done
  docker network inspect "$RP_BACK" > /dev/null 2>&1 || { cat "$RP_DIR/net"; return 1; }
  RP_HD_NET=(--network "name=$RP_BACK,ip=$(b_ip 20),alias=houndarr")
}

rp_mock() {  # rp_mock [NETWORK]: the mock *arr as `mock`, on BACK or on another network
  local m
  m="$(rv_n "rpx-$RP_LABEL-mock")"
  RP_CTRS="$RP_CTRS $m"
  rv_mock "$m" "${1:-$RP_BACK}" mock --items 200 --seed 42 > /dev/null
}

rp_vol() {  # rp_vol WHAT: a new, empty volume for the next Houndarr, in RP_VOL
  RP_VOL="$(rv_n "rpx-$RP_LABEL-$1-$RP_SFX")"
  rv_vol "$RP_VOL"
}

rp_houndarr() {  # rp_houndarr IMAGE TRUSTED_PROXIES [docker run args]: Houndarr on RP_VOL, up and logged as started
  local image="$1" trust="$2"
  shift 2
  rv_run "$RP_HD" "${RP_HD_NET[@]}" -e TZ=UTC -e HOUNDARR_SECURE_COOKIES=true \
    -e "HOUNDARR_TRUSTED_PROXIES=$trust" -v "$RP_VOL:/data" "$@" "$image" > /dev/null || return 1
  rp_up
}

rp_up() {
  rv_wait "$RP_HD" 'Application startup complete' 120 > "$RP_DIR/up" && return 0
  judge startup NO "$(cat "$RP_DIR/up")"
  docker logs "$RP_HD" 2>&1 | tail -5
  return 1
}

rp_health() {  # rp_health: what Docker says of Houndarr's health, once it is healthy or after 90 s
  local end state
  end=$(($(date -u +%s) + 90))
  while :; do
    state="$(docker inspect -f '{{.State.Health.Status}}' "$RP_HD" 2> /dev/null)"
    if [ "$state" = healthy ] || [ "$(date -u +%s)" -ge "$end" ] || ! rv_alive "$RP_HD"; then break; fi
    sleep 1
  done
  echo "$state"
}

rp_healthy() { same "container health" healthy "$(rp_health)"; }  # rp_healthy: the image's own check passes; it asks the unprefixed path

rp_stop() {  # rp_stop [judge]: stop and remove Houndarr, keep its log; with judge: quick, exit 0, no error lines
  local t0 took state log bad
  t0="$(date -u +%s)"
  docker stop -t 30 "$RP_HD" > /dev/null
  took=$(($(date -u +%s) - t0))
  state="$(rv_exit "$RP_HD")"
  log="rpx-$RP_LABEL-$rp_tag-houndarr"
  rv_logs "$RP_HD" "$log"
  docker rm -v "$RP_HD" > /dev/null
  [ "${1:-}" = judge ] || return 0
  judge stop "$([ "$took" -le 10 ] && [ "${state#exited 0 }" != "$state" ] && echo OK || echo NO)" "$state after ${took}s"
  bad="$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/$log.log")"
  judge log "$([ "$bad" = 0 ] && grep -qF 'Application startup complete' "$RV_ART/logs/$log.log" && echo OK || echo NO)" "$bad error lines (want 0, and the startup line in $log.log)"
}

rp_proxy() {  # rp_proxy NAME FRONT_N BACK_N [docker run args] IMAGE [cmd]: 0 leaves a network out
  local name="$1" f="$2" b="$3" nets=() f6="" b6=""
  shift 3
  case " $RP_CTRS " in *" $name "*) ;; *) RP_CTRS="$RP_CTRS $name" ;; esac
  [ -z "${RP_SIX:-}" ] || { f6=",ip6=$RP_F6::$f"; b6=",ip6=$RP_B6::$b"; }
  [ "$f" = 0 ] || nets+=(--network "name=$RP_FRONT,ip=$(f_ip "$f"),gw-priority=1$f6")
  [ "$b" = 0 ] || nets+=(--network "name=$RP_BACK,ip=$(b_ip "$b")$b6")
  rv_run "$name" "${nets[@]}" "$@" > /dev/null
}

rp_curl() {  # rp_curl HOST PATH [curl args]: "STATUS HTTP-VERSION LOCATION" through the published port; body in $RP_DIR/body
  local host="$1" where="$2"
  shift 2
  : > "$RP_DIR/body"
  curl -s -m 20 --noproxy '*' --cacert "$RP_CERTS/ca.pem" --connect-to "$host:443:127.0.0.1:$RP_PORT" \
    -o "$RP_DIR/body" -w '%{http_code} %{http_version} %header{location}\n' "$@" "https://$host$where"
}

rp_settled() {  # rp_settled WANT CAP HOST PATH: the status once it is WANT, or the last one after CAP seconds
  local want="$1" end got
  end=$(($(date -u +%s) + $2))
  while :; do
    got="$(rp_curl "$3" "$4" | cut -d' ' -f1)"
    [ "$got" != "$want" ] && [ "$(date -u +%s)" -lt "$end" ] || break
    sleep 1
  done
  echo "$got"
}

rp_reach() {  # rp_reach HOST BASE_PATH CAP: wait until Houndarr answers its health check through the proxy
  local end got
  end=$(($(date -u +%s) + $3))
  while :; do
    got="$(rp_curl "$1" "$2/api/health")"
    [ "${got%% *}" = 200 ] && grep -qF '"ok"' "$RP_DIR/body" && return 0
    # An nginx whose upstream has no address yet starts again and again (restart: unless-stopped).
    case "$(docker inspect -f '{{.State.Status}}' "$RP_PX" 2> /dev/null)" in running | restarting) ;; *) break ;; esac
    [ "$(date -u +%s)" -lt "$end" ] || break
    sleep 1
  done
  judge reachable NO "https://$1$2/api/health gave '$got' for ${3}s"
  docker logs "$RP_PX" 2>&1 | tail -8
  return 1
}

rp_e2e() {  # rp_e2e NAME PHASE BASE: e2e-pass.py from the host through the published port
  local log ok=NO
  log="$RV_ART/logs/rpx-$RP_LABEL-$rp_tag-$2-$(date -u +%H%M%S).txt"
  rp_py "$RV_BIN/e2e-pass.py" "$3" --phase "$2" --mock http://mock:9100/sonarr \
    --connect "127.0.0.1:$RP_PORT" --ca "$RP_CERTS/ca.pem" --secure-cookies > "$log" 2>&1 && ok=OK
  judge "$1" "$ok" "$(grep -c '^PASS' "$log") steps passed, $(grep -c '^FAIL' "$log") failed (${log##*/})"
  [ "$ok" = OK ] || { grep -v '^PASS' "$log" | sed 's/^/      /'; return 1; }
}

rp_browser() {  # rp_browser BASE PROTOCOL [ENGINE]: proxies-browser.py through the published port
  local engine="${3:-chromium}" label log ok=NO
  label="$RP_LABEL-$rp_tag-$engine"
  log="$RV_ART/logs/rpx-browser-$label.txt"
  uv run --frozen --group e2e python "$RV_BIN/proxies-browser.py" "$1" "$label" --engine "$engine" \
    --connect "127.0.0.1:$RP_PORT" --ca-cert "$RP_CERTS/ca.pem" --mock http://mock:9100/sonarr \
    --want-protocol "$2" > "$log" 2>&1 && ok=OK
  judge "browser, $engine" "$ok" "$(grep -c '^PASS' "$log") steps passed, $(grep -c '^FAIL' "$log") failed (${log##*/})"
  [ "$ok" = OK ] || { grep '^FAIL' "$log" || tail -5 "$log"; } | sed 's/^/      /'
}

rp_from() {  # rp_from NETWORK ADDRESS|- BASE HOST:PORT ACTION...: one visitor, a container of its own
  local ip=()
  case "$2" in -) ;; *:*) ip=(--ip6 "$2") ;; *) ip=(--ip "$2") ;; esac
  docker run --rm -i --network "$1" ${ip[@]+"${ip[@]}"} -v "$RP_CERTS/ca.pem:/ca.pem:ro" \
    -e RV_PASS --entrypoint python "$RV_IMAGE" - "$3" --connect "$4" --ca /ca.pem "${@:5}" \
    < "$RV_BIN/proxies-visitor.py" 2>&1 | tail -1
}

rp_visit() { rp_from "$RP_FRONT" "$(f_ip "$1")" "${@:2}"; }  # rp_visit N BASE HOST:PORT ACTION...: a visitor on FRONT

rp_beside() { rp_from "$RP_BACK" "$(b_ip "$1")" http://houndarr:8877 houndarr:8877 "${@:2}"; }  # rp_beside N ACTION...: another container on BACK, straight to Houndarr

rp_host_visit() {  # rp_host_visit BASE ACTION...: the same from this machine, through the published port
  local base="$1"
  shift
  rp_py "$RV_BIN/proxies-visitor.py" "$base" --connect "127.0.0.1:$RP_PORT" --ca "$RP_CERTS/ca.pem" "$@" 2>&1 | tail -1
}

RP_FIVE="401 401 401 401 401"

rp_limits() {  # rp_limits BASE HOST:PORT FIRST: the sign-in limit counts visitors; seven addresses from FIRST on
  local base="$1" at="$2" v="$3" d="$RP_DIR/limits" p1 p2 p3 p4 p5 seen
  mkdir -p "$d"
  rp_visit "$v" "$base" "$at" tries 6 > "$d/one" & p1=$!
  rp_visit $((v + 1)) "$base" "$at" tries 7 --forge xff > "$d/xff" & p2=$!
  rp_visit $((v + 2)) "$base" "$at" tries 7 --forge real-ip > "$d/real-ip" & p3=$!
  rp_visit $((v + 3)) "$base" "$at" tries 6 --forge "$(f_ip $((v + 5)))" > "$d/blame" & p4=$!
  rp_visit $((v + 6)) "$base" "$at" keys 7 --forge xff > "$d/keys" & p5=$!
  wait "$p1" "$p2" "$p3" "$p4" "$p5"
  same "one visitor gets 5 tries" "$RP_FIVE 429" "$(cat "$d/one")"
  same "a made-up X-Forwarded-For gets no extra try" "$RP_FIVE 429 429" "$(cat "$d/xff")"
  same "a made-up X-Real-IP gets no extra try" "$RP_FIVE 429 429" "$(cat "$d/real-ip")"
  same "nor for a wrong widget key" "$RP_FIVE 429 429" "$(cat "$d/keys")"
  same "claiming another visitor's address blocks only oneself" "$RP_FIVE 429" "$(cat "$d/blame")"
  same "that other visitor can still try" 401 "$(rp_visit $((v + 5)) "$base" "$at" tries 1)"
  same "a second visitor can still try" 401 "$(rp_visit $((v + 4)) "$base" "$at" tries 1)"
  same "that visitor signs in" "sign-in 303, wrong current password 422" "$(rp_visit $((v + 4)) "$base" "$at" log-line)"
  seen="$(docker logs "$RP_HD" 2>&1 | sed -n 's/.*incorrect current_password from \(.*\)$/\1/p' | tail -1)"
  same "Houndarr's log names the visitor's address" "$(f_ip $((v + 4)))" "$seen"
}

rp_shared() {  # rp_shared NAME BASE HOST:PORT FIRST: a setup where everyone shares one limit; two addresses from FIRST on
  same "$1, first visitor" "$RP_FIVE 429" "$(rp_visit "$4" "$2" "$3" tries 6)"
  same "$1, so the next visitor is refused at once" 429 "$(rp_visit $(($4 + 1)) "$2" "$3" tries 1)"
}

rp_traefik() {  # rp_traefik NAME FRONT_N ARGS...: Traefik with this part's dynamic/ folder; ARGS are published ports, then --, then its own arguments
  local name="$1" front="$2" run=()
  shift 2
  while [ "${1:---}" != -- ]; do run+=("$1"); shift; done
  shift
  # The page's labels name a certificate resolver. It exists here, at an address that answers
  # nothing, so no request leaves the machine; the certificate comes from the file. Watching that
  # file would take one of the 128 inotify instances Docker's VM has for everybody.
  rp_proxy "$name" "$front" 10 ${run[@]+"${run[@]}"} -v "$RP_DIR/conf/dynamic:/dynamic:ro" -v "$RP_CERTS:/certs:ro" \
    -v /var/run/docker.sock:/var/run/docker.sock:ro "$RP_TRAEFIK_IMAGE" \
    --providers.docker=true --providers.docker.exposedbydefault=false \
    "--providers.docker.constraints=Label(\`rv.proxy\`, \`$RP_HD\`)" \
    --providers.file.directory=/dynamic --providers.file.watch=false --entrypoints.websecure.address=:443 \
    --certificatesresolvers.letsencrypt.acme.email=check@example.com \
    --certificatesresolvers.letsencrypt.acme.storage=/tmp/acme.json \
    --certificatesresolvers.letsencrypt.acme.caserver=https://127.0.0.1:9/directory \
    --certificatesresolvers.letsencrypt.acme.tlschallenge=true --global.checknewversion=false --accesslog=true "$@"
}

rp_labelled() {  # rp_labelled IMAGE ENV FILE...: Houndarr from the page's Compose blocks in $RP_DIR/conf, with what the page leaves out
  local image="$1" env="$2" files=() f
  shift 2
  for f in "$@"; do files+=(-f "$RP_DIR/conf/$f"); done
  {
    printf '%s\n' "services:" "  houndarr:" "    image: $image" "    pull_policy: never" "    container_name: $RP_HD" \
      "    labels:" "      - \"rv.proxy=$RP_HD\"" "    environment:" "      - TZ=UTC"
    [ -z "$env" ] || printf '      - %s\n' "$env"
    printf '%s\n' "    volumes:" "      - data:/data" "    networks:" "      back:" "        ipv4_address: $(b_ip 20)" \
      "        aliases: [houndarr]" "volumes:" "  data:" "    name: $RP_VOL" "    external: true" \
      "networks:" "  back:" "    name: $RP_BACK" "    external: true"
  } > "$RP_DIR/conf/check.yml"
  rv_track container "$RP_HD"
  docker compose -p "$(rv_n "rpx-$RP_LABEL")" "${files[@]}" -f "$RP_DIR/conf/check.yml" up -d > "$RP_DIR/compose" 2>&1 \
    || { cat "$RP_DIR/compose"; return 1; }
  rp_up
}
