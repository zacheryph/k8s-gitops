# Octo STS: GitHub tokens for in-cluster workloads

[Octo STS](https://github.com/octo-sts/app) exchanges a Kubernetes
service-account token for a short-lived GitHub App installation token. It
runs in the cluster (`platform/security/octo-sts.yaml`) and is the only thing
that holds the GitHub App's private key. bb (`services/development/bb.yaml`)
uses it for git and gh, so agents in bb get tokens limited to the repos and
permissions you allow, and never see the key.

Two kinds of policy decide what a workload gets:

- **In Kubernetes:** who can hold a token for a given ServiceAccount. Anyone
  who has bb's token *is* bb as far as Octo STS is concerned.
- **On GitHub:** a trust policy file per account saying which token subject may
  get a token, for which repos, with which permissions.

The rest of this page explains how one exchange works, then each side in turn,
then the rollout steps.

## How an exchange works

```mermaid
sequenceDiagram
    participant bb as bb pod<br/>(SA development/bb)
    participant sts as octo-sts<br/>(security ns, holds the app key)
    participant api as kube-apiserver
    participant gh as GitHub
    bb->>sts: GET /sts/exchange?scope=zacheryph&identity=bb<br/>Authorization: Bearer <SA token>
    sts->>api: GET /.well-known/openid-configuration, /openid/v1/jwks (anonymous)
    sts->>sts: verify signature, expiry
    sts->>gh: find the app's installation on zacheryph
    sts->>gh: read zacheryph/.github: .github/chainguard/bb.sts.yaml
    sts->>sts: check issuer, subject, audience against the policy
    sts->>gh: POST /app/installations/{id}/access_tokens<br/>{repositories, permissions} from the policy
    gh-->>sts: ghs_… (1 hour)
    sts-->>bb: {"token": "ghs_…"}
    bb->>gh: git push / gh pr create with that token
```

Step by step:

1. The kubelet writes a service-account token into bb's pod at
   `/var/run/secrets/octo-sts/token`. The API server signs it, and it says who
   the pod runs as (`sub`) and who it is meant for (`aud`).
2. When git or gh needs credentials for `github.com/<owner>/…`,
   `devbox-octo-sts` sends that token to
   `http://octo-sts.security.svc/sts/exchange?scope=<owner>&identity=bb`.
3. Octo STS reads the issuer (`iss`) out of the token, before checking
   anything else. If it isn't in `OCTOSTS_ALLOWED_ISSUERS` the request stops
   here. That way a caller can't make Octo STS connect to a host of its
   choosing.
4. It fetches the issuer's discovery document and public keys (JWKS) and
   checks the token's signature and expiry. The keys are cached per issuer.
5. It finds the GitHub App's installation on `<owner>` by listing the app's
   installations. The login must match exactly, including case.
6. With that installation it reads the trust policy
   `<owner>/.github` → `.github/chainguard/bb.sts.yaml` from the default
   branch. Policies are cached for 5 minutes. A missing policy is cached for 5
   minutes too.
7. It checks the token against the policy: issuer, subject, audience and any
   claim patterns. All of them must match.
8. It asks GitHub for an installation token with exactly the policy's
   `permissions`, limited to its `repositories`. GitHub refuses if the policy
   asks for more than the app has, or for repos the installation doesn't
   include.
9. It returns `{"token": "ghs_…"}`. The token is good for one hour, and Octo
   STS keeps no copy. `devbox-octo-sts` caches it per owner for 55 minutes.

Callers only get short errors (the policy may be private). The reasons,
including which field didn't match, go to Octo STS's log:
`kubectl -n security logs deploy/octo-sts`.

## Kubernetes side

### bb's identity: ServiceAccount and token

From `services/development/bb.yaml`:

```yaml
serviceAccount:
  bb:
    forceRename: bb            # ServiceAccount development/bb, used by bb's pod

persistence:
  octo-sts:
    type: custom
    volumeSpec:
      projected:
        defaultMode: 288       # 0440: root, plus the fsGroup (dev) can read
        sources:
          - serviceAccountToken:
              audience: octo-sts.security.svc
              expirationSeconds: 3600
              path: token
    globalMounts:
      - path: /var/run/secrets/octo-sts
        readOnly: true
```

- **The ServiceAccount** gives bb a subject of its own:
  `system:serviceaccount:development:bb`. Before this, bb ran as
  `development/default` like everything else in the namespace. The subject is
  built from the namespace and ServiceAccount name only. That string is what
  the GitHub policies trust.
- **The projected token** is a different kind of token from the one pods get
  for the Kubernetes API (bb still has `automountServiceAccountToken: false`,
  so it has no API token). Its audience is `octo-sts.security.svc`, so the
  Kubernetes API won't accept it. It lasts an hour. The kubelet writes a new
  one after 80% of that, so the file is always current. Use 3600, not 3607:
  the API server stretches 3607-second tokens to a year for compatibility
  with old clients.

A decoded token looks like this (`devbox-octo-sts check` prints the important
parts):

```json
{
  "aud": ["octo-sts.security.svc"],
  "exp": 1796108209,
  "iat": 1796104609,
  "iss": "https://kubernetes.default.svc",
  "jti": "5f0c…",
  "kubernetes.io": {
    "namespace": "development",
    "node": { "name": "k0s-inwin-02", "uid": "…" },
    "pod": { "name": "bb-6b7d9f4c8-x2x7q", "uid": "…" },
    "serviceaccount": { "name": "bb", "uid": "…" }
  },
  "nbf": 1796104609,
  "sub": "system:serviceaccount:development:bb"
}
```

Octo STS only verifies the signature and expiry. It doesn't ask the cluster
whether the pod still exists, so a copied token works until `exp`, at most an
hour. Policies can't pin the pod or node either: Octo STS's `claim_pattern`
matches top-level string claims only, and Kubernetes nests those under
`kubernetes.io`.

### Who can get a token as bb

On the Kubernetes side, a token with bb's subject can be obtained by:

1. **Any pod in `development` that runs as `bb`.** Anyone who can create
   pods, Deployments, Jobs and so on in `development` can set
   `serviceAccountName: bb` and mount the same projected token.
2. **Anyone allowed to `create` `serviceaccounts/token` for bb**, through the
   TokenRequest API:
   `kubectl -n development create token bb --audience octo-sts.security.svc`.
3. **Anyone who can read the file in bb's pod:** everything running in bb, and
   anyone with `pods/exec` in `development`.
4. **Cluster admins, and Flux**, which runs as cluster-admin.

The namespace is the real boundary. To see who has these rights:

```sh
kubectl -n development get rolebindings -o wide
kubectl get clusterrolebindings -o json | jq -r '.items[]
  | select(.roleRef.name == "cluster-admin" or .roleRef.name == "admin" or .roleRef.name == "edit")
  | "\(.metadata.name) (\(.roleRef.name)): \([.subjects[]? | "\(.kind)/\(.namespace // "")/\(.name)"] | join(", "))"'

# Spot-check a subject, e.g. hermes-agent's read-only viewer:
SA=system:serviceaccount:automation:hermes-viewer
kubectl auth can-i create pods -n development --as=$SA
kubectl auth can-i create serviceaccounts/token -n development --as=$SA
kubectl auth can-i create pods/exec -n development --as=$SA
```

All three should say `no` for anything that isn't an admin.

### Letting Octo STS check tokens (issuer discovery)

The token says its issuer is `https://kubernetes.default.svc` (k0s's default
`--service-account-issuer`). To verify it, Octo STS fetches
`https://kubernetes.default.svc/.well-known/openid-configuration` and the JWKS
it points to (`/openid/v1/jwks`, also k0s's default). It sends no credentials.
Two changes allow that:

- **Anonymous requests, for these two paths only.** k0s starts the API server
  with `--anonymous-auth=false`. `config/cluster.yaml` instead points it at an
  `AuthenticationConfiguration` file, uploaded to each controller, that allows
  anonymous requests only on these paths (k0s drops its `--anonymous-auth`
  default when that file has an `anonymous` field):

  ```yaml
  apiVersion: apiserver.config.k8s.io/v1
  kind: AuthenticationConfiguration
  anonymous:
    enabled: true
    conditions:
      - path: /.well-known/openid-configuration
      - path: /openid/v1/jwks
  ```

  Every other anonymous request still gets a 401. This needs one
  `k0sctl apply`, which restarts the controllers one at a time.
- **RBAC to read them.** The built-in ClusterRole
  `system:service-account-issuer-discovery` covers those two URLs, but
  Kubernetes only binds it to `system:serviceaccounts`. `octo-sts.yaml` adds
  `service-account-issuer-discovery-unauthenticated`, which binds it to
  `system:unauthenticated`.

What that exposes is the cluster's public signing keys, to anything that can
reach the API server (the cluster and the LAN on port 6443). Public keys can
only check signatures, not create them.

Octo STS reaches the API server through its in-cluster address and trusts the
cluster CA: `kube-root-ca.crt` is mounted at `/var/run/kube-ca`, and
`SSL_CERT_DIR` points there, so the image's public roots still cover
api.github.com.

Every Kubernetes cluster uses the issuer string `https://kubernetes.default.svc`.
That's safe here: this Octo STS fetches keys from *this* cluster's API server
only, so a token from another cluster fails the signature check.

Check it works, anonymously, from a throwaway pod:

```sh
kubectl get --raw /.well-known/openid-configuration | jq '{issuer, jwks_uri}'
kubectl run oidc-check --rm -it --restart=Never --image=curlimages/curl -- \
  -sS --cacert /var/run/secrets/kubernetes.io/serviceaccount/ca.crt \
  https://kubernetes.default.svc/openid/v1/jwks
```

The second command should print a JSON key set. A 401 means the
`k0sctl apply` hasn't happened yet; a 403 means the ClusterRoleBinding is
missing.

### The Octo STS deployment

`platform/security/octo-sts.yaml`, in the `security` namespace, reachable at
`http://octo-sts.security.svc` from inside the cluster only.

| Setting | Value | Why |
| --- | --- | --- |
| `GITHUB_APP_IDS` | from Secret `octo-sts-github-app` | the app to mint with |
| `APP_SECRET_CERTIFICATE_FILE` | `/var/run/secrets/github-app/private-key.pem` | its private key (same Secret, mode 0440) |
| `STS_DOMAIN` | `octo-sts.security.svc` | the audience a token must carry when the policy names none |
| `OCTOSTS_ALLOWED_ISSUERS` | `https://kubernetes.default.svc` | discovery against this issuer only, whatever a policy says |
| `OCTOSTS_OIDC_BLOCK_PRIVATE_IPS` | `false` | the API server is on a private address |
| `SSL_CERT_DIR` | `/var/run/kube-ca` | trust the cluster CA as well |
| `METRICS_PORT` | `2112` | Prometheus metrics, scraped through the ServiceMonitor |

The pod has no Kubernetes API token (`automountServiceAccountToken: false`),
runs as non-root with a read-only root filesystem, and Reloader restarts it
when the Secret changes (the key is read at startup). The `octo-sts-ingress`
NetworkPolicy only admits bb's pod on 8080 and the `monitoring` namespace on
2112. An exchange needs a valid token anyway; the NetworkPolicy just keeps
everything else from making Octo STS call GitHub.

The Secret is `platform/security/octo-sts-github-app.secret.yaml`, written by
`scripts/octo-sts setup` (SOPS-encrypted, added to the kustomization by the
script).

## GitHub side

### The app

Octo STS mints with one GitHub App: the one bb already uses
(`scripts/octo-sts setup --from-bb` copies it), or a new one.

- **Its permissions are the ceiling.** A policy can ask for less, never more.
  For bb: Contents, Pull requests, Issues and Workflows read & write;
  Actions, Checks and Commit statuses read-only; Metadata read-only.
- **No webhook.** Octo STS's optional webhook, which checks policy files in
  PRs, isn't deployed. It would need GitHub to reach the cluster.
- **Install it on each account**, and include that account's `.github`
  repository. Octo STS reads the policy with the installation's own token, so
  without `.github` it can't see the policy and answers "no policy".

### Where policies live and how they are found

The exchange's `scope` picks the file:

| `scope` | Policy read from | Kind | Token covers |
| --- | --- | --- | --- |
| `<owner>` | `<owner>/.github` → `.github/chainguard/<identity>.sts.yaml` | org policy | the policy's `repositories`, or every repo in the installation if it lists none |
| `<owner>/<repo>` | `<owner>/<repo>` → `.github/chainguard/<identity>.sts.yaml` | repo policy | just `<repo>` |

bb always asks for `scope=<owner>`, so one token covers all of an owner's
repos that bb may touch, and its policies are org policies in each account's
`.github` repository. Personal accounts work the same way
(`zacheryph/.github`).

The `identity` is the file name without `.sts.yaml`: `bb` →
`bb.sts.yaml`. It must be a single path segment. Policies are read from the
default branch and cached for 5 minutes. A new or fixed policy can take that
long to apply, because a "not found" is cached too.

### Policy fields

A policy is YAML. It's parsed strictly: an unknown field, a bad regex or a
conflicting pair makes the whole file invalid, and Octo STS then answers as if
there were no policy (404). Its log says `failed to parse trust policy` or
`failed to compile trust policy`.

| Field | Required | What it does |
| --- | --- | --- |
| `issuer` / `issuer_pattern` | exactly one | The token's `iss` must equal `issuer`, or match the regex. |
| `subject` / `subject_pattern` | exactly one | The token's `sub`. For Kubernetes: `system:serviceaccount:<namespace>:<name>`. |
| `audience` / `audience_pattern` | optional, at most one | One of the token's `aud` values must equal or match. If both are left out, `aud` must contain `STS_DOMAIN` (`octo-sts.security.svc`). |
| `claim_pattern` | optional | Map of claim name → regex. Each claim must exist at the top level of the token, be a string or boolean, and match. Kubernetes tokens have no useful top-level claims beyond the ones above. |
| `permissions` | in practice, yes | Map of permission → `read`, `write` or `admin`. The token gets exactly these. Always list them. |
| `repositories` | org policies only | Repo names (no owner) the token is limited to. At most one of this and `repository_ids`. |
| `repository_ids` | org policies only | The same, by numeric ID, which survives renames. Up to 500. |
| `caller_repository` | org policies only | GitHub Actions callers only; not used here. |
| `app` / `app_pattern` | optional | Pins the policy to one of several configured apps; not used with one app. |

Patterns are [RE2](https://github.com/google/re2/wiki/Syntax) regexes and are
anchored: they must match the whole value, so `system:serviceaccount:development:.*`
matches every ServiceAccount in `development`.

**Permissions** use the names from GitHub's
[installation token API](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app):
`contents`, `pull_requests`, `issues`, `workflows` (write only), `actions`,
`checks`, `statuses`, `metadata`, `administration`, `deployments`,
`packages`, `pages`, `secrets` and so on. Asking for one the app doesn't have,
or a higher level than it has, makes GitHub refuse the token (403
`token exchange failure (StatusUnprocessableEntity)`).

### bb's policy

One per account bb should work in, at `<owner>/.github` →
`.github/chainguard/bb.sts.yaml`:

```yaml
# Who: bb's pod, as verified by this cluster's API server.
issuer: https://kubernetes.default.svc
subject: system:serviceaccount:development:bb
# No audience: the token must be minted for STS_DOMAIN (octo-sts.security.svc),
# which bb's projected token is.

# What: the token gets exactly these, and nothing else the app has.
permissions:
  contents: write        # clone, fetch, push branches
  pull_requests: write   # gh pr create/edit/merge/comment
  issues: write          # gh issue …
  workflows: write       # pushes that touch .github/workflows/
  actions: read          # gh run list/view
  checks: read           # gh pr checks
  statuses: read         # commit statuses
  metadata: read         # always granted; listed for clarity

# Where: these repos only. Never list .github (see below).
repositories:
  - k8s-gitops
  - pi
```

To publish it, open a PR on the account's `.github` repo. Before that
repo's default branch is protected, you can also write it directly with your
own login:

```sh
gh api -X PUT repos/zacheryph/.github/contents/.github/chainguard/bb.sts.yaml \
  -f message="Add Octo STS policy for bb" \
  -f content="$(base64 -w0 < bb.sts.yaml)"
```

Variants:

- **Read-only access somewhere:** a second account's policy with
  `contents: read`, `pull_requests: read` and so on, for repos bb should
  only read.
- **Another workload:** a different identity file (`renovate.sts.yaml`) with
  that workload's subject. See [Adding things](#adding-things).

### Protecting the policy repository

Whoever can write a policy controls what bb gets. Keep that out of bb's reach:

- **Always set `repositories`, and never include `.github`.** An org policy
  without `repositories` covers every repo in the installation, and the
  installation includes `.github`. bb could then edit its own policy.
- **Protect `.github`'s default branch** with a ruleset (require a pull
  request, no bypass for the app). Policies are read from that branch.
- **Optional: `trusted-token-issuers.yaml`.** A file at
  `<owner>/.github` → `.github/chainguard/trusted-token-issuers.yaml` limits
  which issuers any policy in the account may trust:

  ```yaml
  issuers:
    - https://kubernetes.default.svc
  ```

  `OCTOSTS_ALLOWED_ISSUERS` already does this for this deployment, so it
  only matters if the account is also used with another Octo STS.

## Rollout

This builds on the GitHub App setup for bb (`scripts/bb-github-app`). bb keeps
using the key until the last step, so nothing breaks in between.

1. **Allow anonymous discovery:** `k0sctl apply --config config/cluster.yaml`
   (rolling controller restart), then run the `oidc-check` command
   [above](#letting-octo-sts-check-tokens-issuer-discovery).
2. **Give Octo STS the app:** `scripts/octo-sts setup --from-bb` (or
   `scripts/octo-sts setup APP_ID key.pem`). Commit the Secret and the
   kustomization change.
3. **Install the app on each account's `.github` repo**, and add
   `bb.sts.yaml` to each (see [bb's policy](#bbs-policy)).
4. **Merge.** Flux deploys Octo STS, the ClusterRoleBinding and the
   NetworkPolicy, and restarts bb with its ServiceAccount and token. The
   running devbox image ignores the token, so bb stays on the key.
5. **Test from bb** (`kubectl -n development exec -it deploy/bb -- bash`):

   ```sh
   curl -sS -H "Authorization: Bearer $(cat /var/run/secrets/octo-sts/token)" \
     "http://octo-sts.security.svc/sts/exchange?scope=zacheryph&identity=bb" |
     jq -r '.token // .' | cut -c1-8
   ```

   `ghs_` followed by a few characters means it works. Anything else, check
   [Troubleshooting](#troubleshooting).
6. **Switch bb:** merge the devbox image's digest-bump PR. bb boots in Octo
   STS mode; check with `devbox-github-app list` and
   `devbox-octo-sts check zacheryph`.
7. **Take the key out of bb:** remove the `github-app` entry from bb's
   `persistence`, run `scripts/bb-github-app remove`, and
   `kubectl -n development delete secret bb-github-app` (the core layer
   doesn't prune).

## Adding things

- **Another account:** install the app there, including `.github`, and add
  `bb.sts.yaml`. Nothing changes in the cluster.
- **Another repo:** add it to `repositories` in that account's policy. It
  applies within 5 minutes.
- **Another workload:**
  1. Give it its own ServiceAccount and a projected token with audience
     `octo-sts.security.svc` (copy bb's `octo-sts` volume).
  2. Add a rule for it to the `octo-sts-ingress` NetworkPolicy.
  3. Write `<identity>.sts.yaml` policies with its subject.
  4. Have it call `/sts/exchange?scope=<owner>&identity=<identity>`, or run
     `devbox-octo-sts` with `OCTO_STS_IDENTITY` set.

## Troubleshooting

`devbox-octo-sts check OWNER` in bb does an exchange and prints Octo STS's
answer. For the reason behind a refusal, read the log:
`kubectl -n security logs deploy/octo-sts`.

| HTTP and message | Meaning |
| --- | --- |
| 400 `issuer is not allowed` | The token's `iss` isn't in `OCTOSTS_ALLOWED_ISSUERS`. |
| 400 `unable to fetch or create the provider` | Discovery failed. The log has `provider creation failed`. Usually anonymous access isn't set up (run the `oidc-check`), or there's a CA or DNS problem. |
| 401 `unable to verify bearer token` | Expired, or signed by a different cluster. |
| 404 `no installation found for "OWNER"` | The app isn't installed on that account, or the owner's case differs from its GitHub login. |
| 404 `unable to find trust policy for "bb"` | No `bb.sts.yaml` in `OWNER/.github`, the installation doesn't include `.github`, or the policy is invalid (log: `failed to parse/compile trust policy`). Also cached for 5 minutes after a miss. |
| 403 `token does not match trust policy` | Issuer, subject, audience or a claim didn't match. The log names which one. |
| 403 `token exchange failure (StatusUnprocessableEntity)` | GitHub refused the token: a permission the app doesn't have, or a repo the installation doesn't include. |
| 403 `GitHub denied access to OWNER (403)…` | The installation is suspended, or an IP allow list blocks it. |
| 500 `failed to get token` | Another GitHub error; see the log. |

In bb, git only shows errors other than 404. For owners with no policy, it
quietly falls back to gh's own login.
