# In-cluster homelab agent configuration

Run this **inside the homelab agent pod** from a permanent checkout of `k8s-gitops`, then start a new agent session to load the instructions.

```sh
./config/homelab/install.sh
kubectl get pods -n development
```

The installer requires `kubectl` and the pod's mounted service-account token, namespace, and CA. It adds and selects `homelab-in-cluster` in `~/.kube/config` or the single file named by `KUBECONFIG`, keeping other contexts available. The context uses the internal Kubernetes API, defaults to the pod's namespace, and reads the token from its mounted file as Kubernetes rotates it. Access follows the pod's existing RBAC. For a machine outside the cluster, see [cluster provisioning](../../README.md#cluster-provisioning) and the repo's `task kubeconfig`.

| Client | Instructions | Skills |
| --- | --- | --- |
| Shared | `~/.agents/AGENTS.md` | `~/.agents/skills/` |
| Codex | `~/.codex/AGENTS.md` | `~/.codex/skills/` |
| Claude Code | `~/.claude/CLAUDE.md` | `~/.claude/skills/` |

These links point to [AGENTS.md](AGENTS.md) and the directories under [skills/](skills/). The installer leaves conflicting instruction and skill paths in place. Rerun it to link newly added skills.

## Publishing

The [publish](skills/publish/SKILL.md) skill uploads to the `preview` Garage bucket, served as a website on the home network without login. The devbox reads its key and URLs from `/etc/publish/`, which [paseo.yaml](../../services/development/paseo.yaml) fills from the `hermes` Garage key. To replace it, add a key with `scripts/garage-creds add <name>`, grant it `preview` in [bootstrap-config.yaml](../../platform/garage/bootstrap-config.yaml), and change the two `S3_HERMES_*` properties in `paseo.yaml`.
