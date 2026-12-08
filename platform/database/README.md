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
