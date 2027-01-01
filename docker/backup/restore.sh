#!/usr/bin/env bash
# Restore one backup set into a new, empty database, and its files into a folder.
#
#   restore.sh SET_DIR NEW_DATABASE [FILES_TARGET]
#
# SET_DIR is a folder written by backup-once.sh (for example /backups/20270101T203000Z).
# NEW_DATABASE must not exist yet; it is created, owned by skoolhaus_owner. The roles
# (skoolhaus_owner, skoolhaus_app) must already exist on the server, as
# docker/postgres-init.sql makes them. FILES_TARGET, when given, is the folder the files
# archive is unpacked into (its "files" folder ends up inside it).
#
# Nothing is overwritten: point DATABASE_URL and DATABASE_MIGRATION_URL at the new
# database (and FILES_DIR at the restored files) once you have checked it.
set -euo pipefail

set_dir="${1:?give the backup set folder}"
target="${2:?give the name of the new database}"
files_target="${3:-}"
owner="${RESTORE_OWNER:-skoolhaus_owner}"

dump=$(ls "$set_dir"/db-*.dump | head -1)
(cd "$set_dir" && sha256sum --check --quiet SHA256SUMS-*)
echo "[restore] checksums match"

if psql --no-password -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$target'" | grep -q 1; then
  echo "[restore] database $target already exists; restore only into a new one" >&2
  exit 1
fi
createdb --no-password --owner "$owner" "$target"
pg_restore --no-password --exit-on-error --single-transaction --dbname "$target" "$dump"
echo "[restore] database restored into $target"

if [ -n "$files_target" ]; then
  archive=$(ls "$set_dir"/files-*.tar.gz 2>/dev/null | head -1 || true)
  if [ -n "$archive" ]; then
    mkdir -p "$files_target"
    tar -xzf "$archive" -C "$files_target"
    echo "[restore] files unpacked into $files_target"
  else
    echo "[restore] this set has no files archive"
  fi
fi
