#!/usr/bin/env bash
# Full tier, install-k8s: the clusters its parts run on, each with its own kubeconfig file under
# the run's tmp/, never ~/.kube/config.
# Usage: bash k8s-cluster.sh up|down|status kind|k3s
#   kind  a cluster in this machine's Docker, named $(rv_n k8s), on a network of its own; the node
#         image kind itself wants, the API on port offset 28, HTTPS of the ingress controller on 29.
#         Its node asks only the run's registry, so nothing is pulled from outside
#   k3s   a real node on another machine: RV_K8S_SSH in run.env holds the ssh command that reaches
#         it, such as `ssh -o BatchMode=yes user@host`. A throwaway Linux machine with systemd,
#         curl and sudo without a password. k3s comes from its release binary, checked against the
#         release's checksum file; RV_K3S_VERSION (default: its stable channel). One ssh tunnel
#         carries HTTPS (offset 30), the API (31) and the registry (a free port). RV_IMAGE,
#         RV_PREV_IMAGE and RV_CONTROL_IMAGE, built or pulled for that machine's processor, must be
#         in its Docker. down removes all of k3s again
# Optional run.env keys: RV_FLUX_SOURCE and RV_FLUX_HELM, the Flux controllers' versions, and
# RV_K8S_PULL=yes, the user's yes to what k3s and its node download (kind pulls nothing).
# up also puts in: a registry container beside the node, which answers for ghcr.io and docker.io and
# holds the Houndarr images under the pages' names; Traefik as the ingress controller (kind; k3s
# brings its own); the namespace rv-base with a mock *arr, a large mock and a stranger pod; two
# visitor containers outside the cluster; a certificate authority with a *.example.com certificate;
# and the chart, packaged as chart.yml does it at RV_TARGET_VERSION, pushed to that registry.
# Last line: k8s-cluster: PASS|FAIL|NOT RUN. Exit: 0, 1, 3 NOT RUN (an image, a yes or the
# k3s machine is missing), 2 usage.

# shellcheck disable=SC2015,SC2329
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
. "$here/rv.sh" "${RV_AGENT_ID:-k8s}" || exit 1
. "$here/k8s-lib.sh" || exit 1

action="${1:-}"
cluster="${2:-}"
case "$action:$cluster" in up:kind | up:k3s | down:kind | down:k3s | status:kind | status:k3s) ;;
  *) echo "usage: bash k8s-cluster.sh up|down|status kind|k3s" >&2; exit 2 ;;
esac
K8S_DIR="$RV_TMP/k8s-$cluster"
work="$RV_ART/logs/k8s-$cluster/cluster"
name="$(rv_n k8s)"
unit="${RV_PREFIX}k3s"
socket="$RV_TMP/k3s.sock"
flux_images="ghcr.io/fluxcd/source-controller:${RV_FLUX_SOURCE:-v1.10.3} ghcr.io/fluxcd/helm-controller:${RV_FLUX_HELM:-v1.7.3}"
net="$(rv_n k8s-net)"
export K8S_KIND="$cluster"
visitors="$(rv_n k8s)-visitor-"
export KIND_EXPERIMENTAL_DOCKER_NETWORK="$net"

# Stopping k3s leaves its pods, mounts, links and firewall chains behind. Only a k3s this script
# installed is removed (its marker file), and only k3s' own chains, since Docker's sit beside them.
remove_k3s() {
  # shellcheck disable=SC2087
  rsh "bash -s -- '$unit'" << 'REMOTE'
set -eu -o pipefail
unit="$1"
docker rm -f -v "$unit-registry" "$unit-visitor-a" "$unit-visitor-b" > /dev/null 2>&1 || true
[ -e "/var/lib/rancher/$unit" ] || { echo "no k3s of this run was there"; exit 0; }
sudo systemctl stop "$unit" 2> /dev/null || true
sudo systemctl reset-failed "$unit" 2> /dev/null || true
for slice in /sys/fs/cgroup/kubepods.slice /sys/fs/cgroup/kubepods; do
  [ ! -e "$slice/cgroup.kill" ] || echo 1 | sudo tee "$slice/cgroup.kill" > /dev/null
done
sleep 2
mounts() { awk '$2 ~ "^(/run/k3s|/var/lib/kubelet|/run/netns/cni-)" { print $2 }' /proc/self/mounts | sort -r; }
mounts | xargs -r -n 1 sudo umount
sudo find /run/netns -maxdepth 1 -name 'cni-*' -delete 2> /dev/null || true
if [ -e /sys/class/net/cni0 ]; then
  ip -o link show master cni0 | sed -E 's/^[0-9]+: ([^:@]+).*/\1/' | xargs -r -n 1 sudo ip link delete 2> /dev/null || true
fi
for link in cni0 flannel.1; do [ ! -e "/sys/class/net/$link" ] || sudo ip link delete "$link"; done
for tool in iptables ip6tables; do
  sudo "$tool-save" | awk '
    /^\*/ { print; n = 0; next }
    /^:(KUBE|CNI|FLANNEL)-/ { sub(/^:/, ""); chain[n++] = $1; next }
    /^-A (KUBE|CNI|FLANNEL)-/ { next }
    /^-A .* -j (KUBE|CNI|FLANNEL)-/ { sub(/^-A/, "-D"); print; next }
    /^COMMIT/ { for (i = 0; i < n; i++) print "-F " chain[i]; for (i = 0; i < n; i++) print "-X " chain[i]; print }
  ' | sudo "$tool-restore" --noflush
done
[ "$(mounts | wc -l)" = 0 ] || { echo "still mounted:"; mounts; exit 1; }
sudo rm -rf --one-file-system /run/k3s /run/flannel /var/lib/cni /var/lib/kubelet /var/log/pods /var/log/containers \
  /etc/rancher /var/lib/rancher /usr/local/bin/k3s
left="$(ps -eo args | grep -c '[/]var/lib/rancher/k3s/' || true) processes, $(sudo iptables-save | grep -cE 'KUBE-|CNI-|FLANNEL-' || true) firewall lines, \
$(ip -o link show | grep -cE 'cni0|flannel' || true) links, port 6443 x$(ss -Hltn 'sport = :6443' | wc -l)"
echo "left: $left"
[ "$left" = "0 processes, 0 firewall lines, 0 links, port 6443 x0" ]
REMOTE
}

if [ "$action" = status ]; then
  k8s_use "$cluster" || exit 1
  kubectl version
  kubectl get nodes -o wide
  kubectl get pods -A
  exit
fi

if [ "$action" = down ]; then
  if [ "$cluster" = kind ]; then
    kind delete cluster --name "$name" --kubeconfig "$K8S_DIR/kubeconfig" || fails=1
    for i in "$name-registry" "${visitors}a" "${visitors}b"; do docker rm -f -v "$i" > /dev/null 2>&1; done
    docker network rm "$net" > /dev/null || fails=1
  else
    [ -n "${RV_K8S_SSH:-}" ] || not_run k8s-cluster "RV_K8S_SSH is blank in run.env: no machine to take k3s off"
    mkdir -p "$work"
    ssh -S "$socket" -O exit rv-k3s 2> /dev/null
    if remove_k3s > "$work/down.txt" 2>&1; then ok "k3s is off that machine" "$(tail -1 "$work/down.txt")"; else bad "k3s is off that machine" "$(tail -3 "$work/down.txt")"; fi
  fi
  rm -rf "$K8S_DIR"
  finish k8s-cluster
fi

for t in kubectl helm yq jq openssl docker; do
  command -v "$t" > /dev/null || not_run k8s-cluster "$t is missing"
done
[ -n "${RV_TARGET_VERSION:-}" ] || not_run k8s-cluster "RV_TARGET_VERSION is blank in run.env"
mkdir -p "$work"
(umask 077; mkdir -p "$K8S_DIR")
KUBECONFIG="$K8S_DIR/kubeconfig"
export KUBECONFIG
helm_home

port_free() { [ -z "$(lsof -nP -iTCP:"$(rv_port "$1")" -sTCP:LISTEN 2> /dev/null)" ]; }

certificates() {  # certificates: an authority made here and a certificate for *.example.com, strict enough for Python 3.13
  cat > "$K8S_DIR/ca.cnf" << 'CNF'
[req]
distinguished_name = dn
prompt = no
x509_extensions = ca
[dn]
CN = Houndarr release check
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:*.example.com, DNS:example.com
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
CNF
  (
    umask 077
    cd "$K8S_DIR" || exit 1
    openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 30 -config ca.cnf -keyout ca.key -out ca.crt \
      && openssl req -new -newkey rsa:2048 -nodes -sha256 -subj '/CN=houndarr.example.com' -keyout tls.key -out tls.csr \
      && openssl x509 -req -sha256 -days 30 -in tls.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
        -extfile ca.cnf -extensions leaf -out tls.crt
  ) > "$work/certificates.txt" 2>&1
}

traefik() {  # traefik: the ingress controller for kind; rights as in Traefik's own Kubernetes example
  cat << YAML
apiVersion: v1
kind: Namespace
metadata: {name: traefik}
---
apiVersion: v1
kind: ServiceAccount
metadata: {name: traefik, namespace: traefik}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: rv-traefik}
rules:
  - {apiGroups: [""], resources: [services, secrets, nodes], verbs: [get, list, watch]}
  - {apiGroups: [discovery.k8s.io], resources: [endpointslices], verbs: [get, list, watch]}
  - {apiGroups: [networking.k8s.io], resources: [ingresses, ingressclasses], verbs: [get, list, watch]}
  - {apiGroups: [networking.k8s.io], resources: [ingresses/status], verbs: [update]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: rv-traefik}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: rv-traefik}
subjects: [{kind: ServiceAccount, name: traefik, namespace: traefik}]
---
apiVersion: networking.k8s.io/v1
kind: IngressClass
metadata:
  name: traefik
  annotations: {ingressclass.kubernetes.io/is-default-class: "true"}
spec: {controller: traefik.io/ingress-controller}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: traefik, namespace: traefik}
spec:
  selector: {matchLabels: {app: traefik}}
  template:
    metadata: {labels: {app: traefik}}
    spec:
      serviceAccountName: traefik
      containers:
        - name: traefik
          image: ghcr.io/rv/traefik:1
          args:
            - --providers.kubernetesingress=true
            - --entrypoints.websecure.address=:443
            # Traefik takes only the certificate from an Ingress' tls block; the entrypoint turns TLS on.
            - --entrypoints.websecure.http.tls=true
            - --accesslog=true
          ports: [{name: websecure, containerPort: 443}]
          readinessProbe: {tcpSocket: {port: 443}}
---
apiVersion: v1
kind: Service
metadata: {name: traefik, namespace: traefik}
spec:
  type: NodePort
  selector: {app: traefik}
  ports: [{port: 443, targetPort: websecure, nodePort: 30443}]
YAML
}

mock_yaml() {  # mock_yaml NAME ITEMS: the seeded mock *arr from this worktree's tests, on port 9100
  cat << YAML
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: $1, namespace: rv-base}
spec:
  selector: {matchLabels: {app: $1}}
  template:
    metadata: {labels: {app: $1}}
    spec:
      terminationGracePeriodSeconds: 1
      volumes: [{name: src, configMap: {name: mock-src}}]
      containers:
        - name: mock
          image: $CHART_IMAGE:rv-tools
          command: [sh, -c, "mkdir -p /mock && tar -xzf /src/mock.tgz -C /mock && cd /mock && exec python -m tests.mock_arr.server --host 0.0.0.0 --port 9100 --seed 42 --items $2"]
          env: [{name: PYTHONPATH, value: /mock}]
          readinessProbe: {tcpSocket: {port: 9100}}
          volumeMounts: [{name: src, mountPath: /src}]
---
apiVersion: v1
kind: Service
metadata: {name: $1, namespace: rv-base}
spec:
  selector: {app: $1}
  ports: [{port: 9100}]
YAML
}

stranger_yaml() {  # stranger_yaml: a pod that is neither Houndarr nor the ingress controller
  cat << YAML
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: stranger, namespace: rv-base}
spec:
  selector: {matchLabels: {app: stranger}}
  template:
    metadata: {labels: {app: stranger}}
    spec:
      terminationGracePeriodSeconds: 1
      containers: [{name: stranger, image: "$CHART_IMAGE:rv-tools", command: [sleep, infinity]}]
YAML
}

config_map() {  # config_map NAME FILE: FILE under its own name in a ConfigMap of rv-base
  kubectl create configmap "$1" -n rv-base --from-file="$2" --dry-run=client -o yaml | kubectl apply -f - > /dev/null
}

images() {  # images: the Houndarr images under the names the pages and the chart use, and the parts' own
  image_in "$RV_IMAGE" "av1155/houndarr:v$RV_TARGET_VERSION" && image_in "$RV_IMAGE" "av1155/houndarr:v$(next_patch "$RV_TARGET_VERSION")" \
    && image_in "$RV_IMAGE" av1155/houndarr:rv-tools && image_in "$RV_PREV_IMAGE" "av1155/houndarr:$RV_PREV_TAG" \
    && image_in "$RV_CONTROL_IMAGE" "av1155/houndarr:$RV_CONTROL_TAG" && serve "$RV_IMAGE"
}

base() {  # base POD_CIDR: rv-base, the visitors and the packaged chart
  local d cidr
  kubectl create namespace rv-base --dry-run=client -o yaml | kubectl apply -f - > /dev/null || return 1
  COPYFILE_DISABLE=1 tar --no-xattrs --exclude __pycache__ -czf "$K8S_DIR/mock.tgz" -C "$RV_WT" tests/__init__.py tests/mock_arr
  config_map mock-src "$K8S_DIR/mock.tgz" || return 1
  { mock_yaml mock 200; mock_yaml bigmock 3000; stranger_yaml; } | kubectl apply -f - > /dev/null || return 1
  for d in mock bigmock stranger; do
    kubectl rollout status "deploy/$d" -n rv-base --timeout=120s > /dev/null || { bad "rv-base/$d is ready"; return 1; }
  done
  ok "the mocks and the stranger pod are ready"
  cidr="$("$PY" -c 'import ipaddress, sys; print(ipaddress.ip_address(sys.argv[1]) in ipaddress.ip_network(sys.argv[2]))' \
    "$(kubectl get pod -n rv-base -l app=stranger -o jsonpath='{.items[0].status.podIP}')" "$1")"
  same "a pod's address is inside $1" "$cidr" True
  chart_package "$RV_TARGET_VERSION" \
    && chart_push "$K8S_DIR/charts/houndarr-$RV_TARGET_VERSION.tgz" charts \
    && ok "chart $RV_TARGET_VERSION is packaged and pushed" || { bad "chart $RV_TARGET_VERSION is packaged and pushed"; return 1; }
}

write_env() {  # write_env POD_CIDR INGRESS FRONT POD_REGISTRY INGRESS_NS VISITOR NODE
  printf '%s\n' "KUBECONFIG=$KUBECONFIG" "K8S_KIND=$cluster" "K8S_POD_CIDR=$1" "K8S_INGRESS=$2" "K8S_FRONT=$3" "K8S_REG=$K8S_REG" \
    "K8S_POD_REG=$4" "K8S_INGRESS_NS=$5" "K8S_VISITOR=$6" "K8S_NODE=$7" > "$K8S_DIR/env"
}

up_kind() {
  local image node missing="" host others i=0
  command -v kind > /dev/null || not_run k8s-cluster "kind is missing"
  node="$(grep -aoE 'kindest/node:v[0-9.]+@sha256:[0-9a-f]{64}' "$(command -v kind)" | head -1)"
  for image in "$node" "$RV_IMAGE" "$RV_PREV_IMAGE" "$RV_CONTROL_IMAGE" "$RV_TRAEFIK_IMAGE" busybox:latest registry:3; do
    docker image inspect "$image" > /dev/null 2>&1 || missing="$missing $image"
  done
  [ -z "$missing" ] || not_run k8s-cluster "not local, so a pull needs the user's yes:$missing"
  if [ -n "$(docker ps -aq --filter "name=^$name-control-plane\$")" ]; then echo "$name exists; run down first" >&2; exit 1; fi
  # Each cluster takes most of the 128 inotify instances a stock Docker VM has; without one kube-proxy stops.
  others="$(docker ps --filter label=io.x-k8s.kind.cluster --format '{{.Names}}' | tr '\n' ' ')"
  if [ -n "$others" ] && [ "$(docker run --rm --network none busybox:latest cat /proc/sys/fs/inotify/max_user_instances)" -le 128 ]; then
    not_run k8s-cluster "another kind cluster runs here, and Docker has inotify instances for one: $others; wait until it is gone"
  fi
  for image in 28 29; do port_free "$image" || { echo "port $(rv_port "$image") (offset $image) is in use" >&2; exit 1; }; done
  rv_net "$net" && rv_run "$name-registry" --network "$net" -p 127.0.0.1::5000 registry:3 > /dev/null || return 1
  K8S_REG="$(docker port "$name-registry" 5000/tcp | head -1)"
  until curl -fsS -m 2 "http://$K8S_REG/v2/" > /dev/null 2>&1 || [ "$i" -ge 30 ]; do sleep 1; i=$((i + 1)); done
  images && image_in busybox:latest library/busybox:latest && image_in "$RV_TRAEFIK_IMAGE" "rv/traefik:1" || { bad "the images are in the registry"; return 1; }
  for image in $flux_images; do
    if docker image inspect "$image" > /dev/null 2>&1; then image_in "$image" "${image#ghcr.io/}"; else note "$image is not local; the Flux check will be NOT RUN"; fi
  done
  ok "the images are in the registry" "$(curl -s "http://$K8S_REG/v2/av1155/houndarr/tags/list" | jq -r '.tags | join(" ")')"
  cat > "$K8S_DIR/kind.yaml" << YAML
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
networking: {apiServerAddress: "127.0.0.1", apiServerPort: $(rv_port 28), podSubnet: "10.244.0.0/16"}
nodes:
  - role: control-plane
    extraPortMappings: [{containerPort: 30443, hostPort: $(rv_port 29), listenAddress: "127.0.0.1"}]
YAML
  rv_track container "$name-control-plane"
  kind create cluster --name "$name" --image "$node" --config "$K8S_DIR/kind.yaml" --kubeconfig "$KUBECONFIG" --wait 120s \
    > "$work/kind.txt" 2>&1 || { bad "kind cluster"; tail -5 "$work/kind.txt"; return 1; }
  (umask 077; kind get kubeconfig --internal --name "$name" > "$K8S_DIR/node.kubeconfig")
  ok "kind cluster $name" "${node%@*}"
  for host in ghcr.io docker.io; do
    printf 'server = "http://%s"\n[host."http://%s"]\n  capabilities = ["pull", "resolve"]\n' "$name-registry:5000" "$name-registry:5000" \
      | docker exec -i "$name-control-plane" sh -c "mkdir -p /etc/containerd/certs.d/$host && cat > /etc/containerd/certs.d/$host/hosts.toml" || return 1
  done
  kubectl rollout status ds/kube-proxy -n kube-system --timeout=60s > /dev/null \
    || { bad "the cluster's network" "$(kubectl logs -n kube-system ds/kube-proxy --tail=1 2>&1 | cut -c1-200)"; return 1; }
  # Volumes of type local, as k3s makes them: there the kubelet applies fsGroup, on kind's own type it doesn't.
  kubectl annotate storageclass standard defaultVolumeType=local > /dev/null
  certificates || { bad "certificates"; return 1; }
  traefik | kubectl apply -f - > /dev/null && kubectl rollout status deploy/traefik -n traefik --timeout=120s > /dev/null \
    && ok "Traefik is ready" "$RV_TRAEFIK_IMAGE" || { bad "Traefik is ready"; return 1; }
  base 10.244.0.0/16 || return 1
  for i in a b; do rv_run "$visitors$i" --network "$net" --entrypoint sleep "$RV_IMAGE" infinity > /dev/null || return 1; done
  write_env 10.244.0.0/16 "127.0.0.1:$(rv_port 29)" \
    "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name-control-plane"):30443" \
    "$name-registry:5000" traefik "$visitors" "$name-control-plane"
}

up_k3s() {
  local version ip i
  [ -n "${RV_K8S_SSH:-}" ] || not_run k8s-cluster "RV_K8S_SSH is blank in run.env: no machine for k3s"
  [ "${RV_K8S_PULL:-}" = yes ] || not_run k8s-cluster "that machine would download k3s (about 80 MB), its images, \
busybox, registry:3 and the two Flux controllers; set RV_K8S_PULL=yes in run.env after the user's yes"
  rsh "docker image inspect '$RV_IMAGE' '$RV_PREV_IMAGE' '$RV_CONTROL_IMAGE' > /dev/null" \
    || not_run k8s-cluster "$RV_IMAGE, $RV_PREV_IMAGE and $RV_CONTROL_IMAGE must be in that machine's Docker, for its processor"
  for i in 30 31; do port_free "$i" || { echo "port $(rv_port "$i") (offset $i) is in use" >&2; exit 1; }; done
  version="${RV_K3S_VERSION:-$(curl -s -o /dev/null -w '%{redirect_url}' https://update.k3s.io/v1-release/channels/stable)}"
  version="${version##*/}"
  case "$version" in v*+k3s*) ;; *) bad "k3s' stable channel names a version" "${version:-nothing}"; return 1 ;; esac
  rv_track k3s "$unit"
  # shellcheck disable=SC2087
  rsh "bash -s -- '$version' '$unit'" > "$work/k3s.txt" 2>&1 << 'REMOTE' || { bad "k3s $version is installed"; tail -5 "$work/k3s.txt"; return 1; }
set -eu
version="$1" unit="$2"
bridge="$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')"
echo "registry $bridge:5000"
if systemctl is-active -q "$unit"; then echo "$unit already runs"; exit 0; fi
if [ -e /usr/local/bin/k3s ] && ! [ -e "/var/lib/rancher/$unit" ]; then echo "k3s is installed here and is not this run's"; exit 1; fi
case "$(uname -m)" in x86_64) file=k3s sums=amd64 ;; aarch64) file=k3s-arm64 sums=arm64 ;; *) echo "no k3s for $(uname -m)"; exit 1 ;; esac
work="$(mktemp -d)"
cd "$work"
base="https://github.com/k3s-io/k3s/releases/download/$(printf '%s' "$version" | sed 's/+/%2B/')"
curl -fsSL --retry 3 -o "$file" "$base/$file"
curl -fsSL --retry 3 -o sums.txt "$base/sha256sum-$sums.txt"
grep -E "  $file\$" sums.txt | sha256sum -c -
sudo mkdir -p /var/lib/rancher
sudo touch "/var/lib/rancher/$unit"
# The registry answers on this machine only: for Docker on 127.0.0.1, for the pods on Docker's own bridge.
docker run -d --name "$unit-registry" -p 127.0.0.1:5000:5000 -p "$bridge:5000:5000" registry:3 > /dev/null
sudo mkdir -p /etc/rancher/k3s
printf 'mirrors:\n  ghcr.io:\n    endpoint: ["http://127.0.0.1:5000"]\n  docker.io:\n    endpoint: ["http://127.0.0.1:5000"]\n' \
  | sudo tee /etc/rancher/k3s/registries.yaml > /dev/null
sudo install -m 755 "$file" /usr/local/bin/k3s
sudo systemd-run --unit="$unit" --property=Type=notify --property=Delegate=yes --property=LimitNOFILE=1048576 \
  --property=TasksMax=infinity --property=TimeoutStartSec=180 \
  /usr/local/bin/k3s server --write-kubeconfig-mode 600 --cluster-cidr 10.42.0.0/16 --disable metrics-server
REMOTE
  ok "k3s $version runs" "$(grep -E ': OK$|already runs' "$work/k3s.txt" | tail -1)"
  (umask 077; rsh 'sudo cat /etc/rancher/k3s/k3s.yaml' | swap 'https://127.0.0.1:6443' "https://127.0.0.1:$(rv_port 31)" > "$KUBECONFIG") || { bad "kubeconfig"; return 1; }
  K8S_REG="127.0.0.1:$("$PY" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
  ip="$(rsh "ip -4 route get 1.1.1.1" | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
  # shellcheck disable=SC2086
  $RV_K8S_SSH -f -N -M -S "$socket" -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 \
    -L "127.0.0.1:$(rv_port 31):127.0.0.1:6443" -L "127.0.0.1:$(rv_port 30):$ip:443" -L "$K8S_REG:127.0.0.1:5000" > "$work/tunnel.txt" 2>&1 < /dev/null \
    || { bad "ssh tunnel"; tail -3 "$work/tunnel.txt"; return 1; }
  rv_track tunnel "$socket"
  i=0
  until [ -n "$(kubectl get nodes -o name 2> /dev/null)" ] || [ "$i" -ge 60 ]; do sleep 2; i=$((i + 2)); done
  kubectl wait --for=condition=Ready node --all --timeout=90s > /dev/null || { bad "the node is ready"; return 1; }
  ok "the node is ready" "$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.kubeletVersion} {.items[0].status.nodeInfo.osImage} {.items[0].status.nodeInfo.architecture}')"
  judge "the images are in the registry" "$(images && echo OK || echo NO)" "$(curl -s "http://$K8S_REG/v2/av1155/houndarr/tags/list" | jq -r '.tags | join(" ")')"
  certificates || { bad "certificates"; return 1; }
  i=0
  until kubectl get deploy traefik -n kube-system > /dev/null 2>&1 || [ "$i" -ge 150 ]; do sleep 3; i=$((i + 3)); done
  kubectl rollout status deploy/traefik -n kube-system --timeout=120s > /dev/null \
    && ok "Traefik is ready" "$(kubectl get deploy traefik -n kube-system -o jsonpath='{.spec.template.spec.containers[0].image}')" \
    || { bad "Traefik is ready"; return 1; }
  base 10.42.0.0/16 || return 1
  for i in a b; do rsh "docker run -d --name '$unit-visitor-$i' --entrypoint sleep '$RV_IMAGE' infinity" > /dev/null || return 1; done
  write_env 10.42.0.0/16 "127.0.0.1:$(rv_port 30)" "$ip:443" "$(sed -n 's/^registry //p' "$work/k3s.txt" | tail -1)" kube-system "$unit-visitor-" ""
}

"up_$cluster" || [ "$fails" -gt 0 ] || bad "$cluster is up"
kubectl version 2> /dev/null | sed 's/^/NOTE  /'
finish k8s-cluster
