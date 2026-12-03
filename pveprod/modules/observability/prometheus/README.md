# 第 12 阶段 Prometheus 与 Alertmanager

`stage12-prometheus` Helm release 安装 Prometheus、Alertmanager 与 kube-state-metrics。Prometheus 使用 10 GiB RBD，保留 15 天并限制 TSDB 为 8 GB。Alertmanager 使用独立的 1 GiB RBD 保存通知日志与静默状态。Prometheus 和 kube-state-metrics 只调度到 `infra01–02` 或 `worker01–02`，Alertmanager 只调度到 `worker01–02`。

| 集群内 Service | 端口 | 用途 |
| --- | --- | --- |
| `prometheus.observability.svc.cluster.local` | 9090 | `/api/v1/write` 接收 Alloy 与 Tempo，`/api/v1/query` 为看板和发布分析提供查询 |
| `alertmanager.observability.svc.cluster.local` | 9093 | Prometheus 上报告警，管理代理提供内网 UI |
| `kube-state-metrics.observability.svc.cluster.local` | 8080 | 集群级 Alloy 对象指标 |

Prometheus 自身的全部 scrape job 已关闭。集群级 Alloy 负责抓取 Prometheus、Alertmanager 和 kube-state-metrics 指标。集群内查询、采集和转发由 [NetworkPolicy](network.yaml) 限定来源，外部入口由同阶段的 Gateway 代理发布。Prometheus 未开启管理 API。入口代理需拦截 `/-/reload`、`/-/quit` 和 `/api/v1/write` 等变更路径，写入入口仅把指定路径交给远程写入接收器。

Alertmanager 读取 `observability/stage12-telegram` 的 `bot_token` 和 `chat_id` 文件。严重、警告和恢复使用同一份通知模板，验收使用独立接收者。模板、规则和 Helm 值只包含对 Secret 的引用。`Watchdog` 和白名单执行器的分支在各自接收端和鉴权 Secret 就绪后开启。

同一集群中，admin 灾备和 Velero 的 `Failed` 分别抑制本系统的 `Stale` Telegram 通知。两个状态仍可在 Prometheus 和 Alertmanager 查询。失败恢复后，如果该系统仍没有足够新的已验证备份，过期告警可以独立通知。

在 `admin` 以 `ops` 执行。将此目录与上级 `artifacts/` 锁文件同步到同一发布目录。

```bash
./prometheus/stage preflight
./prometheus/stage apply
./prometheus/stage verify
python3 ./prometheus/smoke_telegram.py
python3 ./prometheus/smoke-write.py
```

`preflight` 从 Harbor 按 OCI 摘要拉取 Helm Chart，复核归档与各镜像摘要，执行渲染检查和服务端 dry-run。`apply` 在两个 worker 配置 Cilium DNS 透明代理所需的 firewalld 规则，分别允许 TCP/UDP 53 的请求和未跟踪的回包。规则限定到这两个 worker 各自的 Pod CIDR 和现有 CoreDNS 可调度节点的 Pod CIDR。Cilium 继续按 CoreDNS 身份和域名校验，Alertmanager 外网只放行 `api.telegram.org:443`。

安装完成后核对运行中的 `promtool`、`amtool`、三个工作负载和两个 RBD PVC。Telegram 探针只短时修改专用规则，检查 Prometheus 的触发和恢复，以及 Alertmanager 针对独立接收者的 Telegram 成功计数。远程写入探针验证请求格式校验、指标及 exemplar 写入回读、Prometheus 无本地 scrape target。

`stage apply` 和 `stage rollback` 会等待 Alertmanager 挂载的配置与 ConfigMap 摘要一致，通过 `amtool check-config` 后发送 SIGHUP 加载。工作负载 Ready 和配置文件已更新不能代替运行配置验收；发布后从 `/api/v2/status` 核对路由、接收者和抑制规则已生效。

- Watchdog 接收端的 9444/TCP 严格 TLS 健康后，运行 `./prometheus/stage apply --watchdog`。
- 受控执行器及 `stage12-self-heal-auth` 就绪后，运行 `./prometheus/stage apply --watchdog --self-heal`。保留前一条启用参数，确保两个接收者均生效。
- L1 演练前应用 [Rollouts 查询网络策略](rollouts-network.yaml)。策略按控制器标签和 ServiceAccount 放行 CoreDNS 及 Prometheus TCP 9090。AnalysisTemplate 使用 Prometheus 的 `/api/v1/query` 接口。
- Helm 升级异常时使用 `./prometheus/stage rollback <上一修订号>`。入口复核历史修订符合当前调度与安全配置，观测 PVC 持续保留。Prometheus 使用单写者卷，失败重建可能出现短时写入中断，采集端 WAL 可保留并补发指标。

## 规则来源与回归验证

`assemble-rules.py` 是两个部署入口共同使用的规则装配器，按顺序读取本目录 `rules.yaml` 和 `modules/security-dr/monitoring/rules.yaml`。`render-values.py` 和 Stage 13 的 `install-rules` 均装配完整规则集；后者保持现网 Helm 值、路由和存储配置，只替换规则。部署时同步保留这两个目录，避免使用缺少 Stage 13 源文件的旧发布包。`check-render.py` 会检查两个阶段规则组、路由标签和排障注释。

在运行已锁定版本的 `promtool` 的管理环境执行 `PROMTOOL=/path/to/promtool ./prometheus/test-rules`。测试覆盖低流量、生产与测试级别、CNPG 两类错误归并与 Pod 地址变化、恢复缓冲、KSM 新旧标签、可写/只读/缺失磁盘指标、备份源失联与真实过期、DLQ 新增和长期积压。金丝雀 `delivery/analysis.yaml` 及 `Stage12TelegramAcceptance` 保持独立验收入口。

统一的 `cnpl_kube_*` 记录规则将旧 `exported_namespace` 与新原生 `namespace` 归并成工作负载命名空间。节点告警使用稳定 `node`，PG 采集错误使用 `(namespace,cnpg_cluster,pod)`；查询端点和主库 SQL 采集分别检查。生产和测试依 `env` 路由，`component` 指向对应专业大盘。所有状态型规则均记录持续确认与恢复缓冲，Watchdog 继续固定 firing。

`PlatformScrapeTargetDown` 按登记的基础设施采集 job 聚合 `up=0` 的目标数。连续 10 分钟有目标失败才告警，恢复缓冲为 2 分钟。控制面、kubelet/cAdvisor、集群组件及登记的宿主机采集都纳入检查。查询 `up{job="对应任务"} == 0` 可定位实例。退出服务发现的目标没有 `up=0`，该规则覆盖的是已发现目标的抓取失败。

Stellar 测试环境的 5xx 告警要求 2 分钟至少 50 次业务请求，P99 告警要求选中的延迟直方图 5 分钟至少 100 个业务 HTTP 样本。P99 使用同一来源的桶数据和样本总数。Micrometer 桶存在时优先使用，缺失时才使用在线服务对应的 Tempo HTTP SERVER 桶。

Stage 13 `retire-preview` 使用同一个装配器生成过滤 Demo 告警的候选并运行 `promtool`，没有 Helm 写入。`retire-apply` 属于独立的退场操作；本次保留两套 Demo，执行常规 `preview`/`apply`。
