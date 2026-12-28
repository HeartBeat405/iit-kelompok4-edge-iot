#!/usr/bin/env bash
set -euo pipefail

# Simulasi gangguan WAN: memutus edge-service dari mosquitto-cloud,
# memverifikasi status 'pending' di SQLite buffer_queue, lalu memulihkan
# koneksi dan memverifikasi status berubah menjadi 'synced' (PUBACK QoS 1).

NETWORK_NAME="${NETWORK_NAME:-iot_wan_net}"
EDGE_CONTAINER="${EDGE_CONTAINER:-edge-service}"
OUTAGE_SEC="${OUTAGE_SEC:-70}"
RECOVERY_WAIT_SEC="${RECOVERY_WAIT_SEC:-25}"

query_sqlite_summary() {
  docker exec "${EDGE_CONTAINER}" python -c "
import sqlite3
conn = sqlite3.connect('/data/edge_buffer.db')
cur = conn.cursor()
print('--- Ringkasan Status buffer_queue ---')
for row in cur.execute('SELECT status, COUNT(*) FROM buffer_queue GROUP BY status ORDER BY status'):
    print(f'  status={row[0]} | count={row[1]}')
print('--- 10 Baris Terbaru buffer_queue ---')
for row in cur.execute('SELECT id, node_id, jenis_pesan, seq, status, created_at, synced_at FROM buffer_queue ORDER BY id DESC LIMIT 10'):
    print(row)
conn.close()
"
}

echo "================================================================"
echo "[1/4] Status SQLite buffer_queue SEBELUM putus koneksi WAN:"
echo "================================================================"
query_sqlite_summary

echo ""
echo "================================================================"
echo "[2/4] Memutus koneksi ${EDGE_CONTAINER} dari jaringan ${NETWORK_NAME}..."
echo "      Menunggu ${OUTAGE_SEC} detik agar data baru menumpuk sebagai 'pending'..."
echo "================================================================"
docker network disconnect "${NETWORK_NAME}" "${EDGE_CONTAINER}"
sleep "${OUTAGE_SEC}"

echo ""
echo "================================================================"
echo "[3/4] Status SQLite buffer_queue SAAT koneksi WAN terputus (harus ada 'pending'):"
echo "================================================================"
query_sqlite_summary

echo ""
echo "================================================================"
echo "[4/4] Memulihkan koneksi ${EDGE_CONTAINER} ke jaringan ${NETWORK_NAME}..."
echo "      Menunggu ${RECOVERY_WAIT_SEC} detik untuk health-check & RESYNC QoS 1..."
echo "================================================================"
docker network connect "${NETWORK_NAME}" "${EDGE_CONTAINER}"
sleep "${RECOVERY_WAIT_SEC}"

echo ""
echo "=== Status SQLite buffer_queue SETELAH koneksi pulih (harus berubah menjadi 'synced') ==="
query_sqlite_summary
