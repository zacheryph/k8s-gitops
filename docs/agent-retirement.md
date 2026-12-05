# Retire Hermes, Signal, and bb

The cleanup PR removes the temporary scopes and receipt manifests after the
verification below. The root `flux-system` scope prunes the Kustomizations;
their `WaitForTermination` deletion policies collect their remaining inventory.
Verify actual resources and storage afterward as well. The commands below for
the retirement scopes apply before the cleanup PR is merged.

This is a two-stage retirement. The first PR moves their existing manifests
into three pruning Flux Kustomizations, without removing the running Helm
releases. Signal was already removed from the automation build; its HelmRelease
is adopted with `suspend: true` so an absent release is not installed again.
The shared parent scopes keep pruning disabled.

After merging this first stage, reconcile `flux-system`, `core`,
`services-automation`, and `services-development`, then reconcile the three
`retire-*` scopes. Before merging the removal PR, verify each scope is Ready
at the adopted revision and inspect its inventory with `flux tree kustomization`:

```sh
flux reconcile kustomization flux-system --with-source
flux reconcile kustomization core
flux reconcile kustomization services-automation
flux reconcile kustomization services-development
flux reconcile kustomization retire-agent-access
flux reconcile kustomization retire-agents
flux reconcile kustomization retire-bb
flux tree kustomization retire-agent-access
flux tree kustomization retire-agents
flux tree kustomization retire-bb
```

Confirm the inventories include the Hermes viewer ServiceAccount, cluster
roles and bindings, Routine key Secret, Hermes HelmRelease, GitRepository and
Secret, Signal HelmRelease, and bb HelmRelease, Secret, PVC, Ingress and
NetworkPolicy. Verify the parent inventories no longer contain those objects.
If an adoption failed or an object is missing, resolve that before removal.
The Signal HelmRelease may be newly created but suspended; its Helm controller
must not install a release during this stage.

The follow-up PR removes the adopted objects from these scopes. Deleting the
HelmReleases triggers Helm uninstall; PVCs may contain user data. Capture any
needed data and PV/Longhorn volume handles before merging. Helm-managed PVCs,
retained PVs, backups, external OIDC/Tailscale/GitHub credentials, and SOPS
variables may require separate cleanup. Do not delete shared namespaces,
repositories, backups, or other applications. Verify actual resources and Helm
uninstalls after reconciliation; a Ready scope alone is not proof of cleanup.

## Removal stage

After the adoption checks above pass, merge this removal stage and reconcile
`retire-agents`, `retire-bb`, and `retire-agent-access`. Each scope keeps a
receipt ConfigMap so it has a non-empty desired inventory. Check that the
previously captured objects, Helm releases and workloads are actually gone.
A suspended Signal HelmRelease still needs its Helm finalizer to finish the
uninstall. Inspect PVCs, PVs and Longhorn volumes separately; Helm and storage
reclaim policies can retain data. Once confirmed, merge the cleanup PR to remove the receipt scopes. The shared devbox image and Paseo remain; bb's
package in that image is not a deployed bb service.
