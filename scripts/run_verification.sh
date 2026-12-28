#!/usr/bin/env bash
set -euo pipefail

# Skrip otomatisasi verifikasi lengkap PoC Kelompok 4 -> simpan bukti ke docs/bukti/
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUKTI_DIR="${ROOT_DIR}/docs/bukti"
mkdir -p "${BUKTI_DIR}"

cd "${ROOT_DIR}"

echo "[1/5] Menjalankan stack Cloud dan Edge..."
docker compose -f docker-compose.cloud.yml up -d --build
docker compose -f docker-compose.edge.yml up -d --build
sleep 5

echo "[2/5] Menyimpan bukti docker compose ps..."
{
  echo "=== CLOUD STACK ==="
  docker compose -f docker-compose.cloud.yml ps
  echo ""
  echo "=== EDGE STACK ==="
  docker compose -f docker-compose.edge.yml ps
} | tee "${BUKTI_DIR}/01_docker_compose_ps.txt"

echo "[3/5] Menjalankan simulator (--sensors 10 --mode edge --duration 120)..."
python3 simulator/simulator.py --sensors 10 --mode edge --duration 120 2>&1 | tee "${BUKTI_DIR}/02_simulator_10_edge.log" &
SIM_PID=$!

# Tunggu 30 detik agar ada data normal & anomali, lalu jalankan simulasi disconnect WAN
sleep 30
echo "[4/5] Menjalankan scripts/simulate_disconnect.sh (pending -> synced)..."
OUTAGE_SEC=65 RECOVERY_WAIT_SEC=25 bash scripts/simulate_disconnect.sh 2>&1 | tee "${BUKTI_DIR}/03_sqlite_pending_to_synced.txt"

wait "${SIM_PID}" || true

echo "[5/5] Menyimpan log mosquitto-edge, mosquitto-cloud, dan query SQLite cloud_ingest..."
docker logs --tail 200 mosquitto-edge > "${BUKTI_DIR}/04_mosquitto_edge.log" 2>&1
docker logs --tail 200 mosquitto-cloud > "${BUKTI_DIR}/05_mosquitto_cloud.log" 2>&1
docker exec cloud-ingest python -c "
import sqlite3
conn = sqlite3.connect('/data/cloud_iot.db')
cur = conn.cursor()
print('=== Ringkasan Data Cloud Ingest ===')
for row in cur.execute('SELECT jenis_pesan, COUNT(*) FROM cloud_messages GROUP BY jenis_pesan'):
    print(f'  jenis_pesan={row[0]} | total={row[1]}')
print('=== 15 Data Terbaru Cloud Ingest ===')
for row in cur.execute('SELECT id, node_id, jenis_pesan, seq, suhu_avg, suhu, kelembapan_avg, status_alarm FROM cloud_messages ORDER BY id DESC LIMIT 15'):
    print(row)
conn.close()
" | tee "${BUKTI_DIR}/06_cloud_ingest_sqlite.txt"

echo "Selesai! Semua bukti tersimpan di ${BUKTI_DIR}/"
