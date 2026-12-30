# devbox

A workspace image for running coding agents. The default command opens a login
shell. The cluster runs [Paseo](#paseo) with this image at
`https://paseo.${CLUSTER_DOMAIN}`, behind OIDC.

[The Devbox workflow](../../.github/workflows/devbox.yml) builds and smoke-tests
the image on PRs targeting `main` and on pushes to `main` that touch this
directory or the workflow. After tests pass on a push or manual run on `main`,
the release job pushes `ghcr.io/zacheryph/devbox:sha-<commit>` and opens a PR
pinning the new digest in `paseo.yaml`. That PR lists version changes and
`images/devbox/` commits since the deployed image. Renovate bumps the base
image and each `ARG *_VERSION` with a `# renovate:` comment.

## What's in it

Ubuntu 26.04, user `dev` (uid 1000) with passwordless sudo.

| Kind      | Baked in                                                                                         |
| --------- | ------------------------------------------------------------------------------------------------ |
| Languages | Node.js 26 (+ corepack: pnpm, yarn), Bun, Go, Python 3 + uv                                      |
| Agents    | Paseo, Pi, Claude Code, Codex                                                                    |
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
the main command starts. Use it to clone repositories or start a tmux session.
Setup failures are logged and the entrypoint continues.

Logins and SSH configuration also persist in `/home/dev`, including
`gh auth login` and Pi, Claude Code and Codex sign-ins.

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

## Forgejo authentication

Workloads with a Forgejo Authorized Integration can use short-lived Kubernetes
service-account JWTs instead of a long-lived access token. Set `FORGEJO_URL`
and mount a projected service-account token with the integration's audience at
`FORGEJO_TOKEN_FILE`. The entrypoint runs `devbox-forgejo refresh`, and the
`git` wrapper (real binary `/usr/bin/git`) sets `devbox-forgejo credential` as
the only credential helper for that URL. Git and Git LFS then send the token as
`Authorization: Bearer`. The token file is read on each request so kubelet
rotation works, and no other helper is given the token; other git remotes are
unaffected.

- `FORGEJO_URL`: Forgejo base URL, e.g. `https://git.example.com`.
- `FORGEJO_TOKEN_FILE`: projected JWT path, default
  `/var/run/secrets/forgejo/token`. This is a service-account JWT, not a
  Forgejo access token.

`devbox-forgejo check` prints the JWT claims and the Forgejo user without
printing the token. `devbox-forgejo api PATH [curl options]` calls the Forgejo
API with the bearer header. `devbox-forgejo token` prints the token for
scripting; do not put its output in logs. The generated
`~/.config/git/forgejo.gitconfig` stores the non-secret URL and token path for
login shells with a cleared ENV.

## Local build

```sh
docker build -t devbox images/devbox
docker run --rm -it -v devbox-home:/home/dev devbox
```

## Paseo

[`services/development/paseo.yaml`](../../services/development/paseo.yaml)
runs the devbox image with
`/usr/local/bin/node /usr/local/lib/node_modules/@getpaseo/cli/bin/paseo daemon run`
as its command. The fixed Node path keeps Paseo's native modules on the runtime
they were built for.

Paseo uses a 100Gi Longhorn PVC, `paseo-home`, mounted at `/home/dev`.
Paseo state, worktrees, provider credentials, and runtime installs persist on
this volume.

### Setup and rollout

1. Create a Pocket-ID OIDC client with callback
   `https://paseo.${CLUSTER_DOMAIN}/oauth2/callback`. Store its credentials and
   a strong daemon password using the existing cluster-secret workflow:

   ```sh
   scripts/cluster-secrets set OIDC_PASEO_CLIENT_ID
   scripts/cluster-secrets set OIDC_PASEO_CLIENT_SECRET
   scripts/cluster-secrets set PASEO_PASSWORD
   ```

2. The devbox workflow smoke-tests and publishes the image, then opens a PR
   pinning the digest in the Paseo HelmRelease. Merge the image-bump PR to
   deploy that version.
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
and provider logins persist.
