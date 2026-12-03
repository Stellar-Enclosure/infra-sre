# Java 与 SPA 应用接入清单

[第 11 步部署流程](README.md) · [PostgreSQL、Redis 与 RabbitMQ](../storage-data/README.md)

按一个业务应用填写一份，服务较多时逐项复制服务行。此表用于后续生成真实 CI、镜像和 GitOps 声明，待填写内容不代表已配置或已验证。仅登记 Secret 名称、key 和取得方式，密钥明文保留在受控渠道。

## 代码与构建

| 对象 | 需要登记 | 实际值 |
| --- | --- | --- |
| 应用 | 名称、负责人、生产入口、首期用户与负载范围 | 待填写 |
| Java 仓库/服务 | GitLab 路径、模块、JDK/框架版本、构建 wrapper、测试/打包命令、制品路径、启动参数 | 待填写 |
| SPA 仓库 | GitLab 路径、框架、Node/包管理器版本、锁文件、检查/测试/构建命令、输出目录与 base path | 待填写 |
| Nexus | Maven/npm 等仓库名称、下载/发布身份引用、私有依赖及初始化物料 | 待填写 |
| Harbor | Java/SPA 项目与镜像名、基础镜像摘要、推送/拉取身份引用、保留策略 | 待填写 |
| 应用 Helm Chart | 源码路径、Chart 名与版本、Harbor OCI 路径与 Digest、依赖锁文件、发布身份引用及回退版本 | 待填写 |

## 运行与接入

| 对象 | 需要登记 | 实际值 |
| --- | --- | --- |
| 环境 | namespace、GitOps 路径与环境 values、Argo Application/AppProject、发布与回退负责人 | 待填写 |
| Java 容器 | 端口、startup/readiness/liveness、优雅退出、CPU/内存、JVM 预算、临时目录、初始副本与调度范围 | 待填写 |
| SPA 入口 | `https://<app>.k8s.internal.egon.top/` 的独立 hostname、Gateway/TLS 引用、前端和资源 base、同源 `/api` 后端、公开运行配置与缓存规则 | 待填写 |
| 登录和外部依赖 | 实际身份服务、回调/退出 URL、Cookie/CORS、邮件或第三方 API 及允许的出站目标 | 待填写 |
| 文件 | 使用的 RGW bucket / CephFS 子卷或 PVC、权限、配额、生命周期、上传限制、备份 | 待填写 |
| 配置与 Secret | 业务配置项、Secret 名/key、CA 挂载、来源、轮换和重启方式 | 待填写 |

## Baseline Java 的环境变量示例

`BASELINE_BANNER` 是一个公开的业务配置。它的值放在 `root/baseline-gitops` 的 `main` 分支，各环境修改自己的 Java values 文件。在已有 JSON 对象里增加 `banner` 字段，保留镜像摘要、数据实例和其他现有字段。

| 环境 | GitOps 文件 | 加入的字段 |
| --- | --- | --- |
| `test` | [`values/test/java.json`](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/blob/main/values/test/java.json) | `"banner": "Baseline Java test"` |
| `prod` | [`values/prod/java.json`](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/blob/main/values/prod/java.json) | `"banner": "Baseline Java prod"` |

1. [Java Chart](baseline-java/chart/baseline-java/templates/deployment.yaml) 将 Helm 的 `banner` 渲染成 Pod 的 `BASELINE_BANNER`。`test` 的 Deployment 与 `prod` 的 Rollout 使用同一个 Pod 模板。
2. [`application.yml`](baseline-java/src/main/resources/application.yml) 用 `${BASELINE_BANNER:Baseline Java}` 设置 Spring 的 `baseline.banner`。[`CheckController`](baseline-java/src/main/java/top/egon/baseline/CheckController.java) 读取该属性并将它作为 `banner` 随 `GET /api/version` 返回。未配置时返回 `Baseline Java`。
3. 首次按 Java 发布流程交付包含此变量的应用与 Chart。以后只改值时，在 GitOps 修改对应 JSON 即可，CI 发布后续版本时会保留这个字段。提交生效后，Argo CD 自动同步。生产 Pod 模板的变量变化会触发 Rollout 金丝雀，旧副本在晋级完成前仍可能返回旧值。

部署后点开对应接口，检查 JSON 中的 `banner` 是否等于上表的值。[测试环境 `/api/version`](https://baseline-test.k8s.internal.egon.top/api/version) · [生产环境 `/api/version`](https://baseline-prod.k8s.internal.egon.top/api/version)

[`gitops/render.py`](gitops/render.py) 会为新初始化的 GitOps 仓库生成上述两份值。现有 GitOps 仓库直接修改对应字段，保留已有的发布声明。敏感业务值则由目标环境的 Kubernetes Secret 提供，在 Chart 中只引用 Secret 名称和 key。

## PostgreSQL、Redis 与 RabbitMQ

Baseline Java 在代码里创建三个数据客户端。GitOps values 提供 `dataNamespace` 和各实例名，Chart 据此生成 Service DNS 和 Pod 环境变量。例如，`PG_RW_HOST` 在测试环境是 `pg-test-rw.data-test.svc.cluster.local`，在生产环境是 `pg-app-rw.data-prod.svc.cluster.local`。[`RequiredEnv`](baseline-java/src/main/java/top/egon/baseline/RequiredEnv.java) 直接从进程环境读值，缺失时抛出配置错误。`application.yml` 配置的是 Spring 及 Actuator 等通用行为，三个数据客户端使用下面的代码和配置入口。

| 服务 | Helm 注入的环境变量 | Java 客户端 |
| --- | --- | --- |
| PostgreSQL | `PG_RW_HOST` / `PG_RO_HOST`，`PG_USER` / `PG_PASSWORD` 引用 `<pgInstance>-runtime-auth` | [`Postgres`](baseline-java/src/main/java/top/egon/baseline/Postgres.java) 创建读、写两个 HikariCP 池，连接 `app` 库的 `5432`，用 `sslmode=verify-full`。 |
| Redis Cluster | `REDIS_HOST`，`REDIS_USER` / `REDIS_PASSWORD` 引用 `<redisInstance>-app-auth` | [`RedisCheck`](baseline-java/src/main/java/top/egon/baseline/RedisCheck.java) 用 leader Service 的 `6379` 为种子建立 Lettuce Cluster 连接，使用 TLS 与 ACL。 |
| RabbitMQ | `RABBIT_HOST` / `RABBIT_VHOST`，`RABBIT_PUBLISHER_*` / `RABBIT_CONSUMER_*` 分别引用 `<rabbitInstance>-publisher` 与 `<rabbitInstance>-consumer` | [`RabbitCheck`](baseline-java/src/main/java/top/egon/baseline/RabbitCheck.java) 用独立身份创建发布端和消费端的 AMQPS `5671` 连接。 |

初始化时，[`control.py`](gitops/control.py) 将各 `data-*` 命名空间中应用所需的 Secret 键复制到对应的 `baseline-*` 命名空间。Chart 通过 `secretKeyRef` 读取 `username` 和 `password`。三种客户端都信任挂载到 `/etc/baseline/trust/ca.crt` 的内部 CA。Flyway 迁移由独立的 PreSync Job 运行，使用 `<pgInstance>-migrate-auth` 里的 `app_migrate` 身份，Java API 使用 `app_runtime`。[Secret 与 CA 模板](baseline-java/chart/baseline-java/templates/_helpers.tpl) · [Flyway Job](baseline-java/chart/baseline-java/templates/migrate-job.yaml)

| 对象 | 需要登记 | 实际值 |
| --- | --- | --- |
| PostgreSQL | 版本/扩展（含 `vector` 及向量维度、索引类型）、Cluster（`pg-test`/`pg-platform`/`pg-app`）/namespace、读写 Service/5432、数据库/schema、应用角色与 Secret、TLS/CA | 待填写 |
| 数据迁移 | 现有唯一迁移工具、版本目录、Job/镜像、独立迁移角色、锁/超时、旧版本兼容范围 | 待填写 |
| PG 容量与连接 | 数据/WAL 增长、单实例 PVC、应用全副本及滚动峰值连接、备份目标、保留与恢复时间点 | 待填写 |
| Redis Cluster | 版本、RedisCluster（`redis-test`/`redis-prod`）/namespace、种子 Service/6379、ACL 用户与 Secret、TLS/CA、键前缀、TTL、淘汰策略与回源方式 | 待填写 |
| RabbitMQ | 版本、RabbitmqCluster/namespace、AMQPS Service/5671、vhost、业务身份与 Secret、TLS/CA、按授权使用的 `/rabbitmq/` 管理入口 | 待填写 |
| 消息语义 | exchanges/queues/bindings、队列类型、持久化、confirm、ack、prefetch、TTL/长度、重试/死信与幂等键 | 待填写 |
| 消息恢复 | definitions 归档、未消费消息的保护/恢复方法、业务重放源、恢复顺序及去重 | 待填写 |
| 其他依赖 | 实际服务、必要性、版本、资源、端点、存储及备份负责人 | 按实际填写 |

## 发布证据

- 容量记录覆盖数据服务、Java/SPA、CI 构建、Ceph/文件服务、监控以及滚动和恢复余量。
- 提交/pipeline、Java/SPA 镜像 Digest、Chart 版本与 OCI Digest、GitOps 提交、schema 与消息拓扑版本可相互关联。保留目标环境的 Chart 渲染、Argo CD 同步和回退结果。
- 首次初始化、迁移成功/失败阻断、后端发布、前端发布、一次兼容回退均有记录。
- 从根路径到同源 `/api` 的浏览器请求、Java 到 PostgreSQL、Redis 与 RabbitMQ 的后端链路及结果查询通过，验证环境边界、网关轮询、越权拒绝与重复消息幂等。
- 备份恢复材料已在隔离目标验证；记录 RPO/RTO、业务验收人、当前版本和回退版本。

发布前用上述实际值核对声明，尚未完成的连接、Secret、迁移或恢复项保留为未完成，不能仅凭 Argo CD 显示 Healthy 判定业务上线完成。
