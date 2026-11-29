# Private shared Envoy data plane

The Gateway, GatewayClass and EnvoyProxy named `tailscale` provide a
single shared Envoy replica with a ClusterIP Service. The platform owns
the Gateway; application ingress configuration is separate. No
LoadBalancer, external DNS record, authentication provider, or application
route is created by this configuration.

The Gateway accepts ListenerSets in its own `gateway` namespace. Gateway
API currently requires a base listener; port 9080 is reserved for that
purpose and has no application route. The default-deny ingress policy
applies to this data plane only. It intentionally admits no traffic;
each application must supply its own explicit ingress policy.

For each independently authorized application, allocate a unique
unprivileged listener port, attach its HTTPRoute to that listener only,
and expose just that port through a separate Service. The Service can
map external port 443 to the allocated listener port. Application-specific
policy must allow only its authorized ingress peers on that port. Never
share a listener port across different authorization groups, and do not
add unrestricted ingress policies to this data plane. Reuse the existing
TLS certificates in the gateway namespace. Future applications must
also isolate their own backends.

See the [Envoy Gateway ListenerSet documentation](https://gateway.envoyproxy.io/v1.10/tasks/traffic/listener-sets/).

## Verification

```sh
kubectl get crd listenersets.gateway.networking.k8s.io
kubectl -n gateway get gateway tailscale
kubectl -n gateway get pods,svc -l gateway.envoyproxy.io/owning-gateway-name=tailscale
kubectl -n gateway get networkpolicy tailscale-default-deny
```

Verify the Gateway is Accepted and Programmed, the Envoy Service is
ClusterIP-only, and no external address or NodePort is allocated.
Verify the CNI enforces the default-deny policy. Health probes from
the local node are not blocked by standard Kubernetes NetworkPolicy.
Metrics scraping requires an explicit, appropriately scoped allow
policy if desired. No change to the existing external Gateway.
