# Laporan Hasil Pengujian Otomatis S1–S5 (Kelompok 4)

## S5: Pengujian Keamanan (Target: 100% Ditolak)

| Ulangan | Tanpa Login | Password Salah | Topik Terlarang ACL | Tanpa TLS | Payload > 4096 B | Total Ditolak |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Ditolak | Ditolak | Ditolak | Ditolak | Ditolak | 5/5 (100%) |
| 2 | Ditolak | Ditolak | Ditolak | Ditolak | Ditolak | 5/5 (100%) |
| 3 | Ditolak | Ditolak | Ditolak | Ditolak | Ditolak | 5/5 (100%) |

## S1: Alarm, Histeresis, dan Latensi (Target: ON >=30°C, OFF <29°C, Edge <50 ms)

| Ulangan | Suhu Alarm ON (°C) | Histeresis 29,4 °C | Suhu Alarm OFF (°C) | Latensi Edge (ms) | Cloud PUBACK (ms) |
| --- | --- | --- | --- | --- | --- |
| 1 | 30.5 | Tahan | 28.5 | 4.28 | 2.11 |
| 2 | 30.5 | Tahan | 28.5 | 7.11 | 2.16 |
| 3 | 30.5 | Tahan | 28.5 | 4.21 | 2.3 |

## S2: Bandwidth Edge vs Cloud-Only (Target: Hemat >=70%, PDR >=99%)

| Sensor | Ulangan | Cloud-Only (msg / B / PDR) | Edge→Cloud (msg / B / PDR) | Hemat Pesan (%) | Resource Edge |
| --- | --- | --- | --- | --- | --- |
| 10 | 1 | 130 / 9920 B / 100.0% | 48 / 8250 B / 100.0% | 63.08% | `mosquitto-edge=0.04%/4.824MiB / 7.572GiB; edge-service=0.07%/15.6MiB / 7.572GiB` |


## S3: Throttling Bandwidth WAN (Target: 0 Pesan Hilang)

| Rate | Ulangan | Pesan Synced | Antrean Pending | Sisa Pending | Waktu Drain (s) |
| --- | --- | --- | --- | --- | --- |
| 256kbit | 1 | 22 | 0 | 0 | 0.57 |
| 64kbit | 1 | 16 | 0 | 0 | 0.47 |
| 16kbit | 1 | 27 | 0 | 0 | 0.59 |

## S4: Putus Koneksi Cloud (Target: 0 Hilang, 0 Ganda)

| Durasi Putus (s) | Ulangan | Pesan Pending | Sisa Pending | Waktu Pulih (s) | Duplikat |
| --- | --- | --- | --- | --- | --- |
| 20 | 1 | 15 | 0 | 0.39 | 0 |
