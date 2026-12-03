# 平台每日加密灾备

**故障域**　受单机资源限制，`cnpl-13-dr-backup` 与运行集群同 PVE/SSD 故障域。目标是现有 Ceph RGW，配额 10 GiB，允许两代校验期间同时存在。单代上限 5 GiB。

## 部署与复验

管理 Mac 的制品同步完成后，从本目录执行 `./deploy --install`。安装入口核对 admin 和集群 UID，从现有摘要锁定的 etcd 镜像读取 3.6.6 的 `etcdutl`。PVE 只追加一个固定读取授权。受限密钥仅接受来自 `172.22.92.15` 的连接，任何远程命令参数都会被拒绝。验证后由 admin 上的 systemd 运行。

在 admin 执行：

```bash
sudo -n systemctl start cnpl-stage13-dr-backup.service
sudo -n journalctl -u cnpl-stage13-dr-backup.service -n 8 --no-pager
python3 -B /usr/local/libexec/cnpl-stage13-dr-backup/backup.py verify
sudo -n systemctl enable --now cnpl-stage13-dr-backup.timer
systemctl list-timers cnpl-stage13-dr-backup.timer
```

定时为每天 AST 02:30，开机补跑启用。同一个本地锁覆盖备份与独立复验。只有 S3 回读字节 SHA-256、GPG 解密完整性、Ed25519 清单签名、所有文件摘要及恢复材料结构都通过后，才删除历史代。脚本只处理同一目标中 `stage13-dr/` 下自身格式的对象，轮换前后都读回对象列表。S3 生命周期自动到期须保持关闭。上传、校验或配额失败时保留上一份。清理中断时，新包已经完整校验，其余旧包会在下一次成功时继续收敛。

`verify` 读取桶内唯一归档并在 0700 临时目录解密，核对签名和各材料可读性，使用已安装的 `etcdutl` 核验快照状态并执行离线快照恢复。检查不启动 etcd、不修改原对象，退出后清理本地暂存。独立复验无需连 Kubernetes API。

## 恢复材料

| 内容 | 采集与检查 |
| --- | --- |
| etcd | `etcdctl snapshot save` 通过 cp01 的本地 mTLS 读取一致性快照。记录 `etcdutl snapshot status`、revision 和 hash，解密后复核。 |
| PostgreSQL | 三组 CNPG 完成状态、Barman ObjectStore 配置、以既有只读恢复身份实查的远端对象及最新 `backup.info` 索引。基础备份和 WAL 实体沿用第 10 步独立存放与 PITR 流程。 |
| RabbitMQ | 两组 broker 原生 JSON definitions，核对 vhost、账号、权限及队列。 |
| GitLab | 官方 `gitlab-backup create` 的数据库和仓库备份，另采集 `/etc/gitlab`。容器 Registry 由 Harbor 提供。 |
| Harbor | Compose、配置、所需密钥及 `harbor-db` 的 `pg_dumpall`。镜像层与制品内容沿用原备份与 Harbor 服务恢复流程。 |
| DNS / 内部 CA | `named-checkconf -z` 后采集 BIND 配置与区域文件。CA 公钥附在外层归档，根私钥另封进加密子包。解密验证公私钥一致。 |
| PVE | 从机器专属的只读 SSH 入口收集 `/etc/pve`，校验 15 台 VM 的配置及 `storage.cfg`。 |
| 交付台账 | Helm 所有已保留 revision 的历史、values、manifest 和 hooks，Argo CD Application/AppProject，仓库内的各阶段制品锁。 |

只读材料可能包含平台恢复所需的既有敏感配置，归档始终先加密再出 admin。定时任务、系统日志与验收记录只输出状态、数量及加密包摘要。

## 凭据与目标迁移

| 作用 | admin 引用 |
| --- | --- |
| 加密口令、签名私钥 | `/home/ops/.cnpl-secrets/stage13-dr-backup/passphrase`、`manifest-signing.key`，ops:0600 |
| 可信验签公钥 | `/usr/local/libexec/cnpl-stage13-dr-backup/manifest-signing.pub`，root:0644 |
| PVE 只读身份、已登记主机公钥 | `/home/ops/.cnpl-secrets/stage13-dr-backup/pve-export-key`、`pve-known-hosts`，ops:0600 |
| S3 目标配置 | `/home/ops/.cnpl-secrets/stage13-dr-backup/destination.json`，ops:0600 |
| 当前桶凭据 | `/home/ops/.cnpl-secrets/stage13-rgw/cnpl-13-dr-backup.json`，ops:0600 |

以 [目标配置示例](destination.example.json) 为模板准备新文件，填写外部 HTTPS endpoint、专用 bucket、region、CA 文件、凭据文件路径，原子替换 `destination.json` 即可切换。受信公网 CA 可使用 `"ca_file": null`。外部目标使用独立 bucket、S3 路径模式、无版本和生命周期清理。外部对象存储投入前，先停 timer，保留原配置及原桶，从新配置手工触发一轮并独立 `verify`，再恢复 timer。已验证对象仍在原桶，失败时恢复配置即可回切。

## 指标

`admin` 合规备份进程以 ops 运行，由固定的 systemd 退出钩子以 root 仅发布已通过白名单校验的数值。Alloy 从 `/var/lib/cnpl-stage12-admin-textfile/stage13-dr-backup.prom` 采集最近成功、最近尝试、失败、耗时、大小。服务启动失败或超时也上报失败状态。Prometheus 告警由 Stage 13 监控集成统一部署，超 26 小时判为过期。

相关上游说明 [GitLab 备份](https://docs.gitlab.com/administration/backup_restore/backup_gitlab/) · [etcd 3.6 恢复](https://etcd.io/docs/v3.6/op-guide/recovery/) · [Barman Cloud](https://cloudnative-pg.io/plugin-barman-cloud/docs/)

## 2026-11-26 实测

| AST | 结果 |
| --- | --- |
| 11:30:38 | 第一份通过完整回读及 Ed25519 验签，507,372,167 B，用时 99.63 s。 |
| 11:32:44 | S3 严格 TLS 列举同时读到新、旧两代。 |
| 11:32:52 | 第二份校验通过后只剩新代，507,439,334 B，用时 99.73 s。全桶列举为 1 个对象，旧对象 HEAD 404。 |
| 11:33 | 使用独立暂存目录重新下载、解密、验签与逐文件核验，用时 8.15 s。etcd revision `773214`、hash `3126837157`，离线恢复数据目录校验通过，暂存已清理。 |

保留对象为 `stage13-dr/20261126T153112Z-7def918328e6.tar.gz.gpg`，SHA-256 为 `2363544a72cb18116923741e9e25c0f667269885a4788eeb5aec122abef24c3f`。解密验签覆盖 16 项文件、23 个 Helm release 的 56 个 revision、10 份 Argo CD 声明、两组 RabbitMQ definitions、三组 PG 索引及 15 台 PVE VM 配置。三组索引对象数分别为 `pg-app=38`、`pg-platform=23`、`pg-test=32`。

首次试跑在上传前暴露 systemd 缺少 Helm kubeconfig，告警输入值读回为 `1`。显式锁定 kubeconfig 后，两轮上述验收均成功，Prometheus 读回失败值 `0`。内存 S3 测试额外验证了损坏回读保留旧代及完整读回后才删旧代。timer 已 enabled/active，下一次为 2026-11-27 02:30 AST。
