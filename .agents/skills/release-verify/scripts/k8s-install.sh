#!/usr/bin/env bash
# Full tier, install-k8s: the manifests of the Kubernetes page, run as the page has them.
# Usage: bash k8s-install.sh CLUSTER PART|all    CLUSTER is kind or k3s, up through k8s-cluster.sh
#   old             the control: RV_CONTROL_TAG's page and image show the faults that were mended
#                   after it, each a PASS when it shows
#   update          the page's Updating on RV_PREV_TAG in both modes, and a named version changed
#                   in the file; the same volume, the data and the key stay
#   manifests       PUID/PGID mode in the page's own namespace: every command under "Verifying the
#                   deployment", the port-forward, DNS, file owners, a stop, a deleted pod
#   nonroot         the same for the securityContext manifest, in a namespace that enforces the
#                   restricted Pod Security level, which must refuse PUID/PGID mode
#   backup          the page's backup, then its restore after a loss and on a new volume, in both modes
#   migrate         PUID/PGID to securityContext with the page's commands, in its order
#   key             the page's words for a non-root install from before 1.15.0, on RV_CONTROL_TAG's page
#                   and image: 660 before, 600 after and in the next pod
#   ingress         the page's secret, Ingress and variables; the sign-in limit for visitors from
#                   outside before and after its externalTrafficPolicy; its NetworkPolicy against a
#                   pod that is no proxy
#   subpath         the page's Ingress under /houndarr with HOUNDARR_URL_BASE, on the securityContext
#                   manifest with both variables uncommented
#   fsgroup         the page's claim about fsGroup, on a root-owned volume that honours it
#   probes          a frozen app leaves the Service and is restarted; the data is there afterwards
#   limits          six apps with 3000 items each, through their upgrade search, inside the page's
#                   256Mi; 32Mi must be too little
# Image names and "latest" are the page's: the cluster's own registry answers for them. Replaced are
# the namespace (so parts run side by side), host names, the pod network, the ingress controller's
# namespace and local ports, each with a check that the page still has the text. `all` runs old and
# update first, one by one, since they move "latest", then the rest K8S_JOBS (4) at a time. Output:
# $RV_ART/logs/k8s-install-<cluster>-<part>.txt, files under $RV_ART/logs/k8s-<cluster>/<part>/.
# Last line: k8s-install-PART: PASS|FAIL|NOT RUN (all: k8s-install-CLUSTER). Exit: 0 PASS, 1 FAIL,
# 2 usage, 3 NOT RUN.

# shellcheck disable=SC2015,SC2329
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-k8s}" || exit 1
. "$here/k8s-lib.sh" || exit 1

cluster="${1:-}"
part="${2:-}"
PARTS="manifests nonroot backup migrate key ingress subpath fsgroup probes limits"
case " old update $PARTS all " in *" ${part:-none} "*) ;; *) echo "usage: bash k8s-install.sh CLUSTER all|old|update|${PARTS// /|}" >&2; exit 2 ;; esac
k8s_use "$cluster" || exit 1
if [ "$part" = all ]; then
  # shellcheck disable=SC2086
  k8s_all k8s-install "$cluster" "old update" $PARTS
  exit
fi
if [ "${K8S_INNER:-}" != 1 ]; then
  k8s_part k8s-install "$cluster" "$part"
  exit
fi
work="$RV_ART/logs/k8s-$cluster/$part"
mkdir -p "$work"
trap leave EXIT

manifests() {  # manifests NS puid|nonroot [TAG]: the page's Namespace, StatefulSet and Services in one file, joined by ---
  local section=StatefulSet
  [ "$2" = puid ] || section="$NONROOT"
  { block "$K8S_DOC" Namespace yaml && echo --- && block "$K8S_DOC" "$section" yaml && echo --- \
    && block "$K8S_DOC" Services yaml; } \
    | in_ns "$1" | swap $'kind: Namespace\nmetadata:\n  name: houndarr' $'kind: Namespace\nmetadata:\n  name: '"$1" \
      houndarr:latest "houndarr:${3:-latest}"
}

uncomment() {  # uncomment: the two variables the page says to uncomment behind an Ingress with TLS
  swap '# - name: HOUNDARR_SECURE_COOKIES' '- name: HOUNDARR_SECURE_COOKIES' '#   value: "true"' '  value: "true"' \
    '# - name: HOUNDARR_TRUSTED_PROXIES' '- name: HOUNDARR_TRUSTED_PROXIES' \
    '#   value: "10.244.0.0/16"' "  value: \"$K8S_POD_CIDR\""
}

ingress() { block "$K8S_DOC" Ingress yaml | in_ns "$1" | swap "${@:2}"; }  # ingress NS [OLD NEW...]

apply() {  # apply NAME FILE: kubectl apply -f FILE, as the page says
  if [ -s "$2" ] && (cd "$work" && kubectl apply -f "$2") > "$2.applied" 2>&1; then
    ok "$1" "$(grep -c . "$2.applied") objects"
  else
    bad "$1" "kubectl apply failed"
    sed 's/^/      /' "$2.applied" 2> /dev/null
    return 1
  fi
}

install_page() {  # install_page NS MODE [TAG]: write houndarr.yaml from the page, apply it and wait for the pod
  manifests "$@" > "$work/houndarr.yaml" || { bad "houndarr.yaml from the page"; return 1; }
  apply "the page's manifests apply" "$work/houndarr.yaml" && ready "the pod turns ready" "$1"
}

verify_page() {  # verify_page NS: every command under "Verifying the deployment", with what the page says it returns
  local line want file="$work/verify.sh" n=0 rc pods="" health=""
  block "$K8S_DOC" 'Verifying the deployment' bash | swap ' -n houndarr' " -n $1" > "$file" || { bad "the page's checks"; return 1; }
  want="$(sed -n 's/^# Should return: //p' "$file")"
  while IFS= read -r line; do
    case "$line" in '' | '#'*) continue ;; esac
    n=$((n + 1))
    bash -c "$line" > "$file.$n" 2>&1 < /dev/null
    rc=$?
    judge "documented: $line" "$([ "$rc" -eq 0 ] && echo OK || echo NO)" "$(tail -1 "$file.$n" | cut -c1-160)"
    case "$line" in *'get pods'*) pods="$(cat "$file.$n")" ;; */api/health*) health="$(cat "$file.$n")" ;; esac
  done < "$file"
  judge "the pod list shows it running" "$(grep -qE '^houndarr-0 +1/1 +Running' <<< "$pods" && echo OK || echo NO)" "$(tail -1 <<< "$pods")"
  same "the documented health command returns" "$health" "$want"
}

dns() {  # dns NS: the headless Service names the pod, the web Service has an address of its own, no second pod exists
  local ip
  resolve() {
    stranger python -c 'import socket, sys
try:
    print(*sorted({a[4][0] for a in socket.getaddrinfo(sys.argv[1], None)}))
except OSError:
    print("no address")' "$1"
  }
  ip="$(pod "$1" .status.podIP)"
  same "houndarr-0.houndarr resolves to the pod" "$(resolve "houndarr-0.houndarr.$1.svc.cluster.local")" "$ip"
  same "houndarr resolves to the pod" "$(resolve "houndarr.$1.svc.cluster.local")" "$ip"
  same "houndarr-web resolves to its cluster address" "$(resolve "houndarr-web.$1.svc.cluster.local")" \
    "$(kubectl get svc houndarr-web -n "$1" -o jsonpath='{.spec.clusterIP}')"
  same "control: houndarr-1.houndarr" "$(resolve "houndarr-1.houndarr.$1.svc.cluster.local")" "no address"
}

whole_install() {  # whole_install NS MODE: a fresh install from first boot to a second pod
  install_page "$1" "$2" || return 1
  same "it runs the image under test" "$(code_of "$1")" "$(code_of "$RV_IMAGE")"
  verify_page "$1"
  e2e_page "first use through the documented port-forward" "$1" first
  dns "$1"
  owners "file owners" "$1" 1000 1000
  clean_log "$1"
  stop_clean "$1"
  ready "ready again" "$1" 140 1 || return 1
  new_pod "$1" || return 1
  e2e_page "the data is there after a new pod" "$1" again
  owners "file owners, second pod" "$1" 1000 1000
}

nonroot() {
  local verdict ns=rv-nonroot
  fresh_ns "$ns" restricted
  fresh_ns "$ns-puid" restricted
  manifests "$ns-puid" puid > "$work/puid.yaml" && kubectl apply -f "$work/puid.yaml" > "$work/puid.applied" 2>&1 || bad "puid.yaml applies"
  whole_install "$ns" nonroot
  admission "$ns-puid"
  judge "control: the same level refuses PUID/PGID mode" \
    "$(case "$verdict" in *'violates PodSecurity "restricted'*) echo OK ;; *) echo NO ;; esac)" "$(printf '%s' "$verdict" | cut -c1-300)"
}

update() {
  local ns mode was new
  serve "$RV_PREV_IMAGE" || return 1
  new="$(code_of "$RV_IMAGE")"
  fresh_ns rv-update
  fresh_ns rv-update-nonroot
  fresh_ns rv-update-pin
  for ns in rv-update rv-update-nonroot rv-update-pin; do
    mode=puid tag=latest
    case "$ns" in *-nonroot) mode=nonroot ;; *-pin) tag="$RV_PREV_TAG" ;; esac
    install_page "$ns" "$mode" "$tag" && e2e_page "first use on $RV_PREV_TAG, $ns" "$ns" first || return 1
    cp "$work/houndarr.yaml" "$work/$ns.yaml"
  done
  serve "$RV_IMAGE" || return 1
  for ns in rv-update rv-update-nonroot rv-update-pin; do
    was="$(code_of "$ns")"
    if [ "$ns" = rv-update-pin ]; then
      swap "houndarr:$RV_PREV_TAG" "houndarr:v$RV_TARGET_VERSION" < "$work/$ns.yaml" > "$work/new.yaml"
      apply "the file with another version applies" "$work/new.yaml"
    else
      doc_block Updating 1 "$ns"
    fi
    ready "the updated pod turns ready, $ns" "$ns" || return 1
    judge "another image runs, the one under test" "$([ "$was" != "$new" ] && [ "$(code_of "$ns")" = "$new" ] && echo OK || echo NO)" "$was to $new"
    e2e_page "the data is there after the update, $ns" "$ns" again
    owners "file owners" "$ns" 1000 1000
    clean_log "$ns"
  done
}

backup() {
  local ns mode uid new asks
  for mode in puid nonroot; do
    ns="rv-backup-$mode"
    echo "      $mode:"
    fresh_ns "$ns"
    install_page "$ns" "$mode" && e2e_page "first use, $mode" "$ns" first && page_backup "$ns" "$mode" || return 1
    e2e_page "the data is there after the backup, $mode" "$ns" again

    doc_block 'Backup and restore' 1 "$ns"
    kubectl exec -n "$ns" houndarr-volume -- sh -c 'cd /data && rm -f houndarr.* && echo lost > houndarr.db-wal' || bad "the loss"
    doc_block 'Backup and restore' 3 "$ns" && doc_block 'Backup and restore' 4 "$ns" && ready "ready after the restore" "$ns" || return 1
    e2e_page "the data is back after a loss, $mode" "$ns" again
    owners "file owners" "$ns" 1000 1000

    uid="$(kubectl get pvc data-houndarr-0 -n "$ns" -o jsonpath='{.metadata.uid}')"
    fresh_ns "$ns"
    apply "a new cluster's houndarr.yaml applies" "$work/houndarr.yaml" && ready "the empty install turns ready" "$ns" || return 1
    new="$(kubectl get pvc data-houndarr-0 -n "$ns" -o jsonpath='{.metadata.uid}')"
    judge "the volume is a new one" "$([ -n "$new" ] && [ "$new" != "$uid" ] && echo OK || echo NO)" "$uid, then $new"
    # The Service can take a moment to follow a pod that has just turned ready.
    asks=""
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      asks="$(stranger curl -s -m 5 -o /dev/null -w '%{http_code} %header{location}' "http://houndarr-web.$ns:8877/")"
      case "$asks" in 000*) sleep 2 ;; *) break ;; esac
    done
    same "control: without the data it asks for a first account" "$asks" "302 /setup"
    page_restore "$ns" || return 1
    e2e_page "the data is there on the new volume, $mode" "$ns" again
    owners "file owners" "$ns" 1000 1000
    clean_log "$ns"
  done
}

migrate() {
  local ns=rv-migrate
  fresh_ns "$ns"
  manifests "$ns" puid \
    | swap $'- name: PUID\n              value: "1000"' $'- name: PUID\n              value: "1001"' \
      $'- name: PGID\n              value: "1000"' $'- name: PGID\n              value: "1001"' > "$work/houndarr.yaml" \
    || { bad "houndarr.yaml from the page"; return 1; }
  apply "PUID/PGID mode as 1001 applies" "$work/houndarr.yaml" && ready "the pod turns ready" "$ns" || return 1
  e2e_page "first use as 1001" "$ns" first
  owners "file owners before" "$ns" 1001 1001
  # The page's block ends with "kubectl apply -f houndarr.yaml", the non-root manifest by then.
  manifests "$ns" nonroot > "$work/houndarr.yaml" || { bad "houndarr.yaml from the page"; return 1; }
  doc_block "$NONROOT" 1 "$ns" || { sed 's/^/      /' "$work"/*securityContext*.txt | tail -8; return 1; }
  same "error lines on the way" "$(cat "$work"/*securityContext*.txt | grep -ci '^error')" 0
  ready "the non-root pod turns ready" "$ns" || return 1
  e2e_page "the data is there after the switch" "$ns" again
  owners "file owners after" "$ns" 1000 1000
  same "the one-time pod is gone" "$(kubectl get pods -n "$ns" -o name | tr '\n' ' ')" "pod/houndarr-0 "
  kubectl label namespace "$ns" pod-security.kubernetes.io/enforce=restricted > /dev/null
  block "$K8S_DOC" "$NONROOT" bash | swap ' -n houndarr ' " -n $ns " | sed -n '/^kubectl run/,/overrides/p' > "$work/too-late.sh"
  bash "$work/too-late.sh" > "$work/too-late.txt" 2>&1
  judge "once the namespace enforces restricted, the one-time pod is refused, as the page says" \
    "$(grep -q 'violates PodSecurity' "$work/too-late.txt" && echo OK || echo NO)" "$(tail -1 "$work/too-late.txt" | cut -c1-160)"
}

key() {
  local ns=rv-key page="$K8S_DOC"
  key_mode() { same "$1" "$(kubectl exec -n "$ns" houndarr-0 -- stat -c %a /data/houndarr.masterkey)" "$2"; }
  # shellcheck disable=SC2016
  grep -qF 'Add `fsGroupChangePolicy: OnRootMismatch` below `fsGroup: 1000`' "$K8S_DOC" || bad "the page still says where the new line goes"
  fresh_ns "$ns"
  K8S_DOC="$work/kubernetes.md"
  git -C "$RV_WT" show "$RV_CONTROL_TAG:website/docs/guides/installation/kubernetes.md" > "$K8S_DOC" || { bad "$RV_CONTROL_TAG's page"; return 1; }
  echo "      $RV_CONTROL_TAG by its own page:"
  install_page "$ns" nonroot "$RV_CONTROL_TAG" || return 1
  K8S_DOC="$page"
  e2e_page "first use on $RV_CONTROL_TAG" "$ns" first && new_pod "$ns" || return 1
  key_mode "the group can read the master key in the second pod" 660
  doc_block Updating 2 "$ns" && key_mode "closed by the page's command" 600 && new_pod "$ns" || return 1
  key_mode "control: without the page's new line the next pod opens it again" 660
  echo "      by the page's words:"
  swap "houndarr:$RV_CONTROL_TAG" "houndarr:v$RV_TARGET_VERSION" \
    $'        fsGroup: 1000\n' $'        fsGroup: 1000\n        fsGroupChangePolicy: OnRootMismatch\n' < "$work/houndarr.yaml" > "$work/new.yaml" \
    || { bad "the new line and version in houndarr.yaml"; return 1; }
  apply "the file with the new line and version applies" "$work/new.yaml" && ready "the updated pod turns ready" "$ns" || return 1
  same "it runs the image under test" "$(code_of "$ns")" "$(code_of "$RV_IMAGE")"
  key_mode "control: the update alone leaves the key open" 660
  doc_block Updating 2 "$ns"
  owners "file owners and key" "$ns" 1000 1000
  new_pod "$ns" || return 1
  owners "file owners and key, next pod" "$ns" 1000 1000
  e2e_page "the data is there after the update" "$ns" again
}

local_policy() {  # local_policy: externalTrafficPolicy Local on the ingress controller's Service, the page's way for k3s, by hand elsewhere
  local i=0
  if [ "$K8S_KIND" = k3s ]; then
    printf 'apiVersion: helm.cattle.io/v1\nkind: HelmChartConfig\nmetadata: {name: traefik, namespace: kube-system}\nspec:\n  valuesContent: |-\n    service:\n      spec:\n        externalTrafficPolicy: Local\n' \
      | kubectl apply -f - > /dev/null
  else
    kubectl patch svc traefik -n "$K8S_INGRESS_NS" -p '{"spec":{"externalTrafficPolicy":"Local"}}' > /dev/null
  fi
  until [ "$(kubectl get svc traefik -n "$K8S_INGRESS_NS" -o jsonpath='{.spec.externalTrafficPolicy}')" = Local ] || [ "$i" -ge 90 ]; do sleep 2; i=$((i + 2)); done
  kubectl rollout status deploy/traefik -n "$K8S_INGRESS_NS" --timeout=90s > /dev/null
}

ingress_page() {
  local ns=rv-tls host=houndarr.example.com five="401 401 401 401 401 429" web
  web="http://houndarr-web.$ns:8877"
  grep -qF 'externalTrafficPolicy: Local' "$K8S_DOC" || bad "the page still names externalTrafficPolicy: Local"
  fresh_ns "$ns"
  { manifests "$ns" puid | uncomment && echo --- && ingress "$ns"; } > "$work/houndarr.yaml" || { bad "houndarr.yaml from the page"; return 1; }
  kubectl create namespace "$ns" > /dev/null
  (umask 077; cp "$K8S_DIR/tls.crt" "$K8S_DIR/tls.key" "$work/")
  doc_block Ingress 1 "$ns"
  same "the page's ingress class is there" "$(kubectl get ingressclass -o json | jq -r '.items[].metadata.name' | grep -x "$(yq 'select(.kind == "Ingress") | .spec.ingressClassName' "$work/houndarr.yaml")")" traefik
  apply "the page's manifests and Ingress apply" "$work/houndarr.yaml" && ready "the pod turns ready" "$ns" || return 1
  wait_ingress "$host" || { bad "the ingress serves https://$host"; return 1; }
  e2e "first use through the Ingress" "https://$host" --phase first --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies

  echo "      two visitors from outside, while the Service hides their addresses, which the page names as the default in k3s:"
  same "one visitor's wrong sign-ins" "$(sign_ins a "$host" 6)" "$five"
  same "lock out the other one too" "$(sign_ins b "$host" 1)" 429
  echo "      with the page's externalTrafficPolicy:"
  local_policy
  new_pod "$ns" && wait_ingress "$host" || return 1
  same "one visitor's wrong sign-ins" "$(sign_ins a "$host" 6)" "$five"
  same "a second visitor still gets a try" "$(sign_ins b "$host" 1)" 401
  same "a made-up X-Forwarded-For doesn't help the first" "$(sign_ins a "$host" 1 'X-Forwarded-For: 203.0.113.7')" 429

  echo "      a pod that is no proxy, inside the trusted network:"
  same "it gets unlimited tries, as the page warns" "$(stranger sh -c "$(wrong_ones 8 "$web" -H 'X-Forwarded-For: 203.0.113.@')")" "401 401 401 401 401 401 401 401 "
  policy "$ns" > "$work/policy.yaml" || { bad "the NetworkPolicy from the page"; return 1; }
  apply "the page's NetworkPolicy applies" "$work/policy.yaml"
  sleep 5
  same "then it gets no connection" "$(stranger curl -s -m 5 -o /dev/null -w '%{http_code}' "$web/api/health")" 000
  same "the ingress still does" "$(through_ingress "$host" /api/health)" "200 "
  yq '.spec.ingress[0].from += [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "rv-base"}}}]' "$work/policy.yaml" | kubectl apply -f - > /dev/null
  sleep 5
  same "with its namespace added, as the page says for Homepage, the pod gets in" "$(stranger curl -s -m 5 -o /dev/null -w '%{http_code}' "$web/api/health")" 200
  new_pod "$ns" && e2e_page "and so does the page's port-forward" "$ns" again --secure-cookies
}

subpath() {
  local ns=rv-subpath host=apps.example.com base=/houndarr
  grep -qF 'HOUNDARR_URL_BASE=/houndarr' "$K8S_DOC" || bad "the page still names HOUNDARR_URL_BASE=/houndarr"
  fresh_ns "$ns"
  {
    # shellcheck disable=SC2016
    manifests "$ns" nonroot | uncomment \
      | yq '(select(.kind == "StatefulSet") | .spec.template.spec.containers[0].env) += [{"name": "HOUNDARR_URL_BASE", "value": "/houndarr"}]' \
      && echo --- && ingress "$ns" houndarr.example.com "$host" $'- path: /\n' $'- path: /houndarr\n'
  } > "$work/houndarr.yaml" || { bad "houndarr.yaml from the page"; return 1; }
  kubectl create namespace "$ns" > /dev/null
  tls_secret "$ns" || { bad "houndarr-tls"; return 1; }
  apply "the manifests with the sub-path apply" "$work/houndarr.yaml" && ready "the probes pass without the prefix" "$ns" || return 1
  wait_ingress "$host" "$base" || { bad "the ingress serves https://$host$base"; return 1; }
  same "the bare prefix leads to setup" "$(through_ingress "$host" "$base")" "302 $base/setup"
  same "control: the root of the host is not Houndarr's" "$(through_ingress "$host" / | cut -c1-3)" 404
  note "a neighbour path, $base-old, answers $(through_ingress "$host" "$base-old"): Traefik compares text unless strictPrefixMatching is on, other controllers compare whole segments"
  e2e "first use under the sub-path" "https://$host$base" --phase first --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies
  new_pod "$ns" && wait_ingress "$host" "$base" || return 1
  e2e "the data is there after a new pod" "https://$host$base" --phase again --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies
}

local_pv() {  # local_pv NS: a volume that honours fsGroup, root-owned, reserved for NS's claim
  local class node
  class="$(kubectl get storageclass -o json | jq -r '.items[] | select(.metadata.annotations["storageclass.kubernetes.io/is-default-class"] == "true") | .metadata.name' | head -1)"
  node="$(kubectl get nodes -o jsonpath='{.items[0].metadata.labels.kubernetes\.io/hostname}')"
  kubectl delete pv "$1" --ignore-not-found --wait > /dev/null 2>&1
  cat << YAML | kubectl apply -f - > /dev/null
apiVersion: v1
kind: PersistentVolume
metadata: {name: $1}
spec:
  capacity: {storage: 1Gi}
  accessModes: [ReadWriteOnce]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: $class
  claimRef: {namespace: $1, name: data-houndarr-0}
  local: {path: /var/lib/rv-volumes/$1}
  nodeAffinity:
    required:
      nodeSelectorTerms:
        - matchExpressions: [{key: kubernetes.io/hostname, operator: In, values: [$node]}]
YAML
}

fsgroup() {
  local ns
  for ns in rv-fsgroup rv-no-fsgroup; do fresh_ns "$ns"; done
  # shellcheck disable=SC2016
  node_sh 'for d in rv-fsgroup rv-no-fsgroup; do
    rm -rf "/host/var/lib/rv-volumes/$d"; mkdir -p "/host/var/lib/rv-volumes/$d"; chmod 755 "/host/var/lib/rv-volumes/$d"
    stat -c "%u:%g %a %n" "/host/var/lib/rv-volumes/$d"; done' > "$work/volumes.txt" 2>&1
  same "two root-owned volumes" "$(grep -c '^0:0 755 ' "$work/volumes.txt")" 2
  local_pv rv-fsgroup && local_pv rv-no-fsgroup || { bad "volumes"; return 1; }
  manifests rv-no-fsgroup nonroot | swap $'        fsGroup: 1000\n' '' > "$work/without.yaml" \
    && kubectl apply -f "$work/without.yaml" > /dev/null || bad "without.yaml applies"
  install_page rv-fsgroup nonroot || return 1
  same "the kubelet gave the volume the group" "$(kubectl exec -n rv-fsgroup houndarr-0 -- stat -c %u:%g /data)" 0:1000
  e2e_page "first use on it" rv-fsgroup first
  refused "control: without fsGroup the same volume is refused" rv-no-fsgroup 'not writable by UID 1000'
}

serving() {  # serving NS: how many ready addresses the web Service has
  kubectl get endpointslices -n "$1" -l kubernetes.io/service-name=houndarr-web -o json \
    | jq '[.items[].endpoints[]? | select(.conditions.ready)] | length'
}

probes() {
  local ns=rv-probes id was t0 took
  fresh_ns "$ns"
  install_page "$ns" puid || return 1
  same "the startup probe's budget in seconds" "$(pod "$ns" '.spec.containers[0].startupProbe | .failureThreshold * .periodSeconds')" 600
  same "every probe waits 5 s" "$(pod "$ns" '.spec.containers[0] | [.startupProbe, .livenessProbe, .readinessProbe] | map(.timeoutSeconds) | unique | join(" ")')" 5
  e2e_page "first use" "$ns" first
  same "the Service has the pod" "$(serving "$ns")" 1
  was="$(pod "$ns" '.status.containerStatuses[0].restartCount')"
  id="$(pod "$ns" '.status.containerStatuses[0].containerID | split("//")[1]')"
  # shellcheck disable=SC2016
  node_sh "id=$id"'
    n=0
    for f in /proc/[0-9]*/cgroup; do
      grep -q "$id" "$f" 2> /dev/null || continue
      p="${f#/proc/}"
      kill -STOP "${p%/cgroup}" && n=$((n + 1))
    done
    echo "frozen $n"' > "$work/freeze.txt" 2>&1
  judge "the app is frozen" "$(grep -qE '^frozen [1-9]' "$work/freeze.txt" && echo OK || echo NO)" "$(tail -1 "$work/freeze.txt")"
  t0="$(date +%s)"
  took=0
  while [ "$took" -lt 90 ] && [ "$(serving "$ns")" != 0 ]; do sleep 2; took=$(($(date +%s) - t0)); done
  judge "the readiness probe takes it out of the Service" "$([ "$took" -lt 90 ] && echo OK || echo NO)" "after $took s"
  while [ "$took" -lt 240 ] && [ "$(pod "$ns" '.status.containerStatuses[0].restartCount')" = "$was" ]; do sleep 2; took=$(($(date +%s) - t0)); done
  judge "the liveness probe restarts it" "$([ "$took" -lt 240 ] && echo OK || echo NO)" "after $took s, last exit $(pod "$ns" '.status.containerStatuses[0].lastState.terminated.exitCode')"
  ready "ready again" "$ns" 90 $((was + 1)) || return 1
  e2e_page "the data is there after the hard stop" "$ns" again
}

limits() {
  local ns=rv-limits small=rv-small base jar type ids id n=0 ended="" kills="" file="$work/memory.txt"
  fresh_ns "$ns"
  fresh_ns "$small"
  manifests "$small" puid | swap 'memory: "64Mi"' 'memory: "32Mi"' 'memory: "256Mi"' 'memory: "32Mi"' > "$work/small.yaml" \
    && kubectl apply -f "$work/small.yaml" > /dev/null || bad "small.yaml applies"
  install_page "$ns" puid && page_forward "$ns" || return 1
  base="http://127.0.0.1:$FPORT"
  jar="$(rv_jar "k8s-$cluster-limits")"
  same "admin account and sign-in" "$(rv_setup "$base") $(rv_login "$base" "$jar")" "303 303"
  for type in sonarr radarr lidarr readarr whisparr_v2 whisparr_v3; do
    same "add $type with 3000 items" "$(rv_add "$base" "$jar" "$type" "$type" "http://bigmock.rv-base.svc.cluster.local:9100/$type" random)" 200
  done
  curl -s -b "$jar" "$base/api/status" > "$work/status.json"
  ids="$(jq -r '.instances[].id' "$work/status.json")"
  for id in $ids; do rv_req POST "$base" "$jar" "/api/instances/$id/run-now" > /dev/null; done
  # A cycle ends with its upgrade search, which reads the whole library: the peak comes no earlier.
  while [ "$n" -lt 100 ]; do
    curl -s -b "$jar" "$base/api/logs?limit=500&search_kind=upgrade" > "$work/rows.json"
    [ "$(jq '[.[].instance_id] | unique | length' "$work/rows.json" 2> /dev/null)" = 6 ] && break
    sleep 2
    n=$((n + 1))
  done
  same "apps that reached their upgrade search" "$(jq '[.[].instance_id] | unique | length' "$work/rows.json")" 6
  kubectl exec -n "$ns" houndarr-0 -- sh -c 'cd /sys/fs/cgroup && for f in memory.max memory.peak memory.events; do sed "s/^/$f /" "$f"; done' > "$file" 2>&1
  same "the limit the kernel enforces" "$(awk '$1 == "memory.max" { print $2 }' "$file")" 268435456
  judge "all of it fits in 256Mi" "$([ "$(awk '$2 == "oom_kill" { print $3 }' "$file")" = 0 ] && [ "$(pod "$ns" '.status.containerStatuses[0].restartCount')" = 0 ] && echo OK || echo NO)" \
    "peak $(awk '$1 == "memory.peak" { printf "%d", $2 / 1048576 }' "$file") MiB with file cache, out-of-memory kills $(awk '$2 == "oom_kill" { print $3 }' "$file")"
  same "the dashboard still answers" "$(curl -s -o /dev/null -w '%{http_code}' -b "$jar" "$base/")" 200
  clean_log "$ns"
  # The kernel's own count, not the reason Kubernetes shows: containerd inside kind can call the same kill "Error".
  n=0
  while [ "$n" -lt 60 ]; do
    ended="$(pod "$small" '.status.containerStatuses[0] | (.lastState.terminated // .state.terminated // {}) | "\(.exitCode // "none") \(.reason // "")"')"
    [ "${ended%% *}" = none ] || break
    sleep 2
    n=$((n + 2))
  done
  # shellcheck disable=SC2016
  node_sh "uid=$(pod "$small" .metadata.uid)"'
    dir="$(find /host/sys/fs/cgroup -type d \( -name "*pod$uid*" -o -name "*pod$(echo "$uid" | tr - _)*" \) | head -1)"
    sed -n "s/^oom_kill //p" "$dir/memory.events"' > "$work/small-kills.txt" 2>&1
  kills="$(tail -1 "$work/small-kills.txt")"
  judge "control: with 32Mi the kernel ends it" "$([ "${ended%% *}" = 137 ] && [ "$kills" -gt 0 ] 2> /dev/null && echo OK || echo NO)" \
    "exit code $ended, the kernel's out-of-memory kills in that pod: $kills"
}

old() {  # the control: what RV_CONTROL_TAG's page did, each line a PASS when the fault shows
  local ns=rv-old verdict rc head
  K8S_DOC="$work/kubernetes.md"
  git -C "$RV_WT" show "$RV_CONTROL_TAG:website/docs/guides/installation/kubernetes.md" > "$K8S_DOC" && serve "$RV_CONTROL_IMAGE" || { bad "$RV_CONTROL_TAG's page"; return 1; }
  for head in Updating 'Backup and restore' Ingress; do
    block "$K8S_DOC" "$head" bash > /dev/null 2>&1
    rc=$?
    judge "control: $RV_CONTROL_TAG's page has no commands under '$head'" "$([ "$rc" = 1 ] && echo OK || echo NO)" "exit $rc"
  done
  fresh_ns "$ns"
  fresh_ns "$ns-restricted" restricted
  manifests "$ns-restricted" nonroot > "$work/restricted.yaml" && kubectl apply -f "$work/restricted.yaml" > "$work/restricted.applied" 2>&1
  install_page "$ns" nonroot || return 1
  block "$K8S_DOC" 'Verifying the deployment' bash | swap ' -n houndarr' " -n $ns" | grep api/health > "$work/health.sh"
  bash "$work/health.sh" > "$work/health.txt" 2>&1
  rc=$?
  judge "control: its health command fails" "$([ "$rc" != 0 ] && echo OK || echo NO)" "exit $rc, $(cat "$work/health.sh")"
  new_pod "$ns"
  same "control: its manifest leaves the master key readable for the group in the second pod" \
    "$(kubectl exec -n "$ns" houndarr-0 -- stat -c %a /data/houndarr.masterkey)" 660
  admission "$ns-restricted"
  judge "control: the restricted level refuses its non-root manifest" \
    "$(case "$verdict" in *seccompProfile*) echo OK ;; *) echo NO ;; esac)" "$(printf '%s' "$verdict" | cut -c1-200)"
  serve "$RV_IMAGE"
}

echo "== $part on $cluster at $(rv_now), image $RV_IMAGE, scripts $(scripts_sum)"
case "$part" in
  manifests)
    grep -qF 'kubectl apply -f houndarr.yaml' "$K8S_DOC" || bad "the page still says kubectl apply -f houndarr.yaml"
    fresh_ns houndarr
    whole_install houndarr puid
    ;;
  ingress) ingress_page ;;
  *) "$part" ;;
esac
finish "k8s-install-$part"
