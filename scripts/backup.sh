#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${ROOT_DIR}/backups"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
RETENTION_DAYS="${RETENTION_DAYS:-7}"

mkdir -p "${BACKUP_DIR}"

if docker ps --format '{{.Names}}' | grep -qx "edge-service"; then
  docker exec edge-service python -c "
import sqlite3
src = sqlite3.connect('/data/edge_buffer.db')
dst = sqlite3.connect('/tmp/edge_buffer_backup.db')
src.backup(dst)
dst.close()
src.close()
"
  docker cp edge-service:/tmp/edge_buffer_backup.db "${BACKUP_DIR}/edge_buffer_${TIMESTAMP}.db"
  docker exec edge-service rm -f /tmp/edge_buffer_backup.db
  echo "edge backup: ${BACKUP_DIR}/edge_buffer_${TIMESTAMP}.db"
fi

if docker ps --format '{{.Names}}' | grep -qx "cloud-ingest"; then
  docker exec cloud-ingest python -c "
import sqlite3
src = sqlite3.connect('/data/cloud_iot.db')
dst = sqlite3.connect('/tmp/cloud_iot_backup.db')
src.backup(dst)
dst.close()
src.close()
"
  docker cp cloud-ingest:/tmp/cloud_iot_backup.db "${BACKUP_DIR}/cloud_iot_${TIMESTAMP}.db"
  docker exec cloud-ingest rm -f /tmp/cloud_iot_backup.db
  echo "cloud backup: ${BACKUP_DIR}/cloud_iot_${TIMESTAMP}.db"
fi

find "${BACKUP_DIR}" -type f -name "*.db" -mtime "+${RETENTION_DAYS}" -delete 2>/dev/null || true
