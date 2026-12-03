# 第 12 阶段执行计划（Grafana LGTM + 完整 Prometheus + 全栈自愈）

[阶段规范](../../modules/observability/README.md) · [上一步记录](../11-delivery-platform/2026-11-26-11-delivery-canary.md) · [生产技术基线](../../SELECTIONS.md#可观测性与自愈)

本计划用于审查与指导 **PVE 生产路线第 12 阶段** 的端到端落地：部署 **Grafana LGTM（Loki + Grafana + Tempo）+ 完整 Prometheus/Alertmanager + Grafana Alloy（集群内 10 节点 + 集群外 6 主机）+ Metrics Server + NPD**，打通 **Telegram 实时告警与故障域外心跳**，并验收 **5 层生产级自愈体系（含 Argo Rollouts + Prometheus 自动金丝雀熔断回滚）**。

操作统一在 `admin`（`172.22.92.15`，`ops`，kubeconfig `/home/ops/.kube/pveprod-07-04.conf`）执行。

---

## 1. 范围边界与硬性红线

### 1.1 明确不做与绝对红线
- **严禁触碰第 10 步数据底座控制权**：继续严守第 11 步红线——**不让 Argo CD 接管 `root/platform-data` 或 PG/Redis/RabbitMQ**；本阶段仅对第 10 步数据服务做**只读指标与日志采集**。
- **自愈安全红线**：受控自愈执行器**绝不允许自动删除 PVC、强切 PG 主库、修改 Ceph CRUSH/OSD 状态或并发重启多台 `storage` VM**；所有自动处置必须限定在低风险白名单内，并强制配备 **冷却期（Cooldown）+ 最大重试熔断 + 审计日志**。
- **节点隔离红线**：Prometheus、Alertmanager、Loki、Tempo、Grafana、自愈 Webhook 全部调度在 `infra01–02` 或 `worker01–02`，**严禁调度到 `storage01–03`**（仅节点级 Alloy DaemonSet 与 NPD 容忍 `storage` 污点用于采集本机指标和日志）。
- **环境与凭据红线**：Mac 仅作管理端，严禁启动 Docker/kind；严禁关闭 SELinux、firewalld、TLS 校验或 PSA；所有 Chart 与镜像先同步至内网 Harbor 并锁 `@sha256`；Telegram `bot_token`/`chat_id`、RGW S3 密钥、采集写入凭据只进受控 Secret / Ansible vault 或 `admin:/home/ops/.cnpl-secrets/`（`0600`），严禁进入 Git 或归档日志。

### 1.2 前置输入（已就绪）
- **Telegram 告警凭据**：已保存在管理 Mac 受控文件 `pveprod/.env`（权限 `0600`，Git 忽略，`KEY: value` 格式），键名为：
  - `TELEGRAM_BOT_TOKEN`
  - `TELEGRAM_CHAT_ID`
  > 执行时由受控脚本解析上述两个键，以 `0600` 注入 `admin:/home/ops/.cnpl-secrets/telegram-alert.env` 与 `observability` 命名空间 Secret，严禁出现在命令行回显、Git 仓库或归档记录中。

---

## 2. 资源、存储与子域名规划

### 2.1 内网子域名（全部共用 Gateway VIP `172.22.92.201` + 内部 CA）
| 域名 | 后端服务 | 来源控制 |
| --- | --- | --- |
| `https://grafana.k8s.internal.egon.top/` | Grafana UI（根路径 `/`） | 仅管理 VPN (`10.77.21.0/24`) 与 `admin` (`172.22.92.15`) |
| `https://prometheus.k8s.internal.egon.top/` | Prometheus UI（根路径 `/`） | 仅管理 VPN 与 `admin` |
| `https://alertmanager.k8s.internal.egon.top/` | Alertmanager UI（根路径 `/`） | 仅管理 VPN 与 `admin` |
| `https://ingest.k8s.internal.egon.top/` | 集群外 Alloy 写入代理（`/prometheus/api/v1/write`、`/loki/api/v1/push`） | 仅放行集群外 6 台主机（`172.22.92.1`、`.11–.15`）+ Basic Auth + 严格内部 CA |

### 2.2 存储与内存预算（严控单 PVE 内存与 360 GiB OSD 水位）
| 组件 | 持久化 / 对象存储 | 保留期与配额 | 内存预算（requests / limits） |
| --- | --- | --- | --- |
| **Prometheus** | `ceph-rbd` PVC `10 GiB` | TSDB `15d` / `--storage.tsdb.retention.size=8GB` | `512 MiB` / `1.5 GiB` |
| **Alertmanager** | `ceph-rbd` PVC `1 GiB` | 通知与静默状态 | `64 MiB` / `192 MiB` |
| **Loki**（SingleBinary） | Ceph RGW 独立 bucket `cnpl-12-loki`（配额 `12 GiB`）+ `ceph-rbd` WAL `2 GiB` | Compactor 保留 `14d` | `256 MiB` / `768 MiB` |
| **Tempo**（SingleBinary） | Ceph RGW 独立 bucket `cnpl-12-tempo`（配额 `8 GiB`）+ `ceph-rbd` WAL `1 GiB` | Compactor 保留 `7d` | `256 MiB` / `768 MiB` |
| **Grafana** | `ceph-rbd` PVC `2 GiB` | 看板/配置（大盘声明同步入 Git） | `192 MiB` / `512 MiB` |
| **Alloy**（集群级 + 10 节点 + 6 外部主机） | 节点本地有界 WAL 目录 | 断网缓冲上限 `256 MiB/机` | 每实例 `64–128 MiB` / `256 MiB` |
| **Metrics Server + NPD + 自愈 Webhook** | 无状态 | — | 合计约 `150 MiB` / `400 MiB` |

> 合计新增 RBD PVC 约 **16 GiB**（3 副本 ~48 GiB 裸盘）、RGW 配额 **20 GiB**；开工前先复核 `ceph df` `MAX AVAIL` 与 `infra/worker` 内存余量。

---

## 3. 分波次执行计划（Multi-Agent 并行编排）

### Wave 1：前置容量体检、物料冻结与对象存储准备（3 路并行）

- **1A. 物料冻结与 Harbor 同步（`artifacts/`）**：
  - 锁定并同步至 Harbor `stage12-observability`（锁 `@sha256`）：
    - Helm Charts：`prometheus`（含 Alertmanager + `kube-state-metrics`）、`grafana`、`loki`、`tempo`、`alloy`、`metrics-server`、`node-problem-detector`；
    - 对应容器镜像（含 `prometheus-pve-exporter`、轻量 Python 自愈 Webhook 基镜）以及给 6 台集群外主机准备的 Rocky/Debian `alloy` 安装包（经 Nexus/受控校验）。
- **1B. RGW Bucket 与前置体检**：
  - 核查当前 `ceph df`、PVE `local-lvm` thin pool 水位与 `infra01–02`/`worker01–02` 内存余量；
  - 在 `storage02` RGW（`https://s3.svc.internal.egon.top`）创建独立 bucket 与最小权限 S3 身份：`cnpl-12-loki`（12 GiB）与 `cnpl-12-tempo`（8 GiB），凭据存 `admin:/home/ops/.cnpl-secrets/stage12-rgw/`（`0600`）并验证跨 bucket 拒绝。
- **1C. 命名空间、证书、底座与 `metrics-server`**：
  - 创建 `observability` 命名空间（配额、NetworkPolicy 默认拒绝 + 精确放行，放行 Alertmanager `toFQDNs: api.telegram.org:443`）；
  - 用第 06 步内部 CA 签发 `grafana` / `prometheus` / `alertmanager` / `ingest` 四张子域名 TLS 证书；
  - 部署 `metrics-server`，验收 `kubectl top nodes`、`kubectl top pods -A` 与 Headlamp 实时 CPU/内存曲线恢复显示。

---

### Wave 2：LGTM + 完整 Prometheus/Alertmanager + Telegram 告警落地（2 路并行 + 主 Agent 汇合）

- **2A. Prometheus + Alertmanager + Telegram 通知**：
  - 在 `observability`（`infra/worker`）安装完整 **Prometheus**（启用 `--web.enable-remote-write-receiver` 与 `--enable-feature=exemplar-storage`，关闭重复本地 scrape，配置 15d/8GB 保留）、**kube-state-metrics** 与 **Alertmanager**；
  - 配置 Alertmanager 原生 `telegram_configs`（`critical`/`warning`/`resolved` 分级模板）+ Watchdog 心跳路由 + 受控自愈 Webhook 路由；
  - 导入全栈告警规则集（`PrometheusRule` / 规则文件）：节点 CPU/内存/磁盘 >85%、NPD 内核/CRI 异常、Ceph 健康与 nearfull、PVE thin pool 水位、PG 复制延迟/WAL 归档失败/连接耗尽、Redis 槽位与驱逐、RabbitMQ quorum/DLQ 积压、Demo 5xx/延迟 SLO、Argo CD 失步、Watchdog。
  - **门禁**：模拟触发一条测试告警，验证 **Telegram 手机端/群组收到告警与恢复两条消息**。
- **2B. Loki + Tempo + Grafana 与独立子域名入口**：
  - 安装 **Loki**（SingleBinary → RGW `cnpl-12-loki`）与 **Tempo**（SingleBinary → RGW `cnpl-12-tempo`，开启 `metrics_generator` 将 span metrics 写入 Prometheus）；
  - 安装 **Grafana**，自动配置三数据源（Prometheus / Loki / Tempo）及 **Exemplars → Tempo → Loki（`trace_id`）互跳关联**，预置核心大盘（集群总览、6 台外围主机、Ceph 存储、PG/Redis/RabbitMQ、GitLab/Argo CD、Demo RED + SLO）；
  - 通过 Cilium Gateway VIP `.201` + 内网 DNS 发布 4 个子域名（`grafana` / `prometheus` / `alertmanager` / `ingest`），验收管理 VPN/admin 严格 TLS 200 及未授权来源 403。

---

### Wave 3：全栈采集接入（集群内 + 集群外 6 主机 + Demo Trace/Log/Metric 串联）（3 路并行）

- **3A. 集群外 6 台主机统一安装 Grafana Alloy（Ansible Playbook）**：
  - 编写可重入 Ansible 角色 `alloy_host`，在 `ProdPVE92`（Debian 13）与 `admin`/`dns`/`harbor`/`gitlab`/`nexus`（Rocky 10）安装并托管 `alloy.service`；
  - 在 `ProdPVE92` 额外配置只读 `prometheus-pve-exporter`（仅监听 `127.0.0.1` 由本机 Alloy 抓取，采集 15 台 VM 与 `local-lvm` thin pool 水位）；
  - 在 `gitlab` 配置本机 Alloy 抓取 GitLab 内置 exporter（Puma/Sidekiq/Workhorse/Gitaly/PG/Redis）与日志，核对 2 Puma worker 内存表现；
  - 6 台主机均经内部 CA + Basic Auth 写入 `https://ingest.k8s.internal.egon.top/`（自带本地有界 WAL），逐台验证 `alloy validate`、指标新鲜度与日志入 Loki。
- **3B. 集群内 Alloy（10 节点 DaemonSet + 集群级 Deployment）**：
  - 部署节点 Alloy DaemonSet（采集 10 节点 OS 指标、`/var/log/pods` 容器日志及 `storage01–03` 上 NFS/RGW/Samba 主机日志）；
  - 部署集群级 Alloy Deployment（唯一抓取 K8s 控制面、`kube-state-metrics`、Cilium/Hubble、Ceph mgr Prometheus 模块、CNPG `9187`、Redis、RabbitMQ `15691`、Argo CD、Argo Rollouts、GitLab Runner、Baseline Java `8081`；同时开启 OTLP `4317`/`4318` 接收业务 Trace 写入 Tempo）；
  - 核对无重复抓取（唯一采集所有者校验）。
- **3C. Demo 全栈 LGTM 贯通（Metrics ↔ Traces ↔ Logs）**：
  - 为 `baseline-java`（Spring Boot 4 + JDK 25）接入 OpenTelemetry OTLP 上报（指向集群 Alloy `4317/4318`），日志输出 `trace_id`/`span_id`，Prometheus 指标开启 Exemplar；
  - 经第 11 步正常 CI/CD 流程发布至 `baseline-test` / `baseline-prod`；
  - 在 Grafana 实测一次完整下钻：**Prometheus 延迟指标 → Exemplar → Tempo 调用链（HTTP → PG → Redis → RabbitMQ）→ Loki 精确日志**。

---

### Wave 4：5 层自愈体系落地与混沌演练验收（主 Agent 串行严控）

1. **L1 发布自愈（Argo Rollouts + Prometheus 自动金丝雀熔断）**：
   - 在 `baseline-prod` 创建 `AnalysisTemplate`（直连 Prometheus：校验 `baseline-prod` 5xx 错误率 `< 1%` 且 P99 延迟 `< 500ms`），绑定到 `baseline-java` `Rollout` 的 10% 金丝雀阶段；
   - **混沌演练**：向 `baseline-java` 推一个带受控故障开关（如对 canary 流量返回 500）的演练版本到 `master` → 全程零人工干预，验证自动切 10% → Prometheus 检出 5xx → **Argo Rollouts 自动 `abort` 并 0.3s 切回 100% 稳定版 + Telegram 推送熔断通知**（随后 `git revert` 恢复健康版本）。
2. **L2 弹性自愈（HPA + PDB）**：
   - 为 `baseline-prod` Java/SPA 创建独立的 `HorizontalPodAutoscaler`（指向 `Rollout`，`minReplicas: 2`, `maxReplicas: 5`，基于 CPU/内存利用率，前提是容器已显式配置 `resources.requests`）与 PDB（`minAvailable: 1`）；
   - **防冲突要点**：为避免 HPA 扩缩容与 Argo CD `selfHeal` 互相覆盖 `spec.replicas`，在 GitOps `Rollout`/Application 声明中移除静态 `replicas` 或配置 Argo CD `ignoreDifferences` 忽略 `/spec/replicas`；
   - 对 `baseline-test` 或 `baseline-prod` 发起受控压测，观测 HPA 自动扩容、压测结束后平滑缩容，并单杀 1 个 Pod 确认零 5xx 摘流自愈。
3. **L3 声明漂移自愈（Argo CD `selfHeal: true`）**：
   - 为 `baseline-test`/`baseline-prod` 开启 Argo CD `selfHeal: true`（仅作用于 Demo 无状态业务，绝不碰第 10 步数据服务）；
   - 手工篡改 `baseline-test` ConfigMap/副本数，验证 Argo CD 秒级自动还原。
4. **L4 节点与运维自愈（NPD + 受控白名单自愈 Webhook）**：
   - 10 台 K8s 节点部署轻量 **Node Problem Detector**；
   - 在 `observability` 部署轻量受控自愈执行器（白名单动作：清理 Evicted 僵尸 Pod、触发受控节点磁盘日志/构建缓存清理、DLQ 只读诊断快照），内置 **Cooldown 冷却 + 熔断限流 + 审计日志 + Telegram 处置回执**；
   - 演练触发白名单自愈动作，验证自动修复、冷却期内不重复触发以及非白名单告警仅通知不执行。
5. **L5 故障域外心跳与 RGW/Loki 中断隔离验收**：
   - 在 `admin` 部署独立 Watchdog 接收器 + 集群外黑盒探针（PVE、API VIP、RGW、GitLab、Harbor、Grafana）；
   - 模拟中断 Watchdog 心跳或停掉某个非关键目标，验证 `admin` 独立向 Telegram 报警；
   - 演练短时中断 Loki 写入，验证 Alloy WAL 缓冲与恢复补写，且确认 **Prometheus → Alertmanager → Telegram 告警链在 Loki/RGW 不可用时依然独立可达**。

---

## 4. 验收清单与精简归档

完成后在 `pveprod/12-observability/records/` 归档一份精简高价值的交付记录，包含：
1. **观测栈与入口台账**：Grafana/Prometheus/Alertmanager/Ingest 子域名验收、Loki/Tempo RGW bucket 与 PVC 实际水位、整体内存占用。
2. **全栈采集覆盖表**：集群内 10 节点 + 集群外 6 台主机（含 PVE/GitLab/Harbor/Nexus/DNS/admin）的 Alloy 状态与唯一抓取校验；Grafana Metric → Tempo Trace → Loki Log 关联验证结论。
3. **Telegram 告警与外部心跳实测**：告警触发、恢复通知、Watchdog 外部告警实测记录。
4. **5 层自愈实测报告**：L1 金丝雀自动熔断回滚耗时与指标截图/数据、L2 HPA 扩缩容实测、L3 Argo CD `selfHeal` 实测、L4 白名单自愈与冷却熔断实测、L5 第 10 步数据底座零越权核对。
5. **向第 13 步交接**：观测配置恢复方法、关键 SLO 阈值及故障演练观察入口。
