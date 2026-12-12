# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

Flux v2 GitOps state for a 3-node k0s homelab cluster (`k0s-inwin`, nodes at 10.72.13.11–13). GitHub Actions validates pull requests. Flux watches `main` and applies merged changes.

## Common commands

```sh
# Validate the Flux graph and rendered inventory before committing
task validate BASE_REF=origin/main

# Force Flux to pick up a pushed change immediately
flux reconcile kustomization <name> --with-source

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

## Flux reconciliation

`bootstrap/flux-system/gotk-sync.yaml` points Flux at `./bootstrap`, which declares Flux `Kustomization` scopes and orders them with `dependsOn`:

1. **`core/`** — per-component Kustomizations for cluster infrastructure: cert-manager, Longhorn (storage), MetalLB, k8tz, reloader, external-snapshotter, tofu-controller (`tofu-system`, see `docs/tofu-controller.md`; its runner pods run Terraform, so their RBAC is namespace-scoped there), plus `core/operators/` (CloudNativePG, Barman Cloud, Dragonfly, Strimzi), `core/operators-observability/` (Grafana operator) and `core/repositories/` (the shared `app-template` OCIRepository in `flux-system`).
2. **`platform/`** — `envoy-gateway` installs the controller before `gateway` applies the Gateway API resources. `dns`, `garage`, `prometheus-stack`, and `security` wait for the external Gateway to be programmed. The `prometheus-stack` scope establishes the monitoring namespace and CRDs for the monitoring consumers. Grafana, the metrics exporters, Loki and Alloy each have dedicated scopes. `gateway-observability` waits for Gateway, Grafana, and Prometheus. `database-namespace` owns the shared PostgreSQL and Kafka namespace. `postgresql` checks the CNPG cluster before its dependent service groups reconcile. `kafka` manages the Strimzi cluster, broker pool, and topics, with a health check on the Kafka cluster. `security` manages Pocket ID, Octo STS, and the OIDC SecurityPolicy controller in `controllers/oidc-policy/`.
3. **`services/<group>/`** — one Flux Kustomization per application group in `bootstrap/`. Each group uses `cluster-secrets`, `gateway`, and `repositories`. The group manifests declare other dependencies where used, including `longhorn` for volumes, `postgresql` for databases, and `security` for Pocket ID and OIDC policies.

Component and service scopes inherit SOPS decryption via `sops-gpg` and `postBuild.substituteFrom` via the `cluster-secrets` Secret. Flux substitutes literal `${VAR}` strings such as `${CLUSTER_DOMAIN}` and `${POSTGRES_ADDRESS}` at apply time. Add new variables to the SOPS-encrypted `config/secrets.yaml`, which `core/cluster-secrets/kustomization.yaml` includes.

**`prune: false` on shared layers**: deleting a file from git does NOT delete the resource from the cluster. Anything whose deletion would destroy data or take down cluster-wide function (Namespaces, PVCs/PVs, the CNPG `Cluster`/`ObjectStore`, Kafka, Dragonfly, wildcard Certificates, and the HelmReleases for longhorn, cloudnative-pg, plugin-barman-cloud, strimzi, garage, zwave-js-ui, metallb, cert-manager) is annotated `kustomize.toolkit.fluxcd.io/prune: disabled`, so layers can move to `prune: true` later without those being collectable. Put the same annotation on any new object of those kinds. SOPS-encrypted objects (e.g. `cluster-secrets`) can only be annotated by editing them with `sops`, since the MAC covers unencrypted metadata too. The root `flux-system` scope uses pruning. Final retirement removes the five temporary scopes through their existing live `WaitForTermination` deletion policies; Crossplane's final namespace/source are collected from its saved inventory.

`bootstrap/service-retirement.yaml` is a one-time Purko namespace deletion Job with permissions limited to that namespace and reading Purko's old HelmRelease. Keep its completed Job as a receipt until cleanup is verified; do not add a TTL that would cause Flux to recreate it every sync. It is excluded from Renovate because Job pod templates are immutable. Follow `docs/service-retirement.md` for verification and removal of the Job/RBAC afterward. Retained CRDs, Longhorn data, and manually managed database/credentials need explicit cleanup. Preserve the shared `operators-system`, `automation`, and `media` namespaces and shared storage.

## Conventions

- **One file per app** containing its PVCs, chart source when needed, HelmRelease, and related resources. Add the file to the service group's `kustomization.yaml`. If the app uses another platform component, add the corresponding dependency to `bootstrap/services-<group>.yaml`.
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
