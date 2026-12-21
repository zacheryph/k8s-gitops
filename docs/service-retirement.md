# Service retirement

The root `flux-system` Kustomization prunes removed bootstrap resources. Shared
component and service Kustomizations default to `prune: false`, so removing an
app from a shared build leaves its live resources behind.

## Retire a service

1. Identify the owning Flux scope and inspect its live inventory. Record the
   HelmRelease, chart source, dedicated namespaces, custom resources, PVCs,
   PVs and their CSI volume handles.
2. Use a dedicated pruning scope or a narrowly scoped cleanup Job to remove
   the retired resources through GitOps. Keep shared scope pruning policies
   intact. Verify resource adoption before removing a dedicated scope.
3. Delete custom resource instances while their operator is running so its
   finalizers can finish. Wait for the HelmRelease uninstall before removing
   the operator's chart source, dedicated namespace or CRDs. Check that no
   other instances use those CRDs.
4. Explicitly collect the retired service's storage, including retained PVs,
   Longhorn volumes, snapshots and any dedicated backups, according to the
   retirement's data retention requirements.

## Verify cleanup

Check the actual resources as well as the Flux applied revision and inventory.
`WaitForTermination` is bounded by a timeout, and `kubectl get all` omits many
resource types. Inspect dedicated namespaces, Helm releases, cluster RBAC,
webhooks, CRDs, PVCs and PVs. Match Longhorn volumes and backups to the recorded
CSI handles. Resolve any stuck finalizers through their owning controller.

After a one-time cleanup Job reaches `Complete` and its intended deletions are
verified, remove the Job, its RBAC, ServiceAccount, bootstrap resource entry
and any associated Renovate ignore. The root scope prunes those objects on its
next successful reconciliation.

For external resources, check retired DNS hostnames, dedicated database roles
and databases, OIDC clients, SOPS variables and external credentials. Shared
namespaces, storage, chart sources and backup archives may serve other apps.

## Previous retirements

Crossplane, Purko, ZeroClaw, Mattermost, ErsatzTV, Hermes, Signal and bb have
been removed from GitOps, and the temporary retirement scopes are gone. The
Purko namespace cleanup completed on 2026-11-28. OpenClaw's instance, operator,
namespace, CRDs, storage and Longhorn backup cleanup completed on 2026-12-21.

As of 2026-12-21, the retirement namespaces and HelmReleases for Crossplane,
Purko, Mattermost and OpenClaw are absent. Crossplane and Purko CRDs still exist,
and their instance inventories require verification before any CRD removal.
The Mattermost database and role, external credentials and any retained external
data require their own checks. OpenClaw's two unused SOPS variables
(`OPENCLAW_OWNER_SLACK_ID` and `OPENCLAW_HOOKS_TOKEN`) and dedicated 1Password
item also require separate credential cleanup.

The earlier service retirement steps are recorded in PRs
[3756](https://github.com/zacheryph/k8s-gitops/pull/3756),
[3758](https://github.com/zacheryph/k8s-gitops/pull/3758),
[3759](https://github.com/zacheryph/k8s-gitops/pull/3759), and
[3762](https://github.com/zacheryph/k8s-gitops/pull/3762). OpenClaw was retired
in [3990](https://github.com/zacheryph/k8s-gitops/pull/3990).
