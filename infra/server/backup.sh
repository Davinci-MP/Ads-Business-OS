#!/usr/bin/env bash
# Sao lưu Postgres hằng ngày (D-095). Cài bằng crontab của user thuộc nhóm docker:
#   15 3 * * * /opt/vextech/ads-business-os/infra/server/backup.sh >> /opt/vextech/backups/adsos/backup.log 2>&1
set -euo pipefail
DIR="${ADSOS_BACKUP_DIR:-/opt/vextech/backups/adsos}"
KEEP_DAYS="${ADSOS_BACKUP_KEEP_DAYS:-14}"
cd "$(dirname "$0")"
umask 077
mkdir -p "$DIR"
OUT="$DIR/adsos-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose --env-file .env exec -T postgres pg_dump -U adsos -d adsos -Fc > "$OUT.part"
# Bản dump rỗng/hỏng không được thay thế các bản cũ.
docker compose --env-file .env exec -T postgres pg_restore --list < "$OUT.part" > /dev/null
mv "$OUT.part" "$OUT"
find "$DIR" -name 'adsos-*.dump' -mtime +"$KEEP_DAYS" -delete
echo "$(date -u +%FT%TZ) OK $(du -h "$OUT" | cut -f1) $OUT"
