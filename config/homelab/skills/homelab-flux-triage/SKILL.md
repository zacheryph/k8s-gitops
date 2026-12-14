---
name: homelab-flux-triage
description: Diagnose a stuck Flux Kustomization, HelmRelease, or Flux-managed workload on the k0s homelab using read-only cluster queries.
---

# Triage homelab Flux

1. Confirm the kubeconfig context for `k0s-inwin` using `kubectl config get-contexts`. The GitOps Taskfile calls it `k0s-cluster`. If the target is unclear or inaccessible, report that and use the checked-out manifests for offline diagnosis.
2. Pass `--context "$context"` on every live command. Start with the affected Flux resource and its conditions. Use `flux get kustomizations -A` and `flux get helmreleases -A` when the scope is unknown. Find the earliest failing dependency in `bootstrap/` and inspect its source or controller events before investigating dependents.
3. Map the failing Kustomization's `spec.path` to the manifests in Git. For a HelmRelease, check the source readiness, release conditions, and the affected workload's events. Compare the live revision with the intended commit so a pending reconciliation is distinguishable from a failed rollout.
4. Report the failing resource, the relevant condition or event, and the manifest path that owns it. Keep triage read-only and route any persistent fix through GitOps.
