#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE=${ENV_FILE:-"$SCRIPT_DIR/../../../.env.egress"}
OUT_FILE=${1:-"$SCRIPT_DIR/clash.local.yaml"}

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE (create with CLASH_SUB_URL=... and chmod 600)." >&2
  exit 1
fi

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

: "${CLASH_SUB_URL:?CLASH_SUB_URL must be set in $ENV_FILE}"

umask 077
tmp=$(mktemp "${OUT_FILE}.tmp.XXXXXX")
trap 'rm -f "$tmp"' EXIT

curl -fsSL -A "mihomo/1.19.2" "$CLASH_SUB_URL" -o "$tmp"
if ! grep -q '^proxies:' "$tmp"; then
  echo "Downloaded payload does not look like a Clash YAML (missing proxies:)." >&2
  exit 1
fi

mv "$tmp" "$OUT_FILE"
chmod 600 "$OUT_FILE"
echo "Saved Clash subscription YAML to $OUT_FILE (mode 0600)."
