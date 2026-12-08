# Downsize a Longhorn volume

Longhorn and Kubernetes cannot shrink an existing PVC. Instead, copy files to a
new, smaller PVC with [pv-migrate](https://github.com/utkuozdemir/pv-migrate), then
point the application at it. This follows the simpler approach in
[Longhorn discussion #4178](https://github.com/longhorn/longhorn/discussions/4178#discussioncomment-3023641).
There is no need to delete and recreate the production claim under its old name.

`scripts/downsize-volume` ties the copy to this repo's GitOps manifests:

1. `prepare` adds a smaller destination PVC alongside the original and sets
   `spec.suspend: true` on the consuming HelmRelease. Merge this preparation.
2. Stop the workload, then `migrate` checks the live claims and copies data.
   Only a successful copy changes `existingClaim` in the local manifest.
3. Set `spec.suspend: false` and merge the cutover. Flux/Helm starts the workload
   with its usual replica count and the new claim. Both PVCs remain declared in Git.

These are separate maintenance and cutover commits/PRs for each migration. Merging
the helper itself does not change any volumes or stop any workloads. Keeping the
suspension in Git prevents the parent Kustomization from undoing a CLI-only pause;
the other apps in the Flux layer can continue reconciling.

## Supported claims and prerequisites

- A standalone `storageClassName: longhorn`, `ReadWriteOnce`, filesystem PVC and
  its single consuming `app-template` HelmRelease must be in the same YAML file.
  For example, `services/general/actual.yaml` or `services/media/plex.yaml`.
- Python 3.10+ with PyYAML (`python3 -m pip install PyYAML`), `kubectl`, and a current
  [pv-migrate CLI](https://github.com/utkuozdemir/pv-migrate/blob/main/docs/cli-reference.md)
  with root-command migration and the `mount` strategy. The 2022 discussion uses
  an older CLI (`migrate` subcommand / `mnt2`); those commands are not used here.
- A tested backup, a maintenance window, and space for both volumes and their
  Longhorn replicas. Measure **used filesystem space**, including hidden files,
  and allow headroom for filesystem metadata and growth. Requested PVC capacity
  does not tell you how much data must fit; the helper cannot infer it offline.
- Both PVs must have live reclaim policy `Retain`. Longhorn's StorageClass in this
  repo defaults to that, but the helper checks the PVs themselves. If needed,
  explicitly patch the affected PVs to `Retain` before migration.

Chart-generated claims (`persistence.*.size`), operator-managed databases,
RWX shares, raw block volumes, and static NFS pools are outside this helper's
scope. Convert a chart-generated app-template claim to a standalone claim plus
`existingClaim` in a separate change first. Use the operator's documented
backup/restore workflow for CNPG, Kafka, or other operators. For a database on
a supported filesystem claim, shut it down cleanly before copying.

Operator-generated StatefulSet claims (prometheus-operator Alertmanager/
Prometheus, etc.) use the helper's second mode — `--storage-path` plus `--tmp`
— described below. The final PVC must reuse the StatefulSet-generated name,
so data is staged through a temporary PVC in two `pv-migrate` hops.

## Example: Actual, 4Gi to 2Gi

Names and sizes here are examples, not a recommendation for Actual's capacity.
Run from the repository root. Preparation and migration default to previews;
previews neither contact the cluster nor edit files.

```sh
scripts/downsize-volume prepare \
  --manifest services/general/actual.yaml --namespace actual \
  --source actual-data --dest actual-data-2gi --size 2Gi

# Repeat with --write to create the local preparation diff.
scripts/downsize-volume prepare \
  --manifest services/general/actual.yaml --namespace actual \
  --source actual-data --dest actual-data-2gi --size 2Gi --write
```

Review, commit, and merge that diff. Wait for the owning Flux Kustomization to
apply it; verify the live HelmRelease is suspended, no Helm action is in progress,
and the new PVC is Bound. The Longhorn class must provision without a consumer
(`Immediate` binding); a `WaitForFirstConsumer` class needs a separate provisioning
step and is not supported by this procedure.

```sh
flux reconcile kustomization services-general --with-source --context k0s-cluster
kubectl --context k0s-cluster -n actual get helmrelease actual -o yaml
kubectl --context k0s-cluster -n actual get pvc actual-data actual-data-2gi
kubectl --context k0s-cluster -n actual get deployments,statefulsets
```

Record the actual workload name and original replica count. Scale every consumer
to zero (substitute the name returned above), and wait for all its pods to be
fully removed. Disable autoscalers and scheduled jobs that could start consumers.
Ensure no other release/operator writes this volume: HelmRelease suspension does
not stop an operator or a CronJob. Do not let a second operator run this migration
at the same time.

```sh
kubectl --context k0s-cluster -n actual scale deployment/<actual-workload> --replicas=0
kubectl --context k0s-cluster -n actual get pods

scripts/downsize-volume migrate \
  --manifest services/general/actual.yaml --namespace actual \
  --source actual-data --dest actual-data-2gi --size 2Gi --context k0s-cluster

# Once ready, repeat with --execute.
scripts/downsize-volume migrate \
  --manifest services/general/actual.yaml --namespace actual \
  --source actual-data --dest actual-data-2gi --size 2Gi --context k0s-cluster --execute
```

The copy uses a single pod mounting both claims, pins both sides to the supplied
context, and preserves ownership, dotfiles, hard links, ACLs, xattrs, and sparse
files using rsync.
`--ignore-sizes` is intentional: the destination's requested capacity is smaller,
but its filesystem must still have room for the files. The source is mounted read
only by pv-migrate. No `--ignore-mounted`, destination deletion, PV rebinding, or
direct Longhorn device operations are used.

After success, the helper changes only the relevant `existingClaim` scalars,
preserving YAML comments, anchors, and formatting. Change the HelmRelease's
`spec.suspend` to `false`, review the diff, render the layer, and merge the cutover:

```sh
git diff -- services/general/actual.yaml
kubectl kustomize services/general/ > /tmp/services-general.yaml
# Commit/push/open and merge the cutover PR, then:
flux reconcile kustomization services-general --with-source --context k0s-cluster
flux reconcile helmrelease actual -n actual --context k0s-cluster
```

Verify the workload mounts the new PVC, becomes healthy, and its data is correct.
Helm should restore the declared replica count; if the chart explicitly uses zero
replicas or leaves scaling unmanaged, restore the recorded count deliberately.
Keep the old PVC until the new volume is backed up and the migration is accepted.

## Failure, retry, and rollback

If preflight or rsync fails, the script exits without editing `existingClaim` or
restarting anything. Leave the HelmRelease suspended while investigating. The
destination may contain a partial copy; fix the cause and repeat `migrate` with
the source still offline. Rsync's checksum comparison verifies existing files on
retry. The target must be dedicated to this migration and remain unused until
cutover. If source files have been deleted since an attempt, recreate a fresh
destination under a new name so stale target files cannot survive the retry.

Before cutover, rollback is simply setting `spec.suspend: false` in Git and merging
it, since `existingClaim` still points at the original. After cutover, pause the
HelmRelease in Git again, stop consumers, and assess writes made to the new volume.
The old PVC is a point-in-time rollback copy: switching back without reconciling
new writes loses those writes. Recover the data deliberately before changing
`existingClaim` back and resuming the application.

Cleanup is separate and manual. Remove the obsolete PVC document from Git only
after verifying the new volume and backup, then explicitly delete the old PVC if
the Flux layer has `prune: false`. With `Retain`, deleting the PVC still leaves the
PV and Longhorn data; reclaim that storage separately after checking its identity.
In app-template mode the helper never deletes either claim or volume. Operator
mode is the exception: it deletes the source PVC (its `Retain` PV is left as an
orphan holding the old data) so the same-name claim can be recreated.

If the goal is only to reclaim physical disk blocks after deleting files, consider
Longhorn's [filesystem trim](https://longhorn.io/docs/1.13.0/nodes-and-volumes/volumes/trim-filesystem/)
and snapshot cleanup instead. That can avoid migration, but it does not reduce the
PVC's advertised capacity or update its requested size in Git.

## Operator-managed claims: Alertmanager, 1Gi to 256Mi

The Alertmanager PVC is generated by prometheus-operator from
`alertmanager.alertmanagerSpec.storage.volumeClaimTemplate` in
`platform/monitoring/prometheus-stack.yaml`; there is no standalone PVC or
`existingClaim` to repoint. Operator mode instead:

1. `prepare` suspends the HelmRelease, rewrites the storage scalar at
   `--storage-path` to the new size, and adds a tmp PVC (default size: the
   source size) to the manifest. Merge; verify the live release is suspended
   and the tmp PVC is Bound. Suspension is what prevents the operator from
   recreating the old claim at the old size once it is deleted.
2. With the consumer scaled to zero, `migrate --execute` copies
   source → tmp, deletes the source PVC (leaving its `Retain` PV orphaned),
   creates a same-name PVC at the new size via `kubectl apply` (the operator
   adopts it on cutover — do not hand-create it in Git; its name would
   collide with the generated claim), then copies tmp → new claim.
3. Unsuspend in Git and merge the cutover; verify the workload mounts the
   new claim and its data is correct. Then clean up manually: remove the tmp
   PVC document from Git, delete the tmp PVC, and reclaim the orphaned old
   PV/Longhorn volume after checking its identity.

```sh
scripts/downsize-volume prepare \
  --manifest platform/monitoring/prometheus-stack.yaml --namespace monitoring \
  --source alertmanager-kube-prometheus-stack-db-alertmanager-kube-prometheus-stack-0 \
  --tmp alertmanager-tmp --size 256Mi \
  --storage-path alertmanager.alertmanagerSpec.storage.volumeClaimTemplate.spec.resources.requests.storage

# Repeat with --write, commit, merge, wait for Flux. Record the StatefulSet
# name and replica count, then scale it to zero and wait for the pod to be
# fully removed before migrating.
kubectl --context k0s-cluster -n monitoring scale sts/alertmanager-kube-prometheus-stack --replicas=0

scripts/downsize-volume migrate \
  --manifest platform/monitoring/prometheus-stack.yaml --namespace monitoring \
  --source alertmanager-kube-prometheus-stack-db-alertmanager-kube-prometheus-stack-0 \
  --tmp alertmanager-tmp --size 256Mi \
  --storage-path alertmanager.alertmanagerSpec.storage.volumeClaimTemplate.spec.resources.requests.storage \
  --context k0s-cluster --execute
```

The tmp claim must fit the used filesystem space; it defaults to the source
size so no separate measurement is needed for the staging copy. Measure the
*destination* size against used space (including hidden files) as usual —
`--ignore-sizes` only waives the capacity comparison, not the data fit.
Keep the tmp PVC until the new volume is backed up and the migration is
accepted; it is the only copy of the data between the two hops.

## Local verification

```sh
python3 -m unittest discover -s scripts/tests -p 'test_downsize_volume.py' -v
```

The tests use fake cluster responses and a fake copy process. An actual migration
must still be rehearsed on disposable Longhorn volumes before valuable data.
