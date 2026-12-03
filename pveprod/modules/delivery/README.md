# 11 GitLab CE、GitLab CI、Harbor、Nexus 与 Argo CD

[部署总览](../../README.md) · [上一步](../storage-data/README.md) · [下一步](../observability/README.md) · [Helm 操作](../kubernetes/README.md#helm-工具物料与升级) · [本阶段执行计划](../../records/11-delivery-platform/PLAN.md)

本阶段采用 **GitLab CE + GitLab CI + Harbor + Nexus + Argo CD**，以独立 Baseline 应用验收交付链。后端使用 Spring Boot 4 和 JDK 25，前端使用 Vite、TypeScript 和 React。PostgreSQL（pgvector）、Redis Cluster、RabbitMQ 由第 10 步交付，Baseline 通过受限身份接入。测试与生产使用独立环境，晋级保留相同的镜像与 OCI Chart Digest。现有业务仓库的接入另行安排。

## 本次业务接入范围

| 对象 | 本阶段交付物 | 与前置阶段的关系 |
| --- | --- | --- |
| Java 后端 | 构建测试流水线、运行镜像、Deployment/Service、配置/Secret 引用、探针和日志指标 | 使用第 10 步的 PostgreSQL、Redis、RabbitMQ 及第 08 步实际需要的文件/对象服务。 |
| SPA Web | 固定依赖构建、Nginx 静态服务镜像、前端路由/缓存、公开运行配置及 HTTPRoute | Cilium Gateway API 提供统一 HTTPS 入口，SPA 容器负责静态内容。 |
| PostgreSQL | 应用数据库/角色、TLS/CA、连接 Service、迁移入口及恢复记录 | 第 10 步由 CloudNativePG 管理 `pg-test`/`pg-platform`/`pg-app`，`vector` 扩展由 `Database` 声明，业务发布不得重建数据库。 |
| Redis Cluster | 应用 ACL 用户、TLS/CA、Cluster 模式客户端、键前缀/TTL 与回源策略 | 第 10 步由 OT redis-operator 管理 `redis-test`/`redis-prod`，数据可重建，应用须在缓存清空后正常回源。 |
| RabbitMQ | 应用 vhost/身份、拓扑版本、AMQPS、确认/重试/死信及恢复记录 | 第 10 步由 RabbitMQ Cluster Operator 管理集群，消息兼容性与业务发布一起验收。 |

每个实际应用先填写[应用接入清单](APPLICATION-ONBOARDING.md)，据此生成该仓库的 CI、镜像与 GitOps 声明。JDK、Java 框架、Node、前端框架和依赖版本以现有项目兼容性为准。其他中间件在清单中登记真实依赖后纳入预算与部署。

## 组件职责与部署位置

| 组件 | 位置与入口 | 负责的工作 |
| --- | --- | --- |
| GitLab CE | 集群外 gitlab VM，`172.22.92.13`，`gitlab.svc.internal.egon.top` | 源码、MR、权限、CI 配置和 GitOps 仓库。Linux RPM 安装，资源配置见[步骤 06](../vm-foundation/services.md#gitlab-ce-组件与内存配置)。 |
| GitLab CI + Runner | GitLab CE 编排，Kubernetes 内独立 Runner/任务命名空间，任务调度到获准 worker | 拉源码、测试、构建、发布制品和更新 GitOps 变更。按 worker 容量配置资源配额，起步重型构建并发为 1。 |
| Harbor | 集群外 harbor VM，`172.22.92.12`，`harbor.k8s.internal.egon.top` | 镜像与 OCI 制品、项目权限、扫描、保留和拉取。使用项目级 robot 身份。 |
| Nexus | 集群外 nexus VM，`172.22.92.14`，`nexus.svc.internal.egon.top` | 按实际语言配置 Maven/npm/PyPI 等依赖代理与 hosted 制品，DNF/RPM 按步骤 06 的独立供应流程维护。 |
| Argo CD | Kubernetes infra 角色，管理入口 `https://argocd.k8s.internal.egon.top/` | 读取 GitOps 仓库、渲染环境声明、同步资源、检查健康与漂移。 |
| Argo Rollouts | Kubernetes infra 角色，控制范围为 `baseline-prod` | 通过本地 Gateway API 插件控制 Java 与 SPA 两条生产 HTTPRoute 的稳定及金丝雀权重。 |
| BuildKit | Runner 的受控构建执行环境 | 生成镜像并推送 Harbor，缓存按项目和可信分支配置。 |
| 第 12 步监控 | Grafana Alloy 采集，Prometheus/Grafana/Alertmanager 与 Loki 集中处理 | 采集 GitLab、Runner、Harbor、Nexus、Argo CD 和构建发布结果。 |

admin 用 `gitlab/gitlab-runner` 和 `argo/argo-cd` Chart 分别安装 Runner 与 Argo CD，按实测 Kubernetes、GitLab 及工具版本选择兼容版本。Runner 注册使用已有 Secret，检查任务 ServiceAccount 权限和内部 CA。Argo CD 先按 Chart 说明安装 CRD，待控制器与 repo-server 就绪后应用 AppProject 和 Application 声明。admin 保有两套引导 release 的 Helm 升级入口。[GitLab Runner Helm Chart](https://docs.gitlab.com/runner/install/kubernetes/) · [Argo Helm](https://github.com/argoproj/argo-helm)

Argo CD 使用根路径 `/`。Cilium Gateway VIP 为 `172.22.92.201`，内网 DNS `172.22.92.11` 提供精确解析，HTTPS 使用第 06 步内部 CA。入口仅允许管理 VPN 与 `admin`。CLI 使用 `argocd login argocd.k8s.internal.egon.top --grpc-web`。[管理面安装与访问](argocd/README.md) · [Argo CD CLI 登录](https://argo-cd.readthedocs.io/en/stable/user-guide/commands/argocd_login/)

Runner 的 Kubernetes executor 和 BuildKit 执行身份属于本轮实现安排。配置时核对 rootless 构建需要的用户命名空间、挂载、seccomp 和 SELinux，使用专门任务范围验证实际构建。固定 Runner/helper/构建镜像版本及摘要，镜像从 Harbor 取得。[GitLab BuildKit 接入](https://docs.gitlab.com/ci/docker/using_buildkit/)

## 前置条件

- 第 06 步的 GitLab CE、Harbor、Nexus、DNS、可信 TLS 和备份已验收。GitLab 按两个 Puma worker 起步，内置 Prometheus、Alertmanager 与 Registry 已停用，exporter 已登记。
- 第 07 步持久存储和第 09 步业务入口可用，第 10 步 PostgreSQL、Redis、RabbitMQ 的健康、客户端权限及恢复检查已通过。数据库 DDL 迁移身份与运行身份分开，连接 Service、端口、CA 和 Secret 引用已交接。
- Runner 能从任务 Pod 访问集群外三个服务，核对 DNS、CA、认证及实际源地址。CI 并发、缓存、制品和日志配额纳入同一容量预算。
- admin 能在主集群和 Runner 停止时取得源码、状态、配置和恢复材料。受保护基础设施操作使用 admin 上的受控执行流程。

## 仓库、凭据与制品约定

- GitLab 保存应用源码仓库与独立 GitOps 仓库。GitOps 按应用和环境维护声明，Demo 使用 `test`、`prod` 两个隔离环境，源码 `dev` 与 `master` 均为保护分支。流水线以专用项目凭据更新保护的 GitOps 分支。验证环境的数据库、vhost、账号与测试数据和 prod 分开。
- Harbor 为平台基础镜像与业务镜像分别建项目。CI 的项目 robot 有对应项目的 push/pull 权限，集群运行身份使用仅拉取权限。Pipeline 使用显式 `HARBOR_REGISTRY`、`HARBOR_PROJECT` 与凭据变量，使用 Harbor 的认证端点。
- Nexus 为发布和读取分别授权。构建环境使用 05–06 交付的 [CI 制品源配置](../../ci/README.md)，验证语言依赖实际经 Nexus，BuildKit 的镜像输入全部来自 Harbor。镜像 tag 关联 commit，部署和晋级引用 `image@sha256:...`。
- CI job artifacts 用于测试结果、SBOM 和短期任务文件并设置过期时间，正式语言制品进入 Nexus，镜像和 OCI 制品进入 Harbor。
- CI 的 GitOps 写入凭据只作用于对应仓库。Argo CD 使用只读仓库身份与受限 AppProject，限制仓库来源、目标集群、命名空间和可管理资源。运行应用凭据通过受控 Secret 交付。
- 项目变量按敏感程度配置 masked/protected/file，并验证非受信分支无法取得发布身份。凭据轮换时同步验证读取、发布和拒绝路径。

## 应用 Chart 与 GitOps

1. Java 与 SPA 各维护独立可发布的应用 Chart，覆盖 Deployment、Service、探针、资源配额所需的 requests/limits 和运行配置引用。环境 values 保存在 GitOps 仓库，登记 namespace、镜像 Digest、初始副本、资源及 Secret/TLS 引用。业务 HTTPRoute 沿用第 09 步的 Gateway 按环境登记独立内网 hostname，由环境基础 Application 管理。Chart、values 和制品里只留凭据引用。[第 09 步入口规则](../gateway/README.md)
2. CI 使用 `helm lint` 和 `helm template` 校验实际环境 values。Chart 有变更时，递增 Chart 版本，按 `Chart.lock` 组装所需依赖并执行 `helm package`、`helm push`。Harbor 使用独立 OCI Chart 路径与不可变版本标签，保留当前和可回退版本，记录版本、OCI Digest 和生成它的源码提交。[Harbor OCI Helm Chart](https://goharbor.io/docs/main/working-with-projects/working-with-oci/working-with-helm-oci-charts/)
3. Argo CD 用只读身份从 Harbor 读取选定 Chart，从 Git 读取对应环境 values。为 Application 注册受限的 OCI Helm 来源和 Git 来源，用 `sources` 及 `$values` 引用环境 values。实际发布时核对 repo-server 对 Harbor 的认证及 CA。Argo CD 调用 `helm template` 渲染并同步 Kubernetes 对象，发布和回退记录保存在 Application 状态与 Git 提交中。Rancher 学习项目的演示发布仅面向已登记的 `rancher-learn` 命名空间。[Argo CD 使用 Helm](https://argo-cd.readthedocs.io/en/stable/user-guide/helm/) · [Argo CD 多来源](https://argo-cd.readthedocs.io/en/stable/user-guide/multiple_sources/)

## Java 后端部署准备

1. 从仓库确定 JDK、构建 wrapper、模块、测试命令、制品路径和启动方式。Maven/Gradle 的实际依赖及插件从 Nexus 获取，仓库认证通过 CI 的受控文件或变量注入。制品进入固定版本 JRE 运行镜像，镜像默认以非 root 身份运行，应用日志输出到 stdout/stderr。
2. 声明端口、配置项、Secret 引用和卷需求。数据库、RabbitMQ、S3 的密码/密钥不写入镜像、Git 或构建输出；应用进程使用业务专属权限。上传文件使用已交付 RGW 或业务专属 CephFS PVC，临时文件另设容量和清理规则。
3. 按实际 JDK 核对容器内存识别，给 heap、metaspace、线程栈、direct memory 和其他 native 开销留预算，设置 CPU/memory requests/limits 与临时空间。汇总所有副本及滚动更新期间的连接池上限，纳入 PostgreSQL 连接预算；按实际消费并发约束 RabbitMQ prefetch、在途任务和重试。
4. 配置 startup、readiness 和 liveness 探针，验收慢启动与依赖中断。liveness 判断进程自身状态；数据库或消息中间件暂时失败不应造成全副本反复重启。Spring Boot 应用按其版本使用 Actuator 探针/指标，管理端点仅向探针与 Alloy 开放。[Kubernetes 探针](https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/) · [Spring Boot 端点](https://docs.spring.io/spring-boot/reference/actuator/endpoints.html)
5. 验证 SIGTERM、摘流和优雅退出，termination grace 覆盖在途 HTTP 与消息任务。消费者在业务提交成功后 ack，重投递以业务键幂等处理；消息格式须兼容滚动期间的新旧版本。HTTP 就绪不代表消费者或业务依赖已完成验收。

## SPA Web 部署准备

1. 根据仓库锁文件固定 Node、包管理器和构建命令，从 Nexus 获取依赖。CI 完成类型/代码检查、测试和静态构建，将构建目录放入固定版本的 Nginx 运行镜像，以非 root 身份提供内部 HTTP 服务。
2. SPA 使用 `https://<app>.k8s.internal.egon.top/`，API 使用同源 `/api` 前缀。HTTPRoute 将较具体的 API 前缀交给 Java Service，其余请求交给 SPA。测试和生产使用各自独立 hostname。环境 values 和运行配置提供公开参数，使同一镜像 Digest 可跨环境晋级。多 Ready 副本的 HTTP 流量沿用第 09 步网关轮询。
3. 在应用前缀内配置静态资源根、前端路由 base 和 `index.html` 的历史路由回落，静态文件缺失返回真实 404，API 错误保留原状态码。`index.html` 和公开运行配置及时重新验证，带内容哈希的资源可长缓存，发布期间保留旧页面所需的哈希资源，验收滚动更新、旧会话懒加载与回退时的资源兼容性。[Nginx try_files](https://nginx.org/en/docs/http/ngx_http_core_module.html#try_files)
4. 需要随环境变化的公开参数放入独立运行配置，例如 ConfigMap 提供的 `config.js`，生成过程要转义并验证格式。浏览器可读取的一切配置均按公开数据处理，数据库、RabbitMQ、S3 服务端密钥只交给 Java。Source map 的发布范围按项目记录。
5. 验证深层链接、刷新、静态缓存、登录/注销、Cookie/回调地址以及实际使用的 WebSocket 或大文件上传。浏览器请求只进入业务 HTTPS，PostgreSQL、AMQP 和管理面保持内部访问。

## 应用接入现有数据服务

第 10 步的 PostgreSQL、Redis、RabbitMQ、Operator、备份及面板由 admin 和各 Operator 维护。第 11 步的 Argo CD 管理业务应用、应用入口和应用自身的数据库迁移 Job。应用按环境使用第 10 步交接的端点、TLS、受限运行身份与网络标签。[第 10 步交付记录](../../records/10-storage-and-data/2026-11-26-10-stateful-data.md#第-11-和第-12-步交接)

## 数据依赖、初始化与发布顺序

1. 核对第 10 步交接的数据库、缓存及消息端点、TLS 与运行身份引用，从业务环境验证权限和读写。
2. 应用 namespace、RBAC、配额、网络策略、Secret 和 ConfigMap 先就绪。运行 Secret 初期由 admin 经受控流程注入目标 namespace，Git 记录其名称/key/责任人；Operator 创建的 Secret 仍归 Operator，跨 namespace 的业务凭据交付和轮换需要显式验证。
3. 数据库初始化与 schema 迁移使用应用现有的唯一迁移工具，按发布版本运行一次受控 Kubernetes Job。使用迁移专用身份和锁/幂等机制，记录成功状态。前置资源就绪后再同步迁移 Job，迁移失败停止该次业务发布；首次发布不让多个 Java 副本同时执行未验证的 DDL。由独立 Job 接管迁移后，应用启动阶段关闭重复迁移，并将 Job 的完成记录与发布提交关联。
4. 采用兼容旧版本的扩展变更，再部署 Java API/消费者，确认真实事务和消息测试通过后部署 SPA。破坏性 schema/队列变更另设维护与恢复步骤，不能与普通镜像滚动合并为一次无条件同步。
5. Argo CD 的 phase/wave 用于同一 Application 内的顺序；不同 Application 之间按明确健康条件分批同步，不能只靠 wave 数字推断跨 Application 就绪。同步前确认依赖及 Secret 已存在，避免 PreSync 迁移先于首次资源创建。[Argo CD 同步顺序](https://argo-cd.readthedocs.io/en/stable/user-guide/sync-waves/)
6. 首个业务验收完成后再增加服务与并发。PostgreSQL/RabbitMQ、Java/SPA、Runner 与第 12 步监控一起核算节点可分配容量，保留滚动更新和恢复余量；集成测试在 VM 集群的隔离 namespace 和测试数据上执行。

## 完整发布链路

1. 推送保护分支 `dev` 后，GitLab CI 使用 Nexus 依赖验证源码，构建并推送 Harbor 镜像和 OCI Chart，以摘要更新 GitOps 的 `test` 配置。
2. GitOps 的推送通过带共享密钥的 TLS Webhook 通知 Argo CD。Argo CD 自动同步，应用在 `baseline-test` 使用 Deployment。验收路由、客户端权限和读写。
3. 将通过的源码提交快进到保护分支 `master` 并推送。CI 校验并复用同一源码提交的制品摘要，或为新提交构建制品。GitOps 变更触发 Argo CD 更新 `baseline-prod` 的 Rollout。
4. Argo Rollouts 通过 Gateway API 分别控制 Java 和 SPA 的流量。10% 与 50% 暂停期间采样，逐步推进到 100%。异常时先执行 `abort`，确认流量回到稳定版本，再用 `git revert` 对齐 GitOps。
5. Demo 的 Application 自动同步，`prune: false`。回退保留已执行的兼容迁移与消息消费记录。数据恢复沿用第 10 步流程。

CI 负责制品和期望状态。Argo CD 同步应用资源，Argo Rollouts 管理运行中的服务选择器与路由权重。[Argo Rollouts 安装与复核](argo-rollouts/README.md) · [Argo CD 自动同步](https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/)

## 配套运维

- GitLab CE 的服务配置和容量验证在步骤 06 完成，第 12 步接管集中监控。观察 Puma 延迟、worker 内存、Sidekiq 队列和 Git 请求，再调整并发。
- VM 生命周期通过 PVE Web/qm 维护，核对已有配置并记录变更结果。Ansible 管客体系统，业务 CI 的权限限于构建发布。
- Harbor/Nexus/GitLab 分别执行容量告警和保留策略。镜像保留覆盖生产当前 Digest、回退 Digest 和在途发布，维护后验证拉取。
- Demo 测试环境使用 Deployment，生产环境使用 Argo Rollouts 与 Cilium Gateway。

## 验收与交接

| 对象 | 需要验证的结果 |
| --- | --- |
| 源码与 CI | 提交能触发实际语言流水线，未授权分支无法使用发布凭据。 |
| 依赖与镜像 | 依赖从 Nexus 获取，镜像只发布到 Harbor，指定 Digest 能被集群拉取。 |
| GitOps | OCI Chart、镜像 Digest 与环境 values 可追溯。`dev` 和 `master` 推送触发业务 Application 自动同步，应用运行在登记的环境命名空间。 |
| 晋级与回退 | 同源码提交保留同一镜像和 Chart 摘要，验收 10%、50%、100% 权重、`abort` 与 Git revert。 |
| Java 与 SPA | 应用前缀下的登录、页面刷新/深层路由、静态资源、API 与错误码通过，网关观察到多 Ready 副本轮询，SIGTERM 和探针行为正确。 |
| PostgreSQL | Java 使用受限身份完成事务，迁移记录正确，重连和已验证的 schema 兼容回退通过。 |
| RabbitMQ | 应用发布确认、消费 ack、失败重试/死信、重复投递幂等及消费者重启通过。 |
| 端到端 | SPA → Java → PostgreSQL 写入/查询 → RabbitMQ 事件发布/消费及结果查询，有关联业务 ID、commit 和 Digest。 |
| 资源 | Runner 并发、任务资源、构建缓存与仓库水位符合预算，Puma 两个 worker 在实际负载下通过验收。 |
| 恢复 | 集群内 Runner/Argo CD 停止时，admin 可获取三项集群外服务与恢复材料。 |

向第 12 步交付服务/任务清单、采集端点、发布标识、容量上限和告警要求。
