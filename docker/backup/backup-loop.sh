#!/usr/bin/env bash
# The backup service: one backup a night at BACKUP_AT (HH:MM in TZ, 02:00 by default),
# and one at start when BACKUP_ON_START=true. A failed backup is logged loudly and
# written to BACKUP_DIR/last-failed; the next night tries again.
set -uo pipefail

AT="${BACKUP_AT:-02:00}"
HERE="$(cd "$(dirname "$0")" && pwd)"
BACKUP_DIR="${BACKUP_DIR:-/backups}"
mkdir -p "$BACKUP_DIR"

run() {
  if "$HERE/backup-once.sh"; then
    rm -f "$BACKUP_DIR/last-failed"
  else
    date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/last-failed"
    echo "[backup] ERROR: BACKUP FAILED, see the lines above" >&2
  fi
}

[ "${BACKUP_ON_START:-false}" = "true" ] && run
while true; do
  now=$(date +%s)
  next=$(date -d "today $AT" +%s)
  [ "$next" -le "$now" ] && next=$(date -d "tomorrow $AT" +%s)
  echo "[backup] next backup at $(date -d "@$next")"
  sleep $((next - now))
  run
done
