#!/usr/bin/env bash
set -euo pipefail

# manage-pki.sh: 在 admin 受控目录（仓库外）管理内部 Root CA 与服务叶证书。
# 根私钥仅保存在 PKI_DIR（0700/0400），绝不写入 Git；仅将公开 Root CA 证书同步到 files/pki/。

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ANSIBLE_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PKI_DIR="${CNPL_PKI_DIR:-/home/ops/.cnpl-pki}"
REPO_CA_PUB="$ANSIBLE_DIR/files/pki/cnpl-lab-root-ca.crt"

usage() {
  cat <<'USAGE'
用法:
  manage-pki.sh init
  manage-pki.sh issue <fqdn> <ipv4> [extra_dns...]
USAGE
}

cmd="${1:-}"
case "$cmd" in
  init)
    umask 077
    mkdir -p "$PKI_DIR/root" "$PKI_DIR/issued" "$ANSIBLE_DIR/files/pki"
    chmod 0700 "$PKI_DIR" "$PKI_DIR/root" "$PKI_DIR/issued"
    if [[ ! -f "$PKI_DIR/root/ca.key" ]]; then
      openssl genrsa -out "$PKI_DIR/root/ca.key" 4096
      chmod 0400 "$PKI_DIR/root/ca.key"
    fi
    if [[ ! -f "$PKI_DIR/root/ca.crt" ]]; then
      cat > "$PKI_DIR/root/ca.cnf" <<'CNF'
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no

[dn]
C = CN
O = CNPL Homelab
CN = CNPL ProdPVE92 Internal Root CA

[v3_ca]
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always,issuer
basicConstraints = critical, CA:TRUE, pathlen:1
keyUsage = critical, digitalSignature, cRLSign, keyCertSign
CNF
      openssl req -x509 -new -nodes -key "$PKI_DIR/root/ca.key" -sha256 -days 3650 \
        -config "$PKI_DIR/root/ca.cnf" -out "$PKI_DIR/root/ca.crt"
      chmod 0644 "$PKI_DIR/root/ca.crt"
    fi
    cp -f "$PKI_DIR/root/ca.crt" "$REPO_CA_PUB"
    chmod 0644 "$REPO_CA_PUB"
    openssl x509 -in "$REPO_CA_PUB" -noout -subject -issuer -dates -fingerprint -sha256
    ;;
  issue)
    shift
    fqdn="${1:?缺少 fqdn}"
    ipv4="${2:?缺少 ipv4}"
    shift 2
    if [[ ! -f "$PKI_DIR/root/ca.key" || ! -f "$PKI_DIR/root/ca.crt" ]]; then
      echo "ERROR: 请先运行 manage-pki.sh init 建立内部 CA。" >&2
      exit 1
    fi
    umask 077
    out_dir="$PKI_DIR/issued/$fqdn"
    mkdir -p "$out_dir"
    chmod 0700 "$out_dir"
    if [[ ! -f "$out_dir/server.key" ]]; then
      openssl genrsa -out "$out_dir/server.key" 2048
      chmod 0600 "$out_dir/server.key"
    fi
    {
      cat <<CNF
[req]
distinguished_name = dn
req_extensions = v3_req
prompt = no

[dn]
C = CN
O = CNPL Homelab
CN = $fqdn

[v3_req]
subjectAltName = @alt_names
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth

[alt_names]
DNS.1 = $fqdn
IP.1 = $ipv4
CNF
      idx=2
      for extra in "$@"; do
        echo "DNS.$idx = $extra"
        idx=$((idx + 1))
      done
    } > "$out_dir/openssl.cnf"
    openssl req -new -key "$out_dir/server.key" -config "$out_dir/openssl.cnf" -out "$out_dir/server.csr"
    openssl x509 -req -in "$out_dir/server.csr" \
      -CA "$PKI_DIR/root/ca.crt" -CAkey "$PKI_DIR/root/ca.key" -CAcreateserial \
      -out "$out_dir/server.crt" -days 825 -sha256 \
      -extensions v3_req -extfile "$out_dir/openssl.cnf"
    cat "$out_dir/server.crt" "$PKI_DIR/root/ca.crt" > "$out_dir/fullchain.crt"
    chmod 0644 "$out_dir/server.crt" "$out_dir/fullchain.crt"
    openssl verify -CAfile "$PKI_DIR/root/ca.crt" "$out_dir/server.crt"
    openssl x509 -in "$out_dir/server.crt" -noout -subject -dates -ext subjectAltName
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
