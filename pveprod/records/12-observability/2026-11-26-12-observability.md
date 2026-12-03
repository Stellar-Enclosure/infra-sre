# 第 12 阶段生产观测交付 · 2026-11-26

[执行计划](PLAN.md) · [阶段规范](../../modules/observability/README.md)

## 前置基线与容量

- 由管理 VPN 登录 `admin`，核对 `pveprod-07-04` 的 `kube-system` UID。10 台节点 Ready，三组 CNPG、两组 Redis、两组 RabbitMQ 就绪。两个 Demo 生产 Rollout 各有两个就绪副本，七个 Demo Argo CD Application 均为 `Synced / Healthy`。
- 第 10 步控制权快照覆盖 7 个数据 CR、40 对 PVC/PV、42 个运行 Pod、10 个 Deployment 和 6 个 StatefulSet。扩容前后与第 11 步结项快照完全一致，SHA-256 为 `b74eaa843d4ed1f2b068378011fff8e6a3ac3100bf4412de967c4bf1e0c5925c`。Argo CD 无第 10 步数据应用或项目。
- 原容量在计入 36 GiB 新承诺和第 10 步恢复预留后超过 85% nearfull 线。经授权，按 `storage01`、`storage03`、`storage02` 顺序将对应 OSD 虚拟盘热扩到 180 GiB。单 OSD 停止至重新启动实测 21、17、31 秒。每台恢复后才处理下一台。最终三 MON、三 OSD 全部在线，88 PG 为 `active+clean`，Ceph `HEALTH_OK`，容量 540 GiB，实用 11.89 GiB，共享 RBD/RGW `MAX AVAIL` 167.04 GiB。含恢复预留的投影为每 OSD 129.79 GiB，距 153 GiB nearfull 线 23.21 GiB。
- RGW `cnpl-12-loki` 与 `cnpl-12-tempo` 配额分别为 12 GiB、8 GiB。两个运行身份经严格 TLS 实测 Put/Get/List/Delete 成功，访问对方和四个既有 bucket 均返回 403。
- `admin` 经严格 TLS 调用 Telegram `getMe` 与 `getChat` 均成功。管理端 `0600` 文件和 `observability` Secret 已验证。

## 观测底座

| 项目 | 已验证结果 |
| --- | --- |
| 制品 | Harbor 私有项目 7 个 Chart、18 个 AMD64 镜像及 2 份签名校验的 Alloy 安装包。Chart 归档及 OCI 摘要、镜像摘要均经重新读取复核。 [制品锁](../../modules/observability/artifacts/README.md) |
| Metrics Server | `0.9.0` 在 `infra01` 运行。验证 10/10 台 kubelet 服务端证书，未认证指标请求均被拒绝。`kubectl top` 显示 10 台节点和 119 个 Pod。Headlamp 浏览器显示实时 CPU、内存，后端两次采样时间推进。 [复验入口](../../modules/observability/foundation/README.md) |
| 存储与位置 | Prometheus `10Gi`、Alertmanager `1Gi`、Loki `2Gi`、Tempo `1Gi`、Grafana `2Gi` 五个 RBD PVC 均 Bound。核心组件仅运行在 worker，Metrics Server 只调度至 infra。观测 Pod 访问 RGW 实测严格 TLS 200，未授权同节点 Pod 超时。 |
| 指标写入 | Prometheus 接收 Snappy Remote Write 返回 204，指标和 Exemplar 可回读。运行参数为 15d / 8GB，已开启 Remote Write Receiver 和 Exemplar Storage。本地 target 列表为空，由 Alloy 统一抓取。 |
| LGTM | Loki 保留 14 天，Tempo 保留 7 天。Grafana 三个数据源均健康，六组大盘已加载。经认证的 Ingest 日志和指标写入、Tempo OTLP 和 span metrics 回写均通过运行验证。 [复验入口](../../modules/observability/lgt-edge/README.md) |
| 管理入口 | [Grafana](https://grafana.k8s.internal.egon.top/) · [Prometheus](https://prometheus.k8s.internal.egon.top/) · [Alertmanager](https://alertmanager.k8s.internal.egon.top/)。管理 VPN 和 `admin` 均通过严格 TLS 返回 200。 |
| 采集入口 | [Ingest](https://ingest.k8s.internal.egon.top/)。六台登记主机使用本机凭据返回 200，伪造管理来源访问原有域名路径的 64 次探测均返回 403。跨主机凭据和无权限入口探测返回 403。四个名称通过内网 DNS 的 UDP/TCP 校验。 |
| Telegram | 专用测试规则在 08:10:38 AST 送达告警，08:11:54 AST 送达恢复。Alertmanager 对应接收者计数新增两次成功、零次失败。首测发现 Cilium DNS 代理回包受宿主机防火墙阻断。修复范围限定在 `worker01/02`，无关域名仍返回 `REFUSED`。 [复验入口](../../modules/observability/prometheus/README.md) |

## 采集与三信号关联

- 节点 Alloy 10/10 Ready，Prometheus 回读十台节点的内存和根文件系统指标，Loki 回读十台节点的 Pod 日志。外围 Alloy 6/6 Ready，Prometheus 读取六个独立主机指标序列，Loki 对六台主机的各一条验证标记精确命中。PVE exporter 回读 15 个登记 VM ID 和模板 `9000`，thin pool 元数据及 Nexus 原生指标也已回读。
- 外围六台的配置验证、只读服务采集和 Ansible 重放均通过，二次应用 6/6 `changed=0`。每台 WAL 文件系统上限 256 MiB，Alloy 实用约 44–106 MiB，OS 样本最大年龄 25 秒。GitLab 7/7 原生抓取端点就绪，现网运行 4 个 Puma worker，每个 RSS 约 1.10 GiB。Harbor 服务日志在采集，原生 metrics 目前关闭。 [外围采集复验](../../modules/observability/host-alloy/README.md)
- 集群级 Alloy 在同一 Deployment 内按抓取目标拆为两个实例，单实例限制保持 256 MiB，实测约 148/162 MiB，连续采样无重启。控制面四类目标各 3/3，kubelet 和 cAdvisor 各 10/10，Cilium 12 个端点，Hubble 10/10，CNPG 原生采集 9/9，额外固定 SQL 覆盖三个 PG 主库，Redis 12/12，RabbitMQ 六个 broker 的两类路径均回读。Ceph 活跃 mgr 输出指标。`storage02` 有 RGW 日志，三台 storage 上的 NFS/Samba 单元当前停用。
- 两个集群级 Alloy 实例的交叉审计检查 100 个抓取 URL，重复数为零。调整 kube-state-metrics 的采集上限后，实测 12,103 个样本。两个 GitLab Runner manager 仅增加指标监听，待任务归零后顺序滚动，原镜像摘要保持，两者 `up=1`。
- Demo v4 通过受保护的 [测试流水线 31](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/31) 和 [生产流水线 32](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/32) 发布，同一提交和摘要复用。在 Grafana 浏览器点击生产 Prometheus Exemplar（12.844 ms），打开 Tempo Trace `7f871ce2b503495df41518e5c494c470`，看到 HTTP 根 Span 和 PostgreSQL 备库查询、Redis PING、RabbitMQ 被动队列检查三个子 Span。点击根 Span 的 Related logs，Loki 自动按同一 ID 回读四条日志，日志详情提供返回 Tempo 的链接。浏览器通过临时只读管理转发访问实际 Grafana，上游使用严格 TLS，验证结束后撤销转发。 [复验入口](../../modules/observability/demo-otel/README.md)

## 自愈演练

- **L1 金丝雀。** v5 在首次评估时样本不足，自动恢复到 100/0。Prometheus 之后回读到该金丝雀的 503 样本。将初次评估延迟从 45 秒调整为 90 秒后，v6 经 [保护分支流水线 34](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/34) 发布。`AnalysisRun baseline-java-6bd78fb478-9-1` 实测 5xx 比例 100%（阈值 1%），P99 约 1.915 ms（阈值 500 ms）。10% 切流至自动恢复 100/0 用时 89.646 秒，观测到分析失败至观测到路由复位间隔 0.374 秒。复位后 20 次请求全为 200。对应 Telegram 终止告警 08:44:52 AST 触发，08:45:21 AST 确认专用接收者已成功发送。
- v5/v6 故障声明经 Git revert 归还，健康 v7 经 [生产流水线 35](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/35) 发布，10% 分析通过，50% 验证后恢复 100% 稳定流量，Rollout `Healthy`。恢复观察窗口已记录 1,450 次 HTTP 200。
- **L2 弹性与摘流。** 生产 Java 和 SPA 各有 HPA（2–5 副本，CPU 目标 65%）与 PDB（至少 1 个可用副本）。Java 从 2 扩至 5 用时 41.71 秒，压测 462 次 200、374 次受控限速 429、零 5xx。停压后按 5→4→3→2 缩容，用时 221.4 秒。首轮单 Pod 驱逐捕获 2 次 503。经 [生产流水线 36](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/36) 发布 v8，为 Java 加入 8 秒 `preStop` 摘流窗口后重测。单次 PDB 驱逐后 28.52 秒恢复两就绪副本，224 次入口请求全为 200。 [HPA/PDB 声明](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/merge_requests/3)
- **L3 声明漂移。** 六个 test/prod Demo Application 启用 `selfHeal`，均为 `Synced / Healthy`。SPA 投产配置仍使用不可变 ConfigMap。将测试 SPA Deployment 副本从 2 改到 3，Argo CD 在 1.388 秒内恢复到 2。GitOps 显式声明了两条生产 HTTPRoute 的 Gateway API 默认字段，动态权重由 Rollouts 控制。 [自愈声明](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/merge_requests/4) · [路由默认字段](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/merge_requests/5)
- **L4 节点与告警处置。** NPD DaemonSet 及 Prometheus 采集 10/10；在 `worker01` 写入一条受控 journal 标记后，回读到 Kubernetes Event 和 Prometheus 计数 1。Alertmanager Webhook 删除了一个专设、未调度的 Evicted Pod，整秒计时显示 0 秒。第二个演练 Pod 在 600 秒冷却期内保留。预置连续 3 次失败状态后，节点处置被熔断。审计同时记录非白名单 `DeletePVC` 被拒绝。RBAC 实测禁止数据命名空间 Pod/PVC 删除，准入策略实测拒绝执行器删除运行中的 Demo Pod。Telegram 处置回执确认发送 1 次、失败 0 次。
- **DLQ 诊断。** 从已部署执行器调用只读诊断，在 Prometheus 回读测试数据命名空间 1 个死信队列、1 条待处理消息。Redis 观察器复用已有 Insight 身份并只执行固定读命令。现有身份保留自身键前缀的写授权。 [数据采集边界](../../modules/observability/cluster-alloy/README.md#采集边界)
- **L5 独立心跳。** `admin` 的 PVE、API VIP、RGW、GitLab、Harbor、Grafana 六项严格 TLS 探针全部健康。演练只阻断 Alertmanager 到 `admin` 的心跳通路，自动回退门槛为 230 秒。距最后一次心跳约 204 秒时，`admin` 直发告警，Telegram 于 09:40:32 AST 确认接收；策略撤回后 09:41:32 AST 确认恢复通知。
- **L5 写入隔离。** 150 秒故障策略仅作用于 Stage 12 的 Loki 写入路径及 Loki/Tempo 到 RGW 的连接。授权 Loki 推送返回 504，RGW 传输探针超时。隔离期间 Prometheus 回读到样本年龄 22.57 秒的 `admin` 指标，Telegram 告警与恢复分别于 09:43:23、09:44:38 AST 送达，两次成功、零失败。日志标记隔离期间不可见，策略撤回后 8.096 秒精确补回一条。外围 Alloy 写入 WAL，累计重试 9 次、丢弃 0 条。
- **恢复状态。** 09:45:56 AST 重验第 10 步快照，与期初逐字节相同。Ceph `HEALTH_OK`，三 MON、三 OSD 与 88 个干净 PG。七个 Argo CD Application 均为 Demo 且 `Synced / Healthy`。生产 Java 和 SPA 各两个就绪副本，稳定／金丝雀权重均为 100／0。故障策略已撤销，Telegram 演练规则已恢复为不触发状态。三处管理入口跟随正常跳转均为严格 TLS 200，Ingest 授权请求为 200、无凭据为 403。

## 资源与存储水位

- 09:39 AST 样本中，核心命名空间 12 个 Pod 共使用 1,650 MiB / 1,039 mCPU。节点命名空间的 20 个采集与检测 Pod 共使用 866 MiB / 110 mCPU。核心 Pod 的内存请求 1,816 MiB，限额 5,216 MiB。核心组件的所在节点与两个观测命名空间的全部容器摘要均重新核验。
- Prometheus、Alertmanager、Loki、Tempo、Grafana 的实际 PVC 用量分别约 110.1 MiB／10 GiB、28 KiB／1 GiB、22.8 MiB／2 GiB、2.25 MiB／1 GiB、1.69 MiB／2 GiB，两桶约 1.49 MiB／12 GiB 和 3.80 MiB／8 GiB。
- Ceph 实用约 13.10 GiB，共享 RBD/RGW `MAX AVAIL` 约 166.63 GiB。PVE `local-lvm` 为 757.79 GiB，数据／元数据为 22.76%／0.99%，宿主可用内存约 37.1 GiB，Swap 用量为零。

## 第 13 步交接

- 从集群外恢复锁定制品、内部 DNS 与 CA、观测 RGW 两个独立桶及其受控身份。复建五个 RBD 卷的归属和应用状态后，依次恢复 [采集与准入底座](../../modules/observability/foundation/README.md)、[Prometheus/Alertmanager](../../modules/observability/prometheus/README.md)、[LGTM/入口](../../modules/observability/lgt-edge/README.md)、[集群内 Alloy](../../modules/observability/cluster-alloy/README.md) 和 [外围 Alloy](../../modules/observability/host-alloy/README.md)。复用原 WAL 和受控凭据源，按对应组件入口复核权限与对象身份。
- 告警与流量恢复检查覆盖 [Prometheus 告警](https://prometheus.k8s.internal.egon.top/alerts)、[Grafana](https://grafana.k8s.internal.egon.top/)、[Alertmanager](https://alertmanager.k8s.internal.egon.top/) 和 `admin` 上独立 Watchdog。生产 Demo 的金丝雀门槛为 5xx 1%、P99 500 ms，HPA 为 2–5 副本与 CPU 目标 65%。节点及 PVE 水位告警为 85%，心跳超时为 180 秒，WebHook 冷却 600 秒且连续失败三次熔断。
- Watchdog 独立于 Kubernetes，`admin` 与集群仍共用同一台物理 PVE 和出口。整机及出口故障、独立备份介质、证书轮换、完整恢复 RPO/RTO 纳入 [第 13 步](../../modules/security-dr/README.md)。第 10 步数据 CR、Operator 和存储身份沿用其原有恢复归属。

## 当日补强验收

- **Rancher 实时节点指标。** Kubernetes 原生 Metrics API 与 Rancher 原生代理均返回十节点。Rancher 启动时缓存了缺少 NodeMetrics 的 Steve schema，题述接口及浏览器实际调用的 `/v1/metrics.k8s.io.nodes` 返回 404。按既有滚动策略刷新原版 Rancher 后均为 200。Chrome 的 Nodes 表格逐台显示 10/10 CPU 和内存，并观察到数值随轮询更新。API 样本最大年龄 28.7 秒。现有授权足够，线上 `rancher-monitoring` 发布数为 0，历史曲线统一使用 Grafana。 [复验入口](../../modules/observability/rancher/README.md)
- **Ceph 深度指标。** 三台原生 exporter 使用既有 Harbor 摘要，`9926` 仅监听回环，经 `19442` mTLS relay 采集。Prometheus 回读三台 OSD 延迟、BlueStore KV、逐 OSD 容量和 RGW 请求数、失败率、读写吞吐。原生 RGW 失败计数包含鉴权拒绝，HTTP 状态码由 `admin` 独立 HTTPS 探针给出，实测 200。两台 mgr 均 `up=1`，standby 单独报告角色。实测从 `storage02` 切换到 `storage01`，约 4.5 秒观察到新 active 的健康指标，七轮观测均能读到健康指标。集群健康、MON、OSD、nearfull、慢操作、RGW 和 CephFS/MDS 告警规则已加载。 [采集与恢复](../../modules/observability/cluster-alloy/README.md#基础服务补强)
- **RGW 证书轮换。** 排查的工具输出带出了旧叶证书私钥。经授权在 `storage02` 用原内部 CA 签发新叶证书并更换密钥，实测单实例中断约 11.1 秒。新证书通过严格 TLS，两个 Stage 12 bucket 的授权读写正常，匿名及越权请求仍返回 403。旧私钥已退出线上配置，轮换备份受权限保护。当前内部 CA 没有 CRL 吊销流程，仍信任该 CA 的客户端可能继续接受旧证书直至过期。
- **外围服务。** Harbor 原生四端点均 `up=1`，已回读真实推拉请求、项目容量及组件状态。推拉校验使用现有镜像内容，留下受不可变规则保护的验证别名 `metrics-proof-20261126`。BIND/Chrony 上报 QPS、SERVFAIL、NXDOMAIN、缓存命中率和时间偏移。GitLab OS 抓取因 Alloy 内存限流超时，仅将该机 Alloy 的 `MemoryHigh/MemoryMax` 调至 `320/384 MiB`，OS 抓取从超时恢复至约 38 毫秒。六台外围主机 CPU、内存和抓取状态均已回读。 [外围配置](../../modules/observability/host-alloy/README.md)
- **入口与证书。** MetalLB controller 1/1、speaker 2/2、Cilium Envoy 10/10，MetalLB 更新期间网关 29 次请求均为 200。`admin` 严格校验证书 26/26，覆盖现网 15 个 HTTPRoute 域名、PVE/Rancher/Ceph 入口及 API VIP。最短剩余约 87.4 天。Telegram Warning 为 `7 ≤ 剩余天数 < 30`，Critical 为 `< 7`，另有严格 TLS 握手失败告警。阈值用 `promtool` 验证，线上三个规则健康且未触发，两级接收者已核对。 [证书清单](../../modules/observability/notification/tls-targets.json)
- **Grafana 与数据边界。** 已更新 Ceph、主机和集群大盘，补齐 PVE 15 台登记 VM、thin pool、SSD SMART、Harbor、GitLab、Nexus、DNS 和 TLS。通过 Grafana 数据源代理逐条执行六套大盘的 59 条 PromQL，最近一小时和即时表格全部有有效样本，`No Data` 为 0。第 10 步复验快照与运行前及第 11 步结项逐字节相同。七个 Argo CD Application 均为 Demo 且 `Synced / Healthy`。Ceph `HEALTH_OK`，三 MON、三 OSD 和 88 个 `active+clean` PG，采样实用约 13.78 GiB。 [大盘复验](../../modules/observability/lgt-edge/README.md#大盘发布与实查询核验)
