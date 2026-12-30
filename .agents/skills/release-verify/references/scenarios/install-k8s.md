# Kubernetes, Helm and Flux

| Field | Value |
|---|---|
| Id | `install-k8s` |
| Runs | every full run, on a kind cluster on this machine; on k3s as well when `run.env` names a machine for it (`RV_K8S_SSH`) |
| Inputs from other scenarios | none. It needs `RV_IMAGE`, `RV_PREV_IMAGE`, `RV_CONTROL_IMAGE`, `RV_TRAEFIK_IMAGE` and `RV_TARGET_VERSION`, and the images step 1 lists |
| Port offsets | 28 the kind cluster's API, 29 its ingress controller's HTTPS port, 30 the k3s machine's HTTPS port through an ssh tunnel, 31 its API through the same tunnel. The registry and every `kubectl port-forward` take a free port |
| Network and mocks | kind cluster `$(rv_n k8s)` on a network of its own, `$(rv_n k8s-net)`, beside a registry container and two visitor containers. In each cluster the namespace `rv-base` holds the mock *arr with 200 items (`mock`) and with 3000 (`bigmock`), and a `stranger` pod |
| Volumes and fixtures | the clusters' own volumes; no fixture |
| Locks | none |
| Time | about 14.5 minutes on kind at a load of 20 to 50: up 1.5, the manifests 7.5, Helm 4.5, Flux 1 (the manifests and Helm with an estimate for `key` and `switch`). k3s takes about as long (estimate). The longest part, `probes`, takes 150 s |
| Stop conditions | an update, upgrade or restore that loses the instance, its key or the old log rows; a pod that never turns ready on an unchanged documented manifest or command; a Houndarr container that restarts by itself; a stop that ends in another exit code than 0 |
| Bullet rows | bullets about the Kubernetes and Helm pages, the chart (values, probes, labels, notes, Ingress), PUID/PGID and the non-root mode, file ownership in `/data`, trusted proxies and the sign-in limit behind an ingress controller, proxy sign-in, the URL base behind an Ingress, stops and restarts, memory |

The pages are the input: the scripts take every manifest and command from `kubernetes.md` and `helm.md` with `docblock.py` and run them. The node asks the run's own registry for `ghcr.io` and `docker.io`, so the pages' image names, their `latest` and its pull policy work as written, and nothing is pulled from outside on kind.

What the scripts put in, each with a check that the page still has the text: the namespace (parts run side by side), host names, the pod network, the ingress controller's namespace, local ports; for Helm also the chart's address with `--plain-http`, and the values a part is about; for Flux the registry's address with `insecure: true` and the ingress class. A documented command that fails as written is a FAIL, whatever a corrected one does.

Code blocks leave out the prefix `. ~/houndarr-verify/<run>/bin/rv.sh install-k8s || exit 1; export RV_AGENT_ID="$RV_AGENT";`. Each `all` runs longer than one foreground call allows: start it with `run_in_background` and wait for its `.rc` file in capped loops.

## 1. Preconditions

```bash
for o in 28 29 30 31; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
for t in kind kubectl helm yq jq openssl; do command -v "$t" > /dev/null || echo "missing $t"; done
node="$(grep -aoE 'kindest/node:v[0-9.]+@sha256:[0-9a-f]{64}' "$(command -v kind)" | head -1)"
pinned="$(yq '.jobs.publish.steps[] | select(.name == "Install Helm") | .with.version' .github/workflows/chart.yml)"
oldest="$(sed -n 's/^- Helm \([0-9][0-9.]*\) or later.*/\1/p' website/docs/guides/installation/helm.md)"
for i in "$node" "$RV_IMAGE" "$RV_PREV_IMAGE" "$RV_CONTROL_IMAGE" "$RV_TRAEFIK_IMAGE" busybox:latest registry:3 \
  "ghcr.io/fluxcd/source-controller:${RV_FLUX_SOURCE:-v1.10.3}" "ghcr.io/fluxcd/helm-controller:${RV_FLUX_HELM:-v1.7.3}" \
  "alpine/helm:${pinned#v}" "alpine/helm:$oldest.0"; do
  docker image inspect "$i" > /dev/null 2>&1 || echo "not local: $i"
done
gh api repos/fluxcd/source-controller/releases/latest --jq .tag_name; gh api repos/fluxcd/helm-controller/releases/latest --jq .tag_name
kind version; kubectl version --client; helm version --short
```

Expect no listener, no missing tool and no `not local` line. Return NEEDS_USER with the lines that print, and with newer Flux versions than `run.env` names: without the yes, the parts that need an image end `NOT RUN`. The Flux release manifests (GitHub) and the published chart (GHCR, 3 kB) are fetched during the run.

k3s needs `RV_K8S_SSH`, `RV_K8S_PULL=yes` and `RV_K3S_VERSION` in `run.env` (`run.env.example` says what the machine must have), its ports 80, 443 and 5000 free, and the three Houndarr images in its Docker, for its processor. Without `RV_K8S_SSH` the k3s half is NOT RUN with that reason, and the verdict says that only one Kubernetes was tested.

## 2. Bring up a cluster

```bash
bash "$RV_BIN/k8s-cluster.sh" up kind > "$RV_ART/logs/k8s-up-kind.out" 2>&1; echo "rc=$? $(rv_now)" > "$RV_ART/logs/k8s-up-kind.rc"
```

The same with `k3s`; both can come up at once. Expect `k8s-cluster: PASS`. NOT RUN with `another kind cluster runs here` means that Docker's VM has inotify instances for one: wait until the other session's is gone. Each cluster has its own kubeconfig file in `$RV_TMP/k8s-<cluster>/`, and the user's `~/.kube/config` stays untouched. The chart is packaged from the worktree with the command and the Helm version `chart.yml` uses, at `RV_TARGET_VERSION`. A setup that fails is no finding about Houndarr: read `$RV_ART/logs/k8s-<cluster>/cluster/`. Record the clusters in the State block.

## 3. The Kubernetes page

```bash
bash "$RV_BIN/k8s-install.sh" kind all > "$RV_ART/logs/k8s-install-kind.out" 2>&1; echo "rc=$? $(rv_now)" > "$RV_ART/logs/k8s-install-kind.rc"
```

The same with `k3s`. Expect `k8s-install-<cluster>: PASS`. `old` and `update` run first, one after the other, since they move `latest`; never start them, or steps 4 and 5, beside another part of step 3. One part runs alone as `k8s-install.sh kind <part>`; rerun one that failed on a time alone before you call it a failure. A check's id is `install-k8s.<part>`.

| Part | What must hold | Control |
|---|---|---|
| `old` | `RV_CONTROL_TAG`'s page and image show the faults mended after it: a health command that fails, a master key the group can read in the second pod, a manifest the restricted level refuses, no commands for updating, backup or the TLS secret | it is the control of `manifests`, `nonroot`, `update` and `backup` |
| `update` | the page's restart brings the new `latest` in both modes, and a named version changed in the file does the same: another image, the data and the key kept | the code before and after has to differ |
| `manifests` | the page's file applied, every command under "Verifying the deployment", first use through the documented port-forward, names in DNS, every file and process 1 at 1000:1000 with the key at 600, a clean log, SIGTERM ends with exit code 0 within 15 s, a deleted pod comes back with the same volume and data | `houndarr-1.houndarr` resolves to nothing |
| `nonroot` | the same for the `securityContext` manifest, in a namespace that enforces the restricted level | that level refuses PUID/PGID mode |
| `backup` | the page's backup; its restore after a loss on the same volume and on a new one, in both modes | the new volume asks for a first account before the restore |
| `migrate` | the page's commands move an install of 1001 to the non-root manifest, with no error line and the one-time pod gone | the owner reads 1001 before; once the namespace is restricted the one-time pod is refused, as the page says |
| `key` | on `RV_CONTROL_TAG`'s page and image in non-root mode, the page's words for an install from before 1.15.0: the new line, then the command for the master key; 600 after it and in the next pod | the key reads 660 before, opens again without the new line, and stays open after the update alone |
| `ingress` | the page's secret, Ingress and variables; first use over HTTPS with `Secure` cookies; with `externalTrafficPolicy: Local` each visitor from outside has a limit of its own and a made-up `X-Forwarded-For` doesn't help; with the page's NetworkPolicy only the ingress controller and the port-forward get in | before the policy change the visitors share one limit; before the NetworkPolicy the `stranger` pod gets unlimited tries, as the page warns |
| `subpath` | the Ingress `path` and `HOUNDARR_URL_BASE` as the page says, first use and a new pod under the prefix | the root of the host is not Houndarr's |
| `fsgroup` | "writable on first run without manual `chown`": a root-owned volume turns 0:1000 and the app works on it | without the `fsGroup` line it is refused |
| `probes` | the startup budget is 600 s and each probe waits 5 s; an app frozen from the node leaves the Service and is restarted, and the data is there | the freeze itself, exit code 137 |
| `limits` | six apps with 3000 items each, through their upgrade search, inside 256Mi: no out-of-memory kill, no restart | with 32Mi the kernel ends it: exit code 137 and a kill count above 0 in the pod's `memory.events`, since containerd in kind can call the same kill `Error` |

Every `ready` line compares the container's restarts with what the part caused, so a crash on the way to a good start is a FAIL.

## 4. The Helm page

```bash
bash "$RV_BIN/k8s-helm.sh" kind all > "$RV_ART/logs/k8s-helm-kind.out" 2>&1; echo "rc=$? $(rv_now)" > "$RV_ART/logs/k8s-helm-kind.rc"
```

The same with `k3s`; on a machine with 4 cores put `K8S_JOBS=3` before `bash`. Expect `k8s-helm-kind: PASS`; `NOT RUN` (exit 3) names the parts that need a Helm image that is not local. On k3s expect `k8s-helm-k3s: NOT RUN` with the three `-oldest` parts and no other, since the old Helm runs in a container beside kind's node.

| Part | What must hold | Control |
|---|---|---|
| `old` | `RV_CONTROL_TAG`'s chart never turns ready with `service.port` or `HOUNDARR_PORT` changed, and the restricted level refuses it | it is the control of `port` and `nonroot` |
| `values` | offline: the values table and `values.yaml` agree, each key changes the manifests, each named variable appears, every label is valid, also for the version Flux makes of it | an unknown value changes nothing |
| `default`, `default-oldest` | the first install command, with this machine's Helm and the oldest the page allows; use through the port-forward command the chart's notes print; owners, log, stop and a new pod as in step 3 | |
| `nonroot` | `securityMode=nonroot` in a restricted namespace, the key at 600 in the second pod too | `old` |
| `tls` | the command with Ingress and TLS, the address in the notes, and the Kubernetes page's NetworkPolicy with the label it names for Helm | the `stranger` pod gets in before the policy |
| `subpath` | that command with `env.urlBase=/houndarr` | `/settings` is refused with Houndarr's own message |
| `proxy` | that command with proxy sign-in: 401 without the header, first use with it | 403 for the header from outside the list; without a trusted proxy the pod stops and says why |
| `port` | `service.port=80` alone, and the `HOUNDARR_PORT` example of `values.yaml` alone | `old` |
| `upgrade`, `upgrade-oldest` | the first command as printed, from the public registry, with values of its own; the backup the page asks for; the upgrade command to `RV_TARGET_VERSION`: values, data, owner and key kept; a chart with one more default, which the page's option picks up; the page's restore | `--reuse-values` leaves the new default out |
| `switch`, `switch-oldest` | an install of 1001 to `securityMode=nonroot`: the Kubernetes page's steps with `helm upgrade` in place of the last one. Data kept, every file at 1000:1000 and the key at 600, in the second pod too | after `helm upgrade` alone the pod starts as well, but the key stays 1001's at 660 |

## 5. Flux

```bash
bash "$RV_BIN/k8s-flux.sh" kind > "$RV_ART/logs/k8s-flux-kind.out" 2>&1; echo "rc=$? $(rv_now)" > "$RV_ART/logs/k8s-flux-kind.rc"
```

The same with `k3s`. Expect `k8s-flux: PASS`:

1. The documented `OCIRepository`, untouched, finds the newest published chart below 2.0.0: `RV_PREV_TAG`'s, while the release is not out.
2. The documented pair, pointed at the run's registry, installs Houndarr and leaves a 2.0.0 there alone. First use passes through the example's Ingress.
3. Once the next version is in the registry and Flux is asked to look, it upgrades by itself and the data is there. The example's interval is 12 h, so by itself that takes as long.
4. Controls: `RV_CONTROL_TAG`'s chart is refused, since Flux ends a chart's version with `+<digest>` and that chart puts it into a label; a wider range takes 2.0.0.

The install starts from the previous release's chart. While `RV_PREV_TAG` is `RV_CONTROL_TAG`, whose chart Flux refuses, it starts from this release's.

## 6. Release-specific rows

For each `[Unreleased]` row the matrix assigns to `install-k8s` that steps 3 to 5 don't settle, add a check in the same shape against a running part's namespace: the expected value read from the code at the commit under test, and a control that can fail. `set -a; . "$RV_TMP/k8s-kind/env"; set +a` points `kubectl` and `helm` at the cluster for one Bash call.

## 7. Remove the clusters

```bash
bash "$RV_BIN/k8s-cluster.sh" down kind
rv_cleanup | grep -F "$(rv_n k8s)"
for o in 28 29 30 31; do lsof -nP -iTCP:"$(rv_port "$o")" -sTCP:LISTEN; done
```

Run `down k3s` before the last two lines, only when step 2 brought k3s up; without `RV_K8S_SSH` it ends `k8s-cluster: NOT RUN`. Expect `k8s-cluster: PASS` for each cluster, every object listed as gone, no listener. Do this before the run's cleanup deletes `tmp/`, which holds the kubeconfig files and the tunnel's socket. `down k3s` closes the tunnel and takes all of k3s and the registry off that machine, and only when this run's marker file says the run installed it.

## Evidence to save

- `$RV_ART/logs/k8s-up-*.out`, `k8s-install-*.out`, `k8s-helm-*.out`, `k8s-flux-*.out`, their `.rc` files, and one `.txt` file per part.
- `$RV_ART/logs/k8s-<cluster>/<part>/`: the manifests and commands as they were run, each `e2e-pass.py` output, the pod's log, owners and memory figures. They hold no key and no password: kubeconfig and certificate keys stay in `$RV_TMP`, and a part removes its backup archive when it ends.
- The versions: Kubernetes, Traefik and both Helms (first lines of the files).

## Known limits

- One node per cluster, so a `ReadWriteOnce` volume that two nodes want is not modelled. Storage is local; cloud and network classes differ in how they treat fsGroup.
- Traefik is the only ingress controller. ingress-nginx, cert-manager and Gateway API are not covered, nor Argo CD and OpenShift, which the docs don't name.
- Flux runs its two controllers from their release manifests with full rights, without `flux install`, notifications or GitOps.
- `key` takes the manifests' way. The same command after `helm upgrade`, for a chart that was in non-root mode before 1.15.0, isn't run.
- That `chart.yml` can push the new chart to GHCR, and that a cluster can pull the released image, shows only after the tag.
- The Mac's kind node is arm64 and a k3s machine usually amd64; without one, amd64 on Kubernetes is untested.
