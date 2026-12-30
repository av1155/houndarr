#!/usr/bin/env bash
# Full tier, install-docker: run the documented Docker installs on whole hosts. install-cases.sh does
# the work on the host; this script brings it there with the docs' own code blocks and the images.
# Usage: bash install-host.sh prepare
#          doc blocks, tools and images into $RV_TMP/inst; docker.md, the README and the image
#          compared. Run it once, then install-unraid.sh, which adds Unraid's published template
#        bash install-host.sh dind [GROUP...]
#          each group on its own fresh Docker host in a container (RV_DIND_IMAGE), side by side:
#          compose, nonroot, ids, backup (with a reboot, and a move to a second host), unraid.
#          Default all five. A registry inside each host answers for ghcr.io, so the docs' pull
#          lines run as written and nothing is pulled from outside
#        bash install-host.sh podman
#          rootless Podman on a machine with systemd, in a container: the docs' command and update,
#          the backup page's two other ways to call tar, then a logout and a reboot, first as the
#          Quick Start has it, then by the page's steps
#        bash install-host.sh control
#          the checks that must fail on RV_CONTROL_TAG's image and pages; PASS when each one does
#        bash install-host.sh lab LABEL [--podman] [CASE...]
#          on the machine run.env's RV_LAB_<LABEL> reaches; that key holds a command that takes one
#          shell command line as its last argument and passes stdin through, such as
#          RV_LAB_DEBIAN='ssh -o BatchMode=yes test-debian'. A fresh machine: the docs' names,
#          ports and folders are used as written. Default cases: all, with --podman only run
#        bash install-host.sh reboot LABEL     the same machine through a reboot (needs a root login)
#        bash install-host.sh provision LABEL
#          build the image under test and pull the previous one on that machine. It downloads base
#          images and packages there, so ask the user first
# Port offsets 22 to 26 (one per group; the control opens none) and 27 (podman): each host's own 8877,
# for a visitor on this machine. Output: $RV_ART/logs/inst-<host>-<case>.txt. Everything made here is
# in created.txt. When a call ends, it removes its hosts here and cleans a lab machine; one it can
# no longer reach is a FAIL line that says what to run. A call that gets killed may leave hosts here
# for cleanup.sh --do.
# Last line install-host: PASS|FAIL|NOT RUN. Exit: 0 PASS or NOT RUN, 1 FAIL. A PASS can hold NOT RUN
# lines of single cases; read them.

# shellcheck disable=SC2016,SC2329  # backquotes of the pages, and functions called by name
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-install}" || exit 1
export COPYFILE_DISABLE=1 PYTHONDONTWRITEBYTECODE=1

PAY="$RV_TMP/inst"
IMAGES="$RV_TMP/inst-images.tar"
FAR="/var/tmp/rv-install-$RV_RUN" # on the host; survives its reboot
DIND_IMAGE="${RV_DIND_IMAGE:-docker:27-dind}"
PODMAN_IMAGE="${RV_PODMAN_IMAGE:-quay.io/podman/stable:v6.2.1}"
REGISTRY_IMAGE=registry:3
: "${RV_CONTROL_TAG:=v1.14.0}" "${RV_CONTROL_IMAGE:=ghcr.io/av1155/houndarr:v1.14.0}"
NGINX_IMAGE="${RV_NGINX_IMAGE:-nginx:alpine}"
ALL="compose run nonroot owners root0 ids-1000-100 ids-taken port spaces backup unraid unraid-fields unraid-proxy unraid-old-net move-in"
IMG_HERE="$RV_IMAGE" PREV_HERE="$RV_PREV_IMAGE" HALF=""
stamp="$(date -u +%H%M%S)-$$" # two calls can start in the same second
LENT=""                       # yes: files of this call may be on a lab machine
fails=0
judge() { # judge NAME OK|NO OBSERVED
  if [ "$2" = OK ]; then echo "PASS  $1: $3"; else echo "FAIL  $1: $3"; fails=$((fails + 1)); fi
}
done_line() {
  leave
  echo "scripts $(cat "$RV_BIN"/install-*.* "$RV_BIN/e2e-pass.py" "$RV_BIN/docblock.py" "$RV_BIN/unraid-template.py" | shasum -a 256 | cut -c1-12)"
  echo "install-host: $([ "$fails" -eq 0 ] && echo PASS || echo "FAIL ($fails)")"
  [ "$fails" -eq 0 ] || exit 1
  exit 0
}
clean_files() { # clean_files: no password, widget key or master key in any file these scripts saved
  local keys='hndarr_[A-Za-z0-9_-]{8,}|(^|[^A-Za-z0-9_-])[A-Za-z0-9_-]{43}=' hit
  # Three made-up values must be found first, or finding none says nothing.
  hit="$(printf 'a hndarr_%s\nb %s=\nc %s\n' 0123456789 "$(printf '%043d' 0)" "$RV_PASS" | grep -cE -e "$keys" -e "$(printf '%s' "$RV_PASS" | sed 's/[^A-Za-z0-9]/[&]/g')")"
  [ "$hit" = 3 ] || { judge "no secret in the saved files" NO "the search finds $hit of 3 made-up ones"; return; }
  hit="$(find "$RV_ART/logs" -name 'inst-*' -exec grep -rlE "$keys" {} +; find "$RV_ART/logs" -name 'inst-*' -exec grep -rlF -- "$RV_PASS" {} +)"
  judge "no secret in the saved files" "$([ -z "$hit" ] && echo OK || echo NO)" \
    "$(find "$RV_ART/logs" -path '*/inst-*' -type f | wc -l | tr -d ' ') files${hit:+, found in: $(printf '%s' "$hit" | sort -u | tr '\n' ' ')}"
}
skip() { # skip WHAT WHY: nothing ran, which is no pass; the caller asks the user
  leave
  echo "NOT RUN  $1: $2"
  echo "install-host: NOT RUN"
  exit 0
}
finish() { # finish: the exit trap, also of a call that was stopped
  local one
  rv_end_children
  for one in $(docker ps -aq --filter "name=^/$(rv_n inst-)[a-z]+-$stamp\$"); do docker rm -f -v "$one" > /dev/null; done
  leave
}
trap finish EXIT

# --- prepare -----------------------------------------------------------------------------------

take() { # take NAME PAGE HEADING LANG [N]: one doc block into the payload
  if ! python3 "$RV_BIN/docblock.py" "$RV_WT/$2" "$3" "$4" "${5:-1}" > "$PAY/blocks/$1"; then
    judge "docs" NO "$2 has no $4 block ${5:-1} under '$3'"
  fi
}

as_committed() { # as_committed IMAGE: every file of the commit that the image holds is the commit's own; $D is docker here or there
  local list files="VERSION CHANGELOG.md pyproject.toml uv.lock src/houndarr"
  # shellcheck disable=SC2086
  list="$(git -C "$RV_WT" archive "$RV_SHA" $files entrypoint.sh | python3 -c '
import hashlib, sys, tarfile
for one in (tar := tarfile.open(fileobj=sys.stdin.buffer, mode="r|")):
    if one.isfile():
        where = "/entrypoint.sh" if one.name == "entrypoint.sh" else "/app/" + one.name
        print(hashlib.sha256(tar.extractfile(one).read()).hexdigest() + "  " + where)')"
  judge "$1 holds the commit under test" \
    "$(printf '%s\n' "$list" | $D run --rm -i --entrypoint sha256sum "$1" -c --status - > /dev/null 2>&1 && echo OK || echo NO)" \
    "$(printf '%s\n' "$list" | grep -c .) files of $(git -C "$RV_WT" rev-parse --short "$RV_SHA")"
}

prepare() {
  local guide=website/docs/guides/installation config tag seen arch one readme="Prefer docker run?" images i
  images=()
  while IFS= read -r i; do
    docker image inspect "$i" > /dev/null 2>&1 || skip images "$i is not local"
    images+=("$i")
  done < <(printf '%s\n' "$RV_IMAGE" "$RV_PREV_IMAGE" "$RV_CONTROL_IMAGE" "$REGISTRY_IMAGE" "$NGINX_IMAGE" | sort -u)
  rm -rf "$PAY/blocks" "$PAY/tests"
  mkdir -p "$PAY/blocks" "$PAY/tests"
  take compose.yml "$guide/docker-compose.md" "Docker Compose" yaml
  take compose.sh "$guide/docker-compose.md" "Docker Compose" bash
  take run.sh "$guide/docker-compose.md" "Using \`docker run\`" bash
  take nonroot.yml "$guide/docker-compose.md" "Running as a non-root user" yaml
  take nonroot.sh "$guide/docker-compose.md" "Running as a non-root user" bash
  take pull.sh "$guide/docker.md" "Docker (recommended)" bash
  take pull-pinned.sh "$guide/docker.md" "Docker (recommended)" bash 2
  take update-compose.sh "$guide/docker.md" "Docker Compose" bash
  take update-run.sh "$guide/docker.md" "\`docker run\`" bash
  take podman.sh "$guide/docker.md" Podman bash
  take unraid-net.sh "$guide/unraid.md" "Trusted Proxies (\`HOUNDARR_TRUSTED_PROXIES\`)" bash
  take backup.sh website/docs/guides/backup-and-restore.md "Backup guidance" bash
  cp "$RV_WT/website/docs/guides/backup-and-restore.md" "$PAY/blocks/backup.md"
  # The address the page gives the proxy, and the one it puts into the field, which must be the same.
  tr '\n' ' ' < "$RV_WT/$guide/unraid.md" | grep -oE '(IP address\*\* to|and enter) +`[0-9.]+`' | grep -oE '[0-9.]{7,}' | sort | uniq -d > "$PAY/blocks/unraid-ip"
  tr -s '\n ' ' ' < "$RV_WT/$guide/unraid.md" | grep -oE 'already have a `proxy` network.* run `docker network rm proxy` and then the command above' | grep -oE 'docker network rm proxy' > "$PAY/blocks/unraid-net-rm.sh"
  judge "doc blocks" "$([ "$(find "$PAY/blocks" -type f -size +0c | wc -l | tr -d ' ')" = 15 ] && echo OK || echo NO)" "$(cat "$PAY"/blocks/*.yml "$PAY"/blocks/*.sh | grep -c .) lines"
  judge "docker.md names Podman's restart policy" "$(grep -qF -- '`--restart always`' "$RV_WT/$guide/docker.md" && echo OK || echo NO)" "--restart always"

  # The README repeats the Quick Start, and the repository's own file adds comments only.
  for one in "compose.yml|Quick Start|yaml" "compose.sh|Quick Start|bash" "run.sh|$readme|bash"; do
    IFS='|' read -r tag seen arch <<< "$one"
    judge "README, $seen, $arch" "$(python3 "$RV_BIN/docblock.py" "$RV_WT/README.md" "$seen" "$arch" | cmp -s - "$PAY/blocks/$tag" && echo OK || echo NO)" "the same text as the Quick Start page"
  done
  judge "docker-compose.yml in the repository" "$(grep -vE '^ *#' "$RV_WT/docker-compose.yml" | cmp -s - "$PAY/blocks/compose.yml" && echo OK || echo NO)" "the same settings as the Quick Start page"

  (cd "$RV_WT/tests" && tar --exclude __pycache__ -cf - __init__.py mock_arr) | tar -xf - -C "$PAY/tests"
  (umask 077 && printf 'RV_PASS=%s\n' "$RV_PASS" > "$PAY/pass.env" && openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=ghcr.io \
    -addext subjectAltName=DNS:ghcr.io -keyout "$PAY/ghcr.key" -out "$PAY/ghcr.crt" 2> /dev/null) || exit 1
  tools
  D=docker
  as_committed "$RV_IMAGE"

  # docker.md's table and tags
  config="$(docker image inspect "$RV_IMAGE" | jq -c '.[0].Config')"
  row() { sed -n "s/^| $1 | \(.*\) |\$/\1/p" "$RV_WT/$guide/docker.md" | tr -d '`'; }
  seen="$(printf '%s' "$config" | jq -r '.ExposedPorts | keys | join(" ")')"
  judge "docker.md, default port" "$([ "$seen" = "$(row 'Default port')/tcp" ] && echo OK || echo NO)" "$seen"
  seen="$(printf '%s' "$config" | jq -r '.Volumes | keys | join(" ")')"
  judge "docker.md, data volume" "$([ "$seen" = "$(row 'Data volume')" ] && echo OK || echo NO)" "$seen"
  seen="$(printf '%s' "$config" | jq -r '.Healthcheck.Test | join(" ")')"
  judge "docker.md, health check" "$(case "$seen" in *"$(row 'Health check' | sed 's/^GET //')"*) echo OK ;; *) echo NO ;; esac)" "$seen"
  # shellcheck disable=SC2013  # a tag holds no space
  for tag in $(grep -oE '^docker pull [^ ]+' "$RV_WT/$guide/docker.md" | awk '{print $3}' | sort -u); do
    arch="$(docker manifest inspect "$tag" 2> /dev/null | jq -r '[.manifests[].platform | .os + "/" + .architecture | select(. != "unknown/unknown")] | sort | join(" ")')"
    if [ -z "$arch" ]; then echo "NOT RUN  $tag: the registry gave no manifest"; continue; fi
    judge "$tag in the registry" "$([ "$arch" = "$(grep -oE 'linux/(amd64|arm64)' "$RV_WT/$guide/docker.md" | sort | tr '\n' ' ' | sed 's/ $//')" ] && echo OK || echo NO)" "$arch"
  done

  # One platform of each, since a tag that covers several may hold only this machine's.
  arch="linux/$(docker version --format '{{.Server.Arch}}')"
  docker save --platform "$arch" "${images[@]}" > "$IMAGES"
  seen="$(tar -xOf "$IMAGES" manifest.json | jq -r '[.[].RepoTags[]] | sort | join(" ")')"
  judge "the images are saved" "$([ "$(printf '%s' "$seen" | wc -w | tr -d ' ')" = "${#images[@]}" ] && echo OK || echo NO)" "$seen, $(du -m "$IMAGES" | cut -f1) MB"
}

tools() { cp "$RV_BIN"/{install-cases.sh,install-probe.py,e2e-pass.py,rvdb.py,unraid-template.py} "$PAY/" || exit 1; }

ready() { # ready: prepare ran at some time in this run; the scripts are copied again, its blocks and images are not
  [ -f "$PAY/pass.env" ] && [ -s "$IMAGES" ] || { echo "install-host: run 'install-host.sh prepare' first" >&2; exit 1; }
  tools
  ! rv_stopped || exit 1
}

# --- one host ----------------------------------------------------------------------------------
# H 'COMMAND' runs a shell command line on the host; each lane defines HOST, H and E for itself.

in_box() { docker exec -i "$BOX" sh -c "$1"; }
in_lab() { eval "$LAB \"\$1\""; }

settings() { # settings IMG PREV: host.env, with the docs' own names, ports and folders
  local root=""
  # Without root a reader picks a folder of his own for /path/to/data.
  [ "$E" != podman ] || root="$FAR/root"
  printf '%s\n' "E=$E" "IMG=$1" "PREV=$2" "FLOAT=ghcr.io/av1155/houndarr:latest" "NAME=houndarr" "PORT=8877" "MOCK_PORT=9100" "ROOT=$root" \
    "PRE=$RV_PREFIX" "PULL=$PULL" "HALF=$HALF" "REGISTRY=$(local_name "$REGISTRY_IMAGE")" "NGINX=$(local_name "$NGINX_IMAGE")"
}

local_name() { # local_name REF: the image as the host's engine lists it (Podman adds a registry name)
  H "$E images --format '{{.Repository}}:{{.Tag}}'" < /dev/null 2> /dev/null | tr -d '\r' \
    | awk -v r="$1" '$0 == r || substr($0, length($0) - length(r)) == "/" r { print; exit }'
}

land() { # land: tools and images onto the host
  local img prev far_arch my_arch
  tar --no-xattrs -cf - -C "$PAY" . 2> /dev/null | H "umask 077 && mkdir -p $FAR && tar -xof - -C $FAR" || { judge "$HOST" NO "the files did not arrive"; return 1; }
  img="$(local_name "$IMG_HERE")" prev="$(local_name "$PREV_HERE")"
  if [ -z "$img" ] || [ -z "$prev" ]; then
    far_arch="$(H 'uname -m' < /dev/null | tr -d '\r' | sed 's/aarch64/arm64/; s/x86_64/amd64/')"
    my_arch="$(docker image inspect -f '{{.Architecture}}' "$RV_IMAGE")"
    if [ "$E" = podman ] && H "docker image inspect $IMG_HERE $PREV_HERE" < /dev/null > /dev/null 2>&1; then
      H "docker save $IMG_HERE $PREV_HERE | podman load" < /dev/null > /dev/null 2>&1
    elif [ "$far_arch" = "$my_arch" ]; then
      H "$E load" < "$IMAGES" > /dev/null 2>&1
    else
      skip "$HOST" "it is $far_arch and has no image; ask the user, then 'install-host.sh provision' for it"
    fi
    img="$(local_name "$IMG_HERE")" prev="$(local_name "$PREV_HERE")"
  fi
  if [ -z "$img" ] || [ -z "$prev" ]; then judge "$HOST" NO "the images did not arrive"; return 1; fi
  settings "$img" "$prev" | H "cat > $FAR/host.env"
}

cases() { # cases CASE...: each on the host, one after the other
  local one out rc
  for one in "$@"; do
    out="$RV_ART/logs/inst-$HOST-$one.txt"
    H "sh $FAR/install-cases.sh $one" < /dev/null > "$out" 2>&1
    rc=$?
    sed "s/^/$HOST | /" "$out"
    # A lost connection leaves no verdict line; that counts as a failure too.
    if [ "$rc" != 0 ] || ! grep -q "^install-cases $one: " "$out"; then lane_fails=$((lane_fails + 1)); fi
  done
}

visit() { # visit REBOOT_FUNCTION ADDRESS: an install that must come back after its host reboots, seen from here
  local at="$2" before="$lane_fails" out="$RV_ART/logs/inst-$HOST-visit-here.txt"
  cases visit-up
  if [ "$lane_fails" -gt "$before" ]; then return; fi
  [ -n "$at" ] || at="$(sed -n 's/^address: //p' "$RV_ART/logs/inst-$HOST-visit-up.txt")"
  if "$1"; then
    cases visit-check
    python3 "$RV_BIN/e2e-pass.py" "$at" --mock http://unused.invalid --phase again > "$out" 2>&1
    if [ "$(tail -1 "$out")" = "e2e-pass: PASS" ]; then
      echo "$HOST | PASS  visit: used end to end from this machine after the reboot"
    else
      echo "$HOST | FAIL  visit: from this machine after the reboot: $(tail -1 "$out" | cut -c1-300)"
      lane_fails=$((lane_fails + 1))
    fi
  else
    echo "$HOST | FAIL  visit: the host did not come back"
    lane_fails=$((lane_fails + 1))
  fi
  cases visit-down
}

up_again() { # up_again SECONDS: wait until the host's engine answers
  local end=$(($(date +%s) + $1))
  while [ "$(date +%s)" -lt "$end" ]; do
    H "$E info" < /dev/null > /dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

# --- hosts in containers -----------------------------------------------------------------------

network() { # network: one private network with fixed addresses, so a restarted host keeps its own
  NET_NAME="$(rv_n inst-net)"
  docker network inspect "$NET_NAME" > /dev/null 2>&1 || rv_net "$NET_NAME"
  NET_BASE="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' "$NET_NAME" | sed 's/0\/24$//')"
  [ -n "$NET_BASE" ] || { judge network NO "no free range"; done_line; }
}

reboot_box() { docker restart -t 40 "$BOX" > /dev/null && up_again 60; }

dind_box() { # dind_box NAME LAST_NUMBER [docker run args]: a fresh Docker host with the tools, the images and the registry
  HOST="dind-$1" E=docker PULL=yes BOX="$(rv_n "inst-$1-$stamp")"
  H() { in_box "$1"; }
  local last="$2" name="$1"
  shift 2
  # Naming dockerd keeps it on the socket only: the image's default also opens a TCP port.
  rv_run "$BOX" --privileged --network "$NET_NAME" --ip "$NET_BASE$last" "$@" \
    "$DIND_IMAGE" dockerd --host=unix:///var/run/docker.sock > /dev/null || return 1
  if ! up_again 90; then
    echo "$HOST | FAIL  host: no Docker after 90 s: $(docker logs "$BOX" 2>&1 | tail -1)"
    return 1
  fi
  land && cases facts registry
}

dind_lane() { # dind_lane GROUP OFFSET
  local lane_fails=0 first
  dind_box "$1" $((10 + $2 - 22)) -p "$(rv_port "$2"):8877" || return 1
  case "$1" in
    compose) cases compose run ;;
    nonroot) cases nonroot owners ;;
    ids) cases root0 ids-1000-100 ids-taken port spaces ;;
    backup)
      # The reboot comes last: it takes the registry's name out of the host again.
      cases backup move-out
      (umask 077 && H "cat $FAR/move.tar" < /dev/null > "$PAY/move.tar")
      first="$BOX"
      if dind_box move 30; then cases move-in; else lane_fails=$((lane_fails + 1)); fi
      docker rm -f -v "$BOX" > /dev/null
      HOST=dind-backup BOX="$first"
      visit reboot_box "$(rv_url "$2")"
      ;;
    unraid) cases unraid unraid-fields unraid-proxy unraid-old-net ;;
  esac
  docker rm -f -v "$BOX" > /dev/null
  [ "$lane_fails" -eq 0 ]
}

control_lane() { # control_lane: the old release's image and pages; each named check has to fail
  local lane_fails=0 old="$RV_TMP/inst-old" page name head lang nth rc
  mkdir -p "$old"
  git -C "$RV_WT" archive "$RV_CONTROL_TAG" website/docs/guides | tar -xf - -C "$old" || return 1
  guide=website/docs/guides/installation
  while IFS='|' read -r name page head lang nth; do
    python3 "$RV_BIN/docblock.py" "$old/$page" "$head" "$lang" "$nth" > /dev/null 2>&1
    rc=$?
    judge "control: $RV_CONTROL_TAG's $(basename "$page") has no $name" "$([ "$rc" = 1 ] && echo OK || echo NO)" "under '$head'"
  done << EOF
update by Compose|$guide/docker.md|Docker Compose|bash|1
update by docker run|$guide/docker.md|\`docker run\`|bash|1
steps for Podman|$guide/docker.md|Podman|bash|1
network for a proxy|$guide/unraid.md|Trusted Proxies (\`HOUNDARR_TRUSTED_PROXIES\`)|bash|1
EOF
  IMG_HERE="$RV_CONTROL_IMAGE" PREV_HERE="$RV_IMAGE" HALF=1
  dind_box old 31 || return 1
  python3 "$RV_BIN/docblock.py" "$old/website/docs/guides/backup-and-restore.md" "Backup guidance" bash | H "cat > $FAR/blocks/backup.sh"
  cases ids-1000-100 ids-taken port backup > /dev/null
  while IFS='|' read -r name head; do
    page="$(grep -m1 -E "^FAIL  $name: $head" "$RV_ART/logs/inst-$HOST-$name.txt")"
    judge "control: $name fails" "$([ -n "$page" ] && echo OK || echo NO)" "$(printf '%s' "${page:-$(tail -1 "$RV_ART/logs/inst-$HOST-$name.txt")}" | cut -c1-200)"
  done << 'EOF'
ids-1000-100|the process runs as: 1000:1000 \(want 1000:100\)
ids-taken|PUID=33 PGID=33, process, folder and file
port|not healthy
backup|the archive holds
EOF
  docker rm -f -v "$BOX" > /dev/null
}

seen() { curl -s -m 5 -o /dev/null -w '%{http_code}' "$(rv_url 27)/api/health"; }
sign_in() { # sign_in: a login of the user podman that lasts until sign_out
  docker exec -d "$BOX" sudo -i -u podman sh -c 'echo $$ > ~/login; exec sleep infinity'
  up_again 40
}
sign_out() { # sign_out: the login ends by itself, as when a terminal is closed; systemd then ends what the user runs
  docker exec "$BOX" sh -c 'kill "$(cat /home/podman/login)"'
  sleep 25
}
box_up() { # box_up: systemd in the box has started
  local end=$(($(date +%s) + 60))
  while [ "$(date +%s)" -lt "$end" ]; do
    case "$(docker exec "$BOX" systemctl is-system-running 2> /dev/null)" in running | degraded) return 0 ;; esac
    sleep 1
  done
  echo "$HOST | FAIL  host: systemd did not start"
  return 1
}
visitor() { # visitor WANT WHAT
  local got users
  got="$(seen)" users="$(docker exec "$BOX" loginctl list-sessions --no-legend | awk '$3 == "podman" && $6 !~ /^manager/' | grep -c .)" # lingering leaves the user's service manager in the list
  if [ "$got $users" = "$1 0" ]; then echo "$HOST | PASS  $2: $got, $users logins"; else echo "$HOST | FAIL  $2: $got, $users logins (want $1, 0)"; lane_fails=$((lane_fails + 1)); fi
}

podman_lane() {
  local lane_fails=0 armor=() i
  HOST=podman-box E=podman PULL=yes BOX="$(rv_n "inst-podman-$stamp")"
  H() { docker exec -i -u podman -e HOME=/home/podman -e USER=podman -e XDG_RUNTIME_DIR=/run/user/1000 "$BOX" sh -c "$1"; }
  # Where AppArmor keeps user namespaces from unknown programs (Ubuntu 24.04), Podman has a profile.
  docker info --format '{{.SecurityOptions}}' | grep -q apparmor && armor=(--security-opt apparmor=podman)
  rv_run "$BOX" --privileged ${armor[@]+"${armor[@]}"} --cgroupns private --tmpfs /run --tmpfs /tmp --network "$NET_NAME" --ip "${NET_BASE}20" \
    -p "$(rv_port 27):8877" --entrypoint /usr/lib/systemd/systemd "$PODMAN_IMAGE" > /dev/null && box_up || return 1
  # What a normal machine has: sudo for this user; Podman's ordinary settings in place of the image's,
  # which share the box's network and process list; and an account check that passes. The usual one
  # calls a helper that AppArmor outside the box refuses, and neither sudo nor the user's own
  # services start without it.
  docker exec "$BOX" sh -c 'sed -i "1i account sufficient pam_permit.so" /etc/pam.d/sudo /usr/lib/pam.d/systemd-user
    echo "podman ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/rv
    printf "[containers]\nlog_driver = \"k8s-file\"\n[engine]\nevents_logger = \"file\"\n" > /etc/containers/containers.conf.d/20-image_build.conf
    rm -f /etc/containers/containers.rootless.conf.d/30-image_build-rootless.conf'
  if ! sign_in; then
    echo "$HOST | FAIL  host: $(H 'podman info' < /dev/null 2>&1 | tail -1)"
    return 1
  fi
  land || return 1
  cases facts registry run backup-podman stay-quick
  sign_out
  visitor 000 "after a logout, the Quick Start's way is off, as the page says"
  sign_in
  cases stay-page
  sign_out
  visitor 200 "after a logout, by the page's steps"
  docker restart -t 60 "$BOX" > /dev/null
  box_up
  for i in $(seq 30); do [ "$(seen)" = 200 ] && break; sleep 2; done
  visitor 200 "after a reboot, nobody signed in, ${i} looks"
  cases stay-check
  docker rm -f -v "$BOX" > /dev/null
  [ "$lane_fails" -eq 0 ]
}

# --- other machines ----------------------------------------------------------------------------

lab() { # lab LABEL: how to reach it, from run.env
  local key
  key="RV_LAB_$(printf '%s' "$1" | tr 'a-z-' 'A-Z_')"
  eval "LAB=\"\${$key:-}\""
  HOST="$1"
  H() { in_lab "$1"; }
  [ -n "$LAB" ] || skip "$1" "run.env has no $key"
  H true < /dev/null > /dev/null 2>&1 || skip "$1" "no answer through $key"
}

reboot_lab() {
  local id
  id="$(H 'cat /proc/sys/kernel/random/boot_id; uptime -s' < /dev/null 2> /dev/null)"
  H reboot < /dev/null > /dev/null 2>&1
  local end=$(($(date +%s) + 150)) seen
  while [ "$(date +%s)" -lt "$end" ]; do
    sleep 3
    seen="$(H 'cat /proc/sys/kernel/random/boot_id; uptime -s' < /dev/null 2> /dev/null)"
    # A container keeps its host's boot id, so its own start time counts too.
    [ -n "$seen" ] && [ "$seen" != "$id" ] && up_again 60 && return 0
  done
  return 1
}

leave() { # leave: end what still runs on a lab machine and remove what this run put there; its images stay for the next call
  [ -n "$LENT" ] || return 0
  H "sh $FAR/install-cases.sh clean" < /dev/null > /dev/null 2>&1
  H "rm -rf $FAR $FAR-src" < /dev/null \
    || judge "$HOST" NO "not cleaned; once it answers run 'install-host.sh lab $label$([ "$E" = docker ] || echo ' --podman') facts', whose end does it"
  LENT="" # last, so a call stopped during the cleaning starts it again
}

dind_ready() {
  docker image inspect "$DIND_IMAGE" > /dev/null 2>&1 || skip dind "$DIND_IMAGE is not local; ask the user before pulling it"
  network
}

case "${1:-}" in
  prepare)
    prepare
    done_line
    ;;
  dind)
    shift
    ready
    [ "$#" -gt 0 ] || set -- compose nonroot ids backup unraid
    dind_ready
    pids=()
    for g in "$@"; do
      case "$g" in
        compose) o=22 ;; nonroot) o=23 ;; ids) o=24 ;; backup) o=25 ;; unraid) o=26 ;;
        *) echo "install-host: no group '$g'" >&2; exit 1 ;;
      esac
      (trap - EXIT; dind_lane "$g" "$o") &
      pids+=("$!:$g")
    done
    for p in "${pids[@]}"; do
      if wait "${p%%:*}"; then judge "group ${p#*:}" OK "every case passed or was not run"; else judge "group ${p#*:}" NO "see its lines above"; fi
    done
    clean_files
    done_line
    ;;
  control)
    ready
    dind_ready
    control_lane || judge control NO "the old release's host did not start"
    clean_files
    done_line
    ;;
  podman)
    ready
    docker image inspect "$PODMAN_IMAGE" > /dev/null 2>&1 || skip podman "$PODMAN_IMAGE is not local; ask the user before pulling it"
    network
    if podman_lane; then judge "rootless Podman" OK "every case passed"; else judge "rootless Podman" NO "see its lines above"; fi
    clean_files
    done_line
    ;;
  lab)
    label="${2:?LABEL}"
    shift 2
    ready
    E=docker PULL="" lane_fails=0
    while :; do
      case "${1:-}" in
        --podman) E=podman; shift ;;
        -*) echo "install-host: no option '$1'" >&2; exit 1 ;;
        *) break ;;
      esac
    done
    lab "$label"
    [ "$E" = docker ] || HOST="$label-podman"
    if [ "$#" -eq 0 ] && [ "$E" = podman ]; then set -- run; fi
    # shellcheck disable=SC2086
    [ "$#" -gt 0 ] || set -- $ALL
    LENT=yes
    land || done_line
    cases facts "$@"
    judge "$HOST" "$([ "$lane_fails" -eq 0 ] && echo OK || echo NO)" "$# case(s), $lane_fails failed"
    clean_files
    done_line
    ;;
  reboot)
    label="${2:?LABEL}"
    ready
    E=docker PULL="" lane_fails=0
    lab "$label"
    [ "$(H 'id -u' < /dev/null | tr -d '\r')" = 0 ] || skip "$label" "a reboot needs a root login"
    LENT=yes
    land || done_line
    visit reboot_lab ""
    judge "$label" "$([ "$lane_fails" -eq 0 ] && echo OK || echo NO)" "reboot"
    clean_files
    done_line
    ;;
  provision)
    label="${2:?LABEL}"
    E=docker
    lab "$label"
    LENT=yes
    git -C "$RV_WT" archive --format=tar "$RV_SHA" | H "rm -rf $FAR-src && mkdir -p $FAR-src && tar -xf - -C $FAR-src && docker build -q -t $RV_IMAGE $FAR-src; rm -rf $FAR-src"
    H "docker pull -q $RV_PREV_IMAGE" < /dev/null
    for i in "$RV_IMAGE" "$RV_PREV_IMAGE"; do judge "$i on $label" "$([ -n "$(local_name "$i")" ] && echo OK || echo NO)" "$(H 'uname -m' < /dev/null)"; done
    far_docker() { H "docker $*"; }
    D=far_docker
    as_committed "$RV_IMAGE"
    done_line
    ;;
  *)
    sed -n '2,/^$/p' "$0" >&2
    exit 1
    ;;
esac
