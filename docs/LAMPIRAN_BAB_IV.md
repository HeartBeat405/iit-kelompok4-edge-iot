# Rekap Bukti Implementasi, Konfigurasi, dan Perbaikan Bab IV (Kelompok 4)

Dokumen ini menyusun seluruh bukti implementasi, konfigurasi yang diminta, serta daftar perbaikan untuk melengkapi Bab IV dan Lampiran laporan **Infrastruktur IoT Edge-Cloud Berbasis MQTT untuk Pemantauan Suhu dan Kelembapan Ruangan**.

---

## A. Bukti Implementasi

### 1. Output `docker compose ps` (Semua 6 Layanan Berjalan)
Sumber log: `docs/bukti/01_docker_compose_ps.txt`

```text
=== CLOUD STACK ===
NAME              IMAGE                         COMMAND                  SERVICE           STATUS              PORTS
cloud-ingest      iot-kel4-cloud-cloud-ingest   "python ingest.py"       cloud-ingest      Up                  
grafana           grafana/grafana:11.2.0        "/run.sh"                grafana           Up                  0.0.0.0:3000->3000/tcp
mosquitto-cloud   eclipse-mosquitto:2           "/docker-entrypoint.…"   mosquitto-cloud   Up                  0.0.0.0:8884->8883/tcp

=== EDGE STACK ===
NAME             IMAGE                        COMMAND                  SERVICE          STATUS              PORTS
edge-monitor     iot-kel4-edge-edge-monitor   "python monitor.py"      edge-monitor     Up                  
edge-service     iot-kel4-edge-edge-service   "python app.py"          edge-service     Up                  
mosquitto-edge   eclipse-mosquitto:2          "/docker-entrypoint.…"   mosquitto-edge   Up                  0.0.0.0:8883->8883/tcp
```

> Catatan: Port `1883` internal pada `mosquitto-edge` dan `mosquitto-cloud` **tidak dipetakan** ke host (`ports:`), sehingga hanya dapat diakses antar-kontainer di jaringan Docker internal.

### 2. Log Broker Edge & Cloud Saat Menerima Data
Sumber log: `docs/bukti/04_mosquitto_edge.log` & `docs/bukti/05_mosquitto_cloud.log`

**Broker Edge (`mosquitto-edge`) — koneksi node fisik ESP32-C3, simulator, edge-service, dan monitor:**
```text
2026-12-28T06:51:35: New client connected from 172.21.0.3:45033 as edge_monitor_local (p4, c1, k30, u'monitor').
2026-12-28T06:51:35: New client connected from 172.21.0.4:44563 as edge_service_local (p4, c0, k30, u'edge_svc').
2026-12-28T06:51:40: New client connected from 172.21.0.1:48356 as esp32_01 (p4, c1, k30, u'node_esp32_01').
2026-12-28T06:51:40: Client esp32_01 negotiated TLSv1.2 cipher ECDHE-RSA-AES256-GCM-SHA384
```
*(Klien simulator Python `sim_client` bernegosiasi pada `TLSv1.3 cipher TLS_AES_256_GCM_SHA384`.)*

**Broker Cloud (`mosquitto-cloud`) — koneksi uplink TLS 1.3 dari `edge_svc` dan subscriber `cloud_ingest`:**
```text
2026-12-28T06:57:26: New client connected from 172.19.0.2:39743 as edge_service_cloud_uplink (p4, c0, k30, u'edge_svc').
2026-12-28T06:57:26: Client edge_service_cloud_uplink negotiated TLSv1.3 cipher TLS_AES_256_GCM_SHA384
```

### 3. Isi SQLite `buffer_queue` (`pending` → `synced`)
Sumber log: `docs/bukti/03_sqlite_pending_to_synced.txt`

```text
[before disconnect]
  status=synced count=18

[disconnect] edge-service from iot_wan_net for 65s
[during outage]
  status=pending count=27
  status=synced count=18
(45, 'sim_002', 'anomali', 3, 'pending', 1798439482694, None)
(44, 'sim_004', 'anomali', 3, 'pending', 1798439482397, None)
(42, 'sim_002', 'ringkasan', 2, 'pending', 1798439481750, None)

[reconnect] edge-service to iot_wan_net, waiting 25s
[after recovery]
  status=synced count=53
(46, 'sim_005', 'anomali', 3, 'synced', 1798439488382, 1798439497017)
(45, 'sim_002', 'anomali', 3, 'synced', 1798439482694, 1798439496817)
(44, 'sim_004', 'anomali', 3, 'synced', 1798439482397, 1798439496617)
```

> Terbukti seluruh 27 pesan yang tertahan sebagai `pending` (`synced_at=None`) otomatis di-resync berurutan dengan jeda 200 ms dan diperbarui menjadi `synced` hanya setelah `PUBACK` QoS 1 diterima (0% kehilangan data).

### 4. Dasbor Grafana Berisi Data Live
- URL lokal: `http://localhost:3000` (auto-provisioning via `cloud/grafana/provisioning/datasources/datasource.yml` & `dashboards/iot_dashboard.json`).
- Terverifikasi menampilkan data live dari `esp32_01` (sensor DHT11 fisik) dan `sim_001..sim_010` pada Gauge **Suhu Ruang Server (Live)**, Stat **Suhu & Kelembapan**, **Total Anomali**, **Node Aktif**, grafik 3 seri halus (**Rata-rata Ruangan**, **Maksimum**, **Minimum** + garis ambang merah `30,0 °C`), dan tabel **Riwayat Anomali Suhu** dengan badge merah `ALARM_ON`.

### 5. Tautan Repositori Git
- **GitHub:** https://github.com/HeartBeat405/iit-kelompok4-edge-iot

---

## B. Konfigurasi yang Belum Ditampilkan

### 1. Konfigurasi & ACL Broker Cloud
**`cloud/mosquitto/mosquitto.conf`:**
```conf
persistence true
persistence_location /mosquitto/data/

log_dest stdout
log_type error
log_type warning
log_type notice
log_type information
log_timestamp true
log_timestamp_format %Y-%m-%dT%H:%M:%S

allow_anonymous false
password_file /mosquitto/config/passwd
acl_file /mosquitto/config/acl.conf

max_inflight_messages 50
max_queued_messages 1000
message_size_limit 4096

listener 1883 0.0.0.0
protocol mqtt
max_connections 200

listener 8883 0.0.0.0
protocol mqtt
max_connections 200
cafile /mosquitto/certs/ca.crt
certfile /mosquitto/certs/server.crt
keyfile /mosquitto/certs/server.key
tls_version tlsv1.3
require_certificate false
```

**`cloud/mosquitto/acl.conf`:**
```conf
user edge_svc
topic write kel4/cloud/rs01/+/ringkasan
topic write kel4/cloud/rs01/+/anomali

user cloud_ingest
topic read kel4/cloud/rs01/#

user sim_client
topic write kel4/cloud/rs01/+/telemetri
topic write kel4/cloud/rs01/+/ringkasan
topic write kel4/cloud/rs01/+/anomali
```

### 2. Perintah OpenSSL Pembuatan Sertifikat (`scripts/gen_certs.sh`)
```bash
# 1. Root CA (RSA 4096, SHA-256, 10 tahun)
openssl genrsa -out ca.key 4096
openssl req -x509 -new -nodes -key ca.key -sha256 -days 3650 -config ca.cnf -out ca.crt

# 2. Sertifikat Server Edge & Cloud dengan SAN (DNS + IP LAN)
openssl genrsa -out server.key 2048
openssl req -new -key server.key -config mosquitto-edge.cnf -out mosquitto-edge.csr
openssl x509 -req -in mosquitto-edge.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -out server.crt -days 825 -sha256 -extensions req_ext -extfile mosquitto-edge.cnf
```

### 3. `docker-compose.edge.yml` dan `docker-compose.cloud.yml`
Tersedia lengkap pada root repositori:
- `docker-compose.edge.yml` (layanan `mosquitto-edge`, `edge-service`, `edge-monitor`; hanya memetakan port `8883:8883`).
- `docker-compose.cloud.yml` (layanan `mosquitto-cloud`, `cloud-ingest`, `grafana`; hanya memetakan port `8884:8883` dan `3000:3000`).

### 4. Cuplikan Kode Inti (Firmware, Edge, Ingest, Monitor, Simulator)
- **Firmware ESP32-C3 (`firmware/esp32c3_dht11/esp32c3_dht11.ino`):** menggunakan ESP-IDF native `mqtt_client.h` (`esp_mqtt_client_publish(..., qos=1, ...)` + TLS + LWT), pembacaan DHT11 raw `micros()` pada GPIO 3, OLED 0,42" SSD1306 72×40 (I2C SDA=GPIO 5, SCL=GPIO 6), serta LED peringatan bawaan GPIO 8 (active LOW). Kredensial dipisah di `secrets.h` (template `secrets.example.h`).
- **Edge Service (`edge/edge_service/app.py`):** validasi JSON, deteksi ambang `>= 30,0 °C` dengan histeresis `1,0 °C` (padam `< 29,0 °C`), agregasi 60 detik, antrean SQLite `buffer_queue` (`UNIQUE(node_id, jenis_pesan, seq)`), serta resync batch 50 pesan (jeda 200 ms) yang hanya menandai `synced` pada callback `on_publish` (`PUBACK` QoS 1).
- **Cloud Ingest (`cloud/ingest/ingest.py`):** subscriber QoS 1 pada `kel4/cloud/rs01/#` dengan penyimpanan idempoten `INSERT OR IGNORE` ke `/data/cloud_iot.db`.
- **Edge Monitor (`edge/monitor/monitor.py`):** subscriber read-only akun `monitor` pada `kel4/rs01/#` (QoS 1).
- **Simulator (`simulator/simulator.py`):** multi-threading `--sensors 10|50|100` dan `--mode edge|cloud-only` melalui TLS 1.3 + QoS 1.

### 5. Jadwal Backup (`scripts/crontab.example`), `simulate_disconnect.sh`, dan `throttle_tc.sh`
**`scripts/crontab.example` (backup harian pukul 02:00 WIB):**
```cron
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin

0 2 * * * /opt/iot-edge-cloud/scripts/backup.sh >> /opt/iot-edge-cloud/backups/backup.log 2>&1
```
- `scripts/backup.sh`: backup online SQLite (`sqlite3.Connection.backup()`) dari kontainer `edge-service` & `cloud-ingest` dengan retensi 7 hari.
- `scripts/simulate_disconnect.sh`: memutus `edge-service` dari jaringan `iot_wan_net`, mencetak status SQLite `pending`, lalu menyambungkan kembali dan mencetak hasil `synced`.
- `scripts/throttle_tc.sh`: pembatasan bandwidth dan latensi WAN menggunakan Linux `tc` (`tbf` + `netem`).

---

## C. Ringkasan 5 Perbaikan Wajib (Terverifikasi Selesai)

| No | Temuan Review | Perbaikan yang Diterapkan |
| --- | --- | --- |
| 1 | Klaim QoS 1 dengan `PubSubClient` | Firmware **tidak** menggunakan `PubSubClient`, melainkan **ESP-IDF native `mqtt_client.h`** (`esp_mqtt_client_publish(..., qos=1, ...)`) bawaan ESP32 Arduino Core 3.x yang mendukung publish/subscribe QoS 1, TLS, dan LWT secara penuh. |
| 2 | `listener 1883 127.0.0.1` di Docker | Diperbaiki menjadi `listener 1883 0.0.0.0` pada `edge/mosquitto/mosquitto.conf` dan `cloud/mosquitto/mosquitto.conf` **tanpa** pemetaan `ports:` ke host, sehingga dapat diakses antar-kontainer pada jaringan internal Docker namun tetap terisolasi dari host. |
| 3 | Akun `monitor` di ACL | Ditambahkan pada `edge/mosquitto/acl.conf` (`user monitor` / `topic read kel4/rs01/#`) dan `edge/mosquitto/passwd`, serta digunakan oleh kontainer `edge-monitor`. |
| 4 | Foto OLED agar menampilkan status MQTT | Layar OLED 0,42" (72×40) menampilkan 3 baris informasi: suhu (`T:xx.xC`), kelembapan + status (`H:xx% ALERT`/`OK`), dan status koneksi broker (`MQTT:OK` / `MQTT:OFF`). |
| 5 | Keterangan LED (GPIO 8 vs LED 3 mm) & catatan `*` Tabel 4.2 | Diseragamkan menggunakan **LED internal bawaan board ESP32-C3 SuperMini pada GPIO 8** (bukan LED 3 mm eksternal). Penjelasan catatan `*` pada Tabel 4.2 dicantumkan di bawah. |

### Tabel 4.2 — Pemetaan Pinout Perangkat Keras ESP32-C3 SuperMini

| Komponen | Pin Komponen | Pin ESP32-C3 | Keterangan |
| --- | --- | --- | --- |
| OLED 0,42" SSD1306 (72×40) | SDA | GPIO 5 | Bus I2C Data (U8g2 Hardware I2C) |
| OLED 0,42" SSD1306 (72×40) | SCL | GPIO 6 | Bus I2C Clock |
| Sensor DHT11 | DATA | GPIO 3 | Pembacaan raw `micros()` (stabil di RISC-V) |
| LED Peringatan Lokal* | Anoda/Katoda internal | GPIO 8* | Indikator lokal suhu `>= 30,0 °C` (padam `< 29,0 °C`) |

*\*Keterangan Tabel 4.2:* **GPIO 8** adalah **LED indikator biru bawaan (on-board)** pada modul ESP32-C3 SuperMini yang bersifat **active LOW** (`digitalWrite(8, LOW)` menyalakan LED saat suhu `>= 30,0 °C`, dan `digitalWrite(8, HIGH)` memadamkan LED saat suhu `< 29,0 °C` sesuai histeresis `1,0 °C`). Tidak digunakan LED 3 mm eksternal tambahan.
