# Pocket ID clients as code

OIDC clients for Pocket ID are declared in `terraform/pocket-id/` and reconciled by
tofu-controller (`platform/pocket-id-clients/`). Adding an app's credentials is one
step: **add one line to `local.clients`**. The apply creates the client in Pocket ID,
generates its secret, and stores both in 1Password as the item `pocketid-<key>`
(`username` = client ID, `password` = client secret).

```
local.clients ─► Pocket ID client ◄─ secret ─┐
                                              ├── same value, never in state
        ephemeral random ─► 1Password item ───┘ (write-only, read back ephemerally)
                                   │
                                   └─► ExternalSecret ─► app (as today)
```

## Why the secrets are not in state

- `ephemeral "random_password"` exists only during an apply.
- It is written to 1Password with `onepassword_item.password_wo` (write-only).
- Pocket ID then receives the value **read back from 1Password**
  (`ephemeral "onepassword_item"` into `pocketid_client_secret.secret_wo`), so the two
  can never disagree, even after a half-failed apply.
- Only the client ID (not a secret) is stored in state.

## One-time setup

1. In 1Password create a service account with read/write on `homelab-k8s`, and add
   its token as field `OP_SERVICE_ACCOUNT_TOKEN` on a new item `tofu` in `homelab-k8s`.
   Add a long random `STATIC_API_KEY` field to the existing `pocket-id` item.
2. Merge. Check the plan (plan only; `approvePlan` is empty):
   ```sh
   kubectl -n tofu-system get terraform pocket-id-clients
   ```
   Expect imports of the existing clients, one new `pocketid-<key>` item and one new
   client secret per client. Existing secrets are not touched or revoked.
3. Approve by setting `approvePlan` to the pending `plan-main-<rev>` name.
4. Move each app to the new item (one ExternalSecret edit per app):
   `oidc-<app>/OIDC_<APP>_CLIENT_ID|SECRET` becomes `pocketid-<app>/username|password`.
   Then revoke the old secret in the Pocket ID UI and delete the old `oidc-<app>` item.
   Once every client is in state, delete `legacy_client_ids`.

## Add an app

1. Add a line to `local.clients` in `terraform/pocket-id/main.tf` and merge.
2. Approve the plan. The 1Password item `pocketid-<key>` appears.
3. The app needs its usual consumer side: an ExternalSecret reading
   `pocketid-<key>/username` and `/password` into the Secret the app expects, and
   (for gateway-protected apps) the `cluster.routine.sh/oidc-credentials` label.

## Rotate

Set `rotation = { radarr = 2 }` (vars in `platform/pocket-id-clients/terraform.yaml`
or a default in `variables.tf`) and approve: a new random secret goes to 1Password,
then to Pocket ID as an additional secret (the old one is revoked with
`create_before_destroy`). Apps pick up the new value on their next ExternalSecret refresh.

## Caveats

- Needs OpenTofu >= 1.11 in the runner (v0.17.0 should bundle it; the plan log prints it),
  and a Pocket ID recent enough for `secret_wo` (documented as 2.14+).
- The 1Password write token is the most powerful credential here: it can rewrite every
  item in `homelab-k8s`. Scope it to that vault only.
- State is still a Kubernetes Secret in `tofu-system`; it no longer contains client
  secrets, but move it to garage (`docs/tofu-controller.md`) for durability.
- Pin the three providers in `terraform/pocket-id/versions.tf` after the first init.
- Deleting a line from `local.clients` deletes the client and its 1Password item.
