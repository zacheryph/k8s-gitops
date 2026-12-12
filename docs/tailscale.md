# Tailscale Kubernetes operator

This installs a shared operator, not a subnet router or a public ingress.
Existing application routes and router configuration are unchanged.

## Before installing

Merge these tag owners into your existing tailnet policy:

```json
{
  "tagOwners": {
    "tag:k8s-operator": [],
    "tag:k8s": ["tag:k8s-operator"]
  }
}
```

Create an OAuth client tagged `tag:k8s-operator`, with write access to
General/Services, Devices/Core and Keys/Auth Keys, as described in the
[operator installation guide](https://tailscale.com/docs/kubernetes-operator/install-operator).
Store its credentials using the existing encrypted cluster-secrets workflow:

```sh
scripts/cluster-secrets set TAILSCALE_OAUTH_CLIENT_ID
scripts/cluster-secrets set TAILSCALE_OAUTH_CLIENT_SECRET
```

No tailnet DNS suffix or Tailscale-managed HTTPS certificates are required
for the custom-domain Envoy approach. API server proxy mode is disabled.

## Verify before exposing any workloads

```sh
flux reconcile kustomization tailscale --with-source
flux get helmreleases -n tailscale
kubectl -n tailscale get pods
kubectl get crd proxyclasses.tailscale.com
```

Confirm the operator is Ready and the `tailscale-operator` machine appears
in the tailnet with the expected tag. Review access grants before adding
any workload exposure; existing wildcard grants may permit unintended access.
