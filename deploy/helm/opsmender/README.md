# OpsMender Helm Chart

Deploys the OpsMender AI (OpsMender) onto Kubernetes: app Deployment + Service, optional Ingress, persistent logs PVC, configurable Postgres (bundled Bitnami subchart) or external DB, and env/secret wiring for OpsMender config plus provider keys.

## Prerequisites

- Kubernetes 1.25+
- Helm 3.10+ (tested through Helm 4.2)
- An ingress controller if `ingress.enabled=true`
- A `StorageClass` that supports `ReadWriteOnce` (for logs + bundled Postgres)

## Quick start (bundled Postgres)

```bash
# 1. Register the Bitnami repo (one-time) and pull the Postgres subchart.
helm repo add bitnami https://charts.bitnami.com/bitnami
helm repo update
helm dependency build ./deploy/helm/opsmender

# 2. Helm 4 no longer auto-extracts subchart .tgz archives: extract manually.
#    (Skip this step on Helm 3; it expands the archive automatically.)
( cd ./deploy/helm/opsmender/charts && tar -xzf postgresql-*.tgz )

# 3. Install. The chart generates a fresh OPSMENDER_JWT_SECRET on first
#    install and preserves it across upgrades: no `openssl rand` needed.
helm install opsmender ./deploy/helm/opsmender \
  --namespace opsmender --create-namespace \
  --set secrets.ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY
```

> **Verified on Helm 4.2.0:** `helm template opsmender ./deploy/helm/opsmender` renders 13 Kubernetes manifests (ServiceAccount, Secret, ConfigMap, PVC, Service, Deployment for the app; plus Bitnami Postgres ServiceAccount/Secret/ConfigMap/Service/StatefulSet/Headless/Network policies, set `--set postgresql.enabled=false` for BYO Postgres deployments).

Port-forward and open:

```bash
kubectl -n opsmender port-forward svc/opsmender 8000:8000
open http://localhost:8000
```

## Upgrade

```bash
helm upgrade opsmender ./deploy/helm/opsmender -n opsmender -f my-values.yaml
```

A browser tab left open across the upgrade reloads its page once when it
asks for a script of the old version. If you add caching to the ingress,
cache only `/_next/static/`, never the pages or the `.txt` route data (see
`DOCKER.md`).

### A release that changes how stored values are read

The chart's Deployment sets no update strategy, so Kubernetes rolls it: new
pods start before the old ones stop, and both releases run side by side
until the rollout ends. The chart has no value to change the strategy. A
release whose CHANGELOG says to stop every process of the earlier release
first does not support that window (see
[Upgrading](../../../README.md#upgrading) for what goes wrong meanwhile).
For such a release, scale the Deployment to zero, wait for its pods to go,
then upgrade:

```bash
kubectl -n opsmender scale deployment/opsmender --replicas=0
kubectl -n opsmender wait --for=delete pod --timeout=180s \
  -l app.kubernetes.io/name=opsmender,app.kubernetes.io/instance=opsmender
helm upgrade opsmender ./deploy/helm/opsmender -n opsmender -f my-values.yaml
kubectl -n opsmender get deployment opsmender
```

- The commands use the release `opsmender` in the namespace `opsmender`, as
  above. The Deployment is named after the release when the release name
  contains `opsmender`, otherwise `<release>-opsmender`; its pods carry
  `app.kubernetes.io/instance=<release>`. `kubectl wait` answers "no
  matching resources found" when the pods are already gone.
- Only the app's pods stop; the bundled Postgres keeps running. The app is
  unavailable until the new pod is ready.
- Helm 3 sets the replica count back to `replicaCount`: it patches from the
  old manifest, the live state and the new one. With `autoscaling.enabled`
  the chart sets no replica count, so scale it back yourself, and do the
  same if the last command still shows no replicas:
  `kubectl -n opsmender scale deployment/opsmender --replicas=1`.

## External database

Disable the bundled Postgres and point at your own:

```bash
helm install opsmender ./deploy/helm/opsmender -n opsmender --create-namespace \
  -f ./deploy/helm/opsmender/values-external-db.yaml \
  --set externalDatabase.url='postgresql+asyncpg://user:pass@db.example.com:5432/opsmender'
```

Or reference an existing Secret containing `OPSMENDER_DATABASE_URL`:

```yaml
postgresql:
  enabled: false
externalDatabase:
  existingSecret: opsmender-db
  existingSecretKey: OPSMENDER_DATABASE_URL
```

## Ingress + TLS

```yaml
ingress:
  enabled: true
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt-prod
  hosts:
    - host: opsmender.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: opsmender-tls
      hosts: [opsmender.example.com]
```

With ingress enabled, the chart sets `FORWARDED_ALLOW_IPS` from
`ingress.trustedProxies` (default `"*"`). Every request reaches the app from
the ingress controller, and sign-in limits count failures per client address
(see the Auth Guide), so the app has to read the address the ingress forwards.
Without it, five wrong passwords from anyone would lock an account for
everyone. The ClusterIP service keeps `"*"` inside the cluster; set it to your
ingress controller's pod CIDR if other workloads in the cluster aren't
trusted.

## Configuration

| Key | Description | Default |
|-----|-------------|---------|
| `image.repository` | Container image | `ghcr.io/spicydaemon/opsmender-ai` |
| `image.tag` | Image tag | `.Chart.AppVersion` |
| `replicaCount` | Replica count (ignored if `autoscaling.enabled`) | `1` |
| `service.type` | Service type | `ClusterIP` |
| `service.port` | Service port | `8000` |
| `ingress.enabled` | Create Ingress | `false` |
| `ingress.trustedProxies` | Sets `FORWARDED_ALLOW_IPS` when ingress is enabled | `"*"` |
| `persistence.enabled` | PVC for `/app/logs` (application log and audit JSONL) | `true` |
| `persistence.size` | Logs PVC size | `5Gi` |
| `postgresql.enabled` | Deploy Bitnami Postgres subchart | `true` |
| `externalDatabase.url` | Async SQLAlchemy URL when subchart disabled | `""` |
| `externalDatabase.existingSecret` | Secret holding `OPSMENDER_DATABASE_URL` | `""` |
| `config.*` | Plain env vars (rendered into ConfigMap) | see `values.yaml` |
| `secrets.*` | Sensitive env vars (rendered into Secret) | see `values.yaml` |
| `existingSecret.name` | Use an existing Secret instead of `secrets.*` | `""` |
| `extraEnv` | Extra env vars passed to the container | `[]` |
| `envFrom` | Extra ConfigMap/Secret refs | `[]` |
| `probes.*` | Liveness/readiness probe tuning | enabled |
| `resources` | Container resource requests/limits | 250m/512Mi → 1/1Gi |
| `autoscaling.enabled` | Enable HPA on CPU | `false` |

`config.*` keys map 1:1 to OpsMender environment variables (see [.env.example](../../../.env.example)). Anything not in `config.*` or `secrets.*` can be added through `extraEnv` / `envFrom`.

## Required secrets

| Key | Notes |
|-----|-------|
| `OPSMENDER_JWT_SECRET` | **Auto-generated on first install** (64-char random) and preserved across `helm upgrade`. Override only if you need to pin a specific value (e.g. mirroring another deployment) or supply one via `existingSecret`. |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `AZURE_OPENAI_API_KEY` / `DASHSCOPE_API_KEY` (Qwen) / `DEEPSEEK_API_KEY` / `MOONSHOT_API_KEY` (Kimi) | Required only for the chosen `OPSMENDER_MODEL_PROVIDER`. |

To use a pre-existing Secret instead of rendering one, set `existingSecret.name=my-secret`. Its keys must match the env var names above.

## Lint / template / dry-run

```bash
helm lint ./deploy/helm/opsmender
helm template opsmender ./deploy/helm/opsmender --debug
helm install opsmender ./deploy/helm/opsmender --dry-run --debug
```

## Uninstall

```bash
helm uninstall opsmender -n opsmender
kubectl delete pvc -n opsmender -l app.kubernetes.io/instance=opsmender   # bundled Postgres + logs
```
