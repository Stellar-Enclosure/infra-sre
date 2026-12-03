# 12 全栈可观测与自愈体系（Grafana LGTM + 完整 Prometheus + Alloy）

[部署总览](../../README.md) · [上一步](../delivery/README.md) · [下一步](../security-dr/README.md) · [执行计划](../../records/12-observability/PLAN.md) · [生产技术基线](../../SELECTIONS.md#可观测性与自愈)

本阶段基于 **Grafana LGTM 技术栈**并**保留完整 Prometheus + Alertmanager**，通过 **Grafana Alloy** 统一采集集群内（10 台 K8s 节点 + 业务/中间件）与集群外（6 台基础主机）的 **Metrics、Logs、Traces** 三大信号，实现全栈可观测、**Telegram 实时告警**，并与第 11 步交付链联动构建 **5 层生产级自愈体系**。

---

## 1. 核心架构与组件选型

| 信号 / 能力 | 生产组件 | 角色与架构说明 |
| --- | --- | --- |
| **Metrics（M）** | **完整 Prometheus + Alertmanager** | 作为核心 TSDB（保留 15 天）、PromQL 引擎、规则评估与告警路由中心；开启 `--web.enable-remote-write-receiver` 与 `--enable-feature=exemplar-storage`（关联 Tempo 链路），并直接服务于 **Argo Rollouts `AnalysisTemplate`**。关闭 Prometheus 自身重复抓取，所有指标由 Alloy 统一采集写入；单集群无需叠加 Mimir 避免双倍内存开销，未来多集群长期存储时可直接由 Prometheus `remote_write` 无缝扩展 Mimir。 |
| **Logs（L）** | **Grafana Loki**（SingleBinary） | 集中日志存储与 LogQL 查询。对象块存入第 08 步 Ceph RGW 独立 bucket（`cnpl-12-loki`），本地 WAL 使用 `ceph-rbd` PVC，按 7–14 天 Compactor 保留期控盘。 |
| **Traces（T）** | **Grafana Tempo**（SingleBinary） | 分布式链路追踪存储与 TraceQL 查询。接收 Alloy 转发的 OpenTelemetry OTLP（gRPC `4317` / HTTP `4318`），Trace 块存入 Ceph RGW 独立 bucket（`cnpl-12-tempo`），开启 `metrics_generator`（span-metrics / service-graphs）反哺 Prometheus。 |
| **Visualization（G）** | **Grafana** | 统一查询、大盘与排障入口，预配 Prometheus / Loki / Tempo 三数据源及原生互跳：**Prometheus Exemplar → Tempo Trace → Loki 关联日志（`trace_id`）**。 |
| **Unified Collector** | **Grafana Alloy**（唯一采集器） | 集群内与集群外统一使用 Alloy，杜绝多套 agent 重复吃内存：节点 DaemonSet（10 台 K8s 节点）、集群级 Deployment（`infra`）、集群外 systemd 服务（PVE + 5 台基础 VM）。 |
| **实时资源与弹性** | **Metrics Server** + **Node Problem Detector (NPD)** | Metrics Server 点亮 Headlamp/kubectl top 并支撑 HPA；NPD 检测内核/磁盘/CRI 异常上报 Prometheus 与 Node Condition。 |
| **网络可观测** | **Hubble**（已有） | 提供 Cilium L3/L4/L7 流与策略诊断，Hubble 指标接入同一 Prometheus 链。 |
| **通知与故障域外监控** | **Alertmanager → Telegram** + **`admin` 外部 Watchdog** | Alertmanager 原生 `telegram_configs` 推送分级告警与恢复通知；`admin` VM 独立运行 Watchdog 死人开关与集群外黑盒探测，K8s 全挂时仍能直发 Telegram。 |

---

## 2. 独立内网子域名入口（对齐 09–11 阶段风格）

所有管理界面统一走独立内网子域名与根路径 `/`，共用 Cilium Gateway VIP `172.22.92.201`、内网 DNS `172.22.92.11` 与第 06 步内部 CA，**仅允许管理 VPN（`10.77.21.0/24`）与 `admin`（`172.22.92.15`）访问**，公网及集群内未授权节点拒绝：

| 服务 | 内网子域名（根路径 `/`） | 用途与访问策略 |
| --- | --- | --- |
| **Grafana** | [平台总览](https://grafana.k8s.internal.egon.top/d/stage12-overview) | 平台健康、活跃告警、自愈审计、备份及六套专业大盘（管理 VPN、admin） |
| **Prometheus** | `https://prometheus.k8s.internal.egon.top/` | 原始 PromQL 查询、Target 状态与告警规则检查（管理 VPN、admin） |
| **Alertmanager** | `https://alertmanager.k8s.internal.egon.top/` | 告警分组、静默（Silence）与路由状态查看（管理 VPN、admin） |
| **集群外采集写入入口** | `https://ingest.k8s.internal.egon.top/`（或独立 `prom-write` / `loki-push` 路径） | 仅放行集群外 6 台主机（`172.22.92.1`、`.11–.15`）经受控 Basic Auth + 内部 CA 向 Prometheus `remote_write` 与 Loki `push` 写入，不暴露管理界面 |

> Loki 与 Tempo 本身不暴露面向人类的 Web UI，集群内查询由 Grafana 直连各自 Service DNS 完成。

---

## 3. 全栈采集归属（集群内 10 节点 + 集群外 6 主机）

**核心原则：全环境统一安装 Grafana Alloy 作为唯一采集代理**，每个指标 target 和日志来源登记唯一采集所有者，杜绝重复抓取。

### 3.1 集群外 6 台主机统一纳管（Ansible 托管 systemd 服务）
**推荐方案：6 台主机全部统一安装 Grafana Alloy（systemd 原生服务），不另装 `node_exporter` + `promtail` 多套杂牌 agent。** Alloy 单进程内置 `prometheus.exporter.unix`（等价 node_exporter）、`prometheus.scrape` 与 `loki.source.journal/file`，自带本地磁盘 WAL 断点续传，单机内存仅 ~60–120 MiB。

| 主机 | 地址 | 本机 Alloy 采集内容 | 补充 Exporter（按需） |
| --- | --- | --- | --- |
| **ProdPVE92**（PVE 宿主机） | `172.22.92.1` | 宿主机 OS 指标（CPU/内存/SSD SMART/网卡）、journal、Nginx 反代与 L2TP/Mihomo 日志 | 轻量 `prometheus-pve-exporter`（只读 API Token，采 15 台 VM 状态、balloon 内存、`local-lvm` thin pool 水位），由本机 Alloy 抓取 |
| **admin** | `172.22.92.15` | OS 指标、journal、外部 Watchdog/黑盒探针自身健康指标 | 无 |
| **dns** | `172.22.92.11` | OS 指标、BIND/chrony 日志与服务状态 | 可选 `bind_exporter` 或内置统计端点 |
| **harbor** | `172.22.92.12` | OS 指标、Harbor 核心/Core/Registry/Trivy 指标端点与容器日志 | Harbor 原生 `/metrics` |
| **gitlab** | `172.22.92.13` | OS 指标、GitLab 自带 exporter（Puma/Sidekiq/Workhorse/Gitaly/PG/Redis）及应用日志 | 复用 GitLab 内置 exporter（第 06 步已关内置 Prometheus/Alertmanager） |
| **nexus** | `172.22.92.14` | OS 指标、Nexus 磁盘/JVM 指标与服务日志 | Nexus 原生指标接口 |

### 3.2 集群内采集归属
| 部署形态 | 位置 | 负责范围 |
| --- | --- | --- |
| **Alloy DaemonSet** | 全部 10 台 K8s 节点（含容忍 `control-plane` 与 `storage` 污点） | 本节点 OS 指标（`prometheus.exporter.unix`）、本节点 `/var/log/pods` 容器日志、本节点 systemd journal（含 `storage01–03` 上的 NFS-Ganesha / RGW / Samba 主机日志），持久化读取位置与 WAL。 |
| **Alloy Cluster Deployment** | `infra01–02` | 集群级目标唯一抓取：kube-apiserver、etcd、kubelet/cAdvisor、kube-state-metrics、Cilium/Hubble、Ceph mgr Prometheus 模块、CloudNativePG（`9187`）、Redis Exporter、RabbitMQ TLS 指标（`15691`）、Argo CD、Argo Rollouts、GitLab Runner、Baseline Java Actuator（`8081`）；同时作为集群内 OTLP Gateway 接收业务 Trace 写入 Tempo。 |

---

## 4. Telegram 告警与故障域外心跳

1. **Alertmanager 原生 Telegram 通知**：
   - 使用 Alertmanager 内置 `telegram_configs`（`bot_token` 与 `chat_id` 存放在受控 Secret，严禁入 Git）；
   - 集群内通过 `CiliumNetworkPolicy` 精确放行 Alertmanager 访问 `api.telegram.org:443`（经 `vmbr1` 既有透明出口直达）；
   - 生产和共享平台告警按集群、环境、组件、告警和命名空间分组。Critical 首发等待 20 秒，持续触发每 15 分钟提醒。Warning 首发等待 1 分钟，持续触发每 4 小时提醒。恢复跟随所在分组发送。测试环境的常规告警在 Grafana 和 Alertmanager 查看，Telegram 验收走专用路由。
   - 同节点、同 Ceph 集群或同 TLS 目标的次生告警按实际拓扑抑制。Telegram 消息分开显示触发和恢复，附对象、触发值、描述及查询入口。
2. **故障域外独立心跳（Watchdog）**：
   - Prometheus 常驻 `Watchdog` 规则持续向 Alertmanager 发心跳，Alertmanager 定时向 `admin`（集群外）的轻量 Watchdog 接收器打点；
   - `admin` 同时运行轻量黑盒探测（PVE、API VIP `.100:6443`、RGW `.107:443`、GitLab、Harbor、Grafana）；若 K8s/Prometheus 失联或核心外部服务宕机，`admin` 直接推送 Telegram 紧急告警（完全不依赖集群内组件与 Loki）。

---

## 5. 5 层生产级自愈体系（Self-Healing）

自愈原则：**声明式优先、分层闭环、限流熔断、绝不盲目破坏有状态数据**。

| 层级 | 自愈机制 | 触发条件 → 自动修复动作 | 护栏与红线 |
| --- | --- | --- | --- |
| **L1 发布自愈** | **Argo Rollouts `AnalysisTemplate` + Prometheus** | `baseline-prod` 切流 10% 后自动轮询 Prometheus（5xx 错误率 > 1% 或 P99 延迟 > 500ms）→ 连续不达标时**零人工介入自动 `abort`，0.3s 切回 100% 稳定版**，同时发 Telegram 通知；指标全绿则可自动/半自动推进。 | 仅操作 `baseline-prod` 两条 Demo HTTPRoute。 |
| **L2 弹性与进程自愈** | **Metrics Server + HPA + PDB + 三探针** | 流量/CPU 飙升自动扩容副本、低谷自动缩容；单 Pod 死锁/僵死自动摘流与重启，PDB 保底可用数。 | 设定 `minReplicas`/`maxReplicas` 上限与缩容冷却窗口（`stabilizationWindowSeconds`）。 |
| **L3 声明漂移自愈** | **Argo CD `selfHeal: true`** | 手工误改或误删 Demo Deployment/Rollout/Service/ConfigMap/HTTPRoute 时，Argo CD 秒级拉回 Git 声明态。 | **严禁接管第 10 步数据服务**，仅作用于 Demo 业务应用。 |
| **L4 节点与运维自愈** | **NPD + 受控 Alertmanager Webhook 自愈执行器** | infra/worker 根分区磁盘持续 >85% 时清理过期 journal 和登记构建缓存。清理 Demo 的终态 Evicted Pod。RabbitMQ DLQ 仅做只读快照，内容或失败状态变化才发回执。 | 持久化去重、冷却、失败熔断和审计。 [执行器操作说明](self-heal/README.md) |
| **L5 数据底座原生自愈** | **CNPG / OT Redis / RabbitMQ Quorum / Ceph** | 维持第 10 步各 Operator 原生自动选主、故障转移与副本重建，本阶段补齐深度指标与容量预警（WAL 归档、复制延迟、槽位、DLQ、Ceph nearfull、PVE thin pool）。 | **绝对红线**：外部自愈脚本**严禁自动删 PVC、严禁强切 PG 主库、严禁并发重启多台 `storage` VM**。 |

---

## 6. 全栈指标、日志、链路关联验收

1. **三信号贯通（Demo Spring Boot 4 + JDK 25）**：
   - 应用接入 OpenTelemetry（OTLP 上报至集群 Alloy → Tempo），结构化日志输出 `trace_id` / `span_id`（Alloy → Loki），HTTP/JVM 指标开启 Exemplars（Alloy → Prometheus）；
   - 在 Grafana 中完成一次真实端到端排障演示：**大盘定位慢请求/错误（Prometheus）→ 点击 Exemplar 跳转分布式调用链（Tempo：HTTP → PG → Redis → RabbitMQ）→ 一键关联该请求的完整日志（Loki）**。
2. **全栈告警与自愈闭环**：
   - 真实触发并验收 Telegram 告警与恢复通知（包括目标离线、磁盘模拟阈值、Watchdog 断连）；
   - 真实演练 **L1 发布自愈**（带故障注入的 `v4` 推 `master` → 自动切 10% → Prometheus 检出 5xx → Argo Rollouts 自动熔断回滚并通知 Telegram）、**L2 HPA 压测扩缩容**、**L3 配置漂移自愈**、**L4 白名单 Webhook 处置与熔断**。
3. **资源与保留期复核**：
   - 核算观测栈总内存占用（严控在 `infra`/`worker` 余量内，绝不调度到 `storage`）与 Ceph RGW（Loki/Tempo bucket 配额）+ RBD PVC 容量水位。

详细分波次实施步骤见 [PLAN.md](../../records/12-observability/PLAN.md)。

## Stellar 测试环境增量接入

四个 `stellar-{platform,system,permission,apps}-test` 命名空间的 Java Pod 通过
`stellar.io/management-port=9090` 与容器声明的 9090 端口发现，抓取
`/actuator/prometheus`，独立标记 `job=stellar-enclosure-test`。命名空间内仅授予
Pod 发现只读权限；`stellar_policy.py` 增量放行 Alloy 到业务的 9090，以及业务到
Alloy 的 4317/4318。RabbitMQ 测试 vhost 使用独立 `rabbitmq-stellar-test` job，
不扩大既有自愈选择器。

重新渲染完整 workload 配置或 cluster 清单时，必须在原有已验收的
`--platform --pg --velero` 开关外保留 `--stellar-test`；不带该开关的输出仍为原有
基线，用于回归对比。增量对象使用 `render.py stellar-test --platform --pg --velero`，
先比对线上旧配置、对象 UID 和差异，再受控应用；不得用完整渲染结果接管数据命名空间。
control profile 不追加业务发现。节点日志处理仅为四个测试命名空间添加
`trace_id` / `span_id` structured metadata，保留 Spring Boot 原始 JSON 的
`traceId` / `spanId` 与既有流标签、读取位置和 WAL。

持久化大盘为 [Stellar-Enclosure Test](https://grafana.k8s.internal.egon.top/d/stage12-stellar-test/)。
`stellar.enclosure.test` 七条规则使用现有 Telegram 接收器的精确测试应用路由；
原有测试告警静默和平台自愈边界保持不变。运行证据及已知限制见应用仓内
`platform-deploy/docs/history/pve-test-bootstrap/EVIDENCE-PVE-TEST.md`，此目录仅本地维护和经 admin 受控应用。

HTTP P99 优先使用 Micrometer 秒级直方图，缺失时使用完整采样 Tempo 的 HTTP SERVER
Span 时延直方图，并与九个在线测试服务的 `up` 目标关联。后备表达式排除 RPC、CLIENT
Span 和已命名 Actuator 路径，保持 1 秒 / 3 分钟阈值；无真实请求时不填充虚假延迟。
这是对已观测到的早期 Registry 初始化遗漏的采集替代，未宣称原始 Micrometer bucket
或所有实例的 Hikari meter 已恢复。池级 Hikari 数据的实际覆盖范围需以实时查询为准；
缺失指标与已验证的 PostgreSQL 数据库连接数分别展示，不将缺失值当作零。
