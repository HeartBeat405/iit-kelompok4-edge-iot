import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [cloud-ingest] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("cloud-ingest")

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto-cloud")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "cloud_ingest")
MQTT_PASS = os.getenv("MQTT_PASS", "cloud_ingest_pass")
MQTT_KEEPALIVE = int(os.getenv("MQTT_KEEPALIVE", "30"))
DB_PATH = os.getenv("DB_PATH", "/data/cloud_iot.db")

SCHEMA_SQL = """
PRAGMA journal_mode = DELETE;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS cloud_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT NOT NULL,
    jenis_pesan TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    ts_sec INTEGER NOT NULL,
    suhu_avg REAL,
    suhu_min REAL,
    suhu_max REAL,
    kelembapan_avg REAL,
    suhu REAL,
    kelembapan REAL,
    status_alarm TEXT,
    sample_count INTEGER,
    raw_payload TEXT NOT NULL,
    received_at INTEGER NOT NULL,
    UNIQUE(node_id, jenis_pesan, seq)
);

CREATE INDEX IF NOT EXISTS idx_cloud_ts_sec ON cloud_messages (ts_sec DESC);
CREATE INDEX IF NOT EXISTS idx_cloud_jenis_ts ON cloud_messages (jenis_pesan, ts_sec DESC);
"""


class CloudIngestDB:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()
        log.info("Cloud SQLite database siap di %s", db_path)

    def insert_idempotent(self, row: tuple) -> bool:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute(
                """
                INSERT OR IGNORE INTO cloud_messages (
                    node_id, jenis_pesan, seq, ts, ts_sec,
                    suhu_avg, suhu_min, suhu_max, kelembapan_avg,
                    suhu, kelembapan, status_alarm, sample_count,
                    raw_payload, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )
            self.conn.commit()
            return cur.rowcount > 0

    def close(self):
        with self.lock:
            self.conn.close()


class CloudIngestService:
    def __init__(self):
        self.stop_event = threading.Event()
        self.db = CloudIngestDB(DB_PATH)
        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="cloud_ingest_service",
            clean_session=False,
        )
        self.client.username_pw_set(MQTT_USER, MQTT_PASS)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            log.info("Terhubung ke mosquitto-cloud (%s:%d). Subscribe kel4/cloud/rs01/# (QoS 1)", MQTT_HOST, MQTT_PORT)
            client.subscribe("kel4/cloud/rs01/#", qos=1)
        else:
            log.error("Gagal konek ke mosquitto-cloud: %s", reason_code)

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        log.warning("Terputus dari mosquitto-cloud (rc=%s)", reason_code)

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        raw = msg.payload.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except Exception as exc:
            log.warning("Payload JSON tidak valid pada %s: %s", topic, exc)
            return

        # Format topik: kel4/cloud/rs01/<node_id>/<jenis_pesan>
        parts = topic.split("/")
        topic_node = parts[3] if len(parts) >= 5 else "unknown"
        topic_jenis = parts[4] if len(parts) >= 5 else "unknown"

        node_id = str(data.get("node_id", topic_node))
        jenis_pesan = str(data.get("jenis_pesan", topic_jenis))
        try:
            seq = int(data["seq"])
            ts = int(data.get("ts", int(time.time() * 1000)))
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("Field wajib seq/ts tidak valid pada %s: %s", topic, exc)
            return

        ts_sec = ts // 1000 if ts > 10_000_000_000 else ts
        suhu = data.get("suhu")
        kelembapan = data.get("kelembapan")
        suhu_avg = data.get("suhu_avg", suhu)
        suhu_min = data.get("suhu_min", suhu)
        suhu_max = data.get("suhu_max", suhu)
        kelembapan_avg = data.get("kelembapan_avg", kelembapan)
        status_alarm = data.get("status_alarm", "ALARM_ON" if jenis_pesan == "anomali" else "OK")
        sample_count = data.get("sample_count", 1)

        inserted = self.db.insert_idempotent(
            (
                node_id,
                jenis_pesan,
                seq,
                ts,
                ts_sec,
                float(suhu_avg) if suhu_avg is not None else None,
                float(suhu_min) if suhu_min is not None else None,
                float(suhu_max) if suhu_max is not None else None,
                float(kelembapan_avg) if kelembapan_avg is not None else None,
                float(suhu) if suhu is not None else None,
                float(kelembapan) if kelembapan is not None else None,
                str(status_alarm),
                int(sample_count) if sample_count is not None else 1,
                raw,
                int(time.time() * 1000),
            )
        )
        if inserted:
            log.info("Ingest OK [node=%s jenis=%s seq=%d suhu_avg=%s]", node_id, jenis_pesan, seq, suhu_avg)
        else:
            log.info("Duplikat diabaikan (idempoten) [node=%s jenis=%s seq=%d]", node_id, jenis_pesan, seq)

    def start(self):
        while not self.stop_event.is_set():
            try:
                self.client.connect(MQTT_HOST, MQTT_PORT, keepalive=MQTT_KEEPALIVE)
                break
            except Exception as exc:
                log.warning("Menunggu mosquitto-cloud (%s): %s", MQTT_HOST, exc)
                time.sleep(2)

        self.client.loop_start()
        while not self.stop_event.is_set():
            time.sleep(0.5)

        log.info("Menghentikan cloud-ingest...")
        self.client.loop_stop()
        self.client.disconnect()
        self.db.close()

    def stop(self, *_args):
        self.stop_event.set()


if __name__ == "__main__":
    svc = CloudIngestService()
    signal.signal(signal.SIGTERM, svc.stop)
    signal.signal(signal.SIGINT, svc.stop)
    svc.start()
