# devbox

A workspace image for running coding agents in the cluster. By default it
runs [bb](https://getbb.app) (server and host daemon in one container), which
serves a web UI usable from phone, browser and desktop, and drives Pi, Claude
Code and Codex. Deployed by [`services/development/bb.yaml`](../../services/development/bb.yaml)
at `https://bb.${CLUSTER_DOMAIN}`.

Built by [`.github/workflows/devbox.yml`](../../.github/workflows/devbox.yml)
on every push to `main` touching this directory. The workflow smoke-tests the
image, pushes `ghcr.io/zacheryph/devbox:sha-<commit>` and opens a PR that
pins the new digest in `bb.yaml`. Renovate bumps the base image and every
`ARG *_VERSION` (each has a `# renovate:` comment).

## What's in it

Ubuntu 26.04, user `dev` (uid 1000) with passwordless sudo.

| Kind      | Baked in                                                                                         |
| --------- | ------------------------------------------------------------------------------------------------ |
| Languages | Node.js 26 (+ corepack: pnpm, yarn), Bun, Go, Python 3 + uv                                      |
| Agents    | bb, Pi, Claude Code, Codex                                                                       |
| CLIs      | gh, git, git-lfs, kubectl, helm, flux, sops, yq, jq, ripgrep, fd, fzf, tmux, vim, sqlite3, psql |
| Build     | build-essential, pkg-config, libssl-dev, python3-dev, shellcheck                                 |
| Installer | mise (any other language or CLI)                                                                 |

## What persists

`/home/dev` is a Longhorn volume; everything else is the image and resets on
restart. Installers are pointed at `$HOME` and come first on `PATH`, so a
runtime install both survives restarts and overrides the image's copy:

| Install with                            | Lands in                     |
| --------------------------------------- | ---------------------------- |
| `mise use -g rust@latest`, `java`, …    | `~/.local/share/mise`        |
| `npm i -g <pkg>` (`NPM_CONFIG_PREFIX`)  | `~/.local`                   |
| `bun add -g <pkg>`                      | `~/.bun`                     |
| `uv tool install <pkg>`                 | `~/.local`                   |
| `go install <pkg>@latest`               | `~/go/bin`                   |
| `cargo install <pkg>` (after mise rust) | `~/.cargo/bin`               |
| `devbox-apt add <pkg>`                  | reinstalled at every boot    |

Prefer mise for tools: `mise use -g` writes `~/.config/mise/config.toml`, and
the entrypoint runs `mise install` at boot, which only fetches what's missing.
mise's `aqua:`/`ubi:`/`github:` backends cover most single-binary CLIs. apt
packages can't live on the volume, so `devbox-apt` installs them now and lists
them in `~/.config/devbox/apt-packages` for the entrypoint to reinstall on the
next boot. Plain `sudo apt install` works too, but is gone after a restart.

`~/.config/devbox/startup.sh`, if present, runs as `dev` on every boot before
bb starts (clone repos, start a tmux session, …). Failures in any boot step are
logged and skipped, never fatal.

Logins persist too: `gh auth login`, Pi/Claude/Codex sign-ins (bb's onboarding
offers a **Sign in** button for each), `~/.ssh`, bb's own data in `~/.bb`.

bb itself always runs on the image's Node (`/usr/local/bin/node`), so a
`mise use -g node@…` changes the agents' and your Node, not bb's.

## Deploy and access

Complete the [Tailscale operator setup](../../docs/tailscale.md) and
[private shared Envoy setup](../../platform/gateway/tailscale.md) first.
Before merging the bb migration, add the following entries to the existing
tailnet policy (replace the example user with the authorized account):

```json
{
  "tagOwners": {
    "tag:bb": ["tag:k8s-operator"]
  },
  "groups": {
    "group:bb-users": ["you@example.com"]
  },
  "grants": [
    {
      "src": ["group:bb-users"],
      "dst": ["tag:bb"],
      "ip": ["tcp:443"]
    }
  ]
}
```

Permissions are additive. Remove or narrow overlapping grants that would
allow unintended access to tag:bb. Do not enable Funnel.

The dedicated bb LoadBalancer in `platform/gateway/bb-tailnet.yaml`
registers its own Tailscale endpoint, exposes TCP 443, and selects the
shared Envoy pods on port 8443. A bb-specific ListenerSet terminates TLS
using the existing wildcard certificate. A port-specific NetworkPolicy
permits only the bb proxy pods to reach 8443; the shared data plane's
default-deny ingress policy denies other sources. The HTTPRoute attaches
only to this ListenerSet, and the backend policy admits only the private
Envoy data plane.

Connect Tailscale on the desktop, phone or other client and open
`https://bb.${CLUSTER_DOMAIN}` in the browser or native app. Sign the
agents in from bb's onboarding. For a fresh image installation, configure
GHCR image access and merge the digest-bump PR if needed.

## Migration and verification

Reconcile platform before services-development. The new route is named
`bb-tailnet` so the previous HTTPRoute retains OIDC until Helm deletes
it. Expect temporary unavailability during reconciliation.

```sh
flux reconcile kustomization platform --with-source
kubectl -n gateway get listenerset bb
kubectl -n gateway get svc bb-tailnet
kubectl -n tailscale get pods -l cluster.routine.sh/tailscale-ingress=bb
flux reconcile kustomization services-development --with-source
flux reconcile helmrelease bb -n development
kubectl -n development get httproute,networkpolicy
```

Verify the ListenerSet is accepted/programmed and the new route is
Accepted and ResolvedRefs. Confirm the LoadBalancer has tag:bb, no
NodePort, and the proxy pod label matches its NetworkPolicy. AdGuard
ExternalDNS should publish the custom hostname using the LoadBalancer
Service's status, not the shared Gateway's ClusterIP. The HTTPRoute
opts out of ExternalDNS and no public DNS annotation is present.
Verify the old Cloudflare record is gone, the internal DNS record points
to the actual bb tailnet endpoint, and tailnet clients can resolve it.
If automatic DNS publication is incompatible with the provider, correct
the DNS configuration before use.

Test authorized browser, desktop, mobile and WebSocket access; verify
denied tailnet identities, ordinary LAN devices, unrelated cluster
workloads and any other application ingress proxy cannot reach bb.
Verify the old external HTTPRoute is absent and the backend policy is
enforced. Do not use the service without confirming CNI enforcement.

Once the old HTTPRoute and OIDC SecurityPolicy are gone, clean up the
obsolete Secret (Flux pruning is disabled):

```sh
kubectl -n development delete secret bb-oidc-credentials --ignore-not-found
scripts/cluster-secrets remove OIDC_BB_CLIENT_ID
scripts/cluster-secrets remove OIDC_BB_CLIENT_SECRET
```

Delete the unused Pocket-ID client. Preserve the PVC.

## Security

bb's API is unauthenticated and runs commands. Its tailnet grants and
listener-specific ingress policy form the access boundary. Future services
must use different listener ports and separate ingress policies; never
attach unrelated routes to bb's listener or add broad allow policies.
Cluster administrators and node-level access remain trusted. The pod has
no service account token by default.

The existing URL, `BB_APP_URL`, image, workspace and agent logins
are retained.

## Local build

```sh
docker build -t devbox images/devbox
docker run --rm -p 38886:38886 -v devbox-home:/home/dev devbox
```

Then open `http://localhost:38886`. The default command binds `0.0.0.0`
inside the container; don't publish the port beyond localhost.
