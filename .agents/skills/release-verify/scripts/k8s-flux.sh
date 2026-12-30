#!/usr/bin/env bash
# Full tier, install-k8s: the Helm page's Flux example, on a cluster k8s-cluster.sh made.
# Usage: bash k8s-flux.sh CLUSTER    CLUSTER is kind or k3s (about 3 minutes)
# Installs only source-controller and helm-controller, from their release manifests (fetched from
# GitHub and checked against each release's checksum file) at RV_FLUX_SOURCE and RV_FLUX_HELM
# (v1.10.3 and v1.7.3; look for newer ones). On kind their images must be in this machine's Docker.
# Checks: the documented OCIRepository, untouched, finds the newest published chart; the documented
# pair installs Houndarr, which works through its Ingress; once the next version is in the registry,
# the range takes it, Flux upgrades and the data is there; a 2.0.0 in the same registry is never
# taken (control: a wider range takes it). Control for the install: RV_CONTROL_TAG's chart is
# refused, since Flux ends a chart's version with "+<digest>" and that chart puts it into a label.
# The first version is the previous release's published chart, or this release's own while the
# previous release is that control. Only the registry's address (with insecure: true), the namespace,
# the host name, the ingress class and the pod network are replaced.
# Last line: k8s-flux: PASS|FAIL|NOT RUN. Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN.

# shellcheck disable=SC2015,SC2329
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-k8s}" || exit 1
. "$here/k8s-lib.sh" || exit 1

cluster="${1:-}"
[ -n "$cluster" ] || { echo "usage: bash k8s-flux.sh CLUSTER" >&2; exit 2; }
k8s_use "$cluster" || exit 1
if [ "${K8S_INNER:-}" != 1 ]; then
  k8s_part k8s-flux "$cluster" flux
  exit
fi
work="$RV_ART/logs/k8s-$cluster/flux"
mkdir -p "$work"
ns=rv-flux
host=flux.example.com
section='Flux HelmRelease (OCI)'
repo="flux-$(date -u +%H%M%S)" # an earlier run on this cluster left its next version in its own
old="${RV_PREV_TAG#v}"
source_version="${RV_FLUX_SOURCE:-v1.10.3}"
helm_version="${RV_FLUX_HELM:-v1.7.3}"

fetch() {  # fetch CONTROLLER VERSION: its two release manifests, checked against the release's checksums
  local file url="https://github.com/fluxcd/$1/releases/download/$2"
  for file in "$1.crds.yaml" "$1.deployment.yaml" "$1_${2#v}_checksums.txt"; do
    curl -fsSL --retry 3 -o "$work/$file" "$url/$file" || return 1
  done
  "$PY" -c '
import hashlib, pathlib, sys

folder, sums = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]).read_text()
want = dict(reversed(line.split()) for line in sums.splitlines())
sys.exit(any(hashlib.sha256((folder / name).read_bytes()).hexdigest() != want[name] for name in sys.argv[3:]))' \
    "$work" "$work/$1_${2#v}_checksums.txt" "$1.crds.yaml" "$1.deployment.yaml"
}

controller() {  # controller CONTROLLER VERSION: CRDs and Deployment
  kubectl apply --server-side -f "$work/$1.crds.yaml" > /dev/null \
    && swap "image: fluxcd/$1:$2" "image: ghcr.io/fluxcd/$1:$2" \
      < "$work/$1.deployment.yaml" | kubectl apply -n flux-system -f - > /dev/null
}

started() {  # started CONTROLLER: its Deployment is up; NOT RUN when the cluster can't get its image
  kubectl rollout status "deploy/$1" -n flux-system --timeout=90s > /dev/null 2>&1 && return 0
  if kubectl get pods -n flux-system -l "app=$1" -o json \
    | jq -e '[.items[].status.containerStatuses[]?.state.waiting.reason] | map(select(test("ImagePull"))) | first' > /dev/null; then
    not_run k8s-flux "the image of $1 is not local, so a pull needs the user's yes"
  fi
  return 1
}

field() { kubectl get "$1" -n "$2" -o json 2> /dev/null | jq -r "$3"; }  # field KIND/NAME NS JQ_FILTER

wait_field() {  # wait_field SECONDS WANTED_PREFIX KIND/NAME NS JQ_FILTER: wait until the field starts so; prints it
  local got="" end=$(($(date +%s) + $1))
  while [ "$(date +%s)" -lt "$end" ]; do
    got="$(field "$3" "$4" "$5")"
    case "$got" in "$2"*) break ;; esac
    sleep 2
  done
  echo "$got"
}

starts() { case "$2" in "$3"*) ok "$1" "$2" ;; *) bad "$1" "${2:-nothing} (want $3...)" ;; esac; }  # starts NAME GOT PREFIX

READY='.status.conditions[]? | select(.type == "Ready") | "\(.status) \(.message)"'
RELEASE='(.status.conditions[]? | select(.type == "Ready") | .status) + " " + (.status.history[0].chartVersion // "")'

echo "== flux on $cluster at $(rv_now), source-controller $source_version, helm-controller $helm_version, scripts $(scripts_sum)"
if kubectl get crd helmreleases.helm.toolkit.fluxcd.io > /dev/null 2>&1; then
  kubectl delete helmrelease,ocirepository --all -A --timeout=60s > /dev/null 2>&1
fi
fresh_ns "$ns"
fetch source-controller "$source_version" && fetch helm-controller "$helm_version" || { bad "the Flux release manifests"; finish k8s-flux; }
kubectl create namespace flux-system --dry-run=client -o yaml | kubectl apply -f - > /dev/null
# flux install gives the controllers these rights through accounts of their own; this cluster is thrown away.
kubectl create clusterrolebinding rv-flux --clusterrole=cluster-admin --serviceaccount=flux-system:default --dry-run=client -o yaml | kubectl apply -f - > /dev/null
controller source-controller "$source_version" && controller helm-controller "$helm_version" \
  && started source-controller && started helm-controller && ok "both controllers run" || { bad "both controllers run"; finish k8s-flux; }

block "$HELM_DOC" "$section" yaml > "$work/page.yaml" || { bad "the Flux example from the page"; finish k8s-flux; }
yq 'select(.kind == "OCIRepository")' "$work/page.yaml" | kubectl apply -f - > /dev/null || bad "the documented OCIRepository applies"
starts "the documented source finds the newest published chart" \
  "$(wait_field 60 "$old@" ocirepository/houndarr flux-system '.status.artifact.revision // empty')" "$old@sha256:"
kubectl delete ocirepository houndarr -n flux-system --timeout=30s > /dev/null

# The version the install starts from, and the one Flux upgrades to.
if [ "$RV_PREV_TAG" = "$RV_CONTROL_TAG" ]; then first="$RV_TARGET_VERSION" next="$(next_patch "$RV_TARGET_VERSION")"; else first="$old" next="$RV_TARGET_VERSION"; fi
refused="${RV_CONTROL_TAG#v}"
echo "helm pull oci://ghcr.io/av1155/charts/houndarr --version $old -d '$K8S_DIR/charts'" > "$work/pull.sh"
mkdir -p "$work/control" && git -C "$RV_WT" archive "$RV_CONTROL_TAG" charts/houndarr | tar -xf - -C "$work/control"
[ "$first" != "$old" ] || run_doc "$work/pull.sh" || bad "the published chart $old"
[ "$next" = "$RV_TARGET_VERSION" ] || chart_package "$next" || bad "chart $next"
chart_package 2.0.0 && chart_push "$K8S_DIR/charts/houndarr-$first.tgz" "$repo" && chart_push "$K8S_DIR/charts/houndarr-2.0.0.tgz" "$repo" \
  && chart_package "$refused" "$work/control/charts/houndarr" && chart_push "$K8S_DIR/charts/houndarr-$refused.tgz" control \
  && ok "charts $first and 2.0.0 are in the registry" || { bad "charts $first and 2.0.0 are in the registry"; finish k8s-flux; }

pair() {  # pair NS NAME REPOSITORY HOST: the documented pair against the cluster's registry
  swap 'url: oci://ghcr.io/av1155/charts/houndarr' "url: oci://$K8S_POD_REG/$3/houndarr"$'\n  insecure: true' \
    $'kind: HelmRelease\nmetadata:\n  name: houndarr\n  namespace: houndarr' $'kind: HelmRelease\nmetadata:\n  name: houndarr\n  namespace: '"$1" \
    $'  name: houndarr\n  namespace: flux-system' "  name: $2"$'\n  namespace: flux-system' \
    $'    name: houndarr\n    namespace: flux-system' "    name: $2"$'\n    namespace: flux-system' \
    'className: nginx' 'className: traefik' houndarr.example.com "$4" 10.244.0.0/16 "$K8S_POD_CIDR" < "$work/page.yaml"
}
settled() {  # settled NS: Ready turns False at once when the install fails and True when the pod is ready
  local i=0 state=""
  while [ "$i" -lt 150 ]; do
    state="$(field helmrelease/houndarr "$1" "$READY")"
    case "$state" in True* | False*) break ;; esac
    sleep 2
    i=$((i + 2))
  done
  printf '%s' "${state:-no answer}" | tr '\n' ' ' | cut -c1-420
}

fresh_ns "$ns-old"
for one in "$ns houndarr $repo $host" "$ns-old houndarr-old control old-$host"; do
  # shellcheck disable=SC2086
  set -- $one
  pair "$@" > "$work/$2.yaml" || { bad "the Flux example from the page"; finish k8s-flux; }
  kubectl create namespace "$1" > /dev/null
  tls_secret "$1" || bad "houndarr-tls"
  kubectl apply -f "$work/$2.yaml" > /dev/null || { bad "the documented pair applies"; finish k8s-flux; }
done
starts "the range takes $first and leaves 2.0.0" \
  "$(wait_field 60 "$first@" ocirepository/houndarr flux-system '.status.artifact.revision // empty')" "$first@sha256:"
starts "the documented HelmRelease installs" "$(settled "$ns")" "True "
state="$(settled "$ns-old")"
judge "control: $RV_CONTROL_TAG's chart is refused for its label" "$(case "$state" in False*label*) echo OK ;; *) echo NO ;; esac)" "$state"
kubectl delete helmrelease houndarr -n "$ns-old" --timeout=60s > /dev/null
starts "Houndarr $first is installed by Flux" "$(wait_field 150 "True $first" helmrelease/houndarr "$ns" "$RELEASE")" "True $first"
if [ "${fails:-0}" != 0 ]; then kubectl logs -n flux-system deploy/helm-controller --tail=20 > "$work/helm-controller.log" 2>&1; fi
ready "its pod is ready" "$ns" 30 && wait_ingress "$host" || { bad "the ingress serves https://$host"; finish k8s-flux; }
e2e "first use through the example's Ingress" "https://$host" --phase first --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies

chart_push "$K8S_DIR/charts/houndarr-$next.tgz" "$repo" || bad "chart $next is in the registry"
t0="$(date +%s)"
kubectl annotate --field-manager=flux-client-side-apply --overwrite ocirepository/houndarr -n flux-system "reconcile.fluxcd.io/requestedAt=$t0" > /dev/null
starts "the range takes the next version" \
  "$(wait_field 60 "$next@" ocirepository/houndarr flux-system '.status.artifact.revision // empty')" "$next@sha256:"
starts "Flux upgrades to it" "$(wait_field 150 "True $next" helmrelease/houndarr "$ns" "$RELEASE")" "True $next"
note "from the look at the registry to a ready upgrade: $(($(date +%s) - t0)) s; by itself Flux looks every 12 h, the example's interval"
ready "the upgraded pod is ready" "$ns" 30
same "it runs" "$(pod "$ns" '.spec.containers[0].image')" "$CHART_IMAGE:v$next"
wait_ingress "$host" || bad "the ingress after the upgrade"
e2e "the data is there after the upgrade" "https://$host" --phase again --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies

yq 'select(.kind == "OCIRepository")' "$work/houndarr.yaml" | swap '<2.0.0' '<3.0.0' $'  name: houndarr\n' $'  name: houndarr-wide\n' | kubectl apply -f - > /dev/null
starts "control: a wider range takes 2.0.0" \
  "$(wait_field 60 2.0.0@ ocirepository/houndarr-wide flux-system '.status.artifact.revision // empty')" 2.0.0@sha256:
finish k8s-flux
