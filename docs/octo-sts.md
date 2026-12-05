# Octo STS

Octo STS exchanges Kubernetes service-account JWTs for short-lived GitHub App
installation tokens. The broker alone holds the App private key. Workload
integration is separate: installing the broker grants no workload GitHub access.

## Broker setup

1. Create a GitHub App without a webhook. Grant only the repository permissions
   the intended trust policies need; Contents read is needed to read policies.
   Install it on selected repositories, including each account's `.github` repo.
2. Generate its private key and run `scripts/octo-sts setup APP_ID key.pem`.
   Commit the resulting SOPS Secret and security kustomization change. The script
   encrypts in a private temporary directory before replacing the destination.
   Never mount this key in a devbox workload.
3. Apply `config/cluster.yaml` with `k0sctl apply --config config/cluster.yaml`.
   This uploads the authentication configuration to all three controllers and
   rolls the API servers. Merging GitOps manifests alone does not apply it.
4. Reconcile `platform`. Check `kubectl -n security rollout status deploy/octo-sts`
   and `kubectl -n security logs deploy/octo-sts`.

The HelmRelease requires `octo-sts-github-app`; without provisioning that Secret,
the broker will remain unavailable. No placeholder key is committed here.
Rotate with `scripts/octo-sts update-key key.pem`; Reloader restarts the broker.

The service is cluster-only at `http://octo-sts.security.svc`. Its NetworkPolicy admits Paseo exchanges on 8080 and metrics from `monitoring`
on 2112. Each additional consumer PR must explicitly allow that pod on 8080. There is no external route. Internal
HTTP means bearer tokens depend on the cluster network being trusted; network
policy does not provide encryption against privileged node/network access.

## Anonymous issuer discovery: security review

Octo STS v0.14.4 constructs an OIDC HTTP client without Kubernetes credentials.
It fetches `https://kubernetes.default.svc/.well-known/openid-configuration`
and the advertised `/openid/v1/jwks`. k0s disables anonymous authentication by
default, so these requests would otherwise receive 401. Mounting an API token
in the broker does not make its OIDC client send it.

We enable anonymous authentication for **exactly those two paths**, using
`AuthenticationConfiguration.anonymous.conditions`, and bind the built-in
`system:service-account-issuer-discovery` ClusterRole to `system:unauthenticated`.
Authentication and RBAC authorization are both required. Do not replace this
with unrestricted `--anonymous-auth=true` or remove the path conditions.

The change exposes issuer metadata and **public verification keys** to clients
that can already reach the API server, including the LAN. Those keys cannot
sign tokens, reveal the private signing key, or read Secrets. Other anonymous
API requests still fail authentication, even if other anonymous RBAC grants
exist. There is a small additional metadata and request-load surface; this is
not zero risk, but it does not grant cluster resource access.

Alternatives are a maintained authenticated discovery proxy, publishing the
issuer/JWKS elsewhere with a matching issuer configuration, or modifying Octo
STS's OIDC transport. They add components or key-rotation/configuration work.
The two-path configuration is sufficient for this deployment.

Source references:

- [Octo STS OIDC client](https://github.com/octo-sts/app/blob/v0.14.4/pkg/provider/provider.go)
- [k0s defaults and authentication-config handling](https://github.com/k0sproject/k0s/blob/v1.37.2+k0s.1/pkg/component/controller/apiserver.go)
- [Kubernetes exact path matching](https://github.com/kubernetes/kubernetes/blob/v1.37.0/staging/src/k8s.io/apiserver/pkg/authentication/request/anonymous/anonymous.go)

After applying k0s config and reconciling the binding, check with curl without
an Authorization header (a normal `kubectl get --raw` uses your credentials):

```sh
kubectl run oidc-check --rm -it --restart=Never --image=curlimages/curl -- sh -ec '
  ca=/var/run/secrets/kubernetes.io/serviceaccount/ca.crt
  for path in /.well-known/openid-configuration /openid/v1/jwks; do
    code=$(curl -sS --cacert "$ca" -o /dev/null -w "%{http_code}" "https://kubernetes.default.svc$path")
    echo "$path: $code"; test "$code" = 200
  done
  for path in /api /apis /api/v1/namespaces /api/v1/namespaces/default/secrets /openid/v1/jwks/; do
    code=$(curl -sS --cacert "$ca" -o /dev/null -w "%{http_code}" "https://kubernetes.default.svc$path")
    echo "$path: $code"; test "$code" = 401
  done
'
```

Discovery 401 means authentication config is not active; 403 means its RBAC
binding is missing. Repeat against each controller when verifying the rollout.
No live-cluster validation is implied by the source review.

## Trust policies

An exchange uses `scope=OWNER` and `identity=NAME`. Octo STS reads
`OWNER/.github` → `.github/chainguard/NAME.sts.yaml` from the default branch.
Use an exact issuer, exact service-account subject and explicit audience:

```yaml
issuer: https://kubernetes.default.svc
subject: system:serviceaccount:NAMESPACE:SERVICEACCOUNT
audience: octo-sts.security.svc
permissions:
  contents: read
  metadata: read
repositories:
  - example-repo
```

Always enumerate repositories and exclude `.github`, so the workload cannot
edit its own trust policy. Protect the policy repository's default branch and
do not give the App a bypass. Increase permissions only for actual tasks.
The App's installation and permission grants remain an upper bound.
Policy changes and missing policies may be cached for five minutes.

The broker allows only this cluster's issuer, trusts its CA via `SSL_CERT_DIR`,
and permits private IPs because the API server is internal. Another cluster
using the same issuer string cannot pass signature verification with this
cluster's keys. The broker has no mounted Kubernetes API token.

A projected consumer token should use audience `octo-sts.security.svc` and a
3600-second lifetime, with automatic API-token mounting disabled. It cannot
authenticate to this cluster's API, whose accepted audiences differ. Octo STS
verifies JWT signatures and expiry offline; it does not perform TokenReview
to check whether the pod still exists. A stolen JWT can be replayed until
expiry, and a GitHub token already issued can last an additional hour.

Anyone who can create pods using the trusted ServiceAccount, request its
tokens, exec into its pod, or administer the cluster can act as that workload.
The ServiceAccount needs no RoleBinding for the exchange. Namespace write
permissions are therefore part of the GitHub access boundary.

## Paseo integration

Paseo uses ServiceAccount `development/paseo` without any RoleBinding, keeps
`automountServiceAccountToken: false`, and mounts only an Octo STS audience
JWT at `/var/run/secrets/octo-sts/token`. Its devbox client uses identity `paseo`.
The broker's ingress rule requires both the `development` namespace and Paseo's
pod label. bb has no broker token mount or exchange ingress allowance.

Create this policy in each intended account's `.github` repo at
`.github/chainguard/paseo.sts.yaml` (adjust repositories and permissions):

```yaml
issuer: https://kubernetes.default.svc
subject: system:serviceaccount:development:paseo
audience: octo-sts.security.svc
permissions:
  contents: write
  pull_requests: write
  metadata: read
repositories:
  - k8s-gitops
```

Keep `.github` outside the allowed repositories. GitOps repositories such as
this one also need protected default branches and review: merging deployment
changes can change the broker and workload access boundaries.

Rollout order:

1. Provision and verify the broker, Secret and anonymous discovery as above.
2. Merge the devbox client PR, then its generated image digest-bump PR. The
   service-account PR does not change image versions; older images ignore the
   projected token. bb's updated image has no Octo STS configuration to activate.
3. Publish the Paseo trust policy. Reconcile the Paseo HelmRelease and broker
   NetworkPolicy from this PR; allow up to five minutes for policy caches.
4. Verify without displaying credentials:

   ```sh
   kubectl -n development get deploy paseo -o jsonpath='{.spec.template.spec.serviceAccountName}{"\n"}'
   kubectl -n development exec deploy/paseo -- su - dev -c 'devbox-octo-sts check zacheryph'
   ```

The first command should show `paseo`; the second should show issuer
`https://kubernetes.default.svc`, subject
`system:serviceaccount:development:paseo`, audience `octo-sts.security.svc`,
and only the policy's repositories. Test an allowed operation with
`gh repo view OWNER/REPO`; inspect the broker logs for exchange rejections.
These live checks must be performed after deployment, not inferred from a
successful manifest render.
