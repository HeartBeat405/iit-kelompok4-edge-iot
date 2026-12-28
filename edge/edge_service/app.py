import json
import logging
import os
import signal
import sqlite3
import ssl
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

import paho.mqtt.client as mqtt

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [edge-service] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("edge-service")

# Konfigurasi operasional (default sesuai spesifikasi Kelompok 4)
EDGE_MQTT_HOST = os.getenv("EDGE_MQTT_HOST", "mosquitto-edge")
EDGE_MQTT_PORT = int(os.getenv("EDGE_MQTT_PORT", "1883"))
EDGE_MQTT_USER = os.getenv("EDGE_MQTT_USER", "edge_svc")
EDGE_MQTT_PASS = os.getenv("EDGE_MQTT_PASS", "edge_svc_pass")

CLOUD_MQTT_HOST = os.getenv("CLOUD_MQTT_HOST", "mosquitto-cloud")
CLOUD_MQTT_PORT = int(os.getenv("CLOUD_MQTT_PORT", "8883"))
CLOUD_MQTT_USER = os.getenv("CLOUD_MQTT_USER", "edge_svc")
CLOUD_MQTT_PASS = os.getenv("CLOUD_MQTT_PASS", "edge_svc_pass")
CLOUD_CA_CERT = os.getenv("CLOUD_CA_CERT", "/certs/ca.crt")
CLOUD_USE_TLS = os.getenv("CLOUD_USE_TLS", "true").lower() == "true"

MQTT_KEEPALIVE = int(os.getenv("MQTT_KEEPALIVE", "30"))
AGG_WINDOW_SEC = int(os.getenv("AGG_WINDOW_SEC", "60"))
ANOMALY_THRESHOLD = float(os.getenv("ANOMALY_THRESHOLD", "30.0"))
HYSTERESIS = float(os.getenv("HYSTERESIS", "1.0"))
CLEAR_THRESHOLD = ANOMALY_THRESHOLD - HYSTERESIS  # < 29.0 C
HEALTH_CHECK_SEC = int(os.getenv("HEALTH_CHECK_SEC", "10"))
RESYNC_BATCH_SIZE = int(os.getenv("RESYNC_BATCH_SIZE", "50"))
RESYNC_DELAY_MS = int(os.getenv("RESYNC_DELAY_MS", "200"))

DB_PATH = os.getenv("DB_PATH", "/data/edge_buffer.db")
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def now_ms() -> int:
    return int(time.time() * 1000)


class EdgeBufferDB:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
            self.conn.executescript(f.read())
        self.conn.commit()
        log.info("SQLite buffer_queue siap di %s", db_path)

    def enqueue(self, node_id: str, jenis_pesan: str, seq: int, topic: str, payload: str) -> int | None:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute(
                """
                INSERT OR IGNORE INTO buffer_queue
                    (node_id, jenis_pesan, seq, topic, payload, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (node_id, jenis_pesan, seq, topic, payload, now_ms()),
            )
            self.conn.commit()
            if cur.rowcount == 0:
                return None
            return cur.lastrowid

    def fetch_pending_batch(self, limit: int, exclude_ids: set[int]) -> list[sqlite3.Row]:
        with self.lock:
            cur = self.conn.cursor()
            rows = cur.execute(
                """
                SELECT id, node_id, jenis_pesan, seq, topic, payload
                FROM buffer_queue
                WHERE status = 'pending'
                ORDER BY seq ASC, id ASC
                LIMIT ?
                """,
                (limit + len(exclude_ids),),
            ).fetchall()
            filtered = [r for r in rows if r["id"] not in exclude_ids]
            return filtered[:limit]

    def mark_synced(self, row_id: int) -> None:
        with self.lock:
            self.conn.execute(
                "UPDATE buffer_queue SET status = 'synced', synced_at = ? WHERE id = ?",
                (now_ms(), row_id),
            )
            self.conn.commit()

    def get_max_seq(self, jenis_pesan: str) -> dict[str, int]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT node_id, MAX(seq) AS max_seq FROM buffer_queue WHERE jenis_pesan = ? GROUP BY node_id",
                (jenis_pesan,),
            ).fetchall()
            return {r["node_id"]: int(r["max_seq"]) for r in rows if r["max_seq"] is not None}

    def close(self) -> None:
        with self.lock:
            self.conn.close()


class EdgeService:
    def __init__(self):
        self.stop_event = threading.Event()
        self.db = EdgeBufferDB(DB_PATH)

        # State agregasi dan alarm per node
        self.agg_lock = threading.Lock()
        self.samples: dict[str, list[dict]] = defaultdict(list)
        self.alarm_active: dict[str, bool] = defaultdict(bool)
        self.summary_seq: dict[str, int] = defaultdict(int, self.db.get_max_seq("ringkasan"))
        self.anomaly_seq: dict[str, int] = defaultdict(int, self.db.get_max_seq("anomali"))

        # State koneksi cloud & tracking PUBACK QoS 1
        self.cloud_connected = threading.Event()
        self.inflight_lock = threading.Lock()
        self.mid_to_row: dict[int, tuple[int, str, str, int]] = {}
        self.row_in_flight: set[int] = set()

        # Setup Edge MQTT client
        self.edge_client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="edge_service_local",
            clean_session=False,
        )
        self.edge_client.username_pw_set(EDGE_MQTT_USER, EDGE_MQTT_PASS)
        self.edge_client.on_connect = self._on_edge_connect
        self.edge_client.on_disconnect = self._on_edge_disconnect
        self.edge_client.on_message = self._on_edge_message

        # Setup Cloud MQTT client (TLS 1.3)
        self.cloud_client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="edge_service_cloud_uplink",
            clean_session=False,
        )
        self.cloud_client.username_pw_set(CLOUD_MQTT_USER, CLOUD_MQTT_PASS)
        if CLOUD_USE_TLS:
            ctx = ssl.create_default_context(cafile=CLOUD_CA_CERT)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            self.cloud_client.tls_set_context(ctx)
        self.cloud_client.on_connect = self._on_cloud_connect
        self.cloud_client.on_disconnect = self._on_cloud_disconnect
        self.cloud_client.on_publish = self._on_cloud_publish

    # --- Edge MQTT callbacks ---
    def _on_edge_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            log.info("Terhubung ke mosquitto-edge (%s:%d)", EDGE_MQTT_HOST, EDGE_MQTT_PORT)
            client.subscribe("kel4/rs01/+/telemetri", qos=1)
            client.subscribe("kel4/rs01/+/status", qos=1)
        else:
            log.error("Gagal konek ke mosquitto-edge: %s", reason_code)

    def _on_edge_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        log.warning("Terputus dari mosquitto-edge (rc=%s)", reason_code)

    def _on_edge_message(self, client, userdata, msg):
        topic = msg.topic
        try:
            data = json.loads(msg.payload.decode("utf-8"))
        except Exception as exc:
            log.warning("Payload JSON tidak valid pada %s: %s", topic, exc)
            return

        if topic.endswith("/status"):
            log.info("Status node pada %s: %s", topic, data)
            return

        if not self._validate_telemetry(data):
            log.warning("Validasi telemetri gagal pada %s: %s", topic, data)
            return

        node_id = str(data["node_id"])
        seq = int(data["seq"])
        ts = int(data["ts"])
        suhu = float(data["suhu"])
        kelembapan = float(data["kelembapan"])

        # Simpan ke buffer jendela agregasi 60 detik
        with self.agg_lock:
            self.samples[node_id].append(
                {"seq": seq, "ts": ts, "suhu": suhu, "kelembapan": kelembapan}
            )
            self._evaluate_threshold(node_id, seq, ts, suhu, kelembapan)

    @staticmethod
    def _validate_telemetry(data: dict) -> bool:
        required = ("node_id", "seq", "ts", "suhu", "kelembapan")
        if not isinstance(data, dict) or not all(k in data for k in required):
            return False
        try:
            node_id = str(data["node_id"]).strip()
            seq = int(data["seq"])
            ts = int(data["ts"])
            suhu = float(data["suhu"])
            kelembapan = float(data["kelembapan"])
        except (TypeError, ValueError):
            return False
        if not node_id or seq < 0 or ts <= 0:
            return False
        if not (-20.0 <= suhu <= 100.0) or not (0.0 <= kelembapan <= 100.0):
            return False
        return True

    def _evaluate_threshold(self, node_id: str, tele_seq: int, ts: int, suhu: float, kelembapan: float) -> None:
        active = self.alarm_active[node_id]

        # Pemicu anomali >= 30.0 C
        if suhu >= ANOMALY_THRESHOLD:
            if not active:
                self.alarm_active[node_id] = True
                alarm_payload = json.dumps(
                    {
                        "node_id": node_id,
                        "status": "ALARM_ON",
                        "suhu": round(suhu, 2),
                        "kelembapan": round(kelembapan, 2),
                        "ambang": ANOMALY_THRESHOLD,
                        "ts": ts,
                    }
                )
                self.edge_client.publish(f"kel4/rs01/{node_id}/alarm", alarm_payload, qos=1)
                log.warning("[ALARM_ON] node=%s suhu=%.2f C (>= %.1f C)", node_id, suhu, ANOMALY_THRESHOLD)

            # Kirim event anomali ke cloud segera (melalui SQLite buffer_queue)
            self.anomaly_seq[node_id] += 1
            aseq = self.anomaly_seq[node_id]
            anom_topic = f"kel4/cloud/rs01/{node_id}/anomali"
            anom_payload = json.dumps(
                {
                    "node_id": node_id,
                    "jenis_pesan": "anomali",
                    "seq": aseq,
                    "telemetri_seq": tele_seq,
                    "ts": ts,
                    "suhu": round(suhu, 2),
                    "kelembapan": round(kelembapan, 2),
                    "status_alarm": "ALARM_ON",
                }
            )
            self._enqueue_and_try_publish(node_id, "anomali", aseq, anom_topic, anom_payload)

        # Histeresis 1.0 C: alarm padam hanya jika suhu < 29.0 C
        elif active and suhu < CLEAR_THRESHOLD:
            self.alarm_active[node_id] = False
            clear_payload = json.dumps(
                {
                    "node_id": node_id,
                    "status": "ALARM_OFF",
                    "suhu": round(suhu, 2),
                    "kelembapan": round(kelembapan, 2),
                    "ambang_padam": CLEAR_THRESHOLD,
                    "ts": ts,
                }
            )
            self.edge_client.publish(f"kel4/rs01/{node_id}/alarm", clear_payload, qos=1)
            log.info("[ALARM_OFF] node=%s suhu=%.2f C (< %.1f C)", node_id, suhu, CLEAR_THRESHOLD)

    # --- Cloud MQTT callbacks ---
    def _on_cloud_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            self.cloud_connected.set()
            log.info("Terhubung ke mosquitto-cloud (%s:%d, TLS 1.3)", CLOUD_MQTT_HOST, CLOUD_MQTT_PORT)
        else:
            self.cloud_connected.clear()
            log.error("Gagal konek ke mosquitto-cloud: %s", reason_code)

    def _on_cloud_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        self.cloud_connected.clear()
        with self.inflight_lock:
            cleared = len(self.mid_to_row)
            self.mid_to_row.clear()
            self.row_in_flight.clear()
        log.warning(
            "Koneksi mosquitto-cloud terputus (rc=%s). %d pesan in-flight dikembalikan ke antrean 'pending'.",
            reason_code,
            cleared,
        )

    def _on_cloud_publish(self, client, userdata, mid, reason_code, properties):
        # Update status -> 'synced' HANYA setelah PUBACK QoS 1 diterima!
        with self.inflight_lock:
            meta = self.mid_to_row.pop(mid, None)
            if meta is not None:
                row_id, node_id, jenis_pesan, seq = meta
                self.row_in_flight.discard(row_id)
            else:
                return
        self.db.mark_synced(row_id)
        log.info("PUBACK QoS 1 diterima -> synced [id=%d node=%s jenis=%s seq=%d]", row_id, node_id, jenis_pesan, seq)

    # --- Store-and-forward helper ---
    def _enqueue_and_try_publish(self, node_id: str, jenis_pesan: str, seq: int, topic: str, payload: str) -> None:
        row_id = self.db.enqueue(node_id, jenis_pesan, seq, topic, payload)
        if row_id is None:
            return
        if not self.cloud_connected.is_set():
            log.info("Cloud terputus -> simpan buffer_queue sebagai 'pending' [id=%d node=%s jenis=%s seq=%d]",
                     row_id, node_id, jenis_pesan, seq)
            return
        self._publish_buffered_row(row_id, node_id, jenis_pesan, seq, topic, payload)

    def _publish_buffered_row(self, row_id: int, node_id: str, jenis_pesan: str, seq: int, topic: str, payload: str) -> bool:
        with self.inflight_lock:
            if row_id in self.row_in_flight:
                return False
            self.row_in_flight.add(row_id)

        info = self.cloud_client.publish(topic, payload, qos=1)
        if info.rc == mqtt.MQTT_ERR_SUCCESS:
            with self.inflight_lock:
                self.mid_to_row[info.mid] = (row_id, node_id, jenis_pesan, seq)
            return True
        else:
            with self.inflight_lock:
                self.row_in_flight.discard(row_id)
            self.cloud_connected.clear()
            log.warning("Publish ke cloud gagal (rc=%s), tetap 'pending' [id=%d]", info.rc, row_id)
            return False

    # --- Worker threads ---
    def _aggregation_loop(self) -> None:
        log.info("Worker agregasi dimulai (jendela=%d detik)", AGG_WINDOW_SEC)
        while not self.stop_event.wait(AGG_WINDOW_SEC):
            with self.agg_lock:
                snapshot = {nid: list(vals) for nid, vals in self.samples.items() if vals}
                self.samples.clear()

            ts_now = now_ms()
            for node_id, vals in snapshot.items():
                suhu_list = [v["suhu"] for v in vals]
                hum_list = [v["kelembapan"] for v in vals]
                self.summary_seq[node_id] += 1
                sseq = self.summary_seq[node_id]
                topic = f"kel4/cloud/rs01/{node_id}/ringkasan"
                payload = json.dumps(
                    {
                        "node_id": node_id,
                        "jenis_pesan": "ringkasan",
                        "seq": sseq,
                        "ts": ts_now,
                        "window_sec": AGG_WINDOW_SEC,
                        "sample_count": len(vals),
                        "suhu_avg": round(sum(suhu_list) / len(suhu_list), 2),
                        "suhu_min": round(min(suhu_list), 2),
                        "suhu_max": round(max(suhu_list), 2),
                        "kelembapan_avg": round(sum(hum_list) / len(hum_list), 2),
                        "status_alarm": "ALARM_ON" if self.alarm_active[node_id] else "OK",
                    }
                )
                log.info(
                    "Agregasi 60s node=%s seq=%d samples=%d suhu_avg=%.2f C",
                    node_id,
                    sseq,
                    len(vals),
                    sum(suhu_list) / len(suhu_list),
                )
                self._enqueue_and_try_publish(node_id, "ringkasan", sseq, topic, payload)

    def _health_check_and_resync_loop(self) -> None:
        log.info(
            "Worker health-check (%ds) & resync (batch=%d, jeda=%dms) dimulai",
            HEALTH_CHECK_SEC,
            RESYNC_BATCH_SIZE,
            RESYNC_DELAY_MS,
        )
        last_health = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if not self.cloud_connected.is_set() and (now - last_health >= HEALTH_CHECK_SEC):
                last_health = now
                log.info("Cloud health-check: mencoba reconnect ke %s:%d...", CLOUD_MQTT_HOST, CLOUD_MQTT_PORT)
                try:
                    self.cloud_client.reconnect()
                except Exception as exc:
                    log.warning("Reconnect cloud belum berhasil: %s", exc)

            if self.cloud_connected.is_set():
                with self.inflight_lock:
                    exclude = set(self.row_in_flight)
                pending_rows = self.db.fetch_pending_batch(RESYNC_BATCH_SIZE, exclude)
                if pending_rows:
                    log.info("RESYNC batch: mengirim %d pesan 'pending' berurutan per seq...", len(pending_rows))
                    for row in pending_rows:
                        if self.stop_event.is_set() or not self.cloud_connected.is_set():
                            break
                        self._publish_buffered_row(
                            row["id"],
                            row["node_id"],
                            row["jenis_pesan"],
                            row["seq"],
                            row["topic"],
                            row["payload"],
                        )
                        time.sleep(RESYNC_DELAY_MS / 1000.0)

            self.stop_event.wait(1.0)

    def start(self) -> None:
        # Konek ke Edge Broker (retry sampai berhasil)
        while not self.stop_event.is_set():
            try:
                self.edge_client.connect(EDGE_MQTT_HOST, EDGE_MQTT_PORT, keepalive=MQTT_KEEPALIVE)
                break
            except Exception as exc:
                log.warning("Menunggu mosquitto-edge (%s): %s", EDGE_MQTT_HOST, exc)
                time.sleep(2)

        self.edge_client.loop_start()

        # Konek ke Cloud Broker (non-blocking; jika putus tetap jalan dalam mode offline buffer)
        try:
            self.cloud_client.connect_async(CLOUD_MQTT_HOST, CLOUD_MQTT_PORT, keepalive=MQTT_KEEPALIVE)
        except Exception as exc:
            log.warning("Inisialisasi connect_async cloud: %s", exc)
        self.cloud_client.loop_start()

        agg_thread = threading.Thread(target=self._aggregation_loop, daemon=True, name="agg-worker")
        resync_thread = threading.Thread(target=self._health_check_and_resync_loop, daemon=True, name="resync-worker")
        agg_thread.start()
        resync_thread.start()

        while not self.stop_event.is_set():
            time.sleep(0.5)

        log.info("Menghentikan edge-service...")
        self.edge_client.loop_stop()
        self.edge_client.disconnect()
        self.cloud_client.loop_stop()
        self.cloud_client.disconnect()
        self.db.close()

    def stop(self, *_args) -> None:
        self.stop_event.set()


if __name__ == "__main__":
    svc = EdgeService()
    signal.signal(signal.SIGTERM, svc.stop)
    signal.signal(signal.SIGINT, svc.stop)
    svc.start()
