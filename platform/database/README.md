# Database Management

Initial creation of roles & databases is currently manual.

```sql
-- create the role and add to secrets
CREATE ROLE name WITH LOGIN
ENCRYPTED PASSWORD 'password';

-- create the database
CREATE DATABASE name WITH OWNER 'owner'
```

## Backups

`postgresql-18` is backed up to B2 by the CNPG Barman Cloud plugin (continuous
WAL archiving + daily base backups, point-in-time recovery). See
[docs/backups-postgres.md](../../docs/backups-postgres.md) for restore steps.

## Kafka replication

`kafka-development` runs 3 brokers (one per node, enforced by pod
anti-affinity) with replication factor 3 and `min.insync.replicas: 2`, so
producers using `acks=all` keep working with one node down.

Replication factor is fixed when a topic is created: changing the broker
defaults or a `KafkaTopic`'s `spec.replicas` does **not** move existing
partitions (the topic operator reports the change as unsupported without
Cruise Control). Topics created before the move to RF 3, including the
internal `__consumer_offsets` and `__transaction_state`, stay at RF 2 until
reassigned. Since the data here is disposable, the simplest options are:

- delete the `KafkaTopic` (and, for the internal topics, the broker PVCs) and
  let it be recreated at RF 3, or
- generate and run a reassignment with `kafka-reassign-partitions.sh` inside a
  broker pod, adding a third replica to every partition.

Until then, with RF 2 and `min.insync.replicas: 2` a node failure blocks
writes to the affected partitions.
