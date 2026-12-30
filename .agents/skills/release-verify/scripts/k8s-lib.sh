# shellcheck shell=bash disable=SC2154
# Shared by k8s-cluster.sh, k8s-install.sh, k8s-helm.sh and k8s-flux.sh (full tier, scenario
# install-k8s). Source it after rv.sh; it is no script of its own.
#
# A cluster is one folder, $RV_TMP/k8s-<cluster>, that k8s-cluster.sh fills. Its `env` file holds
#   KUBECONFIG        the cluster's own kubeconfig file, never ~/.kube/config
#   K8S_KIND          kind or k3s
#   K8S_POD_CIDR      the pod network, the value the docs ask for in the trusted proxies
#   K8S_REG           the cluster's registry as this machine reaches it, K8S_POD_REG as a pod does
#   K8S_INGRESS       HOST:PORT where this machine reaches the ingress controller's HTTPS port
#   K8S_FRONT         the same for a visitor container beside the node
#   K8S_VISITOR       the visitor containers' name without its last letter, a or b
#   K8S_INGRESS_NS    the ingress controller's namespace
#   K8S_NODE          the node's Docker container (kind), empty for a remote node
#
# The node asks the cluster's registry for every ghcr.io and docker.io image, so the pages' image
# names work as written and `serve` decides what "latest" means.
#
# Lines: PASS, FAIL, NOTE (no verdict) and NOT RUN. Works in bash 3.2, which macOS ships. A caller
# sets `work`, its folder for manifests and outputs. pipefail is on, so no `... | grep -q`: grep
# would stop reading early and the writer's broken pipe would count as a failure.

set -o pipefail
PY="$RV_WT/.venv/bin/python"
K8S_DOC="$RV_WT/website/docs/guides/installation/kubernetes.md"
HELM_DOC="$RV_WT/website/docs/guides/installation/helm.md"
: "${RV_CONTROL_TAG:=v1.14.0}" "${RV_CONTROL_IMAGE:=ghcr.io/av1155/houndarr:v1.14.0}"
MOCK_URL="http://mock.rv-base.svc.cluster.local:9100"
CHART_IMAGE="ghcr.io/av1155/houndarr"
# shellcheck disable=SC2016,SC2034
NONROOT='Non-root alternative with `securityContext`'
HELM="$(command -v helm)" # this machine's own, also where a part put an older one first on PATH
fails=0
FPIDS=""

ok() { echo "PASS  $1${2:+: $2}"; }
bad() { echo "FAIL  $1${2:+: $2}"; fails=$((fails + 1)); }
note() { echo "NOTE  $*"; }
judge() { if [ "$2" = OK ]; then ok "$1" "$3"; else bad "$1" "$3"; fi; }  # judge NAME OK|NO DETAIL
same() { if [ -n "$2" ] && [ "$2" = "$3" ]; then ok "$1" "$2"; else bad "$1" "${2:-nothing} (want ${3:-a value})"; fi; }  # same NAME GOT WANT

finish() {  # finish NAME: the last line and the exit code of a script
  if [ "$fails" -eq 0 ]; then echo "$1: PASS"; exit 0; fi
  echo "$1: FAIL ($fails)"
  exit 1
}

not_run() {  # not_run NAME REASON: exit 3, for something the user has to allow or that this cluster lacks
  echo "NOT RUN  $2"
  echo "$1: NOT RUN"
  exit 3
}

helm_home() {  # helm_home: Helm's cache, configuration and registry sign-ins stay inside the run
  export HELM_REGISTRY_CONFIG="$K8S_DIR/helm/registry.json" HELM_CACHE_HOME="$K8S_DIR/helm/cache"
  export HELM_CONFIG_HOME="$K8S_DIR/helm/config" HELM_DATA_HOME="$K8S_DIR/helm/data"
}

k8s_use() {  # k8s_use CLUSTER: load its env file; every kubectl and helm call then uses that cluster
  K8S_DIR="$RV_TMP/k8s-$1"
  [ -f "$K8S_DIR/env" ] || { echo "no cluster '$1': run k8s-cluster.sh up $1 first" >&2; return 1; }
  set -a
  . "$K8S_DIR/env"
  set +a
  helm_home
  case "${KUBECONFIG:-}" in
    "$HOME/.kube/"* | '') echo "KUBECONFIG must name the run's own file, got '${KUBECONFIG:-}'" >&2; return 1 ;;
  esac
}

scripts_sum() { cat "$RV_BIN"/k8s-*.* "$RV_BIN/e2e-pass.py" "$RV_BIN/docblock.py" | shasum -a 256 | cut -c1-12; }  # scripts_sum: which scripts a recorded run used

k8s_part() {  # k8s_part SCRIPT CLUSTER PART: run one part in its own process and keep its output
  K8S_INNER=1 bash "$RV_BIN/$1.sh" "$2" "$3" 2>&1 | tee "$RV_ART/logs/$1-$2-$3.txt"
  return "${PIPESTATUS[0]}"
}

k8s_all() {  # k8s_all SCRIPT CLUSTER ALONE PART...: the parts named in ALONE one after the other, then the rest side by side, K8S_JOBS (4) at a time; then their verdicts, where FAIL beats NOT RUN and NOT RUN beats PASS
  local script="$1" cluster="$2" alone="$3" part last worst=0 left=""
  shift 3
  # An earlier run's verdict must not answer for a part that doesn't start.
  for part in $alone "$@"; do rm -f "$RV_ART/logs/$script-$cluster-$part.txt"; done
  # They move the "latest" tag, which the other parts read.
  for part in $alone; do rv_stopped || k8s_part "$script" "$cluster" "$part" > /dev/null; done
  for part in "$@"; do
    while [ "$(jobs -rp | grep -c .)" -ge "${K8S_JOBS:-4}" ]; do sleep 1; done
    if rv_stopped; then echo "stopped before $part"; worst=1; break; fi
    (k8s_part "$script" "$cluster" "$part" > /dev/null) &
  done
  wait
  for part in $alone "$@"; do
    last="$(tail -1 "$RV_ART/logs/$script-$cluster-$part.txt" 2> /dev/null)"
    echo "== $part"
    grep -E '^(FAIL|NOT RUN) ' "$RV_ART/logs/$script-$cluster-$part.txt" 2> /dev/null
    echo "${last:-$script-$part: no output}"
    case "$last" in *': PASS') ;; *': NOT RUN') left="$left $part" ;; *) worst=1 ;; esac
  done
  if [ "$worst" -ne 0 ]; then echo "$script-$cluster: FAIL${left:+ (not run:$left)}"; return 1; fi
  if [ -n "$left" ]; then echo "$script-$cluster: NOT RUN ($left )"; return 3; fi
  echo "$script-$cluster: PASS"
}

block() { "$PY" "$RV_BIN/docblock.py" "$@"; }  # block FILE HEADING [LANG [N]]: a code block of a docs page

swap() {  # swap OLD NEW [OLD NEW...]: replace every OLD of stdin; fails when the text no longer has one
  "$PY" -c '
import sys

text, pairs = sys.stdin.read(), sys.argv[1:]
for old, new in zip(pairs[::2], pairs[1::2], strict=True):
    if old not in text:
        sys.exit(f"swap: the documented text no longer has {old!r}")
    text = text.replace(old, new)
sys.stdout.write(text)' "$@"
}

rsh() { ${RV_K8S_SSH:?} "$@"; }  # rsh COMMAND: run COMMAND on the k3s machine; RV_K8S_SSH splits into words on purpose

image_in() {  # image_in LOCAL NAME: this processor's image LOCAL into the cluster's registry as NAME
  local ref="${K8S_REG}/$2"
  if [ "$K8S_KIND" = k3s ]; then
    ref="127.0.0.1:5000/$2"
    rsh "docker tag '$1' '$ref' && docker push -q '$ref' > /dev/null && docker rmi '$ref' > /dev/null"
    return
  fi
  # A tag that covers several processors may hold only this one's.
  docker tag "$1" "$ref" && docker push -q --platform "linux/$(docker version --format '{{.Server.Arch}}')" "$ref" > /dev/null \
    && docker rmi "$ref" > /dev/null
}

serve() {  # serve LOCAL: what ghcr.io/av1155/houndarr:latest means from now on
  image_in "$1" av1155/houndarr:latest || { bad "the registry takes $1 as latest"; return 1; }
}

code_of() {  # code_of NS|IMAGE: a fingerprint of the code a pod runs, or of a local image
  local sum='find /entrypoint.sh /app/CHANGELOG.md /app/VERSION /app/src -type f ! -name "*.pyc" ! -name app.built.css | sort | xargs sha256sum | sha256sum | cut -c1-12'
  case "$1" in
    *:*) docker run --rm --network none --entrypoint sh "$1" -c "$sum" ;;
    *) kubectl exec -n "$1" houndarr-0 -- sh -c "$sum" ;;
  esac
}

fresh_ns() {  # fresh_ns NS [LEVEL]: remove NS; with LEVEL create it again, enforcing that Pod Security level
  kubectl delete namespace "$1" --ignore-not-found --wait --timeout=120s > /dev/null 2>&1 || true
  [ -n "${2:-}" ] || return 0
  kubectl create namespace "$1" > /dev/null \
    && kubectl label namespace "$1" "pod-security.kubernetes.io/enforce=$2" \
      pod-security.kubernetes.io/enforce-version=latest > /dev/null
}

pod() {  # pod NS JQ_FILTER: read houndarr-0
  kubectl get pod houndarr-0 -n "$1" -o json 2> /dev/null | jq -r "$2"
}

why() {  # why NS: what a pod that is not ready says about itself
  pod "$1" '"      phase \(.status.phase), " + ([.status.containerStatuses[]?
    | "ready \(.ready), restarts \(.restartCount), \(.state | keys[0]) \((.state[] | .reason) // ""), "
      + "last exit \(.lastState.terminated.exitCode // "none")"] | join("; "))'
  kubectl get events -n "$1" -o json 2> /dev/null \
    | jq -r '[.items[] | select(.type == "Warning") | "      event \(.reason): \(.message[0:300])"] | unique | .[0:4][]'
  kubectl logs houndarr-0 -n "$1" --tail=5 2> /dev/null | sed 's/^/      log: /'
}

ready() {  # ready NAME NS [SECONDS] [RESTARTS]: the StatefulSet has rolled out, and its pod is ready after RESTARTS (0) restarts of its container
  local t0 cap="${3:-140}" got
  t0="$(date +%s)"
  if kubectl rollout status statefulset/houndarr -n "$2" --timeout="${cap}s" > "$work/rollout.txt" 2>&1; then
    # Right after a delete or a restart the StatefulSet can still count the pod that just went.
    while [ $(($(date +%s) - t0)) -le "$cap" ]; do
      got="$(pod "$2" '.status.containerStatuses[0] | "\(.ready) \(.restartCount)"')"
      if [ "$got" = "true ${4:-0}" ]; then
        ok "$1" "ready after $(($(date +%s) - t0)) s, restarts ${4:-0}"
        return 0
      fi
      case "$got" in "true "*) bad "$1" "ready, but its container started ${got#* } more time(s), want ${4:-0}"; why "$2"; return 1 ;; esac
      sleep 1
    done
  fi
  bad "$1" "not ready within $cap s"
  why "$2"
  return 1
}

forward() {  # forward FILE: run the kubectl port-forward command in FILE on a free local port; sets FPORT
  local i=0 pid file
  file="$(mktemp "$work/forward.XXXXXX")" || return 1
  { printf 'exec '; grep -vE '^[[:space:]]*(#|$)' "$1"; } > "$file.sh"
  bash "$file.sh" > "$file" 2>&1 < /dev/null &
  pid=$!
  disown "$pid"  # no "Terminated" line when it is stopped
  FPIDS="$FPIDS $pid"
  FPORT=""
  while [ "$i" -lt 60 ] && [ -z "$FPORT" ] && kill -0 "$pid" 2> /dev/null; do
    sleep 0.5
    FPORT="$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9]*\) .*/\1/p' "$file" | head -1)"
    i=$((i + 1))
  done
  [ -n "$FPORT" ] || { sed 's/^/      /' "$file"; return 1; }
}

unforward() {  # unforward: stop every port-forward this process started
  local pid
  for pid in $FPIDS; do kill "$pid" 2> /dev/null; done
  FPIDS=""
}

page_forward() {  # page_forward NS: the page's port-forward command for the web Service, on a free port
  block "$K8S_DOC" 'Port-forwarding (quick access)' bash \
    | swap ' -n houndarr ' " -n $1 " ' 8877:8877' ' :8877' > "$work/page-forward.sh" || return 1
  forward "$work/page-forward.sh"
}

e2e() {  # e2e NAME BASE [e2e-pass.py options]: one e2e-pass.py run against the cluster's mock Sonarr
  local name="$1" file
  shift
  file="$work/e2e-$(printf '%s' "$name" | tr -c 'a-z0-9\n' '-').txt"
  if "$PY" "$RV_BIN/e2e-pass.py" "$@" --mock "$MOCK_URL/sonarr" > "$file" 2>&1; then
    ok "$name" "$1, $(grep -c '^PASS ' "$file") steps"
  else
    bad "$name" "$1, $(tail -1 "$file")"
    grep '^FAIL ' "$file" | sed 's/^/      /'
    return 1
  fi
}

e2e_page() {  # e2e_page NAME NS PHASE [e2e-pass.py options]: e2e-pass.py through the page's port-forward
  if ! page_forward "$2"; then bad "$1" "the documented port-forward did not start"; return 1; fi
  e2e "$1" "http://127.0.0.1:$FPORT" --phase "$3" "${@:4}"
  unforward
}

stranger() { kubectl exec -n rv-base deploy/stranger -- "$@" 2> /dev/null; }  # stranger COMMAND...: in a pod that is not the ingress controller

wrong_ones() {  # wrong_ones N URL [curl args]: a shell script of N wrong sign-ins that prints the answers; each names a made-up address when a curl arg holds @
  local i script="" n="$1" url="$2"
  shift 2
  for i in $(seq "$n"); do
    script="$script curl -sk -m 5 -o /dev/null -w '%{http_code} ' $(printf ' %q' "$@" | sed "s/@/$i/g") -X POST '$url/login' --data-urlencode username=admin --data-urlencode password=rv-not-the-password;"
  done
  echo "$script"
}

sign_ins() {  # sign_ins a|b HOST N [HEADER]: N wrong sign-ins through the ingress from outside the cluster; the answers in one line
  local run="" script
  [ "$K8S_KIND" = kind ] || run=rsh
  script="$(wrong_ones "$3" "https://$2" --connect-to "$2:443:$K8S_FRONT" -H "${4:-X-Rv: none}")"
  $run docker exec -i "$K8S_VISITOR$1" sh <<< "$script" | sed 's/ $//'
}

through_ingress() {  # through_ingress HOST PATH: status and Location through the ingress, from this machine
  curl -s -o /dev/null -w '%{http_code} %header{location}\n' --max-time 10 --cacert "$K8S_DIR/ca.crt" \
    --connect-to "$1:443:$K8S_INGRESS" "https://$1$2"
}

wait_ingress() {  # wait_ingress HOST [BASE]: up to 60 s until the ingress serves the app under HOST
  local i=0
  while [ "$i" -lt 30 ]; do
    case "$(through_ingress "$1" "${2:-}/api/health")" in 200*) return 0 ;; esac
    sleep 2
    i=$((i + 1))
  done
  return 1
}

tls_secret() {  # tls_secret NS: the houndarr-tls Secret the examples name, from the run's own authority
  kubectl create secret tls houndarr-tls -n "$1" --cert="$K8S_DIR/tls.crt" --key="$K8S_DIR/tls.key" \
    --dry-run=client -o yaml | kubectl apply -f - > /dev/null
}

owners() {  # owners NAME NS UID GID: every file in /data and the app's process belong to UID:GID, and nobody else can read the key
  local file="$work/owners.txt" files strange key
  # shellcheck disable=SC2016
  kubectl exec -n "$2" houndarr-0 -- sh -c '
    for f in /data/*; do stat -c "%u:%g %a %n" "$f"; done
    awk "/^(Uid|Gid):/ { print \$1, \$3 }" /proc/1/status' > "$file" 2>&1
  files="$(grep -c ' /data/' "$file")"
  strange="$(grep ' /data/' "$file" | grep -vc "^$3:$4 ")"
  key="$(awk '/masterkey$/ { print $2 }' "$file")"
  if [ "$key" = 600 ] && [ "$strange" = 0 ] && grep -qx "Uid: $3" "$file" && grep -qx "Gid: $4" "$file"; then
    ok "$1" "$files files and process 1 are $3:$4, master key mode 600"
  else
    bad "$1" "want $3:$4 everywhere and mode 600 for the master key"
    sed 's/^/      /' "$file"
  fi
}

stop_clean() {  # stop_clean NS: the signal a kubelet sends ends the app quickly, exit code 0; the kubelet starts it again
  local was now code t0 took=0
  was="$(pod "$1" '.status.containerStatuses[0].restartCount')"
  t0="$(date +%s)"
  kubectl exec -n "$1" houndarr-0 -- sh -c 'kill -TERM 1' > /dev/null 2>&1
  while [ "$took" -lt 45 ]; do
    now="$(pod "$1" '.status.containerStatuses[0] | "\(.restartCount) \(.lastState.terminated.exitCode // .state.terminated.exitCode // "none")"')"
    [ "${now%% *}" != "$was" ] && break
    sleep 1
    took=$(($(date +%s) - t0))
  done
  code="${now#* }"
  judge "a stop is quick and clean" "$([ "$code" = 0 ] && [ "$took" -le 15 ] && echo OK || echo NO)" \
    "exit code $code, the kubelet had started it again after $took s"
}

next_patch() { echo "${1%.*}.$((${1##*.} + 1))"; }  # next_patch 1.2.3: 1.2.4

in_ns() { swap 'namespace: houndarr' "namespace: $1"; }  # in_ns NS: a manifest of the page for NS

doc_block() {  # doc_block HEADING N NS: a bash block of the Kubernetes page for NS, run line by line as a reader pastes it, in $work
  local file rc
  file="$work/$(printf '%s-%s' "$1" "$2" | tr -c 'A-Za-z0-9\n' '-').sh"
  block "$K8S_DOC" "$1" bash "$2" | swap ' -n houndarr ' " -n $3 " > "$file" || { bad "the page's block $2 under '$1'"; return 1; }
  (cd "$work" && bash -e "$file") > "$file.txt" 2>&1 < /dev/null
  rc=$?
  judge "documented: $1, block $2" "$([ "$rc" = 0 ] && echo OK || echo NO)" "exit $rc, $(tail -1 "$file.txt" | cut -c1-160)"
  return "$rc"
}

volume_pod() {  # volume_pod NS MODE: the page's houndarr-volume.yaml, in non-root mode with both securityContext blocks, as the page says
  block "$K8S_DOC" 'Backup and restore' yaml | in_ns "$1" > "$work/houndarr-volume.yaml" || { bad "houndarr-volume.yaml from the page"; return 1; }
  [ "$2" != puid ] || return 0
  block "$K8S_DOC" "$NONROOT" yaml | yq '.spec.template.spec' > "$work/nonroot-spec.yaml"
  FROM="$work/nonroot-spec.yaml" yq -i '.spec.securityContext = load(strenv(FROM)).securityContext
    | .spec.containers[0].securityContext = load(strenv(FROM)).containers[0].securityContext' "$work/houndarr-volume.yaml"
}

page_backup() {  # page_backup NS MODE: the page's backup, from the stop to the start
  volume_pod "$1" "$2" && doc_block 'Backup and restore' 1 "$1" && doc_block 'Backup and restore' 2 "$1" || return 1
  same "the archive holds" "$(tar tzf "$work/houndarr-backup.tar.gz" | grep -xE 'houndarr\.(db|masterkey)' | sort | paste -sd' ' -)" "houndarr.db houndarr.masterkey"
  doc_block 'Backup and restore' 4 "$1" && ready "ready after the backup" "$1"
}

page_restore() {  # page_restore NS: the page's restore of that archive, from the stop to the start
  doc_block 'Backup and restore' 1 "$1" && doc_block 'Backup and restore' 3 "$1" && doc_block 'Backup and restore' 4 "$1" \
    && ready "ready after the restore" "$1"
}

policy() {  # policy NS: the page's NetworkPolicy, with the controller's namespace as its comment says
  block "$K8S_DOC" Ingress yaml 2 | in_ns "$1" | swap 'kubernetes.io/metadata.name: traefik' "kubernetes.io/metadata.name: $K8S_INGRESS_NS"
}

new_pod() {  # new_pod NS: delete the pod, as a reschedule would; the same volume must come back
  local claim t0 took
  claim="$(kubectl get pvc data-houndarr-0 -n "$1" -o jsonpath='{.metadata.uid}')"
  t0="$(date +%s)"
  kubectl delete pod houndarr-0 -n "$1" --timeout=60s > /dev/null 2>&1
  took=$(($(date +%s) - t0))
  judge "the pod leaves quickly" "$([ "$took" -le 20 ] && echo OK || echo NO)" "$took s of the 30 s grace period"
  ready "a new pod" "$1" || return 1
  same "it has the same volume claim" "$(kubectl get pvc data-houndarr-0 -n "$1" -o jsonpath='{.metadata.uid}')" "$claim"
}

clean_log() {  # clean_log NS: this container's log has its startup line and no error
  local file="$work/pod.log" errors
  kubectl logs -n "$1" houndarr-0 > "$file" 2>&1
  errors="$(grep -cE '^(ERROR|CRITICAL):|Traceback' "$file")"
  judge "the log is clean" "$([ "$errors" = 0 ] && grep -qF 'Application startup complete' "$file" && echo OK || echo NO)" \
    "$errors error lines, startup line x$(grep -cF 'Application startup complete' "$file")"
}

refused() {  # refused NAME NS PATTERN: the container ends with an error and its log says PATTERN
  local i=0 state=""
  while [ "$i" -lt 60 ]; do
    state="$(pod "$2" '.status.containerStatuses[0] | (.lastState.terminated // .state.terminated // {}).exitCode // empty')"
    [ -n "$state" ] && break
    sleep 2
    i=$((i + 2))
  done
  { kubectl logs -n "$2" houndarr-0 2>&1; kubectl logs -n "$2" houndarr-0 --previous 2>&1; } > "$work/refused.log"
  judge "$1" "$([ "${state:-0}" != 0 ] && grep -qE "$3" "$work/refused.log" && echo OK || echo NO)" \
    "exit code ${state:-none}, $(grep -m1 -E "$3" "$work/refused.log" || tail -1 "$work/refused.log")"
}

admission() {  # admission NS: ready, or refused with the reason, or neither within 100 s; the answer goes to $verdict
  local i=0
  while [ "$i" -lt 100 ]; do
    if [ "$(pod "$1" '.status.containerStatuses[0].ready')" = true ]; then verdict=ready; return; fi
    verdict="$(kubectl get events -n "$1" --field-selector reason=FailedCreate -o json 2> /dev/null | jq -r '.items[-1].message // empty')"
    [ -z "$verdict" ] || return
    sleep 2
    i=$((i + 2))
  done
  verdict="neither ready nor refused"
}

node_sh() {  # node_sh SCRIPT: run SCRIPT as root on the node: a privileged pod with the node's processes, its disk at /host
  local name="node-sh-$$-$RANDOM" rc=0
  jq -n --arg name "$name" --arg image docker.io/library/busybox:latest --arg script "$1" '{
    apiVersion: "v1", kind: "Pod", metadata: {name: $name, namespace: "rv-base"},
    spec: {hostPID: true, restartPolicy: "Never",
      containers: [{name: "sh", image: $image, command: ["sh", "-c", $script],
        securityContext: {privileged: true}, volumeMounts: [{name: "host", mountPath: "/host"}]}],
      volumes: [{name: "host", hostPath: {path: "/"}}]}}' | kubectl apply -f - > /dev/null || return 1
  kubectl wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$name" -n rv-base --timeout=60s > /dev/null 2>&1 || rc=1
  kubectl logs -n rv-base "$name"
  kubectl delete pod "$name" -n rv-base --wait=false > /dev/null 2>&1
  return "$rc"
}

helm_shim() {  # helm_shim TAG [NODE]: put the image alpine/helm:TAG first on PATH as `helm`; with NODE it runs in that container's network
  local bin="$K8S_DIR/helm-$1"
  docker image inspect "alpine/helm:$1" > /dev/null 2>&1 || return 1
  mkdir -p "$bin"
  {
    echo '#!/usr/bin/env bash'
    # shellcheck disable=SC2016
    printf 'exec env -u DOCKER_CONFIG %s docker run --rm -i ' "${DOCKER_CONFIG:+DOCKER_CONFIG='$DOCKER_CONFIG'}"
    [ -z "${2:-}" ] || printf -- "--network 'container:%s' -e KUBECONFIG='%s' " "$2" "$K8S_DIR/node.kubeconfig"
    # shellcheck disable=SC2059
    printf -- "-v '%s:%s' -v '%s:%s:ro' -w \"\$PWD\" 'alpine/helm:%s' \"\$@\"\n" "$RV_HOME" "$RV_HOME" "$RV_WT" "$RV_WT" "$1"
  } > "$bin/helm"
  chmod +x "$bin/helm"
  PATH="$bin:$PATH"
}

leave() {  # leave: for the EXIT trap of a part: its port-forwards, and the backup, which holds a master key
  unforward
  rm -f "$work/houndarr-backup.tar.gz" "$work/tls.key"
}

run_doc() {  # run_doc FILE: run a documented command file with none of the user's registry sign-ins
  mkdir -p "$K8S_DIR/helm/docker"
  DOCKER_CONFIG="$K8S_DIR/helm/docker" bash "$1" > "$1.txt" 2>&1 < /dev/null
}

chart_package() {  # chart_package VERSION [FOLDER]: package the chart, or the one in FOLDER, with chart.yml's own command and Helm version
  local wf="$RV_WT/.github/workflows/chart.yml" ver
  mkdir -p "$K8S_DIR/charts"
  ver="$(yq '.jobs.publish.steps[] | select(.name == "Install Helm") | .with.version' "$wf")"
  yq '.jobs.publish.steps[] | select(.name == "Package chart") | .run' "$wf" \
    | swap /tmp/helm-output "$K8S_DIR/charts" 'helm package charts/houndarr' "helm package ${2:-$RV_WT/charts/houndarr}" \
      > "$work/package-$1.sh" || return 1
  (
    helm_shim "${ver#v}" || note "alpine/helm:${ver#v}, the version chart.yml pins, is not local; packaging with $(helm version --short)"
    CHART_VERSION="$1" bash "$work/package-$1.sh"
  ) > "$work/package-$1.txt" 2>&1 && [ -f "$K8S_DIR/charts/houndarr-$1.tgz" ] && return 0
  sed 's/^/      /' "$work/package-$1.txt"
  return 1
}

chart_push() {  # chart_push FILE REPOSITORY: push a packaged chart to the cluster's registry
  echo "'$HELM' push '$1' 'oci://$K8S_REG/$2' --plain-http" > "$work/push.sh"
  run_doc "$work/push.sh" && return 0
  sed 's/^/      /' "$work/push.sh.txt"
  return 1
}
