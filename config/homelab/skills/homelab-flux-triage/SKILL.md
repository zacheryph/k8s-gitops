---
name: homelab-flux-triage
description: Diagnose unhealthy Flux Kustomizations, HelmReleases, and their workloads from inside the k0s homelab.
---

# Triage homelab Flux

Use the default in-cluster context. Start with `flux get kustomizations` or `flux get helmreleases -A` when the owner is unclear. Resolve the failing Kustomization's `spec.path` and `dependsOn` against `bootstrap/` in the GitOps checkout. Follow dependency failures upstream before investigating workloads.

For a HelmRelease, check the chart source, release conditions, and workload events and logs. Compare the live applied revision with the intended commit to distinguish a pending reconciliation from a failed rollout. Keep triage read-only and route persistent fixes through GitOps.

Report the failing resource, the condition or event that explains it, and the owning manifest.
