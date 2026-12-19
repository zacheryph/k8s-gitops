# k8s-gitops

Flux v2 GitOps state for a 3-node k0s homelab cluster. GitHub Actions validates changes, and Flux reconciles `main` to the cluster.

## Architecture

```
bootstrap/          Flux bootstrap and the reconciliation dependency graph
├── flux-system/    Flux controllers + GitRepository pointing at this repo
├── kustomization.yaml  Registers child scopes and applies shared defaults
├── <component>.yaml   → component directory under core/ or platform/
└── services-*.yaml    → one directory per service group under services/
```

`dependsOn` connects each scope to the components it uses. For example, `gateway` waits for `envoy-gateway`, and `gateway-observability` waits for `gateway`, `grafana`, and `prometheus-stack`.

1. **`core/`** — Cluster infrastructure: cert-manager, Longhorn (storage), MetalLB (load balancing), k8tz, reloader, external-snapshotter, plus operators (CloudNativePG, Dragonfly, Grafana operator, Strimzi Kafka) and a read-only ServiceAccount for cluster introspection.

2. **`platform/`** — Shared services: PostgreSQL 18 (CNPG), Kafka (Strimzi), Garage (S3-compatible object storage), Envoy Gateway + Gateway API, Prometheus/Grafana/Loki/Alloy monitoring stack, Pocket ID (OIDC), ExternalDNS (AdGuard Home + Cloudflare), and [Knative Serving, Eventing and Functions](platform/knative/README.md).

3. **`services/<group>/`** — One Flux Kustomization per group. All five groups rely on `cluster-secrets`, `gateway`, and `repositories`. Each lists its additional dependencies in `bootstrap/services-*.yaml`.
   - `automation/` — Home Assistant, Frigate NVR, Z-Wave JS, OpenClaw
   - `development/` — Forgejo and Paseo
   - `general/` — Vaultwarden, Actual Budget
   - `immich/` — Immich photo management
   - `media/` — Plex, Sonarr, Radarr, SABnzbd

Component and service scopes inherit `prune: false`, so their resources are retained when removed from Git. The root `flux-system` Kustomization prunes removed bootstrap objects, including child Kustomizations.

## Secrets

Managed with [SOPS](https://github.com/getsops/sops) (PGP encryption) and Flux variable substitution:

- **`config/secrets.yaml`** — SOPS-encrypted `cluster-secrets` Secret containing `${VARIABLES}` substituted at apply time (domain names, IPs, credentials, API keys).
- **`platform/garage/s3-keys.yaml`** — SOPS-encrypted S3 credentials for Garage.
- **`scripts/cluster-secrets`** — Helper for managing `cluster-secrets` keys without hand-editing SOPS.
- **`scripts/garage-creds`** — Helper for managing Garage S3 credentials.

Manifests reference variables as literal `${CLUSTER_DOMAIN}`, `${LOAD_BALANCER_*}`, `${POSTGRES_ADDRESS}`, etc. Flux resolves them from `cluster-secrets` at apply time.

## Conventions

- **One file per app** — Everything for a workload lives in a single YAML file: PVC, HelmRelease, and any extras. Add it to the directory's `kustomization.yaml`.
- **bjw-s `app-template` chart** — Most apps use the community [app-template](https://github.com/bjw-s/helm-charts) via `chartRef` to a shared `OCIRepository`. Follow an existing service file for the shape: `controllers` → `containers` → `service` → `route` → `persistence`.
- **Gateway API for ingress** — `route:` blocks (or standalone HTTPRoutes) with Gateway API parents, not the legacy Ingress resource.
- **Image tags pinned to digests** — [Renovate](https://docs.renovatebot.com/) manages version bumps via `.github/renovate.json5`. Don't hand-edit image versions.
- **Conventional commits** — `feat(<area>): description` / `fix(<area>): description` / `chore(deps): description`.
- **YAML language server comments** — Every file starts with `# yaml-language-server: $schema=...` for editor support.

## Validation

Run `task validate` with Task, uv, and the Flux CLI installed. Use the Flux version in `bootstrap/flux-system/gotk-components.yaml` to match CI. Run `task validate BASE_REF=origin/main` to compare the current working tree with the rendered inventory on `origin/main`.

The **GitOps validation** job builds from `bootstrap/` offline. It checks YAML keys, duplicate Kubernetes objects, Flux source references, and missing or circular dependencies in Flux Kustomizations and HelmReleases. On PRs, the Actions run summary lists added and removed objects, Flux ownership moves, and changes to prune and deletion policies. Removals create a warning annotation and the check can still pass.

The inventory describes desired state. Actual deletion depends on Flux's live inventory and deletion policies. The build skips cluster-backed substitutions and does not render Helm chart workloads.

## Operations

Backups (to B2; NFS is never backed up) are
described in [docs/backups.md](docs/backups.md), including restore steps.

To move an app to a smaller Longhorn PVC while updating its GitOps declaration,
use [`scripts/downsize-volume`](scripts/downsize-volume) and follow the
[volume downsizing runbook](docs/volume-downsize.md).

The cleanup for Crossplane, Purko, ZeroClaw, Mattermost, and ErsatzTV is documented in the [service retirement record](docs/service-retirement.md).

```sh
# Validate a component renders
kubectl kustomize core/cert-manager/

# Force Flux to reconcile immediately
flux reconcile kustomization <name> --with-source

# Debug stuck releases
flux get kustomizations
flux get helmreleases -A

# Edit SOPS-encrypted secrets
sops config/secrets.yaml
```

## Cluster Provisioning

Node OS configuration lives in `config/ubuntu/` (sysctl, kernel modules) and is applied with `config/ubuntu/apply.sh`. Cluster provisioning uses k0sctl with `config/cluster.yaml`.
