#!/usr/bin/env bash
# 在 ProdPVE92 宿主机配置模拟异机备份目标（受限 SFTP-only 账户 cnpl-restic，仅存放密文仓库）。
# 用法（在管理 Mac 上执行）：
#   bash pveprod/ansible/scripts/setup-pve-backup-target.sh [authorized_keys_file]
set -euo pipefail

PVE_HOST="${PVE_HOST:-ProdPVE92}"
AUTH_KEYS_FILE="${1:-}"
BACKUP_USER="cnpl-restic"
BACKUP_ROOT="/srv/backup/restic/pveprod"

ssh "$PVE_HOST" bash -s -- "$BACKUP_USER" "$BACKUP_ROOT" <<'EOF'
set -euo pipefail
BACKUP_USER="$1"
BACKUP_ROOT="$2"

if ! id "$BACKUP_USER" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "$BACKUP_USER"
fi

mkdir -p "$BACKUP_ROOT" "/home/$BACKUP_USER/.ssh"
chown -R "$BACKUP_USER:$BACKUP_USER" /srv/backup/restic "$BACKUP_ROOT" "/home/$BACKUP_USER/.ssh"
chmod 0700 "$BACKUP_ROOT" "/home/$BACKUP_USER/.ssh"

cat >/etc/ssh/sshd_config.d/60-cnpl-restic.conf <<SSHD
# 由 setup-pve-backup-target.sh 管理：cnpl-restic 仅允许 SFTP 读写备份密文，禁止 shell 与端口转发。
Match User $BACKUP_USER
    ForceCommand internal-sftp
    PasswordAuthentication no
    AllowTcpForwarding no
    X11Forwarding no
    PermitTTY no
SSHD
chmod 0600 /etc/ssh/sshd_config.d/60-cnpl-restic.conf

if ! sshd -t; then
  rm -f /etc/ssh/sshd_config.d/60-cnpl-restic.conf
  echo "ERROR: sshd -t failed, reverted 60-cnpl-restic.conf" >&2
  exit 1
fi

root_fc="$(sshd -T -C user=root,host=mgmt,addr=172.22.92.15 | awk '/^forcecommand/{print $2}')"
restic_fc="$(sshd -T -C user=$BACKUP_USER,host=mgmt,addr=172.22.92.15 | awk '/^forcecommand/{print $2}')"
if [[ "$root_fc" != "none" || "$restic_fc" != "internal-sftp" ]]; then
  rm -f /etc/ssh/sshd_config.d/60-cnpl-restic.conf
  echo "ERROR: sshd Match check failed (root=$root_fc, $BACKUP_USER=$restic_fc)" >&2
  exit 1
fi

systemctl reload ssh
echo "PVE backup target configured: user=$BACKUP_USER dir=$BACKUP_ROOT"
EOF

if [[ -n "$AUTH_KEYS_FILE" ]]; then
  scp "$AUTH_KEYS_FILE" "$PVE_HOST:/tmp/cnpl-restic-authorized_keys"
  ssh "$PVE_HOST" "install -o $BACKUP_USER -g $BACKUP_USER -m 0600 /tmp/cnpl-restic-authorized_keys /home/$BACKUP_USER/.ssh/authorized_keys && rm -f /tmp/cnpl-restic-authorized_keys && wc -l /home/$BACKUP_USER/.ssh/authorized_keys"
fi
