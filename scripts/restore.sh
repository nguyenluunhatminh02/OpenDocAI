#!/bin/sh
# restore.sh — extract a data/ tar produced by scripts/backup.sh.
# POSIX-sh only (no bash-only constructs). Safe for dash/ash/busybox.
#
# Usage:
#   scripts/restore.sh ARCHIVE [TARGET_DIR] [--force]
#
# Arguments:
#   ARCHIVE     — path to .tar.gz produced by backup.sh (required)
#   TARGET_DIR  — data directory to extract into (default: ./data)
#   --force     — allow extraction into a non-empty TARGET_DIR
#
# Safety:
#   - Refuses missing archive.
#   - Refuses non-empty TARGET_DIR unless --force is given.
#   - Extracts with tar -xzf only (no shell eval of archive contents).

set -eu

if [ $# -lt 1 ]; then
  echo "Usage: $0 ARCHIVE [TARGET_DIR] [--force]" >&2
  exit 1
fi

ARCHIVE="$1"
shift

TARGET_DIR="./data"
FORCE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    -*) echo "Unknown option: $1" >&2; exit 1 ;;
    *) TARGET_DIR="$1"; shift ;;
  esac
done

if [ ! -f "$ARCHIVE" ]; then
  echo "[restore] ERROR: archive not found: $ARCHIVE" >&2
  exit 2
fi

# Safety: refuse non-empty target without --force.
if [ -d "$TARGET_DIR" ] && [ -n "$(ls -A "$TARGET_DIR" 2>/dev/null)" ]; then
  if [ "$FORCE" -ne 1 ]; then
    echo "[restore] ERROR: target directory is not empty: $TARGET_DIR" >&2
    echo "[restore] Use --force to extract anyway, or choose an empty directory." >&2
    exit 3
  fi
  echo "[restore] WARNING: --force given; extracting into non-empty $TARGET_DIR" >&2
fi

mkdir -p "$TARGET_DIR"

echo "[restore] extracting $ARCHIVE -> $TARGET_DIR"
tar -xzf "$ARCHIVE" -C "$TARGET_DIR"

echo "[restore] done."
echo ""
echo "[restore] REMINDER: after restoring, follow the runbook:"
echo "  1. Stop writers (api, worker) — runbook-restore.md §1."
echo "  2. Reconcile storage — runbook-restore.md §4."
echo "  3. Re-enqueue interrupted runs — runbook-restore.md §5."
echo "  4. Drill checklist — docs/operations/restore-drill-checklist.md."
