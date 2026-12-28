#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-status}"
IFACE="${2:-eth0}"
RATE="${3:-256kbit}"
DELAY="${4:-150ms}"
BURST="${BURST:-32kbit}"
LATENCY="${LATENCY:-400ms}"

case "${ACTION}" in
  apply)
    tc qdisc del dev "${IFACE}" root 2>/dev/null || true
    tc qdisc add dev "${IFACE}" root handle 1: tbf rate "${RATE}" burst "${BURST}" latency "${LATENCY}"
    tc qdisc add dev "${IFACE}" parent 1:1 handle 10: netem delay "${DELAY}" 20ms distribution normal
    tc qdisc show dev "${IFACE}"
    ;;
  clear)
    tc qdisc del dev "${IFACE}" root 2>/dev/null || true
    tc qdisc show dev "${IFACE}"
    ;;
  status)
    tc qdisc show dev "${IFACE}"
    ;;
  *)
    echo "Usage: $0 {apply|clear|status} [iface] [rate] [delay]" >&2
    exit 1
    ;;
esac
