#!/usr/bin/env bash
# Nightly backup of the PostgreSQL container (COMPOSE_PROFILES=db). Keeps the last 14 days in ./backups.
# Schedule it with `crontab -e`:   30 2 * * *  cd $HOME/ReportBox && bash deploy/backup_db.sh
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
file="backups/reportbox_$(date +%Y%m%d_%H%M).dump"
docker compose exec -T db pg_dump -U postgres -d postgres -Fc > "$file"
find backups -name 'reportbox_*.dump' -mtime +14 -delete
echo "Backup written: $file"
