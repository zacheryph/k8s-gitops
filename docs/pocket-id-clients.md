# Pocket ID clients as code

OIDC clients for Pocket ID are declared in `terraform/pocket-id/` and reconciled
by tofu-controller (`platform/pocket-id-clients/`). **1Password stays the source
of truth for every client ID and secret**: OpenTofu reads them (through the
`pocket-id-clients-vars` ExternalSecret) and makes Pocket ID match, so the
`oidc-<app>` items and the ExternalSecrets that feed the apps do not change.

```
1Password oidc-<app> ──► ExternalSecret ──► app (client-id/client-secret, as today)
        │
        └──────────────► pocket-id-clients-vars ──► Terraform (tofu-system) ──► Pocket ID API
```

## What is managed

One `pocketid_client` per entry in `local.clients` (`terraform/pocket-id/main.tf`):
name, callback URL (`https://<host>.<cluster domain>/oauth2/callback`, or the app's
own path such as Grafana's) and launch URL. The cluster domain is injected by Flux
and never committed. Existing clients are adopted with `import` blocks; new ones are
created with the ID and secret from 1Password.

Not managed yet: users, groups, application settings, Pocket ID's own login.

## One-time setup

1. In 1Password, add a field `STATIC_API_KEY` (a long random value) to the item
   `pocket-id` in `homelab-k8s`.
2. Merge. The `pocket-id-api-key` ExternalSecret hands it to Pocket ID as
   `STATIC_API_KEY` (a full-admin key, never expires; treat it like a root
   password), and `pocket-id-clients-vars` hands it to the runner.
3. Check the first plan (plan only; `approvePlan` is empty):
   ```sh
   kubectl -n tofu-system get terraform pocket-id-clients
   kubectl -n tofu-system get externalsecret pocket-id-clients-vars
   ```
   Expect `import` actions for existing clients and, probably, in-place updates
   for names/callback URLs and the secret (Pocket ID does not reveal existing
   secrets, so the provider sets the 1Password value). Read the plan before approving.
4. Apply by setting `approvePlan` to the pending `plan-main-<rev>` name. Switch to
   `auto` only after a few clean plans.

## Add a new app

1. Create `oidc-<app>` in 1Password with `OIDC_<APP>_CLIENT_ID` (any 2-128 char
   slug) and `OIDC_<APP>_CLIENT_SECRET` (random, 16+ printable ASCII characters).
2. Add the two fields to `platform/pocket-id-clients/externalsecret.yaml` (the
   `dict` call and the `data` entries).
3. Add a line to `local.clients` in `terraform/pocket-id/main.tf`.
4. Add the app's own ExternalSecret reading the same item, and the
   `cluster.routine.sh/oidc-credentials` label on its HTTPRoute.

## Rotate a secret

Change the field in 1Password. The vars Secret refreshes within an hour and the
next plan shows a secret update. Approve it, and the app's ExternalSecret picks up
the same value on its own refresh.

## Caveats

- State is a Kubernetes Secret in `tofu-system` and contains client secrets. Move it
  to garage (`docs/tofu-controller.md`) before leaning on it.
- Requires OpenTofu >= 1.7 in the runner and a Pocket ID new enough to accept custom
  client IDs and secrets; the first plan will show if either is missing.
- Pin the provider version in `terraform/pocket-id/versions.tf` after the first run.
- Deleting a client from `local.clients` deletes it in Pocket ID on the next approved
  apply.
