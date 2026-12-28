import argparse
import json
import logging
import random
import signal
import ssl
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [simulator] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("simulator")

ROOT_DIR = Path(__file__).resolve().parent.parent


class SensorNodeThread(threading.Thread):
    def __init__(
        self,
        node_idx: int,
        mode: str,
        host: str,
        port: int,
        username: str,
        password: str,
        cafile: str,
        interval_sec: float,
        stop_event: threading.Event,
        stats_lock: threading.Lock,
        stats: dict,
    ):
        super().__init__(daemon=True, name=f"sim_{node_idx:03d}")
        self.node_id = f"sim_{node_idx:03d}"
        self.mode = mode
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.cafile = cafile
        self.interval_sec = interval_sec
        self.stop_event = stop_event
        self.stats_lock = stats_lock
        self.stats = stats

        self.seq = 0
        self.connected = threading.Event()
        self.base_temp = random.uniform(25.5, 28.5)
        self.base_hum = random.uniform(55.0, 80.0)
        self.spike_countdown = random.randint(2, 6)

    def _next_reading(self) -> tuple[float, int]:
        self.spike_countdown -= 1
        if self.spike_countdown <= 0:
            # Simulasi lonjakan suhu >= 30.0 C untuk menguji deteksi anomali & histeresis
            suhu = round(random.uniform(30.2, 33.8), 1)
            self.spike_countdown = random.randint(5, 10)
        else:
            suhu = round(self.base_temp + random.uniform(-1.0, 1.0), 1)
        kelembapan = int(round(max(20.0, min(99.0, self.base_hum + random.uniform(-5.0, 5.0)))))
        return suhu, kelembapan

    def run(self):
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"sim_{self.mode}_{self.node_id}",
        )
        client.username_pw_set(self.username, self.password)

        ctx = ssl.create_default_context(cafile=self.cafile)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        client.tls_set_context(ctx)

        if self.mode == "edge":
            lwt_topic = f"kel4/rs01/{self.node_id}/status"
            lwt_payload = json.dumps({"node_id": self.node_id, "status": "offline"})
            client.will_set(lwt_topic, lwt_payload, qos=1, retain=True)

        def on_connect(c, userdata, flags, reason_code, properties):
            if reason_code == 0:
                self.connected.set()
                if self.mode == "edge":
                    c.publish(
                        f"kel4/rs01/{self.node_id}/status",
                        json.dumps({"node_id": self.node_id, "status": "online"}),
                        qos=1,
                        retain=True,
                    )
                    c.subscribe("kel4/rs01/konfigurasi", qos=1)
            else:
                log.error("[%s] Gagal konek ke %s:%d (rc=%s)", self.node_id, self.host, self.port, reason_code)

        def on_disconnect(c, userdata, disconnect_flags, reason_code, properties):
            self.connected.clear()

        def on_publish(c, userdata, mid, reason_code, properties):
            with self.stats_lock:
                self.stats["puback"] += 1

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_publish = on_publish

        try:
            client.connect(self.host, self.port, keepalive=30)
        except Exception as exc:
            log.error("[%s] Tidak bisa terhubung ke %s:%d: %s", self.node_id, self.host, self.port, exc)
            return

        client.loop_start()
        self.connected.wait(timeout=10.0)

        # Stagger awal agar tidak burst bersamaan
        self.stop_event.wait(random.uniform(0.1, min(1.5, self.interval_sec)))

        while not self.stop_event.is_set():
            if self.connected.is_set():
                self.seq += 1
                suhu, kelembapan = self._next_reading()
                ts_ms = int(time.time() * 1000)
                payload_obj = {
                    "node_id": self.node_id,
                    "seq": self.seq,
                    "ts": ts_ms,
                    "suhu": suhu,
                    "kelembapan": kelembapan,
                }
                payload_str = json.dumps(payload_obj, separators=(",", ":"))
                if self.mode == "edge":
                    topic = f"kel4/rs01/{self.node_id}/telemetri"
                else:
                    topic = f"kel4/cloud/rs01/{self.node_id}/telemetri"

                info = client.publish(topic, payload_str, qos=1)
                if info.rc == mqtt.MQTT_ERR_SUCCESS:
                    with self.stats_lock:
                        self.stats["sent"] += 1
                        self.stats["bytes"] += len(payload_str.encode("utf-8"))
                        if suhu >= 30.0:
                            self.stats["anomalies"] += 1
            self.stop_event.wait(self.interval_sec)

        if self.mode == "edge" and self.connected.is_set():
            client.publish(
                f"kel4/rs01/{self.node_id}/status",
                json.dumps({"node_id": self.node_id, "status": "offline"}),
                qos=1,
                retain=True,
            )
            time.sleep(0.1)

        client.loop_stop()
        client.disconnect()


def parse_args():
    parser = argparse.ArgumentParser(
        description="Multi-sensor MQTT TLS 1.3 Simulator (Kelompok 4 - Edge vs Cloud-Only)"
    )
    parser.add_argument(
        "--sensors",
        type=int,
        default=10,
        help="Jumlah node sensor virtual (umumnya 10, 50, atau 100)",
    )
    parser.add_argument(
        "--mode",
        choices=["edge", "cloud-only"],
        default="edge",
        help="Mode pengiriman: 'edge' (port 8883) atau 'cloud-only' (port 8884)",
    )
    parser.add_argument("--host", default="localhost", help="Hostname/IP broker MQTT")
    parser.add_argument("--port", type=int, default=None, help="Port TLS broker (default: 8883 edge, 8884 cloud-only)")
    parser.add_argument("--username", default="sim_client", help="Username MQTT")
    parser.add_argument("--password", default="sim_client_pass", help="Password MQTT")
    parser.add_argument("--cafile", default=None, help="Path file ca.crt")
    parser.add_argument("--interval", type=float, default=5.0, help="Interval baca sensor (detik, default 5.0)")
    parser.add_argument("--duration", type=int, default=0, help="Durasi simulasi dalam detik (0 = sampai Ctrl+C)")
    return parser.parse_args()


def main():
    args = parse_args()
    port = args.port if args.port is not None else (8883 if args.mode == "edge" else 8884)
    if args.cafile:
        cafile = args.cafile
    elif args.mode == "edge":
        cafile = str(ROOT_DIR / "edge" / "mosquitto" / "certs" / "ca.crt")
    else:
        cafile = str(ROOT_DIR / "cloud" / "mosquitto" / "certs" / "ca.crt")

    if not Path(cafile).exists():
        log.error("CA cert tidak ditemukan di %s. Jalankan scripts/gen_certs.sh terlebih dahulu.", cafile)
        sys.exit(1)

    stop_event = threading.Event()

    def handle_sig(*_args):
        log.info("Menerima sinyal berhenti, menutup semua sensor...")
        stop_event.set()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    stats_lock = threading.Lock()
    stats = {"sent": 0, "puback": 0, "bytes": 0, "anomalies": 0}

    log.info(
        "Memulai simulator: sensors=%d | mode=%s | target=%s:%d (TLS 1.3, QoS 1) | interval=%.1fs | duration=%ds",
        args.sensors,
        args.mode,
        args.host,
        port,
        args.interval,
        args.duration,
    )

    threads = []
    for i in range(1, args.sensors + 1):
        t = SensorNodeThread(
            node_idx=i,
            mode=args.mode,
            host=args.host,
            port=port,
            username=args.username,
            password=args.password,
            cafile=cafile,
            interval_sec=args.interval,
            stop_event=stop_event,
            stats_lock=stats_lock,
            stats=stats,
        )
        t.start()
        threads.append(t)

    start_time = time.monotonic()
    last_report = start_time
    while not stop_event.is_set():
        now = time.monotonic()
        elapsed = now - start_time
        if args.duration > 0 and elapsed >= args.duration:
            stop_event.set()
            break
        if now - last_report >= 15.0:
            last_report = now
            with stats_lock:
                log.info(
                    "Progress %.0fs | sent=%d | puback=%d | anomalies=%d | payload_bytes=%d",
                    elapsed,
                    stats["sent"],
                    stats["puback"],
                    stats["anomalies"],
                    stats["bytes"],
                )
        time.sleep(0.5)

    for t in threads:
        t.join(timeout=5.0)

    total_time = time.monotonic() - start_time
    log.info(
        "Simulator selesai (%.1fs): sent=%d | puback=%d | anomalies=%d | total_bytes=%d",
        total_time,
        stats["sent"],
        stats["puback"],
        stats["anomalies"],
        stats["bytes"],
    )


if __name__ == "__main__":
    main()
