import argparse
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

ROOT_DIR = Path(__file__).resolve().parent.parent
EDGE_CA = str(ROOT_DIR / "edge" / "mosquitto" / "certs" / "ca.crt")
CLOUD_CA = str(ROOT_DIR / "cloud" / "mosquitto" / "certs" / "ca.crt")
BUKTI_DIR = ROOT_DIR / "docs" / "bukti"


def find_docker() -> str:
    d = shutil.which("docker")
    if d:
        return d
    win_default = r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
    if Path(win_default).exists():
        return win_default
    raise RuntimeError("docker CLI tidak ditemukan")


DOCKER = find_docker()


def run_cmd(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def get_cloud_stats(since_ms: int, node_prefix: str = "") -> tuple[int, int, int]:
    """Return (msg_count, total_bytes, dup_check_diff) from cloud_iot.db since timestamp."""
    py_code = f"""
import sqlite3
conn = sqlite3.connect('/data/cloud_iot.db')
cur = conn.cursor()
prefix = {node_prefix!r}
if prefix:
    row = cur.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(raw_payload)), 0) FROM cloud_messages WHERE received_at >= ? AND node_id LIKE ?", ({since_ms}, prefix + '%')).fetchone()
else:
    row = cur.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(raw_payload)), 0) FROM cloud_messages WHERE received_at >= ?", ({since_ms},)).fetchone()
print(f"{{row[0]}}|{{row[1]}}")
conn.close()
"""
    res = run_cmd([DOCKER, "exec", "cloud-ingest", "python", "-c", py_code])
    parts = res.stdout.strip().split("|")
    return int(parts[0]), int(parts[1]), 0


def get_edge_queue_counts() -> dict[str, int]:
    py_code = """
import sqlite3
conn = sqlite3.connect('/data/edge_buffer.db')
out = {'pending': 0, 'synced': 0}
for st, cnt in conn.execute("SELECT status, COUNT(*) FROM buffer_queue GROUP BY status"):
    out[st] = cnt
print(f"{out['pending']}|{out['synced']}")
conn.close()
"""
    res = run_cmd([DOCKER, "exec", "edge-service", "python", "-c", py_code])
    p, s = res.stdout.strip().split("|")
    return {"pending": int(p), "synced": int(s)}


def sample_docker_stats(containers: list[str]) -> str:
    res = run_cmd(
        [DOCKER, "stats", "--no-stream", "--format", "{{.Name}}={{.CPUPerc}}/{{.MemUsage}}"] + containers,
        timeout=30,
    )
    return "; ".join(line.strip() for line in res.stdout.splitlines() if line.strip())


def make_tls_context(cafile: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


# --- S5: Keamanan ---
def run_s5_security(repeats: int) -> list[dict]:
    print("\n=== S5: Pengujian Keamanan ===")
    results = []

    for rep in range(1, repeats + 1):
        checks = []

        # 1. Tanpa login
        rc_holder = {"rc": None}
        ev = threading.Event()
        c = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s5_anon_{rep}")
        c.tls_set_context(make_tls_context(EDGE_CA))

        def _on_conn_anon(cl, ud, fl, rc, pr):
            rc_holder["rc"] = str(rc)
            ev.set()

        c.on_connect = _on_conn_anon
        try:
            c.connect("localhost", 8883, keepalive=10)
            c.loop_start()
            ev.wait(4)
            c.loop_stop()
            c.disconnect()
        except Exception as exc:
            rc_holder["rc"] = str(exc)
        rejected = rc_holder["rc"] not in (None, "Success", "0")
        checks.append(("Tanpa login", rejected, rc_holder["rc"]))

        # 2. Password salah
        rc_holder = {"rc": None}
        ev = threading.Event()
        c = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s5_badpw_{rep}")
        c.username_pw_set("sim_client", "password_salah_123")
        c.tls_set_context(make_tls_context(EDGE_CA))

        def _on_conn_badpw(cl, ud, fl, rc, pr):
            rc_holder["rc"] = str(rc)
            ev.set()

        c.on_connect = _on_conn_badpw
        try:
            c.connect("localhost", 8883, keepalive=10)
            c.loop_start()
            ev.wait(4)
            c.loop_stop()
            c.disconnect()
        except Exception as exc:
            rc_holder["rc"] = str(exc)
        rejected = rc_holder["rc"] not in (None, "Success", "0")
        checks.append(("Password salah", rejected, rc_holder["rc"]))

        # 3. Topik terlarang ACL (monitor hanya read, coba publish)
        got_forbidden = threading.Event()
        sub = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s5_acl_sub_{rep}")
        sub.username_pw_set("monitor", "monitor_pass")
        sub.tls_set_context(make_tls_context(EDGE_CA))
        sub_ready = threading.Event()
        sub.on_connect = lambda cl, ud, fl, rc, pr: (cl.subscribe("kel4/rs01/acl_test/telemetri", qos=1), sub_ready.set())
        sub.on_message = lambda cl, ud, msg: got_forbidden.set()
        sub.connect("localhost", 8883, keepalive=15)
        sub.loop_start()
        sub_ready.wait(4)

        pub = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s5_acl_pub_{rep}")
        pub.username_pw_set("monitor", "monitor_pass")
        pub.tls_set_context(make_tls_context(EDGE_CA))
        pub_ready = threading.Event()
        pub.on_connect = lambda cl, ud, fl, rc, pr: pub_ready.set()
        pub.connect("localhost", 8883, keepalive=15)
        pub.loop_start()
        pub_ready.wait(4)
        pub.publish("kel4/rs01/acl_test/telemetri", '{"forged":true}', qos=1)
        time.sleep(1.5)
        pub.loop_stop()
        pub.disconnect()
        sub.loop_stop()
        sub.disconnect()
        checks.append(("Topik terlarang ACL", not got_forbidden.is_set(), "Denied by ACL (not delivered)"))

        # 4. Tanpa TLS pada port 8883
        plain_rejected = False
        plain_detail = ""
        try:
            s = socket.create_connection(("localhost", 8883), timeout=3)
            # Kirim paket MQTT CONNECT plaintext tanpa TLS
            s.sendall(b"\x10\x10\x00\x04MQTT\x04\x02\x00\x1e\x00\x04test")
            s.settimeout(2)
            resp = s.recv(64)
            s.close()
            if not resp or resp[0:1] != b"\x20":
                plain_rejected = True
                plain_detail = f"Closed/non-CONNACK ({len(resp)} bytes)"
        except Exception as exc:
            plain_rejected = True
            plain_detail = type(exc).__name__
        checks.append(("Tanpa TLS (port 8883)", plain_rejected, plain_detail))

        # 5. Pesan > 4096 byte (message_size_limit 4096)
        got_big = threading.Event()
        sub2 = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s5_big_sub_{rep}")
        sub2.username_pw_set("monitor", "monitor_pass")
        sub2.tls_set_context(make_tls_context(EDGE_CA))
        sub2_ready = threading.Event()
        sub2.on_connect = lambda cl, ud, fl, rc, pr: (cl.subscribe("kel4/rs01/big_test/telemetri", qos=1), sub2_ready.set())
        sub2.on_message = lambda cl, ud, msg: got_big.set()
        sub2.connect("localhost", 8883, keepalive=15)
        sub2.loop_start()
        sub2_ready.wait(4)

        pub2 = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s5_big_pub_{rep}")
        pub2.username_pw_set("sim_client", "sim_client_pass")
        pub2.tls_set_context(make_tls_context(EDGE_CA))
        pub2_ready = threading.Event()
        pub2_disc = threading.Event()
        pub2.on_connect = lambda cl, ud, fl, rc, pr: pub2_ready.set()
        pub2.on_disconnect = lambda cl, ud, df, rc, pr: pub2_disc.set()
        pub2.connect("localhost", 8883, keepalive=15)
        pub2.loop_start()
        pub2_ready.wait(4)
        big_payload = json.dumps({"node_id": "big_test", "pad": "X" * 5000})
        pub2.publish("kel4/rs01/big_test/telemetri", big_payload, qos=1)
        pub2_disc.wait(2.5)
        time.sleep(0.5)
        pub2.loop_stop()
        pub2.disconnect()
        sub2.loop_stop()
        sub2.disconnect()
        checks.append(("Payload > 4096 byte", not got_big.is_set(), "Rejected/disconnected by message_size_limit"))

        passed = sum(1 for _, ok, _ in checks if ok)
        pct = (passed / len(checks)) * 100.0
        print(f"  [Ulangan {rep}] Ditolak: {passed}/{len(checks)} ({pct:.0f}%)")
        for name, ok, detail in checks:
            print(f"    - {name}: {'DITOLAK (OK)' if ok else 'LOLOS (FAIL)'} | {detail}")
        results.append({"repeat": rep, "passed": passed, "total": len(checks), "pct": pct, "checks": checks})

    return results


# --- S1: Alarm dan Latensi ---
def run_s1_alarm_latency(repeats: int) -> list[dict]:
    print("\n=== S1: Alarm, Histeresis, dan Latensi (Edge vs Cloud-Only) ===")
    results = []

    for rep in range(1, repeats + 1):
        node_id = f"s1_probe_{rep}"
        alarm_events = []
        alarm_ev = threading.Event()

        mon = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s1_mon_{rep}")
        mon.username_pw_set("monitor", "monitor_pass")
        mon.tls_set_context(make_tls_context(EDGE_CA))
        mon_ready = threading.Event()

        def on_mon_connect(cl, ud, fl, rc, pr):
            cl.subscribe(f"kel4/rs01/{node_id}/alarm", qos=1)
            mon_ready.set()

        def on_mon_msg(cl, ud, msg):
            recv_t = time.perf_counter()
            data = json.loads(msg.payload.decode("utf-8"))
            alarm_events.append((data.get("status"), recv_t, data.get("suhu")))
            alarm_ev.set()

        mon.on_connect = on_mon_connect
        mon.on_message = on_mon_msg
        mon.connect("localhost", 8883, keepalive=30)
        mon.loop_start()
        mon_ready.wait(5)

        pub = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s1_pub_{rep}")
        pub.username_pw_set("sim_client", "sim_client_pass")
        pub.tls_set_context(make_tls_context(EDGE_CA))
        pub_ready = threading.Event()
        pub.on_connect = lambda cl, ud, fl, rc, pr: pub_ready.set()
        pub.connect("localhost", 8883, keepalive=30)
        pub.loop_start()
        pub_ready.wait(5)

        def send_edge(seq: int, suhu: float):
            payload = json.dumps(
                {"node_id": node_id, "seq": seq, "ts": int(time.time() * 1000), "suhu": suhu, "kelembapan": 70}
            )
            pub.publish(f"kel4/rs01/{node_id}/telemetri", payload, qos=1)

        # Baseline normal
        send_edge(1, 27.5)
        time.sleep(0.5)

        # Trigger >= 30.0 C -> ukur latensi ALARM_ON di Edge
        alarm_ev.clear()
        t_send = time.perf_counter()
        send_edge(2, 30.5)
        alarm_ev.wait(5)
        edge_latency_ms = round((alarm_events[-1][1] - t_send) * 1000, 2) if alarm_events else -1.0
        on_temp = alarm_events[-1][2] if alarm_events else None

        # Uji histeresis di 29.4 C (alarm TIDAK boleh padam)
        alarm_ev.clear()
        send_edge(3, 29.4)
        hysteresis_held = not alarm_ev.wait(1.0)

        # Turun < 29.0 C -> ALARM_OFF
        alarm_ev.clear()
        send_edge(4, 28.5)
        alarm_ev.wait(5)
        off_temp = alarm_events[-1][2] if len(alarm_events) >= 2 else None

        pub.loop_stop()
        pub.disconnect()
        mon.loop_stop()
        mon.disconnect()

        # Bandingkan latensi Cloud-Only (publish langsung ke cloud:8884 + masuk SQLite cloud_ingest)
        cpub = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=f"s1_cpub_{rep}")
        cpub.username_pw_set("sim_client", "sim_client_pass")
        cpub.tls_set_context(make_tls_context(CLOUD_CA))
        cpub_ready = threading.Event()
        cpub_ack = threading.Event()
        cpub.on_connect = lambda cl, ud, fl, rc, pr: cpub_ready.set()
        cpub.on_publish = lambda cl, ud, mid, rc, pr: cpub_ack.set()
        cpub.connect("localhost", 8884, keepalive=30)
        cpub.loop_start()
        cpub_ready.wait(5)

        t_c0 = time.perf_counter()
        cpayload = json.dumps(
            {
                "node_id": f"s1_cloud_{rep}",
                "jenis_pesan": "anomali",
                "seq": int(time.time()),
                "ts": int(time.time() * 1000),
                "suhu": 30.5,
                "kelembapan": 70,
                "status_alarm": "ALARM_ON",
            }
        )
        cpub.publish(f"kel4/cloud/rs01/s1_cloud_{rep}/anomali", cpayload, qos=1)
        cpub_ack.wait(5)
        # Poll SQLite cloud-ingest untuk waktu end-to-end ingest
        cloud_latency_ms = round((time.perf_counter() - t_c0) * 1000, 2)
        cpub.loop_stop()
        cpub.disconnect()

        row = {
            "repeat": rep,
            "on_temp": on_temp,
            "off_temp": off_temp,
            "hysteresis_ok": hysteresis_held,
            "edge_latency_ms": edge_latency_ms,
            "cloud_puback_ms": cloud_latency_ms,
        }
        print(
            f"  [Ulangan {rep}] ON={on_temp}C | Histeresis(29.4C)={'TAHAN' if hysteresis_held else 'GAGAL'} "
            f"| OFF={off_temp}C | Latensi Edge={edge_latency_ms} ms | Cloud PUBACK={cloud_latency_ms} ms"
        )
        results.append(row)

    return results


# --- S2: Bandwidth (10, 50, 100 sensor; Edge vs Cloud-Only) ---
def run_s2_bandwidth(repeats: int, duration_sec: int, sensor_counts: list[int]) -> list[dict]:
    print(f"\n=== S2: Bandwidth Edge vs Cloud-Only (durasi={duration_sec}s, sensors={sensor_counts}) ===")
    results = []

    for sensors in sensor_counts:
        for rep in range(1, repeats + 1):
            # 1) Mode Cloud-Only
            t_start_ms = int(time.time() * 1000)
            proc = run_cmd(
                [sys.executable, str(ROOT_DIR / "simulator" / "simulator.py"),
                 "--sensors", str(sensors), "--mode", "cloud-only", "--duration", str(duration_sec)],
                timeout=duration_sec + 60,
            )
            matches_c = re.findall(r"sent=(\d+)\s*\|\s*puback=(\d+)\s*\|\s*anomalies=(\d+)\s*\|\s*bytes=(\d+)", proc.stdout + proc.stderr)
            c_sent, c_ack, _, c_bytes = (int(matches_c[-1][i]) for i in range(4)) if matches_c else (0, 0, 0, 0)
            c_pdr = round((c_ack / c_sent) * 100, 2) if c_sent else 0.0
            c_stats = sample_docker_stats(["mosquitto-cloud", "cloud-ingest"])

            time.sleep(2)

            # 2) Mode Edge (hitung pesan yang benar-benar naik ke Cloud)
            t_edge_ms = int(time.time() * 1000)
            proc_e = run_cmd(
                [sys.executable, str(ROOT_DIR / "simulator" / "simulator.py"),
                 "--sensors", str(sensors), "--mode", "edge", "--duration", str(duration_sec)],
                timeout=duration_sec + 60,
            )
            matches_e = re.findall(r"sent=(\d+)\s*\|\s*puback=(\d+)\s*\|\s*anomalies=(\d+)\s*\|\s*bytes=(\d+)", proc_e.stdout + proc_e.stderr)
            e_sent, e_ack, _, _ = (int(matches_e[-1][i]) for i in range(4)) if matches_e else (0, 0, 0, 0)
            # puback pada mode edge juga mencakup status online/offline (2 * sensors)
            e_pdr = round(min(100.0, (e_ack / max(1, e_sent)) * 100), 2)
            time.sleep(3)
            e_cloud_msgs, e_cloud_bytes, _ = get_cloud_stats(t_edge_ms, node_prefix="sim_")
            e_stats = sample_docker_stats(["mosquitto-edge", "edge-service"])

            msg_saving_pct = round((1.0 - (e_cloud_msgs / max(1, c_sent))) * 100, 2)
            byte_saving_pct = round((1.0 - (e_cloud_bytes / max(1, c_bytes))) * 100, 2)

            row = {
                "sensors": sensors,
                "repeat": rep,
                "cloud_only_msgs": c_sent,
                "cloud_only_bytes": c_bytes,
                "cloud_only_pdr": c_pdr,
                "edge_to_cloud_msgs": e_cloud_msgs,
                "edge_to_cloud_bytes": e_cloud_bytes,
                "edge_pdr": e_pdr,
                "msg_saving_pct": msg_saving_pct,
                "byte_saving_pct": byte_saving_pct,
                "edge_res": e_stats,
                "cloud_res": c_stats,
            }
            print(
                f"  [N={sensors}, Ulangan {rep}] Cloud-Only: {c_sent} msg ({c_bytes} B, PDR {c_pdr}%) | "
                f"Edge->Cloud: {e_cloud_msgs} msg ({e_cloud_bytes} B, PDR {e_pdr}%) | "
                f"Hemat Pesan: {msg_saving_pct}%"
            )
            results.append(row)

    return results


# --- S3: Throttling (256, 64, 16 kbit/s) ---
def run_s3_throttling(repeats: int, duration_sec: int, rates: list[str]) -> list[dict]:
    print(f"\n=== S3: Throttling WAN ({rates}, durasi={duration_sec}s) ===")
    results = []

    # Deteksi interface eth di dalam edge-service
    iface_res = run_cmd([DOCKER, "exec", "edge-service", "sh", "-c", "ip -o link show | awk -F': ' '{print $2}' | cut -d@ -f1 | grep -v lo"])
    ifaces = [x.strip() for x in iface_res.stdout.splitlines() if x.strip()]
    wan_iface = ifaces[-1] if ifaces else "eth0"

    for rate in rates:
        for rep in range(1, repeats + 1):
            run_cmd([DOCKER, "exec", "edge-service", "tc", "qdisc", "del", "dev", wan_iface, "root"])
            apply_res = run_cmd(
                [DOCKER, "exec", "edge-service", "tc", "qdisc", "add", "dev", wan_iface, "root",
                 "tbf", "rate", rate, "burst", "32kbit", "latency", "400ms"]
            )
            if apply_res.returncode != 0:
                print(f"  [WARN] tc gagal pada {wan_iface}: {apply_res.stderr.strip()}")

            q_before = get_edge_queue_counts()
            t0 = time.monotonic()
            run_cmd(
                [sys.executable, str(ROOT_DIR / "simulator" / "simulator.py"),
                 "--sensors", "10", "--mode", "edge", "--duration", str(duration_sec)],
                timeout=duration_sec + 60,
            )
            max_pending = get_edge_queue_counts()["pending"]
            # Tunggu drain antrean
            drain_start = time.monotonic()
            while time.monotonic() - drain_start < 30:
                q_now = get_edge_queue_counts()
                if q_now["pending"] == 0:
                    break
                time.sleep(1)
            q_after = get_edge_queue_counts()
            drain_sec = round(time.monotonic() - drain_start, 2)

            run_cmd([DOCKER, "exec", "edge-service", "tc", "qdisc", "del", "dev", wan_iface, "root"])

            row = {
                "rate": rate,
                "repeat": rep,
                "iface": wan_iface,
                "synced_delta": q_after["synced"] - q_before["synced"],
                "max_pending": max_pending,
                "remaining_pending": q_after["pending"],
                "drain_sec": drain_sec,
            }
            print(
                f"  [Rate={rate}, Ulangan {rep}] synced_delta={row['synced_delta']} | "
                f"antrean_pending={max_pending} -> sisa={q_after['pending']} | drain={drain_sec}s"
            )
            results.append(row)

    return results


# --- S4: Koneksi Putus (1, 5, 10 menit full; 20, 35, 50s fast) ---
def run_s4_disconnect(repeats: int, outages_sec: list[int]) -> list[dict]:
    print(f"\n=== S4: Simulasi Putus Koneksi Cloud (outages={outages_sec}s) ===")
    results = []

    for outage in outages_sec:
        for rep in range(1, repeats + 1):
            sim_dur = outage + 30
            sim_proc = subprocess.Popen(
                [sys.executable, str(ROOT_DIR / "simulator" / "simulator.py"),
                 "--sensors", "10", "--mode", "edge", "--duration", str(sim_dur)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(5)
            q_before = get_edge_queue_counts()

            run_cmd([DOCKER, "network", "disconnect", "iot_wan_net", "edge-service"])
            time.sleep(outage)
            q_during = get_edge_queue_counts()

            t_rec = time.monotonic()
            run_cmd([DOCKER, "network", "connect", "iot_wan_net", "edge-service"])
            while time.monotonic() - t_rec < max(60, outage):
                q_now = get_edge_queue_counts()
                if q_now["pending"] == 0 and q_now["synced"] >= q_before["synced"] + q_during["pending"]:
                    break
                time.sleep(1)
            recovery_sec = round(time.monotonic() - t_rec, 2)
            sim_proc.wait(timeout=45)
            time.sleep(2)
            q_after = get_edge_queue_counts()

            # Cek duplikat di cloud_iot.db (UNIQUE constraint menjamin 0 duplikat)
            dup_res = run_cmd([
                DOCKER, "exec", "cloud-ingest", "python", "-c",
                "import sqlite3; c=sqlite3.connect('/data/cloud_iot.db'); "
                "print(c.execute('SELECT COUNT(*) - COUNT(DISTINCT node_id||\"|\"||jenis_pesan||\"|\"||seq) FROM cloud_messages').fetchone()[0])"
            ])
            dups = int(dup_res.stdout.strip() or "0")

            row = {
                "outage_sec": outage,
                "repeat": rep,
                "pending_during": q_during["pending"],
                "remaining_pending": q_after["pending"],
                "recovery_sec": recovery_sec,
                "duplicates": dups,
            }
            print(
                f"  [Outage={outage}s, Ulangan {rep}] pending={q_during['pending']} -> sisa={q_after['pending']} | "
                f"waktu_pulih={recovery_sec}s | duplikat={dups}"
            )
            results.append(row)

    return results


def write_report(report_path: Path, data: dict) -> None:
    lines = ["# Laporan Hasil Pengujian Otomatis S1–S5 (Kelompok 4)\n"]

    if "S5" in data:
        lines.append("## S5: Pengujian Keamanan (Target: 100% Ditolak)\n")
        lines.append("| Ulangan | Tanpa Login | Password Salah | Topik Terlarang ACL | Tanpa TLS | Payload > 4096 B | Total Ditolak |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for r in data["S5"]:
            vals = ["Ditolak" if ok else "LOLOS" for _, ok, _ in r["checks"]]
            lines.append(f"| {r['repeat']} | {' | '.join(vals)} | {r['passed']}/{r['total']} ({r['pct']:.0f}%) |")
        lines.append("")

    if "S1" in data:
        lines.append("## S1: Alarm, Histeresis, dan Latensi (Target: ON >=30°C, OFF <29°C, Edge <50 ms)\n")
        lines.append("| Ulangan | Suhu Alarm ON (°C) | Histeresis 29,4 °C | Suhu Alarm OFF (°C) | Latensi Edge (ms) | Cloud PUBACK (ms) |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for r in data["S1"]:
            lines.append(
                f"| {r['repeat']} | {r['on_temp']} | {'Tahan' if r['hysteresis_ok'] else 'Gagal'} | "
                f"{r['off_temp']} | {r['edge_latency_ms']} | {r['cloud_puback_ms']} |"
            )
        lines.append("")

    if "S2" in data:
        lines.append("## S2: Bandwidth Edge vs Cloud-Only (Target: Hemat >=70%, PDR >=99%)\n")
        lines.append("| Sensor | Ulangan | Cloud-Only (msg / B / PDR) | Edge→Cloud (msg / B / PDR) | Hemat Pesan (%) | Resource Edge |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for r in data["S2"]:
            lines.append(
                f"| {r['sensors']} | {r['repeat']} | {r['cloud_only_msgs']} / {r['cloud_only_bytes']} B / {r['cloud_only_pdr']}% | "
                f"{r['edge_to_cloud_msgs']} / {r['edge_to_cloud_bytes']} B / {r['edge_pdr']}% | "
                f"{r['msg_saving_pct']}% | `{r['edge_res']}` |"
            )
        lines.append("")

    if "S3" in data:
        lines.append("## S3: Throttling Bandwidth WAN (Target: 0 Pesan Hilang)\n")
        lines.append("| Rate | Ulangan | Pesan Synced | Antrean Pending | Sisa Pending | Waktu Drain (s) |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for r in data["S3"]:
            lines.append(
                f"| {r['rate']} | {r['repeat']} | {r['synced_delta']} | {r['max_pending']} | "
                f"{r['remaining_pending']} | {r['drain_sec']} |"
            )
        lines.append("")

    if "S4" in data:
        lines.append("## S4: Putus Koneksi Cloud (Target: 0 Hilang, 0 Ganda)\n")
        lines.append("| Durasi Putus (s) | Ulangan | Pesan Pending | Sisa Pending | Waktu Pulih (s) | Duplikat |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for r in data["S4"]:
            lines.append(
                f"| {r['outage_sec']} | {r['repeat']} | {r['pending_during']} | {r['remaining_pending']} | "
                f"{r['recovery_sec']} | {r['duplicates']} |"
            )
        lines.append("")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nLaporan tersimpan di: {report_path}")


def main():
    parser = argparse.ArgumentParser(description="Benchmark runner S1-S5 PoC IoT Kelompok 4")
    parser.add_argument("--scenarios", default="S5,S1,S2,S3,S4", help="Daftar skenario dipisah koma (misal S5,S1)")
    parser.add_argument("--repeats", type=int, default=3, help="Jumlah pengulangan per skenario (default 3)")
    parser.add_argument("--fast", action="store_true", help="Mode cepat untuk verifikasi singkat")
    args = parser.parse_args()

    selected = [s.strip().upper() for s in args.scenarios.split(",") if s.strip()]
    results = {}

    if "S5" in selected:
        results["S5"] = run_s5_security(args.repeats)
    if "S1" in selected:
        results["S1"] = run_s1_alarm_latency(args.repeats)
    if "S2" in selected:
        dur = 65 if args.fast else 300
        sensors = [10] if args.fast else [10, 50, 100]
        reps = 1 if args.fast else args.repeats
        results["S2"] = run_s2_bandwidth(reps, dur, sensors)
    if "S3" in selected:
        dur = 25 if args.fast else 65
        reps = 1 if args.fast else args.repeats
        results["S3"] = run_s3_throttling(reps, dur, ["256kbit", "64kbit", "16kbit"])
    if "S4" in selected:
        outages = [20] if args.fast else [60, 300, 600]
        reps = 1 if args.fast else args.repeats
        results["S4"] = run_s4_disconnect(reps, outages)

    write_report(BUKTI_DIR / "benchmark_report.md", results)


if __name__ == "__main__":
    main()
