# devbox

A workspace image for running coding agents in the cluster. By default it
runs [bb](https://getbb.app) (server and host daemon in one container), which
serves a web UI usable from phone, browser and desktop, and drives Pi, Claude
Code and Codex. Deployed by [`services/development/bb.yaml`](../../services/development/bb.yaml)
at `https://bb.${CLUSTER_DOMAIN}` (OIDC web route), with a dedicated
Tailscale Ingress at `https://bb.${TAILSCALE_TAILNET_DOMAIN}`.

Paseo is also installed in the image and runs in a separate deployment at
`https://paseo.${CLUSTER_DOMAIN}`, behind OIDC. See [Paseo](#paseo) below.

Built by [`.github/workflows/devbox.yml`](../../.github/workflows/devbox.yml)
on every push to `main` touching this directory. The workflow smoke-tests the
image, pushes `ghcr.io/zacheryph/devbox:sha-<commit>` and opens a PR that
pins the new digest in `paseo.yaml`. The PR lists the version changes and
`images/devbox/` commits since the deployed image. Renovate bumps the base
image and every
`ARG *_VERSION` (each has a `# renovate:` comment).

## What's in it

Ubuntu 26.04, user `dev` (uid 1000) with passwordless sudo.

| Kind      | Baked in                                                                                         |
| --------- | ------------------------------------------------------------------------------------------------ |
| Languages | Node.js 26 (+ corepack: pnpm, yarn), Bun, Go, Python 3 + uv                                      |
| Agents    | bb, Paseo, Pi, Claude Code, Codex                                                                |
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

## Octo STS authentication

Workloads can opt in to GitHub authentication without holding the App's key.
Set `OCTO_STS_IDENTITY` to the trust-policy name and mount a projected
service-account token at `/var/run/secrets/octo-sts/token`. The entrypoint runs
`devbox-octo-sts refresh` to configure HTTPS git credentials. With no token or
identity it generates no config; personal git/gh authentication stays available.

- `OCTO_STS_URL`: broker URL, default `http://octo-sts.security.svc`.
- `OCTO_STS_TOKEN_FILE`: projected JWT path, default above. Read on each exchange
  so kubelet rotation works. This is not a GitHub token or an App private key.
- `OCTO_STS_IDENTITY`: required policy name, with no workload-specific default.
- `OCTO_STS_DEFAULT_OWNER`: optional owner for gh commands without a repository.

`devbox-octo-sts token OWNER[/REPO]` requests an **owner-scoped** token using
`OWNER/.github` → `.github/chainguard/IDENTITY.sts.yaml`. Policies must enumerate
repositories, exclude `.github`, and grant only needed permissions. See
[broker setup and policy security](../../docs/octo-sts.md) after the infrastructure
PR merges. `devbox-octo-sts check OWNER` displays JWT claims and accessible
repositories without printing either token. `token` deliberately prints a
credential for scripting; do not put its output in logs.

Tokens are cached privately per owner, broker, identity and JWT path for 55
minutes. Git rejection (`erase`) clears the cached token. Restarting a pod
clears the default `/tmp` cache. Exchange JWTs remain valid until their expiry;
GitHub tokens already issued last up to an hour.

Git uses the helper before personal gh login, even after `gh auth setup-git`.
SSH remotes keep their SSH behavior: use HTTPS for Octo STS. A missing policy
(404) falls through to personal gh login; other exchange errors stop git/gh.
The broker may cache missing policies for five minutes.

The gh wrapper uses explicit `-R`/`--repo`, `GH_REPO`, `gh repo OWNER/REPO`,
repository API paths, the checkout remote, or `OCTO_STS_DEFAULT_OWNER` to
choose an owner. Explicit `GH_TOKEN`/`GITHUB_TOKEN` takes precedence;
authentication commands and explicit enterprise hosts use gh directly.
Other `gh api` endpoints name no repository and use personal login (user
endpoints such as `gh api user` reject installation tokens anyway). The
exceptions are `gh api graphql` and `gh api rate_limit` when gh has no
github.com login: GraphQL refuses unauthenticated requests, so these take the
checkout's (else the default owner's) token. Paseo's pull request status
queries rely on this. With a personal login they keep using it, since a
GraphQL query can reach repositories the policy does not cover.
The real gh is `/usr/local/libexec/gh`.

The generated config is `~/.config/git/octo-sts.gitconfig`, included from
`/etc/gitconfig` and again via `GIT_CONFIG_COUNT` after `~/.gitconfig`. Login
shells restore that include after `su - dev`; the generated file also stores
the non-secret broker URL, identity and JWT path for shells with a cleared ENV. Tools replacing `GIT_CONFIG_COUNT`
can override the latter include. Re-run `devbox-octo-sts refresh` after changing
configuration. Any process in the workload can use its JWT and cached tokens;
use separate pods and policies when different access boundaries are needed.

## First deploy

1. In pocket-id, create an OIDC client for bb with callback URL
   `https://bb.${CLUSTER_DOMAIN}/oauth2/callback`, then store its credentials:
   `scripts/cluster-secrets set OIDC_BB_CLIENT_ID` and
   `scripts/cluster-secrets set OIDC_BB_CLIENT_SECRET`.
2. Merge. The workflow builds the image and opens the digest-bump PR; until
   that merges the pod sits in `ImagePullBackOff` on the placeholder tag.
3. Make the `devbox` package public in GitHub (Packages → devbox → Package
   settings), as with `oidc-policy-controller`: the cluster pulls without
   credentials. GHCR makes new packages private.
4. Merge the bump PR. Open `https://bb.${CLUSTER_DOMAIN}`, sign in, and sign
   the agents in from bb's onboarding.
5. In a bb thread's terminal (or `kubectl -n development exec -it deploy/bb
   -- su - dev`; a plain exec is root): `gh auth login`, then set up the Pi
   bundle and its bb plugin:

   ```sh
   git clone https://github.com/zacheryph/pi ~/src/pi
   cd ~/src/pi && npm run setup:bb
   ```

## Tailscale access

This is the native standalone Tailscale Ingress option. It requires only
the [Tailscale operator](../../docs/tailscale.md), not an additional Envoy
Gateway, ListenerSet or LoadBalancer Service. The existing Envoy HTTPRoute
and Pocket-ID configuration remain in place.

Before merging the migration:

1. Verify the operator is ready. Enable MagicDNS and HTTPS certificates
   in the Tailscale admin console.
2. Set the actual tailnet DNS suffix (for example, `tail12345.ts.net`,
   without a scheme, leading dot or trailing slash):

   ```sh
   scripts/cluster-secrets set TAILSCALE_TAILNET_DOMAIN
   ```

3. Merge the following entries into the existing tailnet access policy,
   replacing the example user with the authorized account:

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

   Permissions are additive; remove or narrow other grants that would
   allow unintended access to tag:bb. Do not enable Funnel.
4. Merge and reconcile services-development and the bb HelmRelease. The
   operator creates a dedicated ingress proxy and provisions TLS on first
   connection. Verify its actual hostname matches `BB_APP_URL`; if the
   requested machine name is already in use, resolve the conflict first.
5. Connect Tailscale and open the hostname in the browser or native bb
   client. Sign the agents in through onboarding. For a fresh image
   deployment, configure GHCR access and merge the digest-bump PR if needed.
6. In a bb thread's terminal (or `kubectl -n development exec -it deploy/bb
   -- su - dev`; a plain exec is root), configure agent tools as needed:

   ```sh
   gh auth login
   git clone https://github.com/zacheryph/pi ~/src/pi
   cd ~/src/pi && npm run setup:bb
   ```

## Security and verification

bb's API is unauthenticated and runs commands. The backend NetworkPolicy
admits only the existing external Envoy data plane and the dedicated bb
Tailscale proxy on port 38886. Keep the existing OIDC credentials,
HTTPRoute label and Pocket-ID client intact. The Tailscale route uses
restricted tag:bb grants instead of OIDC.

The HTTPRoute's public DNS annotation is removed for local web use.
AdGuard continues to manage the custom hostname; Cloudflare ExternalDNS
should remove its old managed public record. Removing public DNS does
not by itself make a route LAN-only: the existing external Gateway can
still serve the route wherever it is reachable. OIDC must remain enforced.

**Application hostname limitation:** bb validates the Host and browser
Origin against its configured URL and recognized access providers.
This deployment selects the tailnet URL as BB_APP_URL for native clients.
The retained HTTPRoute may return forbidden_host or forbidden_origin
when used via the separate custom hostname. Keeping both routes does
not guarantee that both hostnames work; verify browser login, API calls
and WebSockets before relying on the custom route. Do not disable the
host/origin protections or weaken OIDC. See the
[bb configuration documentation](https://github.com/get-bb/bb/blob/main/docs/configuration.md).
If the second hostname is rejected, use the tailnet hostname for local
browser access too, or revisit the single-custom-domain TLS architecture.

```sh
flux reconcile kustomization services-development --with-source
flux reconcile helmrelease bb -n development
kubectl -n development get ingress,httproute,networkpolicy,svc
kubectl -n development get securitypolicy
kubectl -n tailscale get pods -l tailscale.com/parent-resource-type=ingress,tailscale.com/parent-resource=bb,tailscale.com/parent-resource-ns=development
```

Verify the Tailscale proxy hostname and tag, TLS, the retained HTTPRoute
and OIDC enforcement, AdGuard DNS, removal of the public DNS record,
authorized client connectivity, and denial of unauthenticated web access,
unauthorized tailnet access and direct backend access from unrelated
workloads. Verify actual CNI enforcement. Cluster administrators and
node-level access remain trusted. No additional Envoy deployment or Funnel
is required. Preserve the PVC and existing agent logins.

## Local build

```sh
docker build -t devbox images/devbox
docker run --rm -p 38886:38886 -v devbox-home:/home/dev devbox
```

Then open `http://localhost:38886`. The default command binds `0.0.0.0`
inside the container; don't publish the port beyond localhost.

## Paseo

[`services/development/paseo.yaml`](../../services/development/paseo.yaml)
runs the same devbox image with its command overridden to
`/usr/local/bin/node /usr/local/lib/node_modules/@getpaseo/cli/bin/paseo daemon run`.
The image still defaults to bb. Both deployments retain the devbox entrypoint,
uid 1000, persistent runtime installs, mise setup, and startup script support.
The fixed Node path keeps Paseo's native modules on the runtime they were built for.

Paseo has its own 100Gi Longhorn PVC, `paseo-home`, mounted at `/home/dev`.
It does not share `bb-home`: authenticate the agent CLIs and `gh` separately,
and clone the repositories you want in `~/src`. Paseo state, worktrees, provider
credentials, and runtime installs persist on this volume. No bb history or
plugins are migrated.

### Setup and rollout

1. Create a Pocket-ID OIDC client with callback
   `https://paseo.${CLUSTER_DOMAIN}/oauth2/callback`. Store its credentials and
   a strong daemon password using the existing cluster-secret workflow:

   ```sh
   scripts/cluster-secrets set OIDC_PASEO_CLIENT_ID
   scripts/cluster-secrets set OIDC_PASEO_CLIENT_SECRET
   scripts/cluster-secrets set PASEO_PASSWORD
   ```

2. Merge the image/deployment changes. Paseo's HelmRelease initially stays
   suspended because the currently pinned devbox image does not contain Paseo.
   The devbox workflow builds and smoke-tests both bb and Paseo, publishes the
   image, and opens a digest-bump PR. That PR also sets
   Paseo's `spec.suspend` to `false`. Merge the bump PR to start Paseo.
3. Open `https://paseo.${CLUSTER_DOMAIN}`, complete Pocket-ID login, then enter
   the daemon password when Paseo requests it. Sign in to your providers, or
   use `kubectl -n development exec -it deploy/paseo -- su - dev` to run their
   login commands and `gh auth login`.

The HTTPRoute carries the OIDC credentials label for the existing policy
controller and intentionally omits `dns.routine.sh/external`. AdGuard publishes
internal DNS; Cloudflare does not publish this hostname. The shared Gateway is
named `external`, as with the other internal services; absence of public DNS
does not itself prevent a client reaching that Gateway by a supplied Host/SNI.
OIDC and the daemon password remain required. There is no Tailscale Ingress,
NodePort, or LoadBalancer service, and the Paseo relay is explicitly disabled.
Native clients that cannot complete browser OIDC are not exposed a bypass route.

The ingress NetworkPolicy permits port 6767 only from the shared Envoy Gateway
pods. Probes use Paseo's unauthenticated `/api/health` endpoint. The daemon
allows only the configured hostname (plus Paseo's built-in localhost/IP hosts),
trusts forwarded headers from the default k0s pod CIDR `10.244.0.0/16`, and
serves the bundled web UI. Adjust the trusted proxy CIDR if the cluster's pod
network is changed; never disable hostname validation to fix proxy issues.

### Verify after rollout

```sh
flux reconcile kustomization services-development --with-source
flux reconcile helmrelease paseo -n development
kubectl -n development rollout status deploy/paseo
kubectl -n development get httproute,securitypolicy,networkpolicy,svc,pvc
```

Verify that the route is accepted and the generated `paseo-oidc` policy
is accepted before relying on browser access. Check an unauthenticated request
redirects to Pocket-ID, browser login and the daemon password succeed, WebSocket
agent/terminal output works over HTTPS, and unrelated cluster pods cannot
access the backend directly. Confirm internal DNS resolves the hostname and
there is no public Cloudflare record. After a pod restart, check repositories
and provider logins persist. bb should continue working independently.
