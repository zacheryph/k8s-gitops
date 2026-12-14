# Homelab agent instructions

- For homelab infrastructure work, use the current GitOps checkout when one is available. The usual checkout on this host is `~/src/k8s-gitops`. Read its `CLAUDE.md` for repository conventions and use `task validate` for offline manifest validation.
- The repository manages the `k0s-inwin` cluster. Before issuing live commands, check which kubeconfig context targets it and pass that context explicitly. The repository's `task kubeconfig` uses the name `k0s-cluster`.
- Keep persistent cluster changes in GitOps. Flux reconciles changes merged to `main`. Use the `homelab-flux-triage` skill to investigate live reconciliation and workload failures.
