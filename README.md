# PoC Infrastruktur IoT Edge-Cloud Berbasis MQTT untuk Pemantauan Suhu dan Kelembapan Ruangan (Kelompok 4)

Proof of Concept (PoC) arsitektur **Edge-Cloud IoT** berbasis **Eclipse Mosquitto 2.x (MQTT + TLS 1.3 + QoS 1 + ACL)**, **SQLite Store-and-Forward**, **Cloud Ingest Idempoten**, **Grafana Auto-Provisioning**, **Simulator Multi-Sensor**, dan **Firmware ESP32-C3 + DHT11 + OLED 0.42" SSD1306**.

## Struktur Repositori

```text
.
├── firmware/
│   └── esp32c3_dht11/
│       └── esp32c3_dht11.ino       # ESP-IDF native mqtt_client.h (TLS 1.3, QoS 1, LWT) + raw micros() DHT11 + OLED 72x40
├── edge/
│   ├── mosquitto/                  # Broker Edge (port 1883 internal, 8883 TLS 1.3 eksternal, ACL, passwd, certs/)
│   ├── edge_service/               # Validasi JSON, alarm 30C (histeresis 1C), agregasi 60s, SQLite buffer_queue & RESYNC PUBACK
│   └── monitor/                    # Subscriber lokal read-only (kel4/rs01/#)
├── cloud/
│   ├── mosquitto/                  # Broker Cloud (port 1883 internal, 8884:8883 TLS 1.3 eksternal, ACL, passwd, certs/)
│   ├── ingest/                     # Cloud ingest idempoten (INSERT OR IGNORE) ke SQLite
│   └── grafana/provisioning/       # Datasource SQLite & Dashboard JSON otomatis siap pakai
├── simulator/                      # Simulator Python multi-threading (--sensors 10|50|100 --mode edge|cloud-only)
├── scripts/                        # gen_certs.sh, backup.sh, crontab.example, simulate_disconnect.sh, throttle_tc.sh
├── docs/bukti/                     # Log bukti pengujian untuk laporan Bab IV
├── docker-compose.cloud.yml
├── docker-compose.edge.yml
└── README.md
```

## Parameter Operasional

| Parameter | Nilai |
| --- | --- |
| Interval baca sensor | 5 detik |
| Jendela agregasi Edge | 60 detik |
| Ambang anomali suhu | `>= 30.0 °C` |
| Histeresis pemulihan alarm | `1.0 °C` (padam `< 29.0 °C`) |
| MQTT Keep-Alive | 30 detik |
| MQTT QoS (semua pub/sub) | QoS 1 |
| Cloud health-check | 10 detik |
| Resync batch & jeda | 50 pesan, jeda 200 ms |
| Format JSON telemetri | `{"node_id":"esp32_01","seq":1,"ts":1735300000000,"suhu":32.7,"kelembapan":91}` |

## Cara Menjalankan

### 1. Generate Sertifikat TLS 1.3 & Password Mosquitto
```bash
bash scripts/gen_certs.sh
```

### 2. Jalankan Stack Cloud & Stack Edge
```bash
docker compose -f docker-compose.cloud.yml up -d --build
docker compose -f docker-compose.edge.yml up -d --build
docker compose -f docker-compose.cloud.yml ps
docker compose -f docker-compose.edge.yml ps
```

Akses **Grafana** di `http://localhost:3000` (login: `admin` / `admin`). Dashboard **Kelompok 4 - Pemantauan Suhu & Kelembapan Ruangan** langsung tersedia tanpa setup manual.

### 3. Jalankan Simulator Multi-Sensor
```bash
pip install -r simulator/requirements.txt
python simulator/simulator.py --sensors 10 --mode edge --duration 120
```

### 4. Uji Putus Koneksi WAN & Store-and-Forward Resync
```bash
bash scripts/simulate_disconnect.sh
```

### 5. Backup Harian & Pembatasan Bandwidth
- Backup SQLite online: `bash scripts/backup.sh` (lihat jadwal cron pada `scripts/crontab.example`).
- Simulasi throttle WAN (Linux): `sudo bash scripts/throttle_tc.sh apply eth0 256kbit 150ms`.
