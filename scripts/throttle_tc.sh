#!/usr/bin/env bash
set -euo pipefail

# Pembatasan bandwidth dan simulasi latensi WAN menggunakan Linux tc (netem + tbf)
# Penggunaan:
#   sudo ./scripts/throttle_tc.sh apply [INTERFACE] [RATE] [DELAY]
#   sudo ./scripts/throttle_tc.sh clear [INTERFACE]
# Contoh:
#   sudo ./scripts/throttle_tc.sh apply eth0 256kbit 150ms
#   sudo ./scripts/throttle_tc.sh clear eth0

ACTION="${1:-status}"
IFACE="${2:-eth0}"
RATE="${3:-256kbit}"
DELAY="${4:-150ms}"
BURST="${BURST:-32kbit}"
LATENCY="${LATENCY:-400ms}"

case "${ACTION}" in
  apply)
    echo "[tc] Menghapus qdisc lama pada ${IFACE} (jika ada)..."
    tc qdisc del dev "${IFACE}" root 2>/dev/null || true

    echo "[tc] Menerapkan pembatasan bandwidth rate=${RATE}, burst=${BURST}, delay=${DELAY} pada ${IFACE}..."
    tc qdisc add dev "${IFACE}" root handle 1: tbf rate "${RATE}" burst "${BURST}" latency "${LATENCY}"
    tc qdisc add dev "${IFACE}" parent 1:1 handle 10: netem delay "${DELAY}" 20ms distribution normal

    echo "[tc] Konfigurasi aktif:"
    tc qdisc show dev "${IFACE}"
    ;;
  clear)
    echo "[tc] Menghapus aturan throttle pada ${IFACE}..."
    tc qdisc del dev "${IFACE}" root 2>/dev/null || true
    tc qdisc show dev "${IFACE}"
    ;;
  status)
    echo "[tc] Status qdisc pada ${IFACE}:"
    tc qdisc show dev "${IFACE}"
    ;;
  *)
    echo "Usage: $0 {apply|clear|status} [iface=eth0] [rate=256kbit] [delay=150ms]" >&2
    exit 1
    ;;
esac
