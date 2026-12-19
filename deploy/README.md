# Kubernetes and OpenShift

Plain Kustomize, so `kubectl` and `oc` need nothing else (ADR section 19).
Upgrading from 1.1? Read [docs/upgrading.md](../docs/upgrading.md) first. Don't
skip step 5 below (the namespace label): without it the Ingress and
Prometheus can't connect.

| Folder | What it is |
|---|---|
| `base/` | `gateway` (serves `/mcp`, 2 to 10 copies, autoscaled on CPU, disruption budget) and `control` (UI, admin API, health checks, 2 copies), their Services, settings and network rules. Not applied on its own |
| `overlays/kubernetes/` | The base plus an Ingress |
| `overlays/openshift/` | The base plus two Routes, with a longer timeout for `/mcp` |
| `overlays/dev/` | For kind and CI: a sample Postgres, the sample servers and a key. **Never for real data** |

## Production (Kubernetes or OpenShift)

1. **Bring your own Postgres** (version 16 or newer). The dev overlay's
   database has no backups. The gateway needs a **direct connection**: it
   keeps a `LISTEN` connection open to hear about changes within a second,
   and a pooler in transaction mode (PgBouncer, RDS Proxy and similar)
   breaks that. A session-mode pooler is fine.

2. **Build and push the image** from this repo's `Containerfile` (target
   `runtime`), then point your overlay at it:

   ```yaml
   # deploy/overlays/kubernetes/kustomization.yaml (or openshift)
   images:
     - name: ghcr.io/alenjosesr/mcp-gateway
       newName: registry.example.com/mcp-gateway
       newTag: 0.1.0
   ```

   (With the standalone `kustomize`: `kustomize edit set image
   ghcr.io/alenjosesr/mcp-gateway=registry.example.com/mcp-gateway:0.1.0`.)

3. **Set your host.** Replace `mcp.example.com` (Kubernetes) or
   `mcp.apps.example.com` (OpenShift) in the overlay's `kustomization.yaml`
   and in `ingress.yaml` or `routes.yaml`. It must be HTTPS: the program
   refuses a plain-HTTP public address for anything but `localhost`. For
   the Ingress, create the TLS Secret `mcp-gateway-tls`, or let cert-manager
   do it.

4. **Create the two Secrets** in the namespace. They aren't in the
   manifests, so an apply can never overwrite them:

   ```sh
   kubectl create namespace mcp-gateway
   kubectl -n mcp-gateway create secret generic mcp-gateway-db \
     --from-literal=url='postgresql://mcpgw:PASSWORD@db.example.com:5432/mcpgw'
   podman run --rm ghcr.io/alenjosesr/mcp-gateway:0.1.0 keygen > encryption.key
   kubectl -n mcp-gateway create secret generic mcp-gateway-key --from-file=encryption.key
   ```

   **Keep a copy of `encryption.key` somewhere safe** and delete the local
   file. Without the key, the stored secrets and tokens can't be read. To
   change it later, see
   ["Changing the encryption key"](../README.md#changing-the-encryption-key)
   in the main README.

   The pods read the database address from the mounted Secret file
   (`MCPGW_DATABASE_URL_FILE`), so the password isn't in their environment.

5. **Say who may connect.** The network rules let gateway and control pods
   be reached only from their own namespace and from namespaces labelled
   `mcp-gateway/client=true`. Label your ingress controller's namespace,
   Prometheus's if it scrapes `/metrics`, and any namespace whose apps call
   the Services directly. (On OpenShift the overlay already lets the router
   in.)

   ```sh
   kubectl label namespace ingress-nginx mcp-gateway/client=true
   ```

6. **Apply:**

   ```sh
   kubectl apply -n mcp-gateway -k deploy/overlays/kubernetes
   oc apply -n mcp-gateway -k deploy/overlays/openshift
   ```

   Then get the one-time admin link:
   `kubectl -n mcp-gateway exec deploy/control -- mcpgw admin-link`.

### Settings

Non-secret settings are in the `configMapGenerator` of your overlay (the full
list is in the [main README](../README.md#settings) and ADR section 18). Change one there and apply:
the ConfigMap gets a new name, so the pods roll. Required:

| Setting | Where |
|---|---|
| `MCPGW_DATABASE_URL_FILE` | Secret `mcp-gateway-db`, key `url`, mounted at `/var/lib/mcpgw/db` (set in the base) |
| `MCPGW_ENCRYPTION_KEYS_FILE` | Secret `mcp-gateway-key`, key `encryption.key`, mounted at `/var/lib/mcpgw/keys` |
| `MCPGW_PUBLIC_URL` | The overlay's `configMapGenerator` |

Behind an Ingress or Route, set `FORWARDED_ALLOW_IPS` (in the overlay's
`configMapGenerator`) to the addresses your ingress controller or router
connects from: its nodes' addresses if it runs on the host network, or the
range its pods get. Never `*`: any pod that can reach the gateway could then
claim to be any address, and lock others out or dodge the slow-down for wrong
passwords. Without the setting, every login comes from the controller's
address, and wrong passwords from anyone slow everyone down.

### Metrics (Prometheus)

`/metrics` is off (404) until a bearer token is set, so a scraper can't be
pointed at it by accident. The pieces are in `monitoring/kubernetes/`:

1. **Create the Secret** `mcp-gateway-metrics` from a random value (never
   commit a real token; `metrics-token-secret.yaml` is a template):

   ```sh
   kubectl -n mcp-gateway create secret generic mcp-gateway-metrics \
     --from-literal=token="$(openssl rand -base64 32)"
   ```

   The token must be at least 16 characters, or the program refuses to start.

2. **Give it to every gateway and control container**, as
   `MCPGW_METRICS_TOKEN` from the Secret (a patch in your overlay):

   ```yaml
   env:
     - name: MCPGW_METRICS_TOKEN
       valueFrom:
         secretKeyRef: {name: mcp-gateway-metrics, key: token}
   ```

   Or mount the Secret and set `MCPGW_METRICS_TOKEN_FILE` to the file, as the
   compose setup does. Set one of the two, not both.

3. **Point Prometheus at it.** With the Prometheus Operator, apply
   `servicemonitor.yaml` in the same namespace: it selects the Services
   labelled `app.kubernetes.io/name: mcp-gateway` (both `gateway` and
   `control`) on their `http` port and sends the token from the Secret.
   Your Prometheus must pick up ServiceMonitors from this namespace (its
   `serviceMonitorNamespaceSelector` and `serviceMonitorSelector`). Without
   the Operator, add the job in `prometheus-scrape.yaml` to `prometheus.yml`
   and mount the Secret into the Prometheus pod at
   `/etc/prometheus/secrets/mcp-gateway-metrics`.

The NetworkPolicy accepts connections to port 8080 only from the gateway's
own namespace and namespaces labelled `mcp-gateway/client=true`, so label
Prometheus's namespace (step 5 above). Settings › This installation shows
whether metrics are on, never the token.

### Token files and client certificates

The "Token file from the platform" sign-in and client certificate files
(mTLS) are read from one folder only: `MCPGW_SECRETS_DIR`, default
`/run/secrets/mcpgw`. A path in a sign-in is relative to it, such as
`tickets/token` or `tickets/tls.crt`, and must stay inside it, also after
following links (the `..data` links of a mounted Secret work). The files are
read again when they change, so a rotated Secret or projected token needs no
restart.

Mount them under that folder in **both** `gateway` (it calls the servers)
and `control` (it tests servers and lists their tools), for example with a
patch in your overlay:

```yaml
# In the gateway and control containers
volumeMounts:
  - {name: tickets-tls, mountPath: /run/secrets/mcpgw/tickets, readOnly: true}
  - {name: tickets-token, mountPath: /run/secrets/mcpgw/tickets-sa, readOnly: true}
# In the pod
volumes:
  - name: tickets-tls          # a kubernetes.io/tls Secret: tls.crt and tls.key
    secret: {secretName: tickets-client-cert, defaultMode: 0440}
  - name: tickets-token        # a service account token meant for the tickets server
    projected:
      sources:
        - serviceAccountToken: {path: token, audience: tickets, expirationSeconds: 3600}
```

The sign-ins then use `tickets/tls.crt` with `tickets/tls.key`, and
`tickets-sa/token`. On OpenShift the pods run as a random user in group 0,
so give the files group read (`0440`) as above. Settings › This installation
shows the folder the gateway uses.

Client certificates also need a writable `/tmp`: Python's `ssl` loads a
certificate only from files, so the gateway writes it there for a moment,
with its key encrypted. The root filesystem is read-only, so the base
manifests mount a small in-memory `emptyDir` (`tmp`, 16 MiB) at `/tmp` in
every gateway and control container, and `compose.yaml` gives the gateway a
`tmpfs`. Keep it if you replace the manifests with your own.

### Things that matter

- **60 s to stop.** On SIGTERM a copy reports "not ready" but keeps taking
  calls for `MCPGW_DRAIN` (10 s), while Services and the Ingress stop sending
  new ones. Then running calls get 35 s, and the last call log rows are
  written. `terminationGracePeriodSeconds: 60` covers that. If you raise
  `MCPGW_DRAIN`, raise the grace period by the same amount. Kubernetes'
  default of 30 s would cut calls off.
- **Alive never depends on Postgres.** Liveness is `/healthz`, which doesn't
  touch the database, so a database outage doesn't restart every copy.
  Readiness is `/readyz`: false until the first snapshot loaded and from the
  moment a stop is asked for.
- **Migrations** run in an init container (`mcpgw migrate`) behind a database
  lock, so any number of pods can start at once. Until Postgres answers, the
  init container fails and Kubernetes retries it with growing waits.
- **Long calls.** Your Ingress controller must let a request run at least
  35 s; most defaults allow 60 s. OpenShift's router allows 30 s, so the
  overlay raises it to 60 s for `/mcp`.
- **Security.** Pods run as non-root with a read-only file system, no
  capabilities, no privilege escalation and the default seccomp profile, and
  meet the "restricted" Pod Security Standard. No user ID is fixed: the
  image's user 1001 is used on Kubernetes, and OpenShift's random user works.
- **Network rules** (`base/networkpolicy.yaml`). Label your MCP servers' pods
  `mcp-gateway/server: "true"` and only gateway and control pods can reach
  them, so nobody skips the gateway's rules. Gateway and control accept
  connections only on their port, from their own namespace and namespaces
  labelled `mcp-gateway/client=true`, and may connect anywhere except the
  link-local range and the cloud metadata services. **Notification
  webhooks** (Slack or your own) are sent by the control pods and leave
  through these same egress rules: the `ipBlock` rule (`0.0.0.0/0` and
  `::/0` except link-local and metadata) for a receiver outside the cluster, such as
  `hooks.slack.com`, the `namespaceSelector: {}` rule for one inside it, and
  the DNS rule to look its name up. If you narrow the egress rules, keep a
  way out to your webhook hosts, or the channel fails and shows on Overview.
  With a company proxy (`MCPGW_PROXY`), public hosts, webhooks included, are
  reached through the proxy, so the proxy is what must be reachable. Your network plugin must
  enforce NetworkPolicy for any of this to happen. The rules trust pod
  labels, and anyone who can create pods in the gateway's namespace can copy
  them, so keep that namespace for the gateway.

### OpenShift

The OpenShift overlay is checked against the Route schema in CI
(`kubeconform`), but **has not been tested on a real OpenShift cluster**
yet. The parts that differ are small: Routes instead of an Ingress, the router
timeout annotation, DNS on port 5353 and the router's namespaces in the
network rules, and the random user, which the image supports (group 0 owns
its files).

## Dev: kind and CI

```sh
kind create cluster --name mcpgw
make image                    # localhost/mcp-gateway:dev and localhost/mcp-gateway-samples:dev
kind load docker-image --name mcpgw localhost/mcp-gateway:dev localhost/mcp-gateway-samples:dev
kubectl apply -k deploy/overlays/dev
kubectl -n mcpgw rollout status deploy/gateway deploy/control --timeout=5m
```

With Podman, `kind load docker-image` says the images are "not present
locally"; use
`podman save -o images.tar localhost/mcp-gateway:dev localhost/mcp-gateway-samples:dev`
and `kind load image-archive --name mcpgw images.tar`.

The overlay runs in namespace `mcpgw` with the "restricted" Pod Security
Standard enforced. A Job creates the encryption key Secret on first apply
(`samples/key_secret.py`); gateway and control pods wait for it.

Open it through port-forwards (the dev settings expect these ports):

```sh
kubectl -n mcpgw port-forward svc/control 18081:8080 &   # UI and admin API
kubectl -n mcpgw port-forward svc/gateway 18080:8080 &   # /mcp for apps
kubectl -n mcpgw exec deploy/control -- mcpgw admin-link
```

A port-forward to a Service sticks to one pod, and breaks when that pod
stops. To watch a rollout without failed calls, call the gateway from inside
the cluster at `http://gateway:8080/mcp` (that `Host` is allowed in dev).

`tests/e2e` runs against this setup in CI (the `kind` job in
`.github/workflows/ci.yml` shows the port-forwards and variables). Remove
everything with `kind delete cluster --name mcpgw`.
