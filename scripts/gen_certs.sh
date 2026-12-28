#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EDGE_DIR="${ROOT_DIR}/edge/mosquitto"
CLOUD_DIR="${ROOT_DIR}/cloud/mosquitto"
EDGE_CERTS="${EDGE_DIR}/certs"
CLOUD_CERTS="${CLOUD_DIR}/certs"
TMP_CA_DIR="${ROOT_DIR}/.tmp_ca_gen"

trap 'rm -rf "${TMP_CA_DIR}"' EXIT

rm -rf "${TMP_CA_DIR}"
mkdir -p "${TMP_CA_DIR}" "${EDGE_CERTS}" "${CLOUD_CERTS}"

echo "[1/4] Generating Root CA..."
openssl genrsa -out "${TMP_CA_DIR}/ca.key" 4096
cat > "${TMP_CA_DIR}/ca.cnf" <<EOF
[req]
default_bits = 4096
prompt = no
default_md = sha256
distinguished_name = dn
x509_extensions = v3_ca

[dn]
C = ID
ST = Jakarta
L = Jakarta
O = Kelompok4-IoT
OU = PKI
CN = Kel4-IoT-Root-CA

[v3_ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
EOF

openssl req -x509 -new -nodes -key "${TMP_CA_DIR}/ca.key" \
  -sha256 -days 3650 \
  -config "${TMP_CA_DIR}/ca.cnf" \
  -out "${TMP_CA_DIR}/ca.crt"

generate_server_cert() {
  local target_dir="$1"
  local cn="$2"
  local san="$3"

  openssl genrsa -out "${target_dir}/server.key" 2048

  cat > "${TMP_CA_DIR}/${cn}.cnf" <<EOF
[req]
default_bits = 2048
prompt = no
default_md = sha256
req_extensions = req_ext
distinguished_name = dn

[dn]
C = ID
ST = Jakarta
L = Jakarta
O = Kelompok4-IoT
OU = MQTT-Broker
CN = ${cn}

[req_ext]
subjectAltName = ${san}
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
EOF

  openssl req -new -key "${target_dir}/server.key" \
    -config "${TMP_CA_DIR}/${cn}.cnf" \
    -out "${TMP_CA_DIR}/${cn}.csr"

  openssl x509 -req -in "${TMP_CA_DIR}/${cn}.csr" \
    -CA "${TMP_CA_DIR}/ca.crt" -CAkey "${TMP_CA_DIR}/ca.key" -CAcreateserial \
    -out "${target_dir}/server.crt" \
    -days 825 -sha256 \
    -extensions req_ext -extfile "${TMP_CA_DIR}/${cn}.cnf"

  cp "${TMP_CA_DIR}/ca.crt" "${target_dir}/ca.crt"
  chmod 644 "${target_dir}/ca.crt" "${target_dir}/server.crt" "${target_dir}/server.key"
}

EDGE_HOST_IP="${EDGE_HOST_IP:-192.168.100.11}"
EDGE_HOST_IP_2="${EDGE_HOST_IP_2:-10.247.186.246}"
EDGE_SAN="DNS:mosquitto-edge,DNS:localhost,IP:127.0.0.1,IP:${EDGE_HOST_IP}"
if [ -n "${EDGE_HOST_IP_2}" ]; then
  EDGE_SAN="${EDGE_SAN},IP:${EDGE_HOST_IP_2}"
fi

echo "[2/4] Generating server certs..."
generate_server_cert "${EDGE_CERTS}" "mosquitto-edge" "${EDGE_SAN}"
generate_server_cert "${CLOUD_CERTS}" "mosquitto-cloud" "DNS:mosquitto-cloud,DNS:localhost,IP:127.0.0.1"

generate_passwd_file() {
  local passwd_file="$1"
  shift
  : > "${passwd_file}"

  if command -v mosquitto_passwd >/dev/null 2>&1; then
    for pair in "$@"; do
      mosquitto_passwd -b "${passwd_file}" "${pair%%:*}" "${pair#*:}"
    done
  elif [ -z "${MSYSTEM:-}" ] && command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    local mount_dir
    mount_dir="$(dirname "${passwd_file}")"
    for pair in "$@"; do
      docker run --rm -v "${mount_dir}:/work" eclipse-mosquitto:2 \
        mosquitto_passwd -b /work/passwd "${pair%%:*}" "${pair#*:}"
    done
  else
    # Fallback to Mosquitto 2.x PBKDF2-SHA512 format ($7$101$salt$dk)
    local py_cmd=""
    if command -v python3 >/dev/null 2>&1 && python3 --version >/dev/null 2>&1; then
      py_cmd="python3"
    elif command -v py >/dev/null 2>&1 && py --version >/dev/null 2>&1; then
      py_cmd="py"
    elif command -v python >/dev/null 2>&1 && python --version >/dev/null 2>&1; then
      py_cmd="python"
    else
      echo "mosquitto_passwd, docker, or python is required" >&2
      exit 1
    fi

    "${py_cmd}" - "${passwd_file}" "$@" <<'PYEOF'
import base64, hashlib, os, sys

passwd_file = sys.argv[1]
pairs = sys.argv[2:]
iterations = 101

lines = []
for pair in pairs:
    user, pw = pair.split(":", 1)
    salt = os.urandom(12)
    dk = hashlib.pbkdf2_hmac("sha512", pw.encode("utf-8"), salt, iterations)
    lines.append(f"{user}:$7${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}\n")

with open(passwd_file, "w", encoding="utf-8", newline="\n") as f:
    f.writelines(lines)
PYEOF
  fi

  chmod 644 "${passwd_file}"
}

echo "[3/4] Writing edge passwd..."
generate_passwd_file "${EDGE_DIR}/passwd" \
  "node_esp32_01:esp32_01_pass" \
  "sim_client:sim_client_pass" \
  "edge_svc:edge_svc_pass" \
  "monitor:monitor_pass"

echo "[4/4] Writing cloud passwd..."
generate_passwd_file "${CLOUD_DIR}/passwd" \
  "edge_svc:edge_svc_pass" \
  "cloud_ingest:cloud_ingest_pass" \
  "sim_client:sim_client_pass"

echo "Done."
