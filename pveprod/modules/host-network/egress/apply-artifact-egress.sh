#!/usr/bin/env bash
# Run on ProdPVE92 with the renderer and overlay alongside this script.
set -euo pipefail
[[ $(hostname -s) == ProdPVE92 && $EUID == 0 ]]
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
config=/etc/mihomo/config.yaml
candidate="$(mktemp /etc/mihomo/.artifact-egress.XXXXXX)"
trap 'rm -f -- "$candidate"' EXIT
python3 "$here/render-mihomo-config.py" --upstream /etc/mihomo/upstream.yaml \
  --overlay "$here/mihomo-overlay.yaml" --output "$candidate" --enforce-artifact-egress
chown --reference="$config" "$candidate"
chmod --reference="$config" "$candidate"
/usr/local/bin/mihomo -t -d /etc/mihomo -f "$candidate"
if cmp -s "$candidate" "$config"; then
  exit 0
fi
backup="$(mktemp /root/cnpl-pve9/mihomo.before-artifact-egress.XXXXXX)"
cp -p -- "$config" "$backup"
mv -- "$candidate" "$config"
if ! systemctl reload-or-restart mihomo || ! systemctl is-active --quiet mihomo; then
  cp -p -- "$backup" "$config"
  systemctl reload-or-restart mihomo
  exit 1
fi
printf 'Mihomo previous configuration: %s\n' "$backup"
