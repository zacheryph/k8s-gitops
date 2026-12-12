# PostgreSQL backups

`postgresql-18` (authelia, forgejo, mattermost, vaultwarden, …) is backed up
by the CloudNativePG **Barman Cloud plugin** to Backblaze B2, prefix `cnpg/`:

| What | How | RPO | Retention |
|---|---|---|---|
| WAL | archived continuously by the plugin sidecar (CNPG forces a WAL switch at least every 5 min) | ~5 min | 30-day recovery window |
| Base backup | `ScheduledBackup` daily at 02:00, plus one immediately when first applied | — | 30-day recovery window |

A base backup plus the WAL after it can be restored to **any point in time**
in the window. That's why Postgres doesn't rely on volume backups: a block
copy of a running database is only crash-consistent, and only as fresh as the
last snapshot.

Config:

- `core/operators/plugin-barman-cloud.yaml`: the plugin (needs cert-manager
  and the CNPG operator).
- `platform/database/postgresql/postgresql-18.yaml`: the cluster's `plugins` entry, the
  `b2` ObjectStore (retention, compression, credentials), the
  ScheduledBackup, the PodMonitor and the alerts.

The cluster's PVCs carry the Longhorn `no-backup` labels
(`Cluster.spec.inheritedMetadata`), so they're left out of Longhorn volume
backups (see [backups.md](backups.md)).

## Encryption

Uploads go over TLS. At rest the files are protected by the bucket's default
**SSE-B2** encryption only. Backblaze holds that key, so anyone with read
access to `cnpg/` can read the backups. barman-cloud has no client-side
encryption.

The stronger option is **SSE-C**: set `s3Credentials.sseCustomerKey` on the
ObjectStore to a Secret holding a 256-bit key. B2 then encrypts with a key it
doesn't keep, and the backups can't be read without it. Losing that key means
the backups are unrecoverable, so it would need an offline copy alongside the
`sops-gpg` key. It's not enabled yet.

## Monitoring

Alerts are in `postgresql-18.yaml` (PrometheusRule `postgresql-18-backups`),
fed by the instances' metrics endpoint:

| Alert | Fires when |
|---|---|
| `PostgresBaseBackupStale` | no available base backup newer than 36h (or none at all) |
| `PostgresBackupMetricsMissing` | the plugin's backup metrics aren't being scraped |
| `PostgresBaseBackupFailed` | the latest base backup attempt failed |
| `PostgresWALArchivingFailing` | WAL archive errors in the last 30 min |
| `PostgresWALArchivingStale` | the primary hasn't archived WAL in 30 min |

> Alertmanager has no receivers configured, so these alerts show in
> Alertmanager and Prometheus but aren't sent anywhere yet.

## B2 setup

1. In the backup bucket (bucket settings are in [backups.md](backups.md#b2-setup)),
   create an application key `cnpg` with Read and Write access, restricted
   to the bucket and **file name prefix** `cnpg/`.
2. Cluster secrets (`scripts/cluster-secrets set <KEY>`, value on stdin):

   | Key | Value |
   |---|---|
   | `BACKUP_B2_BUCKET` | bucket name (shared with Longhorn) |
   | `BACKUP_B2_ENDPOINT` | e.g. `s3.us-west-004.backblazeb2.com` (no scheme, shared with Longhorn) |
   | `CNPG_B2_KEY_ID` / `CNPG_B2_APPLICATION_KEY` | `cnpg` key |

   Flux substitutes unset variables with empty strings, so these must exist
   before the change merges.

## Cutover

`inheritedMetadata` only labels PVCs that CNPG creates from now on. Label the
existing ones out of Longhorn's default backup group by hand:

```sh
for pvc in $(kubectl -n database get pvc -l cnpg.io/cluster=postgresql-18 -o name); do
  kubectl -n database label "$pvc" --overwrite \
    recurring-job.longhorn.io/source=enabled \
    recurring-job-group.longhorn.io/no-backup=enabled
done
```

After merging, reconcile the credentials, plugin and PostgreSQL cluster in
dependency order.

```sh
flux reconcile kustomization cluster-secrets --with-source
flux reconcile kustomization operators-database
flux reconcile kustomization postgresql
```

Adding the plugin rolls the Postgres instances (switchover to a replica first)
to add the sidecar.

## Verify

```sh
# Plugin sidecar running, WAL archiving healthy
kubectl -n database get cluster postgresql-18 \
  -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")]}'

# The immediate base backup completed
kubectl -n database get backups.postgresql.cnpg.io

# Recovery window as the plugin sees it
kubectl -n database get objectstore b2 -o jsonpath='{.status}'
```

**Rehearse a restore** (below) before relying on it.

## Restore (point in time)

Restore into a **new** cluster from the object store, then repoint apps
(`${POSTGRES_ADDRESS}`) or swap names:

```yaml
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: postgresql-18-restore
  namespace: database
spec:
  instances: 1
  imageName: <same image as postgresql-18>
  storage:
    storageClass: longhorn
    size: 10Gi
  bootstrap:
    recovery:
      source: origin
      recoveryTarget:
        targetTime: "2026-12-07 12:00:00+00"   # omit for latest
  externalClusters:
    - name: origin
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters:
          barmanObjectName: b2
          serverName: postgresql-18
```

Don't add the WAL-archiver plugin to the restored cluster with the same
`serverName`, or it will write into the original's archive.
