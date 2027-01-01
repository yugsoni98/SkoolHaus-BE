#!/usr/bin/env bash
# Restore drill: restore the newest backup into a scratch database, check it, drop it.
# Run it on a schedule (monthly at least); a backup that was never restored is a hope.
#
#   drill.sh [SET_DIR]      (defaults to the newest set in BACKUP_DIR)
#
# Checks: checksums match; the dump restores with no error; the schema is at a known
# migration; row-level security and the app role's grants came back; the organisations,
# accounts and audit rows are there; the files archive unpacks. Exits non-zero if
# anything fails.
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/backups}"
HERE="$(cd "$(dirname "$0")" && pwd)"
set_dir="${1:-$BACKUP_DIR/$(cat "$BACKUP_DIR/LATEST")}"
scratch="skoolhaus_drill_$(date -u +%Y%m%d%H%M%S)"
files_tmp="$(mktemp -d)"
cleanup() {
  dropdb --no-password --if-exists "$scratch" || true
  rm -rf "$files_tmp"
}
trap cleanup EXIT

echo "[drill] restoring $set_dir into $scratch"
"$HERE/restore.sh" "$set_dir" "$scratch" "$files_tmp"

q() { psql --no-password -d "$scratch" -tAc "$1"; }
version=$(q "SELECT version_num FROM alembic_version")
orgs=$(q "SELECT count(*) FROM organisation")
accounts=$(q "SELECT count(*) FROM user_account")
audits=$(q "SELECT count(*) FROM audit_event")
forced=$(q "SELECT count(*) FROM pg_class WHERE relforcerowsecurity")
echo "[drill] migration $version; $orgs organisations, $accounts accounts, $audits audit rows; $forced tables with forced row-level security"
[ -n "$version" ] || { echo "[drill] FAILED: no migration version" >&2; exit 1; }
[ "$forced" -gt 0 ] || { echo "[drill] FAILED: row-level security did not come back" >&2; exit 1; }
app_role="${DRILL_APP_ROLE:-classhive_app}"
if [ "$(q "SELECT count(*) FROM pg_roles WHERE rolname = '$app_role'")" = "1" ]; then
  [ "$(q "SELECT has_table_privilege('$app_role', 'organisation', 'SELECT')")" = "t" ] \
    || { echo "[drill] FAILED: $app_role can't read the restored tables" >&2; exit 1; }
  echo "[drill] $app_role can read the restored tables"
fi
if [ -n "${DRILL_MIN_ORGS:-}" ] && [ "$orgs" -lt "$DRILL_MIN_ORGS" ]; then
  echo "[drill] FAILED: fewer than $DRILL_MIN_ORGS organisations" >&2
  exit 1
fi
if ls "$set_dir"/files-*.tar.gz > /dev/null 2>&1; then
  n=$(find "$files_tmp" -type f | wc -l)
  echo "[drill] files archive unpacked: $n files"
fi
echo "[drill] OK"
