#!/bin/bash
# Ologunebi Signature Kitchen - Database Backup Script (Linux)
# Usage: ./backup_db.sh
# Schedule with cron: 0 2 * * * /path/to/backup_db.sh

set -euo pipefail

# Configuration (from environment or defaults)
DB_NAME="${DB_NAME:-ologunebi_signature_kitchen}"
DB_USER="${DB_USER:-root}"
DB_HOST="${DB_HOST:-localhost}"
DB_PORT="${DB_PORT:-3306}"
DB_PASSWORD="${DB_PASSWORD:-}"

BACKUP_DIR="${BACKUP_DIR:-/var/backups/ologunebi}"
DATE_STAMP=$(date +"%Y%m%d_%H%M%S")
BACKUP_FILE="$BACKUP_DIR/${DB_NAME}_${DATE_STAMP}.sql"
GZIP_FILE="$BACKUP_FILE.gz"
RETENTION_DAYS="${RETENTION_DAYS:-7}"

# Create backup directory
mkdir -p "$BACKUP_DIR"

# Build mysqldump authentication
MYSQL_AUTH=()
if [[ -n "$DB_PASSWORD" ]]; then
    MYSQL_AUTH+=("--password=$DB_PASSWORD")
fi

echo "Starting database backup: $BACKUP_FILE"

mysqldump \
    -h "$DB_HOST" \
    -P "$DB_PORT" \
    -u "$DB_USER" \
    --single-transaction \
    --routines \
    --triggers \
    --events \
    "${MYSQL_AUTH[@]}" \
    "$DB_NAME" > "$BACKUP_FILE"

# Compress
gzip -f "$BACKUP_FILE"

echo "Backup completed: $GZIP_FILE"

# Clean up old backups
find "$BACKUP_DIR" -name "*.sql.gz" -type f -mtime +"$RETENTION_DAYS" -delete

echo "Backup cleanup completed (retention: $RETENTION_DAYS days)."
