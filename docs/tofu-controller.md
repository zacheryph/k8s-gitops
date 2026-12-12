# tofu-controller (Flux Terraform controller)

[flux-iac/tofu-controller](https://github.com/flux-iac/tofu-controller)
reconciles `Terraform` objects (`infra.contrib.fluxcd.io/v1alpha2`) the same
way the rest of this repo reconciles HelmReleases: it watches a Flux source
(`GitRepository`, `OCIRepository`, `Bucket`), runs OpenTofu in a short-lived
runner pod and reports the plan / apply status on the object.

Installed from `core/tofu-controller/release.yaml`:

- Namespace `tofu-system` holds the controller, its runner service account and
  the (optional) S3 state credentials. Terraform objects may live anywhere,
  but see [Runner namespaces](#runner-namespaces) first.
- Chart `tofu-controller` from the upstream OCI registry
  (`oci://ghcr.io/flux-iac/charts/tofu-controller`). Renovate bumps the
  chart version; the controller and runner images are pinned by the chart's
  `appVersion`, so one chart bump carries both images.
- `concurrency: 4`, `watchAllNamespaces: true`, `allowCrossNamespaceRefs:
  false` (chart default), `awsPackage.install: false` (not EKS), metrics and a
  `ServiceMonitor` enabled for the monitoring stack.

## Before/after merging

Nothing in this directory needs a secret to exist: the only Secret below uses
`${VAR:=}` substitution defaults, so the `core` layer reconciles and the
Secret is created with empty values until the keys are set. Follow
[Terraform state in garage](#terraform-state-in-garage) when you want S3
state; it is optional — without it the controller falls back to its default
Kubernetes backend.

```sh
flux reconcile kustomization tofu-controller --with-source
flux get helmreleases -n tofu-system
kubectl -n tofu-system get pods
kubectl get crd terraforms.infra.contrib.fluxcd.io
```

Expect one `tofu-controller` pod, Ready. No Terraform objects exist yet, so
there is nothing further to check until one is created (see
[First Terraform object](#first-terraform-object)).

## How the runner is locked down

tofu-controller runs your Terraform code as a pod (the "runner") for each
reconciliation. The runner has to read the Terraform object's variables and
write its state, so it needs access to Secrets — which means it must not run
with broad access in a cluster that keeps every credential in
`flux-system/cluster-secrets` and the SOPS private keys in
`flux-system/sops-gpg`.

- The chart default `runner.serviceAccount.allowedNamespaces` is
  `flux-system`. We set it to `[]` so the chart creates the `tf-runner`
  ServiceAccount and a RoleBinding only in the release namespace,
  `tofu-system`.
- `runner.serviceAccount.namespacedRoleBindings: true` keeps that binding a
  RoleBinding per namespace instead of a ClusterRoleBinding. Runner pods get
  Secrets/ConfigMaps/Leases access in their own namespace only.
- The controller's own service account keeps the chart's cluster-wide rights
  (read Secrets/ConfigMaps everywhere, create pods). The chart has no option
  to scope those; they are needed to read variables from arbitrary namespaces
  and to create runner pods. Do not add the controller SA to anything else.
- `allowCrossNamespaceRefs` stays `false`: a Terraform object can only use
  sources and inputs from its own namespace.

## Runner namespaces

A Terraform object's runner pod runs in the object's namespace, using the
ServiceAccount named in `spec.serviceAccountName` (default `tf-runner`). The
chart only creates that ServiceAccount and RoleBinding in `tofu-system` and
the namespaces listed in `runner.serviceAccount.allowedNamespaces`. Before
creating Terraform objects anywhere else, add the namespace to the list:

```yaml
    runner:
      serviceAccount:
        allowedNamespaces: [automation]   # example
        namespacedRoleBindings: true
```

Keep that list short; each entry is a namespace where Terraform code can read
and write every Secret.

Sources must exist in the same namespace as the Terraform object. The
`flux-system` GitRepository is therefore not usable from `tofu-system`
without enabling `allowCrossNamespaceRefs` (not recommended). Create a
dedicated source instead:

```yaml
apiVersion: source.toolkit.fluxcd.io/v1
kind: GitRepository
metadata:
  name: infrastructure       # your Terraform repository
  namespace: tofu-system
spec:
  interval: 10m
  url: https://github.com/<org>/<iac-repo>.git
  ref:
    branch: main
  # For a private repository, add a basic access token Secret and
  # secretRef: {name: github-token, name: git}
```

## Terraform state in garage

By default state is stored as a Secret `tfstate-<workspace>-<name>` in the
Terraform object's namespace (fine for experiments, lost with the cluster).
For anything that manages infrastructure outside the cluster, keep state in
[garage](../platform/garage/) instead. A bucket `tfstate` is already listed in
`platform/garage/bootstrap-config.yaml`, scoped to a garage key named `tofu`.
Two placeholders need filling once:

```sh
# 1. generate the garage key pair (SOPS-encrypted in platform/garage/s3-keys.yaml)
scripts/garage-creds add tofu

# 2. copy the same key into cluster-secrets, where Flux substitutes it into
#    the tofu-state-s3-credentials Secret in tofu-system
scripts/garage-creds show tofu | yq '.S3_TOFU_ACCESS_KEY' \
  | scripts/cluster-secrets set TOFU_STATE_S3_ACCESS_KEY
scripts/garage-creds show tofu | yq '.S3_TOFU_SECRET_KEY' \
  | scripts/cluster-secrets set TOFU_STATE_S3_SECRET_KEY

# 3. commit both SOPS files, push, then let garage import the key
git add config/secrets.yaml platform/garage/s3-keys.yaml
flux reconcile kustomization cluster-secrets --with-source
flux reconcile kustomization garage           # garage-bootstrap Job imports the key
flux reconcile kustomization tofu-controller  # applies the tofu-state-s3-credentials Secret
```

The bootstrap Job only imports keys when it runs, and a completed Job cannot
be re-run. If it is still present (`kubectl -n garage get job
garage-bootstrap`), delete it before reconciling `garage`. Flux recreates it
after its one-hour TTL otherwise.

Check it:

```sh
kubectl -n tofu-system get secret tofu-state-s3-credentials \
  -o jsonpath='{.data.access_key}' | base64 -d | wc -c   # non-zero
kubectl -n garage logs job/garage-bootstrap | grep tofu
```

The Secret's key names (`access_key`, `secret_key`) match the OpenTofu `s3`
backend fields, so a Terraform object pulls them in with
`spec.backendConfigsFrom`:

```yaml
spec:
  backendConfig:
    customConfiguration: |
      backend "s3" {
        bucket                    = "tfstate"
        key                       = "helloworld/default.tfstate"
        region                    = "us-central-1"
        endpoint                  = "http://garage.garage.svc.cluster.local:3900"
        skip_credentials_validation = true
        skip_metadata_api_check     = true
        use_path_style              = true
      }
  backendConfigsFrom:
    - kind: Secret
      name: tofu-state-s3-credentials
      keys:
        - access_key
        - secret_key
```

garage does not provide DynamoDB locking; the controller serializes
reconciliations per Terraform object, which is the protection you get. Keep
one `key` per object. `https://s3.${CLUSTER_DOMAIN}` also exposes the same
bucket from outside the cluster.

## Provider credentials (placeholder)

Provider credentials are inputs to the runner, not to the controller. The
pattern is the same as every other credential in this repo: add the value to
`config/secrets.yaml` with `scripts/cluster-secrets set <KEY>`, then create a
Secret next to the Terraform object that substitutes it with a default, so
the layer keeps reconciling before the key exists:

```yaml
# yaml-language-server: $schema=https://kubernetes-schemas.pages.dev/v1/secret.json
apiVersion: v1
kind: Secret
metadata:
  name: tofu-provider-credentials
  namespace: tofu-system
type: Opaque
stringData:
  # scripts/cluster-secrets set TOFU_CLOUDFLARE_API_TOKEN
  cloudflare_api_token: ${TOFU_CLOUDFLARE_API_TOKEN:=}
```

and reference it from the Terraform object; each key becomes a
`TF_VAR_<name>` variable:

```yaml
spec:
  varsFrom:
    - kind: Secret
      name: tofu-provider-credentials
```

Use a scoped API token for one zone or product, not the account-wide token
already stored as `CERT_MANAGER_CLOUDFLARE_TOKEN`. For credentials that
OpenTofu reads from its CLI config (`.tofurc`, e.g. provider mirrors or
private module registries), put the file contents in a Secret and point
`spec.cliConfigSecretRef` at it instead.

Not filled in here, since what tofu-controller will manage is not decided:

| Placeholder | Where | Set with |
| --- | --- | --- |
| `TOFU_STATE_S3_ACCESS_KEY`, `TOFU_STATE_S3_SECRET_KEY` | `config/secrets.yaml` → `tofu-system/tofu-state-s3-credentials` | `scripts/cluster-secrets set` (after `scripts/garage-creds add tofu`) |
| `TOFU_CLOUDFLARE_API_TOKEN` (example) | `config/secrets.yaml` → `tofu-system/tofu-provider-credentials` | `scripts/cluster-secrets set` |
| Terraform source repository | `tofu-system` GitRepository / OCIRepository | a new source object |

## First Terraform object

Start with plan approval by hand; switch to `approvePlan: auto` only once the
pipeline is trusted.

```yaml
apiVersion: infra.contrib.fluxcd.io/v1alpha2
kind: Terraform
metadata:
  name: helloworld
  namespace: tofu-system
spec:
  # Empty: plan only. Set to the pending plan name printed by
  # `kubectl get terraform` (plan-main-<revision>) to approve one apply, or
  # "auto" to apply every plan.
  approvePlan: ""
  interval: 10m
  retryInterval: 30s
  path: ./
  sourceRef:
    kind: GitRepository
    name: infrastructure
  varsFrom:
    - kind: Secret
      name: tofu-provider-credentials
```

```sh
kubectl get terraforms -A
kubectl -n tofu-system get terraform helloworld        # shows the pending plan name
kubectl -n tofu-system logs -l app.kubernetes.io/name=tofu-controller --tail=50
```

Notes:

- Drift detection runs on every `interval`; the runner compares the plan to
  the last applied revision and reports drift in the object's status.
- Runner pods are deleted after each reconciliation (`alwaysCleanupRunnerPod`
  defaults to true). The runner needs to accept the controller's gRPC
  connection on port 30000; kube-router NetworkPolicies that isolate a
  namespace must allow the controller pod in `tofu-system` on that port.
- Deleting the object does not destroy the Terraform resources unless
  `destroyResourcesOnDeletion: true` is set, which is deliberate.
- Upstream's `tfctl` CLI is a convenience wrapper around the same CRs;
  `kubectl get terraforms -o yaml` shows the same plan and state output
  without it.
