# 第 12 阶段集群内 Alloy

在 `admin` 的 `ops` 账号执行。入口核对已登记的集群 UID 和命名空间所有权。版本与 AMD64 摘要复用阶段物料锁。

| 命令 | 操作 |
| --- | --- |
| `./stage validate` | 用已验签 RPM 的 Alloy 1.22.0 校验配置，通过 Kubernetes 服务端 dry-run |
| `./stage cluster` | 创建单个 `alloy-cluster` Deployment 和 OTLP Service，加载两份互斥的采集配置 |
| `./stage node` | 先安装并实证准入拒绝，再准备 10 个节点的 SELinux 域与本地 WAL，逐步滚动 DaemonSet |
| `./stage redis` | 从经批准的既有 Secret 受控注入独立监测 Pod，用严格 TLS 查询两组 Redis |
| `./platform preview` | 校验既有 Cilium 物料，预览只开启观测端点的 Helm 配置 |
| `./platform apply --confirmed-wave3` | 执行已授权的 mTLS 转发与平台指标启用，核对数据身份和旧 Gateway |
| `./stage cluster --platform --pg --velero` | 加载经 mTLS 保护的平台目标、已批准的 PostgreSQL 观测和 Stage 13 两个采集端点 |
| `python3 -B test_collection.py` | 离线验证 KSM 命名空间、Redis 固定只读命令和节点真实挂载状态 |
| `./runner-metrics preview` | 用第 11 步已锁定的 Chart 检查 Runner 监听配置和策略差异 |
| `./runner-metrics apply --confirmed-idle` | 确认无活跃 CI 作业后逐个启用 Runner 指标端口，仅允许集群 Alloy 抓取 |

## 采集边界

- 业务和控制面由一个 Deployment 内的两个进程分别采集。每进程上限 256 MiB，独立 128 MiB WAL 目录。控制面进程独占 kubelet/cAdvisor、API Server、etcd、scheduler 和 controller-manager 端点以及 OTLP 4317/4318。业务进程采集其他登记的指标端点。Prometheus 不自行 scrape。
- 传入 OTLP 仅放行两个 Demo 命名空间的 Java Pod。Prometheus 业务标签包括 `job=baseline-java`、`namespace`、`app` 和生产 `rollout_hash`。优先协商 OpenMetrics 并在 remote write 保留 exemplar。
- `observability-node` 中只有两种已知 DaemonSet 可以申请节点观察权限。启用了专用拒绝式 CEL 准入。节点 Alloy 无 API token、host 命名空间与额外 capability，以非 root UID 读容器日志和存储服务 journal。SELinux 保留 Enforcing，专用域仅给登记的观察器。主机路径挂载只读，WAL 写入限定的 256 MiB 文件系统。
- 原始平台指标端口保留既有防火墙。新转发只响应预设的 `GET /metrics/<port>`，需要阶段专用客户端证书。Kubernetes 安全组件还需同一 Alloy ServiceAccount 的 `/metrics` 只读授权。kubeadm 控制进程的自签证书可能随重启变化。维护后在 `admin` 的 `ops` 账号执行 `./refresh-control-peer-pins --check cp01 cp02 cp03`。若发现变化，按单节点执行 `./refresh-control-peer-pins --apply cp01`（替换为目标节点），核对 Prometheus 中该节点的 `kube-scheduler` 和 `kube-controller-manager` 均 `up=1` 后再处理下一台。入口核对回环监听进程及证书 SAN，只重启该节点的指标转发服务，并记录旧 pin 的本地回退目录。
- cAdvisor 每分钟抓取一次，原始样本上限为 20,000。远程写入仍经 CPU、内存、网络和文件系统指标白名单过滤。若 Alloy 目标报 `sample limit exceeded`，先检查该节点的原始样本数量和变化来源。
- Redis 观察器固定发送 `AUTH`、`INFO stats`、`INFO memory`、`INFO clients`、`INFO replication` 和 `CLUSTER INFO`，产出内存字节、配置内存上限、连接数、命中/未命中及原有拓扑指标。12 个节点上的既有身份已验证允许这些查询。`maxmemory=0` 表示无限制，大盘须明确呈现。已有 Redis Insight 账号仍具备自身前缀的写权限，凭据仅挂到执行固定命令的独立 Pod。PostgreSQL 额外使用既有只读运维身份执行固定 `SELECT`，采集复制、归档和连接总量。两者沿用现有数据库授权。
- kube-state-metrics 的静态抓取目标只登记地址，工作负载 `namespace` 由原始样本保留。历史样本可能具有 `namespace="observability", exported_namespace="data-prod"`，过渡期规则和大盘先兼容归一 `exported_namespace`，再按实际对象身份去重。节点级 KSM 指标继续使用 `node` 标签。
- RabbitMQ `/metrics/detailed` 仅查询登记的 `app-test`/`app-prod` vhost，启用 `queue_coarse_metrics`、`ra_metrics`、`queue_delivery_metrics` 和 `queue_consumer_count`，单端点最多 3000 样本。逐队列 ready/unacked/ACK/投递/消费者保留 vhost、queue 标签，确认死信转送计数仍来自 `/metrics` 的 broker 汇总，按环境统计。
- 节点根分区容量与只读状态由既有主机 textfile timer 一起原子更新，标签相同。只读状态通过 `findmnt --task 1` 读取宿主机挂载表，避免 systemd `ProtectSystem=strict` 的服务私有只读挂载被报告成宿主机故障。Pod 的主机路径挂载和权限边界沿用既有声明。
- Loki WAL 使用锁定版本的实验功能，节点 DaemonSet 以 `--stability.level=experimental` 明确启用。[Grafana Alloy WAL 文档](https://grafana.com/docs/alloy/latest/reference/components/loki/loki.write/#wal)

## 检查与回退

检查 `observability-node/alloy-node` 的 10 个 Ready 副本，以及 `observability/alloy-cluster` 的两个 Ready 容器。通过已发布的 Prometheus UI 检查 `count by(job) (up{cluster="pveprod"} == 1)` 和 `count(count by(node) (node_memory_MemTotal_bytes{job="node"}))`。Loki 查询 `sum by(node) (count_over_time({job="kubernetes-pods"}[5m]))`。分组聚合时使用节点和 Pod 标签，避免把同一服务的多个副本误判成重复采集。

平台脚本逐次复核 Cilium 的就绪、Gateway VIP、旧面板和第 10 步快照，必要时回到执行前的 Helm revision。Ceph 执行独立的 mgr 模块门槛。节点收集器回退需从部署前的制品版本恢复配置和精确镜像，保留 WAL 文件系统等待补传或单独清理。数据底座资源不参与 Alloy 的回退。

`stage validate/cluster` 使用同一个 `apply-cluster.py` 预检所有资源。仅对 Stage 13 曾以 `kubectl-patch` 接管的集群 ConfigMap `config.alloy` 和 Deployment 配置摘要执行所有权恢复。恢复前核对原始双配置摘要、资源 UID、版本、登记标签、精确 managedFields 和其他期望字段的一致性；随后仅对这两个完整资源携带版本前提执行受限 force SSA。其他冲突或配置漂移停止发布，其余资源继续普通 SSA。

## 基础服务补强

- 在 `admin` 运行 `./metallb-metrics check` 核对既有 MetalLB Chart，`./metallb-metrics apply` 仅为 controller 和 speaker 的内建指标签发内部 CA 证书。controller 由 Alloy 走 HTTPS 和既有 ServiceAccount，speaker 经所在 infra 节点的 mTLS relay 转发。
- 用 `./refresh-metrics-relay cp01 cp02 cp03 infra01 infra02 storage01 storage02 storage03 worker01 worker02` 逐台更新已建的 relay。Envoy 仅转发健康和流量诊断相关指标，使用现有 `19442` mTLS。Ceph 两台 mgr 和三台 exporter 分别使用 `/metrics/9283` 和 `/metrics/9926`。 [Ceph 恢复入口](../storage)
- 通过 `./stage cluster --platform --pg` 加载目标，复验两个 Alloy 容器就绪。在 Prometheus 核对 `count by (job) (up{job=~"ceph|ceph-exporter|metallb-(controller|speaker)|cilium-envoy"} == 1)` 与 `sum(cnpl_ceph_mgr_active{job="ceph"})`。
