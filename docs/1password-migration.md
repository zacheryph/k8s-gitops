# SOPS → 1Password migration

Phase 1 of moving secrets out of SOPS: copy every live secret into 1Password,
without changing the cluster. External Secrets (`core/external-secrets*`,
`ClusterSecretStore/onepassword`) already exists; nothing consumes it yet.

## Run it

Needs the PGP key (`sops decrypt`) and the 1Password CLI signed in with
permission to create items in both vaults.

```sh
op vault create homelab-k8s
op vault create homelab-bootstrap
scripts/migrate-secrets-to-1password            # dry run: lists items and field names only
scripts/migrate-secrets-to-1password --apply    # creates items; existing items are skipped
```

Values go to `op` on stdin and are never printed. Re-running is safe. The
script fails if `config/secrets.yaml` holds a key that is neither mapped nor
in its dead list, so new keys are not silently dropped. Item and field names
below come from `ITEMS` in the script.

## Vaults

| Vault | Read by | Purpose |
|---|---|---|
| `homelab-k8s` | External Secrets service account (read-only on this vault) | One item per app; the source for `ExternalSecret`s. |
| `homelab-bootstrap` | humans only | Things the cluster must not read, or needs before ESO works. |

After migrating, create the ESO service account with access to `homelab-k8s`
only. `ONEPASSWORD_VAULT` in the cluster is the `homelab-k8s` name.

## Items

Field labels equal the existing variable names, so a later `ExternalSecret`
can use `remoteRef.key: <item>/<FIELD>` and manifests keep today's names.
All fields are stored as concealed values.

### `homelab-k8s`: credentials

| Item | Fields | Notes |
|---|---|---|
| `cloudflare` | `CERT_MANAGER_CLOUDFLARE_TOKEN`, `EXTERNAL_DNS_CLOUDFLARE_TOKEN` | third-party; split into two scoped tokens later |
| `smtp` | `SMTP_USERNAME`, `SMTP_PASSWORD` | host/port are in `cluster-config` |
| `b2-backups` | `LONGHORN_B2_*`, `CNPG_B2_*` key id + application key | bucket/region/endpoint are in `cluster-config` |
| `tailscale` | `TAILSCALE_OAUTH_CLIENT_ID/SECRET` | third-party |
| `opnsense` | `OPNSENSE_API_KEY/SECRET` | host is in `cluster-config` |
| `adguard` | `ADGUARD_HOME_USERNAME/PASSWORD` | URL is in `cluster-config` |
| `neolink-camera` | `CAMERA_REOLINK_E1_USERNAME/PASSWORD` | address is in `cluster-config` |
| `maxmind` | `MAXMIND_LICENSE_KEY` | used by Pocket ID |
| `pocket-id` | `POCKETID_ENCRYPTION_KEY` | **never change**; losing it locks Pocket ID's stored data |
| `garage` | `GARAGE_ADMIN_TOKEN`, `GARAGE_METRICS_TOKEN`, `GARAGE_RPC_SECRET` | generated; RPC secret must stay stable |
| `postgres-roles` | `POSTGRES_{FORGEJO,HOME_ASSISTANT,IMMICH,VAULTWARDEN}_PASSWORD` | must match the role passwords in the database |
| `vaultwarden` | `VAULTWARDEN_ADMIN_TOKEN` | argon2 hash; the raw token was unused and is not migrated |
| `forgejo` | `SERVICES_INIT_PASSWORD`, `FORGEJO_RUNNER_UUID`, `FORGEJO_RUNNER_TOKEN` | runner values come from Forgejo |
| `paseo` | `PASEO_PASSWORD` | |
| `tofu-state-s3` | `TOFU_STATE_S3_ACCESS_KEY/SECRET` | same pair as `tofu` in `garage-s3-keys` |
| `garage-s3-keys` | `S3_<NAME>_ACCESS_KEY/SECRET_KEY` for loki, forgejo, fourteen, hermes, tofu | from `platform/garage/s3-keys.yaml`; Garage imports these |
| `oidc-<app>` | `OIDC_<APP>_CLIENT_ID/SECRET` | one per Pocket ID client: alertmanager, frigate, garage, grafana, longhorn, paseo, prometheus, radarr, sabnzbd, sonarr, sonarr-anime, zwave |

### `homelab-k8s`: not credentials, kept private on purpose

`cluster-config` holds the values that would reveal where services live:
domains (`CLUSTER_DOMAIN`, `WEB_DOMAIN`, `CLUSTER_EXTERNAL_DOMAIN`,
`OIDC_ISSUER_URL`), addressing (`ROUTER_IP`, `NAS_ADDRESS`,
`LOAD_BALANCER_*`, `CLOUD_EXTERNAL_IP`, ASNs, Postgres host), identity
(`USER_EMAIL`, `USER_USERNAME`, `ORGANIZATION_NAME`), SMTP/OPNsense/AdGuard
hosts, camera address, B2 bucket/region/endpoint and `CLUSTER_TIMEZONE`.

`undecided-review-then-delete` holds keys with no manifest reference that are
not yet confirmed dead (camera/MQTT passwords, `GITHUB_ROUTINE_APP_ID`). Delete
the item once they are cleared.

### `homelab-bootstrap`

| Item | Fields | Notes |
|---|---|---|
| `onepassword-service-account` | `ONEPASSWORD_SA_TOKEN`, `ONEPASSWORD_VAULT` | a record only; the cluster still receives these from `cluster-secrets` until Phase 4 |
| `octo-sts-github-app` | `app-id`, `private-key.pem` | from `platform/security/octo-sts-github-app.secret.yaml` |

Not migrated (dead, see #3991): Hermes, OpenClaw, ZeroClaw, bb, MinIO,
Authelia, Mattermost keys, `GITHUB_PERSONAL_TOKEN`, `MAPBOX_TOKEN` and
similar. Also keep the PGP private key itself in this vault by hand.

## After running

1. Spot-check a few items in the 1Password app (`op item get cloudflare --vault homelab-k8s --format json | jq '.fields[].label'`).
2. Create the ESO service account with read access to `homelab-k8s` only.
3. Continue with Phase 1 of the plan: one `ExternalSecret` pilot, then
   migrate consumers one PR at a time. SOPS stays authoritative until each
   consumer has moved.
