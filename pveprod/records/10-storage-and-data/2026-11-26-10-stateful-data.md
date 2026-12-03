# 第 10 阶段有状态数据服务 · 2026-11-26

[验收标准](../../modules/storage-data/README.md) · [VM 台账](../../inventory/vms.yaml) · [GitLab platform-data](https://gitlab.svc.internal.egon.top/root/platform-data)

## 集群与容量

通过 `ops@admin` 和 `/home/ops/.kube/pveprod-07-04.conf` 核对 `pveprod-07-04`。`kube-system` UID 为 `d0273516-a649-4372-8292-01e7b69f9b79`。10 台节点均为 `v1.35.10`、Ready，使用 Cilium `1.20.5`、Helm `4.3.2` 和 `ceph-rbd`。三台 storage 保留 storage `NoSchedule` 污点，并增加 `workload.egon.top/stateful=true`。

| 核验项 | 实测 |
| --- | --- |
| Ceph OSD | 240 GiB 裸容量增至 360 GiB。VM 1006–1008 的 `scsi1` 各从 80 GiB 原位扩到 120 GiB，各 BlueStore 设备 `128844824576` 字节，OSD ID 和 UUID 保持一致，离线 fsck 通过。CRUSH 权重均为 `0.1171875`。 |
| 扩容后状态 | `HEALTH_OK`，3 MON 有法定人数，3 OSD `up/in`，88 PG `active+clean`。`k8s-rbd` `MAX AVAIL` 113.95 GiB，单 OSD 的 85% nearfull 水位约 102 GiB。 |
| PVE thin pool | 757.79 GiB，数据 13.69%、元数据 0.69%、可用 654.04 GiB。虚拟卷账面分配 858.12 GiB，VG 尚有 16 GiB 未分配，thin pool 未配置自动扩容。宿主机可用内存 53.17 GiB，交换使用为零。 |
| 数据节点内存 | 扩容前 Node Allocatable 16.05–16.15 GiB，已有 requests 256 MiB。逐台维护期间 guest 使用峰值分别为 1.32、1.68、1.27 GiB。三台重启后 `vm.overcommit_memory=1`、THP 分配和整理均为 `never`，SELinux `Enforcing`，firewalld active，Ansible 重跑全部零变更。 |

逐台维护顺序为 `storage01`、`storage03`、`storage02`。首台从 OSD 停止到 Ceph 恢复健康用时 77 秒，CephFS 的 MDS 提升后降级状态清除。`storage03` 通过 guest 正常重启，从重启请求到健康恢复 35 秒。`storage02` 提前迁移 active MGR 和 MDS，RGW 严格 TLS 探测观察到 30 秒中断，恢复后 `business-files` 应用身份列表请求返回 200。

Ceph 的 nearfull 预算包含三副本 RBD、备份 bucket 配额和恢复卷。原始需求为数据 PVC 51 GiB、Redis 12 个 64 MiB nodeConf 卷、RGW 的 22 GiB PG 备份配额、10 GiB `business-files` 配额以及一个最多 6 GiB 的隔离恢复卷。`pg-test` 三个 PVC 各扩 1 GiB 后，常态水位预算剩约 9.25 GiB 逻辑容量，覆盖 CephFS、元数据、快照和其他消费者。

七组服务就绪后，共 27 个数据 Pod 与 39 个独立绑定的 `ceph-rbd` PVC，实际申请 54.75 GiB。三台 storage 各九个数据 Pod，运行容器与常驻 sidecar 的 requests 均为 1,300m / 5,504 MiB。包含 `pg-app` VM 切换的节点 kubelet 工作集采样峰值分别为 2.77、3.18、2.44 GiB。恢复后 Ceph 裸盘实用 7.66 GiB，RBD `MAX AVAIL` 约 111.34 GiB。thin pool 实测数据 16.08%、元数据 0.77%，宿主机可用内存约 43.62 GiB，交换使用为零。

## 制品、安全与交付声明

GitLab 私有项目 `root/platform-data` 匿名访问返回 404。初始锁定提交为 [`b8e658ff5eeb6af59c7fbd9fd4f5c8c25c043567`](https://gitlab.svc.internal.egon.top/root/platform-data/-/commit/b8e658ff5eeb6af59c7fbd9fd4f5c8c25c043567)。镜像使用 `linux/amd64` 的 Harbor manifest 摘要，三个 Helm OCI Chart 通过只读机器人按摘要拉回并复核包 SHA-256。

第 10 步数据服务的部署与恢复基线为最终提交 [`6115bf0e74ff9f5ac892fe2a1512a1b1b59d998c`](https://gitlab.svc.internal.egon.top/root/platform-data/-/commit/6115bf0e74ff9f5ac892fe2a1512a1b1b59d998c)。GitLab `main` 已回读核对，阶段临时写入凭据已撤销。`common`、七组数据目录和 RabbitMQ Operator 已分别以独立 field manager 通过服务端 apply dry-run。PG、Redis 与 RabbitMQ 数据 CR 已设置 Argo CD 删除保护，PVC 由 Operator 管理且 RBD StorageClass 为 Retain。第 11 步依据本记录接入现有数据服务。

五个命名空间已创建。`data-test` 和 `data-prod` 应用 PSA `restricted`、ResourceQuota、LimitRange 和双向默认拒绝。受限 Pod 的服务端准入通过，未满足 `restricted` 的 Pod 被拒绝。三个 Operator 命名空间使用 `restricted` 审计和告警。第 06 步内部 CA 签发 11 张叶证书，两个数据命名空间各持有一份 CA Secret。签发脚本经重跑复用有效证书，按需重新签发 Barman 客户端和 Redis 叶证书。轮换入口为 `platform-data/common/sync-tls`。

| 上层运行资源 | UID |
| --- | --- |
| `data-test` / `data-prod` | `3a7328ef-16c6-453c-99ce-1bd37252b0d4` / `f839f331-96a3-4734-924d-368797b75126` |
| CloudNativePG / Barman 控制器 | `135c0e9d-2f74-4756-9caf-31069f732299` / `847a872f-a6d3-436e-93ca-76c3943f13d1` |
| Redis / RabbitMQ Operator | `6c5b1542-c127-4163-90c8-8e872cd41ad6` / `3edbaa43-b47e-4008-ab81-7dc3a6821003` |

Cilium `1.20.5` 从 revision 2 滚动到 3，agent 每批最多一台。十个 agent、CoreDNS、Hubble Relay 和面板入口复验通过。PostgreSQL 到 RGW 的 egress 对远端只选择 `storage02:443`，同节点走 `host:443`。`storage01` 和 `storage03` 均无 TCP 443 监听。三台 storage 上获准的受限 Pod 均通过 RGW 主机名和内部 CA 验证，未授权 Pod 连接超时。RGW 宿主机规则保留原 admin/VPN 入口，仅追加实测 storage 源地址。

## RGW 备份目标

使用 `https://s3.svc.internal.egon.top`。三组分别采用 `s3://cnpl-10-pg-test/pg-test/`、`s3://cnpl-10-pg-platform/pg-platform/` 和 `s3://cnpl-10-pg-app/pg-app/`，配额 4、7、11 GiB。每组单独验证归档身份写入、恢复身份读取、恢复身份删除拒绝和跨 bucket 拒绝。对象端点校验引用 `internal-ca/ca.crt`。各组 Secret `<cluster>-backup-s3` 与 `<cluster>-restore-s3` 键为 `ACCESS_KEY_ID`、`ACCESS_SECRET_KEY`。

生产外部 S3 凭据未提供。本轮备份和恢复材料与运行中的 PVE、SSD、Ceph 同故障域。切换到异机时替换生产 `ObjectStore.spec.configuration` 的 `destinationPath`、`endpointURL`、`endpointCA` 和 `s3Credentials`，更新 RGW egress 及对端准入，保留源归档至外部备份与隔离 PITR 验收完成。恢复集群使用独立归档前缀及读写者切换流程。

## PostgreSQL

| 实例 | Cluster UID | 每实例卷 | PITR Backup ID | 隔离恢复 Cluster UID | 恢复用时 | 恢复点距保留写入 |
| --- | --- | --- | --- | --- | --- | --- |
| `data-test/pg-test` | `07ee9b10-8a0b-42db-aad3-e0e5602c353c` | 3 GiB | `20261126T050244` | `06b488bd-3404-4295-8cc2-27d7dbb075f2` | 74.537 秒 | 0.200579 秒 |
| `data-prod/pg-platform` | `58ac8cb1-4f1d-408c-a407-7d15c078254e` | 3 GiB | `20261126T050634` | `bba106b9-9f02-4cdf-a5de-1d8f4f52e7cf` | 68.297 秒 | 0.169534 秒 |
| `data-prod/pg-app` | `3749f47d-0ed4-4d07-99fc-e0892587ed18` | 5 GiB | `20261126T050848` | `eee0af2e-d089-4272-87eb-7f6e01e5de5a` | 68.344 秒 | 0.183693 秒 |

三组均为 PostgreSQL `18.7`、pgvector `0.8.7`，三个实例分布在 `storage01–03`。独立客户端逐组验证 `hostssl`、SCRAM、`verify-full`、运行账号读写、迁移账号 `SET ROLE`、运维只读、两台备库读回、`vector(3)` 和 HNSW `Index Scan`。明文连接、错误口令、错误 CA、错误主机名、错误数据库和越权操作均被拒绝。生产迁移与运维凭据在以 `PASSWORD` 完成初始化后已分别轮换，运行账号的口令尝试登录迁移或运维身份被拒绝。

Barman 双向 TLS 使用第 06 步内部 CA 签发的服务端证书及独立客户端签发 CA。修复了上游默认使用客户端叶证书作为信任锚时，Go TLS 客户端选不中证书的问题。CloudNativePG 成功调谐三组 sidecar。直接探测验证了服务端名称和 CA，无客户端证书与无关客户端证书均被拒绝。最后在同一客户端 CA 下重新签发叶证书，重启控制器。首次 Backup 创建遇到短暂的 webhook 端点连接拒绝，端点恢复后通过准入，备份 `20261126T055403` 完成。九个 PostgreSQL Pod 均早于换证时启动。

三组基础备份和连续 WAL 均通过实际 PITR。隔离恢复只读取对应组的 RGW 源，保留恢复点前一条写入，排除恢复点后一条写入，并在恢复副本执行 HNSW 查询。表中恢复用时为提交恢复资源到查询验证通过，末列为本次两次人工写入之间的恢复点间隔。三组隔离 CR、ObjectStore、PVC 及对应 PV 已按归属清理。

`pg-test` 的三块卷从 2 GiB 在线扩至 3 GiB，用时 33 秒，PVC、PV 和 Pod UID 保持。单备库 Pod 故障中客户端确认写入用时 0.299 秒，17.312 秒后该备库在原节点重新 Ready。恢复后两台备库均读到新写入和 HNSW 查询结果。

生产组用限定到实例的 Cilium 临时策略分别中断一条和两条流复制链路。`pg-app` 和 `pg-platform` 在单备失联时分别用 0.177 秒和 0.183 秒确认写入。双备失联时在 `pg_stat_activity` 实测 `SyncRep` 等待超过 5 秒。放开链路后提交分别在 0.665 秒和 0.464 秒返回，两条写入确认均可读，备库恢复到两条流复制。演练策略已清理。

真实 VM 演练中，`pg-app` 原主在 `storage01`，VM 停止于 05:21:49 UTC，启动于 05:23:23 UTC。按 `pg-app-rw` Service 连续写入的受限客户端于 05:21:31 首次重试，05:22:28 在新主 `pg-app-2` 恢复确认，客户端 RTO 57 秒。采样的 136 条已确认写入均读回。重试沿用同一业务键由 `ON CONFLICT` 保持幂等。主库在 VM 仍处于停止状态时已经切换。VM 回来后 PG 恢复 3/3，两台存活 MON 维持 Ceph 法定人数。

基础备份期间原 Barman sidecar cgroup 峰值达到 189.8 MiB。三组 requests 和 limits 提到 256 MiB。CloudNativePG 逐组滚动，九个 sidecar 的内核限额均核对为 256 MiB，Cluster、PVC 和 PV UID 保持。Operator 生成的 initdb、join 和物理恢复 Job 跟随数据卷在 storage 节点引导。Operator、Barman 控制器及独立接入探测 Job 调度到 infra 或 worker。

## RabbitMQ

`rabbitmq-test` UID `4768c069-e840-4343-b701-415433b98d44`，`rabbitmq-prod` UID `2b4e5283-77c3-4472-812a-7ed20b15f49b`。两组均运行三个 broker 和独立的 `ceph-rbd` PVC，Khepri 与 quorum 队列已启用，每组自己的 PDB 允许中断一副本。ClusterIP 暴露 `5671` AMQPS、`15671` HTTPS 管理、`15691` TLS 指标。Operator webhook 使用内部 CA，Operator 的 `8443` 指标证书通过校验，未认证请求返回 401。

版本化拓扑初始化重跑通过，两个 durable quorum 队列均有三个在线成员。每组完成持久消息 confirm、`mandatory` 退回、手动 ack、坏消息入 DLQ、原事件 ID 修复重放、重复事件去重验证及权限、错误口令、错误 CA 和错误主机名拒绝。生产管理员、发布、消费和重放身份在初始化后已换成四个独立口令。测试单 broker Pod 通过 PDB 重建用时 56 秒，PVC/PV 保持，确认过的持久消息成功读回。生产顺序滚动同样保留已确认消息。

生产主队列 leader 所在 `storage03` 于 05:42:29 UTC 停止，quorum 仍保留三个配置成员。05:43:03 观察到 `rabbitmq-prod-server-1` 成为 leader，两名成员在线。05:43:08 在 VM 仍停止时，独立 AMQPS 客户端读回并手动确认停机前的持久消息，以相同事件 ID 重放后再次确认。VM 停止至客户端验收通过 39 秒，已确认的本轮样本全部读回。

两组 definitions 已在可信 HTTPS 上导出到 PVE 故障域之外的管理 Mac，以 AES-256 加密保存至 `~/.local/state/cnpl/pveprod-10/definitions/`。各 3,787 字节明文经内存摘要检查，均含 4 个用户、2 个队列、5 条权限。测试 SHA-256 `a9bdd568808e87bf1d70dd1d087616865ff14dc33be050c6446337425f987851`，生产 SHA-256 `8a72963e878f9e8e5e58dc811f747546f61519646d154964eae60ed67f381fe0`。定义文件及解密材料保留在受控路径。

两份 definitions 分别导入隔离的三 broker 环境 `data-recovery-10/rabbitmq-recovery`（CR UID `6a41b9cf-7698-4590-bbf8-29b2076feb37`），核验各自 vhost、权限、两个三成员队列和 AMQPS 重放。自提交隔离环境起，测试验证用时 72 秒，生产验证用时 85 秒。隔离环境断开 DLX 目标时，源队列保留被拒绝的持久样本，后续发布收到 NACK。恢复原绑定和策略后，样本进入 DLQ，以原事件 ID 重放并手动确认。隔离 namespace 和其 3 个独立卷已按 UID 归属清理。

Definitions 恢复覆盖拓扑与身份。当前阶段没有真实 Java outbox，合成事件重放只覆盖本轮样本。PVE/SSD 整体失效时，未能通过已保留 outbox 或其他事件源重放的未消费消息仍有丢失风险。

## Redis

`redis:8.12.0-trixie` 官方镜像通过兼容门槛。`redis-test` 初始 UID `5d041ca6-aaf7-4836-b30d-9c5c8c466f37`，`redis-prod` UID `6b6fea48-fa64-4d2d-aab9-10dbaba7651b`。两组按 3 主 3 从部署，实际主节点分布到三台 VM，每个副本与主跨 VM。每个实例的 1 GiB 数据卷和 64 MiB nodeConf 卷独立绑定。

`GenerateConfigInInitContainer` 生成正式配置，RDB 实际后台保存、AOF、会话 TTL、跨槽 MOVED 重定向、严格主机名校验和 ACL 拒绝均验证通过。集群总线 `16379` 实测握手为 TLS 1.3。Operator CLI 的锁定脚本以集群专属 DNS 校验 Peer，Redis 数据节点也使用该身份校验集群内部连接。应用通过实际 headless Service 域名校验重定向节点。Operator v0.27.0 的 Go 调谐客户端按上游实现校验内部 CA 链。

`redis-test` 完成 3+3 → 4+4 → 3+3 的真实槽位迁移，恢复强制反亲和。配置滚动中六个 Redis node ID 与原有 12 个 PVC/PV 保持一致。生产初始化后轮换应用身份，六个 Pod 接受新应用凭据，拒绝旧应用凭据和以应用口令登录 `default`、`redis-ops`。

真实 VM 演练中 `storage03` 停止于 05:32:09 UTC，启动于 05:33:43 UTC。测试客户端从 05:31:50.858 首次重试到 05:32:12.030 重新核对全部槽位和读到三条已确认的跨槽缓存样本，实测 21.172 秒，无已确认样本丢失。`redis-test-follower-2` 在 `storage02` 接管故障分片，VM 仍停止时 16,384 个槽位均已可用。Redis Cluster 使用异步复制，样本结果仅覆盖本次写入。

VM 复归后两组用同步 `CLUSTER FAILOVER` 恢复每 VM 一主，使用版本化 Job 核对主从跨机。整组重建仅针对 `redis-test`。删除了原节点数据、nodeConf 及扩缩容保留的共 16 个专属 PVC/PV，按锁定声明取得新 Cluster UID `b8fc7ce9-a7f2-4b6c-aa8a-fadd75c80376` 和六个新 Redis node ID。原样本缓存未命中，模拟回源重填后读回通过，恢复到 3+3 和全部槽位用时 202.692 秒。

## 第 11 和第 12 步交接

| 实例 | 内网端点 | 登录权限和 Secret 引用 |
| --- | --- | --- |
| `pg-test` | `pg-test-{rw,ro}.data-test.svc.cluster.local:5432` | 库 `app`，schema `app_data`。`app_owner` 无登录，`app_migrate` 可切换到 owner 执行迁移，`app_runtime` 有表和序列所需读写，`app_ops` 只读并使用保留连接。Secret `pg-test-{runtime,migrate,ops}-auth` 的 `username`、`password`。 |
| `pg-platform` | `pg-platform-{rw,ro}.data-prod.svc.cluster.local:5432` | 同一角色模型，独立 `pg-platform-{runtime,migrate,ops}-auth`。 |
| `pg-app` | `pg-app-{rw,ro}.data-prod.svc.cluster.local:5432` | 同一角色模型，独立 `pg-app-{runtime,migrate,ops}-auth`。 |
| `redis-test`、`redis-prod` | `redis-test-leader.data-test.svc.cluster.local:6379`，`redis-prod-leader.data-prod.svc.cluster.local:6379` | `<cluster>-app-auth` 与 `<cluster>-ops-auth` 的 `username`、`password`。`redis-app` 仅可使用允许命令和 `cache:*`、`session:*`。`redis-ops` 管理拓扑和持久化。控制器 `<cluster>-operator-auth/password`，ACL `<cluster>-acl/user.acl`。 |
| `rabbitmq-test`、`rabbitmq-prod` | `rabbitmq-test.data-test.svc.cluster.local:5671`，`rabbitmq-prod.data-prod.svc.cluster.local:5671` | vhost 分别为 `app-test`、`app-prod`。`<cluster>-publisher` 发布至 `platform.events`，`<cluster>-consumer` 消费主队列，`<cluster>-replay` 消费 DLQ 并重放。各 Secret 键为 `username`、`password`。`<cluster>-default-user` 另含 `default_user.conf`，仅用于拓扑管理。 |

每组服务证书为 `<cluster>-server-tls`，使用 `tls.crt`、`tls.key`、`ca.crt`。调用方使用同环境的 `internal-ca/ca.crt`，Pod 标记 `access.platform-data.egon.top/<实例>: "true"`，命名空间标记 `workload.egon.top/environment`。完整客户端接入和 Java JDBC、Lettuce 或 Redisson、AMQP 连接池验收由第 11 步完成。

PG `pg-test/pg-platform/pg-app` 的 `max_connections` 分别为 50、75、100，运行账号上限分别为 38、62、86。每组迁移身份上限为 2，运维上限分别为 2、3、4，另有 3 个 superuser 保留连接。`pg-test` 同时持有 38 条运行账号连接，第 39 条被拒绝，拥有 `pg_use_reserved_connections` 的 `app_ops` 仍可登录。第 11 步按应用滚动峰值 Pod 数与每 Pod 连接池上限复核。

RabbitMQ 主队列、DLQ 的字节上限分别为 8 MiB、16 MiB，DLQ 保留 7 天。主队列投递次数上限 5，使用 at-least-once 死信和 `reject-publish`。阶段 12 监控 PostgreSQL 副本、WAL 归档及连接耗尽，Redis 槽位、角色、内存和驱逐，RabbitMQ `15691/TCP` quorum、积压和 DLQ，以及 Ceph nearfull 和 PVE thin pool 数据及元数据水位。

最后用两边各自获准的受限 Pod 复验。七个同环境端点均通过 TLS 1.3 严格校验并拒绝不受信 CA。`data-test` 访问生产的四个端点、`data-prod` 访问测试的三个端点均被拒绝。服务专属探测同时覆盖错误口令和越权命令或操作。
