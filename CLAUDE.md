# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

Flux v2 GitOps state for a 3-node k0s homelab cluster (`k0s-inwin`, nodes at 10.72.13.11–13). There is no build or test suite — Flux watches `main` and applies whatever merges. Changes take effect by committing and pushing, then waiting for (or forcing) reconciliation.

Note: README.md's "Cluster" section is outdated (describes an old k3s/rook-ceph layout). The actual structure is below.

## Common commands

```sh
# Validate a kustomize layer renders before committing
kubectl kustomize core/cert-manager/  # or platform/, services/media/, etc.

# Force Flux to pick up a pushed change immediately
flux reconcile kustomization <cert-manager|platform|services-media|...> --with-source

# Debug a stuck release
flux get kustomizations
flux get helmreleases -A

# Edit the (only) SOPS-encrypted file; PGP keys are in .sops.yaml
sops config/secrets.yaml

# Manage cluster-secrets keys without hand-editing SOPS (value from stdin if omitted)
scripts/cluster-secrets set|get|list|remove <KEY>

# Manage garage S3 credentials in platform/garage/s3-keys.yaml
scripts/garage-creds add|list|show|remove <name>

# Octo STS broker credentials (key stays in the security namespace)
scripts/octo-sts setup|show|update-key

# Cluster provisioning / upgrades (k0sctl config)
k0sctl apply --config config/cluster.yaml
```

## Architecture: Flux layering

`bootstrap/flux-system/gotk-sync.yaml` points Flux at `./bootstrap`, which declares Flux `Kustomization` scopes and orders them with `dependsOn`:

1. **`core/`** — per-component Kustomizations for cluster infrastructure: cert-manager, Longhorn (storage), MetalLB, k8tz, reloader, external-snapshotter, tofu-controller (`tofu-system`, see `docs/tofu-controller.md`; its runner pods run Terraform, so their RBAC is namespace-scoped there), plus `core/operators/` (CloudNativePG, Barman Cloud, Dragonfly, Strimzi), `core/operators-observability/` (Grafana operator) and `core/repositories/` (the shared `app-template` OCIRepository in `flux-system`).
2. **`platform/`** — `envoy-gateway` installs the controller before `gateway` reconciles the Gateway API resources. The `dns`, `garage`, `prometheus-stack`, `security`, and shared `platform` Kustomizations wait for the external Gateway to be programmed. `dns` manages ExternalDNS for AdGuard Home and Cloudflare. `garage` also waits for Longhorn and manages object storage, its web UI, and the bucket bootstrap Job. `prometheus-stack` establishes the monitoring CRDs before `alloy`, `postgresql`, and the shared `platform` scope apply monitoring resources. `alloy` waits for Loki's logging backend. `database-namespace` owns the namespace shared by PostgreSQL and Kafka. `postgresql` checks the CNPG cluster before its dependent services reconcile. `kafka` manages the Strimzi cluster, broker pool, and topics, with a health check on the Kafka cluster. `security` manages Pocket ID, Octo STS, and the OIDC SecurityPolicy controller in `controllers/oidc-policy/`. The shared scope manages `gateway/observability/`, Grafana, and metrics exporters.
3. **`services/<group>/`** (each depends on `platform` and has one Flux Kustomization in `bootstrap/`) — workloads include `automation/` (frigate, home-assistant, zwave-js), `development/` (forgejo, paseo), `general/` (vaultwarden, unifi, actual), `immich/`, and `media/` (plex, sonarr, radarr, sabnzbd). Automation, development, general, and Immich also depend on `postgresql`. Automation, development, and media also depend on `security`.

All layers decrypt with SOPS (`sops-gpg` secret) and run `postBuild.substituteFrom` the `cluster-secrets` Secret — manifests reference `${CLUSTER_DOMAIN}`, `${LOAD_BALANCER_*}`, `${POSTGRES_ADDRESS}`, credentials, etc. as literal `${VAR}` strings that Flux substitutes at apply time. New variables go in `config/secrets.yaml` (SOPS-encrypted, included by `core/cluster-secrets/kustomization.yaml`).

**`prune: false` on shared layers**: deleting a file from git does NOT delete the resource from the cluster. Anything whose deletion would destroy data or take down cluster-wide function (Namespaces, PVCs/PVs, the CNPG `Cluster`/`ObjectStore`, Kafka, Dragonfly, wildcard Certificates, and the HelmReleases for longhorn, cloudnative-pg, plugin-barman-cloud, strimzi, garage, zwave-js-ui, metallb, cert-manager) is annotated `kustomize.toolkit.fluxcd.io/prune: disabled`, so layers can move to `prune: true` later without those being collectable. Put the same annotation on any new object of those kinds. SOPS-encrypted objects (e.g. `cluster-secrets`) can only be annotated by editing them with `sops`, since the MAC covers unencrypted metadata too. The root `flux-system` scope uses pruning. Final retirement removes the five temporary scopes through their existing live `WaitForTermination` deletion policies; Crossplane's final namespace/source are collected from its saved inventory.

`bootstrap/service-retirement.yaml` is a one-time Purko namespace deletion Job with permissions limited to that namespace and reading Purko's old HelmRelease. Keep its completed Job as a receipt until cleanup is verified; do not add a TTL that would cause Flux to recreate it every sync. It is excluded from Renovate because Job pod templates are immutable. Follow `docs/service-retirement.md` for verification and removal of the Job/RBAC afterward. Retained CRDs, Longhorn data, and manually managed database/credentials need explicit cleanup. Preserve the shared `operators-system`, `automation`, and `media` namespaces and shared storage.

## Conventions

- **One file per app**, containing everything for that app: PVC(s), OCIRepository (if not app-template), HelmRelease, and any extras. Add the file to the directory's `kustomization.yaml`.
- Most apps use the **bjw-s `app-template`** chart via `chartRef: {kind: OCIRepository, name: app-template, namespace: flux-system}`. Follow an existing service file (e.g. `services/general/vaultwarden.yaml`) for the shape: `controllers` → `containers` → `service` → `route` → `persistence`.
- **Shared Flux defaults** come from `bootstrap/kustomization.yaml` for child Kustomizations labeled `gitops.routine.sh/layer-defaults: enabled`. Add new children to its `resources` list and opt in with that label.
- **HelmRelease defaults** come from `components/helmrelease-defaults`: `maxHistory`, `crds: CreateReplace` on install/upgrade, unlimited install retries, and rollback with 3 retries on upgrade. Reference this component from the `kustomization.yaml` of any new layer that reconciles HelmReleases.
- **Ingress is Gateway API**, not Ingress: app-template `route:` blocks (or standalone HTTPRoutes) with `parentRefs: [{name: external, namespace: gateway}]` and hostnames under `*.${CLUSTER_DOMAIN}`.
- Every YAML document carries a `# yaml-language-server: $schema=...` comment directly above its `apiVersion:` (the first document's goes on line 1 of the file). Source is `https://kubernetes-schemas.pages.dev/<group>/<kind>_<version>.json` (core kinds: `/v1/<kind>.json`); the exceptions are the bjw-s schema for app-template HelmReleases and schemastore for kustomize `Kustomization`s. SOPS-encrypted files are left alone.
- Image tags are pinned to digests; **Renovate** (`.github/renovate.json5`) manages bumps. Don't hand-edit versions unless asked.
- Don't write version numbers into comments; they drift (the pin itself is the source of truth).
- Commit messages are conventional commits scoped to the area: `feat(core): ...`, `fix(frigate): ...`, `chore(deps): ...`.
- **Backups** (`docs/backups.md`): every Longhorn PVC is backed up to B2 by default. Regenerable data (metrics, logs, caches, dev data) should opt out with the labels `recurring-job.longhorn.io/source: enabled` + `recurring-job-group.longhorn.io/no-backup: enabled`. NFS (NAS) data is never backed up by the cluster.
- Single-replica apps on a ReadWriteOnce volume set `strategy: Recreate` so the new pod isn't stuck behind the old pod's attachment.
- Postgres roles/databases are created manually (not GitOps) — see `platform/database/README.md` for the SQL.
- `images/<name>/` holds Dockerfiles for images built in this repo (like `controllers/`, each has a workflow in `.github/workflows/` that pushes to GHCR and opens a digest-bump PR). Tool versions are `ARG`s with `# renovate:` comments.
- `config/ubuntu/` is host-level OS config (sysctl, kernel modules) applied to nodes via `config/ubuntu/apply.sh`, outside Kubernetes.
