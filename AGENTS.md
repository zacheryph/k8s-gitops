# k8s-gitops

This repository is the Flux v2 desired state for the k0s homelab. Flux reconciles `main` from `bootstrap/`. Use `bootstrap/kustomization.yaml` and the child Flux Kustomizations' `spec.path` and `dependsOn` to find the owner of a resource. Infrastructure lives in `core/`, shared services in `platform/`, and apps in `services/<group>/`.

## Changes and validation

- Run `task validate BASE_REF=origin/main` for offline validation and a rendered inventory diff. Use `task validate` when the base ref is unavailable. See [README.md](README.md) for tooling and validation scope.
- Keep one manifest file per app and list it in the group's `kustomization.yaml`. Add platform dependencies in `bootstrap/services-<group>.yaml`. Register new Flux scopes in `bootstrap/kustomization.yaml` and follow adjacent scopes for the layer defaults label and HelmRelease defaults component.
- For apps, follow an existing bjw-s `app-template` release such as [Vaultwarden](services/general/vaultwarden.yaml). Use Gateway API `HTTPRoute`s via `gateway/external`. Set `strategy: Recreate` for a single-replica app using a ReadWriteOnce volume.
- Keep YAML schema comments, digest pins, and Renovate annotations consistent with neighboring files. Use scoped conventional commits.
- Flux fills literal `${VAR}` placeholders from `cluster-secrets`. Use `scripts/cluster-secrets` or SOPS for [config/secrets.yaml](config/secrets.yaml), and `scripts/garage-creds` for encrypted Garage keys. Never commit plaintext credentials.
- Shared scopes default to `prune: false`. Preserve `kustomize.toolkit.fluxcd.io/prune: disabled` on stateful and cluster-critical resources, and check ownership and deletion policy before moving or removing a scope. The root scope prunes removed bootstrap objects.

## Operations

Live commands require credentials for the homelab. Use the configured access for your environment. For the in-cluster agent setup, see [config/homelab/README.md](config/homelab/README.md).

Runbooks cover [Longhorn backups and PVC opt-outs](docs/backups.md), [PostgreSQL backups](docs/backups-postgres.md), [database roles](platform/database/README.md), [service retirement](docs/service-retirement.md), or [other operations](README.md#operations).
