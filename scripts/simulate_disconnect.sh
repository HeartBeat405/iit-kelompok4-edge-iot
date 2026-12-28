#!/usr/bin/env bash
set -euo pipefail

NETWORK_NAME="${NETWORK_NAME:-iot_wan_net}"
EDGE_CONTAINER="${EDGE_CONTAINER:-edge-service}"
OUTAGE_SEC="${OUTAGE_SEC:-70}"
RECOVERY_WAIT_SEC="${RECOVERY_WAIT_SEC:-25}"

query_sqlite_summary() {
  docker exec "${EDGE_CONTAINER}" python -c "
import sqlite3
conn = sqlite3.connect('/data/edge_buffer.db')
cur = conn.cursor()
for row in cur.execute('SELECT status, COUNT(*) FROM buffer_queue GROUP BY status ORDER BY status'):
    print(f'  status={row[0]} count={row[1]}')
for row in cur.execute('SELECT id, node_id, jenis_pesan, seq, status, created_at, synced_at FROM buffer_queue ORDER BY id DESC LIMIT 10'):
    print(row)
conn.close()
"
}

echo "[before disconnect]"
query_sqlite_summary

echo "[disconnect] ${EDGE_CONTAINER} from ${NETWORK_NAME} for ${OUTAGE_SEC}s"
docker network disconnect "${NETWORK_NAME}" "${EDGE_CONTAINER}"
sleep "${OUTAGE_SEC}"

echo "[during outage]"
query_sqlite_summary

echo "[reconnect] ${EDGE_CONTAINER} to ${NETWORK_NAME}, waiting ${RECOVERY_WAIT_SEC}s"
docker network connect "${NETWORK_NAME}" "${EDGE_CONTAINER}"
sleep "${RECOVERY_WAIT_SEC}"

echo "[after recovery]"
query_sqlite_summary
