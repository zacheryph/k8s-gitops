# Backups

Each kind of data is backed up by the tool built for it, to one Backblaze B2
bucket, and every path has a freshness alert. Velero is gone.

| Data | Where it lives | How it's protected | RPO | Retention |
|---|---|---|---|---|
| App state (configs, SQLite DBs, Forgejo repos, …) | Longhorn volumes | Longhorn-native backup → B2 `longhorn/` | 24h | 14 daily + 8 weekly |
| PostgreSQL (`postgresql-18`: authelia, forgejo, mattermost, vaultwarden) | CNPG | Barman Cloud plugin: continuous WAL + daily base backup → B2 `cnpg/` | ~5 min (PITR) | 30-day recovery window |
| Kubernetes objects | Git | Flux re-applies from this repo; secrets are SOPS-encrypted in git | — | git history |
| Media, NVR, photos, Garage data | NAS over NFS | **Not backed up by the cluster, ever.** NAS snapshots/replication own it | — | — |
| Prometheus TSDB, Loki, dev Kafka | Longhorn | Not backed up (regenerable / disposable) | — | — |

## Why this shape

The old setup used Velero file-system backup (node-agent + Kopia) for
everything, plus CSI snapshot data movement for `database`. It failed in
every way that matters:

- `daily` had no NFS skip policy, so it tried to upload Plex's ~20 TB NFS
  library, never finished, and the Velero server restarted mid-run (marking
  the backup `Failed`) every day.
- File-system backup only sees volumes mounted by a *running* pod, so any app
  scaled to zero (e.g. `sabnzbd`) was silently never backed up.
- `weekly` had both volume paths disabled — it was manifests only.
- Postgres was backed up as crash-consistent block snapshots, not as a
  database.
- Nothing alerted, and Alertmanager has no receivers.

The replacement:

- **Longhorn backups** operate on the block volume itself, work whether or
  not a pod is running (`allow-recurring-job-while-volume-detached`), are
  incremental per volume, and are restored natively from the Longhorn UI.
  The filesystem is frozen while the snapshot is taken
  (`freeze-filesystem-for-snapshot`), so SQLite-backed apps get
  filesystem-consistent copies. NFS volumes aren't Longhorn volumes, so
  they can't be included by accident.
- **Barman Cloud** is Postgres-aware: a base backup plus a continuous WAL
  archive gives point-in-time recovery to any moment in the retention window.
- **Git is the backup for cluster objects.** Every Secret outside Flux is
  regenerable (cert-manager/ACME, Envoy, webhooks, the Tailscale operator
  state). The one exception is the **`sops-gpg` private key**, which only
  lives in `flux-system`: keep an offline copy (password manager), or
  nothing in `config/secrets.yaml` can be decrypted after a rebuild.

## How volumes are selected

Longhorn puts every volume with no recurring-job labels into the `default`
group, and `backup-daily` / `backup-weekly` target `default`. **New Longhorn
PVCs are backed up automatically** with no config.

To opt a PVC out (regenerable data, or data with its own backup path), label
it so Longhorn moves it to the `no-backup` group:

```yaml
metadata:
  labels:
    recurring-job.longhorn.io/source: enabled
    recurring-job-group.longhorn.io/no-backup: enabled
```

Currently opted out, via each operator's PVC template:

| PVC | Set in |
|---|---|
| `database/postgresql-18-*` | `Cluster.spec.inheritedMetadata` (backed up by Barman instead) |
| `database/data-kafka-development-broker-*` | `KafkaNodePool.spec.template.persistentVolumeClaim` |
| `monitoring/prometheus-…-db-…` | `prometheus-stack.yaml` `volumeClaimTemplate` |
| `monitoring/storage-loki-0` | `loki.yaml` `singleBinary.persistence.labels` |

StatefulSet templates don't relabel PVCs that already exist, so the cutover
labels them once by hand (below).

Config lives in `core/longhorn-backup.yaml` (as Longhorn CRs rather than Helm
values, so it applies while the Longhorn HelmRelease is suspended) and
`platform/database/postgresql-18.yaml`. The plugin is installed by
`core/operators/plugin-barman-cloud.yaml`.

## Monitoring

`platform/monitoring/backup-rules.yaml`:

| Alert | Fires when |
|---|---|
| `LonghornVolumeBackupStale` | a non-opted-out volume has no completed backup in 36h, or ever |
| `LonghornBackupFailed` | a Longhorn backup is in `Error` |
| `PostgresBaseBackupStale` / `PostgresBaseBackupMissing` | no completed base backup in 36h / at all |
| `PostgresWALArchivingFailing` / `PostgresWALArchivingStale` | WAL archive errors, or the primary hasn't archived in 30 min |

Longhorn 1.10 exports no "last backup time" metric, so freshness comes from
kube-state-metrics reading `Volume.status.lastBackupAt` and CNPG
`Backup.status.stoppedAt` (custom resource state in `prometheus-stack.yaml`).

> **Alertmanager has no receivers configured.** These alerts are visible in
> Alertmanager/Prometheus but are not sent anywhere until a receiver is added.

## B2 setup

One bucket, two prefixes, one application key per writer:

1. Bucket settings:
   - **Lifecycle: "Keep only the last version of the file".** Longhorn and
     Barman delete expired backups themselves; B2's default keeps every
     deleted version as a hidden file forever, and you pay for them.
   - **Default encryption: SSE-B2** (enable).
2. Application keys (Read and Write, restricted to the bucket):
   - `longhorn` → **file name prefix** `longhorn/`
   - `cnpg` → **file name prefix** `cnpg/`
3. Cluster secrets (`scripts/cluster-secrets set <KEY>`, value on stdin):

   | Key | Value |
   |---|---|
   | `BACKUP_B2_BUCKET` | bucket name |
   | `BACKUP_B2_REGION` | e.g. `us-west-004` |
   | `BACKUP_B2_ENDPOINT` | e.g. `s3.us-west-004.backblazeb2.com` (no scheme) |
   | `LONGHORN_B2_KEY_ID` / `LONGHORN_B2_APPLICATION_KEY` | `longhorn` key |
   | `CNPG_B2_KEY_ID` / `CNPG_B2_APPLICATION_KEY` | `cnpg` key |

   Flux substitutes unset variables with empty strings, so these must exist
   before the change merges.

## Cutover

`platform` and `core` use `prune: false`: deleting Velero from git does not
remove it from the cluster, so it is removed by hand. Do it before wiping B2
so nothing is writing to the bucket.

```sh
# 1. Stop Flux re-applying Velero while it's being removed
flux suspend kustomization platform

# 2. Remove Velero (Schedules first so nothing new starts)
kubectl -n velero delete schedules.velero.io --all
kubectl -n velero delete helmrelease velero velero-ui
kubectl delete ns velero
kubectl get crd -o name | grep 'velero.io' | xargs kubectl delete
kubectl delete clusterrolebinding velero-server velero-ui --ignore-not-found
kubectl delete clusterrole velero-ui --ignore-not-found

# 3. Velero's CSI snapshots were Retain: the Longhorn snapshots behind them
#    are still using disk. Flip to Delete so removing them frees the space.
for vsc in $(kubectl get volumesnapshotcontents -o json \
    | jq -r '.items[] | select(.spec.volumeSnapshotClassName=="longhorn-velero") | .metadata.name'); do
  kubectl patch volumesnapshotcontent "$vsc" --type merge -p '{"spec":{"deletionPolicy":"Delete"}}'
  kubectl delete volumesnapshotcontent "$vsc"
done
kubectl delete volumesnapshotclass longhorn-velero

# 4. Label existing StatefulSet PVCs out of the default backup group
for pvc in database/postgresql-18-1 database/postgresql-18-2 \
    database/data-kafka-development-broker-{0,1,2} \
    monitoring/prometheus-kube-prometheus-stack-db-prometheus-kube-prometheus-stack-0 \
    monitoring/storage-loki-0; do
  kubectl -n "${pvc%%/*}" label pvc "${pvc#*/}" --overwrite \
    recurring-job.longhorn.io/source=enabled \
    recurring-job-group.longhorn.io/no-backup=enabled
done
```

5. Wipe the B2 bucket, apply the bucket settings and create the keys
   ([B2 setup](#b2-setup)).
6. Set the cluster secrets, commit `config/secrets.yaml`, merge.
7. Resume and reconcile:

   ```sh
   flux resume kustomization platform
   flux reconcile kustomization core --with-source
   flux reconcile kustomization platform
   ```

8. Remove the now-unused secrets and the Velero UI's OIDC client in
   Pocket ID:

   ```sh
   for k in VELERO_B2_BUCKET VELERO_B2_REGION VELERO_B2_ENDPOINT VELERO_B2_KEY_ID \
       VELERO_B2_APPLICATION_KEY OIDC_VELERO_UI_CLIENT_ID OIDC_VELERO_UI_CLIENT_SECRET \
       VELERO_UI_ADMIN_PASSWORD VELERO_UI_PASSPHRASE; do
     scripts/cluster-secrets remove "$k"
   done
   ```

## Verify

```sh
# Longhorn can reach B2
kubectl -n longhorn-system get backuptarget default   # AVAILABLE=true

# Each volume's group (no-backup on the 7 opted-out PVCs, default elsewhere)
kubectl -n longhorn-system get volumes.longhorn.io -o json | jq -r \
  '.items[] | [.status.kubernetesStatus.namespace + "/" + .status.kubernetesStatus.pvcName,
   ([.metadata.labels // {} | keys[] | select(startswith("recurring-job"))] | join(","))] | @tsv'

# Postgres: WAL archiving healthy and the immediate base backup completed
kubectl -n database get cluster postgresql-18 \
  -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")]}'
kubectl -n database get backups.postgresql.cnpg.io
```

The first Longhorn backups run at 03:00. To get one immediately, use
**Create Backup** on a volume in the Longhorn UI.

**Rehearse a restore of each kind** (below) before relying on it.

## Restore

### A Longhorn volume

1. Scale the workload to zero.
2. Longhorn UI → **Backup** → the volume → pick a backup → **Restore**. Give
   it a new volume name.
3. On the restored volume: **Create PV/PVC**, with the original namespace
   and PVC name, after deleting the old PVC (`reclaimPolicy: Retain` keeps
   the old PV's data until you delete it).
4. Scale the workload back up.

### PostgreSQL (point in time)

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
