#!/usr/bin/env bash
# One backup: the database as a pg_dump custom-format file and the uploaded files as a
# tar.gz, with a checksum list. Keeps BACKUP_KEEP_DAYS days here, and copies the new set
# to an S3-compatible bucket when BACKUP_S3_BUCKET is set.
#
# Reads the usual libpq variables (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE). Use a
# superuser or a role that bypasses row-level security, or the dump misses tenant rows.
#
#   BACKUP_DIR        where sets are written (/backups)
#   FILES_DIR         the files folder to archive (/srv/data/files); empty to skip
#   BACKUP_KEEP_DAYS  sets older than this are removed here (14)
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/backups}"
FILES_DIR="${FILES_DIR-/srv/data/files}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
HERE="$(cd "$(dirname "$0")" && pwd)"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
db="${PGDATABASE:-skoolhaus}"
mkdir -p "$BACKUP_DIR"
work="$BACKUP_DIR/.partial-$stamp"
mkdir -p "$work"
trap 'rm -rf "$work"' EXIT

echo "[backup] $stamp: dumping database $db"
pg_dump --format=custom --compress=6 --no-password --file "$work/db-$stamp.dump" "$db"
# A dump that pg_restore can't read is no backup.
pg_restore --list "$work/db-$stamp.dump" > /dev/null

if [ -n "$FILES_DIR" ] && [ -d "$FILES_DIR" ]; then
  echo "[backup] archiving files from $FILES_DIR"
  tar -czf "$work/files-$stamp.tar.gz" -C "$(dirname "$FILES_DIR")" "$(basename "$FILES_DIR")"
fi

(cd "$work" && sha256sum -- * > "SHA256SUMS-$stamp")
mkdir -p "$BACKUP_DIR/$stamp"
mv "$work"/* "$BACKUP_DIR/$stamp/"
echo "$stamp" > "$BACKUP_DIR/LATEST"

if [ -n "${BACKUP_S3_BUCKET:-}" ]; then
  echo "[backup] copying to s3://$BACKUP_S3_BUCKET/${BACKUP_S3_PREFIX:-}"
  python3 "$HERE/upload.py" "$BACKUP_DIR/$stamp"
fi

# Old sets go; the newest always stays, however old it is.
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$KEEP_DAYS" \
  ! -name "$stamp" -exec rm -rf {} +
date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/last-ok"
echo "[backup] $stamp: done ($(du -sh "$BACKUP_DIR/$stamp" | cut -f1))"
