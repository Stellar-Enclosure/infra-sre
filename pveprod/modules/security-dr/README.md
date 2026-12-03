# 13 安全、升级与恢复交接

[整体工作](../../README.md) · [执行计划](../../records/13-security-and-recovery/PLAN.md) · [现场记录](../../records/13-security-and-recovery/2026-11-26-13-security-and-recovery.md) · [Day-2 速查](../../RUNBOOK.md) · [升级 SOP](../../UPGRADE.md) · [上一步](../observability/README.md)

本轮使用原生 CEL 实施业务准入、演练线上叶证书轮换，并分别运行 Velero 声明备份与 admin 加密归档。两个每日归档链均在远端校验通过后清理旧代。维护演练使用 `baseline-prod`，实际退场留待业务接棒。Serverless、多集群和高级计算按业务需求启用。 [CEL 与 TLS](security/README.md) · [Velero](velero/README.md) · [admin 灾备](dr-backup/README.md) · [安全架构](README.md) · [依赖与控制权](../../bootstrap/README.md)

## 前置条件

- 已完成组件的配置、物料摘要、数据备份、秘密引用和运行证据可从集群外取得。本轮使用现有 Ceph RGW 模拟异机，受单机资源限制与集群同 PVE/SSD 故障域。真正物理异机恢复走 [外部 S3 切换指引](../../RUNBOOK.md#容量与-s3-切换)。
- 每项实验登记实际对象、资源预算、故障影响、观察指标、中止条件和恢复步骤，先验证恢复材料可读取。
- 第二集群、嵌套虚拟化、GPU、驱动及其他设备按现场条件检查，按专题记录缺失条件与阻塞原因。运行时安全与扩缩容按[选型清单](../../SELECTIONS.md#安全弹性与扩展)确认。

## 生产交付与按需扩展

| 专题 | 依赖和本步工作 | 验收要求 |
| --- | --- | --- |
| 安全与弹性 | 验收 RBAC/ServiceAccount、PSA、证书/密钥轮换和基本扩缩容。按选型启用 Kyverno、身份平台与运行时检测，故障演练按本次目标制定。 | 允许与拒绝请求、异常告警、轮换、扩缩容和故障中止均有证据，恢复账号可独立使用。 |
| 按需 Serverless/事件 | 存在请求型扩缩、DAG 或事件触发需求后，分别选择 Knative、Dapr 或 Argo Workflows/Events 的实际需要部分，复用选定消息服务。 | 事件投递、重放、幂等、失败重试和基于真实负载的扩缩容通过。 |
| 按需多集群 | 先登记第二集群的 VM、地址、Pod/Service CIDR、入口和剩余容量，通过 PVE Web/qm 创建 VM，由 Ansible 配置主机，kubeadm 创建集群，再按需要建设 Cluster Mesh、Argo CD ApplicationSet 与观测接入。 | 集群创建、隔离、同步、流量切换及恢复通过，管理对象和状态归属明确。 |
| 按需高级计算 | 按专题核验 KVM/嵌套虚拟化、设备直通、GPU 型号/显存/驱动和可用容量，再接入 KubeVirt、Kueue、DRA、Kubeflow、KServe、GPU Operator、vLLM、llm-d。 | 分别记录资源申请、调度、实际工作负载、失败与清理结果，以及硬件条件。 |
| 升级与容灾 | 按兼容矩阵开展相邻 kubeadm 次版本升级，验证 etcd/Ceph 恢复、Velero 数据搬运和数据库原生备份，完成一次完整重建。 | 请求和数据校验通过，记录备份时间点、恢复耗时、数据丢失范围与实测 RPO/RTO。 |

第二集群按既定 PVE Web/qm、Ansible 和 kubeadm 管理流程建设，作为独立扩展任务验证创建、维护和恢复。主集群与第二集群分别保存配置和身份记录。

## Helm 与管理组件的升级和恢复

- 在集群外保留原生 Helm release 的名称、namespace、revision、Chart 包及摘要、values 提交、渲染声明和所用镜像摘要。另保存 Argo CD 引导材料、生产 Application 声明和仓库认证引用。含 Secret 的 release 备份与凭据材料加密保存，恢复前验证读取权限及私有仓库拉取。
- 升级前核对 Kubernetes、Chart、控制器、webhook 和 CRD 的兼容性，登记现存实例与 `storedVersions`。按选定 Chart 的上游说明运行 CRD 升级和必要转换，再验收控制器和实际 CR。原生 Helm release 记录待回退的 revision，Argo CD 应用使用已验收的 Git 提交。另行记录 CRD、持久卷和服务数据的恢复方式，按已演练的兼容边界回退。[Helm CRD 生命周期](https://helm.sh/docs/chart_best_practices/custom_resource_definitions/)
- Headlamp 通过 Chart、授权声明和内部入口重建，恢复后复验登录、只读权限及资源视图。Rancher 学习环境如需保留状态，按所选 Rancher 版本安装对应的 `rancher-backup` Chart，备份管理面资源到独立目标，单独保管解密材料和需要恢复的凭据。Rancher 升级前后分别备份，恢复使用与备份匹配的 Rancher 版本和兼容的 Kubernetes API。恢复 `rancher.egon.top` 的 DNS、对应证书和根路径路由，核对 Helm `hostname=rancher.egon.top`、Rancher `server-url=https://rancher.egon.top`，验证浏览器登录与 agent WebSocket 回连。Rancher 备份覆盖其本地管理面资源，etcd、业务卷和应用数据沿用各自恢复路径。[Rancher 备份](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/backup-restore-and-disaster-recovery/back-up-rancher) · [Rancher 备份恢复边界](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/backup-restore-and-disaster-recovery/back-up-restore-usage-guide)

## 完整恢复顺序

1. 从独立管理入口核对故障范围，隔离旧写入者，取得受控恢复账号、配置、校验过的物料、备份和解密材料。
2. 恢复 PVE/VM 与管理网络，再恢复 DNS、时间、CA 信任、源码和必要仓库，使集群外执行器可以工作。
3. 恢复 cephadm Ceph 的 MON/OSD/MGR 与池，恢复 CephFS/MDS 和文件数据，再恢复 NFS-Ganesha、Samba 及 RGW。核对 CephX、UID/GID、ACL/xattr、Samba SID/用户数据库、NFS exports、S3 用户/策略/对象以及域名/TLS。先用集群外客户端验证授权读写、越权拒绝与数据校验。
4. Ceph 健康后按选定路线恢复 Kubernetes。恢复原 etcd 时先核对已有 release、CRD、PV 和控制器状态，再恢复写入。新集群先引导 Cilium、CSI、网关及 Argo CD，按健康门槛依次恢复控制器、上层 CR 和业务数据，逐项核对身份、PV 和存储后端关联。数据一致性、消息/对象/文件校验和应用请求通过后，恢复观测与业务流量。Rancher 学习环境按其备份恢复流程另行恢复和验收，生产恢复通过 admin 与 Argo CD 独立完成。[Rancher 迁移恢复流程](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/backup-restore-and-disaster-recovery/migrate-rancher-to-new-cluster)
5. 恢复已登记域名的 DNS、TLS、网关路由及访问授权。复验 Rancher 根路径登录和 agent 回连，并按速查表对各内网管理子域名、业务路由及观测采集端点验证登录、静态资源、写入、查询与越权拒绝。以多个 Ready 后端复验连续请求及单副本退出后的流量，PostgreSQL 与 AMQPS 客户端通过各自 Service 端点复验。 [入口速查](../../RUNBOOK.md#入口速查) · [第 09 步入口规则](../gateway/README.md)
6. 记录恢复时间线、备份覆盖范围、实际 RPO/RTO、残留资源和改进项，重新验证备份链及应急凭据。

## 业务发布与数据恢复

- Java/SPA 的 Git 回退以 schema、API 和消息格式兼容为前提，已执行 DDL 与已消费消息单独处理。记录应用、schema、消息拓扑的版本关系和可恢复时间点，执行前隔离旧写入者及消费者。
- PostgreSQL 依据第 10 步已验证的基础备份/WAL 链在隔离集群恢复，校验事务和业务数据后再切换写入口。备份对象位于当前 PVE/Ceph 故障域之外，恢复验证涵盖 CA、业务角色和 Secret。
- RabbitMQ 的 definitions 备份用于恢复拓扑和配置，不包含排队消息。按已登记的消息保护、业务重放源、confirm/ack 和幂等规则恢复，先恢复 broker/拓扑/身份，再启动消费者和生产者，验证重投递与死信处置。[RabbitMQ 备份边界](https://www.rabbitmq.com/docs/backup)
- 从 `https://k8s.egon.top/<app>/` 登录 SPA，经 `/<app>/api` 完成 Java API、PostgreSQL 读写、RabbitMQ 发布/消费及结果查询，记录停写、数据/消息损失范围、实测 RPO/RTO 和重新开放业务的时间点。

## 最终交接

外部文件服务恢复包覆盖实际文件及权限/扩展属性、共享配置、Samba 身份映射与账户数据库、Ceph/RGW 受限身份、对象和所需历史版本、VPN/DNS/TLS，以及 Ansible/cephadm 声明。备份加密后复制到当前 PVE/SSD 之外，单独保管解密材料。Ceph 三副本、本地快照和同 Ceph 的备份桶分别记录用途，整机恢复必须验证异机副本。

分别演练 MDS 切换、单文件网关进程重启、storage VM 故障和整台 PVE 恢复。首期 NFS、SMB、RGW 各一个固定端点，记录各自服务中断及恢复耗时；RGW 故障同时影响 Loki。恢复后验证文件内容、所有者、ACL/xattr、SMB 权限、NFS 锁/重连和 S3 操作，文件/对象服务与 Kubernetes PVC 分别给出实测 RPO/RTO。

交付实际拓扑、版本和物料锁、配置/状态的归属、秘密取得方法、日常巡检、升级与恢复规程、容量报告及各步骤运行记录。单 VM、单 OSD、单节点和整台 PVE 宿主机故障分别记录测试范围。现有单宿主机停机会影响其全部 15 台 VM，物理故障恢复结论需由该范围的实际演练支撑。

已启用能力依据请求、数据、故障和恢复证据交接，按需扩展记录其业务触发条件，随后回到 [整体工作](../../README.md) 汇总交接状态。
