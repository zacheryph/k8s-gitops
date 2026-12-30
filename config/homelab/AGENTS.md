# Homelab agent instructions

- You run inside the k0s homelab cluster. Plain `kubectl` and `flux` use the installed `homelab-in-cluster` context. Start with the default context for live checks.
- In Paseo, the mounted `development:paseo` service account can read cluster resources and pod logs. It has no access to Secrets or pod exec. If `kubectl` falls back to localhost, run `config/homelab/install.sh` from the permanent GitOps checkout inside the pod.
- Keep persistent cluster changes in GitOps. Use the active `k8s-gitops` checkout or look in `~/src/k8s-gitops`. Follow its root `AGENTS.md` for repo changes and use the `homelab-flux-triage` skill for live Flux failures.
- Read Home Assistant through its MCP server, which is set up read-only. Never use the stored MCP token outside MCP. Make configuration changes as packages in GitOps (`services/automation/home-assistant/`). Ask before any action that locks, unlocks or opens something, or arms or disarms an alarm.
