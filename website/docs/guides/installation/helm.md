---
sidebar_position: 4
title: Helm
description: Install Houndarr with Helm or manage it via Flux using the official OCI chart.
---

# Helm

The official Houndarr Helm chart is published to GHCR as an OCI artifact and works with both plain `helm` and Flux.

Only one replica is supported. SQLite is the database engine; a
second replica writing to the same volume corrupts it. Do not
scale beyond 1.

## Prerequisites

- Helm 3.14 or later (OCI chart support, and `--reset-then-reuse-values` for upgrades)
- A Kubernetes cluster
- A namespace: `kubectl create namespace houndarr`

## Installing with Helm

Install directly from the OCI registry:

```bash
helm install houndarr \
  oci://ghcr.io/av1155/charts/houndarr \
  --namespace houndarr \
  --create-namespace
```

### Common overrides

**Non-root mode** (for clusters with Pod Security Standards):

```bash
helm install houndarr oci://ghcr.io/av1155/charts/houndarr \
  --namespace houndarr \
  --set securityMode=nonroot
```

**With Ingress and TLS** (replace `10.244.0.0/16` with the pod network your Ingress controller is in):

```bash
helm install houndarr oci://ghcr.io/av1155/charts/houndarr \
  --namespace houndarr \
  --set ingress.enabled=true \
  --set ingress.host=houndarr.example.com \
  --set ingress.tls.enabled=true \
  --set ingress.tls.secretName=houndarr-tls \
  --set env.secureCookies=true \
  --set "env.trustedProxies=10.244.0.0/16"
```

Houndarr then trusts every pod in that network. With [proxy sign-in](/docs/guides/sso-proxy-auth), any of them can sign in under any name. The [Kubernetes guide](./kubernetes#ingress) shows how to keep them out, and how to create the TLS secret.

### Upgrading

```bash
helm upgrade houndarr oci://ghcr.io/av1155/charts/houndarr \
  --version <new-version> \
  --namespace houndarr \
  --reset-then-reuse-values
```

`--reset-then-reuse-values` keeps your overrides and picks up defaults that the new chart version adds. Plain `--reuse-values` also reuses the old chart's defaults, so new keys stay unset.

Kubernetes doesn't replace a pod that never became ready. If yours didn't, delete it after the upgrade: `kubectl delete pod -n houndarr houndarr-0`.

To switch to `securityMode=nonroot`, first run the steps of [Migrating from PUID/PGID](./kubernetes#non-root-alternative-with-securitycontext), with `helm upgrade` in place of the last one. An install that was non-root before 1.15.0 needs [one command for the master key](./kubernetes#updating) after the update.

:::danger
[Back up the `/data` PVC](./kubernetes#backup-and-restore) before upgrading. It contains the Fernet encryption master key (`houndarr.masterkey`). Loss of the master key makes all stored *arr API keys unrecoverable.
:::

## Flux HelmRelease (OCI)

Use `OCIRepository` (not `HelmRepository` with `type: oci`; that API is in maintenance mode per the Flux docs) to consume the chart in Flux.

```yaml
apiVersion: source.toolkit.fluxcd.io/v1
kind: OCIRepository
metadata:
  name: houndarr
  namespace: flux-system
spec:
  interval: 12h
  url: oci://ghcr.io/av1155/charts/houndarr
  ref:
    semver: ">=1.4.0 <2.0.0"
---
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: houndarr
  namespace: houndarr
spec:
  interval: 1h
  chartRef:
    kind: OCIRepository
    name: houndarr
    namespace: flux-system
  values:
    timezone: America/New_York
    env:
      secureCookies: true
      trustedProxies: "10.244.0.0/16" # your pod network; see Common overrides
    ingress:
      enabled: true
      className: nginx # list yours with: kubectl get ingressclass
      host: houndarr.example.com
      tls:
        enabled: true
        secretName: houndarr-tls
```

The `chartRef` field (instead of `chart.spec.sourceRef`) is what connects a `HelmRelease` to an `OCIRepository` source in Flux.

## Values reference

| Key | Default | Description |
|-----|---------|-------------|
| `image.repository` | `ghcr.io/av1155/houndarr` | Container image repository |
| `image.tag` | `""` | Image tag. Defaults to the chart's `appVersion` when empty |
| `image.pullPolicy` | `IfNotPresent` | Image pull policy |
| `timezone` | `UTC` | Timezone (`TZ` env var) |
| `securityMode` | `compat` | `compat` (PUID/PGID remapping) or `nonroot` (pod securityContext) |
| `puid` | `1000` | UID for compat mode |
| `pgid` | `1000` | GID for compat mode |
| `env.secureCookies` | `false` | Set `HOUNDARR_SECURE_COOKIES=true`. Required for HTTPS |
| `env.cookieSamesite` | `lax` | `HOUNDARR_COOKIE_SAMESITE`: `lax` (allows dashboard links) or `strict` |
| `env.trustedProxies` | `""` | Comma-separated IPs or CIDRs for `HOUNDARR_TRUSTED_PROXIES` |
| `env.authMode` | `builtin` | `HOUNDARR_AUTH_MODE`: `builtin` or `proxy` |
| `env.authProxyHeader` | `""` | `HOUNDARR_AUTH_PROXY_HEADER` (e.g., `Remote-User`) |
| `env.logLevel` | `info` | `HOUNDARR_LOG_LEVEL`: `debug`, `info`, `warning`, `error` |
| `env.logRetentionDays` | `30` | `HOUNDARR_LOG_RETENTION_DAYS`: days of `search_log` rows to keep. `0` disables purges; `7` to `365` overrides the default |
| `env.urlBase` | `""` | `HOUNDARR_URL_BASE` (e.g., `/houndarr`) and the Ingress path. See [Serving from a sub-path](/docs/guides/reverse-proxy#serving-from-a-sub-path) |
| `startupProbe.failureThreshold` | `60` | Consecutive failed startup attempts before Kubernetes restarts the container. Combined with `periodSeconds`, the default gives a 10-minute startup budget for first-boot migrations |
| `startupProbe.periodSeconds` | `10` | Seconds between startup probe attempts |
| `startupProbe.timeoutSeconds` | `5` | Seconds each startup probe attempt waits for `/api/health` |
| `livenessProbe.initialDelaySeconds` | `10` | Seconds after the container starts before liveness checks begin. Liveness and readiness checks also wait for the startup probe to pass |
| `livenessProbe.periodSeconds` | `30` | Seconds between liveness checks |
| `livenessProbe.timeoutSeconds` | `5` | Seconds each liveness check waits for `/api/health` |
| `livenessProbe.failureThreshold` | `3` | Consecutive failures before Kubernetes restarts the container |
| `readinessProbe.initialDelaySeconds` | `5` | Seconds after the container starts before readiness checks begin |
| `readinessProbe.periodSeconds` | `10` | Seconds between readiness checks |
| `readinessProbe.timeoutSeconds` | `5` | Seconds each readiness check waits for `/api/health` |
| `readinessProbe.failureThreshold` | `3` | Consecutive failures before the pod leaves the Service endpoints |
| `persistence.size` | `1Gi` | PVC size |
| `persistence.storageClassName` | `""` | StorageClass. Empty uses the cluster default |
| `persistence.accessMode` | `ReadWriteOnce` | PVC access mode |
| `resources.requests.memory` | `64Mi` | Memory request |
| `resources.requests.cpu` | `100m` | CPU request |
| `resources.limits.memory` | `256Mi` | Memory limit |
| `resources.limits.cpu` | `500m` | CPU limit |
| `service.port` | `8877` | Port of the Services and the Ingress backend. Houndarr's own port stays `8877` unless you change it through `extraEnv` |
| `ingress.enabled` | `false` | Enable Ingress |
| `ingress.className` | `""` | `ingressClassName` |
| `ingress.annotations` | `{}` | Ingress annotations |
| `ingress.host` | `houndarr.example.com` | Ingress hostname |
| `ingress.tls.enabled` | `false` | Enable TLS in the Ingress |
| `ingress.tls.secretName` | `houndarr-tls` | TLS secret name |
| `extraEnv` | `[]` | Additional environment variables injected verbatim |
| `nameOverride` | `""` | Override the chart name portion of resource names |
| `fullnameOverride` | `""` | Override the full resource name |

For the two security modes and their trade-offs, see the [Kubernetes guide](./kubernetes).
