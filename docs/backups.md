# Backups and restoring

SkoolHaus keeps two things that can't be made again: the Postgres database and the
uploaded files (photos, documents, logos, generated PDFs and exports). Both are backed up
every night by the `backup` service in `docker-compose.full.yml`.

## How it works

- At `BACKUP_AT` (02:00 by default, in `BACKUP_TZ`, Asia/Kolkata by default) the service
  runs `docker/backup/backup-once.sh`:
  - `pg_dump --format=custom` of the whole database, checked with `pg_restore --list`;
  - a `tar.gz` of the files folder (`/srv/data/files` in the `appdata` volume);
  - a `SHA256SUMS` list of both.
- Each night's set goes in its own folder in the `backups` volume
  (`/backups/20270101T203000Z/`). Sets older than `BACKUP_KEEP_DAYS` (14) are removed; the
  newest is always kept. `/backups/LATEST` names the newest set and `/backups/last-ok`
  holds the time of the last good one.
- When `BACKUP_S3_BUCKET` is set, the set is also copied to that bucket (AWS S3,
  Cloudflare R2, MinIO, DigitalOcean Spaces or any S3-compatible storage) under
  `BACKUP_S3_PREFIX/<set>/`, with server-side encryption. This is off until you set it.
- A failed backup prints `BACKUP FAILED` in the service's log and writes
  `/backups/last-failed`; the next night tries again. Alert on that log line, or on
  `last-ok` being more than a day old.

Take a backup now: `docker compose -f docker-compose.full.yml run --rm backup /opt/backup/backup-once.sh`

## What is not in the backup

Keep these in a password manager or secrets store, apart from the backups. Without them a
restored database is of little use, and with them a stolen backup is readable:

- `SECRET_KEY`, `IDENTITY_ENCRYPTION_KEY` (Aadhaar and other government numbers) and
  `TOTP_ENCRYPTION_KEY` (authenticator secrets). A restore needs the same keys.
- `JWT_PRIVATE_KEY_PEM` (or the key file in `/srv/data/keys`). Losing it only signs
  everyone out.
- Gateway, SMS and email credentials set in the environment.

## Restoring

Restore into a new database; nothing is ever overwritten.

```
docker compose -f docker-compose.full.yml run --rm backup \
  /opt/backup/restore.sh /backups/20270101T203000Z classhive_restored /srv/restore
```

This checks the checksums, creates `classhive_restored` owned by `classhive_owner`,
restores the dump in one transaction (stopping at the first error) and unpacks the files
into `/srv/restore/files`. The roles `classhive_owner` and `classhive_app` must exist on the
server (`docker/postgres-init.sql` makes them). To copy a set back from the bucket first:
`aws s3 cp --recursive s3://<bucket>/<prefix>/<set>/ /backups/<set>/` (add
`--endpoint-url` for R2, MinIO or Spaces).

Then stop the API, worker and beat, point `DATABASE_URL` and `DATABASE_MIGRATION_URL` at
the new database (or rename it: `ALTER DATABASE classhive RENAME TO classhive_old;
ALTER DATABASE classhive_restored RENAME TO classhive;`), put the files back in the
`appdata` volume's `files` folder, and start them again. If the backup is older than the
code, run `alembic upgrade head` first; `/health/ready` reports a database that is not at
the expected migration.

## The restore drill

A backup that was never restored is a hope. `docker/backup/drill.sh` restores the newest
set into a scratch database, checks it (migration version, row-level security, the app
role's grants, the organisations, accounts and audit rows, the files archive) and drops
it again. Run it at least once a month, and after any change to the database setup:

```
docker compose -f docker-compose.full.yml run --rm backup /opt/backup/drill.sh
```

Set `DRILL_MIN_ORGS` to fail the drill when fewer organisations come back than you know
you have. On a machine with Postgres tools the same scripts run outside Docker: they read
the usual `PGHOST`, `PGUSER`, `PGPASSWORD` and `BACKUP_DIR` variables.

## What you must set up

- **Off-site copies.** The `backups` volume lives on the same machine as the database. Set
  `BACKUP_S3_BUCKET` (and the endpoint, region and keys) to a bucket in another place.
  Give the keys permission to write only (no delete), and turn on versioning with an
  object lock or a lifecycle rule on the bucket, so this server can't remove old backups.
- **Or a managed database.** With a managed Postgres (AWS RDS, Google Cloud SQL, Azure,
  DigitalOcean, Supabase and the like) turn on its automatic backups with point-in-time
  recovery (at least 7 days) and keep this nightly dump as a second, portable copy. For
  a self-hosted database that must lose less than a day, add WAL archiving with
  pgBackRest or WAL-G.
- **Files.** With `FILES_BACKEND=s3` the files live in a bucket: turn on versioning there
  too. The files archive above then only covers files kept on local disk.
- **Who watches it.** Someone must be told when `BACKUP FAILED` appears or `last-ok` is
  more than a day old, and must run the drill each month.
