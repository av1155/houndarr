#!/usr/bin/env bash
# Full tier, sso: proxy sign-in settings that can't work stop the start and say why (#1058), and
# nothing a visitor sends starts a line of its own in the log (#1061). No provider, no ports.
#   bash sso-config.sh      about a minute; every container starts at once
#
# Refused, each with its message and exit code 1 (2 for a mode that does not exist), eleven in all:
# a missing header name, missing proxies, both missing (two messages), a header name with a space, a
# colon or other letters, the three reserved names the docs list, and proxies given by name only. The expected
# texts are first looked up in config.py, so a reworded message shows as that and not as a
# Houndarr that starts. Control: the same settings done right start, with spaces around the name
# and one unusable entry next to a good one, and sign a trusted address in.
# Then sso-visit.py's part forge sends control characters in addresses and names.
# Last line: "sso-config: PASS|FAIL (n)". Exit: 0 PASS, 1 FAIL.

here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-sso}" || exit 1
export PYTHONDONTWRITEBYTECODE=1
py="$RV_WT/.venv/bin/python"
base="$(rv_n "sso-cfg-$(date -u +%H%M%S)")"
fails=0
judge() { if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi; }
finished=0
end() {  # keep the log of whatever failed, then remove everything this script started
  local c
  trap - EXIT
  [ "$finished" = 1 ] || judge "the whole script" NO "it ended before its last check"
  for c in $(docker ps -a --filter "name=^$base-" --format '{{.Names}}'); do
    [ "$fails" -eq 0 ] || rv_logs "$c" "sso-config-failed-${c#"$base-"}"
    docker rm -f -v "$c" > /dev/null
  done
  docker network rm "$base" > /dev/null 2>&1
  echo "sso-config: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
  exit "$([ "$fails" -eq 0 ] && echo 0 || echo 1)"
}
trap end EXIT
trap 'exit 130' INT TERM

need_header='HOUNDARR_AUTH_PROXY_HEADER is required when HOUNDARR_AUTH_MODE=proxy'
need_proxies='HOUNDARR_TRUSTED_PROXIES is required when HOUNDARR_AUTH_MODE=proxy'
bad_name='header name; use one such as Remote-User, without spaces or a colon'
reserved='conflicts with a reserved HTTP header'
no_address='HOUNDARR_TRUSTED_PROXIES has no entry that can be used; list the proxy'
skipped='is not an IP address or subnet; skipping it'
for text in "$need_header" "$need_proxies" "$bad_name" "$reserved" "$no_address" "$skipped"; do
  grep -qF -- "$text" "$RV_WT/src/houndarr/config.py" \
    || judge "expected text" NO "config.py no longer has '$text'; read the new wording, then change this script"
done

# LABEL|EXIT CODE|ERROR LINES|TEXT|HEADER (- leaves it out)|PROXIES (- leaves them out)|MODE
cases="no-header|1|1|$need_header|-|172.18.0.0/16|proxy
no-proxies|1|1|$need_proxies|Remote-User|-|proxy
neither|1|2|$need_header|-|-|proxy
neither|1|2|$need_proxies|-|-|proxy
header-space|1|1|'Remote User' is not a valid|Remote User|172.18.0.0/16|proxy
header-colon|1|1|'Remote-User:' is not a valid|Remote-User:|172.18.0.0/16|proxy
header-letters|1|1|'Rémote-User' is not a valid|Rémote-User|172.18.0.0/16|proxy
reserved-cookie|1|1|'Cookie' $reserved|Cookie|172.18.0.0/16|proxy
reserved-authorization|1|1|'authorization' $reserved|authorization|172.18.0.0/16|proxy
reserved-host|1|1|'Host' $reserved|Host|172.18.0.0/16|proxy
proxies-by-name|1|1|$no_address|Remote-User|nginx, traefik|proxy
mode-unknown|2|0|'sso' is not one of|Remote-User|172.18.0.0/16|sso"

while IFS='|' read -r label _ _ _ header proxies mode; do
  docker container inspect "$base-$label" > /dev/null 2>&1 && continue # its second message
  set -- -e TZ=UTC -e "HOUNDARR_AUTH_MODE=$mode"
  [ "$header" = - ] || set -- "$@" -e "HOUNDARR_AUTH_PROXY_HEADER=$header"
  [ "$proxies" = - ] || set -- "$@" -e "HOUNDARR_TRUSTED_PROXIES=$proxies"
  rv_run "$base-$label" "$@" "$RV_IMAGE" > /dev/null || judge "$label" NO "the container was not created"
done << EOT
$cases
EOT

rv_net "$base" || { judge network NO "no free /24"; end; }
net="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$base")"
net="${net%.0/24}"
idle='import time; time.sleep(3600)'
rv_run "$base-in" --network "$base" --ip "$net.10" --entrypoint python "$RV_IMAGE" -c "$idle" > /dev/null
rv_run "$base-out" --network "$base" --ip "$net.11" --entrypoint python "$RV_IMAGE" -c "$idle" > /dev/null
rv_run "$base-good" --network "$base" --network-alias houndarr -e TZ=UTC -e HOUNDARR_AUTH_MODE=proxy \
  -e "HOUNDARR_AUTH_PROXY_HEADER= Remote-User " -e "HOUNDARR_TRUSTED_PROXIES=nginx, $net.10" "$RV_IMAGE" > /dev/null

while IFS='|' read -r label code lines text _; do
  c="$base-$label"
  state="$(rv_wait_exit "$c" 60)"
  found="$(rv_count "$c" "$text")"
  errors="$(rv_count "$c" 'Configuration error: ')"
  up="$(rv_count "$c" 'Application startup complete')"
  case "$state" in "exited $code "*) good=OK ;; *) good=NO ;; esac
  [ "$found" -ge 1 ] && [ "$errors" = "$lines" ] && [ "$up" = 0 ] || good=NO
  judge "refused $label" "$good" "$state, message x$found, configuration errors x$errors (want exit $code and x$lines)"
  [ "$good" = OK ] || docker logs "$c" 2>&1 | tail -4 | cut -c1-240 | sed 's/^/      /'
done << EOT
$cases
EOT

if rv_wait "$base-good" 'Application startup complete' 60; then
  judge "control: a name with spaces around it, one good address" OK "started"
  judge "an entry that is no address is named by its place" \
    "$([ "$(rv_count "$base-good" "entry 1 $skipped")" -ge 1 ] && echo OK || echo NO)" \
    "'entry 1 $skipped' x$(rv_count "$base-good" "entry 1 $skipped")"
  "$py" "$RV_BIN/sso-visit.py" forge --container "$base-good" --inside "$base-in" --outside "$base-out" \
    --header Remote-User || fails=$((fails + 1))
  rv_logs "$base-good" sso-config-good
else
  judge "control: a name with spaces around it, one good address" NO "did not start"
fi
finished=1
