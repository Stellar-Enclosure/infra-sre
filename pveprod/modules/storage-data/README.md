# 10 有状态数据服务：PostgreSQL-pgvector、Redis Cluster 与 RabbitMQ

[CSI](csi/README.md) · [外部 RGW 实现](rgw-s3.py) · [冷启动顺序](../../bootstrap/README.md)

[部署总览](../../README.md) · [上一步](../gateway/README.md) · [下一步](../delivery/README.md) · [数据选型](../../SELECTIONS.md#存储与数据)

[2026-11-26 实测交付记录](../../records/10-storage-and-data/2026-11-26-10-stateful-data.md)

本步在 Kubernetes 内交付三类有状态数据服务，每类只装一套 Operator，按环境和业务创建多组实例，后续新增实例时复制同一模板：

- **PostgreSQL 18 + pgvector**：由 CloudNativePG 管理。每组为 1 主 2 从并采用同步复制，所有组都启用 `vector` 扩展，供业务和 AI 检索接入。
- **Redis Cluster**：由 OT-Container-Kit redis-operator 管理。每组 3 主 3 从，承载缓存和会话，开启 RDB+AOF。数据丢失后可以重建。
- **RabbitMQ**：由 RabbitMQ Cluster Operator 管理。每组 3 个 broker，使用 quorum 队列。

全部数据 Pod 运行在 storage01–03 上，Operator 运行在 infra/worker 上。持久卷使用[第 07 步](../kubernetes/README.md)交付的 Ceph RBD StorageClass，对象备份使用[第 08 步](../gateway/bootstrap.md#082-交付集群外文件与对象服务)的 RGW 或独立 S3 目标，网络策略沿用[第 09 步](../gateway/README.md)的基线。Java 后端通过 Service DNS、TLS 和受限身份接入，SPA 不直接连接数据服务。

## 10.1 实例清单与版本锁

| 服务 | 实例（`CR` 名称） | 命名空间 | 拓扑 | 用途 |
| --- | --- | --- | --- | --- |
| PostgreSQL | `pg-test` | `data-test` | 1 主 2 从，pgvector | 测试与联调 |
| PostgreSQL | `pg-platform` | `data-prod` | 1 主 2 从，pgvector | 平台组件与内部工具 |
| PostgreSQL | `pg-app` | `data-prod` | 1 主 2 从，pgvector | 业务应用 |
| Redis Cluster | `redis-test` / `redis-prod` | `data-test` / `data-prod` | 各 3 主 3 从 | 缓存、会话 |
| RabbitMQ | `rabbitmq-test` / `rabbitmq-prod` | `data-test` / `data-prod` | 各 3 broker | 业务消息 |

Operator 分别安装在 `cnpg-system`、`redis-operator`、`rabbitmq-system`，各自 watch 全部命名空间。新增业务库时，复制 `data-prod/pg-app/` 模板，修改名称、容量和备份前缀，然后按 [10.2 的容量检查](#102-放置与容量)复验，不需要新增 Operator。

下表版本为 2026-11-25 从上游发布页核对的最新稳定版本。冻结前，在 Harbor 中同步镜像并锁定 `@sha256` 摘要，Git 只引用 Harbor 地址和摘要。上游在冻结前发布新补丁时，先更新本表再执行。

| 组件 | 版本 | 镜像 / 物料 | 说明 |
| --- | --- | --- | --- |
| CloudNativePG | `1.30.2`，Helm chart `cloudnative-pg 0.29.2` | `ghcr.io/cloudnative-pg/cloudnative-pg:1.30.2` | 支持 Kubernetes 1.35；集群实测版本为 `v1.35.10` |
| PostgreSQL | `18.7` | `ghcr.io/cloudnative-pg/postgresql:18.7-standard-trixie` | `standard` 镜像已包含 pgvector、pgaudit 和 pg-failover-slots，验收时用 `pg_available_extensions` 登记 `vector` 的实际版本 |
| pgvector | `0.8.7` | 可选 `ghcr.io/cloudnative-pg/pgvector:0.8.7-<构建时间>-18-trixie` | 需要独立升级 pgvector 时，改用 `minimal` 镜像，并通过 ImageVolume 挂载扩展镜像（containerd 2.4.2 满足要求），使用前单独验收 |
| Barman Cloud Plugin | `v0.16.0`，Helm chart `plugin-barman-cloud 0.9.0` | `ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0` | 要求 CloudNativePG 1.30 或更高版本 |
| Redis | `8.12.0` | `docker.io/library/redis:8.12.0-trixie` | 官方镜像，先在 `redis-test` 验证与 Operator 的兼容性，见 10.5 |
| OT redis-operator | `v0.27.0`，Helm chart `redis-operator 0.27.0` | `quay.io/opstree/redis-operator:v0.27.0` | 使用 `RedisCluster` CRD（`redis.redis.opstreelabs.in/v1beta2`） |
| RabbitMQ | `4.4.1` | `docker.io/library/rabbitmq:4.4.1-management` | 只使用 quorum 队列，classic 镜像队列在 4.x 已移除 |
| RabbitMQ Cluster Operator | `v2.23.3` | 官方 release 中的 `cluster-operator.yml` | 启动探针改为 HTTP 健康端点，要求 RabbitMQ 4.2.4 或更高版本 |

[CloudNativePG 发布](https://github.com/cloudnative-pg/cloudnative-pg/releases) · [PostgreSQL 镜像](https://github.com/cloudnative-pg/postgres-containers) · [扩展镜像](https://github.com/cloudnative-pg/postgres-extensions-containers) · [OT redis-operator](https://github.com/OT-CONTAINER-KIT/redis-operator/releases) · [RabbitMQ 发布](https://github.com/rabbitmq/rabbitmq-server/releases) · [Cluster Operator 发布](https://github.com/rabbitmq/cluster-operator/releases)

## 10.2 放置与容量

**放置规则。** 在 storage01–03 上增加标签 `workload.egon.top/stateful=true`。所有数据 CR 使用必需的 nodeAffinity 选中该标签，并容忍 07-04 登记的 storage 污点。同一组实例按 `kubernetes.io/hostname` 设置必需的 Pod 反亲和，使每台 storage 节点上恰好有一个 PostgreSQL 实例和一个 RabbitMQ broker。Redis 的 leader 和 follower 两个 StatefulSet 各自设置反亲和，每台节点各运行一个 leader 和一个 follower，并按 10.5 校验每个主节点的从节点不在同一台 VM 上。Operator、Barman 插件、初始化/拓扑 Job 和 exporter 不得调度到 storage。

每台 storage 节点承载 9 个数据 Pod：三组 PostgreSQL 各 1 个、两组 Redis 各 2 个、两组 RabbitMQ 各 1 个。下表为内存起步值，数据 Pod 设置 `requests.memory = limits.memory`，CPU 只设置 requests：

| 实例 | 每 Pod CPU / 内存 | 每 Pod PVC | 组合计 PVC | 关键参数 |
| --- | --- | --- | --- | --- |
| `pg-app` | 250m / 1 GiB | 5 GiB | 15 GiB | `shared_buffers=256MB`，`max_connections` 按 10.4 核算 |
| `pg-platform` | 200m / 768 MiB | 3 GiB | 9 GiB | `shared_buffers=192MB` |
| `pg-test` | 100m / 512 MiB | 2 GiB | 6 GiB | `shared_buffers=128MB` |
| `redis-prod` ×2 | 100m / 384 MiB | 1 GiB + nodes.conf 卷 | 6 GiB+ | `maxmemory 256mb` |
| `redis-test` ×2 | 50m / 192 MiB | 1 GiB + nodes.conf 卷 | 6 GiB+ | `maxmemory 128mb` |
| `rabbitmq-prod` | 200m / 768 MiB | 2 GiB | 6 GiB | `disk_free_limit.absolute = 512MB` |
| `rabbitmq-test` | 100m / 512 MiB | 1 GiB | 3 GiB | `disk_free_limit.absolute = 256MB` |
| **每台 storage 节点合计** | 约 1.15 核 / 约 4.6 GiB | — | 共约 51 GiB 逻辑容量 | — |

**容量检查。** storage 节点配置上限为 24 GiB（开启 PVE balloon 动态下限 16 GiB，Node Allocatable 约 16.15 GiB），已运行 OSD（`osd_memory_target=2 GiB`）、mon/mgr、MDS、文件网关、Podman、kubelet 和 Cilium。安装前逐台核算以下条件：

1. 用 Node Allocatable、已分配 requests 和 Ceph 恢复时的实测峰值计算余量。确认 4.6 GiB 数据 requests 放入后仍保留至少 10% 的内存余量，并覆盖 OSD 恢复和 MDS 接管。
2. 3 副本 RBD 的 51 GiB 逻辑容量约占 153 GiB 原始容量，接近扩容前 240 GiB OSD 总量的三分之二，且与 CephFS、RGW、Loki 和外部共享共用同一个池。RBD 精简配置只能推迟消耗，不能减少规划容量。核对 `ceph df` 的 `MAX AVAIL`、OSD nearfull 水位、PVE thin pool 数据/元数据水位，确认全部 PVC 用满后仍低于 nearfull。
3. 不满足时按以下顺序调整并复验，结果登记到容量记录：先把 `data-test` 的三组实例改为优先而非必需调度到 storage，允许其落到 infra/worker；再缩小测试 PVC；仍不足时扩大 OSD 虚拟盘（以 PVE thin pool 余量为前提）。15 台 VM 账面分配合计 186 GiB（已超分宿主机 125.51 GiB 物理内存，依赖 PVE balloon 保底 105 GiB 与 KSM 回收，按实际工作集控制水位），不能把继续扩大 storage VM 内存作为默认方案。

在 storage 节点由 Ansible 设置 `vm.overcommit_memory=1`，并关闭 THP，供 Redis 的 RDB/AOF fork 使用。修改前确认 Ceph 不受影响，修改后重启复验。[CloudNativePG 调度](https://cloudnative-pg.io/docs/1.30/scheduling/) · [CloudNativePG 存储](https://cloudnative-pg.io/docs/1.30/storage/) · [Redis 内存与 fork](https://redis.io/docs/latest/operate/oss_and_stack/management/admin/)

## 10.3 公共前置

1. **声明仓库。** 在 GitLab 中建立 `platform-data` 仓库，按以下结构存放已锁定版本的声明。Helm values 和清单引用 Harbor 中的镜像摘要，Secret 只保存名称和键名：

   ```text
   platform-data/
     operators/{cloudnative-pg,plugin-barman-cloud,redis-operator,rabbitmq-cluster-operator}/
     catalogs/postgresql-18-standard.yaml      # ClusterImageCatalog，所有 PG 组共用
     data-test/{pg-test,redis-test,rabbitmq-test}/
     data-prod/{pg-platform,pg-app,redis-prod,rabbitmq-prod}/
   ```

2. **命名空间与配额。** 为 `data-test` 和 `data-prod` 设置 ResourceQuota、LimitRange 和 PSA `restricted`（Operator 需要的例外单独登记）。为三类服务设置 PodDisruptionBudget：CloudNativePG 自带 PDB，Redis 为 leader 和 follower 分别设置 `maxUnavailable: 1`，RabbitMQ 设置 `maxUnavailable: 1`。
3. **TLS 与身份。** 由第 06 步内部 CA 签发每组服务的服务端证书，SAN 覆盖应用实际连接的 Service DNS（`<svc>.<ns>.svc` 和 `<svc>.<ns>.svc.cluster.local`），按计划轮换。本步创建的数据库角色、Redis ACL 用户和 RabbitMQ 用户，初始口令统一取管理端 `pveprod/.env` 中的 `PASSWORD`，经受控渠道写入 Secret，不进入 Git、命令历史或证据文件。
4. **网络策略。** 默认拒绝，只放行以下端口，同时允许测试命名空间之间的互访，禁止测试与生产之间互访：

   | 服务 | 业务端口 | 集群内部 / 管理端口 | 放行来源 |
   | --- | --- | --- | --- |
   | PostgreSQL | `5432/TCP`（仅 `hostssl`） | `8000/TCP` 实例状态，Barman 插件 gRPC | 获准的应用和迁移 Job；`cnpg-system` 中的控制器与插件 |
   | Redis | `6379/TCP`（TLS） | `16379/TCP` 集群总线 | 获准的应用；同组 Pod 之间；`redis-operator` |
   | RabbitMQ | `5671/TCP` AMQPS | `15671/TCP` 管理 API，`25672`、`4369/TCP` 节点间通信，`15691/TCP` 指标 | 获准的应用；拓扑 Job；同组 broker 之间；`rabbitmq-system` |

## 10.4 PostgreSQL + pgvector（CloudNativePG）

1. **Operator。** 用 Helm chart `cloudnative-pg 0.29.2` 安装到 `cnpg-system`，验证 CRD、webhook 和控制器均已就绪。再应用共用的 `ClusterImageCatalog`。所有 `Cluster` 通过 `imageCatalogRef`（`major: 18`）引用该目录，后续升级补丁版本时只改目录中的镜像摘要，再逐组滚动更新。
2. **Barman 插件。** 在 `cnpg-system` 中安装 `plugin-barman-cloud 0.9.0`。CNPG-I 通信要求双向 TLS：用内部 CA 预置 `barman-cloud-client-tls` 和 `barman-cloud-server-tls`，服务端 SAN 覆盖插件 Service 的校验名；chart 中关闭 `certificate.createClientCertificate`、`certificate.createServerCertificate` 和 `certificate.createIssuer`，由现有 CA 流程负责签发和轮换。渲染时检查 Secret 名称、Service 注解和依赖的资源类型，安装后验收 mTLS 握手和证书轮换。[CNPG-I mTLS](https://cloudnative-pg.io/docs/1.30/cnpg_i/#configuring-tls-certificates) · [Barman Cloud Plugin](https://cloudnative-pg.io/plugin-barman-cloud/docs/intro/)
3. **集群。** 每组依次创建 `ObjectStore`、`Cluster`、`Database` 和 `ScheduledBackup`。`pg-app` 的示例如下，另两组只改名称、资源、容量和备份目标；字段以 1.30.2 CRD 为准，渲染后用 `kubectl explain` 核对：

   ```yaml
   apiVersion: postgresql.cnpg.io/v1
   kind: Cluster
   metadata: {name: pg-app, namespace: data-prod}
   spec:
     instances: 3
     imageCatalogRef: {apiGroup: postgresql.cnpg.io, kind: ClusterImageCatalog, name: postgresql-18-standard, major: 18}
     storage: {storageClass: <07 步 RBD StorageClass>, size: 5Gi}
     resources: {requests: {cpu: 250m, memory: 1Gi}, limits: {memory: 1Gi}}
     affinity:
       enablePodAntiAffinity: true
       podAntiAffinityType: required
       topologyKey: kubernetes.io/hostname
       nodeSelector: {workload.egon.top/stateful: "true"}
       tolerations: [{key: <07-04 storage 污点>, operator: Exists, effect: NoSchedule}]
     postgresql:
       synchronous: {method: any, number: 1, dataDurability: required}
       parameters: {shared_buffers: 256MB, max_connections: "100"}
     certificates: {serverTLSSecret: pg-app-server-tls, serverCASecret: internal-ca}
     plugins:
       - name: barman-cloud.cloudnative-pg.io
         isWALArchiver: true
         parameters: {barmanObjectName: pg-app-backup}
   ---
   apiVersion: postgresql.cnpg.io/v1
   kind: Database
   metadata: {name: pg-app-app, namespace: data-prod}
   spec:
     cluster: {name: pg-app}
     name: app
     owner: app_owner
     extensions: [{name: vector, ensure: present}]
   ```

4. **同步复制。** 每次提交须等待任一备库确认 WAL（`method: any`，`number: 1`，`dataDurability: required`）。分别记录单个备库失联时的写入行为，以及两个备库都不可用时写入等待和恢复的过程。`pg-test` 可以改为 `dataDurability: preferred`，但需在验收记录中注明。[同步复制](https://cloudnative-pg.io/docs/1.30/replication/)
5. **pgvector。** 每个业务库都用 `Database.spec.extensions` 声明 `vector`，不在迁移脚本中手工执行 `CREATE EXTENSION`。验收在三组上分别执行建表、`vector(n)` 列写入，以及 HNSW 索引的创建和查询，并在备库上读到同样的结果。HNSW 索引构建会占用大量 `maintenance_work_mem`，在当前内存预算下，大表建索引放在受控窗口中，以会话级参数执行，并记录耗时和内存峰值。[pgvector](https://github.com/pgvector/pgvector) · [CNPG 声明式数据库与扩展](https://cloudnative-pg.io/docs/1.30/declarative_database_management/)

**角色与接入。**

- 按环境建立独立的数据库和 schema。对象属主使用 `NOLOGIN` 角色；初始化和迁移 Job 使用专用登录角色，执行 DDL 时切换到获准的属主。Java 运行账号只获得所需 schema、表和序列的权限，并通过默认授权覆盖迁移新建的对象。分别交付属主、迁移、运行和紧急运维的权限边界，验收运行账号的越权拒绝。[CNPG 角色管理](https://cloudnative-pg.io/docs/1.30/declarative_role_management/)
- 写入连接 `<cluster>-rw.<ns>.svc.cluster.local:5432`；只读报表和向量检索可以连接 `<cluster>-ro`，需接受复制延迟。配置 `hostssl` 和拒绝明文的规则，认证使用 SCRAM，pgJDBC 设置 `sslmode=verify-full` 并配置受信 CA。测试主库切换后连接池的重连和事务结果，记录中断时长以及提交结果不确定时的处理方式。[CNPG Service](https://cloudnative-pg.io/docs/1.30/service_management/) · [pgJDBC TLS](https://jdbc.postgresql.org/documentation/ssl/)
- 连接预算：单个工作负载按 `滚动更新时最大 Pod 数 × 每 Pod 连接池上限` 计算，多个工作负载相加，再加上迁移、监控、运维、应急和容灾重连所需的连接数，据此核对 `max_connections` 和实例内存。连接池需配置获取超时和退避，并验证连接打满时仍能通过保留通道维护。

## 10.5 Redis Cluster（OT redis-operator）

1. **Operator 与镜像兼容门槛。** 用 Helm chart `redis-operator 0.27.0` 安装到 `redis-operator`。该 Operator 默认使用 `quay.io/opstree/redis`，其中带有生成配置的入口脚本。改用官方镜像 `redis:8.12.0-trixie` 前，先在 `redis-test` 中按 v0.27.0 文档启用在 init 容器中生成配置的方式（例如 `GenerateConfigInInitContainer` 特性开关），验收以下项目：集群创建、TLS、ACL、持久化、Pod 重建后保留 node ID，以及扩缩容。若官方镜像无法通过，保留失败证据并停止，交由用户决定改用 Operator 自带镜像还是更换方案，不得自行替换。
2. **集群声明。** 每组创建一个 `RedisCluster`：`clusterSize: 3`，leader 和 follower 各 3 个；`persistenceEnabled: true`；数据卷和 `nodeConfVolume` 都使用 RBD，后者保证 Pod 重建后 node ID 和槽位关系不变。`redisLeader` 和 `redisFollower` 分别配置 nodeAffinity、容忍、反亲和与 PDB。`TLS.secret` 引用服务端证书，并为集群总线启用 TLS；`acl.secret` 定义应用用户和运维用户，禁用或限制 `default` 用户。`clusterVersion` 等字段按 v0.27.0 CRD 实际允许的值设置。
3. **配置。** 通过 `redisConfig.additionalRedisConfig` 下发：`appendonly yes`、`appendfsync everysec`、保留 RDB `save` 规则；`maxmemory` 约为容器内存上限的 65%，为 AOF 重写和 fork 留出空间；`maxmemory-policy` 由业务确认，纯缓存使用 `allkeys-lru`，同时承载会话时使用 `volatile-lru`，并要求会话键设置 TTL。
4. **主从分布校验。** 就绪后执行 `CLUSTER NODES`，并把 Pod IP 映射到节点，确认每个主节点的从节点位于另一台 storage VM。如有同机主从，用版本化的受控 Job 执行 `CLUSTER REPLICATE` 调整，调整后复验。故障演练时停掉一台 storage VM，确认剩余主节点完成选举，16384 个槽位全部可用。

**接入。** Java 使用 Lettuce 或 Redisson 的 Cluster 模式，以 `<name>-leader.<ns>.svc.cluster.local:6379` 作为种子地址，启用 TLS 和 ACL 用户，并开启自适应与周期性拓扑刷新。需要多键操作的键使用 hash tag 放入同一槽位。Redis Cluster 通过 Pod IP 宣告节点，证书主机名校验需用实际客户端验证：Operator 支持 `cluster-announce-hostname` 时，使用 headless Service 域名和通配 SAN；不支持时，登记采用 CA 链校验（不校验主机名）这一限制。Redis 只承载可重建的数据，应用必须能在缓存清空后回源，会话丢失时只要求重新登录。[Redis Cluster 规范](https://redis.io/docs/latest/operate/oss_and_stack/reference/cluster-spec/) · [Redis 持久化](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/) · [OT redis-operator 文档](https://redis-operator.opstree.dev/)

## 10.6 RabbitMQ（Cluster Operator）

1. **Operator。** 应用 v2.23.3 release 中的 `cluster-operator.yml`，镜像改为 Harbor 中的摘要，确认 CRD 和控制器已就绪。
2. **集群。** 每组创建一个 `RabbitmqCluster`：`replicas: 3`，镜像为 `rabbitmq:4.4.1-management`，Service 类型显式为 `ClusterIP`；`persistence` 使用 RBD StorageClass；按 10.2 设置资源；`affinity` 和 `tolerations` 与 PostgreSQL 一致。`tls.secretName` 引用服务端证书，并设置 `disableNonTLSListeners: true`。`additionalConfig` 设置 `disk_free_limit.absolute`、`default_queue_type = quorum`，内存高水位按容器上限计算。部署前阅读 4.4 发行说明，确认元数据存储和特性开关的默认值。[Cluster Operator 配置](https://www.rabbitmq.com/kubernetes/operator/using-operator)
3. **拓扑。** broker 就绪后，由受控的初始化 Job 读取 Git 中版本化的拓扑声明，经 `15671` TLS 管理 API 幂等配置 vhost、用户、权限、exchange、队列、binding 和策略，再校验实际拓扑。测试和生产使用同一个 Job 入口和各自的参数文件。日常变更也走这个入口，证书和账号通过 Secret 引用注入。[RabbitMQ 管理 API](https://www.rabbitmq.com/docs/http-api-reference)

**接入与消息语义。**

- Java 通过 `5671/TCP` 的 AMQPS 连接实际的 `ClusterIP` Service DNS，校验 CA 和主机名。按环境和应用划分 vhost；拓扑管理身份保留 configure 权限，生产者和消费者分别使用独立的 Secret，只获得 vhost 内发布或消费所需的 `configure`、`write`、`read` 正则权限。[TLS](https://www.rabbitmq.com/kubernetes/operator/using-operator#tls) · [访问控制](https://www.rabbitmq.com/docs/access-control)
- 使用 durable exchange 和三成员 durable quorum 队列，并逐队列核对成员数。发布持久消息，启用 publisher confirms 和 `mandatory` 返回处理，处理 nack、不可路由和确认超时；重试时保留同一业务事件 ID。消费者在业务事务提交后手动 ack，以业务事件 ID 实现幂等，并控制 prefetch 和并发。[Quorum queues](https://www.rabbitmq.com/docs/quorum-queues) · [确认机制](https://www.rabbitmq.com/docs/confirms)
- 用策略配置有上限的重试、投递次数上限和 DLX/DLQ，登记队列长度或字节上限、DLQ 保留期和告警。需要可靠转送的 DLQ 使用 `at-least-once` dead lettering，配合 `overflow: reject-publish` 和可路由的 DLX。受控重放沿用原业务事件 ID；验证坏消息进入 DLQ、目标不可用时的积压与背压，以及修复后的重放和重复处理。[死信策略](https://www.rabbitmq.com/docs/quorum-queues#dead-lettering)

## 10.7 GitOps 交接

本步由 admin 从 `platform-data` 的锁定提交执行 `helm` 和 `kubectl apply`，并登记提交、资源 UID 和验收结果。各 Operator 持续调谐 StatefulSet、Pod、Service 和 PVC，RabbitMQ 拓扑由受控 Job 负责。第 11 步应用使用本阶段已交付的端点、TLS、网络标签和受限账号。

## 10.8 备份与恢复

| 实例 | 备份材料 | 恢复检查 |
| --- | --- | --- |
| `pg-app`、`pg-platform` | Barman 定期物理基础备份加连续 WAL 归档，各组使用独立的对象前缀和保留策略，存放在当前 PVE、SSD 和 Ceph 故障域之外的 S3 目标。恢复身份和解密材料单独保管，备份和恢复分开授权。 | 从独立位置取回备份，在当前 PVE 之外的隔离环境中引导新的 `Cluster`，恢复到一次已记录业务写入之前的时间点（PITR）。核对 WAL 连续性、恢复时间点、行数或业务校验值以及向量索引查询，测量 RPO/RTO。恢复出的集群使用新的归档前缀，切换前先隔离旧的写入者。[Barman 备份与恢复](https://cloudnative-pg.io/plugin-barman-cloud/docs/usage/) |
| `pg-test` | 备份到第 08 步 RGW 的独立 bucket，保留 7 天，与生产集群共用同一故障域。 | 在 `data-test` 中恢复为新集群，验证流程即可。 |
| `redis-test`、`redis-prod` | 不做异机备份。RDB/AOF 只用于 Pod 或 VM 重启后加速恢复；Git 保存 CR、配置和 ACL 引用。 | 演练删除整组及 PVC 后按声明重建，确认应用回源、会话重新登录和缓存预热正常，记录重建耗时。 |
| `rabbitmq-test`、`rabbitmq-prod` | 版本化的拓扑声明，加上异机保存的 definitions 导出（其中账号哈希和恢复凭据按敏感材料保护）。definitions 只覆盖拓扑。整机故障后需要重放的业务事件，由 Java 在 PostgreSQL 事务中写入 outbox，按恢复窗口保留，并随 `pg-app` 一起异机备份。 | 在隔离 broker 中导入 definitions，校验拓扑和权限；从恢复出的 outbox 重投约定可重放的消息，核对事件覆盖窗口、积压、重复消费和业务结果。应用尚未实现 outbox 时，登记该缺口和实际的消息损失边界。[RabbitMQ 备份](https://www.rabbitmq.com/docs/backup) · [Definitions](https://www.rabbitmq.com/docs/definitions) |

独立备份和恢复位置按实际可用的目标登记。第 07 步的 CSI 快照和第 08 步的 RGW 只用于本地恢复。演练前先核对异机材料、容量和权限；失败时保留源数据和失败证据，只清理本次隔离恢复产生的对象。应用镜像回退前，同时检查 schema、向量维度和消息格式的向后兼容性。

## 验收与交接

| 检查 | 需要留存的证据 |
| --- | --- |
| 正常路径 | 7 组实例全部就绪。每组 PostgreSQL 和 RabbitMQ 分布在三台 storage VM 上；Redis 每台各有一个 leader 和一个 follower，且主从不同机。PVC 独立绑定，通过扩容和重读验证。获准客户端完成 TLS 连接、事务写入与重读、pgvector HNSW 查询、Redis 跨槽读写、持久消息确认和手动 ack。记录每台 storage 节点的 requests、实测峰值以及 Ceph 水位。 |
| 失败路径 | 分别演练 PostgreSQL 主库 Pod 或所在 VM 中断、Redis 主节点 Pod 或所在 VM 中断、RabbitMQ 单 broker 或所在 VM 中断，记录实际切换过程、已确认的数据和消息、受影响的写入、客户端重连和恢复健康的时间。复验以下情况会被拒绝或隔离：凭据或 CA 错误、越权访问、测试访问生产、坏消息。 |
| 数据恢复 | 生产 PostgreSQL 异机 PITR、Redis 整组重建、RabbitMQ 拓扑恢复和约定的消息重放均通过，实测 RPO/RTO 符合约定。记录恢复所用提交、旧写入者的隔离顺序和兼容性限制。 |

向[第 11 步](../delivery/README.md)交付每个实例的以下信息：Service DNS 和端口、数据库/schema、Redis ACL 用户、vhost、运行账号和迁移账号的权限、Secret 名称和键名、CA 来源与轮换方式、连接池和消息积压预算、声明提交以及备份恢复证据。第 11 步用实际 Java 客户端复验接入、拒绝路径和发布回退。第 12 步接收以下检查项：PostgreSQL 副本健康、WAL 归档和连接耗尽；Redis 槽位覆盖、主从状态、内存和驱逐；RabbitMQ quorum 状态、积压和 DLQ；存储水位。
