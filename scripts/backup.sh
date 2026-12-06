#!/bin/sh
# backup.sh — tar the data/ tree (SQLite DB + objects) into a timestamped archive.
# POSIX-sh only (no bash-only constructs). Safe for dash/ash/busybox.
#
# Usage:
#   scripts/backup.sh [DEST_DIR]
#
# Environment:
#   DATA_DIR        — path to data directory (default: ./data)
#   BACKUP_DIR      — destination directory (default: ./backups); first arg overrides
#   OPENDOC_QUIESCE — set to "0" to skip best-effort docker compose stop
#                     (default: attempt quiesce when docker compose is available)
#
# Produces: ${DEST}/opendoc_DATA_YYYYMMDDTHHMMSSZ.tar.gz
# Archive members are the contents of DATA_DIR (opendoc.db, objects/, ...).
# Exits non-zero if DATA_DIR is missing or the archive is empty.

set -eu

DATA_DIR="${DATA_DIR:-./data}"
BACKUP_DIR="${1:-${BACKUP_DIR:-./backups}}"

if [ ! -d "$DATA_DIR" ]; then
  echo "[backup] ERROR: data directory not found: $DATA_DIR" >&2
  exit 2
fi

mkdir -p "$BACKUP_DIR"

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
ARCHIVE="$BACKUP_DIR/opendoc_DATA_${STAMP}.tar.gz"

# Best-effort quiesce: stop api+worker when docker compose is available and
# OPENDOC_QUIESCE is not explicitly "0". Never fail the backup because of this.
if [ "${OPENDOC_QUIESCE:-}" != "0" ] && command -v docker >/dev/null 2>&1; then
  if docker compose version >/dev/null 2>&1; then
    echo "[backup] best-effort quiesce: docker compose stop api worker" >&2
    docker compose stop api worker 2>/dev/null || true
  fi
fi

echo "[backup] archiving $DATA_DIR -> $ARCHIVE"
# Store DATA_DIR's contents at the archive root so restore can extract
# directly into a data directory without --strip-components (POSIX tar).
tar -czf "$ARCHIVE" -C "$DATA_DIR" .

# Verify archive is listable and non-empty.
if ! tar -tzf "$ARCHIVE" >/dev/null 2>&1; then
  echo "[backup] ERROR: archive verification failed: $ARCHIVE" >&2
  rm -f "$ARCHIVE"
  exit 3
fi

SIZE=$(wc -c < "$ARCHIVE" | tr -d ' ')
if [ "$SIZE" -eq 0 ]; then
  echo "[backup] ERROR: archive is empty: $ARCHIVE" >&2
  rm -f "$ARCHIVE"
  exit 3
fi

echo "[backup] done: $ARCHIVE ($SIZE bytes)"
