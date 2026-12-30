#!/usr/bin/env bash
# Full tier, sso: one real sign-in provider in front of Houndarr, set up from its tab of
# guides/sso-proxy-auth.md, over HTTPS with a certificate authority of its own.
#
#   bash sso-provider.sh PROVIDER all              every stage up to `back`, about 3 minutes
#   bash sso-provider.sh PROVIDER STAGE [STAGE...] one or more stages of a stack that is up
#   bash sso-provider.sh PROVIDER down             remove the stack (needed before `up` runs again)
#
#   PROVIDER  authentik | authelia | oauth2-proxy | nginx: the page's four tabs, the first three
#             behind Traefik, the last one with Authelia. nginx-authentik and nginx-oauth2-proxy are
#             the last tab's "another IdP". caddy is the Authelia tab's "Without Traefik" with
#             Caddy. Each has its own network, proxy, mock and port, so several can run at once.
#   STAGE     up       networks, certificates, the provider with four test users
#             page     Houndarr as the page writes it: sign-in, e2e-pass.py, a stop, a restart; for
#                      nginx-oauth2-proxy also a sign-in without --whitelist-domain
#             mode     the page's table, made-up headers, the widget, the provider's sign-out
#             open     the page's lines that let the widget's path by; for oauth2-proxy also the
#                      other header the page names
#             names    andré, niccolà and 用户: shown, and asked for by a factory reset
#             browser  the provider's real login page and Houndarr in Chromium (sso-browser.py)
#             update   the previous release with the same settings and data, then this one
#             back     the page's way back to built-in sign-in, proxy sign-in again, and back
#
# The page's blocks run as printed. Replaced, each by exact text that has to be there once:
# Houndarr's image, the example's proxy address (an address by the proxy's own, a range by the
# whole network), and the outpost's token. A second Compose file holds what the page leaves to the
# reader: Traefik, the provider with its settings, container names, a data volume, networks.
# nginx-authentik and nginx-oauth2-proxy take the providers' own published Nginx examples from
# sso-nginx-*.conf, and the header names and oauth2-proxy's --whitelist-domain from the page's
# sentences about them. For Caddy the page has only the block that leaves the widget's path out, so
# Authelia's published forward_auth lines go into the reverse proxy page's Caddyfile.
#
# Needs local images (else exit 4, NOT RUN): the ones the tabs name, and from run.env
#   RV_AUTHENTIK_IMAGE RV_POSTGRES_IMAGE RV_AUTHELIA_IMAGE RV_DEX_IMAGE RV_NGINX_IMAGE
#   RV_CADDY_IMAGE RV_TRAEFIK_IMAGE; RV_AUTHENTIK_PROXY_IMAGE when the page's outpost has no version
# Ports: 42 authentik, 43 authelia, 44 oauth2-proxy, 45 nginx, 47 caddy, 54 nginx-authentik,
# 56 nginx-oauth2-proxy (https), 46 Houndarr itself (authelia).
# Files: $RV_TMP/sso-<key>/ (secrets, mode 700 above it); logs in $RV_ART/logs/sso-<key>-*.log.
# Last line: "sso-provider PROVIDER: PASS|FAIL (parts)|NOT RUN", after `down` "... taken down" or
# "... not taken down". Exit: 0, 1, 4; 2 usage.
# shellcheck disable=SC2016,SC2329  # Compose's own variables; stages are called by their name

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-sso}" || exit 1
export PYTHONDONTWRITEBYTECODE=1
# With a trap a stopped shell waits for the command it runs, instead of leaving it behind.
trap 'exit 130' INT TERM

provider="${1:-}"
case "$provider" in
  # front: the proxy; idp: the sign-in provider; tab: whose compose block; net: third number of the range
  authentik) k=ak offset=42 net=0 front=traefik idp=authentik tab=authentik ;;
  authelia) k=al offset=43 net=20 front=traefik idp=authelia tab=authelia ;;
  oauth2-proxy) k=op offset=44 net=40 front=traefik idp=oauth2-proxy tab=oauth2-proxy ;;
  nginx) k=ng offset=45 net=60 front=nginx idp=authelia tab=nginx ;;
  caddy) k=cd offset=47 net=80 front=caddy idp=authelia tab=authelia ;;
  nginx-authentik) k=na offset=54 net=120 front=nginx idp=authentik tab=nginx ;;
  nginx-oauth2-proxy) k=no offset=56 net=140 front=nginx idp=oauth2-proxy tab=nginx ;;
  *) echo "usage: bash sso-provider.sh authentik|authelia|oauth2-proxy|nginx|nginx-authentik|nginx-oauth2-proxy|caddy all|STAGE...|down" >&2; exit 2 ;;
esac
shift
[ "$#" -gt 0 ] || { echo "sso-provider: name a stage, all or down" >&2; exit 2; }
[ "$1" != all ] || set -- up page mode open names browser update back

: "${RV_AUTHENTIK_IMAGE:=ghcr.io/goauthentik/server:2026.11.1}"
: "${RV_AUTHENTIK_PROXY_IMAGE:=ghcr.io/goauthentik/proxy:2026.11.1}"
: "${RV_POSTGRES_IMAGE:=postgres:17}"
: "${RV_AUTHELIA_IMAGE:=authelia/authelia:4.39.28}"
: "${RV_OAUTH2_PROXY_IMAGE:=quay.io/oauth2-proxy/oauth2-proxy:v7.15.6}"
: "${RV_DEX_IMAGE:=ghcr.io/dexidp/dex:v2.46.1}"
: "${RV_NGINX_IMAGE:=nginx:alpine}"
: "${RV_CADDY_IMAGE:=caddy:alpine}"
: "${RV_TRAEFIK_IMAGE:=traefik:v3.6}"
export RV_AUTHENTIK_IMAGE RV_AUTHENTIK_PROXY_IMAGE RV_POSTGRES_IMAGE RV_AUTHELIA_IMAGE
export RV_OAUTH2_PROXY_IMAGE RV_DEX_IMAGE RV_NGINX_IMAGE RV_CADDY_IMAGE RV_TRAEFIK_IMAGE

guides="$RV_DOCS/guides"
D="$RV_TMP/sso-$k"
stack="$(rv_n "sso-$k")"
app="$stack-houndarr"
mock="$stack-mock"
away="$stack-away"
port="$(rv_port "$offset")"
direct=0
[ "$provider" != authelia ] || direct="$(rv_port 46)"
py="$RV_WT/.venv/bin/python"
bad=""

ok() { echo "PASS  $1: $2"; }
no() { echo "FAIL  $1: $2"; bad="$bad${bad:+, }$1"; }
end() {
  if [ -n "$bad" ]; then echo "sso-provider $provider: FAIL ($bad)"; exit 1; fi
  echo "sso-provider $provider: PASS"
  exit 0
}
done_down() {  # the last line of `down` is no verdict on the stages before it
  if [ -n "$bad" ]; then echo "sso-provider $provider: not taken down"; exit 1; fi
  echo "sso-provider $provider: taken down"
  exit 0
}
stop_here() { no "$1" "$2"; echo "NOT RUN  the stages after it"; end; }

swap() {  # swap FILE OLD NEW: OLD has to be in FILE exactly once, else the docs changed
  "$py" - "$@" << 'PY'
import sys
name, old, new = sys.argv[1:]
text = open(name, encoding="utf-8").read()
if text.count(old) != 1:
    print(f"      the docs block has {text.count(old)} x {old!r}, want 1")
    raise SystemExit(1)
with open(name, "w", encoding="utf-8") as out:
    out.write(text.replace(old, new))
PY
}

block() { "$py" "$RV_BIN/docblock.py" "$guides/$1" "$2" "$3"; }  # block PAGE HEADING LANG
says() { tr -s '[:space:]' ' ' < "$guides/sso-proxy-auth.md" | grep -oE -- "$1"; }  # says PATTERN: print where the page has it, line breaks aside

load() {  # load the stack's names, addresses and secrets into the environment compose reads
  [ -f "$D/env" ] || { echo "sso-provider: $stack is not up; run the stage up first" >&2; exit 2; }
  set -a
  . "$D/env"
  [ ! -f "$D/token" ] || . "$D/token"
  set +a
}

use() {  # use page|open|back|bare: the compose files of that way to run Houndarr, bare without --whitelist-domain
  files=(-f "$D/service.yml" -f "$D/docs.yml")
  case "$1" in
    back) files=(-f "$D/service.yml" -f "$D/docs-back.yml") ;;
    bare) files=(-f "$D/service-bare.yml" -f "$D/docs.yml") ;;
    open) [ ! -f "$D/docs-name.yml" ] || files=(-f "$D/service.yml" -f "$D/docs-name.yml") ;;
  esac
  files+=(-f "$D/stack.yml")
  [ "$1" != open ] || files+=(-f "$D/open.yml")
  header="$SSO_HEADER"
  [ "$1" != open ] || header="$SSO_OPEN_HEADER"
  case "$header" in *Email) shows=mail ;; *) shows=name ;; esac
}
dc() { docker compose --project-directory "$D" -p "$stack" "${files[@]}" "$@"; }

visit() {  # visit PART [options]: sso-visit.py for this stack
  "$py" "$RV_BIN/sso-visit.py" "$1" --provider "$provider" --port "$port" --ca "$D/tls/ca.pem" \
    --jar "$D/jar" --container "$app" --inside "$mock" --outside "$away" --header "$header" \
    --shows "$shows" --save "$D/parts.json" "${@:2}"
}
part() { local name="$1"; shift; "$@" || bad="$bad${bad:+, }$name"; }  # part NAME COMMAND...

save_log() {  # save_log: keep this container's log before compose replaces it, and read it for errors
  local n="$D/count" i name
  docker container inspect "$app" > /dev/null 2>&1 || return 0
  i=$(($(cat "$n" 2> /dev/null || echo 0) + 1))
  echo "$i" > "$n"
  name="sso-$k-$(printf '%02d' "$i")-${way:-page}"
  rv_logs "$app" "$name"
  local starts errors
  starts="$(grep -c 'Application startup complete' "$RV_ART/logs/$name.log")"
  errors="$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$RV_ART/logs/$name.log")"
  if [ "$errors" = 0 ] && [ "$starts" -ge 1 ]; then ok "log $name" "0 errors over $starts start(s)"
  else no "log $name" "$errors error lines over $starts start(s); read $RV_ART/logs/$name.log"; fi
}

serve() {  # serve WAY IMAGE VOLUME [again]: put this Houndarr behind the proxy and wait until it is routed; again: a plain `docker compose up -d`
  local fresh=(--force-recreate --no-deps)
  [ "${4:-}" != again ] || fresh=()
  save_log
  way="$1"
  use "$1"
  export SSO_IMAGE="$2" SSO_VOL="$3"
  dc up -d ${fresh[@]+"${fresh[@]}"} houndarr > "$D/compose.log" 2>&1 \
    || { sed 's/^/      /' "$D/compose.log"; return 1; }
  rv_wait "$app" 'Application startup complete' 90 || return 1
  echo "      running $(docker inspect -f '{{.Config.Image}}' "$app") on $3, the way '$1'"
  if [ "$front" = nginx ]; then
    # Nginx looks its upstream up once, so Houndarr's server block comes after Houndarr, which
    # keeps its address.
    cp "$D/server.conf" "$D/nginx/houndarr.conf"
    cp "$D/server-open.conf" "$D/nginx-open/houndarr.conf"
    chmod 644 "$D/nginx/houndarr.conf" "$D/nginx-open/houndarr.conf"
  fi
  [ "$front" = traefik ] || dc up -d --no-deps "$front" >> "$D/compose.log" 2>&1 || { sed 's/^/      /' "$D/compose.log"; return 1; }
  # The header name stands in this container's labels too.
  [ ! -f "$D/docs-name.yml" ] || dc up -d --no-deps oauth2-proxy >> "$D/compose.log" 2>&1 || { sed 's/^/      /' "$D/compose.log"; return 1; }
  if [ "$front" = nginx ]; then
    docker exec "$stack-nginx" nginx -t > "$D/nginx.log" 2>&1 || { tail -3 "$D/nginx.log" | sed 's/^/      /'; return 1; }
    docker exec "$stack-nginx" nginx -s reload > /dev/null 2>&1
  fi
  routed
}
routed() {  # Traefik serves the old route for a moment, then none until Docker calls Houndarr healthy
  [ "$front" != traefik ] || healthy "$app" 60 || return 1
  visit route
}

tab_image() {  # tab_image TAB REPOSITORY: the image as the tab writes it, or nothing
  block sso-proxy-auth.md "$1" yaml 2> /dev/null | sed -n "s#^ *image: \($2[^ ]*\).*#\1#p"
}

stage_up() {
  local i images missing=0
  case "$idp" in
    authentik)
      outpost="$(tab_image authentik ghcr.io/goauthentik/proxy)"
      case "$outpost" in *:*) ;; *) outpost="$RV_AUTHENTIK_PROXY_IMAGE" ;; esac
      images="$RV_AUTHENTIK_IMAGE $outpost $RV_POSTGRES_IMAGE"
      ;;
    authelia) images="$RV_AUTHELIA_IMAGE" ;;
    oauth2-proxy)
      oauth2="$(tab_image oauth2-proxy quay.io/oauth2-proxy/oauth2-proxy)"
      images="${oauth2:-$RV_OAUTH2_PROXY_IMAGE} $RV_DEX_IMAGE"
      ;;
  esac
  case "$front" in
    traefik) images="$images $RV_TRAEFIK_IMAGE" ;;
    nginx) images="$images $RV_NGINX_IMAGE" ;;
    caddy) images="$images $RV_CADDY_IMAGE" ;;
  esac
  for i in $images "$RV_IMAGE" "$RV_PREV_IMAGE"; do
    docker image inspect "$i" > /dev/null 2>&1 || { echo "NOT RUN  image $i is not local; ask the user before pulling it"; missing=1; }
  done
  [ "$missing" = 0 ] || { echo "sso-provider $provider: NOT RUN"; exit 4; }
  [ ! -d "$D" ] || { echo "sso-provider: $D exists; run the stage down first" >&2; exit 2; }
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN > /dev/null; then stop_here port "$port is in use"; fi
  mkdir -p "$D/tls" "$D/dyn" "$D/conf"
  chmod 755 "$D" "$D/tls" "$D/dyn" "$D/conf"

  networks || stop_here networks "no free /24 for $stack, or a network of that name is left over"
  certificates > "$D/openssl.log" 2>&1 || { tail -5 "$D/openssl.log"; stop_here certificates "openssl failed"; }
  docs_blocks || stop_here "docs: the page's blocks" "one is missing, or no longer has a text this check replaces"
  provider_files || stop_here "provider files" "see above"
  stack_file
  for i in 1 2; do rv_vol "$stack-data$i" || stop_here volume "$stack-data$i"; done
  load
  use page
  # Compose reads every variable of a file even for services it does not start.
  export SSO_IMAGE="$RV_IMAGE" SSO_VOL="$stack-data1" SSO_AK_TOKEN="${SSO_AK_TOKEN:-not-yet}"
  dc config -q || stop_here compose "docker compose refuses the files in $D"
  for i in $(dc config --services); do rv_track container "$stack-$i"; done
  rv_mock "$mock" "$stack" sso-mock --items 200 --seed 42 > /dev/null || stop_here mock "did not start"
  rv_run "$away" --network "$stack-away" --entrypoint python "$RV_IMAGE" \
    -c 'import time; time.sleep(86400)' > /dev/null || stop_here away "did not start"

  # The proxy comes first: the provider's containers call the public addresses through it. Nginx
  # and Caddy have only the login page's address to serve until Houndarr is there.
  case "$idp" in
    authentik)
      dc up -d "$front" postgresql server worker > "$D/compose.log" 2>&1 || { tail -5 "$D/compose.log"; stop_here authentik "compose up failed"; }
      visit authentik-setup --out "$D/token" --cap 420 || stop_here authentik "setup through its API failed"
      load
      dc up -d --no-deps authentik-proxy >> "$D/compose.log" 2>&1 || { tail -5 "$D/compose.log"; stop_here authentik-proxy "compose up failed"; }
      healthy "$stack-authentik-proxy" 120 || stop_here authentik-proxy "never healthy"
      ;;
    authelia)
      dc up -d "$front" authelia > "$D/compose.log" 2>&1 || { tail -5 "$D/compose.log"; stop_here authelia "compose up failed"; }
      healthy "$stack-authelia" 90 || stop_here authelia "never healthy"
      ;;
    oauth2-proxy)
      dc up -d "$front" dex > "$D/compose.log" 2>&1 || { tail -5 "$D/compose.log"; stop_here dex "compose up failed"; }
      # oauth2-proxy reads Dex's discovery document once, at its start.
      answers https://dex.example.com/.well-known/openid-configuration 60 || stop_here dex "no discovery document"
      dc up -d oauth2-proxy >> "$D/compose.log" 2>&1 || { tail -5 "$D/compose.log"; stop_here oauth2-proxy "compose up failed"; }
      rv_wait "$stack-oauth2-proxy" 'OAuthProxy configured for' 30 || stop_here oauth2-proxy "did not start"
      ;;
  esac
  ok up "$provider: $front with $idp at https port $port, Houndarr's header $SSO_HEADER, trusted $SSO_TRUSTED"
  # The page's step 1, looked for in Authentik's own admin pages.
  [ "$provider" != authentik ] || part "docs: step 1" walk authentik "$port" --menu
}

walk() { (cd "$RV_WT" && env -u VIRTUAL_ENV uv run --frozen --group e2e python "$RV_BIN/sso-browser.py" "$@"); }  # walk PROVIDER PORT [options]

networks() {  # two /24s: the proxy's (fixed .10, Houndarr .20, the rest from .128) and another one
  local i=0
  case "$RV_LAN_IP" in 10.214.* | 10.215.*) echo "      the LAN uses 10.214 or 10.215; pick another range in networks()"; return 1 ;; esac
  until rv_net "$stack" --subnet "10.214.$((net + i)).0/24" --ip-range "10.214.$((net + i)).128/25" 2> /dev/null; do
    i=$((i + 1))
    [ "$i" -lt 20 ] || return 1
  done
  range="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$stack")"
  i=0
  until rv_net "$stack-away" --subnet "10.215.$((net + i)).0/24" 2> /dev/null; do
    i=$((i + 1))
    [ "$i" -lt 20 ] || return 1
  done
}

certificates() (  # a certificate authority for this stack and one certificate for its names
  cd "$D/tls" || exit 1
  printf '%s\n' '[req]' 'distinguished_name=dn' 'prompt=no' '[dn]' 'CN=Release check CA' '[ca]' \
    'basicConstraints=critical,CA:TRUE' 'keyUsage=critical,keyCertSign,cRLSign' \
    'subjectKeyIdentifier=hash' > "$D/ca.cnf"
  printf '%s\n' '[req]' 'distinguished_name=dn' 'prompt=no' '[dn]' 'CN=houndarr.example.com' > "$D/leaf.cnf"
  printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature,keyEncipherment' \
    'extendedKeyUsage=serverAuth' 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' \
    'subjectAltName=DNS:houndarr.example.com,DNS:authentik.example.com,DNS:auth.example.com,DNS:dex.example.com' > "$D/leaf.ext"
  openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 7 -config "$D/ca.cnf" -extensions ca -keyout "$D/ca.key" -out ca.pem || exit 1
  openssl req -new -newkey rsa:2048 -nodes -sha256 -config "$D/leaf.cnf" -keyout key.pem -out "$D/leaf.csr" || exit 1
  openssl x509 -req -in "$D/leaf.csr" -CA ca.pem -CAkey "$D/ca.key" -CAcreateserial -CAserial "$D/ca.srl" \
    -sha256 -days 7 -extfile "$D/leaf.ext" -out cert.pem || exit 1
  openssl verify -CAfile ca.pem cert.pem || exit 1
  # Containers read these as other users; $RV_TMP above them is closed to everyone else.
  chmod 644 ca.pem cert.pem key.pem
  printf '%s\n' 'tls:' '  certificates:' '    - certFile: /tls/cert.pem' '      keyFile: /tls/key.pem' > "$D/dyn/tls.yml"
)

docs_blocks() {  # the page's block for this tab, and what its env says
  local proxy="${range%.0/24}.10" v word
  block sso-proxy-auth.md "$tab" yaml > "$D/docs.yml" || return 1
  swap "$D/docs.yml" 'image: ghcr.io/av1155/houndarr:latest' 'image: ${SSO_IMAGE:?}' || return 1
  # Behind Nginx and Caddy the provider's own container is another tab's, so it comes from there.
  printf 'services: {}\n' > "$D/service.yml"
  if [ "$idp" != authelia ] && [ "$tab" = nginx ]; then
    block sso-proxy-auth.md "$idp" yaml | sed '/^  houndarr:/,$d' > "$D/service.yml"
    case "$idp" in authentik) word=Authentik ;; *) word='oauth2-proxy' ;; esac
    v="$(says '`[A-Za-z-]+` for \['"$word\]" | head -1 | cut -d'`' -f 2)"
    [ -n "$v" ] || { echo "      the page names no header for $word behind Nginx"; return 1; }
    swap "$D/docs.yml" 'HOUNDARR_AUTH_PROXY_HEADER=Remote-User' "HOUNDARR_AUTH_PROXY_HEADER=$v" || return 1
  fi
  # An address stays an address and a range a range, so a page that trusts too much still does.
  sed -i '' -e "s#172\.30\.0\.250#$proxy#" -e "s#172\.18\.0\.0/16#$range#" "$D/docs.yml" "$D/service.yml"
  trusted="$(sed -n 's/^ *- HOUNDARR_TRUSTED_PROXIES=//p' "$D/docs.yml")"
  case "$trusted" in "$proxy" | "$range") ;; *) echo "      the page trusts '$trusted', which this check does not know"; return 1 ;; esac
  if [ "$idp" = oauth2-proxy ] && [ "$tab" = nginx ]; then
    cp "$D/service.yml" "$D/service-bare.yml"
    v="$(says '`--whitelist-domain=[^` ]+`' | tr -d '`')"
    if [ -z "$v" ]; then no "docs: oauth2-proxy brings a visitor back to the page asked for" "the page names no --whitelist-domain"
    else
      swap "$D/service.yml" '    command:
' "    command:
      - $v
" || return 1
    fi
  fi
  if [ "$idp" = authentik ]; then
    v="$D/docs.yml"
    [ "$tab" = authentik ] || v="$D/service.yml"
    if grep -q "image: $outpost\$" "$v"; then
      ok "docs: the outpost's image has a version" "$outpost, the server here is ${RV_AUTHENTIK_IMAGE##*:}"
    else
      no "docs: the outpost's image has a version" "none, so a reader gets whatever latest is; $outpost runs instead"
      swap "$v" 'image: ghcr.io/goauthentik/proxy' "image: $outpost" || return 1
    fi
    if [ -n "$(says '\*\*Applications > Outposts\*\*')" ]; then ok "docs: step 1 makes the outpost" "whose token the tab needs"
    else no "docs: step 1 makes the outpost" "it says nothing about one, and the tab needs its token"; fi
    swap "$v" '<token-generated-by-authentik>' '${SSO_AK_TOKEN:?}' || return 1
  fi
  cp "$D/docs.yml" "$D/docs-back.yml"
  swap "$D/docs-back.yml" '      - HOUNDARR_AUTH_MODE=proxy
' '' || return 1
  hdr="$(sed -n 's/^ *- HOUNDARR_AUTH_PROXY_HEADER=//p' "$D/docs.yml")"
  for v in HOUNDARR_AUTH_PROXY_HEADER HOUNDARR_SECURE_COOKIES=true; do
    grep -q -- "- $v" "$D/docs.yml" || { echo "      the block has no $v"; return 1; }
  done
  open_hdr="$hdr"
  if [ "$provider" = oauth2-proxy ]; then
    open_hdr="$(says 'you can put `[A-Za-z-]+` in both places' | cut -d'`' -f 2)"
    [ -n "$open_hdr" ] || { echo "      the page names no header that holds a username"; return 1; }
    [ "$(grep -c "$hdr" "$D/docs.yml")" = 2 ] || { echo "      the tab does not have $hdr in both places"; return 1; }
    sed "s/$hdr/$open_hdr/" "$D/docs.yml" > "$D/docs-name.yml"
  fi
  cp "$D/docs.yml" "$RV_ART/logs/sso-$k-docs.yml"
}

secret() { "$py" -c 'import secrets; print(secrets.token_hex(16))'; }

provider_files() {  # secrets, users and the provider's own configuration
  local hash prefix="${range%.0/24}"
  (
    umask 077
    printf '%s\n' "SSO_STACK=$stack" "SSO_DIR='$D'" "SSO_PORT=$port" "SSO_DIRECT=$direct" "SSO_TRUSTED=$trusted" \
      "SSO_PROXY_IP=$prefix.10" "SSO_APP_IP=$prefix.20" "SSO_HEADER=$hdr" "SSO_OPEN_HEADER=$open_hdr" \
      "SSO_PG_PASS=$(secret)" "SSO_AK_KEY=$(secret)$(secret)" "SSO_AK_BOOTSTRAP=$(secret)" \
      "SSO_AK_ADMIN=$(secret)" "SSO_CLIENT_SECRET=$(secret)" "SSO_COOKIE_SECRET=$(secret)" > "$D/env"
  )
  [ "$front" != nginx ] || nginx_files || return 1
  [ "$front" != caddy ] || caddy_files || return 1
  [ "$idp" != authentik ] || return 0
  hash="$(docker run --rm -e RV_PASS --entrypoint python "$RV_IMAGE" -c \
    'import bcrypt, os; print(bcrypt.hashpw(os.environ["RV_PASS"].encode(), bcrypt.gensalt(10)).decode())')" || return 1
  SSO_HASH="$hash" SSO_SECRETS="$(secret) $(secret) $(secret)" SSO_KIND="$idp" \
    SSO_CLIENT="$(sed -n 's/^SSO_CLIENT_SECRET=//p' "$D/env")" "$py" - "$D/conf" << 'PY' || return 1
import json, os, sys, uuid
from pathlib import Path

out, digest = Path(sys.argv[1]), os.environ["SSO_HASH"]
users = {"rvalice": "rvalice", "andré": "andre", "niccolà": "niccola", "用户": "yonghu"}


def write(name, data):  # JSON is YAML, so no quoting rule of YAML can change a name or a hash
    path = out / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o644)


if os.environ["SSO_KIND"] == "oauth2-proxy":
    write("dex.yaml", {
        "issuer": "https://dex.example.com",
        "storage": {"type": "memory"},
        "web": {"http": "0.0.0.0:5556"},
        "oauth2": {"skipApprovalScreen": True},
        "staticClients": [{
            "id": "houndarr", "name": "Houndarr", "secret": os.environ["SSO_CLIENT"],
            "redirectURIs": ["https://houndarr.example.com/oauth2/callback"],
        }],
        "enablePasswordDB": True,
        "staticPasswords": [
            {"email": f"{mail}@example.com", "hash": digest, "username": name,
             "preferredUsername": name, "userID": str(uuid.uuid4())}
            for name, mail in users.items()
        ],
    })
else:
    one, two, three = os.environ["SSO_SECRETS"].split()
    write("users.yml", {"users": {
        name: {"displayname": name, "password": digest, "email": f"{mail}@example.com", "groups": []}
        for name, mail in users.items()
    }})
    write("configuration.yml", {
        "server": {"address": "tcp://:9091/"},
        "log": {"level": "info"},
        "identity_validation": {"reset_password": {"jwt_secret": one}},
        "authentication_backend": {
            "password_reset": {"disable": True}, "file": {"path": "/conf/users.yml"},
        },
        "access_control": {
            "default_policy": "deny",
            "rules": [{"domain": "houndarr.example.com", "policy": "one_factor"}],
        },
        "session": {
            "secret": two,
            "cookies": [{"domain": "example.com", "authelia_url": "https://auth.example.com"}],
        },
        "storage": {"encryption_key": three, "local": {"path": "/config/db.sqlite3"}},
        "notifier": {"filesystem": {"filename": "/config/notification.txt"}},
        "ntp": {"disable_startup_check": True},
    })
PY
}

nginx_files() {  # the tab's server block, or the provider's own, and one for its login page
  local login upstream
  mkdir -p "$D/nginx" "$D/nginx-open"
  chmod 755 "$D/nginx" "$D/nginx-open"
  case "$idp" in
    authelia) login=auth.example.com upstream=authelia:9091 ;;
    authentik) login=authentik.example.com upstream=server:9000 ;;
    oauth2-proxy) login=dex.example.com upstream=dex:5556 ;;
  esac
  if [ "$idp" = authelia ]; then
    block sso-proxy-auth.md nginx nginx > "$D/server.conf" || { no "docs: the tab has a server block" "none"; return 1; }
  else cp "$RV_BIN/sso-nginx-$idp.conf" "$D/server.conf"; fi
  # "Add this location to the server block": in front of its last brace. Without it the stage open
  # shows what happens.
  block sso-proxy-auth.md "API-key endpoints in proxy mode" nginx > "$D/widget.txt" || true
  "$py" - "$D" << 'PY' || return 1
import sys, textwrap
from pathlib import Path

folder = Path(sys.argv[1])
server, inside = ((folder / name).read_text("utf-8") for name in ("server.conf", "widget.txt"))
head, brace, _ = server.rstrip().rpartition("}")
(folder / "server-open.conf").write_text(f"{head}\n{textwrap.indent(inside, '    ')}{brace}\n", "utf-8")
PY
  sed -e "s/LOGIN_NAME/$login/" -e "s/LOGIN_UPSTREAM/$upstream/" > "$D/nginx/portal.conf" << 'NGINX'
resolver 127.0.0.11 valid=30s;
server {
    listen 443 ssl;
    server_name LOGIN_NAME;
    ssl_certificate /etc/nginx/ssl/cert.pem;
    ssl_certificate_key /etc/nginx/ssl/key.pem;
    set $upstream http://LOGIN_UPSTREAM;
    location / {
        proxy_pass $upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Forwarded-URI $request_uri;
        proxy_set_header X-Forwarded-For $remote_addr;
    }
}
NGINX
  # serve() adds Houndarr's server block: Nginx refuses it while the name houndarr leads nowhere.
  cp "$D/nginx/portal.conf" "$D/nginx-open/portal.conf"
  chmod 644 "$D/nginx/portal.conf" "$D/nginx-open/portal.conf"
  cp "$D/server-open.conf" "$RV_ART/logs/sso-$k-nginx.conf"
}

caddy_files() {  # the reverse proxy page's Caddyfile with Authelia's forward_auth, and with the page's lines for the widget
  local i site='houndarr.example.com {
' tls='    tls /tls/cert.pem /tls/key.pem' idp_lines='    uri /api/authz/forward-auth
    copy_headers Remote-User Remote-Groups Remote-Email Remote-Name'
  mkdir -p "$D/caddy" "$D/caddy-open"
  chmod 755 "$D/caddy" "$D/caddy-open"
  # authelia.com/integration/proxies/caddy/
  printf '%s\n' 'forward_auth authelia:9091 {' "$idp_lines" '}' > "$D/caddy.txt"
  if block sso-proxy-auth.md "API-key endpoints in proxy mode" text > "$D/caddy-open.txt"; then
    swap "$D/caddy-open.txt" "    # your IdP's lines stay as they are" "$idp_lines" || return 1
  else cp "$D/caddy.txt" "$D/caddy-open.txt"; fi
  for i in caddy caddy-open; do
    block reverse-proxy.md "Example: Caddy" text > "$D/$i/Caddyfile" || return 1
    # The tls lines name the check's own certificate.
    swap "$D/$i/Caddyfile" "$site" "$site$tls
$(sed 's/^/    /' "$D/$i.txt")
" || return 1
    printf '%s\n' '' 'auth.example.com {' "$tls" '    reverse_proxy authelia:9091' '}' >> "$D/$i/Caddyfile"
    chmod 644 "$D/$i/Caddyfile"
  done
  cp "$D/caddy-open/Caddyfile" "$RV_ART/logs/sso-$k-Caddyfile"
}

stack_file() {  # stack.yml: what the page leaves to the reader; open.yml: the page's lines for the widget
  cat > "$D/stack.yml" << 'YAML'
services:
  houndarr:
    container_name: ${SSO_STACK:?}-houndarr
    pull_policy: never
    environment:
      TZ: UTC
    # Houndarr is in two networks, and the reverse proxy page names this label for that.
    labels:
      traefik.docker.network: ${SSO_STACK}
    volumes:
      - data:/data
    # The image checks once a minute, and Traefik routes only to a healthy container.
    healthcheck:
      interval: 5s
    networks:
      default:
        ipv4_address: ${SSO_APP_IP:?}
      away: {}
YAML
  if [ "$direct" != 0 ]; then
    cat >> "$D/stack.yml" << 'YAML'
    ports:
      - "${SSO_DIRECT:?}:8877"
YAML
  fi
  case "$front" in
    nginx)
      cat >> "$D/stack.yml" << 'YAML'
  nginx:
    image: ${RV_NGINX_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-nginx
    ports:
      - "${SSO_PORT:?}:443"
    volumes:
      - ${SSO_DIR:?}/nginx:/etc/nginx/conf.d:ro
      - ${SSO_DIR}/tls:/etc/nginx/ssl:ro
    networks:
      default:
        ipv4_address: ${SSO_PROXY_IP:?}
        aliases: [authentik.example.com, auth.example.com, dex.example.com, houndarr.example.com]
YAML
      ;;
    caddy)
      cat >> "$D/stack.yml" << 'YAML'
  caddy:
    image: ${RV_CADDY_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-caddy
    ports:
      - "${SSO_PORT:?}:443"
    volumes:
      - ${SSO_DIR:?}/caddy:/etc/caddy:ro
      - ${SSO_DIR}/tls:/tls:ro
    tmpfs:
      - /data
      - /config
    networks:
      default:
        ipv4_address: ${SSO_PROXY_IP:?}
        aliases: [authentik.example.com, auth.example.com, dex.example.com, houndarr.example.com]
YAML
      ;;
    *)
      cat >> "$D/stack.yml" << 'YAML'
  traefik:
    image: ${RV_TRAEFIK_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-traefik
    command:
      - --global.checknewversion=false
      - --global.sendanonymoususage=false
      - --providers.docker=true
      - --providers.docker.exposedbydefault=false
      # Only this project's containers: the page's router names are the same in every stack.
      - "--providers.docker.constraints=Label(`com.docker.compose.project`,`${SSO_STACK}`)"
      - --providers.file.directory=/dyn
      # Watching takes an inotify instance, and the Docker VM can be out of them.
      - --providers.file.watch=false
      # As in Authelia's and Authentik's guides, the https entrypoint sets no TLS of its own.
      - --entrypoints.websecure.address=:443
      # The page's resolver, at an address that answers nothing; the certificate comes from a file.
      - --certificatesresolvers.letsencrypt.acme.storage=/tmp/acme.json
      - --certificatesresolvers.letsencrypt.acme.caserver=https://127.0.0.1:9/directory
      - --certificatesresolvers.letsencrypt.acme.tlschallenge=true
    ports:
      - "${SSO_PORT:?}:443"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - ${SSO_DIR:?}/dyn:/dyn:ro
      - ${SSO_DIR}/tls:/tls:ro
    networks:
      default:
        ipv4_address: ${SSO_PROXY_IP:?}
        # The provider's containers call the public addresses too.
        aliases:
          - authentik.example.com
          - auth.example.com
          - dex.example.com
          - houndarr.example.com
YAML
      ;;
  esac
  case "$idp" in
    authentik)
      cat >> "$D/stack.yml" << 'YAML'
  authentik-proxy:
    container_name: ${SSO_STACK}-authentik-proxy
    pull_policy: never
    environment:
      # Its web socket trusts public certificate authorities only, and this check has its own.
      AUTHENTIK_INSECURE: "true"
  postgresql:
    image: ${RV_POSTGRES_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-postgresql
    environment:
      POSTGRES_DB: authentik
      POSTGRES_USER: authentik
      POSTGRES_PASSWORD: ${SSO_PG_PASS:?}
    tmpfs:
      - /var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -d authentik -U authentik"]
      interval: 3s
      retries: 20
  server:
    image: ${RV_AUTHENTIK_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-server
    command: server
    environment: &authentik
      AUTHENTIK_POSTGRESQL__HOST: postgresql
      AUTHENTIK_POSTGRESQL__NAME: authentik
      AUTHENTIK_POSTGRESQL__USER: authentik
      AUTHENTIK_POSTGRESQL__PASSWORD: ${SSO_PG_PASS}
      AUTHENTIK_SECRET_KEY: ${SSO_AK_KEY:?}
      AUTHENTIK_WEB__BASE_URL: https://authentik.example.com
      AUTHENTIK_DISABLE_UPDATE_CHECK: "true"
      AUTHENTIK_DISABLE_STARTUP_ANALYTICS: "true"
      AUTHENTIK_ERROR_REPORTING__ENABLED: "false"
    shm_size: 512mb
    restart: unless-stopped
    depends_on:
      postgresql:
        condition: service_healthy
    labels:
      traefik.enable: "true"
      traefik.http.routers.sso-login.rule: Host(`authentik.example.com`)
      traefik.http.routers.sso-login.entrypoints: websecure
      traefik.http.routers.sso-login.tls: "true"
      traefik.http.services.sso-login.loadbalancer.server.port: 9000
  worker:
    image: ${RV_AUTHENTIK_IMAGE}
    pull_policy: never
    container_name: ${SSO_STACK}-worker
    command: worker
    environment:
      <<: *authentik
      AUTHENTIK_BOOTSTRAP_PASSWORD: ${SSO_AK_ADMIN:?}
      AUTHENTIK_BOOTSTRAP_TOKEN: ${SSO_AK_BOOTSTRAP:?}
      AUTHENTIK_BOOTSTRAP_EMAIL: root@example.com
    shm_size: 512mb
    restart: unless-stopped
    depends_on:
      postgresql:
        condition: service_healthy
YAML
      ;;
    authelia)
      cat >> "$D/stack.yml" << 'YAML'
  authelia:
    image: ${RV_AUTHELIA_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-authelia
    environment:
      TZ: UTC
      X_AUTHELIA_CONFIG: /conf/configuration.yml
    volumes:
      - ${SSO_DIR}/conf:/conf:ro
    tmpfs:
      - /config
YAML
      # authelia.com/integration/proxies/traefik/, with this Traefik's entrypoint name
      [ "$front" != traefik ] || cat >> "$D/stack.yml" << 'YAML'
    labels:
      traefik.enable: "true"
      traefik.http.routers.authelia.rule: Host(`auth.example.com`)
      traefik.http.routers.authelia.entryPoints: websecure
      traefik.http.routers.authelia.tls: "true"
      traefik.http.middlewares.authelia.forwardAuth.address: http://authelia:9091/api/authz/forward-auth
      traefik.http.middlewares.authelia.forwardAuth.trustForwardHeader: "true"
      traefik.http.middlewares.authelia.forwardAuth.authResponseHeaders: Remote-User,Remote-Groups,Remote-Email,Remote-Name
YAML
      ;;
    oauth2-proxy)
      # The tab's "your provider's settings", as environment; the rest is the tab's own command.
      cat >> "$D/stack.yml" << 'YAML'
  dex:
    image: ${RV_DEX_IMAGE:?}
    pull_policy: never
    container_name: ${SSO_STACK}-dex
    command: ["dex", "serve", "/conf/dex.yaml"]
    volumes:
      - ${SSO_DIR}/conf:/conf:ro
    labels:
      traefik.enable: "true"
      traefik.http.routers.sso-login.rule: Host(`dex.example.com`)
      traefik.http.routers.sso-login.entrypoints: websecure
      traefik.http.routers.sso-login.tls: "true"
      traefik.http.services.sso-login.loadbalancer.server.port: 5556
  oauth2-proxy:
    pull_policy: never
    container_name: ${SSO_STACK}-oauth2-proxy
    environment:
      OAUTH2_PROXY_PROVIDER: oidc
      OAUTH2_PROXY_OIDC_ISSUER_URL: https://dex.example.com
      OAUTH2_PROXY_PROVIDER_CA_FILES: /ca.pem
      OAUTH2_PROXY_CLIENT_ID: houndarr
      OAUTH2_PROXY_CLIENT_SECRET: ${SSO_CLIENT_SECRET:?}
      OAUTH2_PROXY_COOKIE_SECRET: ${SSO_COOKIE_SECRET:?}
      OAUTH2_PROXY_EMAIL_DOMAINS: example.com
    volumes:
      - ${SSO_DIR}/tls/ca.pem:/ca.pem:ro
YAML
      ;;
  esac
  cat >> "$D/stack.yml" << 'YAML'
networks:
  default:
    name: ${SSO_STACK}
    external: true
  away:
    name: ${SSO_STACK}-away
    external: true
volumes:
  data:
    name: ${SSO_VOL:?}
    external: true
YAML

  if [ "$front" = traefik ]; then
    block sso-proxy-auth.md "API-key endpoints in proxy mode" yaml > "$D/widget.txt" || true
    { printf 'services:\n  houndarr:\n    labels:\n      rv.widget: page\n'; sed 's/^/      /' "$D/widget.txt"; } > "$D/open.yml"
  else
    printf 'services:\n  %s:\n    volumes:\n      - ${SSO_DIR}/%s-open:%s:ro\n' "$front" "$front" \
      "$([ "$front" = nginx ] && echo /etc/nginx/conf.d || echo /etc/caddy)" > "$D/open.yml"
  fi
}

healthy() {  # healthy CONTAINER CAP
  local t=$(($(date -u +%s) + $2))
  until [ "$(docker inspect -f '{{.State.Health.Status}}' "$1" 2> /dev/null)" = healthy ]; do
    rv_alive "$1" || { docker logs "$1" 2>&1 | tail -5 | cut -c1-300 | sed 's/^/      /'; return 1; }
    [ "$(date -u +%s)" -lt "$t" ] || { echo "      $1 not healthy after $2 s"; return 1; }
    sleep 2
  done
}

answers() {  # answers URL CAP: 200 through this stack's port
  local t=$(($(date -u +%s) + $2)) host="${1#https://}"
  host="${host%%/*}"
  until [ "$(curl -s -o /dev/null -w '%{http_code}' --cacert "$D/tls/ca.pem" --connect-to "$host:443:127.0.0.1:$port" "$1")" = 200 ]; do
    [ "$(date -u +%s)" -lt "$t" ] || return 1
    sleep 2
  done
}

signed_in() {  # signed_in USER: a new sign-in; without its cookies nothing later can run
  rm -f "$D/jar"
  part "sign-in" visit signin --user "$1"
  [ -s "$D/jar" ] || stop_here "sign-in" "$1 never got in"
}

stop_and_look() {  # stop_and_look VOLUME: a quick stop with exit 0, and the owner of every file
  local t0 took code owners
  t0="$(date -u +%s)"
  docker stop -t 30 "$app" > /dev/null
  took=$(($(date -u +%s) - t0))
  code="$(docker inspect -f '{{.State.ExitCode}}' "$app")"
  if [ "$code" = 0 ] && [ "$took" -le 8 ]; then ok stop "exit 0 after $took s"; else no stop "exit $code after $took s"; fi
  owners="$(rv_vsh "$1" 'stat -c "%u:%g" /data /data/houndarr.db /data/houndarr.masterkey' | sort | uniq -c | tr -s ' ')"
  if [ "$owners" = " 3 1000:1000" ]; then ok owner "data, database and key belong to 1000:1000"; else no owner "$owners"; fi
}

stage_page() {
  serve page "$RV_IMAGE" "$stack-data1" || stop_here "houndarr behind $provider" "not reachable"
  signed_in rvalice
  part "e2e first" visit pass --phase first
  stop_and_look "$stack-data1"
  rv_start "$app"
  rv_wait "$app" 'Application startup complete' 90 "$(rv_since "$app")" || stop_here restart "did not start"
  part restart routed
  part "e2e after a restart" visit pass --phase again
  [ "$provider" = nginx-oauth2-proxy ] || return 0
  oauth2_from bare
  part "control: no --whitelist-domain" visit astray
  oauth2_from page
}

oauth2_from() {  # oauth2_from WAY: oauth2-proxy with the command of that way; the session is in the visitor's cookie
  use "$1"
  dc up -d --no-deps oauth2-proxy >> "$D/compose.log" 2>&1 || { tail -5 "$D/compose.log"; stop_here oauth2-proxy "compose up failed"; }
  rv_wait "$stack-oauth2-proxy" 'OAuthProxy configured for' 30 > /dev/null || stop_here oauth2-proxy "did not start"
  docker exec "$stack-nginx" nginx -s reload > /dev/null 2>&1
}

stage_mode() {
  part mode visit mode --direct "$direct"
  part "provider sign-out" visit signout
  rm -f "$D/jar"
}

stage_open() {
  rm -f "$D/jar"
  serve open "$RV_IMAGE" "$stack-data1" || stop_here "houndarr with the widget's path open" "not reachable"
  signed_in rvalice
  part open visit open
}

stage_names() { part names visit names; }

stage_browser() {
  part browser walk "$provider" "$port" --user andré --shows "$shows" --mock http://sso-mock:9100/sonarr
}

schema() { rv_q "$app" "SELECT value FROM settings WHERE key = 'schema_version'" | jq -r '.[0].value // empty'; }

stage_update() {
  local was now moved
  rm -f "$D/jar"
  serve page "$RV_PREV_IMAGE" "$stack-data2" || stop_here "$RV_PREV_TAG behind $provider" "not reachable"
  signed_in rvalice
  part "e2e on $RV_PREV_TAG" visit pass --phase first
  was="$(schema)"
  serve page "$RV_IMAGE" "$stack-data2" || stop_here "update from $RV_PREV_TAG" "not reachable"
  now="$(schema)"
  moved="$(rv_count "$app" "Migrated database from schema version $was to $now")"
  if [ -n "$now" ] && [ "$moved" = "$([ "$was" = "$now" ] && echo 0 || echo 1)" ]; then ok "database update" "schema $was to $now, $moved line in the log"
  else no "database update" "schema '$was' to '$now', $moved line in the log"; fi
  part "e2e after the update" visit pass --phase again
}

stage_back() {
  local command since
  if [ ! -s "$D/jar" ] || [ ! -s "$D/parts.json" ]; then
    stop_here back "needs the stages mode and update before it"
  fi
  # The command the page gives for the way back; a page that only says "restart" means that one.
  command="$(sed -n '/^## Switching back/,$p' "$guides/sso-proxy-auth.md" | tr -s '[:space:]' ' ' | grep -oE 'run `docker compose [a-z -]+`' | cut -d'`' -f 2)"
  use back
  since="$(rv_now)"
  dc restart houndarr > /dev/null 2>&1
  rv_wait "$app" 'Application startup complete' 90 "$since" > /dev/null || stop_here "docker compose restart" "did not start"
  if [ "$(docker logs --since "$since" "$app" 2>&1 | grep -c 'Auth mode: proxy')" = 1 ] && [ "$command" = 'docker compose up -d' ]; then
    ok "docs: the way back is \`$command\`" "a restart keeps proxy sign-in, as the page says"
  else
    no "docs: the way back" "the page's command is '${command:-restart}', and after a restart the log says $(docker logs --since "$since" "$app" 2>&1 | grep -o 'Auth mode: [a-z]*' | tail -1)"
  fi
  serve back "$RV_IMAGE" "$stack-data2" again || stop_here "built-in sign-in" "not reachable"
  part "back to built-in" visit back
  part "e2e with built-in sign-in" visit pass --phase again --builtin
  # The usual way in: an install with an admin account turns proxy sign-in on.
  serve page "$RV_IMAGE" "$stack-data2" || stop_here "proxy sign-in on an existing install" "not reachable"
  part "e2e on an existing install" visit pass --phase again --no-search
  serve back "$RV_IMAGE" "$stack-data2" || stop_here "built-in sign-in, second time" "not reachable"
  part "the old password after proxy sign-in" visit pass --phase again --builtin --no-search
}

stage_down() {
  local i
  if [ -f "$D/env" ]; then
    load
    save_log
    export SSO_IMAGE="$RV_IMAGE" SSO_VOL="$stack-data1" SSO_AK_TOKEN="${SSO_AK_TOKEN:-none}"
    use page
    for i in traefik nginx caddy authelia oauth2-proxy dex server worker authentik-proxy; do
      docker container inspect "$stack-$i" > /dev/null 2>&1 && docker logs "$stack-$i" > "$RV_TMP/sso-$k-$i.log" 2>&1
    done
    dc down -t 10 > /dev/null 2>&1
  fi
  for i in "$app" "$mock" "$away"; do docker rm -f -v "$i" > /dev/null 2>&1; done
  for i in "$stack" "$stack-away"; do docker network rm "$i" > /dev/null 2>&1; done
  for i in 1 2; do docker volume rm "$stack-data$i" > /dev/null 2>&1; done
  [ ! -d "$D" ] || rm -r "$D"
  i="$(docker ps -a --filter "name=^$stack-" --format '{{.Names}}'; docker network ls --filter "name=^$stack" --format '{{.Name}}'; docker volume ls --filter "name=^$stack-" --format '{{.Name}}')"
  if [ -z "$i" ]; then ok down "nothing of $stack is left"; else no down "left over: $i"; fi
}

hdr="" open_hdr="" range="" trusted="" outpost="" oauth2="" way="" header="" shows=name
for stage in "$@"; do
  case "$stage" in
    up | down) ;;
    page | mode | open | names | browser | update | back)
      load
      way="$(cat "$D/way" 2> /dev/null || echo page)"
      use "$way"
      ;;
    *) echo "sso-provider: no stage $stage" >&2; exit 2 ;;
  esac
  echo "== $provider $stage, $(rv_now)"
  "stage_$stage"
  [ "$stage" != down ] || done_down
  [ ! -d "$D" ] || echo "${way:-page}" > "$D/way"
done
end
