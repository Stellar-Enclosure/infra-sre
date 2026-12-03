# 第 13 阶段收官交付 · 2026-11-26 AST

[执行计划](PLAN.md) · [Day-2 速查](../../RUNBOOK.md) · [升级 SOP](../../UPGRADE.md)

## 前置基线

- ProdPVE92 15 台登记 VM 均为 running，模板 `9000` 关机。集群 `pveprod-07-04` 的十节点均为 Kubernetes `v1.35.10`、Ready。Stage 12 八个 Deployment、三个 StatefulSet 就绪，节点 Alloy 和 NPD 各 10/10，`admin` 上 Watchdog 正常运行。Grafana、Prometheus、Alertmanager 经严格 TLS 均返回 200。
- 第 10 步快照 SHA-256 为 `b74eaa843d4ed1f2b068378011fff8e6a3ac3100bf4412de967c4bf1e0c5925c`，与第 11 和 12 步记录一致。七个 Argo CD 应用均限于 Demo 且 Synced/Healthy。
- Ceph `HEALTH_OK`，三 MON 构成 quorum、三 OSD up/in、88 个 PG `active+clean`。540 GiB 裸盘占用约 14.22 GiB，RGW/RBD 共享 `MAX AVAIL` 约 166.3 GiB。计入新桶配额及原恢复卷预留，单 OSD 约 147.91/153 GiB（nearfull），净余量约 5.08 GiB。PVE thin pool 约 757.79 GiB，采样数据/元数据水位为 23.25%/1.01%，宿主可用内存约 38 GiB。

## Wave 1 制品、RGW 与安全基线

- Harbor 私有不可变项目 `stage13-recovery` 已按摘要回读 Velero Chart `12.2.5`、控制器 `1.18.2`、AWS 插件 `1.14.4` 与清理镜像。admin 上的 Velero CLI 与控制器同版本。 [制品锁与证据](../../modules/security-dr/artifacts/README.md)
- `storage02` RGW 两个隔离私有桶 `cnpl-13-dr-backup`（10 GiB）和 `cnpl-13-velero`（8 GiB）通过严格 CA 读写、列举、删除、分片上传终止测试。两个运行身份分别对对方及六个既有桶的 Head/List 均得到 403，共 28 次。两个桶均无自动生命周期过期规则，运行凭据仅在 admin 0600 文件及受控运行配置内。 [RGW 复验](../../modules/security-dr/rgw/README.md)
- 三控制面证书最短余量 363 天，三个 etcd 成员正常提交，API VIP 就绪。匿名 12 项敏感读取及服务端演习写入均为 403。撤销了未登记的 Rancher 引导管理员授权，两个派生绑定清理后五个预期的直接 `cluster-admin` 绑定保留，登记 `root` 重新验证登录及管理权限。第一次原始 DELETE 预览提前完成了已授权的撤权，交付预览已改为只读，回退声明已通过服务端创建预检。 [权限审计](../../modules/security-dr/audit/README.md)

两条备份链指向现有 Ceph RGW，**受单机资源限制与集群同 PVE/SSD 故障域**。S3 endpoint、bucket、credentials 及 CA 均通过独立目标配置管理。以后切换前保留旧目标，先在新目标完成读回、完整性复核与隔离恢复。

## Wave 2 安全护栏、备份和监控

- 三个 CEL 策略及六个 Binding 已在两个 Demo 命名空间和标记启用的业务命名空间生效。原有六个工作负载模板通过服务端 dry-run。镜像来源、摘要、资源请求、主机权限及额外容器负例均按预期拒绝，PSA 按原配置继续执行。11:30:34 AST 更新原 Gateway TLS Secret，约三秒后两个入口均返回新序列号 `1DC50B7201EFB39695B10EDFCF7AAFD1`。300.83 秒窗口中两个入口各 1,450 次请求全部 HTTP 200，11:35:30 的常规监控轮询及 Prometheus 已读回新序列号和新到期时间。 [安全护栏与换证](../../modules/security-dr/security/README.md)
- admin 端连续完成两份加密归档。11:32:44 AST 的严格 TLS 列表读回同时看到新旧对象，第二份通过远端 SHA-256、解密、Ed25519 验签和 16 项内容检查后，11:32:52 只剩新对象，旧对象 HEAD 返回 404。新包 507,439,334 B，耗时 99.73 秒。独立下载复验并将 etcd 快照实际恢复至隔离临时数据目录，耗时 8.15 秒，快照 revision `773214`，临时文件已清理。包含三组 PG 恢复索引、两组 MQ definitions、GitLab 和 Harbor 取证、DNS、内部 CA、15 台 PVE VM 配置、23 个 Helm release 的 56 个 revision 以及 10 个 Argo 对象。每天 02:30 AST 的系统定时器已启用。 [主机灾备](../../modules/security-dr/dr-backup/README.md)
- Velero 两轮实际备份均为 `Completed`。每份远端归档实查 128 个命名空间对象。11:31:56 AST 新一代通过 RGW 回读后，旧对象前缀清零，最新代保留 9 个对象。TTL 的 GC 控制器停用，清理只由已经验证归档内容的流程发起。实际隔离恢复为 `Completed`，两份 Rollout、两份 HPA、四个 Service 和三个 SPA ConfigMap 全部符合源数据，临时命名空间已清理。源 `baseline-prod` 使用 Rollout，Deployment 数为零。Velero 与清理器使用 restricted PSA 和既定节点集合，每日 03:00 AST 的 Schedule 已启用。 [Velero 运行与隔离恢复](../../modules/security-dr/velero/README.md)
- Prometheus release 从 revision 8 更新为 9。Alloy 回读两种备份的新鲜度、失败状态以及 admin 的体积和耗时。四条规则均健康且未触发，`promtool` 验证了故障、无样本和严格大于 26 小时的条件，`amtool` 路由测试四条均命中 `telegram-critical`。Stage 12 Telegram 累计失败计数为 0。 [监控](../../modules/security-dr/monitoring/README.md)

## Wave 3 维护与控制面

- `worker01` 于 11:38:09 AST cordon，11:38:41 完成标准 PDB eviction drain，11:38:42 提交 VM 重启，11:39:19 观察到新 Boot ID 和 Ready 后 uncordon。197.22 秒严格 HTTPS 观察窗口的 1,108 次请求均返回 HTTP 200 和版本 `v8`。两组 PDB 均观测到 `healthy=1, allowed=0`，Java 13 次、SPA 2 次，无健康副本跌至零。
- 重启后的 NPD 容器进入 Ready，但本机端口转发请求也超时。仅重建 `worker01` 的 NPD DaemonSet Pod 后，Prometheus 恢复 NPD 10/10。11:43:54 的复验显示基线 35 个采集任务的健康目标数均已恢复，随后 PostgreSQL、Redis、RabbitMQ 实测接口均为 HTTP 200 且返回 `pass`。主巡检在原采集等待窗口到期后退出，补验通过 `maintenance/worker01 --verify-recovery` 使用原始探测记录，无需重复重启。
- 第 10 步快照 105 项中 101 项逐字节相同，覆盖数据 CR、数据 Pod、40 对 PVC/PV 及现有控制器声明。三条只读 PG 隧道及 RabbitMQ Operator 在标准驱逐后重建了 4 个无状态 Pod，按原 Deployment 所有者验证一对一重建。完整快照哈希由 `b74eaa843d4ed1f2b068378011fff8e6a3ac3100bf4412de967c4bf1e0c5925c` 变为 `088bca1dd89cfb8f5eb03fec6b5627b37a2c360115e8345cda21e11e3cad519f`。Argo CD 保持仅管理两个 Demo 环境。
- 维护后，cp01/02/03 的 etcd mTLS 健康提交分别耗时约 8.12 / 7.61 / 9.32 ms。API VIP `172.22.92.100:6443` 的 `/readyz?verbose` 全项通过，三控制面直连 `/readyz` 均正常。 [升级与回退 SOP](../../UPGRADE.md)
- 复核时发现 cp01 的 API Server 抓取在维护前已掉为 2/3。实读 cp01 原始指标 17,937,201 B，超过 Stage 12 mTLS relay 的 16 MiB 过滤前上限。仅对 API Server 输入提高到 32 MiB，保留既有指标白名单和 16 MiB 输出上限，并只刷新 cp01 指标 relay。重新采集 API Server 3/3，35 个采集任务共 157 个目标均为 `up=1`。

## Wave 4 交接

`retire-baseline --dry-run` 在维护后重验。脚本仅读取现网、检查权限并校验拟生成配置。覆盖 7 个 Argo CD Application、2 个 Project、2 个 Demo 命名空间、5 条 HTTPRoute、网关监听器、DNS、3 个 GitLab 源码项目和 Stage 12 引用。脚本标明正式退场前应把 Velero 的范围切到接棒业务。两套 Demo 均为 Active，7 个应用均 Synced/Healthy，退场预检前后的数据控制权和完整快照一致。

| 阶段 | 最终交接状态 |
| --- | --- |
| 01 宿主机 | 15 台登记 VM 均运行。757.79 GiB thin pool 数据/元数据采样 24.45%/1.05%。SSD SMART 健康，重映射计数为 1。 [容量](../../RUNBOOK.md#容量与-s3-切换) |
| 02 私网与管理 | 已验收私网、L2TP/IPsec 管理入口以及 PVE TLS 与管控路径。 [管理入口](../../modules/host-network/README.md) |
| 03 Rocky 模板 | VMID `9000` 为独立关机模板，保留可重复克隆流程。 [模板](../03-rocky-template/2026-11-24.md) |
| 04 admin | 已交付管理 VM、SSH、Ansible、Helm 与 kubectl，作为本次全部现场验收的控制端。 [自举](../04-admin-bootstrap/2026-11-24.md) |
| 05 供给 | 15 台 VM 登记与启动一致。 [建机和物料](../../modules/vm-foundation/provisioning.md) |
| 06 基础服务 | BIND、NTP、CA、GitLab、Nexus、Harbor 与私有制品链已交接，基础服务恢复材料纳入日备。 [基础服务](../../modules/vm-foundation/services.md) |
| 07 集群底座 | 10 节点 Ready，API VIP 健康，Ceph `HEALTH_OK`，三 MON、三 OSD 与 88 干净 PG，共享 RGW/RBD `MAX AVAIL` 约 165.03 GiB。 [集群底座](../../modules/kubernetes/README.md) |
| 08 网关与外部存储 | Gateway、CephFS、RGW 按登记边界运行。已验收的 NFS / SMB 单元按既有按需配置停用。 [网关与文件服务](../../modules/gateway/bootstrap.md) |
| 09 面板与路由 | 独立域名、网关 TLS 及来源隔离已验收。 [入口](../../modules/gateway/README.md) |
| 10 数据服务 | PG、Redis、RabbitMQ 实测通过，数据资源和卷身份核对一致。 [数据](../10-storage-and-data/2026-11-26-10-stateful-data.md) |
| 11 交付 | 七个 Demo GitOps 应用健康，生产保持稳定版流量，发布及灰度回退有现场证据。 [交付](../11-delivery-platform/2026-11-26-11-delivery-canary.md) |
| 12 观测 | LGTM、Alloy、Watchdog 与 Telegram 路由运行，35 个任务 157 个采集目标均健康。 [观测](../12-observability/2026-11-26-12-observability.md) |
| 13 收官 | 安全护栏、两条先新后删的每日备份链、隔离恢复、节点维护和运维交接完成。 [Day-2 手册](../../RUNBOOK.md) |
