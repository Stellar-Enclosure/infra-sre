# 步骤 05–06 · 单元 06：基础服务加密备份与隔离恢复演练 · 2026-11-25

[步骤 05–06 总览](../../modules/vm-foundation/provisioning.md) · [内部 CA 记录](2026-11-25-02-internal-ca.md) · [基础服务规范](../../modules/vm-foundation/services.md) · [安全与秘密边界](../../modules/security-dr/README.md)

为全部 5 台基础服务主机（`admin`、`dns`、`harbor`、`gitlab`、`nexus`）部署 `restic 0.19.1` 端到端加密备份体系与每日定时策略，并以 `ProdPVE92`（`172.22.92.1`）受限 SFTP-only 账户模拟外部备份目标完成首轮全量备份、仓库完整性检查及 5 项服务全覆盖隔离恢复演练。

## 模拟目标与安全边界

- **模拟目标配置与偏差说明**：在 `ProdPVE92`（`172.22.92.1`）通过 [setup-pve-backup-target.sh](../../ansible/scripts/setup-pve-backup-target.sh) 建立专用系统账户 `cnpl-restic`（`/usr/sbin/nologin`）与仓库目录 `/srv/backup/restic/pveprod`（`0700`）。因与被备份 VM 同处一台物理宿主机 `ProdPVE92`，本次属“同机隔离目录模拟异机备份目标”，已通过统一别名 `cnpl-backup-target` 抽象端点，后续具备独立物理/域外 SFTP 存储时仅需替换目标主机与路径即可无缝迁移。
- **最小权限与密钥隔离**：
  - `ProdPVE92` `/etc/ssh/sshd_config.d/60-cnpl-restic.conf` 对 `cnpl-restic` 强制 `ForceCommand internal-sftp`、`PasswordAuthentication no`、`AllowTcpForwarding no`、`PermitTTY no`，且 `authorized_keys` 附加 `restrict` 限制；实测从 `admin` 执行 `ssh cnpl-backup-target id` 被拒绝（`This service allows sftp connections only.`），`root` SSH 不受影响。
  - `restic` 加密口令仅存于 `admin:/home/ops/.cnpl-secrets/restic_password`（`0600`）与各客户端 `/etc/restic/password`（`0600`），`ProdPVE92` 仅存储加密密文块且不持有解密口令。
- **软件校验**：`restic 0.19.1` 在 `ProdPVE92` 经 `restic-CF8F18F2844575973F79D4E191A6868BD3F7A907.asc` GPG 验签与 `SHA256SUMS` 校验后分发至 `admin` 缓存并同步 5 台受管端 `/usr/local/bin/restic`。

## 交付资产与备份策略

- **交付角色与 Playbook**：新增 [roles/backup_client](../../ansible/roles/backup_client/tasks/main.yml)、[playbooks/backup.yml](../../ansible/playbooks/backup.yml)、[playbooks/restore-drill.yml](../../ansible/playbooks/restore-drill.yml) 与 [scripts/setup-pve-backup-target.sh](../../ansible/scripts/setup-pve-backup-target.sh)。
- **每日定时与保留策略**：各基础服务节点均已启用 `cnpl-backup.timer`（`OnCalendar=*-*-* 02:30:00`、`RandomizedDelaySec=1800`、`Persistent=true`），保留策略为 `--keep-daily 7 --keep-weekly 4 --keep-monthly 3`，`prune` 与抽样检查由 `admin` 集中触发。
- **各节点备份范围与一致性钩子**：
  - `admin`（`admin.mgmt.internal.egon.top`）：`/home/ops/.cnpl-pki`（内部 Root CA 私钥与已签发叶证书）、`/home/ops/.cnpl-secrets`（各服务密码/机器人凭据/仓库口令）、`/home/ops/cnpl-pveprod/ansible/inventories`。
  - `dns`（`dns.mgmt.internal.egon.top`）：pre 钩子执行 `named-checkconf /etc/named.conf`，备份 `/etc/named.conf`、`/etc/named.rfc1912.zones`、`/etc/named`、`/var/named`（排除 `chroot`、`data`、`dynamic`）。
  - `gitlab`（`gitlab.svc.internal.egon.top`）：pre 钩子清理旧本地 tar 并执行 `gitlab-backup create STRATEGY=copy CRON=1`，备份 `/etc/gitlab`（含 `gitlab.rb`、`gitlab-secrets.json` 与 TLS 证书）及 `/var/opt/gitlab/backups`。
  - `nexus`（`nexus.svc.internal.egon.top`）：pre 钩子短暂停用 `nexus.service` 保障嵌入式 H2 数据库 `nexus.mv.db` 与 blobstore 一致性，post 钩子经 `trap EXIT` 自动拉起，备份 `/srv/nexus/data`、`/etc/pki/cnpl-nexus`、`/etc/nginx/conf.d`（排除 `tmp`、`cache`、`log`）。
  - `harbor`（`harbor.k8s.internal.egon.top`）：pre 钩子通过 `docker exec harbor-db pg_dumpall -U postgres` 导出一致性 SQL，post 钩子清理临时转储；备份 `/opt/cnpl-harbor`、`/etc/cnpl-harbor`、`/etc/pki/cnpl-harbor`、`/etc/nginx/conf.d`、`/data/secret`、`/data/ca_download`、`/data/registry` 与 PostgreSQL 转储。

## 首轮备份、隔离恢复与幂等验收

- **首轮全量备份与仓库校验**（`ansible-playbook playbooks/backup.yml`）：
  - `admin` 快照 `d79b550a`（33 files / 39.426 KiB）、`dns` 快照 `99b44525`（4 files / 4.618 KiB）、`harbor` 快照 `5e12e44f`（45 files / 2.323 MiB）、`gitlab` 快照 `cca6abf0`（9 files / 864.058 KiB）、`nexus` 快照 `40234aaa`（539 files / 155.178 MiB）。
  - 备份后 Nexus 在 21s 内自动恢复 HTTP `200`；`restic prune` 后仓库共 700 blobs / `143.664 MiB`（`ProdPVE92:/srv/backup/restic/pveprod` 实测占用 `145M`），`restic check --read-data-subset=10%` 返回 `no errors were found`。
- **5 项服务隔离恢复演练**（`ansible-playbook playbooks/restore-drill.yml`，全部恢复至 `/var/tmp/cnpl-restore-drill` 并在 `always` 阶段自动清理，未覆盖任何在用路径）：
  - `dns`：恢复 13 files/dirs，`named-checkconf` 与正反向 `named-checkzone`（serial `2026112401`）通过，`cmp` 与在用 `/etc/named.conf` 及两个区域文件逐字节一致。
  - `admin` / 内部 CA：恢复 48 files/dirs，`diff -r` 与在用 `.cnpl-pki`、`.cnpl-secrets`、`inventories` 一致，恢复出的 `ca.crt` SHA-256 指纹与仓库公开根证书 [cnpl-lab-root-ca.crt](../../ansible/files/pki/cnpl-lab-root-ca.crt) 一致。
  - `gitlab`：恢复 18 files/dirs，`cmp` 确认 `gitlab.rb`、`gitlab-secrets.json` 与证书逐字节一致，归档内含 `backup_information.yml`（`gitlab_version: 19.5.8`）与 `db/database.sql.gz`。
  - `nexus`：恢复 604 files/dirs（`155.178 MiB`），核对 `nexus.mv.db`（`4.0M`）、`blobs/default/content` 目录及内部证书一致。
  - `harbor`：恢复 112 files/dirs（`2.323 MiB`），`cmp` 确认 `harbor.yml`、`robots.json` 与证书一致，PostgreSQL SQL 转储（`4338` 行，含 `CREATE DATABASE registry`）与 `bootstrap/busybox`、`business/busybox` 镜像目录完整。
- **幂等与基线复验**：重跑 `backup.yml -e backup_run_now=false`（5 台主机全部 `changed=0 failed=0`）、`verify.yml --limit foundation_hosts`（`admin: ok=25`、`dns`/`gitlab`/`harbor`/`nexus`: `ok=23`，全部 `changed=0 failed=0`），5 台主机 `cnpl-backup.timer` 均为 `enabled` 且 `active`。
