# Downsize a PVC

Longhorn and Kubernetes cannot shrink an existing PVC. `scripts/downsize-volume`
works around that by copying the data to a same-name PVC at a smaller size,
staging through a temporary PVC with
[pv-migrate](https://github.com/utkuozdemir/pv-migrate):

```
old PVC --pv-migrate--> downsize-tmp --(delete old PVC, recreate same name
at new size)--> pv-migrate --> new PVC
```

## Usage

```sh
scripts/downsize-volume <volume> <new-size>
```

- `volume`: PVC name, or `namespace/name` (e.g.
  `monitoring/alertmanager-kube-prometheus-stack-db-alertmanager-kube-prometheus-stack-0`).
  A bare name uses the current context's namespace.
- `new-size`: whole binary size, e.g. `256Mi`, `2Gi`. Must be smaller than
  the current PVC.

Prerequisites: bash, `kubectl`, `jq`, and
[pv-migrate](https://github.com/utkuozdemir/pv-migrate/blob/main/docs/cli-reference.md)
3.x. Copies use the `mount` strategy, falling back to `clusterip`.

## Before you run it

1. **Stop the workload.** The script refuses to run while any pod mounts the
   volume (and checks again right before deleting it), but it does not scale
   anything for you. Scale the consumer to zero and wait for its pods to be
   fully removed. If an operator owns the workload (e.g. Prometheus operator
   for Alertmanager), pause the operator's resource too, or it will scale the
   pod back up.
2. **Suspend Flux.** If the PVC carries Flux ownership labels, the script
   refuses to run until that Kustomization or HelmRelease is suspended
   (`flux suspend kustomization -n flux-system <name>`). Otherwise Flux can
   re-create the claim at the old size while it is being swapped. PVCs with
   `ownerReferences` (e.g. CloudNativePG) are refused outright.
3. **Measure used space** (including hidden files) and confirm the new size
   fits it with headroom. Requested PVC capacity is not used space.
4. **Have a tested backup.** If a copy fails midway, the script exits and
   tells you which PVC holds the data (usually `downsize-tmp`). On success it
   deletes the tmp PVC, but its PV is kept (`Retain`) as a second copy until
   you delete it.
5. Run one migration per namespace at a time: the tmp PVC name (`downsize-tmp`) is fixed,
   and the script refuses to start if it already exists.

## After it runs

The script prints a banner, but the short version:

- **Update the size in GitOps now,** then resume what you suspended. Set the
  PVC / `volumeClaimTemplate` size in your manifest to the new size, or Flux
  will try to apply the old size (and fail, since PVCs cannot shrink). The
  script never touches Git.
- **Reclaim the orphaned PVs.** The old PVC's PV (and the tmp PVC's PV) are
  left behind under `Retain` and still hold the old volume data. Delete them
  manually after verifying the app — check the PV name first.
- **Verify** the workload mounts the new claim and its data is correct,
  then restore its replica count.

## Rehearse first

Run a migration on a disposable Longhorn volume before using it on valuable
data. The script asks for confirmation after its preflight checks pass.

If the goal is only to reclaim physical disk blocks after deleting files,
consider Longhorn's [filesystem trim](https://longhorn.io/docs/1.13.0/nodes-and-volumes/volumes/trim-filesystem/)
and snapshot cleanup instead. That can avoid migration, but it does not
reduce the PVC's advertised capacity or update its requested size in Git.
