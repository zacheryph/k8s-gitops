# devbox

A workspace image for running coding agents in the cluster. By default it
runs [bb](https://getbb.app) (server and host daemon in one container), which
serves a web UI usable from phone, browser and desktop, and drives Pi, Claude
Code and Codex. Deployed by [`services/development/bb.yaml`](../../services/development/bb.yaml)
at `https://bb.${CLUSTER_DOMAIN}` (OIDC web route), with a dedicated
Tailscale Ingress at `https://bb.${TAILSCALE_TAILNET_DOMAIN}`.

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
| CLIs      | gh, git, git-lfs, git-credential-github-app, kubectl, helm, flux, sops, yq, jq, ripgrep, fd, fzf, tmux, vim, sqlite3, psql |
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

## GitHub App

git and gh can act as a GitHub App instead of a personal login, across
every account the app is installed on. Optional: without the Secret below,
git and gh behave as before.

**Pieces.** [`git-credential-github-app`](https://github.com/bdellegrazie/git-credential-github-app)
mints installation tokens for git. `devbox-github-app refresh` (run by the
entrypoint at every boot) lists the app's installations and writes
`~/.config/git/github-app.gitconfig`: for each account, HTTPS URLs under
`github.com/<account>/` (and SSH-style ones, rewritten to HTTPS) use that
installation's token, cached until it expires. `/usr/local/bin/gh` is a
wrapper around the real gh (`/usr/local/libexec/gh`) that sets `GH_TOKEN` to
the token for the repo it's about to act on: `-R`/`--repo`, `$GH_REPO`, the
repo argument of `gh repo …`, `gh api repos/OWNER/REPO/…`, or the checkout's
`origin` remote. Accounts the app isn't installed on keep whatever credentials
you had (`gh auth login` and so on). An explicit `GH_TOKEN`/`GITHUB_TOKEN` wins.

**Setup.**

1. Create a GitHub App (Settings → Developer settings → GitHub Apps), no
   webhook needed. Repository permissions: Contents, Pull requests, Issues
   and Workflows read & write (Workflows lets agents push changes under
   `.github/workflows/`), Actions, Checks and Commit statuses read-only
   (`gh pr checks`, `gh run`), Metadata read-only (required). Generate a
   private key.
2. Install the app on each account or org and choose the repositories.
3. From this repo: `scripts/bb-github-app setup` (App ID and `.pem` path).
   It writes the SOPS-encrypted `config/bb-github-app.secret.yaml` and adds
   it to `core/kustomization.yaml`. Commit, push, reconcile `core`.
4. `kubectl -n development rollout restart deploy/bb`, then in a terminal:
   `devbox-github-app list`.

After installing the app on another account, run `devbox-github-app
refresh` (or restart). Key rotation: `scripts/bb-github-app update-key`.

**Notes.**

- Installation tokens can't call user endpoints: `gh api user`, `gh search`
  and anything outside a repo fall back to gh's own login unless
  `GITHUB_APP_DEFAULT_OWNER` names an installed account.
- Commits keep the author in `~/.gitconfig`. To commit as the app, set
  `user.name` to `<app-slug>[bot]` and `user.email` to
  `<id>+<app-slug>[bot]@users.noreply.github.com`, where `<id>` comes from
  `gh api users/<app-slug>%5Bbot%5D --jq .id`.
- Pushes and PRs made with the app's token trigger workflows, unlike the
  Actions `GITHUB_TOKEN`.
- Anything running in the box can read the private key, and with it mint a
  token for every installation, with all of the app's permissions. The
  Octo STS mode below keeps the key out of the pod.
- Git finds the generated config through `/etc/gitconfig` and through
  `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_0`/`GIT_CONFIG_VALUE_0` (image ENV and
  profile.d), which load after `~/.gitconfig`. A tool that sets its own
  `GIT_CONFIG_COUNT` drops the second include; the first still applies
  unless `~/.gitconfig` resets github.com's helpers (`gh auth setup-git`
  does).

### Octo STS mode

When bb's pod has a service-account token mounted at
`/var/run/secrets/octo-sts/token` (services/development/bb.yaml),
`devbox-github-app refresh` switches to Octo STS and ignores the key above.
git and gh then get tokens from the in-cluster
[Octo STS](../../docs/octo-sts.md) through `devbox-octo-sts`, which sends the
service-account token and gets back a one-hour token limited to what the
account's policy (`<owner>/.github/.github/chainguard/bb.sts.yaml`) allows.
Tokens are cached per owner for 55 minutes.

- Covers every owner with a `bb` policy; no installation list to refresh.
  For other owners, Octo STS has nothing, and git and gh fall back to gh's
  login (`gh auth login`). SSH remotes aren't rewritten in this mode.
- `devbox-octo-sts check OWNER` shows the pod's token claims, does an
  exchange, and lists the repos the token reaches. Errors from Octo STS other
  than "no policy" are printed when git asks for credentials.
- `OCTO_STS_URL`, `OCTO_STS_IDENTITY` (default `bb`) and `OCTO_STS_TOKEN_FILE`
  override the defaults.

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
   -- su - dev`; a plain exec is root): `gh auth login` (not needed for
   accounts covered by the [GitHub App](#github-app)), then set up the Pi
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
