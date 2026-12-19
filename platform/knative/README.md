# Knative

Flux installs the Knative Operator, Serving, Eventing, Tekton Pipelines, the
Functions middleware operator, Redis Streams sink, and Prometheus monitors.
The platform uses the existing Envoy Gateway controller, cert-manager, Kafka
and Longhorn.

## Decisions for the draft PR

| Decision | Proposed configuration / placeholder |
| --- | --- |
| Serving domain | `knative.${CLUSTER_DOMAIN}`. URLs are `<service>.<namespace>.knative.<cluster-domain>`. |
| External access | LAN/Tailscale via AdGuard DNS and a new MetalLB address. **TODO:** confirm whether any function routes should be public and how the new gateway would receive Internet traffic. |
| TLS | Existing `letsencrypt` ClusterIssuer (DNS-01), individual certs managed by Knative. **TODO:** confirm whether to enforce HTTPS-only and whether namespace wildcard certificates are preferred. |
| Kafka | Existing `kafka-development` internal listener, 3 partitions and replication factor 3 for new default brokers/channels. **TODO:** confirm partitions, retention, and whether to use a separate Kafka cluster or TLS/SASL credentials. |
| Function registry | **TODO:** `<registry-host>/<owner-or-project>` (e.g. GHCR, Forgejo package registry, or another OCI registry). Confirm push/pull permissions, registry TLS trust, and image visibility. |
| Function sources | **TODO:** `<git-repository-url>` and any build/deploy credentials. Private source and registry secrets should be namespace-scoped and provisioned through the existing secret workflow. |
| Middleware updates | Disabled globally. **TODO:** confirm whether functions should opt into operator-driven rebuilds automatically. |
| Additional event sources | GitHub, GitLab, Redis, RabbitMQ, Ceph and Kafka adapters installed. **TODO:** provide endpoints and credentials for each actual integration. |

The registry, source repositories and credentials are per function. Create them
through GitOps when the intended namespace and registry are known. No dummy
credentials or workload resources are applied.

## Reconciliation

- `knative-operator` installs the pinned operator release (v1.24.2, with the
  bundled 1.24.0 Serving and Eventing manifests).
- `knative-gateway` creates two dedicated Envoy Gateway API gateways. The
  external gateway uses a MetalLB LoadBalancer and the local gateway uses a
  ClusterIP Service. Knative generates HTTPRoutes and adds HTTPS listeners and
  ReferenceGrants dynamically for certificates. The existing
  `gateway/external` continues to handle the other applications.
- `knative-serving` installs Serving, the Gateway API networking adapter,
  KPA (including scale-to-zero), HPA and built-in cert-manager integration.
  AdGuard ExternalDNS discovers the generated HTTPRoutes. Public Cloudflare
  DNS requires the existing opt-in annotation and appropriate external routing.
- `knative-eventing` installs the Eventing core (including PingSource,
  APIServerSource, ContainerSource, SinkBinding, in-memory channels and
  channel-based brokers), the bundled optional source adapters, and the full
  Kafka broker, channel, source and sink bundle. Kafka is the default for
  generic Broker and Channel resources. Existing development Kafka uses an
  unauthenticated internal listener.
- `tekton-pipelines` installs the controllers and CRDs used by `func deploy
  --remote`. Function builds use the default Longhorn StorageClass.
- `knative-functions` installs func-operator for optional middleware
  lifecycle management. Functions themselves are built by the `func` client
  and deployed as Knative Services.
- `knative-redis-sink` installs the Redis Streams sink in its upstream
  namespace alongside the Redis source adapter.
- `knative-observability` adds Prometheus monitors for the core control
  planes, Kafka data plane and Functions operator.

Kafka, Redis Streams and the channel-based broker remain available as distinct
implementations. RabbitMQ broker infrastructure and KEDA-based Kafka dispatcher
autoscaling would require additional controllers and backing-service choices.
WebSocket event sources can be created as ContainerSources. Source controllers
need no external account until a source is instantiated.

The upstream release URLs are pinned and managed by Renovate. Knative minor
upgrades require coordinating the operator, Serving/Eventing CR versions, Kafka
bundle and monitors. Review the release upgrade notes before changing versions.

## Clients

Install `kn` and `func` on the workstation that has deployment credentials.
For example, using the pinned Linux release binaries on amd64 or arm64:

```sh
arch=$(uname -m)
case "$arch" in x86_64) arch=amd64;; aarch64) arch=arm64;; esac
mkdir -p ~/.local/bin
curl -fsSL "https://github.com/knative/client/releases/download/knative-v1.24.1/kn-linux-$arch" \
  -o ~/.local/bin/kn
curl -fsSL "https://github.com/knative/func/releases/download/knative-v1.24.0/func_linux_$arch" \
  -o ~/.local/bin/func
chmod +x ~/.local/bin/{kn,func}
ln -sfn func ~/.local/bin/kn-func
kn version
func version
```

The Paseo read-only Kubernetes service account is suitable for status checks.
Use a namespace-authorized deployment account to create functions and Tekton
PipelineRuns.

## Verify after deployment

```sh
flux get kustomizations
kubectl -n knative-serving get knativeserving,deployments
kubectl -n knative-eventing get knativeeventing,deployments
kubectl -n gateway get gateways,svc
kubectl -n tekton-pipelines get deployments
kubectl -n func-operator-system get deployments
kubectl -n knative-sinks get deployments
```

For a temporary dedicated test namespace, deploy the upstream event-display
sample, create a default Kafka Broker, deliver a CloudEvent with PingSource
and confirm that a scaled-to-zero service is activated by a Trigger.

```sh
kubectl create namespace knative-smoke
kubectl -n knative-smoke apply -f \
  https://github.com/knative/eventing/releases/download/knative-v1.24.1/event-display.yaml
kn broker create default -n knative-smoke
kn trigger create display --broker default --sink ksvc:event-display -n knative-smoke
kn source ping create heartbeat --schedule "*/2 * * * *" --data '{"hello":"knative"}' \
  --sink broker:default -n knative-smoke
kubectl -n knative-smoke get ksvc,broker,trigger,pingsource,certificate,httproute
kn service describe event-display -n knative-smoke
curl -v "$(kubectl -n knative-smoke get ksvc event-display -o jsonpath='{.status.url}')"
kubectl -n knative-smoke logs -l serving.knative.dev/service=event-display -c user-container --tail=30
```

Check broker and trigger readiness, confirm the broker class is Kafka, check
event logs, and verify the generated route resolves through AdGuard and serves
a trusted certificate. After the PingSource is deleted and the revision idles,
verify that its pods scale to zero.

For a function build, set the selected registry, authenticate the client using
the registry's supported flow, and run a remote deployment from a local
function project.

```sh
export FUNC_REGISTRY='<registry-host>/<owner-or-project>'
func create -l go -t http hello
cd hello
func deploy --remote --namespace knative-smoke --registry "$FUNC_REGISTRY" \
  --remote-storage-class longhorn
kubectl -n knative-smoke get pipelineruns,taskruns,ksvc
func invoke
```

For Git-backed deployments use `func deploy --remote --source <git-repository-url>`
with a committed `func.yaml`. For private registry images, ensure that the
build can push and the revision's ServiceAccount can pull. If opting into
middleware automation, use the Function CR and its per-function
`autoUpdateMiddleware` override.

Delete the test function and smoke resources after verification.

```sh
func delete --namespace knative-smoke
kubectl delete namespace knative-smoke
```

References:

- [Knative Operator](https://knative.dev/docs/install/operator/knative-with-operators/)
- [Gateway API with the operator](https://knative.dev/blog/articles/gateway-api-ingress-with-knative-operator/)
- [Knative Kafka Broker](https://knative.dev/docs/eventing/brokers/broker-types/kafka-broker/)
- [Functions builds](https://knative.dev/docs/functions/building-functions/)
- [Functions middleware operator](https://github.com/functions-dev/func-operator/tree/v0.4.1)
