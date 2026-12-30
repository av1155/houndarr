---
sidebar_position: 3
title: Kubernetes
description: Deploy Houndarr on Kubernetes with a StatefulSet and persistent volume, in either PUID/PGID compat mode or explicit non-root securityContext.
---

# Kubernetes

Run Houndarr on Kubernetes with a StatefulSet plus persistent
storage. Both a plain compat mode (PUID/PGID remapping) and an
explicit non-root mode (pod `securityContext`) are covered below.

Only one replica is supported. SQLite is the database engine; a
second replica writing to the same volume corrupts it. Do not
scale beyond 1.

Prefer Helm or Flux? See the [Helm guide](./helm) for chart-based installation.

## Manifests

Apply all resources with `kubectl apply -f houndarr.yaml`. The sections below
can be combined into a single file separated by `---`.

### Namespace

Optional but keeps things tidy:

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: houndarr
```

### StatefulSet

```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: houndarr
  namespace: houndarr
spec:
  serviceName: "houndarr"
  replicas: 1 # SQLite; do not increase
  selector:
    matchLabels:
      app: houndarr
  template:
    metadata:
      labels:
        app: houndarr
    spec:
      containers:
        - name: houndarr
          image: ghcr.io/av1155/houndarr:latest
          ports:
            - containerPort: 8877
              name: http
          env:
            - name: TZ
              value: "America/New_York"
            - name: PUID
              value: "1000"
            - name: PGID
              value: "1000"
            # Uncomment when using an Ingress with TLS:
            # - name: HOUNDARR_SECURE_COOKIES
            #   value: "true"
            # - name: HOUNDARR_TRUSTED_PROXIES
            #   value: "10.244.0.0/16" # your pod network; see Ingress below
          volumeMounts:
            - name: data
              mountPath: /data
          startupProbe:
            httpGet:
              path: /api/health
              port: http
            failureThreshold: 60
            periodSeconds: 10
            timeoutSeconds: 5
          livenessProbe:
            httpGet:
              path: /api/health
              port: http
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
          readinessProbe:
            httpGet:
              path: /api/health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 5
          resources:
            requests:
              memory: "64Mi"
              cpu: "100m"
            limits:
              memory: "256Mi"
              cpu: "500m"
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 1Gi
```

The `volumeClaimTemplates` block creates a PVC automatically. The StatefulSet
manages its lifecycle; the PVC persists even if the pod is deleted or
rescheduled.

The startup probe gives first-boot migrations on a large database up to
10 minutes before the liveness and readiness probes take over. Each probe
waits 5 seconds for `/api/health`, since Kubernetes' 1-second default can
expire while the app is busy.

The `/data` PVC contains the encryption master key and the
database. [Back it up](#backup-and-restore); losing the master key
makes every stored API key unrecoverable.

### Non-root alternative with `securityContext`

If your namespace enforces the `restricted` Pod Security Standard or you
need `runAsNonRoot: true`, replace the PUID/PGID env vars with a
`securityContext` block. Do not combine both approaches; use one or the
other.

```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: houndarr
  namespace: houndarr
spec:
  serviceName: "houndarr"
  replicas: 1 # SQLite; do not increase
  selector:
    matchLabels:
      app: houndarr
  template:
    metadata:
      labels:
        app: houndarr
    spec:
      securityContext:
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        fsGroupChangePolicy: OnRootMismatch
        runAsNonRoot: true
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: houndarr
          image: ghcr.io/av1155/houndarr:latest
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          ports:
            - containerPort: 8877
              name: http
          env:
            - name: TZ
              value: "America/New_York"
            # No PUID/PGID; securityContext handles user identity
            # Uncomment when using an Ingress with TLS:
            # - name: HOUNDARR_SECURE_COOKIES
            #   value: "true"
            # - name: HOUNDARR_TRUSTED_PROXIES
            #   value: "10.244.0.0/16" # your pod network; see Ingress below
          volumeMounts:
            - name: data
              mountPath: /data
          startupProbe:
            httpGet:
              path: /api/health
              port: http
            failureThreshold: 60
            periodSeconds: 10
            timeoutSeconds: 5
          livenessProbe:
            httpGet:
              path: /api/health
              port: http
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
          readinessProbe:
            httpGet:
              path: /api/health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 5
          resources:
            requests:
              memory: "64Mi"
              cpu: "100m"
            limits:
              memory: "256Mi"
              cpu: "500m"
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 1Gi
```

`fsGroup: 1000` tells the kubelet to set group ownership on the PVC contents,
so the volume is writable on first run without manual `chown`.
`fsGroupChangePolicy: OnRootMismatch` stops it from doing so again for every
new pod, which would make the master key readable for the group.

:::tip[Migrating from PUID/PGID]
If you have an existing deployment using PUID/PGID and want to switch, the
PVC contents may be owned by the old UID/GID. Stop Houndarr, run a one-time
pod to fix ownership, then apply the non-root manifest:

```bash
kubectl scale -n houndarr statefulset/houndarr --replicas=0
kubectl wait -n houndarr --for=delete pod/houndarr-0 --timeout=60s
kubectl run fix-perms -n houndarr --restart=Never --image=busybox \
  --overrides='{"spec":{"containers":[{"name":"fix","image":"busybox","command":["sh","-c","chown -R 1000:1000 /data && chmod g+rwxs /data"],"volumeMounts":[{"name":"data","mountPath":"/data"}]}],"volumes":[{"name":"data","persistentVolumeClaim":{"claimName":"data-houndarr-0"}}]}}'
kubectl wait -n houndarr --for=jsonpath='{.status.phase}'=Succeeded pod/fix-perms --timeout=120s
kubectl delete -n houndarr pod/fix-perms
kubectl apply -f houndarr.yaml
```

The one-time pod runs as root, so switch before the namespace enforces the
`restricted` level.
:::

### Services

A StatefulSet requires a headless Service for pod DNS. A second ClusterIP
Service provides a stable endpoint for Ingress or direct access.

```yaml
# Headless Service (required by StatefulSet)
apiVersion: v1
kind: Service
metadata:
  name: houndarr
  namespace: houndarr
spec:
  clusterIP: None
  selector:
    app: houndarr
  ports:
    - port: 8877
      targetPort: http
---
# ClusterIP Service (for Ingress or port-forwarding)
apiVersion: v1
kind: Service
metadata:
  name: houndarr-web
  namespace: houndarr
spec:
  selector:
    app: houndarr
  ports:
    - port: 8877
      targetPort: http
```

## Exposing Houndarr

### Port-forwarding (quick access)

```bash
kubectl port-forward -n houndarr svc/houndarr-web 8877:8877
```

Then open `http://localhost:8877`.

### Ingress

The Ingress takes its certificate from a Secret in the same namespace.
Create that first, unless cert-manager does it for you:

```bash
kubectl create secret tls houndarr-tls -n houndarr --cert=tls.crt --key=tls.key
```

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: houndarr
  namespace: houndarr
spec:
  ingressClassName: traefik # list yours with: kubectl get ingressclass
  rules:
    - host: houndarr.example.com
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: houndarr-web
                port:
                  number: 8877
  tls:
    - hosts:
        - houndarr.example.com
      secretName: houndarr-tls
```

To serve Houndarr under a sub-path such as `/houndarr`, set the Ingress
`path` to it and add `HOUNDARR_URL_BASE=/houndarr` to the StatefulSet;
see [Serving from a sub-path](/docs/guides/reverse-proxy#serving-from-a-sub-path).

When using TLS, uncomment the security env vars in the StatefulSet:

- `HOUNDARR_SECURE_COOKIES=true`: marks session cookies as HTTPS-only
- `HOUNDARR_TRUSTED_PROXIES`: set to the pod network your ingress controller
  is in (`10.42.0.0/16` in k3s), so the rate limiter sees real client IPs

Every pod in that network then counts as your proxy. A pod that connects to
Houndarr directly gets unlimited password tries, and with
[proxy sign-in](/docs/guides/sso-proxy-auth) it can sign in under any name.
This policy lets only the ingress controller's namespace in. Add Homepage's
namespace if it reads the widget.

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: houndarr
  namespace: houndarr
spec:
  podSelector:
    matchLabels:
      app: houndarr # with Helm: app.kubernetes.io/name: houndarr
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: traefik # the controller's namespace; kube-system in k3s
```

It does nothing unless your cluster's network plugin supports
[network policies](https://kubernetes.io/docs/concepts/services-networking/network-policies/),
as the one in k3s does.

If all visitors still share one sign-in limit, the Service in front of your
ingress controller hides their addresses, which is the default in k3s. Set
[`externalTrafficPolicy: Local`](https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/#preserving-the-client-source-ip)
on that Service. For the Traefik that comes with k3s, save this on the server as
`/var/lib/rancher/k3s/server/manifests/traefik-config.yaml`, or add the setting
to the [HelmChartConfig](https://docs.k3s.io/networking/networking-services#traefik-ingress-controller)
you already have:

```yaml
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: traefik
  namespace: kube-system
spec:
  valuesContent: |-
    service:
      spec:
        externalTrafficPolicy: Local
```

See [Environment Variables](/docs/reference/environment-variables) and
[Security Overview](/docs/security/overview) for details.

## Verifying the deployment

```bash
# Check the pod is running
kubectl get pods -n houndarr

# View logs
kubectl logs -n houndarr houndarr-0

# Test the health endpoint
kubectl exec -n houndarr houndarr-0 -- curl -fsS http://localhost:8877/api/health
# Should return: {"status":"ok"}
```

## Updating

[Back up the volume](#backup-and-restore) first. Kubernetes pulls the
`latest` tag again each time the pod starts, so a restart updates Houndarr:

```bash
kubectl rollout restart -n houndarr statefulset/houndarr
kubectl rollout status -n houndarr statefulset/houndarr
```

If you replaced `latest` with a version such as `vX.Y.Z`, change it in
`houndarr.yaml` and run `kubectl apply -f houndarr.yaml`.

In a non-root install from before 1.15.0, every new pod lets its group read the
master key. Add `fsGroupChangePolicy: OnRootMismatch` below `fsGroup: 1000` in
`houndarr.yaml` and apply it (the Helm chart does this itself). Then close the
key once:

```bash
kubectl exec -n houndarr houndarr-0 -- chmod 600 /data/houndarr.masterkey
```

## Backup and restore

Stop Houndarr and let a second pod read the volume, so the database can't
change during the copy. Save that pod as `houndarr-volume.yaml`:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: houndarr-volume
  namespace: houndarr
spec:
  containers:
    - name: volume
      image: ghcr.io/av1155/houndarr:latest
      command: ["sleep", "infinity"]
      volumeMounts:
        - name: data
          mountPath: /data
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: data-houndarr-0
```

In non-root mode, give it both `securityContext` blocks of the
[non-root manifest](#non-root-alternative-with-securitycontext). On a new
cluster, apply `houndarr.yaml` first so the volume exists.

```bash
kubectl scale -n houndarr statefulset/houndarr --replicas=0
kubectl wait -n houndarr --for=delete pod/houndarr-0 --timeout=60s
kubectl apply -f houndarr-volume.yaml
kubectl wait -n houndarr --for=condition=Ready pod/houndarr-volume --timeout=120s
```

To back up:

```bash
kubectl exec -n houndarr houndarr-volume -- sh -c 'cd /data && tar czf - houndarr.*' > houndarr-backup.tar.gz
tar tzf houndarr-backup.tar.gz
# Should list houndarr.db and houndarr.masterkey
```

To restore:

```bash
kubectl exec -i -n houndarr houndarr-volume -- sh -c 'cd /data && rm -f houndarr.db-* && tar xzf -' < houndarr-backup.tar.gz
```

Then start Houndarr again:

```bash
kubectl delete -n houndarr pod/houndarr-volume --now
kubectl scale -n houndarr statefulset/houndarr --replicas=1
```

The archive holds the master key, so store it like a password. See
[Backup and Restore](/docs/guides/backup-and-restore) for what each file
is.

## Helm

An official Helm chart is available. See the [Helm guide](./helm) for chart
installation and Flux HelmRelease configuration.
