#!/usr/bin/env bash
# Full tier, install-k8s: the Helm page's commands, run as the page has them.
# Usage: bash k8s-helm.sh CLUSTER PART|all    CLUSTER is kind or k3s, up through k8s-cluster.sh
#   old             the control: RV_CONTROL_TAG's chart never turns ready on another service.port or
#                   HOUNDARR_PORT and is refused by a restricted namespace
#   values          the values table against the chart, offline (k8s-values.py)
#   default         the first install command, first use through the command the chart's notes print
#   default-oldest  the same with the oldest Helm the page allows (alpine/helm:X.Y.0, kind only)
#   nonroot         securityMode=nonroot in a namespace that enforces restricted
#   tls             the command with Ingress and TLS, then the Kubernetes page's NetworkPolicy with
#                   the label it names for Helm
#   subpath         that command with env.urlBase; a base Houndarr serves itself must be refused
#   proxy           that command with proxy sign-in; without a trusted proxy the pod must stop
#   port            service.port alone, and the HOUNDARR_PORT example of values.yaml alone
#   upgrade         the first install command as printed, from the public registry, with values of its
#                   own; the backup the page asks for; its upgrade command to this release: values,
#                   data and owner stay; a new default arrives; the restore
#   upgrade-oldest  the same with the oldest Helm the page allows (kind only)
#   switch          an install of 1001 to securityMode=nonroot by the Kubernetes page's steps, with
#                   helm upgrade in place of the last one; the upgrade alone is the control
#   switch-oldest   the same with the oldest Helm the page allows (kind only)
# The chart is this worktree's, packaged as chart.yml does it at RV_TARGET_VERSION and served by the
# cluster's own registry. Replaced are the chart's address (with --plain-http), the namespace, host
# names and the pod network, each with a check that the page still has the text. The upgrade parts
# take the published chart (3 kB). `all` runs every part, K8S_JOBS (4) at a time. Output:
# $RV_ART/logs/k8s-helm-<cluster>-<part>.txt. Last line: k8s-helm-PART: PASS|FAIL|NOT RUN (all:
# k8s-helm-CLUSTER). Exit: 0 PASS, 1 FAIL, 2 usage, 3 NOT RUN.

# shellcheck disable=SC2015,SC2329
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-k8s}" || exit 1
. "$here/k8s-lib.sh" || exit 1

cluster="${1:-}"
part="${2:-}"
PARTS="old values default default-oldest nonroot tls subpath proxy port upgrade upgrade-oldest switch switch-oldest"
case " $PARTS all " in *" ${part:-none} "*) ;; *) echo "usage: bash k8s-helm.sh CLUSTER all|${PARTS// /|}" >&2; exit 2 ;; esac
k8s_use "$cluster" || exit 1
if [ "$part" = all ]; then
  # shellcheck disable=SC2086
  k8s_all k8s-helm "$cluster" "" $PARTS
  exit
fi
if [ "${K8S_INNER:-}" != 1 ]; then
  k8s_part k8s-helm "$cluster" "$part"
  exit
fi
work="$RV_ART/logs/k8s-$cluster/helm-$part"
mkdir -p "$work"
trap leave EXIT
CHART="oci://ghcr.io/av1155/charts/houndarr"
REG="$K8S_REG"

oldest() {  # oldest: put the oldest Helm the page allows on PATH, inside the node's network
  local version
  version="$(sed -n 's/^- Helm \([0-9][0-9.]*\) or later.*/\1/p' "$HELM_DOC")"
  [ -n "$version" ] || { bad "the page names the oldest Helm"; return 1; }
  [ "$K8S_KIND" = kind ] || not_run "k8s-helm-$part" "Helm $version runs in a container beside the node, which only kind has"
  helm_shim "$version.0" "$K8S_NODE" || not_run "k8s-helm-$part" "alpine/helm:$version.0 is not local, so a pull needs the user's yes"
  REG="$K8S_POD_REG"
}

command_of() {  # command_of HEADING N NS [OLD NEW...]: a documented helm command against the cluster's registry
  block "$HELM_DOC" "$1" bash "$2" \
    | swap "$CHART" "oci://$REG/charts/houndarr --plain-http" '--namespace houndarr' "--namespace $3" "${@:4}"
}

with_flags() { printf '%s \\\n  %s\n' "$(cat)" "$1"; }  # with_flags FLAGS: append FLAGS to the command on stdin

helm_do() {  # helm_do NAME FILE: run a helm command file
  if run_doc "$2"; then ok "$1" "$(sed 's/ *\\$//' "$2" | tr -s '\n ' ' ' | cut -c1-200)"; return 0; fi
  bad "$1" "exit code not 0"
  sed 's/^/      /' "$2.txt" | tail -5
  return 1
}

make_ns() {  # make_ns NS: the page's prerequisite, kubectl create namespace houndarr
  fresh_ns "$1"
  # shellcheck disable=SC2016
  sed -n 's/^- A namespace: `\(.*\)`$/\1/p' "$HELM_DOC" | swap 'create namespace houndarr' "create namespace $1" > "$work/namespace.sh" \
    && bash "$work/namespace.sh" > /dev/null || { bad "the page's command that makes the namespace"; return 1; }
}

notes_forward() {  # notes_forward NS: the port-forward command the chart's notes print, on a free local port
  helm get notes houndarr -n "$1" > "$work/notes.txt" 2>&1 || return 1
  sed -n '/kubectl port-forward/,/[^\\]$/p' "$work/notes.txt" | sed -E 's/ [0-9]+:([0-9]+)$/ :\1/' > "$work/notes-forward.sh"
  forward "$work/notes-forward.sh"
}

e2e_notes() {  # e2e_notes NAME NS PHASE
  if ! notes_forward "$2"; then bad "$1" "the command in the chart's notes did not start"; return 1; fi
  e2e "$1" "http://127.0.0.1:$FPORT" --phase "$3"
  unforward_app
}

unforward_app() { kill "${FPIDS##* }" 2> /dev/null; FPIDS="${FPIDS% *}"; }  # stop only the newest port-forward

default() {
  local ns="rv-$part"
  fresh_ns "$ns"
  command_of 'Installing with Helm' 1 "$ns" > "$work/install.sh" || { bad "the install command from the page"; return 1; }
  helm_do "the documented install" "$work/install.sh" && ready "the pod turns ready" "$ns" || return 1
  same "it runs the image under test" "$(code_of "$ns")" "$(code_of "$RV_IMAGE")"
  same "under the name the chart asks for" "$(pod "$ns" '.spec.containers[0].image')" "$CHART_IMAGE:v$RV_TARGET_VERSION"
  e2e_notes "first use through the command in the notes" "$ns" first
  owners "file owners" "$ns" 1000 1000
  clean_log "$ns"
  stop_clean "$ns"
  ready "ready again" "$ns" 140 1 && new_pod "$ns" || return 1
  e2e_notes "the data is there after a new pod" "$ns" again
}

nonroot() {
  local ns=rv-helm-nonroot
  fresh_ns "$ns" restricted
  command_of 'Common overrides' 1 "$ns" > "$work/install.sh" || { bad "the non-root command from the page"; return 1; }
  helm_do "the documented non-root install in a restricted namespace" "$work/install.sh" && ready "the pod turns ready" "$ns" || return 1
  e2e_notes "first use" "$ns" first
  owners "file owners" "$ns" 1000 1000
  new_pod "$ns" && e2e_notes "the data is there after a new pod" "$ns" again
  owners "file owners, second pod" "$ns" 1000 1000
}

old() {
  local ns extra="--set 'extraEnv[0].name=HOUNDARR_PORT' --set-string 'extraEnv[0].value=9000'" folder="$work/chart-old" got version="${RV_CONTROL_TAG#v}" verdict
  mkdir -p "$folder"
  git -C "$RV_WT" archive "$RV_CONTROL_TAG" charts/houndarr | tar -xf - -C "$folder" && chart_package "$version" "$folder/charts/houndarr" \
    && chart_push "$K8S_DIR/charts/houndarr-$version.tgz" charts || { bad "$RV_CONTROL_TAG's chart"; return 1; }
  fresh_ns rv-old-restricted restricted
  for ns in service env restricted; do
    [ "$ns" = restricted ] || fresh_ns "rv-old-$ns"
    command_of 'Installing with Helm' 1 "rv-old-$ns" | with_flags "--version $version" | case "$ns" in
      service) with_flags '--set service.port=80' ;;
      env) with_flags "$extra" ;;
      *) with_flags '--set securityMode=nonroot' ;;
    esac > "$work/$ns.sh"
    helm_do "chart $version, $ns" "$work/$ns.sh"
  done
  admission rv-old-restricted
  judge "control: the restricted level refuses it" "$(case "$verdict" in *seccompProfile*) echo OK ;; *) echo NO ;; esac)" "$(printf '%s' "$verdict" | cut -c1-200)"
  sleep 45
  for ns in service env; do
    got="$(pod "rv-old-$ns" '.status.containerStatuses[0].ready')"
    judge "control: with its $ns port changed it never turns ready" "$([ "$got" = false ] && echo OK || echo NO)" \
      "ready $got, $(kubectl get events -n "rv-old-$ns" -o json | jq -r '[.items[] | select(.type == "Warning") | .message] | last // "no event"' | cut -c1-140)"
  done
}

ingress_command() {  # ingress_command NS HOST: the page's command with Ingress and TLS
  command_of 'Common overrides' 2 "$1" houndarr.example.com "$2" 10.244.0.0/16 "$K8S_POD_CIDR"
}

tls() {
  local ns=rv-helm-tls host=helm-tls.example.com
  make_ns "$ns" && tls_secret "$ns" || return 1
  ingress_command "$ns" "$host" > "$work/install.sh" || { bad "the Ingress command from the page"; return 1; }
  helm_do "the documented install with Ingress and TLS" "$work/install.sh" && ready "the pod turns ready" "$ns" || return 1
  helm get notes houndarr -n "$ns" > "$work/notes.txt" 2>&1
  same "the notes name the address" "$(sed -n 's/^  \(https*:.*\)$/\1/p' "$work/notes.txt" | tail -1)" "https://$host/"
  wait_ingress "$host" || { bad "the ingress serves https://$host"; return 1; }
  e2e "first use through the Ingress" "https://$host" --phase first --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies
  same "control: a pod that is no proxy gets in" "$(stranger curl -s -m 5 -o /dev/null -w '%{http_code}' "http://houndarr-web.$ns:8877/api/health")" 200
  policy "$ns" | swap 'app: houndarr # with Helm: ' '' > "$work/policy.yaml" && kubectl apply -f "$work/policy.yaml" > /dev/null || { bad "the NetworkPolicy with the label for Helm"; return 1; }
  sleep 5
  same "with the page's NetworkPolicy it doesn't" "$(stranger curl -s -m 5 -o /dev/null -w '%{http_code}' "http://houndarr-web.$ns:8877/api/health")" 000
  same "the ingress does" "$(through_ingress "$host" /api/health)" "200 "
}

subpath() {
  local ns=rv-helm-subpath host=helm-apps.example.com base=/houndarr
  make_ns "$ns" && tls_secret "$ns" || return 1
  ingress_command "$ns" "$host" > "$work/plain.sh" || { bad "the Ingress command from the page"; return 1; }
  with_flags "--set env.urlBase=$base" < "$work/plain.sh" > "$work/install.sh"
  with_flags "--set env.urlBase=/settings" < "$work/plain.sh" > "$work/reserved.sh"
  if run_doc "$work/reserved.sh"; then
    bad "control: a base Houndarr serves itself is refused" "the install went through"
    helm uninstall houndarr -n "$ns" > /dev/null
  else
    judge "control: a base Houndarr serves itself is refused" \
      "$(grep -q 'which Houndarr already serves' "$work/reserved.sh.txt" && echo OK || echo NO)" \
      "$(tail -1 "$work/reserved.sh.txt" | cut -c1-200)"
  fi
  helm_do "the install with env.urlBase" "$work/install.sh" && ready "the probes pass without the prefix" "$ns" || return 1
  wait_ingress "$host" "$base" || { bad "the ingress serves https://$host$base"; return 1; }
  same "the bare prefix leads to setup" "$(through_ingress "$host" "$base")" "302 $base/setup"
  same "control: the root of the host is not Houndarr's" "$(through_ingress "$host" / | cut -c1-3)" 404
  e2e "first use under the sub-path" "https://$host$base" --phase first --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" --secure-cookies
}

proxy() {
  local ns=rv-helm-proxy open=rv-helm-proxy-open host=helm-proxy.example.com
  make_ns "$ns" && tls_secret "$ns" || return 1
  ingress_command "$ns" "$host" | with_flags '--set env.authMode=proxy --set env.authProxyHeader=Remote-User' \
    > "$work/install.sh" || { bad "the Ingress command from the page"; return 1; }
  helm_do "the install with proxy sign-in" "$work/install.sh" && ready "the pod turns ready" "$ns" || return 1
  wait_ingress "$host" || { bad "the ingress serves https://$host"; return 1; }
  same "without the header nobody is signed in" "$(through_ingress "$host" / | cut -c1-3)" 401
  e2e "first use with the header" "https://$host" --phase first --ca "$K8S_DIR/ca.crt" --connect "$K8S_INGRESS" \
    --proxy-auth rv-visitor --header 'Remote-User: rv-visitor'
  notes_forward "$ns" && same "control: the header from an address outside the list" \
    "$(curl -s -o /dev/null -w '%{http_code}' -H 'Remote-User: rv-visitor' "http://127.0.0.1:$FPORT/")" 403 || bad "the command in the notes"
  note "every pod is inside $K8S_POD_CIDR, so another pod that sends the header to the Service gets" \
    "$(stranger curl -s -o /dev/null -w '%{http_code}' -H 'Remote-User: rv-visitor' "http://houndarr-web.$ns:8877/")"

  make_ns "$open" || return 1
  command_of 'Installing with Helm' 1 "$open" | with_flags '--set env.authMode=proxy --set env.authProxyHeader=Remote-User' > "$work/open.sh"
  helm_do "the same without a trusted proxy installs" "$work/open.sh"
  refused "control: that pod stops and says why" "$open" 'HOUNDARR_TRUSTED_PROXIES is required'
}

port() {
  local ns extra=""
  extra="--set 'extraEnv[0].name=HOUNDARR_PORT' --set-string 'extraEnv[0].value=9000'"
  grep -q '^#   - name: HOUNDARR_PORT$' "$RV_WT/charts/houndarr/values.yaml" && grep -q '^#     value: "9000"$' "$RV_WT/charts/houndarr/values.yaml" \
    || bad "values.yaml still shows HOUNDARR_PORT=9000 as its extraEnv example"
  for ns in service env; do
    make_ns "rv-port-$ns" || return 1
    command_of 'Installing with Helm' 1 "rv-port-$ns" > "$work/plain.sh" || { bad "the install command from the page"; return 1; }
    if [ "$ns" = service ]; then with_flags '--set service.port=80'; else with_flags "$extra"; fi < "$work/plain.sh" > "$work/$ns.sh"
    helm_do "install, $ns" "$work/$ns.sh"
  done
  for ns in service env; do
    ready "with the $ns port alone changed" "rv-port-$ns" && e2e_notes "first use, $ns" "rv-port-$ns" first
  done
  same "the Service answers on 80" "$(stranger curl -s -m 5 http://houndarr-web.rv-port-service/api/health)" '{"status":"ok"}'
  same "Houndarr listens on 9000" "$(kubectl exec -n rv-port-env houndarr-0 -- curl -s -m 5 http://localhost:9000/api/health)" '{"status":"ok"}'
}

upgrade() {
  local ns="rv-$part" t0 values mine more
  mine="--set timezone=Europe/Rome --set env.logRetentionDays=60 --set puid=1001 --set pgid=1001"
  fresh_ns "$ns"
  block "$HELM_DOC" 'Installing with Helm' bash 1 | swap '--namespace houndarr' "--namespace $ns" \
    | with_flags "$mine" > "$work/install.sh" || { bad "the install command from the page"; return 1; }
  command_of Upgrading 1 "$ns" '<new-version>' "$RV_TARGET_VERSION" > "$work/upgrade.sh" || { bad "the upgrade command from the page"; return 1; }
  helm_do "the install as printed, with values of its own" "$work/install.sh" && ready "the pod turns ready" "$ns" || return 1
  same "it is the newest published release" "$(pod "$ns" '.spec.containers[0].image')" "$CHART_IMAGE:$RV_PREV_TAG"
  e2e_notes "first use on $RV_PREV_TAG" "$ns" first
  owners "file owners" "$ns" 1001 1001
  page_backup "$ns" puid || return 1
  values="$(helm get values houndarr -n "$ns" -o json)"
  t0="$(date +%s)"
  helm_do "the documented upgrade" "$work/upgrade.sh" && ready "the upgraded pod turns ready" "$ns" || return 1
  note "from the command to a ready pod: $(($(date +%s) - t0)) s"
  same "it runs the image under test" "$(code_of "$ns")" "$(code_of "$RV_IMAGE")"
  same "the release is" "$(helm list -n "$ns" -o json | jq -r '.[0] | "\(.chart) \(.app_version) revision \(.revision) \(.status)"')" \
    "houndarr-$RV_TARGET_VERSION v$RV_TARGET_VERSION revision 2 deployed"
  same "the values set at install are kept" "$(helm get values houndarr -n "$ns" -o json)" "$values"
  same "and reach the pod" "$(pod "$ns" '[.spec.containers[0].env[]
    | select(.name == "TZ" or .name == "PUID" or .name == "HOUNDARR_LOG_RETENTION_DAYS") | .value] | sort | join(" ")')" \
    "1001 60 Europe/Rome"
  e2e_notes "the data is there after the upgrade" "$ns" again
  owners "file owners" "$ns" 1001 1001
  clean_log "$ns"

  # A next chart with one more default: the page says its option picks it up and --reuse-values doesn't.
  # The other parts install the newest chart of `charts`, so this one goes to a repository of its own.
  more="$(next_patch "$RV_TARGET_VERSION")"
  mkdir -p "$work/next" && cp -R "$RV_WT/charts/houndarr" "$work/next/" && echo 'rvProbe: added' >> "$work/next/houndarr/values.yaml"
  chart_package "$more" "$work/next/houndarr" && chart_push "$K8S_DIR/charts/houndarr-$more.tgz" next || { bad "chart $more"; return 1; }
  command_of Upgrading 1 "$ns" '<new-version>' "$more" "$REG/charts/" "$REG/next/" > "$work/next.sh"
  swap --reset-then-reuse-values --reuse-values < "$work/next.sh" > "$work/reuse.sh"
  helm_do "control: the same with --reuse-values" "$work/reuse.sh"
  same "leaves the new default out" "$(helm get values houndarr -n "$ns" -a -o json | jq -r .rvProbe)" null
  helm_do "the documented upgrade to that chart" "$work/next.sh"
  same "picks it up and keeps the own values" "$(helm get values houndarr -n "$ns" -a -o json | jq -r '"\(.rvProbe) \(.timezone) \(.puid)"')" "added Europe/Rome 1001"
  ready "its pod turns ready" "$ns" && page_restore "$ns" || return 1
  e2e_notes "the data is there after the page's restore" "$ns" again
}

as_1001() {  # as_1001 NS: an install of 1001 in use; the page's upgrade to non-root mode goes to upgrade.sh
  fresh_ns "$1"
  command_of 'Installing with Helm' 1 "$1" | with_flags '--set puid=1001 --set pgid=1001' > "$work/install.sh" \
    && command_of Upgrading 1 "$1" '<new-version>' "$RV_TARGET_VERSION" | with_flags '--set securityMode=nonroot' > "$work/upgrade.sh" \
    || { bad "the commands from the page"; return 1; }
  helm_do "the install as 1001" "$work/install.sh" && ready "the pod turns ready" "$1" || return 1
  e2e_notes "first use as 1001" "$1" first
  owners "file owners before" "$1" 1001 1001
}

switch() {
  local ns="rv-$part"
  # shellcheck disable=SC2016
  grep -qF 'with `helm upgrade` in place of the last one' "$HELM_DOC" || bad "the page still says where helm upgrade goes"
  as_1001 "$ns" || return 1
  { echo 'set -e' && block "$K8S_DOC" "$NONROOT" bash | swap ' -n houndarr ' " -n $ns " 'kubectl apply -f houndarr.yaml' "$(cat "$work/upgrade.sh")"; } \
    > "$work/switch.sh" || { bad "the steps from the Kubernetes page"; return 1; }
  helm_do "the page's steps, then helm upgrade" "$work/switch.sh" && ready "the non-root pod turns ready" "$ns" || return 1
  e2e_notes "the data is there after the switch" "$ns" again
  owners "file owners after" "$ns" 1000 1000
  new_pod "$ns" && e2e_notes "the data is there after a new pod" "$ns" again
  owners "file owners, second pod" "$ns" 1000 1000
  clean_log "$ns"
  echo "      the upgrade without the steps:"
  as_1001 "$ns-alone" || return 1
  helm_do "helm upgrade alone" "$work/upgrade.sh" && ready "its pod turns ready" "$ns-alone" || return 1
  same "control: the master key still belongs to 1001, and the group can read it" \
    "$(kubectl exec -n "$ns-alone" houndarr-0 -- stat -c '%u:%g %a' /data/houndarr.masterkey)" "1001:1000 660"
}

if [ "$part" = values ]; then
  yq -o=json "$RV_WT/charts/houndarr/values.yaml" > "$work/values.json"
  "$PY" "$RV_BIN/k8s-values.py" "$HELM_DOC" "$RV_WT/charts/houndarr" "$work/values.json" || bad "the values table and the chart agree"
  finish k8s-helm-values
fi
case "$part" in *-oldest) oldest || finish "k8s-helm-$part" ;; esac
echo "== helm $part on $cluster at $(rv_now), Helm $(helm version --short 2> /dev/null), scripts $(scripts_sum)"
"${part%-oldest}"
finish "k8s-helm-$part"
