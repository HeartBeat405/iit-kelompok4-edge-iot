import logging
import os
import signal
import sys
import time

import paho.mqtt.client as mqtt

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [edge-monitor] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("edge-monitor")

EDGE_MQTT_HOST = os.getenv("EDGE_MQTT_HOST", "mosquitto-edge")
EDGE_MQTT_PORT = int(os.getenv("EDGE_MQTT_PORT", "1883"))
EDGE_MQTT_USER = os.getenv("EDGE_MQTT_USER", "monitor")
EDGE_MQTT_PASS = os.getenv("EDGE_MQTT_PASS", "monitor_pass")
MQTT_KEEPALIVE = int(os.getenv("MQTT_KEEPALIVE", "30"))

running = True


def handle_stop(*_args):
    global running
    running = False


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        log.info("Terhubung ke mosquitto-edge (%s:%d). Subscribe kel4/rs01/# (QoS 1)", EDGE_MQTT_HOST, EDGE_MQTT_PORT)
        client.subscribe("kel4/rs01/#", qos=1)
    else:
        log.error("Gagal konek ke mosquitto-edge: %s", reason_code)


def on_message(client, userdata, msg):
    payload = msg.payload.decode("utf-8", errors="replace")
    log.info("[%s] (QoS=%d) %s", msg.topic, msg.qos, payload)


def main():
    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id="edge_monitor_local",
    )
    client.username_pw_set(EDGE_MQTT_USER, EDGE_MQTT_PASS)
    client.on_connect = on_connect
    client.on_message = on_message

    while running:
        try:
            client.connect(EDGE_MQTT_HOST, EDGE_MQTT_PORT, keepalive=MQTT_KEEPALIVE)
            break
        except Exception as exc:
            log.warning("Menunggu mosquitto-edge: %s", exc)
            time.sleep(2)

    client.loop_start()
    while running:
        time.sleep(0.5)
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
